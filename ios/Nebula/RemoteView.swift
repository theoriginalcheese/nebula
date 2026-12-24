import SwiftUI
import UIKit

/// Playing the PC's games on this phone, through Moonlight.
struct RemoteView: View {
    @EnvironmentObject private var model: AppModel
    @Environment(\.look) private var look
    @Environment(\.openURL) private var openURL

    var body: some View {
        let peers = model.studio?.peers ?? []
        Page(anchored: true) { height in
            VStack(alignment: .leading, spacing: 0) {
                HStack {
                    Spacer()
                    RecordingNote()
                }
                Spacer(minLength: height * 0.3)
                Text("Stream from \(model.studioHost)")
                    .font(.display(54))
                    .foregroundStyle(look.ink.color)
                    .lineLimit(2)
                    .minimumScaleFactor(0.6)
                    .shadow(color: look.ground.opacity(0.9), radius: 8)
                    .accessibilityAddTraits(.isHeader)
                Text("Stream to this phone through Moonlight. It opens at the picture you set there.")
                    .font(.body)
                    .foregroundStyle(look.ink2.color)
                    .padding(.top, 8)
                ActButton(title: "Start streaming") { model.stream { openMoonlight() } }
                    .disabled(model.link != .online)
                    .opacity(model.link == .online ? 1 : 0.4)
                    .padding(.top, 24)
                VStack(spacing: 0) {
                    if let screen { Fact("This phone’s screen", screen) }
                    Fact("Tailscale on the PC", model.studio.map { $0.settings.tailscale ? "Connected" : "Not connected" } ?? "—")
                }
                .padding(.top, 26)
                .padding(.bottom, 26)
            }
            .frame(minHeight: peers.isEmpty ? height - 24 : max(0, height - 58), alignment: .bottomLeading)

            if !peers.isEmpty {
                Heading("On your Tailscale")
                VStack(spacing: 0) {
                    ForEach(peers) { peer in
                        Fact(peer.name, peer.isHost && peer.online ? "This PC" : peer.online ? "Online" : "Offline")
                    }
                }
                .padding(.top, 6)
            }
        }
    }

    /// canOpenURL is only a hint, so just try, and say so if it fails.
    private func openMoonlight() {
        guard let url = URL(string: "moonlight://") else { return }
        openURL(url) { accepted in
            if !accepted { model.toast("Couldn’t open Moonlight on this phone.") }
        }
    }

    /// What this panel really is, long edge first.
    private var screen: String? {
        guard let screen = UIApplication.shared.connectedScenes.compactMap({ $0 as? UIWindowScene }).first?.screen else { return nil }
        let size = screen.nativeBounds.size
        let long = Int(max(size.width, size.height).rounded()), short = Int(min(size.width, size.height).rounded())
        guard short > 0 else { return nil }
        let rate = screen.maximumFramesPerSecond
        return "\(long) × \(short)\(rate > 0 ? ", \(rate) Hz" : "")"
    }
}
