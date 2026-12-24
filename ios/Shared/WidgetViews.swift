import AppIntents
import SwiftUI
import WidgetKit

/// Everything a widget draws. `feed` is the last good answer, however old.
struct StudioMoment: TimelineEntry {
    enum Trust: Equatable {
        case live
        case old          // the PC didn't answer, or the answer has aged
        case unpaired
        case rejected
    }

    var date: Date
    var feed: StudioFeed?
    var trust: Trust
    var picture: UIImage?

    var ageLine: String? {
        guard trust == .old, let at = feed?.receivedAt else { return nil }
        return "Last seen \(StudioFormat.dayAndTime(at, now: date))"
    }

    /// The scene warms while something is being recorded, as in the window.
    var look: Look { trust == .live && feed?.recording == true && feed?.paused == false ? .recording : .idle }
}

/// The black hole behind a widget, one finished picture. The widgets are drawn
/// by the extension and again, live, on the app's own Widgets page.
struct StudioSky: View {
    let moment: StudioMoment
    /// Further off, behind charts.
    var faint = false

    var body: some View {
        let look = moment.look
        GeometryReader { box in
            let wide = Int((box.size.width / 2).rounded(.up)), high = Int((box.size.height / 2).rounded(.up))
            let small = box.size.width < 220
            // Up in the corner, clear of the words.
            let tall = box.size.height > 220
            let radius = Float(faint ? 7 : small ? 7 : tall ? 13 : 12)
            let centre = CGPoint(x: Double(wide) * (faint ? 0.88 : small ? 0.87 : 0.85), y: small ? 12 : faint ? 16 : tall ? 28 : 25)
            ZStack {
                PixelImage(image: HolePicture.draw(wide, high, centre: centre, radius: radius, ramp: look.ramp))
                LinearGradient(colors: [look.ground.opacity(0), look.ground.opacity(0.8)], startPoint: .center, endPoint: .bottom)
            }
        }
        .background(look.ground)
        .accessibilityHidden(true)
    }
}

// MARK: - Parts

struct WidgetStatus: View {
    let moment: StudioMoment
    @Environment(\.look) private var look

    var body: some View {
        HStack(spacing: 6) {
            if moment.trust == .live, let feed = moment.feed, feed.recording { RecMark(paused: feed.paused, size: 8) }
            Text(word).font(.footnote.weight(.semibold)).foregroundStyle(look.ink.color).lineLimit(1)
        }
        .shadow(color: look.ground, radius: 3)
        .widgetAccentable()
    }

    var word: String {
        switch moment.trust {
        case .unpaired: return "Not paired"
        case .rejected: return "Pair again"
        case .old: return "PC not answering"
        case .live: break
        }
        guard let feed = moment.feed else { return "—" }
        if !feed.obs { return "OBS closed" }
        switch feed.session.state {
        case "recording": return "Recording"
        case "paused": return "Paused"
        case "bufferOnly": return "Keeping a replay"
        default: return "Ready"
        }
    }
}

struct WidgetClock: View {
    let moment: StudioMoment
    let size: CGFloat
    @Environment(\.look) private var look

    var body: some View {
        Group {
            if let feed = moment.feed, let still = feed.frozenClock {
                Text(StudioFormat.ticking(still)).foregroundStyle(look.ink2.color)
            } else if let start = moment.feed?.clockStart {
                // An old answer can't know the recording is still going.
                if moment.trust == .old, let seen = moment.feed?.receivedAt {
                    Text(StudioFormat.ticking(seen.timeIntervalSince(start))).foregroundStyle(look.mute.color)
                } else {
                    Text(timerInterval: start ... start.addingTimeInterval(99 * 3600), countsDown: false).foregroundStyle(look.p4)
                }
            } else {
                Text("—").foregroundStyle(look.mute.color)
            }
        }
        .font(.display(size))
        .monospacedDigit()
        .lineLimit(1)
        .minimumScaleFactor(0.6)
        .multilineTextAlignment(.leading)
        .widgetAccentable()
    }
}

