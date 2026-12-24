import MetalKit
import SwiftUI

/// Where the hole sits on a page, in points.
struct Pose: Equatable {
    var x: CGFloat, y: CGFloat, radius: CGFloat
}

/// The live black hole behind every page. The same drawing as the window's
/// (`spike/web/scene.js`), one cell for every two points.
struct HoleScene: UIViewRepresentable {
    let pose: Pose
    let ramp: [Tone]
    let moving: Bool

    func makeUIView(context: Context) -> HoleUIView { HoleUIView() }
    func updateUIView(_ view: HoleUIView, context: Context) { view.show(pose, ramp, moving: moving) }
}

final class HoleUIView: UIView, MTKViewDelegate {
    private static let device = MTLCreateSystemDefaultDevice()
    /// Built from source at launch, so the app needs no compiled shader file.
    private static let pipeline: MTLRenderPipelineState? = {
        guard let device, let library = try? device.makeLibrary(source: source, options: nil) else { return nil }
        let plan = MTLRenderPipelineDescriptor()
        plan.vertexFunction = library.makeFunction(name: "corner")
        plan.fragmentFunction = library.makeFunction(name: "hole")
        plan.colorAttachments[0].pixelFormat = .bgra8Unorm
        return try? device.makeRenderPipelineState(descriptor: plan)
    }()

    private let queue = HoleUIView.device?.makeCommandQueue()
    private var screen: MTKView?
    private var from = Pose(x: 0, y: 0, radius: 40)
    private var goal = Pose(x: 0, y: 0, radius: 40)
    private var glideStart: CFTimeInterval = 0
    private var tones = Look.idle.ramp
    private var wanted = Look.idle.ramp
    private var placed = false
    private var moving = false
    /// Slow time, which stands still with the picture instead of jumping on.
    private var clock: Double = 40
    private var last: CFTimeInterval = 0
    private static let glide: Double = 0.9

    override init(frame: CGRect) {
        super.init(frame: frame)
        isUserInteractionEnabled = false
        backgroundColor = .black
        layer.magnificationFilter = .nearest
        layer.contentsGravity = .resize
        guard let device = Self.device, Self.pipeline != nil else { return }
        let view = MTKView(frame: bounds, device: device)
        view.colorPixelFormat = .bgra8Unorm
        view.autoResizeDrawable = false
        view.isPaused = true
        view.enableSetNeedsDisplay = false
        view.preferredFramesPerSecond = 20
        view.layer.magnificationFilter = .nearest
        view.delegate = self
        addSubview(view)
        screen = view
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError() }

    override func layoutSubviews() {
        super.layoutSubviews()
        screen?.frame = bounds
        screen?.drawableSize = CGSize(width: max(1, (bounds.width / 2).rounded(.up)),
                                      height: max(1, (bounds.height / 2).rounded(.up)))
        redraw()
    }

    override func didMoveToWindow() {
        super.didMoveToWindow()
        redraw()
    }

    func show(_ pose: Pose, _ ramp: [Tone], moving next: Bool) {
        let now = CACurrentMediaTime()
        let changed = pose != goal || ramp != wanted || next != moving || !placed
        if pose != goal {
            from = placed && next ? place(now) : pose
            goal = pose
            glideStart = now
        }
        if !placed || !next { tones = ramp }
        wanted = ramp
        placed = true
        if next && !moving { last = now }
        moving = next
        screen?.isPaused = !next
        if changed && !next { redraw() }
    }

    private func place(_ now: CFTimeInterval) -> Pose {
        let k = min(1, max(0, (now - glideStart) / Self.glide))
        let e = CGFloat(1 - pow(1 - k, 4))
        return Pose(x: from.x + (goal.x - from.x) * e, y: from.y + (goal.y - from.y) * e,
                    radius: from.radius + (goal.radius - from.radius) * e)
    }

    /// One still frame, for when nothing is allowed to move.
    private func redraw() {
        guard window != nil, bounds.width > 0, !moving else { return }
        if let screen {
            screen.draw()
        } else {
            layer.contents = HolePicture.draw(Int(bounds.width / 2), Int(bounds.height / 2),
                                              centre: CGPoint(x: goal.x / 2, y: goal.y / 2),
                                              radius: Float(goal.radius / 2), ramp: wanted)
        }
    }

