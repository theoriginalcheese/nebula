import Foundation
import ImageIO
import UIKit

/// What `GET /v1/widget` answers: the few facts a widget shows.
struct StudioFeed: Codable, Equatable {
    struct Named: Codable, Equatable { var id: String?; var name: String }
    struct Out: Codable, Equatable { var resolution: String; var fps: Double; var encoder: String }
    struct Last: Codable, Equatable { var game: Named?; var endedAt: Date; var duration: Double? }
    struct Session: Codable, Equatable {
        var state: String
        var game: Named?
        var startedAt: Date?
        var pausedTotal: Double?
        var pausedAt: Date?
        var output: Out?
        var storageFreeBytes: Double?
        var storageTotalBytes: Double?
        var estimatedRemaining: Double?
        var replayArmed: Bool?
        var lastSession: Last?
    }
    struct Play: Codable, Equatable { var name: String; var seconds: Double }
    struct Still: Codable, Equatable, Identifiable {
        var id: String
        var game: Named
        var kind: String
        var createdAt: Date?
        var duration: Double?
        var bytes: Double?
        var thumbnailURL: String?
    }
    /// The last button pressed on a widget, so the widget can say what came of it.
    struct Action: Codable, Equatable { var verb: String; var at: Date; var problem: String? }

    var serverNow: Date
    var host: String
    var obs: Bool
    var session: Session
    var week: [Double]
    var topGames: [Play]
    var clips: [Still]
    var clipCount: Int
    var pending: Int
    var copying: Int
    var offloadTarget: String?
    var lastAction: Action?
    var problem: String?
    /// This phone's clock when the reply arrived.
    var receivedAt: Date?

    var paused: Bool { session.state == "paused" }
    var recording: Bool { session.state == "recording" || paused }
    var canSaveReplay: Bool { session.replayArmed == true || session.state == "bufferOnly" }
    var gameName: String { session.game?.name ?? (host.isEmpty ? "Studio PC" : host) }

    private var clockOffset: TimeInterval { (receivedAt ?? serverNow).timeIntervalSince(serverNow) }

    /// The moment, on this phone's clock, at which the timer read zero.
    var clockStart: Date? {
        session.startedAt?.addingTimeInterval(clockOffset + (session.pausedTotal ?? 0))
    }

    /// Set only while the clock stands still.
    var frozenClock: TimeInterval? {
        guard paused, let start = session.startedAt else { return nil }
        let end = session.pausedAt ?? serverNow
        return max(0, end.timeIntervalSince(start) - (session.pausedTotal ?? 0))
    }

    var usedFraction: Double? {
        guard let free = session.storageFreeBytes, let total = session.storageTotalBytes, total > 0, free >= 0
        else { return nil }
        return min(1, max(0, 1 - free / total))
    }

    var outputLine: String {
        guard let output = session.output else { return "" }
        return Output(resolution: output.resolution, fps: Int(output.fps), encoder: output.encoder).line
    }

    func cameFromButton(at now: Date) -> Action? {
        guard let action = lastAction, abs(now.timeIntervalSince(action.at.addingTimeInterval(clockOffset))) < 45
        else { return nil }
        return action
    }
}

struct Output: Codable, Equatable {
    var resolution: String
    var fps: Int
    var encoder: String

    /// A blank picture is an empty line, so the lock screen shows an em dash
    /// rather than "p0" from a zero frame rate and an empty resolution.
    var line: String {
        let height: String
        if let mark = resolution.split(separator: "x").last, !mark.isEmpty {
            height = String(mark)
        } else {
            height = resolution.trimmingCharacters(in: .whitespaces)
        }
        let picture = !height.isEmpty && fps > 0 ? "\(height)p\(fps)" : ""
        return [picture, encoder].filter { !$0.isEmpty }.joined(separator: " · ")
    }
}

enum StudioProblem: Error, CustomLocalizedStringResourceConvertible {
    case unpaired, rejected, unreachable
    case refused(String)

