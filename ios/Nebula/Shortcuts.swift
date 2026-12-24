import AppIntents

/// Siri, Spotlight, Shortcuts and the Action button.
struct NebulaShortcuts: AppShortcutsProvider {
    static var appShortcuts: [AppShortcut] {
        AppShortcut(intent: SaveReplayIntent(), phrases: ["Save a replay with \(.applicationName)", "\(.applicationName) save that"],
                    shortTitle: "Save replay", systemImageName: "gobackward")
        AppShortcut(intent: StartRecordingIntent(), phrases: ["Start recording with \(.applicationName)"],
                    shortTitle: "Start recording", systemImageName: "record.circle")
        AppShortcut(intent: PauseRecordingIntent(), phrases: ["Pause \(.applicationName)"],
                    shortTitle: "Pause recording", systemImageName: "pause.circle")
        AppShortcut(intent: ResumeRecordingIntent(), phrases: ["Resume \(.applicationName)"],
                    shortTitle: "Resume recording", systemImageName: "play.circle")
        AppShortcut(intent: MarkMomentIntent(), phrases: ["Mark this with \(.applicationName)"],
                    shortTitle: "Mark this moment", systemImageName: "star")
    }
}
