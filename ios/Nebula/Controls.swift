import CoreText
import SwiftUI
import UIKit

extension EnvironmentValues {
    private struct CalmKey: EnvironmentKey { static let defaultValue = false }
    /// Nothing may move: the phone asks for less motion, or the person did here.
    var calm: Bool {
        get { self[CalmKey.self] }
        set { self[CalmKey.self] = newValue }
    }
}

struct Press: ButtonStyle {
    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .opacity(configuration.isPressed ? 0.55 : 1)
            .contentShape(Rectangle())
    }
}

/// The one solid button on a page.
struct ActButton: View {
    let title: String
    var wide = false
    let action: () -> Void
    @Environment(\.look) private var look

    var body: some View {
        Button(action: action) {
            Text(title)
                .font(.callout.weight(.semibold))
                .foregroundStyle(look.onPlate)
                .multilineTextAlignment(.center)
                .padding(.horizontal, 22)
                .padding(.vertical, 12)
                .frame(maxWidth: wide ? .infinity : nil, minHeight: 48)
                .background(look.p4, in: RoundedRectangle(cornerRadius: 6))
        }
        .buttonStyle(Press())
    }
}

/// Everything else you can press is a word.
struct WordButton: View {
    let title: String
    var strong = false
    let action: () -> Void
    @Environment(\.look) private var look

    init(_ title: String, strong: Bool = false, action: @escaping () -> Void) {
        (self.title, self.strong, self.action) = (title, strong, action)
    }

    var body: some View {
        Button(action: action) {
            Text(title)
                .font(.callout.weight(.medium))
                .foregroundStyle(strong ? look.p4 : look.ink2.color)
                .frame(minHeight: 44)
        }
        .buttonStyle(Press())
    }
}

/// Words to choose between; the chosen one is underlined in checkers.
struct Choice<Value: Hashable>: View {
    let options: [(value: Value, title: String)]
    let chosen: Value
    var font: Font = .callout.weight(.medium)
    let pick: (Value) -> Void
    @Environment(\.look) private var look

    var body: some View {
        Flow(gap: 22) {
            ForEach(options, id: \.value) { option in
                let on = option.value == chosen
                Button { pick(option.value) } label: {
                    Text(option.title)
                        .font(font)
                        .foregroundStyle(on ? look.ink.color : look.mute.color)
                        .padding(.bottom, 8)
                        .overlay(alignment: .bottom) { if on { Checker().frame(height: 4) } }
                        .frame(minHeight: 44)
                }
                .buttonStyle(Press())
                .accessibilityAddTraits(on ? .isSelected : [])
            }
        }
    }
}

/// Lays words out in lines, like text.
struct Flow: Layout {
    var gap: CGFloat = 12
    var lineGap: CGFloat = 0

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        place(subviews, width: proposal.width ?? .infinity).size
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        for (view, at) in zip(subviews, place(subviews, width: bounds.width).points) {
            view.place(at: CGPoint(x: bounds.minX + at.x, y: bounds.minY + at.y),
                       proposal: ProposedViewSize(width: min(bounds.width, view.sizeThatFits(.unspecified).width), height: nil))
        }
    }

    private func place(_ views: Subviews, width: CGFloat) -> (points: [CGPoint], size: CGSize) {
        var points: [CGPoint] = [], x: CGFloat = 0, y: CGFloat = 0, line: CGFloat = 0, wide: CGFloat = 0
        for view in views {
            let free = view.sizeThatFits(.unspecified)
            let size = free.width > width ? view.sizeThatFits(ProposedViewSize(width: width, height: nil)) : free
            if x > 0, x + size.width > width {
                x = 0
                y += line + lineGap
                line = 0
            }
            points.append(CGPoint(x: x, y: y))
            x += size.width + gap
            wide = max(wide, x - gap)
            line = max(line, size.height)
        }
        return (points, CGSize(width: wide, height: y + line))
    }
}

/// The window's square switch.
struct SquareSwitch: ToggleStyle {
    @Environment(\.look) private var look

