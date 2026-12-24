import SwiftUI

/// What is happening on the PC now: the game, the clock and what you can do.
struct SessionView: View {
    @EnvironmentObject private var model: AppModel
    @Environment(\.look) private var look

    var body: some View {
        Page(anchored: true) { height in
            Group {
                if let session = model.studio?.session, session.playing {
                    playing(session)
                } else {
                    idle(model.studio?.session)
                }
            }
            // The next heading shows at the foot, so it is clear there is more.
            .frame(maxWidth: .infinity, minHeight: max(0, height - 58), alignment: .bottomLeading)

            below
        }
    }

    // MARK: - Recording

    @ViewBuilder private func playing(_ session: Session) -> some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 9) {
                RecMark(paused: session.state == "paused", size: 10)
                Text(state(session)).font(.subheadline.weight(.semibold)).foregroundStyle(look.ink.color)
            }
            Text(session.game?.name ?? "No game in focus")
                .font(.display(58))
                .foregroundStyle(look.ink.color)
                .lineLimit(2)
                .minimumScaleFactor(0.55)
                .shadow(color: look.ground.opacity(0.9), radius: 8)
                .padding(.top, 4)
                .accessibilityAddTraits(.isHeader)
            if session.recording {
                TimelineView(.periodic(from: .now, by: 1)) { at in
                    DitherClock(seconds: session.startedAt == nil ? nil : model.elapsed(at: at.date))
                }
                .frame(maxHeight: 74, alignment: .leading)
                .padding(.top, 10)
            }
            VStack(alignment: .leading, spacing: 4) {
                ForEach(facts(session), id: \.self) { Text($0) }
            }
            .font(.callout)
            .foregroundStyle(look.ink2.color)
            .padding(.top, 14)

            Group {
                if session.recording {
                    EclipseButton(title: "Stop recording") { model.confirmStop = true }
                        .padding(.top, 14)
                    HStack(spacing: 28) {
                        WordButton(session.state == "paused" ? "Resume" : "Pause", strong: session.state == "paused") {
                            model.session(session.state == "paused" ? "session.resume" : "session.pause")
                        }
                        if session.canSaveReplay { WordButton("Save replay") { model.saveReplay() } }
                        WordButton("Mark this") { model.mark() }
                    }
                    .padding(.top, 4)
                } else {
                    HoleButton(title: "Record now") { model.session("session.start") }.padding(.top, 22)
                    WordButton("Save the last \(replayLength)", strong: true) { model.saveReplay() }.padding(.top, 8)
                }
            }
            .disabled(!model.controlsEnabled)
            .opacity(model.controlsEnabled ? 1 : 0.4)
        }
    }

    private func state(_ session: Session) -> String {
        switch session.state {
        case "paused": "Paused"
        case "bufferOnly": "Keeping a replay, not recording"
        default: session.canSaveReplay ? "Recording, with a replay kept" : "Recording"
        }
    }

    private var replayLength: String {
        let seconds = model.studio?.settings.replaySeconds ?? 30
        return seconds == 60 ? "minute" : seconds > 60 && seconds % 60 == 0 ? "\(seconds / 60) minutes" : "\(seconds) seconds"
    }

    /// Only what the PC has actually said; a reading it lacks is left out.
    private func facts(_ session: Session) -> [String] {
        var out: [String] = []
        let picture = [session.output.line.replacingOccurrences(of: " · ", with: ", "),
                       session.recording && session.bytesWritten > 0 ? "\(StudioFormat.bytes(session.bytesWritten)) so far" : ""]
            .filter { !$0.isEmpty }
        if !picture.isEmpty { out.append(picture.joined(separator: ", ") + ".") }
        if let stats = model.studio?.stats, model.link == .online {
            var now: [String] = []
            if let rate = stats.bitrateMbps { now.append("\(Int(rate.rounded())) Mb/s") }
            if let fps = stats.captureFps { now.append("\(fps) fps") }
            if let lost = stats.droppedFrames { now.append(lost == 0 ? "no dropped frames" : StudioFormat.count(lost, "dropped frame")) }
            if !now.isEmpty { out.append(now.joined(separator: ", ") + ".") }
        }
        if let room = room(session) { out.append(room) }
        return out
    }

    private func room(_ session: Session) -> String? {
        guard let free = session.storageFreeBytes else { return nil }
        guard session.recording, let left = session.estimatedRemaining, left > 0, left.isFinite else {
            return "\(StudioFormat.bytes(free)) free."
        }
        let hours = Int((left / 3600).rounded())
        let long = hours >= 48 ? "\(hours / 24) days" : StudioFormat.count(max(1, hours), "hour")
        return "\(StudioFormat.bytes(free)) free, room for about \(long)."
    }

    // MARK: - Nothing on

    @ViewBuilder private func idle(_ session: Session?) -> some View {
        VStack(alignment: .leading, spacing: 0) {
            Text(session?.game.map { "\($0.name) is open" } ?? "No game in focus")
                .font(.display(54))
                .foregroundStyle(look.ink.color)
                .lineLimit(2)
                .minimumScaleFactor(0.6)
                .shadow(color: look.ground.opacity(0.9), radius: 8)
                .accessibilityAddTraits(.isHeader)
            Text("Recording starts by itself when you open a game.")
                .font(.body)
                .foregroundStyle(look.ink2.color)
                .padding(.top, 8)
            HoleButton(title: "Record now") { model.session("session.start") }
                .disabled(!model.controlsEnabled)
                .opacity(model.controlsEnabled ? 1 : 0.4)
                .padding(.top, 34)
                .padding(.bottom, 22)
            VStack(alignment: .leading, spacing: 4) {
                if let last = session?.lastSession { Text(line(last)) }
                if let session, let room = room(session) { Text(room) }
            }
            .font(.callout)
            .foregroundStyle(look.mute.color)
            .fixedSize(horizontal: false, vertical: true)
            .padding(.bottom, 14)
        }
    }

    private func line(_ last: LastSession) -> String {
        var parts: [String] = []
        if last.duration > 0 { parts.append(StudioFormat.hours(last.duration)) }
        parts.append(StudioFormat.bytes(last.bytes))
        if last.highlightCount > 0 { parts.append(StudioFormat.count(last.highlightCount, "mark")) }
        let when = StudioFormat.dayAndTime(last.endedAt, now: Date()).replacingOccurrences(of: "Today, ", with: "today at ")
        return "Last was \(last.game.name), \(when). \(parts.joined(separator: ", "))."
    }

    // MARK: - Further down

    @ViewBuilder private var below: some View {
        let clips = Array((model.studio?.clips ?? []).prefix(8))
        if !clips.isEmpty {
            HStack(alignment: .firstTextBaseline) {
                Heading("Recently recorded")
                Spacer()
                WordButton("All clips") { model.requestedTab = .clips }
            }
            ScrollView(.horizontal) {
                HStack(alignment: .top, spacing: 14) {
                    ForEach(clips) { clip in
                        ClipTile(clip: clip, named: true) { model.clipRoute = clip.id }.frame(width: 210)
                    }
                }
                .padding(.horizontal, 24)
            }
            .scrollIndicators(.hidden)
            .padding(.horizontal, -24)
            .padding(.top, 10)
        }
        if let session = model.studio?.session, session.recording, !session.highlights.isEmpty {
            Heading("Marks in this one").padding(.top, 34)
            ForEach(Array(session.highlights.enumerated()), id: \.offset) { _, mark in
                HStack {
                    Text(mark.label.flatMap { $0.isEmpty ? nil : $0 } ?? "Mark").foregroundStyle(look.ink.color)
                    Spacer()
                    Text(StudioFormat.ticking(mark.at)).monospacedDigit().foregroundStyle(look.ink2.color)
                }
                .font(.callout)
                .frame(minHeight: 46)
                .overlay(alignment: .bottom) { Hairline() }
            }
        }
        if let audio = model.studio?.stats?.audio, model.studio?.session.playing == true, model.link == .online,
           audio.game != nil || audio.mic != nil || audio.chat != nil {
            Heading("What OBS hears").padding(.top, 34)
            VStack(spacing: 16) {
                level("Game", audio.game)
                level("Mic", audio.mic)
                level("Discord", audio.chat)
            }
            .padding(.top, 14)
        }
    }

    @ViewBuilder private func level(_ name: String, _ value: Double?) -> some View {
        if let value {
            HStack(spacing: 14) {
                Text(name).font(.callout).foregroundStyle(look.ink2.color).frame(width: 74, alignment: .leading)
                CheckerBar(value: value, height: 12)
            }
            .accessibilityElement(children: .combine)
            .accessibilityValue("\(Int(min(1, max(0, value)) * 100)) percent")
        }
    }
}

