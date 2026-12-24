import ActivityKit
import AVFoundation
import Foundation
import UIKit
import WidgetKit

enum PhoneTab: String, CaseIterable, Identifiable {
    case now = "Now"
    case clips = "Clips"
    case games = "Games"
    case remote = "Remote"

    var id: String { rawValue }
    /// The word on screen. "Now" stays the name in links already sent out.
    var title: String { self == .now ? "Session" : rawValue }
    var icon: String { title.lowercased() }
}

enum SettingsRoute: String, Hashable, Identifiable {
    case pc, recording, games, hotkey, sync, offload, remote, widgets, appearance, notifications, updates

    var id: String { rawValue }

    var title: String {
        switch self {
        case .pc: "Studio PC"
        case .recording: "Recording"
        case .games: "Games"
        case .hotkey: "Hotkey"
        case .sync: "Game list"
        case .offload: "Copying"
        case .remote: "Remote"
        case .widgets: "Widgets"
        case .appearance: "Look"
        case .notifications: "Notifications"
        case .updates: "Updates"
        }
    }
}

@MainActor
final class AppModel: ObservableObject {
    enum Link: Equatable {
        case unpaired
        case connecting
        case online
        case offline
    }

    @Published var link: Link = .unpaired
    @Published var studio: Studio?
    @Published var prefs = PhonePrefs()
    @Published var notice: String?
    @Published var toastText: String?
    @Published var hostField = ""
    @Published var portField = "8770"
    @Published var tokenField = ""
    @Published var settingsPresented = false
    @Published var lastSeen: Date?
    @Published var bitrate: [Double] = []
    @Published var fpsSamples: [Double] = []
    @Published var listed: [Clip]?
    @Published var savedFlash = false
    @Published var undoNote: String?
    @Published var classifyID: String?
    @Published var playback = false
    @Published var trimming = false
    @Published var requestedTab: PhoneTab?
    @Published var clipRoute: String?
    @Published var folderRoute: String?
    @Published var settingsRoute: SettingsRoute?
    @Published var active = true
    /// Low on battery or hot: nothing needs to move.
    @Published var resting = false
    @Published var addGame = false
    @Published var confirmStop = false
    /// A pairing code that was scanned or pasted, waiting for a yes.
    @Published var pairOffer: StudioEndpoint?

    private let client = AgentClient()
    private var endpoint: StudioEndpoint?
    private var dropGeneration = 0
    private var toastGeneration = 0
    private var undoGeneration = 0
    private var savedGeneration = 0
    private var undoExe: String?
    private var undoWasGame = false
    private var classifyInFlight: Set<String> = []
    private var resolvedPending: [String: Date] = [:]
    private var resolvedExes: [String: Date] = [:]
    private let resolvedHold: TimeInterval = 30
    private var clockOffset: TimeInterval = 0
    private let cacheURL: URL
    private let prefsURL: URL
    private var wantsStats = false
    private var listing = 0
    private var listingGame: String?
    private var widgetsShow = ""

    init() {
        let base = (try? FileManager.default.url(
            for: .applicationSupportDirectory,
            in: .userDomainMask,
            appropriateFor: nil,
            create: true
        )) ?? FileManager.default.temporaryDirectory
        cacheURL = base.appendingPathComponent("nebula-studio.json")
        prefsURL = base.appendingPathComponent("nebula-phone-prefs.json")
        prefs = PhonePrefs.load(prefsURL)
        studio = Self.readCache(cacheURL)
        client.onEvent = { [weak self] type, data in self?.apply(type, data) }
        client.onRejected = { [weak self] in self?.reject() }
        client.onDrop = { [weak self] in self?.noteDrop() }
        client.onRecovered = { [weak self] in self?.noteRecovered() }
        EndpointStore.share()
        if let saved = EndpointStore.load() {
            endpoint = saved
            hostField = saved.host
            portField = String(saved.port)
            link = .connecting
            client.start(saved)
            armOfflineTimer()
        }
        #if DEBUG
        applyDemoLaunch()
        #endif
    }