    func makeBody(configuration: Configuration) -> some View {
        Button { configuration.isOn.toggle() } label: {
            HStack(spacing: 16) {
                configuration.label.frame(maxWidth: .infinity, alignment: .leading)
                ZStack(alignment: configuration.isOn ? .trailing : .leading) {
                    if configuration.isOn { Checker(filled: true) }
                    Rectangle().strokeBorder(configuration.isOn ? look.p3 : look.mute.color, lineWidth: 1)
                    Rectangle()
                        .fill(configuration.isOn ? look.p4 : look.mute.color)
                        .frame(width: 16, height: 16)
                        .padding(4)
                }
                .frame(width: 44, height: 24)
            }
            .frame(minHeight: 44)
        }
        .buttonStyle(Press())
        .accessibilityRepresentation { Toggle(isOn: configuration.$isOn) { configuration.label } }
    }
}

struct Hairline: View {
    @Environment(\.look) private var look
    var body: some View { Rectangle().fill(look.line).frame(height: 1).accessibilityHidden(true) }
}

/// The black disc with a lit rim that ends a recording.
struct EclipseButton: View {
    let title: String
    let action: () -> Void
    @Environment(\.look) private var look

    var body: some View {
        Button(action: action) {
            HStack(spacing: 20) {
                ZStack {
                    Circle().fill(look.ground)
                    Circle().stroke(look.p4, lineWidth: 2)
                    Rectangle().fill(look.p3).frame(width: 16, height: 16)
                }
                .frame(width: 56, height: 56)
                .shadow(color: look.p3.opacity(0.6), radius: 10)
                Text(title).font(.display(30)).foregroundStyle(look.ink.color)
            }
            .padding(.vertical, 8)
        }
        .buttonStyle(Press())
        .accessibilityLabel(title)
    }
}

/// Light streaming past a small black hole, with the words in it
/// (`spike/web/recbtn.js`, the same drawing).
struct HoleButton: View {
    let title: String
    let action: () -> Void
    @Environment(\.look) private var look
    @Environment(\.calm) private var calm
    @Environment(\.isEnabled) private var enabled

    var body: some View {
        Button(action: action) {
            TimelineView(.animation(minimumInterval: 0.05, paused: calm || !enabled)) { at in
                PixelImage(image: HoleLight.draw(look.ramp, at.date.timeIntervalSinceReferenceDate, still: calm))
                    .frame(width: 320, height: 108)
            }
            .frame(width: 224, height: 60, alignment: .topLeading)
            .fixedSize()
            .offset(x: -40, y: -24)
            .frame(width: 224, height: 60, alignment: .topLeading)
            .overlay(alignment: .leading) {
                Text(title)
                    .font(.display(26, .regular))
                    .foregroundStyle(look.ink.color)
                    .shadow(color: look.ground, radius: 2)
                    .shadow(color: look.ground, radius: 7)
                    .padding(.leading, 72)
            }
        }
        .buttonStyle(Press())
        .accessibilityLabel(title)
    }
}

enum HoleLight {
    private struct Dot {
        let x: Int, y: Int
        let along: Double, d: Double, grain: Double, fade: Double, flow: Double, glow: Double, turn: Double
    }

    private static let wide = 160, high = 54, hole = 7.0, ring = 8.4
    private static let table: [Double] = (0 ..< 4096).map {
        let s = sin(Double($0) * 127.1 + 311.7) * 43758.5453
        return s - s.rounded(.down)
    }

