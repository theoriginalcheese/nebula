import AppIntents
import SwiftUI
import WidgetKit

@main
struct NebulaWidgetBundle: WidgetBundle {
    @WidgetBundleBuilder var body: some Widget {
        StudioWidget()
        ClipWidget()
        WeekWidget()
        StorageWidget()
        RecordingCard()
        if #available(iOS 18.0, *) {
            SaveReplayControl()
            PauseControl()
            ResumeControl()
            StartControl()
        }
    }
}

/// Only needed when the way the app was signed keeps its keychain to itself.
struct NebulaWidgetSettings: WidgetConfigurationIntent {
    static let title: LocalizedStringResource = "Nebula"
    static let description = IntentDescription("Leave this empty unless the widget says it isn’t paired.")

    @Parameter(title: "Pairing code")
    var code: String?
}

struct StudioProvider: AppIntentTimelineProvider {
    /// Widest a picture is ever drawn, in pixels. Nil for widgets without one.
    var pictureWidth: CGFloat?

    func placeholder(in _: Context) -> StudioMoment {
        StudioMoment(date: Date(), feed: FeedCache.load(), trust: .live)
    }

    func snapshot(for settings: NebulaWidgetSettings, in context: Context) async -> StudioMoment {
        if context.isPreview, let feed = FeedCache.load() {
            return StudioMoment(date: Date(), feed: feed, trust: .live, picture: ClipPicture.load(feed.clips.first?.id))
        }
        return await look(settings)
    }

    func timeline(for settings: NebulaWidgetSettings, in _: Context) async -> Timeline<StudioMoment> {
        let now = await look(settings)
        var entries = [now]
        guard let feed = now.feed, now.trust == .live else {
            return Timeline(entries: entries, policy: .after(now.date.addingTimeInterval(20 * 60)))
        }
        // iOS allows a widget a few dozen looks a day, so the clock runs by
        // itself and this only checks that the recording is still going.
        let wait: TimeInterval = feed.recording ? 15 * 60 : 30 * 60
        if feed.cameFromButton(at: now.date) != nil {
            entries.append(StudioMoment(date: now.date.addingTimeInterval(46), feed: feed, trust: .live, picture: now.picture))
        }
        entries.append(StudioMoment(date: now.date.addingTimeInterval(wait * 2.5), feed: feed, trust: .old, picture: now.picture))
        return Timeline(entries: entries, policy: .after(now.date.addingTimeInterval(wait)))
    }

    private func look(_ settings: NebulaWidgetSettings) async -> StudioMoment {
        let shared = EndpointStore.load()
        if shared != nil { EndpointStore.noteWidgetRead() }
        guard let endpoint = shared ?? settings.code.flatMap(EndpointDraft.parse) else {
            return StudioMoment(date: Date(), feed: nil, trust: .unpaired)
        }
        do {
            let feed = try await StudioLink.feed(endpoint)
            var picture: UIImage?
            if let pictureWidth, let clip = feed.clips.first {
                picture = ClipPicture.load(clip.id)
                if picture == nil, let made = await StudioLink.picture(clip.thumbnailURL, width: pictureWidth, endpoint) {
                    ClipPicture.save(clip.id, made)
                    picture = made
                }
            }
            return StudioMoment(date: Date(), feed: feed, trust: .live, picture: picture)
        } catch StudioProblem.rejected {
            return StudioMoment(date: Date(), feed: nil, trust: .rejected)
        } catch {
            let old = FeedCache.load()
            return StudioMoment(date: Date(), feed: old, trust: .old,
                                picture: pictureWidth == nil ? nil : ClipPicture.load(old?.clips.first?.id))
        }
    }
}

/// The newest clip's still, one file.
private enum ClipPicture {
    private static var folder: URL? { FileManager.default.urls(for: .cachesDirectory, in: .userDomainMask).first }

    static func load(_ id: String?) -> UIImage? {
        guard let id, let folder, let data = try? Data(contentsOf: folder.appendingPathComponent("\(id).still")) else { return nil }
        return UIImage(data: data)
    }

    static func save(_ id: String, _ picture: UIImage) {
        guard let folder, let data = picture.jpegData(compressionQuality: 0.85) else { return }
        let old = (try? FileManager.default.contentsOfDirectory(at: folder, includingPropertiesForKeys: nil)) ?? []
        old.filter { $0.pathExtension == "still" }.forEach { try? FileManager.default.removeItem(at: $0) }
        try? data.write(to: folder.appendingPathComponent("\(id).still"), options: .atomic)
    }
}

