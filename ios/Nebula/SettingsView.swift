import SwiftUI

/// What the PC does, then what this phone does. Big words, one thing a page.
struct SettingsView: View {
    enum Part: String, CaseIterable, Identifiable {
        case recording = "Recording", storage = "Storage", pc = "PC", widgets = "Widgets", look = "Look", updates = "Updates"
        var id: String { rawValue }

        init(_ route: SettingsRoute) {
            switch route {
            case .pc, .remote: self = .pc
            case .recording, .games, .hotkey: self = .recording
            case .sync, .offload: self = .storage
            case .widgets: self = .widgets
            case .appearance, .notifications: self = .look
            case .updates: self = .updates
            }
        }
    }

    @EnvironmentObject private var model: AppModel
    @Environment(\.look) private var look
    @Environment(\.calm) private var calm
    @State private var part: Part?

    var body: some View {
        Page(sky: part == nil ? 0.3 : 0) { _ in
            if let part {
                HStack {
                    WordButton("‹ All settings") { move(nil) }
                    Spacer()
                    Text("Saved")
                        .font(.callout.weight(.medium))
                        .foregroundStyle(look.p4)
                        .opacity(model.savedFlash ? 1 : 0)
                        .accessibilityHidden(!model.savedFlash)
                }
                .padding(.top, -44)
                // Pairing brings its own title.
                if part != .pc {
                    Text(part.rawValue)
                        .font(.display(54))
                        .foregroundStyle(look.ink.color)
                        .padding(.top, 34)
                        .accessibilityAddTraits(.isHeader)
                }
                inside(part)
            } else {
                Text("Settings").font(.display(54)).foregroundStyle(look.ink.color).accessibilityAddTraits(.isHeader)
                VStack(spacing: 0) { ForEach(Part.allCases) { row($0) } }.padding(.top, 10)
            }
        }
        .id(part)
        .transition(.opacity)
        .onAppear(perform: follow)
        .onChange(of: model.settingsRoute) { follow() }
    }

    private func move(_ next: Part?) {
        withAnimation(calm ? nil : .easeInOut(duration: 0.25)) { part = next }
    }

    private func follow() {
        guard let route = model.settingsRoute else { return }
        part = Part(route)
        model.settingsRoute = nil
    }

    private func row(_ part: Part) -> some View {
        Button { move(part) } label: {
            VStack(alignment: .leading, spacing: 1) {
                Text(part.rawValue).font(.display(28)).foregroundStyle(look.ink.color)
                Text(summary(part)).font(.footnote).foregroundStyle(look.mute.color).lineLimit(1)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.vertical, 11)
            .overlay(alignment: .bottom) { Hairline() }
        }
        .buttonStyle(Press())
        .accessibilityElement(children: .combine)
        .accessibilityAddTraits(.isButton)
    }

    private var settings: StudioSettings? { model.studio?.settings }

    private func summary(_ part: Part) -> String {
        switch part {
        case .recording:
            guard let settings else { return "—" }
            let mode = Capture.all.first { $0.value == settings.launchCapture }?.title ?? "Record"
            return "\(mode), \(Self.time(settings.replaySeconds)) of replay"
        case .storage:
            guard let settings else { return "—" }
            return settings.offloadAuto ? "Copies to \(target) by itself" : "Copying is off"
        case .pc:
            if model.link != .online { return "\(model.studioHost), not answering" }
            return "\(model.studioHost), \(model.studio?.obsConnected == true ? "OBS open" : "OBS not open")"
        case .widgets: return "Home Screen, Lock Screen and Control Center"
        case .look: return model.prefs.still ? "Still" : "Moving slowly"
        case .updates:
            if let next = settings?.updateAvailable, !next.isEmpty { return "Nebula \(next) is ready on the PC" }
            return Self.or(settings?.appVersion).map { "Nebula \($0)" } ?? "—"
        }
    }

    private var target: String { Self.or(settings?.offloadTarget) ?? "the NAS" }

    private static func or(_ text: String?) -> String? { text.flatMap { $0.isEmpty ? nil : $0 } }
    private static func time(_ seconds: Int) -> String { seconds >= 120 && seconds % 60 == 0 ? "\(seconds / 60) min" : "\(seconds) s" }

    // MARK: - Pages

    @ViewBuilder private func inside(_ part: Part) -> some View {
        switch part {
        case .recording: recording.disabled(model.link != .online).opacity(model.link == .online ? 1 : 0.4)
        case .storage: storage.disabled(model.link != .online).opacity(model.link == .online ? 1 : 0.4)
        case .pc: pc
        case .widgets: WidgetsPage().padding(.top, 8)
        case .look: appearance
        case .updates: updates
        }
    }