    #if DEBUG
    /// CI screenshots pick a screen by launch environment (ios/ci/shots.sh).
    private func applyDemoLaunch() {
        let env = ProcessInfo.processInfo.environment
        guard let tab = env["NEBULA_DEMO_TAB"], !tab.isEmpty else { return }
        Task { @MainActor in
            for _ in 0..<240 where self.studio == nil && tab != "pair" { try? await Task.sleep(nanoseconds: 250_000_000) }
            try? await Task.sleep(nanoseconds: 1_000_000_000)
            defer {
                Task { @MainActor in
                    try? await Task.sleep(nanoseconds: 6_000_000_000)
                    try? Data().write(to: FileManager.default.temporaryDirectory.appendingPathComponent("ready"))
                }
            }
            if tab == "settings" { self.settingsPresented = true }
            if let route = SettingsRoute(rawValue: tab), tab != "games", tab != "remote" {
                self.settingsRoute = route
                self.settingsPresented = true
            }
            if tab == "clip" {
                self.clipRoute = self.studio?.clips.first?.id
                return
            }
            if tab == "folder" {
                self.folderRoute = self.studio?.clips.first?.game.id
                return
            }
            if tab == "classify" {
                self.requestedTab = .games
                self.classifyID = self.studio?.pending.first?.id
                return
            }
            if tab == "pair" { self.unpair() }
            if let page = PhoneTab(rawValue: tab.capitalized) { self.requestedTab = page }
        }
    }
    #endif

    var hasSavedToken: Bool { endpoint != nil }

    /// The PC this snapshot came from. Falls back to the old label until a
    /// host row arrives, so an offline cache still has a name.
    var studioHost: String {
        let named = studio?.peers.first { $0.isHost }?.name
        if let named, !named.isEmpty { return named }
        return "Studio PC"
    }
    var controlsEnabled: Bool { link == .online && studio?.obsConnected != false }
    var pendingApp: PendingApp? { studio?.pending.first { $0.id == classifyID } }

    func elapsed(at now: Date) -> TimeInterval {
        guard let session = studio?.session, let started = session.startedAt else { return 0 }
        let end: Date
        if session.state == "paused", let paused = session.pausedAt {
            end = paused
        } else {
            end = now.addingTimeInterval(-clockOffset)
        }
        return max(0, end.timeIntervalSince(started) - session.pausedTotal)
    }

    func request(_ path: String, timeout: TimeInterval = 15) -> URLRequest? {
        endpoint?.request(path, timeout: timeout)
    }

    var pairingCode: String? { endpoint?.pairingCode }

    /// A finished recording, converted by the PC as it plays.
    func streamAsset(_ id: String) -> AVURLAsset? {
        guard let endpoint, let url = endpoint.url("http", "/v1/clip/\(id)/index.m3u8") else { return nil }
        return AVURLAsset(url: url, options: ["AVURLAssetHTTPHeaderFieldsKey": endpoint.headers])
    }

    /// One MP4 of a recording, or of the seconds in `part`, in this phone's
    /// temporary folder. The PC converts it first, so this can take minutes.
    func video(_ id: String, part: ClosedRange<Double>? = nil) async throws -> URL {
        let name = part.map { "part-\(Int($0.lowerBound * 1000))-\(Int($0.upperBound * 1000)).mp4" } ?? "video.mp4"
        guard let request = request("/v1/clip/\(id)/\(name)", timeout: 640) else { throw StudioProblem.unpaired }
        UIApplication.shared.isIdleTimerDisabled = true
        defer { UIApplication.shared.isIdleTimerDisabled = false }
        guard let (file, reply) = try? await URLSession.shared.download(for: request) else { throw StudioProblem.unreachable }
        guard (reply as? HTTPURLResponse)?.statusCode == 200 else {
            let said = (try? Data(contentsOf: file)).flatMap { try? JSONDecoder().decode([String: String].self, from: $0) }
            throw StudioProblem.refused(said?["problem"] ?? "The PC couldn’t send that video.")
        }
        let staged = FileManager.default.temporaryDirectory.appendingPathComponent("Nebula \(UUID().uuidString.prefix(8)).mp4")
        try FileManager.default.moveItem(at: file, to: staged)
        return staged
    }

    func connectFromFields() {
        let result = EndpointDraft.make(
            hostField: hostField,
            portField: portField,
            token: tokenField,
            keepToken: endpoint?.token
        )
        switch result {
        case let .failure(message):
            notice = message
        case let .success(next):
            pair(next)
        }
    }

