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
}

/// The widgets are drawn by the widget extension and again, live, on the
/// app's own Widgets page.
struct StudioSky: View {
    var warm = false

    var body: some View {
        Canvas { context, size in
            context.fill(Path(CGRect(origin: .zero, size: size)), with: .linearGradient(
                Gradient(colors: [Theme.livelyTop, Theme.livelyBottom, Theme.ground]),
                startPoint: CGPoint(x: size.width * 0.8, y: 0),
                endPoint: CGPoint(x: size.width * 0.2, y: size.height)
            ))
            var rng = SplitMixStar(seed: 11)
            for _ in 0 ..< Int(size.width * size.height / 1500) {
                let r = 0.4 + rng.unit() * 0.6
                let at = CGRect(x: rng.unit() * size.width, y: rng.unit() * size.height * 0.62, width: r * 2, height: r * 2)
                context.fill(Path(ellipseIn: at), with: .color(Theme.SpacePalette.starCool.opacity(0.15 + rng.unit() * 0.45)))
            }
            // A planet's edge along the foot, lit from the right.
            let radius = max(size.width, size.height) * 1.5
            let centre = CGPoint(x: size.width * 0.62, y: size.height * 0.80 + radius)
            let disc = Path(ellipseIn: CGRect(x: centre.x - radius, y: centre.y - radius, width: radius * 2, height: radius * 2))
            let glow = warm ? Theme.amber : Theme.violet
            var haze = context
            haze.addFilter(.blur(radius: 14))
            haze.stroke(disc, with: .color(glow.opacity(0.55)), lineWidth: 12)
            context.fill(disc, with: .linearGradient(
                Gradient(colors: [Theme.livelyBottom, Theme.ground]),
                startPoint: CGPoint(x: centre.x, y: centre.y - radius),
                endPoint: CGPoint(x: centre.x, y: centre.y - radius + size.height * 0.3)
            ))
            context.stroke(disc, with: .linearGradient(
                Gradient(colors: [Theme.clear, glow.opacity(0.7), warm ? Theme.gold : Theme.violetPale]),
                startPoint: CGPoint(x: 0, y: size.height),
                endPoint: CGPoint(x: size.width, y: size.height * 0.8)
            ), lineWidth: 1.2)
        }
        .accessibilityHidden(true)
    }
}

private struct SplitMixStar {
    var state: UInt64
    init(seed: UInt64) { state = seed }
    mutating func unit() -> Double {
        state = state &* 6_364_136_223_846_793_005 &+ 1_442_695_040_888_963_407
        return Double(state >> 40) / Double(1 << 24)
    }
}

// MARK: - Parts

struct WidgetStatus: View {
    var moment: StudioMoment

    var body: some View {
        HStack(spacing: 5) {
            Circle().fill(color).frame(width: 7, height: 7)
            Text(word)
                .font(Theme.TypeScale.segmentCompact)
                .foregroundStyle(color)
                .lineLimit(1)
        }
        .widgetAccentable()
    }

    private var feed: StudioFeed? { moment.feed }

    var word: String {
        switch moment.trust {
        case .unpaired: return "Not paired"
        case .rejected: return "Pair again"
        case .old: return "PC not answering"
        case .live: break
        }
        guard let feed else { return "—" }
        if !feed.obs { return "OBS closed" }
        switch feed.session.state {
        case "recording": return "Recording"
        case "paused": return "Paused"
        case "bufferOnly": return "Replay on"
        default: return "Ready"
        }
    }

    private var color: Color {
        guard moment.trust == .live, let feed, feed.obs else { return Theme.ink3 }
        switch feed.session.state {
        case "recording": return Theme.gold
        case "bufferOnly": return Theme.violetLight
        case "paused": return Theme.ink2
        default: return Theme.teal
        }
    }
}

struct WidgetClock: View {
    var moment: StudioMoment
    var size: CGFloat

    var body: some View {
        Group {
            if let feed = moment.feed, let still = feed.frozenClock {
                Text(StudioFormat.clock(still)).foregroundStyle(Theme.ink2)
            } else if let start = moment.feed?.clockStart {
                // An old answer can't know the recording is still going.
                if moment.trust == .old, let seen = moment.feed?.receivedAt {
                    Text(StudioFormat.clock(seen.timeIntervalSince(start))).foregroundStyle(Theme.ink3)
                } else {
                    Text(timerInterval: start ... start.addingTimeInterval(99 * 3600), countsDown: false)
                        .foregroundStyle(Theme.gold)
                }
            } else {
                Text("—").foregroundStyle(Theme.ink3)
            }
        }
        .font(Theme.TypeScale.heroClock(size))
        .tracking(Theme.TypeScale.heroClockTracking(size))
        .lineLimit(1)
        .minimumScaleFactor(0.6)
        .multilineTextAlignment(.leading)
        .widgetAccentable()
    }
}

