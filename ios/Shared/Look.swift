import SwiftUI

/// A colour as the scene's ramp holds it, 0 to 255 a channel.
struct Tone: Equatable, Hashable {
    var r: Double, g: Double, b: Double

    init(_ r: Double, _ g: Double, _ b: Double) { (self.r, self.g, self.b) = (r, g, b) }
    init(_ hex: UInt32) {
        self.init(Double(hex >> 16 & 255), Double(hex >> 8 & 255), Double(hex & 255))
    }

    var color: Color { Color(.sRGB, red: r / 255, green: g / 255, blue: b / 255) }
    func dimmed(_ k: Double) -> Tone { Tone(r * k, g * k, b * k) }
    func mixed(_ other: Tone, _ k: Double) -> Tone {
        Tone(r + (other.r - r) * k, g + (other.g - g) * k, b + (other.b - b) * k)
    }
}

/// The five tones the whole picture is made of, darkest first, and the inks on
/// top. The same numbers as the window's own scene (`obsauto/design_v3.py`).
struct Look: Equatable {
    var ramp: [Tone]
    var ink: Tone
    var ink2: Tone
    var mute: Tone

    static let idle = Look(ramp: [Tone(0x07050C), Tone(0x120A19), Tone(0x3D1538), Tone(0xB8357C), Tone(0xFFC4DE)],
                           ink: Tone(0xFDEAF2), ink2: Tone(0xE9C6D6), mute: Tone(0xBB96AB))
    static let recording = Look(ramp: [Tone(0x090507), Tone(0x1D0C12), Tone(0x5C1C2C), Tone(0xF0646A), Tone(0xFFE3C4)],
                                ink: Tone(0xFFF1E6), ink2: Tone(0xF1CFBD), mute: Tone(0xC4A091))

    /// The scene wears the game's own colour when it has one.
    static func wearing(_ colour: [Int]?, recording live: Bool) -> Look {
        guard let colour, colour.count == 3 else { return live ? .recording : .idle }
        let c = Tone(Double(colour[0]), Double(colour[1]), Double(colour[2]))
        return Look(ramp: [Tone(7, 5, 9), c.dimmed(0.13), c.dimmed(0.42), c, c.mixed(Tone(255, 250, 244), 0.72)],
                    ink: Tone(0xFFF8F2), ink2: Tone(0xD8D0CB), mute: Tone(0xB3ABA7))
    }

    var ground: Color { ramp[0].color }
    var p1: Color { ramp[1].color }
    var p2: Color { ramp[2].color }
    var p3: Color { ramp[3].color }
    var p4: Color { ramp[4].color }
    var line: Color { ink.color.opacity(0.18) }
    /// Words on the solid plate, which is the lightest tone.
    var onPlate: Color { Tone(0x140A0E).color }
}

extension EnvironmentValues {
    private struct LookKey: EnvironmentKey { static let defaultValue = Look.idle }
    var look: Look {
        get { self[LookKey.self] }
        set { self[LookKey.self] = newValue }
    }
}

extension Font {
    /// The window's light condensed display face.
    static func display(_ size: CGFloat, _ weight: Font.Weight = .light) -> Font {
        .system(size: size, weight: weight).width(.condensed)
    }
}

enum Bayer {
    static let grid: [Float] = [0, 8, 2, 10, 12, 4, 14, 6, 3, 11, 1, 9, 15, 7, 13, 5].map { ($0 + 0.5) / 16 }
    @inline(__always) static func at(_ x: Int, _ y: Int) -> Float { grid[(y & 3) * 4 + (x & 3)] }
}

/// A small picture made one pixel at a time, always shown with hard edges.
struct Pixels {
    let width: Int, height: Int
    private(set) var bytes: [UInt8]

    init(_ width: Int, _ height: Int) {
        self.width = max(1, width)
        self.height = max(1, height)
        bytes = [UInt8](repeating: 0, count: self.width * self.height * 4)
    }

    @inline(__always) mutating func set(_ x: Int, _ y: Int, _ tone: Tone) {
        let at = (y * width + x) * 4
        bytes[at] = UInt8(tone.r)
        bytes[at + 1] = UInt8(tone.g)
        bytes[at + 2] = UInt8(tone.b)
        bytes[at + 3] = 255
    }

    var image: CGImage? {
        guard let data = CGDataProvider(data: Data(bytes) as CFData),
              let space = CGColorSpace(name: CGColorSpace.sRGB) else { return nil }
        return CGImage(width: width, height: height, bitsPerComponent: 8, bitsPerPixel: 32, bytesPerRow: width * 4,
                       space: space, bitmapInfo: CGBitmapInfo(rawValue: CGImageAlphaInfo.premultipliedLast.rawValue),
                       provider: data, decode: nil, shouldInterpolate: false, intent: .defaultIntent)
    }
}