    func pair(_ next: StudioEndpoint) {
        if let problem = EndpointStore.save(next) {
            notice = problem
            return
        }
        if next.host != endpoint?.host {
            studio = nil
            lastSeen = nil
        }
        tokenField = ""
        notice = nil
        endpoint = next
        hostField = next.host
        portField = String(next.port)
        settingsPresented = false
        link = .connecting
        client.start(next)
        armOfflineTimer()
        WidgetCenter.shared.reloadAllTimelines()
    }

    /// iOS shows no prompt from underneath an open sheet, so close it first.
    private func overSheets(_ show: @escaping (AppModel) -> Void) {
        guard settingsPresented || addGame || classifyID != nil else {
            show(self)
            return
        }
        settingsPresented = false
        addGame = false
        classifyID = nil
        Task { @MainActor in
            try? await Task.sleep(nanoseconds: 700_000_000)
            show(self)
        }
    }

    /// `text` is what a paste button was given. Nothing is saved until the
    /// person agrees to the address.
    func offerPairing(_ text: String) {
        if let offer = EndpointDraft.parse(text) {
            notice = nil
            overSheets { $0.pairOffer = offer }
        } else {
            notice = "That isn’t a Nebula pairing code."
        }
    }

    func unpair() {
        dropGeneration += 1
        client.stop()
        EndpointStore.delete()
        endpoint = nil
        tokenField = ""
        link = .unpaired
        notice = nil
        settingsPresented = false
        endActivity()
        FeedCache.clear()
        WidgetCenter.shared.reloadAllTimelines()
    }

    func setActive(_ value: Bool) {
        if value, !active { client.wake() }
        if !value, active { WidgetCenter.shared.reloadAllTimelines() }
        active = value
        if value, classifyID == nil, !playback, !trimming {
            classifyID = nextPending(after: nil)?.id
        }
    }

    func watchStats(_ on: Bool) {
        wantsStats = on
        guard link == .online else { return }
        client.send(on ? "stats.subscribe" : "stats.unsubscribe")
    }

    func command(_ type: String, _ data: [String: Any] = [:], saved: Bool = false, done: ((Bool) -> Void)? = nil) {
        guard link == .online else {
            toast("Studio PC is offline.")
            done?(false)
            return
        }
        client.send(type, data: data) { [weak self] result in
            guard let self else { return }
            switch result {
            case let .failure(message):
                if type == "session.start", message.localizedCaseInsensitiveContains("foreground") {
                    self.toast("No game in the foreground on Studio PC")
                } else {
                    self.toast(message)
                }
                done?(false)
            case let .success(payload):
                if saved { self.flashSaved() }
                done?(true)
            }
        }
    }

    func session(_ type: String) {
        guard var studio, link == .online else {
            toast("Studio PC is offline.")
            return
        }
        if studio.obsConnected == false {
            toast("OBS isn’t connected on Studio PC")
            return
        }
        let before = studio
        var data: [String: Any] = [:]
        if type == "session.stop", let started = studio.session.startedAt {
            // The PC refuses if a different recording is running by then.
            data["startedAt"] = started.formatted(.iso8601)
        }
        if type == "session.pause" {
            studio.session.state = "paused"
            studio.session.pausedAt = Date().addingTimeInterval(-clockOffset)
        } else if type == "session.resume" {
            studio.session.state = "recording"
            studio.session.pausedAt = nil
        } else if type == "session.stop" {
            studio.session.state = "idle"
            studio.session.game = nil
        }
        if type != "session.start" {
            self.studio = studio
        }
        client.send(type, data: data) { [weak self] result in
            guard let self else { return }
            if case let .failure(message) = result {
                self.studio?.session = before.session
                if type == "session.start", message.localizedCaseInsensitiveContains("foreground") {
                    self.toast("No game in the foreground on Studio PC")
                } else {
                    self.toast(message)
                }
            }
        }
    }