struct WidgetButton<Action: AppIntent>: View {
    var title: String
    var symbol: String
    var intent: Action
    var strong = false
    var iconOnly = false

    var body: some View {
        Button(intent: intent) {
            HStack(spacing: 6) {
                Image(systemName: symbol).font(Theme.TypeScale.icon(13, weight: .semibold))
                if !iconOnly {
                    Text(title).font(Theme.TypeScale.segment).lineLimit(1).minimumScaleFactor(0.8)
                }
            }
            .foregroundStyle(Theme.ink)
            .frame(maxWidth: .infinity, minHeight: 36)
            .background(Capsule().fill(strong ? Theme.violet.opacity(0.42) : Theme.ink.opacity(0.13)))
        }
        .buttonStyle(.plain)
        .accessibilityLabel(title)
    }
}

/// The buttons that make sense right now, and nothing when nothing can happen.
struct WidgetControls: View {
    var moment: StudioMoment
    var small = false

    var body: some View {
        if moment.trust == .live, let feed = moment.feed, feed.obs {
            HStack(spacing: 8) {
                if feed.canSaveReplay {
                    WidgetButton(title: "Save replay", symbol: "gobackward", intent: SaveReplayIntent(), strong: true,
                                 iconOnly: small && feed.recording)
                }
                if feed.paused {
                    WidgetButton(title: "Resume", symbol: "play.fill", intent: ResumeRecordingIntent(),
                                 strong: !feed.canSaveReplay, iconOnly: small && feed.canSaveReplay)
                } else if feed.recording {
                    WidgetButton(title: "Pause", symbol: "pause.fill", intent: PauseRecordingIntent(),
                                 iconOnly: small && feed.canSaveReplay)
                } else if !(small && feed.canSaveReplay) {
                    WidgetButton(title: "Record", symbol: "record.circle", intent: StartRecordingIntent(),
                                 strong: !feed.canSaveReplay)
                }
            }
        } else {
            WidgetButton(title: "Try again", symbol: "arrow.clockwise", intent: RefreshStudioIntent())
        }
    }
}

struct StorageRing: View {
    var fraction: Double?
    var line: CGFloat = 7

    var body: some View {
        ZStack {
            Circle().stroke(Theme.ink.opacity(0.14), lineWidth: line)
            if let fraction {
                Circle().trim(from: 0, to: fraction)
                    .stroke(fraction > 0.9 ? Theme.coral : Theme.violet, style: StrokeStyle(lineWidth: line, lineCap: .round))
                    .rotationEffect(.degrees(-90))
                    .widgetAccentable()
            }
        }
        .padding(line / 2)
    }
}

/// Seven days ending today.
struct WeekBars: View {
    var week: [Double]
    var today = Date()
    var labels = true

