import SwiftUI
import UIKit

enum ClipDest: Hashable {
    case clip(String)
    case folder(String)
}

/// What a page wants behind it.
@MainActor
final class Stage: ObservableObject {
    @Published var clipGame: String?
    @Published var game: String?
}

struct ShellView: View {
    @EnvironmentObject private var model: AppModel
    @Environment(\.scenePhase) private var phase
    @Environment(\.calm) private var calm
    @StateObject private var stage = Stage()
    @State private var tab: PhoneTab = .now
    @State private var nowPath: [ClipDest] = []
    @State private var clipsPath: [ClipDest] = []

    var body: some View {
        let shown = backdrop
        let look = Look.wearing(shown.colour, recording: model.studio?.session.recording == true)
        ZStack(alignment: .bottom) {
            Backdrop(place: shown.place, reference: model.prefs.gameArt ? shown.reference : nil, focus: shown.focus, words: shown.words)
            page
                .safeAreaInset(edge: .bottom, spacing: 0) { Color.clear.frame(height: 62) }
                .opacity(model.link == .connecting ? 0.55 : 1)
            GroundFade(edge: .bottom, solid: 78)
                .opacity(model.trimming ? 0 : 1)
            VStack(spacing: 6) {
                if let toast = model.toastText { ToastLine(text: toast).transition(.opacity) }
                PageBar(tab: tab, settings: model.settingsPresented, pending: model.studio?.pending.count ?? 0, pick: pick)
            }
        }
        .environment(\.look, look)
        .environmentObject(stage)
        .animation(calm ? nil : .easeInOut(duration: 0.35), value: tab)
        .animation(calm ? nil : .easeInOut(duration: 0.35), value: model.settingsPresented)
        .animation(calm ? nil : .easeInOut(duration: 0.3), value: path)
        .animation(calm ? nil : .easeInOut(duration: 0.2), value: model.toastText)
        .ignoresSafeArea(.keyboard, edges: .bottom)
        .onChange(of: model.requestedTab) { _, next in
            guard let next else { return }
            model.settingsPresented = false
            tab = next
            model.requestedTab = nil
        }
        .onChange(of: model.clipRoute) { _, id in
            guard let id else { return }
            model.settingsPresented = false
            if tab == .now, model.requestedTab == nil {
                nowPath = [.clip(id)]
            } else {
                tab = .clips
                if clipsPath.last != .clip(id) { clipsPath.append(.clip(id)) }
            }
            model.clipRoute = nil
        }
        .onChange(of: model.folderRoute) { _, id in
            guard let id else { return }
            model.settingsPresented = false
            tab = .clips
            clipsPath = [.folder(id)]
            model.folderRoute = nil
        }
        .onChange(of: watching) { _, on in model.watchStats(on) }
        .onChange(of: phase) { _, now in
            model.setActive(now == .active)
            model.watchStats(watching)
        }
        .onAppear { model.watchStats(watching) }
        .sheet(item: Binding(get: { model.pendingApp }, set: { model.classifyID = $0?.id })) { item in
            ClassifySheet(item: item).sheetGround(look, calm)
        }
        .sheet(isPresented: $model.addGame) {
            AddGameSheet().sheetGround(look, calm).presentationDetents([.medium, .large])
        }
        .confirmationDialog("Stop recording?", isPresented: $model.confirmStop, titleVisibility: .visible) {
            Button("Stop recording", role: .destructive) { model.session("session.stop") }
            Button("Keep recording", role: .cancel) {}
        } message: {
            Text("The recording so far is kept. A new one starts from zero.")
        }
    }

    private var path: [ClipDest] { tab == .now ? nowPath : tab == .clips ? clipsPath : [] }
    private var watching: Bool { tab == .now && nowPath.isEmpty && !model.settingsPresented && phase == .active }

    private func pick(_ next: PhoneTab?) {
        guard let next else {
            model.settingsPresented = true
            return
        }
        // Pressing the page you are on goes back to its start.
        if next == tab, !model.settingsPresented {
            nowPath = next == .now ? [] : nowPath
            clipsPath = next == .clips ? [] : clipsPath
        }
        model.settingsPresented = false
        tab = next
    }

    private func back() {
        if tab == .now { _ = nowPath.popLast() } else { _ = clipsPath.popLast() }
    }