    func classify(_ item: PendingApp, isGame: Bool, capture: String) {
        let pendingID = item.id
        guard !classifyInFlight.contains(pendingID) else { return }
        classifyInFlight.insert(pendingID)
        command("app.classify", ["pendingId": pendingID, "isGame": isGame, "capture": isGame ? capture : "default"]) { [weak self] ok in
            guard let self else { return }
            self.classifyInFlight.remove(pendingID)
            guard ok else { return }
            let name = Self.pretty(item.exe)
            self.undoExe = item.exe
            self.undoWasGame = isGame
            self.undoNote = isGame ? "\(name) added — it’ll record" : "\(name) marked not a game"
            self.armUndo()
            // The answer is final on this phone: drop the row now rather than
            // waiting for app.resolved, and close the sheet (the old code
            // re-pointed it at pending.first, which was still this item).
            self.resolvedPending[pendingID] = Date()
            self.resolvedExes[item.exe.lowercased()] = Date()
            self.studio?.pending.removeAll { $0.id == pendingID || $0.exe == item.exe }
            self.advanceClassify(from: pendingID)
        }
    }

    /// True while a just-answered id may still be echoed back by a stale
    /// snapshot or a late app.pending event.
    private func recentlyResolved(_ id: String) -> Bool {
        let now = Date()
        resolvedPending = resolvedPending.filter { now.timeIntervalSince($0.value) < resolvedHold }
        return resolvedPending[id] != nil
    }

    /// Same, for a pending row: matches by id, or by exe when the PC
    /// re-announces the same app under a fresh id.
    private func recentlyAnswered(_ item: PendingApp) -> Bool {
        let now = Date()
        resolvedExes = resolvedExes.filter { now.timeIntervalSince($0.value) < resolvedHold }
        return recentlyResolved(item.id) || resolvedExes[item.exe.lowercased()] != nil
    }

    /// The next app still waiting for an answer, never one just answered.
    private func nextPending(after id: String?) -> PendingApp? {
        return studio?.pending.first { $0.id != id && !recentlyAnswered($0) }
    }

    /// An answered sheet moves on to the next pending app instead of being
    /// left on a row that no longer exists (spec §9.6). With nothing left,
    /// or while playback/trim owns the screen, it just closes.
    private func advanceClassify(from id: String) {
        guard classifyID == id else { return }
        if active, !playback, !trimming, let next = nextPending(after: id) {
            classifyID = next.id
        } else {
            classifyID = nil
        }
    }

    func reclassify(exe: String, isGame: Bool) {
        command("app.reclassify", ["exe": exe, "isGame": isGame])
    }

    func undoClassify() {
        guard let exe = undoExe else { return }
        command("app.reclassify", ["exe": exe, "isGame": !undoWasGame])
        undoNote = nil
        undoExe = nil
    }

    func setCapture(_ game: Game, _ capture: String) {
        command("game.setCapture", ["gameId": game.id, "capture": capture])
    }

    /// `done(false)` means the PC refused (or was unreachable): the caller
    /// must put its control back to the last value the server confirmed.
    func setSetting(_ key: String, _ value: Any, done: ((Bool) -> Void)? = nil) {
        command("settings.set", ["key": key, "value": value], saved: true, done: done)
    }

    func refreshClips(query: String, gameId: String?) {
        let trimmed = query.trimmingCharacters(in: .whitespacesAndNewlines)
        listing += 1
        listingGame = gameId
        guard link == .online, !trimmed.isEmpty || gameId != nil else {
            listed = nil
            return
        }
        var data: [String: Any] = [:]
        if !trimmed.isEmpty { data["query"] = trimmed }
        if let gameId { data["gameId"] = gameId }
        nextPage(data, [], listing)
    }

    /// A folder closing, unless another one has already asked for its own.
    func forgetClips(of gameId: String) {
        if listingGame == gameId { refreshClips(query: "", gameId: nil) }
    }

    /// The PC sends a long list fifty at a time.
    private func nextPage(_ data: [String: Any], _ before: [Clip], _ mine: Int) {
        client.send("clips.list", data: data) { [weak self] result in
            // A newer question has been asked since; this answer is not wanted.
            guard let self, mine == self.listing else { return }
            switch result {
            case let .failure(message):
                self.toast(message)
            case let .success(payload):
                let rows = payload["clips"] as? [Any] ?? []
                let clips = before + rows.compactMap { StudioJSON.clip($0) }
                self.listed = clips
                guard let cursor = payload["nextCursor"] as? String, !rows.isEmpty, clips.count < 5000 else { return }
                var data = data
                data["cursor"] = cursor
                self.nextPage(data, clips, mine)
            }
        }
    }