private struct FamilyReader<Content: View>: View {
    @Environment(\.widgetFamily) private var family
    @ViewBuilder var content: (WidgetFamily) -> Content
    var body: some View { content(family) }
}

struct StudioWidget: Widget {
    var body: some WidgetConfiguration {
        AppIntentConfiguration(kind: "studio", intent: NebulaWidgetSettings.self, provider: StudioProvider()) { moment in
            FamilyReader { StudioWidgetView(moment: moment, family: $0) }
                .containerBackground(for: .widget) { StudioSky(warm: moment.trust == .live && moment.feed?.session.state == "recording") }
                .widgetURL(URL(string: "nebula://now"))
        }
        .configurationDisplayName("Studio")
        .description("What the PC is recording, with buttons.")
        .supportedFamilies([.systemSmall, .systemMedium, .systemLarge, .accessoryCircular, .accessoryRectangular, .accessoryInline])
    }
}

struct ClipWidget: Widget {
    var body: some WidgetConfiguration {
        AppIntentConfiguration(kind: "clip", intent: NebulaWidgetSettings.self, provider: StudioProvider(pictureWidth: 900)) { moment in
            FamilyReader { ClipWidgetView(moment: moment, family: $0) }
                .containerBackground(for: .widget) { ClipWidgetView.backdrop(moment) }
        }
        .configurationDisplayName("Latest clip")
        .description("The newest recording. Tap to watch it.")
        .supportedFamilies([.systemSmall, .systemMedium])
    }
}

struct WeekWidget: Widget {
    var body: some WidgetConfiguration {
        AppIntentConfiguration(kind: "week", intent: NebulaWidgetSettings.self, provider: StudioProvider()) { moment in
            FamilyReader { WeekWidgetView(moment: moment, family: $0) }
                .containerBackground(for: .widget) { StudioSky() }
                .widgetURL(URL(string: "nebula://games"))
        }
        .configurationDisplayName("This week")
        .description("Hours recorded each day, and which games.")
        .supportedFamilies([.systemSmall, .systemMedium])
    }
}

struct StorageWidget: Widget {
    var body: some WidgetConfiguration {
        AppIntentConfiguration(kind: "storage", intent: NebulaWidgetSettings.self, provider: StudioProvider()) { moment in
            FamilyReader { StorageWidgetView(moment: moment, family: $0) }
                .containerBackground(for: .widget) { StudioSky() }
                .widgetURL(URL(string: "nebula://settings/offload"))
        }
        .configurationDisplayName("Storage")
        .description("Room left on the recording drive.")
        .supportedFamilies([.systemSmall, .accessoryCircular])
    }
}

// MARK: - Control Center, the lock screen corners and the Action button

@available(iOS 18.0, *)
struct SaveReplayControl: ControlWidget {
    var body: some ControlWidgetConfiguration {
        StaticControlConfiguration(kind: "control.replay") {
            ControlWidgetButton(action: SaveReplayIntent()) { Label("Save replay", systemImage: "gobackward") }
        }
        .displayName("Save replay")
    }
}

@available(iOS 18.0, *)
struct PauseControl: ControlWidget {
    var body: some ControlWidgetConfiguration {
        StaticControlConfiguration(kind: "control.pause") {
            ControlWidgetButton(action: PauseRecordingIntent()) { Label("Pause recording", systemImage: "pause.circle") }
        }
        .displayName("Pause recording")
    }
}

@available(iOS 18.0, *)
struct ResumeControl: ControlWidget {
    var body: some ControlWidgetConfiguration {
        StaticControlConfiguration(kind: "control.resume") {
            ControlWidgetButton(action: ResumeRecordingIntent()) { Label("Resume recording", systemImage: "play.circle") }
        }
        .displayName("Resume recording")
    }
}

@available(iOS 18.0, *)
struct StartControl: ControlWidget {
    var body: some ControlWidgetConfiguration {
        StaticControlConfiguration(kind: "control.start") {
            ControlWidgetButton(action: StartRecordingIntent()) { Label("Start recording", systemImage: "record.circle") }
        }
        .displayName("Start recording")
    }
}
