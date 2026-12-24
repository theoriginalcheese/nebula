import Foundation
import Security

extension String: Error {}

struct StudioEndpoint: Equatable {
    var host: String
    var port: Int
    var token: String

    var socketURL: URL? { url("ws", "/nebula") }

    func url(_ scheme: String, _ path: String) -> URL? {
        guard path.hasPrefix("/") else { return nil }
        var parts = URLComponents()
        parts.scheme = scheme
        parts.host = host
        parts.port = port
        // A question mark set as part of the path would be sent as %3F.
        let halves = path.split(separator: "?", maxSplits: 1)
        parts.path = String(halves[0])
        if halves.count == 2 { parts.percentEncodedQuery = String(halves[1]) }
        return parts.url
    }

    /// The PC answers nothing without the token, pictures included.
    func request(_ path: String, method: String = "GET", timeout: TimeInterval = 10) -> URLRequest? {
        guard let url = url("http", path) else { return nil }
        var request = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: timeout)
        request.httpMethod = method
        headers.forEach { request.setValue($1, forHTTPHeaderField: $0) }
        return request
    }

    var headers: [String: String] { ["Authorization": "Bearer \(token)"] }

    /// The same text the PC shows as a QR code (tools/pair_phone.py).
    var pairingCode: String {
        var parts = URLComponents()
        parts.scheme = "nebula"
        parts.host = "pair"
        parts.queryItems = [
            URLQueryItem(name: "host", value: host),
            URLQueryItem(name: "port", value: String(port)),
            URLQueryItem(name: "token", value: token),
        ]
        return parts.string ?? ""
    }
}

enum EndpointDraft {
    /// A bare host, or a pasted ws://host:port URL. A user or password in the
    /// URL is refused so a credential cannot hide in the address field.
    static func make(hostField: String, portField: String, token: String, keepToken: String?) -> Result<StudioEndpoint, String> {
        var host = hostField.trimmingCharacters(in: .whitespacesAndNewlines)
        var portText = portField.trimmingCharacters(in: .whitespacesAndNewlines)
        let typed = token.trimmingCharacters(in: .whitespacesAndNewlines)
        let secret = typed.isEmpty ? (keepToken ?? "") : typed
        if secret.isEmpty {
            return .failure("The token is required.")
        }
        if host.isEmpty {
            return .failure("The address is required.")
        }
        if host.contains("@") {
            return .failure("The address cannot contain a password.")
        }
        if let url = URL(string: host), let scheme = url.scheme?.lowercased(), scheme == "ws" || scheme == "wss" {
            if url.user != nil || url.password != nil {
                return .failure("The address cannot contain a password.")
            }
            host = url.host ?? ""
            if let urlPort = url.port {
                portText = String(urlPort)
            }
        }
        if host.isEmpty || host.contains("/") || host.contains(" ") || host.contains(":") {
            return .failure("The address should be a host name, with no path.")
        }
        if portText.isEmpty {
            portText = "8770"
        }
        guard let port = Int(portText), (1 ... 65535).contains(port) else {
            return .failure("The port should be a number from 1 to 65535.")
        }
        return .success(StudioEndpoint(host: host, port: port, token: secret))
    }

    /// `nebula://pair?host=…&port=…&token=…`, from the camera or pasted.
    static func parse(_ text: String) -> StudioEndpoint? {
        guard let parts = URLComponents(string: text.trimmingCharacters(in: .whitespacesAndNewlines)),
              parts.scheme?.lowercased() == "nebula", parts.host == "pair"
        else { return nil }
        func value(_ name: String) -> String { parts.queryItems?.first { $0.name == name }?.value ?? "" }
        let made = make(hostField: value("host"), portField: value("port"), token: value("token"), keepToken: nil)
        if case let .success(endpoint) = made { return endpoint }
        return nil
    }
}

/// The one saved connection. Widgets are a separate program with a keychain of
/// their own, and how much the two share depends on how the app was signed. So
/// the app writes the item everywhere it is allowed to, a widget reads whatever
/// it can see, and a pairing code typed into a widget covers the rest.
enum EndpointStore {
    private static let service = "app.nebula.mobile"
    private static let account = "studio"
    private static let seenAccount = "widget-seen"
    private static let sharedSuffix = "app.nebula.shared"

    static func load() -> StudioEndpoint? {
        #if DEBUG
        let env = ProcessInfo.processInfo.environment
        if let host = env["NEBULA_DEMO_HOST"], let token = env["NEBULA_DEMO_TOKEN"] {
            return StudioEndpoint(host: host, port: 8770, token: token)
        }
        #endif
        guard let data = read(account),
              let stored = try? JSONDecoder().decode(Stored.self, from: data),
              !stored.host.isEmpty, !stored.token.isEmpty
        else {
            return nil
        }
        return StudioEndpoint(host: stored.host, port: stored.port, token: stored.token)
    }

    static func save(_ endpoint: StudioEndpoint) -> String? {
        let stored = Stored(host: endpoint.host, port: endpoint.port, token: endpoint.token)
        guard let data = try? JSONEncoder().encode(stored) else {
            return "Could not store the connection."
        }
        delete()
        guard write(account, data) else { return "The phone could not save the connection." }
        return nil
    }

    /// Items from an older version sit in one place only; this puts them where
    /// the widgets can look too.
    static func share() {
        if let endpoint = load() { _ = save(endpoint) }
    }

    static func delete() {
        SecItemDelete(query(account) as CFDictionary)
    }

    /// A widget says it could read the connection, which the app can only see
    /// when the two really do share a keychain.
    static func noteWidgetRead() {
        SecItemDelete(query(seenAccount) as CFDictionary)
        _ = write(seenAccount, Data("\(Date().timeIntervalSince1970)".utf8))
    }

    static var widgetLastRead: Date? {
        read(seenAccount).flatMap { String(data: $0, encoding: .utf8) }.flatMap(Double.init)
            .map(Date.init(timeIntervalSince1970:))
    }

    private static func query(_ account: String) -> [String: Any] {
        [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: account,
        ]
    }

    private static func write(_ account: String, _ data: Data) -> Bool {
        var item = query(account)
        item[kSecValueData as String] = data
        item[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
        item[kSecReturnAttributes as String] = true
        var made: CFTypeRef?
        guard SecItemAdd(item as CFDictionary, &made) == errSecSuccess else { return false }
        if let group = (made as? [String: Any])?[kSecAttrAccessGroup as String] as? String,
           let team = group.split(separator: ".").first {
            item[kSecReturnAttributes as String] = nil
            item[kSecAttrAccessGroup as String] = "\(team).\(sharedSuffix)"
            _ = SecItemAdd(item as CFDictionary, nil)
        }
        return true
    }

    private static func read(_ account: String) -> Data? {
        var wanted = query(account)
        wanted[kSecReturnData as String] = true
        wanted[kSecMatchLimit as String] = kSecMatchLimitOne
        var item: CFTypeRef?
        guard SecItemCopyMatching(wanted as CFDictionary, &item) == errSecSuccess else {
            return nil
        }
        return item as? Data
    }
}

private struct Stored: Codable {
    var host: String
    var port: Int
    var token: String
}