    func saveReplay() {
        command("replay.save") { [weak self] ok in
            if ok { self?.toast("Replay saved") }
        }
    }

    func mark() {
        command("session.mark") { [weak self] ok in
            if ok { self?.toast("Marked") }
        }
    }

    /// Opens Moonlight on this phone first. A slow or offline Studio PC must
    /// not stand between the tap and the app.
    func stream(openMoonlight: @escaping () -> Void) {
        openMoonlight()
        client.send("remote.stream")
    }

    func updatePrefs(_ edit: (inout PhonePrefs) -> Void) {
        edit(&prefs)
        prefs.save(prefsURL)
    }

    func toast(_ text: String) {
        toastGeneration += 1
        let generation = toastGeneration
        toastText = text
        Task { @MainActor in
            try? await Task.sleep(nanoseconds: 2_600_000_000)
            guard generation == self.toastGeneration else { return }
            self.toastText = nil
        }
    }

    func open(_ url: URL) {
        guard url.scheme == "nebula" else { return }
        let host = url.host ?? ""
        let piece = url.path.split(separator: "/").first.map(String.init)
        switch host {
        case "now":
            requestedTab = .now
            if piece == "pause" {
                session(studio?.session.state == "paused" ? "session.resume" : "session.pause")
            } else if piece == "stop", studio?.session.recording == true {
                overSheets { $0.confirmStop = true }
            }
        case "pair":
            offerPairing(url.absoluteString)
        case "games":
            requestedTab = .games
        case "clip":
            // The shell picks the tab: asking for one here as well races it.
            overSheets { $0.clipRoute = piece }
        case "pending":
            requestedTab = .games
            classifyID = piece
        case "settings":
            settingsPresented = true
            if let piece, let route = SettingsRoute(rawValue: piece) {
                settingsRoute = route
            }
        default:
            break
        }
    }

    private func apply(_ type: String, _ data: [String: Any]) {
        switch type {
        case "snapshot":
            var next = StudioJSON.studio(data)
            next.stats = studio?.stats
            if let server = next.serverNow {
                clockOffset = Date().timeIntervalSince(server)
            }
            next.pending.removeAll { recentlyAnswered($0) }
            studio = next
            cache()
            syncActivity()
            // The PC forgets who wanted live numbers when a connection drops.
            if wantsStats, active { client.send("stats.subscribe") }
        case "session":
            studio?.session = StudioJSON.session(data)
            cache()
            syncActivity()
        case "stats":
            let audio = data["audio"] as? [String: Any]
            studio?.stats = Stats(
                bitrateMbps: StudioJSON.number(data["bitrateMbps"]),
                droppedFrames: StudioJSON.number(data["droppedFrames"]).map { Int($0) },
                captureFps: StudioJSON.number(data["captureFps"]).map { Int($0.rounded()) },
                gpuTempC: StudioJSON.number(data["gpuTempC"]).map { Int($0) },
                gpuLoad: StudioJSON.number(data["gpuLoad"]).map { Int($0) },
                encoderLoad: StudioJSON.number(data["encoderLoad"]).map { Int($0) },
                bytesWritten: StudioJSON.number(data["bytesWritten"]).map { Int64($0) },
                audio: audio == nil ? nil : AudioLevels(
                    game: StudioJSON.number(audio?["game"]),
                    mic: StudioJSON.number(audio?["mic"]),
                    chat: StudioJSON.number(audio?["chat"])
                )
            )
            if let rate = studio?.stats?.bitrateMbps {
                bitrate.append(rate)
                if bitrate.count > 28 { bitrate.removeFirst(bitrate.count - 28) }
            }
            if let frames = studio?.stats?.captureFps {
                fpsSamples.append(Double(frames))
                if fpsSamples.count > 28 { fpsSamples.removeFirst(fpsSamples.count - 28) }
            }
        case "app.pending":
            if let item = StudioJSON.pending(data), !recentlyAnswered(item) {
                studio?.pending.removeAll { $0.id == item.id }
                studio?.pending.insert(item, at: 0)
                if active, !playback, !trimming, classifyID == nil {
                    classifyID = item.id
                }
            }
        case "app.resolved":
            if let id = data["id"] as? String {
                studio?.pending.removeAll { $0.id == id || $0.exe == id }
                advanceClassify(from: id)
            }
        case "clip.added":
            if let clip = StudioJSON.clip(data) {
                studio?.clips.removeAll { $0.id == clip.id }
                studio?.clips.insert(clip, at: 0)
                cache()
                WidgetCenter.shared.reloadAllTimelines()
            }
        case "clip.updated":
            if let clip = StudioJSON.clip(data), let index = studio?.clips.firstIndex(where: { $0.id == clip.id }) {
                studio?.clips[index] = clip
                cache()
            }
        case "clip.removed":
            if let id = data["id"] as? String {
                studio?.clips.removeAll { $0.id == id }
                cache()
            }
        case "games":
            studio?.games = (data["games"] as? [Any] ?? []).compactMap { StudioJSON.game($0) }
            studio?.nonGames = (data["nonGames"] as? [Any] ?? []).compactMap { StudioJSON.nonGame($0) }
            cache()
        case "settings":
            studio?.settings = StudioJSON.settings(data)
            cache()
        case "peers":
            if let rows = data["peers"] as? [Any] {
                studio?.peers = rows.compactMap { StudioJSON.peer($0) }
            }
        case "obs":
            if let connected = data["connected"] as? Bool {
                studio?.obsConnected = connected
            }
        default:
            break
        }
    }