struct Heading: View {
    let text: String
    @Environment(\.look) private var look
    init(_ text: String) { self.text = text }

    var body: some View {
        Text(text).font(.display(26)).foregroundStyle(look.ink.color).accessibilityAddTraits(.isHeader)
    }
}

/// A recording: its own still, when it was made, how long and how big.
struct ClipTile: View {
    let clip: Clip
    /// Say the game as well, on pages that mix them.
    var named = false
    let open: () -> Void
    @Environment(\.look) private var look

    var body: some View {
        Button(action: open) {
            VStack(alignment: .leading, spacing: 3) {
                LitPicture(reference: clip.thumbnailURL).aspectRatio(16 / 9, contentMode: .fit).padding(.bottom, 6)
                Text(named ? clip.label : clip.rowLabel).font(.subheadline.weight(.semibold)).foregroundStyle(look.ink.color)
                Text(clip.detail(dated: named)).font(.footnote).foregroundStyle(look.mute.color)
            }
            .lineLimit(1)
            .multilineTextAlignment(.leading)
        }
        .buttonStyle(Press())
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("\(named ? clip.label : clip.rowLabel), \(clip.detail(dated: named))")
        .accessibilityAddTraits(.isButton)
    }
}

extension Clip {
    /// "Today, 19:32, 10m, 0.5 GB", without anything the PC has not said.
    func detail(dated: Bool) -> String {
        if writing { return "Still recording" }
        return [dated ? createdAt.map { StudioFormat.dayAndTime($0, now: Date()) } : nil,
                duration.map { $0 < 60 ? "\(Int($0)) s" : StudioFormat.hours($0) },
                bytes.map { StudioFormat.bytes($0) }]
            .compactMap { $0 }.joined(separator: ", ")
    }
}