    private var recording: some View {
        VStack(alignment: .leading, spacing: 0) {
            Setting("When a game opens") {
                Choice(options: Capture.answers, chosen: settings?.launchCapture ?? "record", font: .display(24, .regular)) {
                    model.setSetting("launchCapture", $0)
                }
            }
            Setting("A replay keeps the last") {
                Choice(options: [15, 30, 60, 120].map { ($0, Self.time($0)) }, chosen: settings?.replaySeconds ?? 0,
                       font: .display(24, .regular)) { model.setSetting("replaySeconds", $0) }
            }
            Stepped(name: "Pause when nobody has touched anything for", value: settings?.idleTimeout, range: 1 ... 3600) {
                model.setSetting("idleTimeout", $0, done: $1)
            }
            Stepped(name: "Throw away recordings shorter than", value: settings?.discardUnder, range: 0 ... 3600, zero: "Off") {
                model.setSetting("discardUnder", $0, done: $1)
            }
            KeepAlive(apps: settings?.keepAliveApps ?? []) { model.setSetting("keepAliveApps", $0) }
            Setting("Shortcut that turns Nebula on and off") {
                Text(Self.or(settings?.hotkey) ?? "—").font(.display(28)).foregroundStyle(look.ink.color).padding(.vertical, 6)
                note("Set on the PC.")
            }
            Setting("Recordings go to") {
                Text(Self.or(settings?.recordingRoot) ?? "—").font(.callout).foregroundStyle(look.ink.color).padding(.vertical, 8)
                note("Set on the PC.")
            }
        }
    }

    private var storage: some View {
        VStack(alignment: .leading, spacing: 0) {
            Toggle(isOn: Binding(get: { settings?.offloadAuto ?? false }, set: { model.setSetting("offload.auto", $0) })) {
                Text("Copy finished clips to \(target)").font(.display(26)).foregroundStyle(look.ink.color)
            }
            .toggleStyle(SquareSwitch())
            .padding(.top, 22)
            note("Nebula checks every copy matches before it removes the one on the PC.").padding(.top, 6).padding(.bottom, 20)
            Hairline()
            Setting("Keep the game list the same on every PC") {
                Choice(options: [("none", "Off"), ("onedrive", "OneDrive")], chosen: settings?.syncProvider ?? "none",
                       font: .display(24, .regular)) { model.setSetting("gameListSync.provider", $0) }
                if let path = Self.or(settings?.syncPath) { note(path) }
            }
            if let session = model.studio?.session, let free = session.storageFreeBytes {
                Setting("Room on the recording drive") {
                    Text("\(StudioFormat.bytes(free)) free").font(.display(28)).foregroundStyle(look.ink.color).padding(.vertical, 6)
                }
            }
        }
    }

    private var pc: some View {
        VStack(alignment: .leading, spacing: 0) {
            Text(model.studioHost)
                .font(.display(54))
                .foregroundStyle(look.ink.color)
                .lineLimit(2)
                .minimumScaleFactor(0.6)
                .padding(.top, 34)
                .accessibilityAddTraits(.isHeader)
            VStack(spacing: 0) {
                Fact("Nebula", model.link == .online ? "Connected" : "Not answering")
                Fact("OBS", model.link != .online ? "—" : model.studio?.obsConnected == true ? "Open" : "Not open")
                Fact("Tailscale", settings?.tailscale == true ? "Connected" : "—")
                Fact("Moonlight on the PC", settings?.moonlightInstalled == true ? "Installed" : "—")
            }
            .padding(.top, 12)
            ConnectionView(title: "Pair another PC").padding(.top, 44)
        }
    }

    private var appearance: some View {
        VStack(alignment: .leading, spacing: 0) {
            Setting("The black hole") {
                Choice(options: [(false, "Moves slowly"), (true, "Stays still")], chosen: model.prefs.still,
                       font: .display(24, .regular)) { still in model.updatePrefs { $0.still = still } }
                note("It also holds still in Low Power Mode, when the phone is hot, and with Reduce Motion on.")
            }
            Toggle(isOn: Binding(get: { model.prefs.gameArt }, set: { on in model.updatePrefs { $0.gameArt = on } })) {
                Text("Show the game’s own picture").font(.display(26)).foregroundStyle(look.ink.color)
            }
            .toggleStyle(SquareSwitch())
            .padding(.top, 24)
        }
    }