struct WidgetButton<Action: AppIntent>: View {
    let title: String
    let intent: Action
    var strong = false

    var body: some View {
        Button(intent: intent) { WidgetPlate(title: title, strong: strong) }.buttonStyle(.plain).accessibilityLabel(title)
    }
}

struct WidgetPlate: View {
    let title: String
    var strong = false
    @Environment(\.look) private var look

    var body: some View {
        Text(title)
            .font(.footnote.weight(.semibold))
            .foregroundStyle(strong ? look.onPlate : look.ink.color)
            .lineLimit(1)
            .minimumScaleFactor(0.8)
            .padding(.horizontal, 6)
            .frame(maxWidth: .infinity, minHeight: 36)
            .background(strong ? look.p4 : look.ground.opacity(0.7), in: RoundedRectangle(cornerRadius: 6))
            .overlay { if !strong { RoundedRectangle(cornerRadius: 6).strokeBorder(look.p3.opacity(0.6), lineWidth: 1) } }
    }
}

/// The buttons that make sense right now, and nothing when nothing can happen.
struct WidgetControls: View {
    let moment: StudioMoment
    /// A small widget has room for one short pair.
    var small = false

    var body: some View {
        if moment.trust == .live, let feed = moment.feed, feed.obs {
            HStack(spacing: 8) {
                if feed.canSaveReplay {
                    WidgetButton(title: small && feed.recording ? "Replay" : "Save replay", intent: SaveReplayIntent(), strong: true)
                        .accessibilityLabel("Save replay")
                }
                if feed.paused {
                    WidgetButton(title: "Resume", intent: ResumeRecordingIntent(), strong: !feed.canSaveReplay)
                } else if feed.recording {
                    WidgetButton(title: "Pause", intent: PauseRecordingIntent())
                } else if !(small && feed.canSaveReplay) {
                    WidgetButton(title: "Record now", intent: StartRecordingIntent(), strong: !feed.canSaveReplay)
                }
            }
        } else {
            WidgetButton(title: "Try again", intent: RefreshStudioIntent())
        }
    }
}

/// Seven days ending today.
struct WeekBars: View {
    let week: [Double]
    var today = Date()
    @Environment(\.look) private var look

    var body: some View {
        let top = max(week.max() ?? 0, 1)
        HStack(alignment: .bottom, spacing: 6) {
            ForEach(Array(week.enumerated()), id: \.offset) { index, value in
                let last = index == week.count - 1
                VStack(spacing: 4) {
                    GeometryReader { box in
                        VStack(spacing: 0) {
                            Spacer(minLength: 0)
                            if value <= 0 {
                                Rectangle().fill(look.line).frame(height: 1)
                            } else {
                                Group { if last { look.p4 } else { Checker(filled: true) } }
                                    .frame(height: max(4, (box.size.height * value / top / 2).rounded() * 2))
                            }
                        }
                    }
                    Text(day(index)).font(.caption2.weight(last ? .bold : .regular)).foregroundStyle(last ? look.ink.color : look.mute.color)
                }
                .accessibilityElement(children: .ignore)
                .accessibilityLabel("\(day(index, long: true)), \(StudioFormat.hours(value))")
            }
        }
        .widgetAccentable()
    }

    private func day(_ index: Int, long: Bool = false) -> String {
        let date = Calendar.current.date(byAdding: .day, value: index - (week.count - 1), to: today) ?? today
        return date.formatted(long ? .dateTime.weekday(.wide) : .dateTime.weekday(.narrow))
    }
}

// MARK: - Studio

struct StudioWidgetView: View {
    let moment: StudioMoment
    let family: WidgetFamily

    var body: some View {
        Group {
            switch family {
            case .accessoryCircular: circular
            case .accessoryRectangular: rectangular
            case .accessoryInline: inline
            case .systemMedium: medium
            case .systemLarge: large
            default: small
            }
        }
        .environment(\.look, moment.look)
    }