    func mtkView(_ view: MTKView, drawableSizeWillChange size: CGSize) {}

    func draw(in view: MTKView) {
        guard let pipeline = Self.pipeline, let drawable = view.currentDrawable,
              let pass = view.currentRenderPassDescriptor, let buffer = queue?.makeCommandBuffer(),
              let encoder = buffer.makeRenderCommandEncoder(descriptor: pass) else { return }
        let now = CACurrentMediaTime()
        let step = moving ? min(0.2, max(0, now - last)) : 0
        last = now
        clock += step
        let k = min(1, step * 4)
        for i in tones.indices { tones[i] = moving ? tones[i].mixed(wanted[i], k) : wanted[i] }
        let at = moving ? place(now) : goal

        var values: [Float] = [Float(at.x / 2), Float(at.y / 2), Float(at.radius / 2), 1.12,
                               Float(clock.truncatingRemainder(dividingBy: 7200))]
        for layer in HolePicture.shear(clock) { values += [layer.turn, layer.seed, layer.weight] }
        for tone in tones { values += [Float(tone.r / 255), Float(tone.g / 255), Float(tone.b / 255)] }
        encoder.setRenderPipelineState(pipeline)
        encoder.setFragmentBytes(values, length: values.count * MemoryLayout<Float>.stride, index: 0)
        encoder.drawPrimitives(type: .triangle, vertexStart: 0, vertexCount: 3)
        encoder.endEncoding()
        buffer.present(drawable)
        buffer.commit()
    }

    private static let source = """
    #include <metal_stdlib>
    using namespace metal;
    vertex float4 corner(uint i [[vertex_id]]) {
        return float4(i == 1 ? 3.0 : -1.0, i == 2 ? 3.0 : -1.0, 0.0, 1.0);
    }
    static float hash(float2 p) {
        p = fract(p * float2(0.1031, 0.1030));
        p += dot(p, p.yx + 33.33);
        return fract((p.x + p.y) * p.x);
    }
    static float gas(float a, float k, float ph) {
        return 0.78 + 0.16 * sin(3.0 * a + ph + k * 0.35) + 0.11 * sin(8.0 * a + ph * 1.7 - k * 0.5)
            + 0.08 * sin(17.0 * a + ph * 2.3 + k * 0.9) + 0.05 * sin(31.0 * a + ph * 3.1);
    }
    constant float grid[16] = {0, 8, 2, 10, 12, 4, 14, 6, 3, 11, 1, 9, 15, 7, 13, 5};
    fragment float4 hole(float4 at [[position]], constant float *u [[buffer(0)]]) {
        float2 p = at.xy, q = p - float2(u[0], u[1]);
        float rs = u[2], t = u[4], d = length(q);
        float s = 0.05 + 0.035 * sin(p.x * 0.013 + 1.3) * sin(p.y * 0.021 + 0.4) + 0.16 * exp(-d / (5.0 * rs));
        float h = hash(p);
        if (h < 0.0022) {
            s += (0.35 + 0.4 * hash(p + 17.0)) * (0.75 + 0.25 * sin(t * 0.5 + h * 90000.0));
        }
        float ring = (d - 1.08 * rs) / (0.06 * rs);
        s += 0.95 * exp(-ring * ring);
        if (q.y < 0.0) {
            float arc = (d - 1.55 * rs) / (0.32 * rs);
            s += 0.7 * exp(-arc * arc) * (0.25 + 0.75 * (-q.y / (d + 0.001)));
        }
        if (d < rs) s = 0.0;
        float v = q.y / 0.22, rd = length(float2(q.x, v));
        if (rd > 1.2 * rs && rd < 4.0 * rs && !(d < rs && q.y < 0.0)) {
            float th = atan2(v, q.x);
            float e = 0.95 * clamp((rd - 1.2 * rs) / (0.25 * rs), 0.0, 1.0)
                * exp(-(rd - 1.45 * rs) / (1.1 * rs)) * (1.0 - 0.45 * cos(th));
            float k = rd / rs * 8.0, w = pow(1.3 * rs / rd, 1.5);
            float g = gas(th - u[5] * w, k, u[6]) * u[7] + gas(th - u[8] * w, k, u[9]) * u[10];
            s += e * g * (1.0 - 0.3 * cos(th));
        }
        float l = clamp(s * u[3] * 4.0, 0.0, 4.0), b = floor(l);
        int2 c = int2(p);
        if (l - b > (grid[(c.y & 3) * 4 + (c.x & 3)] + 0.5) / 16.0) b = min(b + 1.0, 4.0);
        int i = 11 + int(b) * 3;
        return float4(u[i], u[i + 1], u[i + 2], 1.0);
    }
    """
}

