import ActivityKit
import AppIntents
import WidgetKit

/// Buttons on widgets, on the lock screen, in Control Center and in Shortcuts.
/// They are Live Activity intents so iOS runs them inside the app, which always
/// has the saved connection, without opening it.
private func press(_ verb: StudioVerb) async throws {
    defer { WidgetCenter.shared.reloadAllTimelines() }
    let feed = try await StudioLink.send(verb)
    await LiveCard.update(feed)
}

struct SaveReplayIntent: LiveActivityIntent {
    static let title: LocalizedStringResource = "Save replay"
    static let description = IntentDescription("Saves the last moments from OBS on your PC.")
    func perform() async throws -> some IntentResult {
        try await press(.replay)
        return .result()
    }
}

struct PauseRecordingIntent: LiveActivityIntent {
    static let title: LocalizedStringResource = "Pause recording"
    func perform() async throws -> some IntentResult {
        try await press(.pause)
        return .result()
    }
}

struct ResumeRecordingIntent: LiveActivityIntent {
    static let title: LocalizedStringResource = "Resume recording"
    func perform() async throws -> some IntentResult {
        try await press(.resume)
        return .result()
    }
}

struct StartRecordingIntent: LiveActivityIntent {
    static let title: LocalizedStringResource = "Start recording"
    func perform() async throws -> some IntentResult {
        try await press(.start)
        return .result()
    }
}

struct MarkMomentIntent: LiveActivityIntent {
    static let title: LocalizedStringResource = "Mark this moment"
    static let description = IntentDescription("Adds a mark to the recording that is running.")
    func perform() async throws -> some IntentResult {
        try await press(.mark)
        return .result()
    }
}

struct RefreshStudioIntent: AppIntent {
    static let title: LocalizedStringResource = "Refresh Nebula widgets"
    static let isDiscoverable = false
    func perform() async throws -> some IntentResult {
        WidgetCenter.shared.reloadAllTimelines()
        return .result()
    }
}

/// The recording card on the lock screen and in the Dynamic Island.
enum LiveCard {
    /// Long enough to cover a quiet spell, short enough that a recording which
    /// ended unseen doesn't keep counting without a word.
    static let trusted: TimeInterval = 30 * 60

    static func state(_ feed: StudioFeed) -> RecordingActivity.ContentState {
        let frozen: String? = feed.clockStart == nil ? "—" : feed.frozenClock.map(StudioFormat.clock)
        return RecordingActivity.ContentState(
            state: feed.session.state,
            game: feed.gameName,
            output: feed.outputLine,
            clockStart: feed.clockStart ?? Date(),
            frozen: frozen,
            replay: feed.canSaveReplay,
            seen: Date()
        )
    }

    static func content(_ state: RecordingActivity.ContentState) -> ActivityContent<RecordingActivity.ContentState> {
        ActivityContent(state: state, staleDate: Date().addingTimeInterval(trusted))
    }

    static func update(_ feed: StudioFeed) async {
        if feed.recording {
            for card in Activity<RecordingActivity>.activities { await card.update(content(state(feed))) }
        } else {
            await end()
        }
    }

    static func end() async {
        for card in Activity<RecordingActivity>.activities { await card.end(nil, dismissalPolicy: .immediate) }
    }
}