/// A made picture stretched over its frame without smoothing.
struct PixelImage: View {
    let image: CGImage?
    var body: some View {
        if let image {
            Image(decorative: image, scale: 1).interpolation(.none).resizable()
        }
    }
}

/// The black hole, worked out on the processor. The app's live one runs on the
/// graphics chip (`HoleScene`); widgets can only show a finished picture.
enum HolePicture {
    /// Sizes are in cells; the caller shows each cell two points wide.
    static func draw(_ width: Int, _ height: Int, centre: CGPoint, radius: Float, ramp: [Tone], time: Float = 40) -> CGImage? {
        guard ramp.count == 5 else { return nil }
        var out = Pixels(width, height)
        let cx = Float(centre.x), cy = Float(centre.y)
        let layers = shear(Double(time))
        for y in 0 ..< out.height {
            for x in 0 ..< out.width {
                let px = Float(x) + 0.5, py = Float(y) + 0.5
                let lit = light(px, py, px - cx, py - cy, radius, time, layers)
                let level: Float = min(4, max(0, lit * 4.48))
                var step = Int(level)
                if level - Float(step) > Bayer.at(x, y) { step = min(step + 1, 4) }
                out.set(x, y, ramp[step])
            }
        }
        return out.image
    }

    /// Two copies of the gas, each wound up for a while and faded over the other.
    static func shear(_ clock: Double) -> [(turn: Float, seed: Float, weight: Float)] {
        [(0.0, 1.0), (0.5, 40.0)].map { offset, seed in
            let c = clock / 64 + offset
            let f = c - c.rounded(.down)
            return (Float((f - 0.5) * 64 * 0.138),
                    Float(seed + c.rounded(.down).truncatingRemainder(dividingBy: 97)),
                    Float(1 - abs(2 * f - 1)))
        }
    }

    private static func hash(_ x: Float, _ y: Float) -> Float {
        var px = x * 0.1031, py = y * 0.1030
        px -= px.rounded(.down)
        py -= py.rounded(.down)
        let k = px * (py + 33.33) + py * (px + 33.33)
        px += k
        py += k
        let v = (px + py) * px
        return v - v.rounded(.down)
    }

    private static func gas(_ a: Float, _ k: Float, _ ph: Float) -> Float {
        // One term a line: Swift takes minutes over the sum written whole.
        var g: Float = 0.78
        g += 0.16 * sin(3 * a + ph + k * 0.35)
        g += 0.11 * sin(8 * a + ph * 1.7 - k * 0.5)
        g += 0.08 * sin(17 * a + ph * 2.3 + k * 0.9)
        g += 0.05 * sin(31 * a + ph * 3.1)
        return g
    }

    private static func light(_ px: Float, _ py: Float, _ qx: Float, _ qy: Float, _ rs: Float, _ t: Float,
                              _ layers: [(turn: Float, seed: Float, weight: Float)]) -> Float {
        let d = (qx * qx + qy * qy).squareRoot()
        var s: Float = 0.05
        s += 0.035 * sin(px * 0.013 + 1.3) * sin(py * 0.021 + 0.4)
        s += 0.16 * exp(-d / (5 * rs))
        let h = hash(px, py)
        if h < 0.0022 {
            let twinkle: Float = 0.75 + 0.25 * sin(t * 0.5 + h * 90000)
            s += (0.35 + 0.4 * hash(px + 17, py + 17)) * twinkle
        }
        let ring = (d - 1.08 * rs) / (0.06 * rs)
        s += 0.95 * exp(-ring * ring)
        if qy < 0 {
            let arc = (d - 1.55 * rs) / (0.32 * rs)
            let above: Float = 0.25 - 0.75 * qy / (d + 0.001)
            s += 0.7 * exp(-arc * arc) * above
        }
        if d < rs { s = 0 }
        let v = qy / 0.22, rd = (qx * qx + v * v).squareRoot()
        if rd > 1.2 * rs, rd < 4 * rs, !(d < rs && qy < 0) {
            let th = atan2(v, qx)
            let rise: Float = min(1, max(0, (rd - 1.2 * rs) / (0.25 * rs)))
            let fall: Float = exp(-(rd - 1.45 * rs) / (1.1 * rs))
            let side: Float = 1 - 0.45 * cos(th)
            let e: Float = 0.95 * rise * fall * side
            let k = rd / rs * 8, w = pow(1.3 * rs / rd, 1.5)
            var g: Float = 0
            for layer in layers { g += gas(th - layer.turn * w, k, layer.seed) * layer.weight }
            s += e * g * (1 - 0.3 * cos(th))
        }
        return s
    }
}

