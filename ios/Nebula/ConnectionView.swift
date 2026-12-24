import SwiftUI

/// Pairing: scan, paste, or type what the PC says.
struct ConnectionView: View {
    let title: String
    @EnvironmentObject private var model: AppModel
    @Environment(\.look) private var look

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            Text(title).font(.display(46)).foregroundStyle(look.ink.color).accessibilityAddTraits(.isHeader)
            Text("On the PC, run tools/pair_phone.py and point this phone’s Camera at the code. Or copy the code and paste it here.")
                .font(.callout)
                .foregroundStyle(look.ink2.color)
                .fixedSize(horizontal: false, vertical: true)
                .padding(.top, 6)
            PasteButton(payloadType: String.self) { texts in
                if let text = texts.first {
                    Task { @MainActor in model.offerPairing(text) }
                }
            }
            .labelStyle(.titleAndIcon)
            .buttonBorderShape(.roundedRectangle(radius: 6))
            .tint(look.p2)
            .padding(.top, 18)

            Text("Or type it in").font(.display(24)).foregroundStyle(look.ink.color).padding(.top, 28)
            Field(name: "Address", text: $model.hostField, keyboard: .URL)
            Field(name: "Port", text: $model.portField, keyboard: .numberPad)
            Field(name: "Token", text: $model.tokenField, secret: true)
            if model.hasSavedToken {
                Text("A token is already saved on this phone. Leave Token blank to keep it.")
                    .font(.footnote).foregroundStyle(look.mute.color).padding(.top, 10)
            }
            if let notice = model.notice {
                HStack(alignment: .firstTextBaseline, spacing: 10) {
                    RecMark()
                    Text(notice).font(.callout.weight(.medium)).foregroundStyle(look.ink.color)
                }
                .padding(.top, 18)
            }
            HStack(spacing: 26) {
                ActButton(title: "Connect") { model.connectFromFields() }
                if model.hasSavedToken { WordButton("Unpair") { model.unpair() } }
            }
            .padding(.top, 24)
        }
    }
}