    private static let dots: [Dot] = {
        var out: [Dot] = []
        for y in 0 ..< high {
            for x in 0 ..< wide {
                let dx = Double(x - 37), dy = Double(y - 27) + 0.5
                let d = hypot(dx, dy)
                let past = hypot(Double(max(0, max(35 - x, x - 117))), dy) - 15
                let fade = 1 - smooth(-10, x > 100 ? 20 : 11, past)
                let grain = Double(Bayer.at(x, y))
                if d > ring, fade <= grain * 0.6 + table[(y * wide + x) % 4096] * 0.4 { continue }
                let words = x > 53 && x < 112 && abs(dy) < 8
                out.append(Dot(x: x, y: y, along: Double(x) / 11, d: d, grain: grain,
                               fade: d <= ring ? 1 : (0.35 + 0.65 * fade) * (words ? 0.6 : 1),
                               flow: dy * (1 - 64 / max(0.5, d * d)),
                               glow: max(0, 0.75 - (d - ring) / 9), turn: atan2(dy, dx) * 2))
            }
        }
        return out
    }()

    static func draw(_ ramp: [Tone], _ seconds: Double, still: Bool) -> CGImage? {
        guard ramp.count == 5 else { return nil }
        // The pattern repeats every 128 cells of drift, so the clock can wrap.
        let drift = still ? 9 : (seconds * 0.55).truncatingRemainder(dividingBy: 1024)
        var out = Pixels(wide, high)
        for p in dots {
            var v = 0.0
            if p.d >= hole {
                if p.d < ring {
                    v = 1
                } else {
                    let gas = noise(p.along - drift * 1.5 + 4096, p.flow * 0.55 + 20) - 0.27
                    v = 0.08 + p.glow * (0.7 + 0.3 * sin(p.turn - drift * 2))
                    v += gas * 1.05 * clamp(1.15 - abs(p.flow) / 20)
                    v = clamp(v) * p.fade
                }
            }
            var k = Int(v * 4)
            if v * 4 - Double(k) > p.grain { k += 1 }
            if k == 0, p.d >= hole { continue }
            out.set(p.x, p.y, ramp[min(4, k)])
        }
        return out.image
    }

    private static func noise(_ x: Double, _ y: Double) -> Double {
        let i = Int(x.rounded(.down)), j = Int(y.rounded(.down))
        var u = x - Double(i), v = y - Double(j)
        u = u * u * (3 - 2 * u)
        v = v * v * (3 - 2 * v)
        let a = (j & 63) * 64, b = ((j + 1) & 63) * 64, k = i & 63, l = (i + 1) & 63
        let top = table[a + k] * (1 - u) + table[a + l] * u
        let low = table[b + k] * (1 - u) + table[b + l] * u
        return top * (1 - v) + low * v
    }

    private static func clamp(_ v: Double) -> Double { min(1, max(0, v)) }
    private static func smooth(_ a: Double, _ b: Double, _ v: Double) -> Double {
        let k = clamp((v - a) / (b - a))
        return k * k * (3 - 2 * k)
    }
}

/// The recording clock, its digits dithered out of the scene's own tones.
struct DitherClock: View {
    /// Nil when the PC has not said when the recording began.
    let seconds: TimeInterval?
    @Environment(\.look) private var look

    var body: some View {
        let text = seconds.map(StudioFormat.ticking) ?? "—"
        let drawn = DitherText.draw(text, ramp: look.ramp)
        PixelImage(image: drawn)
            .aspectRatio(drawn.map { CGFloat($0.width) / CGFloat($0.height) } ?? 4, contentMode: .fit)
            .frame(maxWidth: drawn.map { CGFloat($0.width) * 2 }, alignment: .leading)
            .accessibilityElement()
            .accessibilityLabel(seconds.map(StudioFormat.spoken) ?? "Elapsed time unknown")
    }
}