/// Icons placed by hand on a 12 by 12 grid, the window's own (`spike/web/icons.js`).
/// Digits are tones of the ramp, 4 the lightest.
enum PixelIcons {
    static let rows: [String: [String]] = [
        "session": ["....4444....", "..44333333..", ".433..4..33.", ".43...4...3.", "433...4...32", "43....4...32",
                    "43....444.32", "433.......32", ".33......32.", ".333....322.", "..33333322..", "....2222...."],
        "clips": ["............", "444444444444", "3.3.3.3.3.3.", "333333333333", "3...44.....2", "3...4443...2",
                  "3...444433.2", "3...4433...2", "3...33.....2", "222222222222", "2.2.2.2.2.2.", "222222222222"],
        "games": ["............", "............", "..44444443..", ".4433333333.", "433.3333433.", "43...3343432",
                  "433.33334332", "433333333332", "4333....3332", "433......332", ".3........2.", "............"],
        "remote": ["............", ".4444444443.", ".4........3.", ".4..444...3.", ".4.....4..3.", ".4..44..4.3.",
                   ".4....4.4.3.", ".4.4..4.4.3.", ".3333333332.", ".....33.....", "...333322...", "............"],
        "settings": ["............", "..444.......", "334.42222222", "..443.......", "............", ".......444..",
                     "33333334.422", ".......443..", "............", "...444......", "3334.4222222", "...443......"],
        "search": ["............", "...4444.....", "..43..33....", ".43....33...", ".4......3...", ".4......3...",
                   ".43....33...", "..33..333...", "...3333333..", "........333.", ".........32.", "............"],
    ]
}

struct PixelIcon: View {
    let name: String
    var size: CGFloat = 24
    /// Unchosen icons step down one tone, so the chosen one is simply brighter.
    var bright = true
    @Environment(\.look) private var look

    var body: some View {
        Canvas { context, box in
            let cell = box.width / 12
            for (y, row) in (PixelIcons.rows[name] ?? []).enumerated() {
                for (x, mark) in row.enumerated() {
                    guard let tone = mark.wholeNumberValue else { continue }
                    let colour = bright ? look.ramp[tone].color : look.ink.color.opacity([0, 0.2, 0.3, 0.46, 0.66][tone])
                    context.fill(Path(CGRect(x: CGFloat(x) * cell, y: CGFloat(y) * cell, width: cell, height: cell)),
                                 with: .color(colour))
                }
            }
        }
        .frame(width: size, height: size)
        .accessibilityHidden(true)
    }
}

/// A run of checkered squares: under a chosen word, or as far along as a value.
struct Checker: View {
    var filled = false
    var cell: CGFloat = 2
    @Environment(\.look) private var look

    var body: some View {
        Canvas { context, box in
            if filled { context.fill(Path(CGRect(origin: .zero, size: box)), with: .color(look.p2)) }
            var path = Path()
            for y in 0 ..< Int((box.height / cell).rounded(.up)) {
                for x in stride(from: y & 1, to: Int((box.width / cell).rounded(.up)), by: 2) {
                    path.addRect(CGRect(x: CGFloat(x) * cell, y: CGFloat(y) * cell, width: cell, height: cell))
                }
            }
            context.fill(path, with: .color(look.p3))
        }
        .accessibilityHidden(true)
    }
}

/// How full something is: checkered as far as it goes, a hairline after it.
struct CheckerBar: View {
    let value: Double
    var height: CGFloat = 8
    @Environment(\.look) private var look

    var body: some View {
        GeometryReader { box in
            ZStack(alignment: .leading) {
                Rectangle().fill(look.line).frame(height: 1)
                Checker(filled: true).frame(width: (box.size.width * min(1, max(0, value)) / 2).rounded() * 2)
            }
            .frame(maxHeight: .infinity)
        }
        .frame(height: height)
    }
}

/// The square that means "this is being recorded".
struct RecMark: View {
    var paused = false
    var size: CGFloat = 8
    @Environment(\.look) private var look

    var body: some View {
        Group {
            if paused {
                HStack(spacing: size / 4) {
                    Rectangle()
                    Rectangle()
                }
            } else {
                Rectangle()
            }
        }
        .foregroundStyle(look.p3)
        .frame(width: size, height: size)
        .accessibilityHidden(true)
    }
}