    /// Clips and Games stay alive behind the rest, so they keep their place.
    @ViewBuilder private var page: some View {
        let settings = model.settingsPresented
        ZStack {
            SessionView().shown(tab == .now && nowPath.isEmpty && !settings)
            ClipsView(open: { clipsPath.append($0) }).shown(tab == .clips && clipsPath.isEmpty && !settings)
            GamesView().shown(tab == .games && !settings)
            RemoteView().shown(tab == .remote && !settings)
            if settings { SettingsView().transition(.opacity) }
            // The folder stays under an opened clip, so going back keeps its place.
            ForEach(path, id: \.self) { step in
                Group {
                    switch step {
                    case let .clip(id): ClipDetailView(id: id, back: back)
                    case let .folder(id): FolderView(gameID: id, back: back, open: { clipsPath.append($0) })
                    }
                }
                .overlay(alignment: .leading) { BackSwipe(back: back) }
                .shown(step == path.last && !settings)
                .transition(.opacity)
            }
        }
    }

    // MARK: - What is behind the page

    private struct Behind {
        var place: Backdrop.Place
        var reference: String?
        var focus = CGPoint(x: 0.5, y: 0.4)
        var colour: [Int]?
        var words: CGFloat = 0.38
    }

    private var backdrop: Behind {
        let studio = model.studio
        let live = studio?.session.game?.id ?? studio?.session.lastSession?.game.id
        if model.settingsPresented { return behind(live, .settings, art: false) }
        switch path.last {
        case let .clip(id):
            return behind((studio?.clips.first { $0.id == id } ?? model.listed?.first { $0.id == id })?.game.id, .clip, art: false)
        case let .folder(id):
            return behind(id, .folder, words: 0.2)
        case nil:
            break
        }
        switch tab {
        case .now: return behind(live, .session)
        case .clips: return behind(stage.clipGame, .clips)
        case .games: return behind(stage.game, .games)
        case .remote: return behind(live, .remote)
        }
    }

    private func behind(_ id: String?, _ place: Backdrop.Place, art: Bool = true, words: CGFloat = 0.38) -> Behind {
        guard let game = model.studio?.games.first(where: { $0.id == id }) else { return Behind(place: place) }
        var out = Behind(place: place, colour: game.coverColour, words: words)
        if art {
            out.reference = game.coverURL ?? model.studio?.newestStill(of: game.id)
            if game.coverURL != nil, let at = game.coverFocus, at.count == 2 { out.focus = CGPoint(x: at[0], y: at[1]) }
        }
        return out
    }
}

extension Studio {
    func newestStill(of game: String) -> String? { clips.first { $0.game.id == game && $0.thumbnailURL != nil }?.thumbnailURL }

    /// Games newest first, by their last clip or the last time they were played.
    var gamesByRecent: [Game] {
        var newest: [String: Date] = [:]
        for clip in clips {
            guard let at = clip.createdAt else { continue }
            newest[clip.game.id] = max(newest[clip.game.id] ?? .distantPast, at)
        }
        func when(_ game: Game) -> Date { max(newest[game.id] ?? .distantPast, game.lastPlayed ?? .distantPast) }
        return games.sorted {
            let (left, right) = (when($0), when($1))
            return left == right ? $0.name < $1.name : left > right
        }
    }
}

private extension View {
    func shown(_ on: Bool) -> some View { modifier(Shown(on: on)) }
}

/// Pages out of sight keep their place but nothing on them moves.
private struct Shown: ViewModifier {
    let on: Bool
    @Environment(\.calm) private var calm

    func body(content: Content) -> some View {
        content
            .environment(\.calm, calm || !on)
            .opacity(on ? 1 : 0)
            .allowsHitTesting(on)
            .accessibilityHidden(!on)
    }
}

extension View {
    /// Sheets do not inherit the page's colours, and get plain ground of their own.
    func sheetGround(_ look: Look, _ calm: Bool) -> some View {
        environment(\.look, look)
            .environment(\.calm, calm)
            .preferredColorScheme(.dark)
            .presentationBackground(look.ground)
            .presentationCornerRadius(12)
    }
}

/// Swiping in from the left edge goes back, as everywhere on the phone.
private struct BackSwipe: View {
    let back: () -> Void
    var body: some View {
        Color.clear.frame(width: 18).contentShape(Rectangle())
            .gesture(DragGesture(minimumDistance: 20).onEnded { if $0.translation.width > 60 { back() } })
            .accessibilityHidden(true)
    }
}

/// The black hole, with the game's own picture breaking up around it.
struct Backdrop: View {
    enum Place { case session, clips, folder, clip, games, remote, settings, pair }