    private var updates: some View {
        VStack(alignment: .leading, spacing: 0) {
            VStack(spacing: 0) {
                Fact("Nebula on the PC", Self.or(settings?.appVersion) ?? "—")
                if let next = Self.or(settings?.updateAvailable) { Fact("Ready to install", next) }
                Fact("This app", Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? "—")
            }
            .padding(.top, 12)
            note("Nebula updates itself on the PC. This app is replaced by installing a newer IPA.").padding(.top, 14)
        }
    }

    private func note(_ text: String) -> some View {
        Text(text).font(.footnote).foregroundStyle(look.mute.color).fixedSize(horizontal: false, vertical: true)
    }
}

/// A question in small words and its answer in big ones.
private struct Setting<Content: View>: View {
    let name: String
    let content: Content
    @Environment(\.look) private var look

    init(_ name: String, @ViewBuilder content: () -> Content) { (self.name, self.content) = (name, content()) }

    var body: some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(name).font(.callout).foregroundStyle(look.ink2.color)
            content
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.top, 20)
        .padding(.bottom, 14)
        .overlay(alignment: .bottom) { Hairline() }
    }
}

/// A number of seconds. Taps are gathered up and sent once; if the PC refuses,
/// the number goes back to what it last agreed to.
private struct Stepped: View {
    let name: String
    /// Nil until the PC has told us.
    let value: Int?
    let range: ClosedRange<Int>
    var zero: String?
    let write: (Int, @escaping (Bool) -> Void) -> Void
    @Environment(\.look) private var look
    @State private var draft: Int?
    @State private var confirmed: Int?
    @State private var sending: Task<Void, Never>?
    @State private var turn = 0
    private let step = 5

    var body: some View {
        Setting(name) {
            HStack(spacing: 0) {
                Text(shown).font(.display(34)).monospacedDigit().foregroundStyle(look.ink.color)
                Spacer()
                button("−", "Less", -1)
                button("+", "More", 1)
            }
        }
        .onAppear { (draft, confirmed) = (value, value) }
        .onChange(of: value) { _, next in
            confirmed = next
            // A number still being tapped in is not overwritten by an older one.
            if sending == nil { draft = next }
        }
        .onDisappear {
            // Leaving at once must not lose the last tap.
            guard let waiting = sending, let draft, draft != confirmed else { return }
            waiting.cancel()
            write(draft) { _ in }
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(name)
        .accessibilityValue(shown)
        .accessibilityAdjustableAction { bump($0 == .increment ? 1 : -1) }
    }

    private var shown: String {
        guard let draft else { return "—" }
        return draft == 0 ? zero ?? "0 s" : "\(draft) s"
    }

    private func button(_ sign: String, _ word: String, _ way: Int) -> some View {
        Button { bump(way) } label: {
            Text(sign).font(.display(34)).foregroundStyle(look.p4).frame(width: 52, height: 48)
        }
        .buttonStyle(Press())
        .accessibilityLabel(word)
    }

    /// To the next whole step, so a value set on the PC is never rounded unasked.
    private func bump(_ way: Int) {
        guard let current = draft else { return }
        let raw = way > 0 ? (current / step + 1) * step : ((current + step - 1) / step - 1) * step
        let next = min(range.upperBound, max(range.lowerBound, raw))
        guard next != current else { return }
        draft = next
        turn += 1
        let mine = turn
        sending?.cancel()
        sending = Task { @MainActor in
            try? await Task.sleep(nanoseconds: 600_000_000)
            guard !Task.isCancelled else { return }
            sending = nil
            write(next) { taken in
                if !taken, mine == turn { draft = confirmed }
            }
        }
    }
}

private struct KeepAlive: View {
    let apps: [String]
    let update: ([String]) -> Void
    @Environment(\.look) private var look
    @State private var adding = false
    @State private var draft = ""

    var body: some View {
        Setting("Keep recording while these make sound") {
            VStack(alignment: .leading, spacing: 0) {
                ForEach(apps, id: \.self) { app in
                    HStack {
                        Text(app).font(.body).foregroundStyle(look.ink.color).lineLimit(1).truncationMode(.middle)
                        Spacer()
                        WordButton("Remove") { update(apps.filter { $0 != app }) }.accessibilityLabel("Remove \(app)")
                    }
                }
                if adding {
                    Field(name: "Program", text: $draft, hint: "Discord.exe")
                    HStack(spacing: 24) {
                        WordButton("Add", strong: true) {
                            let name = draft.trimmingCharacters(in: .whitespacesAndNewlines)
                            guard !name.isEmpty else { return }
                            if !apps.contains(name) { update(apps + [name]) }
                            (draft, adding) = ("", false)
                        }
                        WordButton("Cancel") { (draft, adding) = ("", false) }
                    }
                } else {
                    WordButton("Add a program", strong: true) { adding = true }
                }
            }
        }
    }
}