enum DitherText {
    static func draw(_ text: String, ramp: [Tone], size: CGFloat = 46) -> CGImage? {
        guard ramp.count == 5 else { return nil }
        let base = UIFont.systemFont(ofSize: size, weight: .semibold, width: .condensed)
        // Digits that all take the same room, so the clock does not shuffle.
        let font = UIFont(descriptor: base.fontDescriptor.addingAttributes([.featureSettings: [[
            UIFontDescriptor.FeatureKey.type: kNumberSpacingType,
            UIFontDescriptor.FeatureKey.selector: kMonospacedNumbersSelector,
        ]]]), size: size)
        let line = CTLineCreateWithAttributedString(NSAttributedString(string: text, attributes: [
            .font: font, .foregroundColor: UIColor.white,
        ]))
        let width = Int(CTLineGetTypographicBounds(line, nil, nil, nil).rounded(.up)) + 2
        let height = Int(font.capHeight.rounded(.up)) + 4
        var alpha = [UInt8](repeating: 0, count: width * height)
        let drew = alpha.withUnsafeMutableBytes { room -> Bool in
            guard let context = CGContext(data: room.baseAddress, width: width, height: height, bitsPerComponent: 8,
                                          bytesPerRow: width, space: CGColorSpaceCreateDeviceGray(),
                                          bitmapInfo: CGImageAlphaInfo.none.rawValue) else { return false }
            context.textPosition = CGPoint(x: 1, y: 2)
            CTLineDraw(line, context)
            return true
        }
        guard drew else { return nil }
        var out = Pixels(width, height)
        for y in 0 ..< height {
            for x in 0 ..< width {
                let a = Double(alpha[y * width + x]) / 255
                if a < 0.3 { continue }
                let v = 1.9 + a * (1.3 + 0.9 * (1 - Double(y) / Double(height)))
                let step = Int(v) + (v - v.rounded(.down) > Double(Bayer.at(x, y)) ? 1 : 0)
                out.set(x, y, ramp[min(4, step)])
            }
        }
        return out.image
    }
}

/// A picture from the PC with the hole's light along its edge.
struct LitPicture: View {
    let reference: String?
    var chosen = false
    var focus = CGPoint(x: 0.5, y: 0.4)
    @EnvironmentObject private var model: AppModel
    @Environment(\.look) private var look
    @State private var picture: UIImage?

    var body: some View {
        look.p1
            .overlay {
                if let picture {
                    Image(uiImage: picture).resizable().scaledToFill()
                } else {
                    // Nothing to show yet: the ground, never a made-up picture.
                    Checker().opacity(0.14)
                }
            }
            .overlay {
                LinearGradient(colors: [look.p3.opacity(chosen ? 0.5 : 0.28), .clear, look.ground.opacity(0.3)],
                               startPoint: .topLeading, endPoint: .bottomTrailing)
                    .blendMode(.screen)
            }
            .clipShape(RoundedRectangle(cornerRadius: 6))
            .overlay {
                RoundedRectangle(cornerRadius: 6)
                    .strokeBorder(LinearGradient(colors: [look.p4.opacity(chosen ? 1 : 0.55), .clear],
                                                 startPoint: .topLeading, endPoint: .bottomTrailing),
                                  lineWidth: chosen ? 2 : 1)
            }
            .contentShape(RoundedRectangle(cornerRadius: 6))
            .accessibilityHidden(true)
            .task(id: "\(reference ?? "") \(model.link == .online)") {
                guard let found = await StillStore.shared.picture(reference, model) else { return }
                picture = found
            }
            .onChange(of: reference) { picture = nil }
    }
}

/// Stills from the PC, which wants the token, or a cover from the web, which
/// must never be sent it.
@MainActor
final class StillStore {
    static let shared = StillStore()
    private let kept = NSCache<NSString, UIImage>()

    func known(_ reference: String?) -> UIImage? {
        reference.flatMap { kept.object(forKey: $0 as NSString) }
    }

    func picture(_ reference: String?, _ model: AppModel) async -> UIImage? {
        guard let reference, !reference.isEmpty else { return nil }
        if let known = known(reference) { return known }
        let request = reference.hasPrefix("/")
            ? model.request(reference)
            : URL(string: reference).flatMap { $0.scheme == "https" ? URLRequest(url: $0) : nil }
        guard let request,
              let (data, reply) = try? await URLSession.shared.data(for: request),
              (reply as? HTTPURLResponse)?.statusCode == 200,
              let image = await Task.detached(operation: { StudioLink.shrink(data, width: 1600) }).value
        else { return nil }
        kept.setObject(image, forKey: reference as NSString)
        return image
    }
}