    let place: Place
    var reference: String?
    var focus = CGPoint(x: 0.5, y: 0.4)
    /// How far down the words begin, as a share of the screen.
    var words: CGFloat = 0.38
    @EnvironmentObject private var model: AppModel
    @Environment(\.look) private var look
    @Environment(\.calm) private var calm
    @State private var picture: UIImage?
    @State private var shown: String?

    var body: some View {
        GeometryReader { box in
            let pose = Self.pose(place, box.size)
            ZStack {
                HoleScene(pose: pose, ramp: look.ramp, moving: moving)
                if let picture, reference != nil {
                    Dissolve(picture: picture, focus: focus, pose: pose, foot: box.size.height * (1 - words) - 90)
                        .id("\(shown ?? "") \(place)")
                        .transition(.opacity)
                }
            }
            .overlay(alignment: .bottom) {
                // Bright art must not swallow the words on it.
                LinearGradient(stops: [.init(color: look.ground.opacity(0), location: 0),
                                       .init(color: look.ground.opacity(picture == nil || reference == nil ? 0 : 0.7), location: 0.1)],
                               startPoint: .top, endPoint: .bottom)
                    .frame(height: box.size.height * (1 - words) + 40)
            }
            .animation(calm ? nil : .easeInOut(duration: 0.6), value: shown)
            .animation(calm ? nil : .easeInOut(duration: 0.6), value: place)
        }
        .background(look.ground)
        .ignoresSafeArea()
        .allowsHitTesting(false)
        .accessibilityHidden(true)
        .task(id: "\(reference ?? "") \(model.link == .online)") {
            guard let reference else {
                (picture, shown) = (nil, nil)
                return
            }
            let found = await StillStore.shared.picture(reference, model)
            guard !Task.isCancelled else { return }
            // Another game's picture must not stay up when this one has none.
            if found != nil || shown != reference { (picture, shown) = (found, found == nil ? nil : reference) }
        }
    }

    private var moving: Bool {
        model.active && !model.playback && !calm
    }

    static func pose(_ place: Place, _ size: CGSize) -> Pose {
        let (x, y, r): (CGFloat, CGFloat, CGFloat) = switch place {
        case .session: (0.36, 0.25, 62)
        case .clips: (0.74, 0.21, 44)
        case .folder: (0.56, 0.155, 26)
        case .clip: (0.56, 0.088, 17)
        case .games: (0.3, 0.2, 46)
        case .remote: (0.5, 0.27, 66)
        case .settings: (0.79, 0.187, 36)
        case .pair: (0.5, 0.2, 58)
        }
        return Pose(x: size.width * x, y: size.height * y, radius: r)
    }
}

/// Pixel pictures for the pages, with a word under the one you are on.
private struct PageBar: View {
    let tab: PhoneTab
    let settings: Bool
    let pending: Int
    let pick: (PhoneTab?) -> Void
    @Environment(\.look) private var look

    var body: some View {
        HStack(spacing: 0) {
            ForEach(PhoneTab.allCases) { item in
                button(item.title, item.icon, on: !settings && tab == item, news: item == .games && pending > 0) { pick(item) }
            }
            button("Settings", "settings", on: settings, news: false) { pick(nil) }
        }
        .padding(.horizontal, 12)
        .frame(height: 62)
    }

    private func button(_ title: String, _ icon: String, on: Bool, news: Bool, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            VStack(spacing: 5) {
                PixelIcon(name: icon, bright: on)
                    .overlay(alignment: .topTrailing) {
                        if news { Rectangle().fill(look.p4).frame(width: 6, height: 6).offset(x: 5, y: -2) }
                    }
                Text(title)
                    .font(.system(size: 12, weight: on ? .semibold : .regular))
                    .foregroundStyle(on ? look.ink.color : look.mute.color)
                    .lineLimit(1)
                    .padding(.bottom, 6)
                    .overlay(alignment: .bottom) { if on { Checker().frame(height: 4) } }
            }
            .frame(maxWidth: .infinity, minHeight: 56)
        }
        .buttonStyle(Press())
        .accessibilityLabel(news ? "\(title), \(StudioFormat.count(pending, "new app")) to sort" : title)
        .accessibilityAddTraits(on ? .isSelected : [])
    }
}

private struct ToastLine: View {
    let text: String
    @Environment(\.look) private var look

