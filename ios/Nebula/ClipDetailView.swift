import AVKit
import Photos
import SwiftUI
import UIKit

struct ClipDetailView: View {
    let id: String
    let back: () -> Void
    @EnvironmentObject private var model: AppModel
    @Environment(\.look) private var look
    @Environment(\.calm) private var calm

    @State private var player: AVPlayer?
    @State private var position: Double = 0
    @State private var playing = false
    @State private var fullScreen = false
    @State private var showTrim = false
    @State private var trimIn: Double = 0
    @State private var trimOut: Double = 1
    @State private var shareItem: ShareItem?
    @State private var busy: String?
    @State private var failure: NSKeyValueObservation?
    @State private var lastHighlightHit: Int?
    @State private var scrubbing = false
    @State private var timeObserver: Any?

    private var clip: Clip? {
        model.studio?.clips.first { $0.id == id } ?? model.listed?.first { $0.id == id }
    }

    var body: some View {
        Page { _ in
            HStack {
                WordButton("‹ Back", action: back)
                Spacer()
                if let clip { WordButton("Copy path") { copyFilePath(clip) } }
            }
            .padding(.top, -44)
            if let clip {
                stage(clip).padding(.horizontal, -24).padding(.top, 10)
                Text(clip.label)
                    .font(.display(42))
                    .foregroundStyle(look.ink.color)
                    .lineLimit(2)
                    .minimumScaleFactor(0.6)
                    .padding(.top, 20)
                    .accessibilityAddTraits(.isHeader)
                if let when = clip.createdAt {
                    Text(StudioFormat.dayAndTime(when, now: Date())).font(.callout).foregroundStyle(look.ink2.color)
                }
                scrubber(clip).padding(.top, 18)
                actions(clip).padding(.top, 14)
                facts(clip).padding(.top, 22)
            } else {
                Text("That clip is no longer on \(model.studioHost).")
                    .font(.body).foregroundStyle(look.ink2.color).padding(.top, 40)
            }
        }
        .onAppear { model.playback = true }
        .onDisappear {
            player?.pause()
            if !fullScreen {
                if let observer = timeObserver {
                    player?.removeTimeObserver(observer)
                    timeObserver = nil
                }
                player = nil
                playing = false
            }
            model.playback = false
            model.trimming = false
        }
        // Another page over this one must not leave it talking.
        .onChange(of: model.settingsPresented) { _, away in if away { player?.pause() } }
        .sheet(isPresented: $showTrim, onDismiss: { model.trimming = false }) {
            if let clip {
                trimSheet(clip).sheetGround(look, calm).presentationDetents([.medium, .large])
            }
        }
        .sheet(item: $shareItem) { ShareSheet(url: $0.url) }
        .fullScreenCover(isPresented: $fullScreen) {
            if let player {
                VideoPlayer(player: player).ignoresSafeArea().onTapGesture(count: 2) { fullScreen = false }
            }
        }
    }

    private func stage(_ clip: Clip) -> some View {
        let canStream = model.link != .offline && !clip.writing
        return ZStack {
            LitPicture(reference: clip.thumbnailURL)
            if playing, let player {
                VideoPlayer(player: player)
            } else {
                // The player's own controls take over while the picture runs.
                Button { togglePlayback(clip) } label: {
                    ZStack {
                        Circle().fill(look.ground)
                        Circle().stroke(look.p4, lineWidth: 2)
                        PlayMark().fill(look.p3).frame(width: 20, height: 24).offset(x: 3)
                    }
                    .frame(width: 68, height: 68)
                    .shadow(color: look.p3.opacity(0.6), radius: 12)
                }
                .buttonStyle(Press())
                .disabled(!canStream)
                .opacity(canStream ? 1 : 0.4)
                .accessibilityLabel("Play clip")
            }
        }
        .aspectRatio(16 / 9, contentMode: .fit)
        .onTapGesture(count: 2) { if player != nil { fullScreen = true } }
        .overlay(alignment: .bottomLeading) {
            if model.link == .offline {
                Text("Plays when \(model.studioHost) is back.")
                    .font(.footnote).foregroundStyle(look.ink.color)
                    .padding(.horizontal, 24).padding(.vertical, 10)
            }
        }
    }

    // MARK: - Where you are in it

