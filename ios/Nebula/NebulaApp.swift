import BackgroundTasks
import SwiftUI
import WidgetKit

@main
struct NebulaApp: App {
    @StateObject private var model = AppModel()
    @Environment(\.scenePhase) private var scene

    var body: some Scene {
        WindowGroup {
            ToneReader(stillPref: model.prefs.still) { _ in
                RootView()
            }
            .environmentObject(model)
            .preferredColorScheme(.dark)
            .onOpenURL { model.open($0) }
            .onChange(of: scene) { _, phase in
                model.setActive(phase == .active)
                if phase == .background { NebulaApp.planRefresh() }
            }
        }
        .backgroundTask(.appRefresh(NebulaApp.refresh)) {
            NebulaApp.planRefresh()
            if let feed = try? await StudioLink.feed() { await LiveCard.update(feed) }
            WidgetCenter.shared.reloadAllTimelines()
        }
    }

    nonisolated static let refresh = "app.nebula.refresh"

    /// iOS decides when, if at all. It only keeps the lock screen card honest.
    nonisolated static func planRefresh() {
        let ask = BGAppRefreshTaskRequest(identifier: refresh)
        ask.earliestBeginDate = Date().addingTimeInterval(15 * 60)
        try? BGTaskScheduler.shared.submit(ask)
    }
}

struct RootView: View {
    @EnvironmentObject private var model: AppModel
    @Environment(\.tone) private var tone

    var body: some View {
        Group {
            if model.link == .unpaired {
                ZStack {
                    BackgroundView(
                        kind: model.prefs.background,
                        seed: model.prefs.planetSeed,
                        live: model.active && !tone.isStill && !ProcessInfo.processInfo.isLowPowerModeEnabled
                    )
                    ConnectionView(done: nil)
                }
            } else {
                ShellView()
            }
        }
        .background(Theme.ground.ignoresSafeArea())
        // A link from anywhere can offer a PC, so the address is always shown first.
        .alert("Pair with this PC?", isPresented: Binding(get: { model.pairOffer != nil }, set: { if !$0 { model.pairOffer = nil } }),
               presenting: model.pairOffer) { offer in
            Button("Pair") { model.pair(offer) }
            Button("Cancel", role: .cancel) {}
        } message: { offer in
            Text("\(offer.host), port \(String(offer.port)). Only continue if this code came from your own PC.")
        }
    }
}