    private var look: Look { moment.look }
    private var feed: StudioFeed? { moment.feed }
    private var paired: Bool { moment.trust == .live || moment.trust == .old }

    private var small: some View {
        VStack(alignment: .leading, spacing: 0) {
            WidgetStatus(moment: moment)
            Spacer(minLength: 4)
            headline(name: 21, clock: 34)
            if paired { WidgetControls(moment: moment, small: true).padding(.top, 9) }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private var medium: some View {
        VStack(alignment: .leading, spacing: 0) {
            WidgetStatus(moment: moment)
            Spacer(minLength: 4)
            headline(name: 27, clock: 40)
            if paired { WidgetControls(moment: moment).padding(.top, 10) }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private var large: some View {
        VStack(alignment: .leading, spacing: 0) {
            WidgetStatus(moment: moment)
            Spacer(minLength: 4)
            headline(name: 34, clock: 48)
            if paired, let feed {
                WidgetControls(moment: moment).padding(.top, 12)
                HStack {
                    Text("Recorded this week").foregroundStyle(look.ink.color)
                    Spacer()
                    Text(StudioFormat.hours(feed.week.reduce(0, +))).foregroundStyle(look.ink2.color)
                }
                .font(.footnote.weight(.medium))
                .padding(.top, 14)
                WeekBars(week: feed.week, today: moment.date).frame(height: 54).padding(.top, 6)
                VStack(spacing: 7) {
                    ForEach(feed.clips.prefix(2)) { clip in
                        Link(destination: URL(string: "nebula://clip/\(clip.id)")!) {
                            HStack(spacing: 8) {
                                Text(clip.game.name).foregroundStyle(look.ink.color)
                                Spacer(minLength: 6)
                                Text(clip.line(at: moment.date)).foregroundStyle(look.mute.color)
                            }
                            .font(.footnote)
                            .lineLimit(1)
                        }
                    }
                }
                .padding(.top, 12)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private var free: String? { feed?.session.storageFreeBytes.map { "\(StudioFormat.bytes(Int64($0))) free" } }

    @ViewBuilder private func headline(name: CGFloat, clock: CGFloat) -> some View {
        VStack(alignment: .leading, spacing: 1) {
            if !paired {
                title("Pair in Nebula", name)
                words(moment.trust == .rejected ? "The PC’s code has changed." : "Tap to connect your PC.")
            } else if let feed, feed.recording {
                title(feed.gameName, name).lineLimit(1)
                WidgetClock(moment: moment, size: clock)
                note(feed)
            } else if let feed {
                title(feed.session.state == "bufferOnly" ? feed.gameName : feed.session.lastSession?.game?.name ?? "Nothing recorded yet", name * 1.15)
                    .lineLimit(2)
                note(feed)
            } else {
                title("—", name)
            }
        }
        .shadow(color: look.ground, radius: 4)
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func title(_ text: String, _ size: CGFloat) -> some View {
        Text(text).font(.display(size, .regular)).foregroundStyle(look.ink.color).minimumScaleFactor(0.7)
    }

    private func words(_ text: String) -> some View {
        Text(text).font(.caption).foregroundStyle(look.ink2.color).lineLimit(family == .systemSmall ? 2 : 1).minimumScaleFactor(0.8)
    }

    /// What came of the last button, else how old this is, else the detail.
    @ViewBuilder private func note(_ feed: StudioFeed) -> some View {
        if let action = feed.cameFromButton(at: moment.date) {
            Text(action.problem ?? Self.done[action.verb] ?? "Done")
                .font(.caption.weight(.semibold)).foregroundStyle(look.p4).lineLimit(2)
        } else if let age = moment.ageLine {
            words(age)
        } else if feed.recording {
            // The small one keeps its room for the clock and the buttons.
            if family != .systemSmall {
                words([feed.outputLine, free ?? ""].filter { !$0.isEmpty }.joined(separator: ", "))
            }
        } else if feed.session.state == "bufferOnly" {
            if let free { words(free) }
        } else if let last = feed.session.lastSession {
            words([last.duration.map(StudioFormat.hours), StudioFormat.relative(last.endedAt, now: moment.date),
                   family == .systemSmall ? nil : free].compactMap { $0 }.joined(separator: ", "))
        }
    }

    private static let done = [
        "replay.save": "Replay saved", "session.pause": "Paused", "session.resume": "Recording again",
        "session.start": "Recording started", "session.mark": "Marked",
    ]

    // MARK: Lock Screen

    private var circular: some View {
        ZStack {
            AccessoryWidgetBackground()
            if let feed, feed.recording, moment.trust == .live {
                VStack(spacing: 2) {
                    RecMark(paused: feed.paused, size: 11)
                    WidgetClock(moment: moment, size: 15).multilineTextAlignment(.center)
                }
                .padding(.horizontal, 5)
            } else if let used = feed?.usedFraction {
                Gauge(value: used) { Image(systemName: "externaldrive") } currentValueLabel: {
                    Text("\(Int((used * 100).rounded()))%")
                }
                .gaugeStyle(.accessoryCircularCapacity)
            } else {
                PixelIcon(name: "session", size: 36)
            }
        }
        .accessibilityElement(children: .combine)
    }

    private var rectangular: some View {
        VStack(alignment: .leading, spacing: 0) {
            WidgetStatus(moment: moment)
            if let feed, feed.recording {
                WidgetClock(moment: moment, size: 27)
                Text(feed.gameName).font(.caption).lineLimit(1)
            } else {
                Text(feed?.session.lastSession?.game?.name ?? "Nebula").font(.display(21, .regular)).lineLimit(1).minimumScaleFactor(0.7)
                Text(moment.ageLine ?? free ?? "—").font(.caption).lineLimit(1)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    @ViewBuilder private var inline: some View {
        if let feed, feed.recording, moment.trust == .live {
            Label(feed.paused ? "Paused, \(feed.gameName)" : "Recording \(feed.gameName)", systemImage: "record.circle")
        } else {
            Label("Nebula, \(paired ? free ?? "—" : "not paired")", systemImage: "circle.circle")
        }
    }
}

// MARK: - Latest clip

private extension StudioFeed.Still {
    /// "Replay, 0:42, 5 min ago"
    func line(at now: Date) -> String {
        [kind == "replay" ? "Replay" : nil, duration.map(StudioFormat.length), createdAt.map { StudioFormat.relative($0, now: now) }]
            .compactMap { $0 }.joined(separator: ", ")
    }
}

struct ClipWidgetView: View {
    let moment: StudioMoment
    let family: WidgetFamily

    var body: some View {
        let look = moment.look
        if let clip = moment.feed?.clips.first {
            VStack(alignment: .leading, spacing: 1) {
                Spacer()
                Text(clip.game.name)
                    .font(.display(family == .systemSmall ? 24 : 34, .regular))
                    .foregroundStyle(look.ink.color).lineLimit(2).minimumScaleFactor(0.7)
                Text(clip.line(at: moment.date)).font(.caption).foregroundStyle(look.ink2.color).lineLimit(1).minimumScaleFactor(0.8)
            }
            .shadow(color: look.ground, radius: 4)
            .frame(maxWidth: .infinity, alignment: .leading)
            .widgetURL(URL(string: "nebula://clip/\(clip.id)"))
        } else {
            VStack(alignment: .leading, spacing: 0) {
                WidgetStatus(moment: moment)
                Spacer()
                Text(moment.trust == .unpaired ? "Pair in Nebula" : "No clips yet")
                    .font(.display(26, .regular)).foregroundStyle(look.ink.color)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .environment(\.look, look)
        }
    }

    /// The still behind the words, darkened where the words sit.
    @ViewBuilder static func backdrop(_ moment: StudioMoment) -> some View {
        if let picture = moment.picture, moment.feed?.clips.isEmpty == false {
            let ground = moment.look.ground
            Color.clear.overlay { Image(uiImage: picture).resizable().scaledToFill() }.clipped()
                .overlay {
                    LinearGradient(stops: [.init(color: ground.opacity(0), location: 0.3), .init(color: ground.opacity(0.92), location: 1)],
                                   startPoint: .top, endPoint: .bottom)
                }
        } else {
            StudioSky(moment: moment)
        }
    }
}

// MARK: - This week

struct WeekWidgetView: View {
    let moment: StudioMoment
    let family: WidgetFamily

    var body: some View {
        let look = moment.look
        let week = moment.feed?.week ?? []
        let bars = VStack(alignment: .leading, spacing: 0) {
            Text(family == .systemSmall ? "This week" : "Recorded this week").font(.footnote).foregroundStyle(look.ink2.color).lineLimit(1).minimumScaleFactor(0.8)
            Text(moment.feed == nil ? "—" : StudioFormat.hours(week.reduce(0, +)))
                .font(.display(34)).foregroundStyle(look.ink.color).lineLimit(1).minimumScaleFactor(0.7)
                .widgetAccentable()
            Spacer(minLength: 6)
            WeekBars(week: week, today: moment.date)
        }
        Group {
            if family == .systemMedium {
                HStack(spacing: 20) {
                    bars
                    VStack(alignment: .leading, spacing: 7) {
                        ForEach(moment.feed?.topGames.prefix(4) ?? [], id: \.name) { game in
                            HStack(spacing: 6) {
                                Text(game.name).foregroundStyle(look.ink.color)
                                Spacer(minLength: 0)
                                Text(StudioFormat.hours(game.seconds)).foregroundStyle(look.mute.color).fixedSize()
                            }
                            .font(.caption)
                            .lineLimit(1)
                        }
                        if moment.feed?.topGames.isEmpty != false {
                            Text(moment.feed == nil ? "Pair in Nebula" : "Nothing recorded in seven days")
                                .font(.caption).foregroundStyle(look.ink2.color)
                        }
                    }
                    .shadow(color: look.ground, radius: 3)
                    .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .bottomLeading)
                }
            } else {
                bars
            }
        }
        .environment(\.look, look)
    }
}

// MARK: - Storage

struct StorageWidgetView: View {
    let moment: StudioMoment
    let family: WidgetFamily

    var body: some View {
        let look = moment.look
        let session = moment.feed?.session
        let used = moment.feed?.usedFraction
        if family == .accessoryCircular {
            Gauge(value: used ?? 0) { Image(systemName: "externaldrive") } currentValueLabel: {
                Text(used.map { "\(Int(($0 * 100).rounded()))%" } ?? "—")
            }
            .gaugeStyle(.accessoryCircularCapacity)
        } else {
            VStack(alignment: .leading, spacing: 0) {
                Text("Room left").font(.footnote.weight(.semibold)).foregroundStyle(look.ink.color)
                Spacer(minLength: 4)
                Text(StudioFormat.bytes(session?.storageFreeBytes.map { Int64($0) }))
                    .font(.display(36)).foregroundStyle(look.ink.color).lineLimit(1).minimumScaleFactor(0.7)
                    .widgetAccentable()
                Text(StudioFormat.remaining(session?.estimatedRemaining).map { "free, \($0) of recording" } ?? moment.ageLine ?? (moment.feed == nil ? "Pair in Nebula" : "free"))
                    .font(.caption).foregroundStyle(look.ink2.color).lineLimit(1).minimumScaleFactor(0.7)
                if let used {
                    CheckerBar(value: used, height: 10).padding(.top, 10)
                        .accessibilityElement().accessibilityLabel("\(Int((used * 100).rounded())) percent full")
                }
            }
            .shadow(color: look.ground, radius: 3)
            .frame(maxWidth: .infinity, alignment: .leading)
            .environment(\.look, look)
        }
    }
}
