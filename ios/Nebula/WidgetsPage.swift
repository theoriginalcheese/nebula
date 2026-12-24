import SwiftUI
import UIKit
import WidgetKit

/// The real widgets, drawn with what the PC says now, and how to add them.
struct WidgetsPage: View {
    @EnvironmentObject private var model: AppModel
    @Environment(\.tone) private var tone
    @State private var moment = StudioMoment(date: Date(), feed: FeedCache.load(), trust: .old)
    @State private var seen = EndpointStore.widgetLastRead

    var body: some View {
        VStack(alignment: .leading, spacing: 22) {
            Text("Hold an empty spot on your Home Screen, tap Edit, then Add Widget, and search for Nebula.")
                .font(Theme.TypeScale.body)
                .foregroundStyle(Theme.ink2)
                .fixedSize(horizontal: false, vertical: true)

            if moment.trust != .live {
                PrimaryPill(title: "Try again", system: "arrow.clockwise", compact: true) {
                    Task { await look() }
                }
            }

            shelf("Studio") {
                tile(.systemSmall) { StudioWidgetView(moment: moment, family: .systemSmall) } ground: { StudioSky(warm: warm) }
                tile(.systemMedium) { StudioWidgetView(moment: moment, family: .systemMedium) } ground: { StudioSky(warm: warm) }
                tile(.systemLarge) { StudioWidgetView(moment: moment, family: .systemLarge) } ground: { StudioSky(warm: warm) }
            }
            shelf("Latest clip") {
                tile(.systemSmall) { ClipWidgetView(moment: moment, family: .systemSmall) } ground: { ClipWidgetView.backdrop(moment) }
                tile(.systemMedium) { ClipWidgetView(moment: moment, family: .systemMedium) } ground: { ClipWidgetView.backdrop(moment) }
            }
            shelf("This week and storage") {
                tile(.systemSmall) { StorageWidgetView(moment: moment, family: .systemSmall) } ground: { StudioSky() }
                tile(.systemMedium) { WeekWidgetView(moment: moment, family: .systemMedium) } ground: { StudioSky() }
                tile(.systemSmall) { WeekWidgetView(moment: moment, family: .systemSmall) } ground: { StudioSky() }
            }

            VStack(alignment: .leading, spacing: 10) {
                Text("Lock Screen and Control Center").font(Theme.TypeScale.sectionHeading).foregroundStyle(Theme.ink)
                Text("Studio and Storage also fit under the clock on the Lock Screen. On iOS 18, Control Center has Save replay, Start, Pause and Resume, and the Action button can use them too.")
                    .font(Theme.TypeScale.body)
                    .foregroundStyle(Theme.ink2)
                    .fixedSize(horizontal: false, vertical: true)
            }

            VStack(alignment: .leading, spacing: 10) {
                Text("If a widget says Not paired").font(Theme.TypeScale.sectionHeading).foregroundStyle(Theme.ink)
                Text(seen.map { "Your widgets can see the PC. They last looked \(StudioFormat.relative($0, now: Date()))." }
                    ?? "Copy the code here, hold the widget, tap Edit Widget and paste it. It holds the key to your PC, so it leaves the clipboard after two minutes.")
                    .font(Theme.TypeScale.body)
                    .foregroundStyle(Theme.ink2)
                    .fixedSize(horizontal: false, vertical: true)
                if seen == nil, let code = model.pairingCode {
                    PrimaryPill(title: "Copy pairing code", system: "doc.on.doc", compact: true) {
                        UIPasteboard.general.setItems([["public.utf8-plain-text": code]], options: [
                            .localOnly: true, .expirationDate: Date().addingTimeInterval(120),
                        ])
                        model.toast("Copied for two minutes")
                    }
                }
            }
        }
        .padding(.horizontal, Theme.Space.headerInset)
        .task(id: model.studio?.session.state) { await look() }
        .refreshable { await look() }
    }

    private var warm: Bool { moment.trust == .live && moment.feed?.session.state == "recording" }