    private func scrubber(_ clip: Clip) -> some View {
        let total = clip.duration ?? 0
        let safeTotal = max(total, 0.1)
        return VStack(spacing: 6) {
            GeometryReader { box in
                let width = max(1, box.size.width)
                let progress = total > 0 ? min(1, max(0, position / safeTotal)) : 0
                ZStack(alignment: .leading) {
                    CheckerBar(value: progress, height: 10)
                    if total > 0 {
                        ForEach(Array(clip.highlights.enumerated()), id: \.offset) { _, mark in
                            Rectangle()
                                .fill(look.p4)
                                .frame(width: 3, height: 22)
                                .offset(x: min(max(0, width * mark.at / safeTotal - 1.5), width - 3))
                                .accessibilityLabel(mark.label ?? "Mark")
                                .onTapGesture {
                                    position = mark.at
                                    player?.seek(to: CMTime(seconds: mark.at, preferredTimescale: 600))
                                    UIImpactFeedbackGenerator(style: .light).impactOccurred()
                                }
                        }
                    }
                    Rectangle()
                        .fill(look.ink.color)
                        .frame(width: 6, height: 26)
                        .offset(x: min(max(0, width * progress - 3), width - 6))
                }
                .frame(height: 44)
                .contentShape(Rectangle())
                .gesture(
                    DragGesture(minimumDistance: 0)
                        .onChanged { value in
                            guard total > 0, !clip.writing, model.link != .offline else { return }
                            let next = min(total, max(0, total * Double(value.location.x / width)))
                            scrubbing = true
                            checkHighlightCrossing(clip: clip, next: next, total: total)
                            position = next
                        }
                        .onEnded { _ in
                            lastHighlightHit = nil
                            player?.seek(to: CMTime(seconds: position, preferredTimescale: 600)) { _ in
                                scrubbing = false
                            }
                            if player == nil { scrubbing = false }
                        }
                )
            }
            .frame(height: 44)
            .accessibilityElement()
            .accessibilityLabel("Position in the clip")
            .accessibilityValue(StudioFormat.spoken(position))
            .accessibilityAdjustableAction { way in
                guard total > 0, !clip.writing, model.link != .offline else { return }
                position = min(total, max(0, position + (way == .increment ? 10 : -10)))
                player?.seek(to: CMTime(seconds: position, preferredTimescale: 600))
            }
            HStack {
                Text(StudioFormat.length(position))
                Spacer()
                if !clip.highlights.isEmpty { Text(StudioFormat.count(clip.highlights.count, "mark")) }
                Spacer()
                Text(clip.duration.map(StudioFormat.length) ?? "—")
            }
            .font(.footnote)
            .monospacedDigit()
            .foregroundStyle(look.mute.color)
        }
    }

    private func checkHighlightCrossing(clip: Clip, next: Double, total: Double) {
        let tolerance = max(0.5, total * 0.015)
        for (idx, mark) in clip.highlights.enumerated() {
            if abs(next - mark.at) <= tolerance {
                if lastHighlightHit != idx {
                    lastHighlightHit = idx
                    UIImpactFeedbackGenerator(style: .light).impactOccurred()
                }
                return
            }
        }
        lastHighlightHit = nil
    }

    // MARK: - What you can do with it

    private func actions(_ clip: Clip) -> some View {
        let unavailable = model.link == .offline || busy != nil || clip.writing
        return VStack(alignment: .leading, spacing: 8) {
            Flow(gap: 26) {
                ActButton(title: "Save to Photos") { fetch(clip, then: keep) }
                WordButton("Save part") {
                    let length = max(clip.duration ?? 1, 0.1)
                    trimIn = min(position, max(0, length - 1))
                    trimOut = min(length, trimIn + 60)
                    player?.pause()
                    model.trimming = true
                    showTrim = true
                }
                .frame(minHeight: 48)
                WordButton("Share") { fetch(clip) { shareItem = ShareItem(url: $0) } }
                    .frame(minHeight: 48)
            }
            .disabled(unavailable)
            .opacity(unavailable ? 0.4 : 1)
            if let busy {
                HStack(spacing: 10) {
                    ProgressView().tint(look.p4)
                    Text(busy).font(.footnote).foregroundStyle(look.ink2.color)
                }
            } else if clip.writing {
                Text("Still recording. This opens up when it’s finished.")
                    .font(.footnote).foregroundStyle(look.ink2.color)
            }
        }
    }

    private func facts(_ clip: Clip) -> some View {
        VStack(spacing: 0) {
            Fact("Picture", quality(clip))
            Fact("Size", clip.writing ? "—" : StudioFormat.bytes(clip.bytes))
            Fact("Kept on", kept(clip))
            Fact("Folder", clip.folder.isEmpty ? "—" : clip.folder)
        }
    }