    var body: some View {
        let top = max(week.max() ?? 0, 1)
        HStack(alignment: .bottom, spacing: 6) {
            ForEach(Array(week.enumerated()), id: \.offset) { index, value in
                VStack(spacing: 4) {
                    GeometryReader { space in
                        VStack {
                            Spacer(minLength: 0)
                            RoundedRectangle(cornerRadius: 4, style: .continuous)
                                .fill(value <= 0 ? Theme.ink.opacity(0.14) : (index == week.count - 1 ? Theme.gold : Theme.violet))
                                .frame(height: value <= 0 ? 3 : max(5, space.size.height * value / top))
                        }
                    }
                    if labels {
                        Text(day(index)).font(Theme.TypeScale.eyebrow).foregroundStyle(index == week.count - 1 ? Theme.ink : Theme.ink3)
                    }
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

struct WidgetHeader: View {
    var moment: StudioMoment
    var body: some View {
        HStack {
            WidgetStatus(moment: moment)
            Spacer(minLength: 4)
            NebulaMark(size: 20)
        }
    }
}

// MARK: - Studio

struct StudioWidgetView: View {
    var moment: StudioMoment
    var family: WidgetFamily

    var body: some View {
        switch family {
        case .accessoryCircular: circular
        case .accessoryRectangular: rectangular
        case .accessoryInline: inline
        case .systemMedium: medium
        case .systemLarge: large
        default: small
        }
    }

    private var feed: StudioFeed? { moment.feed }
    private var paired: Bool { moment.trust == .live || moment.trust == .old }

    private var small: some View {
        VStack(alignment: .leading, spacing: 0) {
            WidgetHeader(moment: moment)
            Spacer(minLength: 6)
            headline(clock: 32)
            Spacer(minLength: 8)
            if paired { WidgetControls(moment: moment, small: true) }
        }
    }

    private var medium: some View {
        HStack(spacing: 16) {
            VStack(alignment: .leading, spacing: 0) {
                WidgetHeader(moment: moment)
                Spacer(minLength: 6)
                headline(clock: 38)
                Spacer(minLength: 8)
                if paired { WidgetControls(moment: moment) }
            }
            if paired {
                VStack(spacing: 6) {
                    ZStack {
                        StorageRing(fraction: feed?.usedFraction)
                        Text(feed?.usedFraction.map { "\(Int(($0 * 100).rounded()))%" } ?? "—")
                            .font(Theme.TypeScale.ringPercent).foregroundStyle(Theme.ink)
                    }
                    .frame(width: 62, height: 62)
                    Text("\(free) free").font(Theme.TypeScale.captionSemibold).foregroundStyle(Theme.ink)
                    Text(StudioFormat.remaining(feed?.session.estimatedRemaining).map { "\($0) left" } ?? "—")
                        .font(Theme.TypeScale.caption).foregroundStyle(Theme.ink2)
                }
                .lineLimit(1)
                .minimumScaleFactor(0.8)
                .frame(width: 88)
            }
        }
    }

    private var large: some View {
        VStack(alignment: .leading, spacing: 0) {
            WidgetHeader(moment: moment)
            Spacer(minLength: 6)
            HStack(alignment: .bottom) {
                headline(clock: 44)
                Spacer(minLength: 8)
                if paired {
                    VStack(alignment: .trailing, spacing: 2) {
                        Text("\(free) free").font(Theme.TypeScale.segment).foregroundStyle(Theme.ink)
                        Text(StudioFormat.remaining(feed?.session.estimatedRemaining).map { "\($0) left" } ?? "—")
                            .font(Theme.TypeScale.caption).foregroundStyle(Theme.ink2)
                    }
                    .fixedSize()
                }
            }
            if paired, let feed {
                WidgetControls(moment: moment).padding(.top, 12)
                HStack {
                    Text("This week").font(Theme.TypeScale.segment).foregroundStyle(Theme.ink)
                    Spacer()
                    Text(StudioFormat.hours(feed.week.reduce(0, +))).font(Theme.TypeScale.captionTabular).foregroundStyle(Theme.ink2)
                }
                .padding(.top, 14)
                WeekBars(week: feed.week, today: moment.date).frame(height: 58).padding(.top, 6)
                Spacer(minLength: 10)
                VStack(spacing: 8) {
                    ForEach(feed.clips.prefix(2)) { clip in
                        Link(destination: URL(string: "nebula://clip/\(clip.id)")!) {
                            HStack(spacing: 8) {
                                Image(systemName: clip.kind == "replay" ? "gobackward" : "film")
                                    .font(Theme.TypeScale.icon(13, weight: .medium)).foregroundStyle(Theme.violetLight).frame(width: 18)
                                Text(clip.game.name).font(Theme.TypeScale.segment).foregroundStyle(Theme.ink).lineLimit(1)
                                Spacer(minLength: 6)
                                Text([clip.duration.map(StudioFormat.length), clip.createdAt.map { StudioFormat.relative($0, now: moment.date) }]
                                    .compactMap { $0 }.joined(separator: " · "))
                                    .font(Theme.TypeScale.captionRegularTabular).foregroundStyle(Theme.ink2).lineLimit(1)
                            }
                        }
                    }
                }
            } else {
                Spacer()
            }
        }
    }

    private var free: String { StudioFormat.bytes(feed?.session.storageFreeBytes.map { Int64($0) }) }

    @ViewBuilder private func headline(clock: CGFloat) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            if !paired {
                Text("Pair in Nebula").font(Theme.TypeScale.cardTitle).foregroundStyle(Theme.ink)
                Text(moment.trust == .rejected ? "The PC’s code has changed." : "Tap to connect your PC.")
                    .font(Theme.TypeScale.caption).foregroundStyle(Theme.ink2)
            } else if let feed, feed.recording {
                WidgetClock(moment: moment, size: clock)
                line(feed.gameName, Theme.ink)
                note(feed)
            } else if let feed {
                Text(feed.session.state == "bufferOnly" ? feed.gameName : (feed.session.lastSession?.game?.name ?? "Nothing recorded yet"))
                    .font(.system(size: clock * 0.62, weight: .semibold))
                    .foregroundStyle(Theme.ink)
                    .lineLimit(2)
                    .minimumScaleFactor(0.75)
                note(feed)
            } else {
                Text("—").font(Theme.TypeScale.heroClock(clock)).foregroundStyle(Theme.ink3)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func line(_ text: String, _ color: Color) -> some View {
        Text(text).font(Theme.TypeScale.segment).foregroundStyle(color).lineLimit(1)
    }

    /// What came of the last button, else how old this is, else the detail.
    @ViewBuilder private func note(_ feed: StudioFeed) -> some View {
        if let action = feed.cameFromButton(at: moment.date) {
            Text(action.problem ?? Self.done[action.verb] ?? "Done")
                .font(Theme.TypeScale.captionSemibold)
                .foregroundStyle(action.problem == nil ? Theme.teal : Theme.coralText).lineLimit(2)
        } else if let age = moment.ageLine {
            Text(age).font(Theme.TypeScale.caption).foregroundStyle(Theme.ink2).lineLimit(1).minimumScaleFactor(0.8)
        } else if feed.recording {
            if family != .systemSmall {
                Text(feed.outputLine.isEmpty ? "—" : feed.outputLine)
                    .font(Theme.TypeScale.caption).foregroundStyle(Theme.ink2).lineLimit(1)
            }
        } else if feed.session.state != "bufferOnly", let last = feed.session.lastSession {
            Text("\(last.duration.map(StudioFormat.hours) ?? "—") · \(StudioFormat.relative(last.endedAt, now: moment.date))")
                .font(Theme.TypeScale.caption).foregroundStyle(Theme.ink2).lineLimit(1)
        }
    }

    private static let done = [
        "replay.save": "Replay saved", "session.pause": "Paused", "session.resume": "Recording again",
        "session.start": "Recording started", "session.mark": "Marked",
    ]

    // MARK: Lock screen

    private var circular: some View {
        ZStack {
            AccessoryWidgetBackground()
            if let feed, feed.recording, moment.trust == .live {
                VStack(spacing: 1) {
                    Image(systemName: feed.paused ? "pause.fill" : "record.circle").font(.system(size: 15, weight: .semibold))
                    WidgetClock(moment: moment, size: 12).multilineTextAlignment(.center)
                }
                .padding(.horizontal, 4)
            } else if let used = feed?.usedFraction {
                Gauge(value: used) { Image(systemName: "externaldrive") } currentValueLabel: {
                    Text("\(Int((used * 100).rounded()))%")
                }
                .gaugeStyle(.accessoryCircularCapacity)
            } else {
                NebulaMark(size: 30)
            }
        }
        .accessibilityElement(children: .combine)
    }

    private var rectangular: some View {
        VStack(alignment: .leading, spacing: 1) {
            HStack(spacing: 5) {
                Image(systemName: feed?.recording == true ? "record.circle" : "sparkle").font(.system(size: 12, weight: .bold))
                Text(WidgetStatus(moment: moment).word).font(.system(size: 13, weight: .semibold)).lineLimit(1)
            }
            .widgetAccentable()
            if let feed, feed.recording {
                WidgetClock(moment: moment, size: 22)
                Text(feed.gameName).font(.system(size: 12)).lineLimit(1)
            } else {
                Text(feed?.session.lastSession?.game?.name ?? "Nebula").font(.system(size: 15, weight: .medium)).lineLimit(1)
                Text(moment.ageLine ?? "\(free) free").font(.system(size: 12)).lineLimit(1)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    @ViewBuilder private var inline: some View {
        if let feed, feed.recording, moment.trust == .live {
            Label(feed.paused ? "Paused · \(feed.gameName)" : "Recording \(feed.gameName)", systemImage: "record.circle")
        } else {
            Label("Nebula · \(paired ? "\(free) free" : "not paired")", systemImage: "sparkle")
        }
    }
}

// MARK: - Latest clip

struct ClipWidgetView: View {
    var moment: StudioMoment
    var family: WidgetFamily

    var body: some View {
        if let clip = moment.feed?.clips.first {
            VStack(alignment: .leading, spacing: 2) {
                Spacer()
                Text(clip.game.name)
                    .font(family == .systemSmall ? Theme.TypeScale.cardTitle : Theme.TypeScale.sectionHeading)
                    .foregroundStyle(Theme.ink).lineLimit(2).minimumScaleFactor(0.8)
                Text([clip.kind == "replay" ? "Replay" : nil, clip.duration.map(StudioFormat.length),
                      clip.createdAt.map { StudioFormat.relative($0, now: moment.date) }]
                    .compactMap { $0 }.joined(separator: " · "))
                    .font(Theme.TypeScale.captionMedium).foregroundStyle(Theme.inkSoft).lineLimit(1)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .widgetURL(URL(string: "nebula://clip/\(clip.id)"))
        } else {
            VStack(alignment: .leading, spacing: 4) {
                WidgetHeader(moment: moment)
                Spacer()
                Text(moment.trust == .unpaired ? "Pair in Nebula" : "No clips yet")
                    .font(Theme.TypeScale.cardTitle).foregroundStyle(Theme.ink)
            }
        }
    }

    /// The still behind the words, darkened where the words sit.
    static func backdrop(_ moment: StudioMoment) -> some View {
        ZStack {
            StudioSky()
            if let picture = moment.picture, moment.feed?.clips.isEmpty == false {
                Color.clear.overlay { Image(uiImage: picture).resizable().scaledToFill() }.clipped()
                LinearGradient(stops: [.init(color: Theme.clear, location: 0.3), .init(color: Theme.scrimBase.opacity(0.92), location: 1)],
                               startPoint: .top, endPoint: .bottom)
            }
        }
    }
}

// MARK: - This week

struct WeekWidgetView: View {
    var moment: StudioMoment
    var family: WidgetFamily

    var body: some View {
        let week = moment.feed?.week ?? []
        let bars = VStack(alignment: .leading, spacing: 0) {
            Text("Recorded this week").font(Theme.TypeScale.captionSemibold).foregroundStyle(Theme.ink2).lineLimit(1).minimumScaleFactor(0.8)
            Text(moment.feed == nil ? "—" : StudioFormat.hours(week.reduce(0, +)))
                .font(Theme.TypeScale.statMetric).foregroundStyle(Theme.ink).lineLimit(1).minimumScaleFactor(0.7)
                .widgetAccentable()
            Spacer(minLength: 8)
            WeekBars(week: week, today: moment.date)
        }
        if family == .systemMedium {
            HStack(spacing: 18) {
                bars
                VStack(alignment: .leading, spacing: 8) {
                    ForEach(moment.feed?.topGames.prefix(4) ?? [], id: \.name) { game in
                        VStack(alignment: .leading, spacing: 1) {
                            Text(game.name).font(Theme.TypeScale.captionSemibold).foregroundStyle(Theme.ink).lineLimit(1)
                            Text(StudioFormat.hours(game.seconds)).font(Theme.TypeScale.captionRegularTabular).foregroundStyle(Theme.ink2)
                        }
                    }
                    if moment.feed?.topGames.isEmpty != false {
                        Text(moment.feed == nil ? "Pair in Nebula" : "Nothing recorded in seven days")
                            .font(Theme.TypeScale.caption).foregroundStyle(Theme.ink2)
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
            }
        } else {
            bars
        }
    }
}

// MARK: - Storage

struct StorageWidgetView: View {
    var moment: StudioMoment
    var family: WidgetFamily

    var body: some View {
        let session = moment.feed?.session
        let used = moment.feed?.usedFraction
        if family == .accessoryCircular {
            Gauge(value: used ?? 0) { Image(systemName: "externaldrive") } currentValueLabel: {
                Text(used.map { "\(Int(($0 * 100).rounded()))%" } ?? "—")
            }
            .gaugeStyle(.accessoryCircularCapacity)
        } else {
            VStack(alignment: .leading, spacing: 0) {
                HStack(alignment: .top) {
                    ZStack {
                        StorageRing(fraction: used, line: 9)
                        Text(used.map { "\(Int(($0 * 100).rounded()))%" } ?? "—")
                            .font(Theme.TypeScale.rowTitle.monospacedDigit()).foregroundStyle(Theme.ink)
                    }
                    .frame(width: 74, height: 74)
                    Spacer()
                    NebulaMark(size: 20)
                }
                Spacer(minLength: 6)
                Text("\(StudioFormat.bytes(session?.storageFreeBytes.map { Int64($0) })) free")
                    .font(Theme.TypeScale.cardTitle).foregroundStyle(Theme.ink).lineLimit(1).minimumScaleFactor(0.8)
                Text(StudioFormat.remaining(session?.estimatedRemaining).map { "\($0) of recording" } ?? moment.ageLine ?? "—")
                    .font(Theme.TypeScale.caption).foregroundStyle(Theme.ink2).lineLimit(1).minimumScaleFactor(0.8)
            }
        }
    }
}