    private func flashSaved() {
        savedGeneration += 1
        let generation = savedGeneration
        savedFlash = true
        Task { @MainActor in
            try? await Task.sleep(nanoseconds: 1_500_000_000)
            guard generation == self.savedGeneration else { return }
            self.savedFlash = false
        }
    }

    private func armUndo() {
        undoGeneration += 1
        let generation = undoGeneration
        Task { @MainActor in
            try? await Task.sleep(nanoseconds: 8_000_000_000)
            guard generation == self.undoGeneration else { return }
            self.undoNote = nil
            self.undoExe = nil
        }
    }

    private func reject() {
        dropGeneration += 1
        client.stop()
        link = .unpaired
        notice = "The PC didn’t accept this phone. Pair again."
        settingsPresented = false
    }

    private func noteDrop() {
        guard link != .unpaired else { return }
        link = .connecting
        armOfflineTimer()
    }

    private func noteRecovered() {
        dropGeneration += 1
        link = .online
        lastSeen = Date()
    }

    private func armOfflineTimer() {
        dropGeneration += 1
        let generation = dropGeneration
        Task { @MainActor in
            try? await Task.sleep(nanoseconds: 3_000_000_000)
            guard generation == self.dropGeneration, self.link == .connecting else { return }
            self.link = .offline
        }
    }

    private func cache() {
        guard let studio, let data = try? JSONEncoder().encode(studio) else { return }
        try? data.write(to: cacheURL, options: .atomic)
    }

    private static func readCache(_ url: URL) -> Studio? {
        guard let data = try? Data(contentsOf: url) else { return nil }
        return try? JSONDecoder().decode(Studio.self, from: data)
    }

    private static func pretty(_ exe: String) -> String {
        exe.lowercased().hasSuffix(".exe") ? String(exe.dropLast(4)) : exe
    }

    private func syncActivity() {
        guard let session = studio?.session else { return }
        let shows = "\(session.state) \(session.game?.id ?? "") \(session.pausedTotal) \(session.canSaveReplay)"
        if shows != widgetsShow {
            widgetsShow = shows
            WidgetCenter.shared.reloadAllTimelines()
        }
        guard session.recording else {
            endActivity()
            return
        }
        let known = session.startedAt != nil
        let now = elapsed(at: Date())
        let content = LiveCard.content(RecordingActivity.ContentState(
            state: session.state,
            game: session.game?.name ?? studioHost,
            output: session.output.line,
            clockStart: Date().addingTimeInterval(known ? -now : 0),
            frozen: !known ? "—" : (session.state == "paused" ? StudioFormat.clock(now) : nil),
            replay: session.canSaveReplay,
            seen: Date()
        ))
        if let current = Activity<RecordingActivity>.activities.first {
            Task { await current.update(content) }
            return
        }
        guard ActivityAuthorizationInfo().areActivitiesEnabled else { return }
        _ = try? Activity.request(attributes: RecordingActivity(name: "Nebula"), content: content, pushType: nil)
    }

    private func endActivity() {
        Task { await LiveCard.end() }
    }
}