    private func kept(_ clip: Clip) -> String {
        let target = model.studio?.settings.offloadTarget.flatMap { $0.isEmpty ? nil : $0 } ?? "the NAS"
        let both = clip.locations.contains("pc") ? "\(model.studioHost) and \(target)" : target
        switch clip.offload {
        case let .moving(progress, _): return "\(model.studioHost), \(Int((progress * 100).rounded()))% copied to \(target)"
        case .queued: return "\(model.studioHost), waiting to copy to \(target)"
        case .done: return both
        case let .failed(reason): return reason
        case .none: return clip.locations.contains("nas") ? both : model.studioHost
        }
    }

    private func quality(_ clip: Clip) -> String {
        guard !clip.resolution.isEmpty else { return "—" }
        let height = clip.resolution.split(separator: "x").last.map(String.init) ?? clip.resolution
        let rate = clip.fps > 0 ? "\(height)p\(clip.fps)" : clip.resolution
        return clip.encoder.isEmpty ? rate : "\(rate), \(clip.encoder)"
    }

    // MARK: - Part of it

    private func trimSheet(_ clip: Clip) -> some View {
        let total = max(clip.duration ?? 1, 0.1)
        let long = trimOut - trimIn > 1200
        return ScrollView {
            VStack(alignment: .leading, spacing: 0) {
                HStack(alignment: .firstTextBaseline) {
                    Text("Save part").font(.display(40)).foregroundStyle(look.ink.color).accessibilityAddTraits(.isHeader)
                    Spacer()
                    WordButton("Cancel") { showTrim = false }
                }
                Text("Drag the ends, then nudge them by a second. The recording on the PC isn’t changed.")
                    .font(.callout).foregroundStyle(look.ink2.color).padding(.top, 4)
                TrimBar(start: $trimIn, end: $trimOut, total: total).frame(height: 56).padding(.top, 24)
                HStack(alignment: .top) {
                    nudge("Start", $trimIn, 0 ... max(0, trimOut - 1))
                    Spacer()
                    nudge("End", $trimOut, min(trimIn + 1, total) ... total)
                }
                .padding(.top, 8)
                Text("\(StudioFormat.length(trimOut - trimIn)) long\(long ? ". The most is 20 minutes" : "").")
                    .font(.callout).foregroundStyle(long ? look.p4 : look.ink2.color).padding(.vertical, 18)
                ActButton(title: "Save to Photos", wide: true) {
                    fetch(clip, part: min(trimIn, trimOut) ... max(trimIn, trimOut), then: keep)
                    showTrim = false
                }
                .disabled(long)
                .opacity(long ? 0.4 : 1)
            }
            .padding(24)
        }
    }

    private func nudge(_ name: String, _ value: Binding<Double>, _ range: ClosedRange<Double>) -> some View {
        VStack(alignment: .leading, spacing: 0) {
            Text(name).font(.footnote).foregroundStyle(look.mute.color)
            Text(StudioFormat.length(value.wrappedValue)).font(.display(34)).monospacedDigit().foregroundStyle(look.ink.color)
            HStack(spacing: 18) {
                ForEach([-1.0, 1.0], id: \.self) { step in
                    WordButton(step < 0 ? "− 1 s" : "+ 1 s") {
                        value.wrappedValue = min(range.upperBound, max(range.lowerBound, value.wrappedValue + step))
                    }
                    .accessibilityLabel("\(name) one second \(step < 0 ? "earlier" : "later")")
                }
            }
        }
    }

    // MARK: - Playing, sharing and Photos

    private func togglePlayback(_ clip: Clip) {
        guard model.link != .offline, let asset = model.streamAsset(clip.id) else { return }
        if player == nil {
            // Heard even with the ring switch on silent, like any video app.
            try? AVAudioSession.sharedInstance().setCategory(.playback, mode: .moviePlayback)
            let item = AVPlayerItem(asset: asset)
            let made = AVPlayer(playerItem: item)
            player = made
            if position > 0 { made.seek(to: CMTime(seconds: position, preferredTimescale: 600)) }
            failure = item.observe(\.status) { item, _ in
                guard item.status == .failed else { return }
                Task { @MainActor in
                    model.toast("The PC couldn’t play that one.")
                    player = nil
                    playing = false
                }
            }
            // The scrubber and the elapsed label follow the player's own clock,
            // and `playing` follows its real state (system pause, end of clip).
            timeObserver = made.addPeriodicTimeObserver(
                forInterval: CMTime(seconds: 0.25, preferredTimescale: 600),
                queue: .main
            ) { time in
                if !scrubbing, time.seconds.isFinite {
                    position = max(0, time.seconds)
                }
                playing = made.timeControlStatus != .paused
            }
        }
        if playing {
            player?.pause()
            playing = false
        } else {
            if let length = clip.duration, position >= length - 0.5 {
                position = 0
                player?.seek(to: .zero)
            }
            player?.play()
            playing = true
        }
    }

