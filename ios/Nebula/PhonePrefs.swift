import Foundation

/// How this phone shows things. Everything about recording lives on the PC.
struct PhonePrefs: Codable, Equatable {
    var still = false
    var gameArt = true

    static func load(_ url: URL) -> PhonePrefs {
        (try? Data(contentsOf: url)).flatMap { try? JSONDecoder().decode(PhonePrefs.self, from: $0) } ?? PhonePrefs()
    }

    func save(_ url: URL) {
        guard let data = try? JSONEncoder().encode(self) else { return }
        try? data.write(to: url, options: .atomic)
    }
}