    var body: some View {
        HStack(spacing: 10) {
            RecMark()
            Text(text).font(.subheadline.weight(.medium)).foregroundStyle(look.ink.color)
        }
        .padding(.horizontal, 16)
        .padding(.vertical, 11)
        .background(look.ground, in: RoundedRectangle(cornerRadius: 6))
        .overlay { RoundedRectangle(cornerRadius: 6).strokeBorder(look.p3.opacity(0.7), lineWidth: 1) }
        .padding(.horizontal, 24)
    }
}

/// One scrolling page. The first screenful sits low, under the picture.
struct Page<Content: View>: View {
    /// Where the words begin, as a share of the page.
    var sky: CGFloat = 0
    /// The first screenful is held to the bottom edge instead.
    var anchored = false
    @ViewBuilder var content: (CGFloat) -> Content
    @State private var scrolled = false
    @Environment(\.look) private var look

    var body: some View {
        GeometryReader { box in
            ScrollView {
                VStack(alignment: .leading, spacing: 0) {
                    if !anchored {
                        HStack {
                            Spacer()
                            RecordingNote()
                        }
                        .frame(height: max(44, sky * box.size.height), alignment: .top)
                    }
                    content(box.size.height)
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(.horizontal, 24)
                .padding(.bottom, 24)
                .background {
                    GeometryReader { inner in
                        let past = inner.frame(in: .named("page")).minY < -20
                        Color.clear.onChange(of: past, initial: true) { _, now in scrolled = now }
                    }
                }
            }
            .coordinateSpace(name: "page")
            #if DEBUG
            .modifier(StartLow())
            #endif
            .scrollIndicators(.hidden)
            .scrollDismissesKeyboard(.interactively)
            // Words fade into the ground under the phone's own clock.
            .overlay(alignment: .top) {
                GroundFade(edge: .top, solid: box.safeAreaInsets.top)
                    .opacity(scrolled ? 1 : 0)
                    .animation(.easeOut(duration: 0.15), value: scrolled)
            }
        }
        .safeAreaInset(edge: .top, spacing: 0) { TopLine() }
        // Once the words move up over the hole, it steps back behind them.
        .background {
            look.ground.opacity(scrolled ? 0.82 : 0).ignoresSafeArea()
                .animation(.easeOut(duration: 0.3), value: scrolled)
        }
    }
}

/// What must never scroll away: a lost PC, or a recording on another page.
struct TopLine: View {
    @EnvironmentObject private var model: AppModel
    @Environment(\.look) private var look

    var body: some View {
        if let problem {
            HStack(alignment: .firstTextBaseline, spacing: 10) {
                RecMark(paused: true)
                Text(problem).font(.footnote.weight(.medium)).foregroundStyle(look.ink.color)
                Spacer(minLength: 0)
            }
            .padding(.horizontal, 24)
            .padding(.vertical, 8)
            .background(look.ground.ignoresSafeArea(edges: .top))
            .accessibilityElement(children: .combine)
        }
    }

    private var problem: String? {
        switch model.link {
        case .offline:
            guard let seen = model.lastSeen else { return "\(model.studioHost) isn’t answering." }
            return "\(model.studioHost) isn’t answering. Last heard \(StudioFormat.relative(seen, now: Date()))."
        case .online where model.studio?.obsConnected == false:
            return "OBS isn’t open on \(model.studioHost)."
        default:
            return nil
        }
    }
}

/// The small clock on every other page while something is recording.
struct RecordingNote: View {
    @EnvironmentObject private var model: AppModel
    @Environment(\.look) private var look

    var body: some View {
        if let session = model.studio?.session, session.recording {
            Button { model.requestedTab = .now } label: {
                HStack(spacing: 8) {
                    RecMark(paused: session.state == "paused")
                    if session.startedAt == nil {
                        Text(session.state == "paused" ? "Paused" : "Recording")
                    } else {
                        TimelineView(.periodic(from: .now, by: 1)) { at in
                            Text(StudioFormat.ticking(model.elapsed(at: at.date))).monospacedDigit()
                        }
                    }
                }
                .font(.subheadline.weight(.semibold))
                .foregroundStyle(look.ink.color)
                .frame(minHeight: 44)
            }
            .buttonStyle(Press())
            .accessibilityLabel(session.state == "paused" ? "Paused. Go to the session" : "Recording. Go to the session")
        }
    }
}

#if DEBUG
/// CI pictures of a page that has been scrolled (ios/ci/shotlist.sh).
private struct StartLow: ViewModifier {
    func body(content: Content) -> some View {
        if ProcessInfo.processInfo.environment["NEBULA_DEMO_LOW"] == "1" {
            content.defaultScrollAnchor(.bottom)
        } else {
            content
        }
    }
}
#endif