/// A game's picture on the stage, broken up into dither where the hole is.
struct Dissolve: View {
    let picture: UIImage
    let focus: CGPoint
    let pose: Pose
    /// How far down the picture reaches before it fades into the ground.
    let foot: CGFloat
    var strength: Double = 1

    var body: some View {
        GeometryReader { box in
            let size = box.size
            let scale = max(size.width / picture.size.width, size.height / picture.size.height)
            let wide = picture.size.width * scale, high = picture.size.height * scale
            Image(uiImage: picture)
                .resizable()
                .frame(width: wide, height: high)
                .offset(x: slide(size.width, wide, focus.x), y: slide(size.height, high, focus.y))
                .frame(width: size.width, height: size.height, alignment: .topLeading)
                .clipped()
                .mask { PixelImage(image: DitherMask.picture(size, pose, foot: foot, strength: strength)) }
        }
        .allowsHitTesting(false)
        .accessibilityHidden(true)
    }

    /// Keeps the point of interest as near the middle as the edges allow.
    private func slide(_ room: CGFloat, _ length: CGFloat, _ at: CGFloat) -> CGFloat {
        min(0, max(room - length, room / 2 - length * at))
    }
}

@MainActor
enum DitherMask {
    private static var kept: [String: CGImage] = [:]

    static func picture(_ size: CGSize, _ pose: Pose, foot: CGFloat, strength: Double) -> CGImage? {
        let key = "\(Int(size.width)) \(Int(size.height)) \(Int(pose.x)) \(Int(pose.y)) \(Int(pose.radius)) \(Int(foot)) \(strength)"
        if let known = kept[key] { return known }
        var out = Pixels(Int((size.width / 2).rounded(.up)), Int((size.height / 2).rounded(.up)))
        let white = Tone(255, 255, 255)
        for j in 0 ..< out.height {
            let y = Double(j * 2)
            let down = clamp((Double(size.height - foot) - y) / 240, 0) * clamp((y + 30) / 150, 0.2)
            for i in 0 ..< out.width {
                let x = Double(i * 2)
                let away = hypot(x - pose.x, (y - pose.y) * 1.2) / pose.radius
                let on = clamp((away - 1.7) / 2.9, 0) * down * strength
                if on * 1.02 > Double(Bayer.at(i, j)) { out.set(i, j, white) }
            }
        }
        let image = out.image
        if kept.count > 8 { kept.removeAll() }
        kept[key] = image
        return image
    }

    private static func clamp(_ v: Double, _ low: Double) -> Double { min(1, max(low, v)) }
}

/// The ground coming up through a page in dither, so words scroll away behind
/// the clock and the page names without a bar.
struct GroundFade: View {
    let edge: VerticalEdge
    let solid: CGFloat
    @Environment(\.look) private var look

    var body: some View {
        let band: CGFloat = 36
        VStack(spacing: 0) {
            // Reaches past the safe area, under the phone's own clock.
            if edge == .top { Rectangle().fill(look.ground).frame(height: solid).padding(.top, -solid) }
            Canvas { context, box in
                var path = Path()
                for j in 0 ..< Int(band / 2) {
                    let k = Float(j) / Float(band / 2)
                    let on = edge == .top ? 1 - k : k
                    for i in 0 ..< Int((box.width / 2).rounded(.up)) where on > Bayer.at(i, j) {
                        path.addRect(CGRect(x: CGFloat(i) * 2, y: CGFloat(j) * 2, width: 2, height: 2))
                    }
                }
                context.fill(path, with: .color(look.ground))
            }
            .frame(height: band)
            // And down to the very edge of the glass.
            if edge == .bottom { Rectangle().fill(look.ground).frame(height: solid + 60).padding(.bottom, -60) }
        }
        .allowsHitTesting(false)
        .accessibilityHidden(true)
    }
}