    private func copyFilePath(_ clip: Clip) {
        let joined = "\(clip.folder)/\(clip.file)"
        if joined.contains(":\\") || clip.folder.contains(":") || clip.file.contains(":") {
            model.toast("That path stays on \(model.studioHost).")
            return
        }
        UIPasteboard.general.string = joined
        model.toast("Copied file path.")
    }

    /// The PC converts first and says so if it can't.
    private func fetch(_ clip: Clip, part: ClosedRange<Double>? = nil, then use: @escaping (URL) -> Void) {
        busy = "Getting it ready on \(model.studioHost)…"
        Task { @MainActor in
            defer { busy = nil }
            do {
                use(try await model.video(clip.id, part: part))
            } catch {
                model.toast((error as? StudioProblem)?.text ?? "The phone couldn’t keep that video.")
            }
        }
    }

    private func keep(_ file: URL) {
        Task { @MainActor in
            defer { try? FileManager.default.removeItem(at: file) }
            let status = await PHPhotoLibrary.requestAuthorization(for: .addOnly)
            guard status == .authorized || status == .limited else {
                model.toast("Nebula isn’t allowed to add to Photos. Change it in iOS Settings.")
                return
            }
            do {
                try await PHPhotoLibrary.shared().performChanges {
                    PHAssetChangeRequest.creationRequestForAssetFromVideo(atFileURL: file)
                }
                model.toast("Saved to Photos")
            } catch {
                model.toast("Photos couldn’t take that video.")
            }
        }
    }
}

private struct PlayMark: Shape {
    func path(in rect: CGRect) -> Path {
        Path { path in
            path.addLines([rect.origin, CGPoint(x: rect.maxX, y: rect.midY), CGPoint(x: rect.minX, y: rect.maxY)])
            path.closeSubpath()
        }
    }
}

/// A named fact on a line of its own.
struct Fact: View {
    let name: String, value: String
    @Environment(\.look) private var look
    init(_ name: String, _ value: String) { (self.name, self.value) = (name, value) }

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 16) {
            Text(name).foregroundStyle(look.mute.color)
            Spacer(minLength: 0)
            Text(value).foregroundStyle(look.ink.color).multilineTextAlignment(.trailing)
        }
        .font(.callout)
        .padding(.vertical, 13)
        .overlay(alignment: .bottom) { Hairline() }
        .accessibilityElement(children: .combine)
    }
}

private struct TrimBar: View {
    @Binding var start: Double
    @Binding var end: Double
    let total: Double
    @Environment(\.look) private var look

    var body: some View {
        GeometryReader { box in
            let width = max(1, box.size.width - 28)
            let from = min(1, max(0, start / total)), to = min(1, max(0, end / total))
            ZStack(alignment: .leading) {
                Rectangle().fill(look.line).frame(height: 1)
                Checker(filled: true).frame(width: max(2, width * (to - from)), height: 20).offset(x: 14 + width * from)
                handle(from, width) { start = min(end - 0.1, $0 * total) }.accessibilityLabel("Start")
                handle(to, width) { end = max(start + 0.1, $0 * total) }.accessibilityLabel("End")
            }
            .frame(maxHeight: .infinity)
            .coordinateSpace(name: "trim")
        }
    }

    private func handle(_ at: Double, _ width: CGFloat, move: @escaping (Double) -> Void) -> some View {
        Rectangle()
            .fill(look.p4)
            .frame(width: 8, height: 36)
            .frame(width: 28, height: 56)
            .contentShape(Rectangle())
            .gesture(DragGesture(minimumDistance: 0, coordinateSpace: .named("trim")).onChanged { value in
                move(min(1, max(0, Double((value.location.x - 14) / width))))
            })
            .offset(x: width * at)
    }
}

private struct ShareItem: Identifiable {
    var url: URL
    var id: String { return url.absoluteString }
}

private struct ShareSheet: UIViewControllerRepresentable {
    var url: URL

    func makeUIViewController(context: Context) -> UIActivityViewController {
        return UIActivityViewController(activityItems: [url], applicationActivities: nil)
    }

    func updateUIViewController(_ controller: UIActivityViewController, context: Context) {}
}