    var text: String {
        switch self {
        case .unpaired: "Open Nebula and pair with your PC first."
        case .rejected: "The PC didn’t accept this phone. Pair again in Nebula."
        case .unreachable: "Studio PC didn’t answer."
        case let .refused(why): why
        }
    }

    var localizedStringResource: LocalizedStringResource { "\(text)" }
}

enum StudioVerb: String {
    case start = "session.start"
    case pause = "session.pause"
    case resume = "session.resume"
    case mark = "session.mark"
    case replay = "replay.save"
}

/// One question and one answer, for widgets and Shortcuts. The open app uses
/// its live socket instead.
enum StudioLink {
    static func feed(_ endpoint: StudioEndpoint? = EndpointStore.load()) async throws -> StudioFeed {
        try await ask(endpoint, "/v1/widget", method: "GET", timeout: 10)
    }

    /// OBS can take several seconds to agree, so this waits longer.
    static func send(_ verb: StudioVerb, _ endpoint: StudioEndpoint? = EndpointStore.load()) async throws -> StudioFeed {
        let feed = try await ask(endpoint, "/v1/command/\(verb.rawValue)", method: "POST", timeout: 15)
        if let problem = feed.problem { throw StudioProblem.refused(problem) }
        return feed
    }

    static func picture(_ path: String?, width: CGFloat, _ endpoint: StudioEndpoint? = EndpointStore.load()) async -> UIImage? {
        guard let path, let request = endpoint?.request(path, timeout: 8),
              let (data, reply) = try? await URLSession.shared.data(for: request),
              (reply as? HTTPURLResponse)?.statusCode == 200
        else { return nil }
        return shrink(data, width: width)
    }

    /// A widget may hold about 30 MB, so a picture is decoded no larger than it is drawn.
    static func shrink(_ data: Data, width: CGFloat) -> UIImage? {
        let options: [CFString: Any] = [
            kCGImageSourceCreateThumbnailFromImageAlways: true,
            kCGImageSourceCreateThumbnailWithTransform: true,
            kCGImageSourceThumbnailMaxPixelSize: width,
        ]
        guard let source = CGImageSourceCreateWithData(data as CFData, nil),
              let image = CGImageSourceCreateThumbnailAtIndex(source, 0, options as CFDictionary)
        else { return nil }
        return UIImage(cgImage: image)
    }

    private static func ask(_ endpoint: StudioEndpoint?, _ path: String, method: String, timeout: TimeInterval) async throws -> StudioFeed {
        guard let endpoint else { throw StudioProblem.unpaired }
        guard let request = endpoint.request(path, method: method, timeout: timeout),
              let (data, reply) = try? await URLSession.shared.data(for: request),
              let status = (reply as? HTTPURLResponse)?.statusCode
        else { throw StudioProblem.unreachable }
        if status == 401 { throw StudioProblem.rejected }
        let decoder = JSONDecoder()
        decoder.dateDecodingStrategy = .iso8601
        guard status == 200 || status == 409, var feed = try? decoder.decode(StudioFeed.self, from: data)
        else { throw StudioProblem.unreachable }
        feed.receivedAt = Date()
        FeedCache.save(feed)
        return feed
    }
}

/// The last good answer, kept by each program for itself, shown with its age
/// when the PC is off.
enum FeedCache {
    private static var url: URL? {
        FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first?
            .appendingPathComponent("nebula-feed.json")
    }

    static func save(_ feed: StudioFeed) {
        guard let url, let data = try? JSONEncoder().encode(feed) else { return }
        try? FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
        try? data.write(to: url, options: .atomic)
    }

    static func load() -> StudioFeed? {
        url.flatMap { try? Data(contentsOf: $0) }.flatMap { try? JSONDecoder().decode(StudioFeed.self, from: $0) }
    }

    static func clear() {
        if let url { try? FileManager.default.removeItem(at: url) }
    }
}