    private func look() async {
        seen = EndpointStore.widgetLastRead
        do {
            let feed = try await StudioLink.feed()
            let picture = await StudioLink.picture(feed.clips.first?.thumbnailURL, width: 900)
            moment = StudioMoment(date: Date(), feed: feed, trust: .live, picture: picture)
        } catch {
            moment = StudioMoment(date: Date(), feed: FeedCache.load(), trust: .old, picture: moment.picture)
        }
        #if DEBUG
        photograph()
        #endif
    }

    #if DEBUG
    /// CI only: every widget as a picture, since a simulator can't be told to
    /// put one on its Home Screen (ios/ci/shots.sh copies them out).
    private func photograph() {
        guard ProcessInfo.processInfo.environment["NEBULA_DEMO_HOST"] != nil else { return }
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent("widgets")
        try? FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        func save<V: View>(_ name: String, _ view: V) {
            let renderer = ImageRenderer(content: view.environment(\.colorScheme, .dark))
            renderer.scale = 3
            try? renderer.uiImage?.pngData()?.write(to: folder.appendingPathComponent("\(name).png"))
        }
        let sizes: [(String, WidgetFamily)] = [("small", .systemSmall), ("medium", .systemMedium), ("large", .systemLarge)]
        for (size, family) in sizes {
            save("studio-\(size)", tile(family) { StudioWidgetView(moment: moment, family: family) } ground: { StudioSky(warm: warm) })
            guard family != .systemLarge else { continue }
            save("clip-\(size)", tile(family) { ClipWidgetView(moment: moment, family: family) } ground: { ClipWidgetView.backdrop(moment) })
            save("week-\(size)", tile(family) { WeekWidgetView(moment: moment, family: family) } ground: { StudioSky() })
        }
        save("storage-small", tile(.systemSmall) { StorageWidgetView(moment: moment, family: .systemSmall) } ground: { StudioSky() })
        let unpaired = StudioMoment(date: Date(), feed: nil, trust: .unpaired)
        save("studio-unpaired", tile(.systemSmall) { StudioWidgetView(moment: unpaired, family: .systemSmall) } ground: { StudioSky() })
        save("lock-rectangular", StudioWidgetView(moment: moment, family: .accessoryRectangular).frame(width: 172, height: 76).background(Color.black))
        save("lock-circular", StudioWidgetView(moment: moment, family: .accessoryCircular).frame(width: 76, height: 76).background(Color.black))
        defer { try? Data().write(to: folder.appendingPathComponent("done")) }
        save("lock-storage", StorageWidgetView(moment: moment, family: .accessoryCircular).frame(width: 76, height: 76).background(Color.black))
    }
    #endif

    private func shelf<Tiles: View>(_ title: String, @ViewBuilder tiles: () -> Tiles) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            Text(title).font(Theme.TypeScale.sectionHeading).foregroundStyle(Theme.ink)
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(alignment: .top, spacing: 14) { tiles() }
                    .padding(.horizontal, Theme.Space.screenMargin + Theme.Space.headerInset)
            }
            .padding(.horizontal, -(Theme.Space.screenMargin + Theme.Space.headerInset))
        }
    }

    private func tile<Content: View, Ground: View>(
        _ family: WidgetFamily,
        @ViewBuilder content: () -> Content,
        @ViewBuilder ground: () -> Ground
    ) -> some View {
        let size: CGSize = switch family {
        case .systemMedium: CGSize(width: 338, height: 158)
        case .systemLarge: CGSize(width: 338, height: 354)
        default: CGSize(width: 158, height: 158)
        }
        return content()
            // A picture of the widget: its buttons only work on the Home Screen.
            .allowsHitTesting(false)
            .padding(16)
            .frame(width: size.width, height: size.height)
            .background(ground())
            .clipShape(RoundedRectangle(cornerRadius: 24, style: .continuous))
            .overlay(RoundedRectangle(cornerRadius: 24, style: .continuous).stroke(Theme.ink.opacity(0.12), lineWidth: 1))
    }
}
