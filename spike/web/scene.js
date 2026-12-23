/* The live scene behind the window: a dithered black hole, or a galaxy drawn
 * in characters. One canvas, WebGL2, no libraries.
 *
 * Why the GPU: the design mock-up drew both on the CPU, 230,000 pixels a frame,
 * on a machine that is also running a game and an encoder. Here the hole is one
 * fragment shader at half size, and the galaxy is 7,800 projected points (about
 * a millisecond) plus one textured quad.
 *
 * Nothing here knows about OBS. app.js says which scene, how warm, and how
 * hard to work; the scene never asks for data. */
"use strict";

(function () {
  const DISC_CYCLE = 64;    // seconds before a sheared layer is quietly replaced
  const ARM_CYCLE = 40;
  const ROT_RATE = 0.06 * 2.3;        // voted: one disc turn in 45 seconds
  const CELL_W = 8, CELL_H = 13;
  const RAMP = " .:-=+*#%@";
  const STAR = RAMP.length;           // the four-point star, last in the atlas
  const GLYPH_FONT = '600 12px "Cascadia Mono", Consolas, monospace';
  const FPS = { full: 22, slow: 12 };
  const GLIDE_MS = 900;

  const VERT = `#version 300 es
void main() {
  vec2 p = vec2((gl_VertexID << 1) & 2, gl_VertexID & 2);
  gl_Position = vec4(p * 2.0 - 1.0, 0.0, 1.0);
}`;

  const HOLE_FRAG = `#version 300 es
precision highp float;
uniform vec2 uSize, uCentre;
uniform float uRs, uGain, uTime;
uniform vec3 uLayerA, uLayerB;   // shear time, noise phase, weight
uniform vec3 uRamp[5];
out vec4 frag;

float hash(vec2 p) {
  p = fract(p * vec2(0.1031, 0.1030));
  p += dot(p, p.yx + 33.33);
  return fract((p.x + p.y) * p.x);
}
float bayer(ivec2 p) {
  int m[16] = int[16](0,8,2,10,12,4,14,6,3,11,1,9,15,7,13,5);
  return (float(m[(p.y & 3) * 4 + (p.x & 3)]) + 0.5) / 16.0;
}
float gas(float a, float k, float ph) {
  return 0.78 + 0.16 * sin(3.0 * a + ph + k * 0.35) + 0.11 * sin(8.0 * a + ph * 1.7 - k * 0.5)
       + 0.08 * sin(17.0 * a + ph * 2.3 + k * 0.9) + 0.05 * sin(31.0 * a + ph * 3.1);
}
void main() {
  vec2 p = vec2(gl_FragCoord.x, uSize.y - gl_FragCoord.y) - 0.5;
  vec2 q = p - uCentre;
  float d = length(q);
  float s = 0.05 + 0.035 * sin(p.x * 0.013 + 1.3) * sin(p.y * 0.021 + 0.4)
          + 0.16 * exp(-d / (5.0 * uRs));
  float h = hash(p);
  if (h < 0.0022) {
    float tw = 0.75 + 0.25 * sin(uTime * 0.5 + h * 90000.0);
    s += (0.35 + 0.4 * hash(p + 17.0)) * tw;
  }
  float ring = (d - 1.08 * uRs) / (0.06 * uRs);
  s += 0.95 * exp(-ring * ring);
  if (q.y < 0.0) {
    float arc = (d - 1.55 * uRs) / (0.32 * uRs);
    s += 0.7 * exp(-arc * arc) * (0.25 + 0.75 * (-q.y / (d + 0.001)));
  }
  if (d < uRs) s = 0.0;

  // The disc is a flat ring seen nearly edge on, so un-squash y to walk it.
  float v = q.y / 0.22, rd = length(vec2(q.x, v));
  if (rd > 1.2 * uRs && rd < 4.0 * uRs && !(d < uRs && q.y < 0.0)) {
    float th = atan(v, q.x);
    float e = 0.95 * clamp((rd - 1.2 * uRs) / (0.25 * uRs), 0.0, 1.0)
            * exp(-(rd - 1.45 * uRs) / (1.1 * uRs)) * (1.0 - 0.45 * cos(th));
    float k = rd / uRs * 8.0, w = pow(1.3 * uRs / rd, 1.5);
    float g = gas(th - uLayerA.x * w, k, uLayerA.y) * uLayerA.z
            + gas(th - uLayerB.x * w, k, uLayerB.y) * uLayerB.z;
    s += e * g * (1.0 - 0.3 * cos(th));   // the side coming towards you is brighter
  }
  float l = clamp(s * uGain * 4.0, 0.0, 4.0), b = floor(l);
  if (l - b > bayer(ivec2(p))) b = min(b + 1.0, 4.0);
  frag = vec4(uRamp[int(b)], 1.0);
}`;

  const GALAXY_FRAG = `#version 300 es
precision highp float;
precision highp sampler2D;
uniform vec2 uSize;
uniform ivec2 uCell;             // one character, in device pixels
uniform sampler2D uCells, uAtlas;
uniform vec3 uRamp[4];           // ground, arm, edge, core
out vec4 frag;
void main() {
  ivec2 p = ivec2(gl_FragCoord.x, uSize.y - gl_FragCoord.y);
  ivec2 c = p / uCell;
  vec4 t = texelFetch(uCells, c, 0) * 255.0;
  frag = vec4(uRamp[0], 1.0);
  int glyph = int(t.r + 0.5);
  if (glyph == 0) return;
  float ink = texelFetch(uAtlas, ivec2(glyph, 0) * uCell + p % uCell, 0).a;
  float band = t.g / 255.0;
  vec3 hue = band < 0.5 ? mix(uRamp[1], uRamp[2], band * 2.0)
                        : mix(uRamp[2], uRamp[3], band * 2.0 - 1.0);
  frag.rgb = mix(uRamp[0], hue, ink * t.b / 255.0);
}`;

  const clamp = (v, a, b) => Math.min(b, Math.max(a, v));
  const fract = (v) => v - Math.floor(v);
  function rng(seed) {
    let a = seed >>> 0;
    return () => {
      a = (a + 0x6d2b79f5) | 0;
      let t = Math.imul(a ^ (a >>> 15), 1 | a);
      t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
  }
  function parseStops(name) {
    return getComputedStyle(document.documentElement).getPropertyValue(name)
      .trim().split(/\s+/).map((h) => {
        const n = parseInt(h.slice(1), 16);
        return [n >> 16 & 255, n >> 8 & 255, n & 255];
      });
  }
  /* idle and recording colours, blended. Flat floats for a uniform array. */
  function blendStops(pal, warm) {
    const out = [];
    pal.idle.forEach((c, i) => c.forEach((v, j) => {
      out.push((v + (pal.rec[i][j] - v) * warm) / 255);
    }));
    return out;
  }

  /* A game's own colour, as a ramp the scene can wear. Eased, never cut. */
  let tint = null, worn = null, wornKind = "", dts = 0;
  function tintRamp(c, n) {
    const m = (a, b, t) => a.map((v, i) => v + (b[i] - v) * t), k = (t) => c.map((v) => v * t), w = [255, 250, 244];
    return n === 5 ? [[7, 5, 9], k(0.13), k(0.42), c, m(c, w, 0.72)] : [[6, 5, 11], k(0.78), m(c, w, 0.3), m(c, w, 0.86)];
  }
  function wear(pal) {
    const to = tint ? tintRamp(tint, pal.idle.length).flat().map((v) => v / 255) : blendStops(pal, warm);
    if (!worn || wornKind !== kind || mode === "still") { worn = to; wornKind = kind; return worn; }
    const e = 1 - Math.exp(-dts * 4);
    worn = worn.map((v, i) => v + (to[i] - v) * e);
    return worn;
  }

  /* --- the galaxy's stars, once ------------------------------------------ */
  function makeStars() {
    const r = rng(42), gauss = () => {
      const u = Math.max(r(), 1e-6);
      return Math.sqrt(-2 * Math.log(u)) * Math.cos(6.28318 * r());
    };
    // radius (0..1), angle, height, own speed, weight, peak, cycle offset (-1: none)
    const out = [];
    const add = (rr, a, z, w, pk, off) => out.push(rr, a, z, 0.05 / (0.25 + rr), w, pk, off);
    for (let i = 0; i < 6200; i++) {
      const t = Math.pow(r(), 0.62);
      const a = (i % 2) * Math.PI + t * 5.2 + gauss() * (0.36 + 0.3 * t);
      const z = gauss() * 0.053 * (1 - t), rr = t * (1 + gauss() * 0.12);
      const hot = t < 0.18 || r() < 0.07;
      const [w, pk] = hot ? [0.34, 1] : t < 0.55 ? [0.2, 0.45] : [0.16, 0.1];
      add(rr, a, z, w, pk, r());
    }
    for (let i = 0; i < 900; i++) add(Math.abs(gauss()) * 0.16, r() * 6.283, gauss() * 0.07, 0.55, 1, -1);
    for (let i = 0; i < 700; i++) add(Math.sqrt(r()) * 1.25, r() * 6.283, gauss() * 0.08, 0.13, 0.2, -1);
    return new Float32Array(out);
  }

  let canvas = null, gl = null, hole = null, galaxy = null;
  let kind = "hole", mode = "off", warm = 0, warmTo = 0, elapsed = -1;
  let clock = 0, last = 0, timer = 0, raf = 0, dirty = true;
  let frames = 0, cost = 0;

  function program(frag, names) {
    const p = gl.createProgram();
    for (const [type, src] of [[gl.VERTEX_SHADER, VERT], [gl.FRAGMENT_SHADER, frag]]) {
      const s = gl.createShader(type);
      gl.shaderSource(s, src);
      gl.compileShader(s);
      gl.attachShader(p, s);
      gl.deleteShader(s);
    }
    gl.linkProgram(p);
    if (!gl.getProgramParameter(p, gl.LINK_STATUS) && !gl.isContextLost()) {
      throw new Error("scene shader: " + gl.getProgramInfoLog(p));
    }
    const u = {};
    names.forEach((n) => { u[n] = gl.getUniformLocation(p, n); });
    return { p, u };
  }
  function texture() {
    const t = gl.createTexture();
    gl.bindTexture(gl.TEXTURE_2D, t);
    for (const [k, v] of [[gl.TEXTURE_MIN_FILTER, gl.NEAREST], [gl.TEXTURE_MAG_FILTER, gl.NEAREST],
      [gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE], [gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE]]) {
      gl.texParameteri(gl.TEXTURE_2D, k, v);
    }
    return t;
  }

  function build() {
    gl.bindVertexArray(gl.createVertexArray());
    hole = program(HOLE_FRAG, ["uSize", "uCentre", "uRs", "uGain", "uTime", "uLayerA", "uLayerB", "uRamp"]);
    hole.pal = { idle: parseStops("--scene-hole-idle"), rec: parseStops("--scene-hole-rec") };
    galaxy = program(GALAXY_FRAG, ["uSize", "uCell", "uCells", "uAtlas", "uRamp"]);
    galaxy.pal = { idle: parseStops("--scene-galaxy-idle"), rec: parseStops("--scene-galaxy-rec") };
    galaxy.cells = texture();
    galaxy.atlas = texture();
    galaxy.dpr = 0;
  }

  /* Where the scene's centre sits, in CSS pixels. The layout reads this too,
   * so the picture and the orbit menu can never drift off the hole. */
  /* Where the hole (or the galaxy) sits, as shares of the window. "home" is the
   * Session page, "aside" makes room for the OBS view, and "page" is mostly out
   * of the top right corner so rows of text have a quiet ground. */
  const POSES = {
    home:  { x: 0.55, y: 0.41, rw: 0.088, rh: 0.142, min: 80, max: 190 },
    aside: { x: 0.75, y: 0.30, rw: 0.060, rh: 0.094, min: 60, max: 120 },
    page:  { x: 0.90, y: -0.34, rw: 0.100, rh: 0.164, min: 90, max: 200 },
  };
  let pose = POSES.home, from = null, glideStart = 0;
  function at(p) {
    if (p.pr) return { x: p.px, y: p.py, r: p.pr };
    const w = innerWidth, h = innerHeight;
    return { x: w * p.x, y: h * p.y, r: clamp(Math.min(w * p.rw, h * p.rh), p.min, p.max) };
  }
  const place = () => at(pose);       // where it is going, which is what CSS needs
  function placeNow() {
    const to = place();
    if (!from) return to;
    const t = Math.min(1, (performance.now() - glideStart) / GLIDE_MS);
    if (t >= 1) { from = null; return to; }
    const e = 1 - Math.pow(1 - t, 4);
    return { x: from.x + (to.x - from.x) * e, y: from.y + (to.y - from.y) * e, r: from.r + (to.r - from.r) * e };
  }
  /* A named pose, or a spot in window pixels: { px, py, pr }. */
  function setPose(to, snap) {
    const next = typeof to === "string" ? POSES[to] || POSES.home : to;
    if (next === pose || (next.pr && next.px === pose.px && next.py === pose.py && next.pr === pose.pr)) return;
    const start = placeNow();
    pose = next;
    // A held frame never glides: it is redrawn once, already there.
    from = !snap && (mode === "full" || mode === "slow") ? start : null;
    glideStart = performance.now();
    redraw();
  }

  function resize(scale) {
    const w = Math.max(1, Math.round(innerWidth * scale)), h = Math.max(1, Math.round(innerHeight * scale));
    if (canvas.width !== w || canvas.height !== h) { canvas.width = w; canvas.height = h; }
    gl.viewport(0, 0, w, h);
  }

  /* Gas nearer the hole orbits faster. Left alone that winds the pattern tighter
   * for ever, and after an hour it is noise. So two copies run half a cycle
   * apart, each swapped for an unwound one while it is faded out. */
  function layer(offset, seed) {
    const c = clock / DISC_CYCLE + offset, f = fract(c);
    return [(f - 0.5) * DISC_CYCLE * ROT_RATE, seed + Math.floor(c) % 97, 1 - Math.abs(2 * f - 1)];
  }

  function drawHole() {
    resize(0.5);
    const at = placeNow(), u = hole.u;
    gl.useProgram(hole.p);
    gl.uniform2f(u.uSize, canvas.width, canvas.height);
    gl.uniform2f(u.uCentre, Math.round(at.x / 2), Math.round(at.y / 2));
    gl.uniform1f(u.uRs, at.r / 2);
    gl.uniform1f(u.uGain, 1.12);
    gl.uniform1f(u.uTime, clock % 7200);
    gl.uniform3fv(u.uLayerA, layer(0, 1));
    gl.uniform3fv(u.uLayerB, layer(0.5, 40));
    gl.uniform3fv(u.uRamp, wear(hole.pal));
    gl.drawArrays(gl.TRIANGLES, 0, 3);
  }

  function rasteriseAtlas(dpr) {
    const cw = Math.round(CELL_W * dpr), ch = Math.round(CELL_H * dpr);
    const c = document.createElement("canvas");
    c.width = cw * (STAR + 1); c.height = ch;
    const x = c.getContext("2d");
    x.scale(cw / CELL_W, ch / CELL_H);
    x.textAlign = "center"; x.textBaseline = "middle";
    x.fillStyle = "white";
    x.font = GLYPH_FONT;
    for (let i = 1; i < STAR; i++) x.fillText(RAMP[i], (i + 0.5) * CELL_W, CELL_H / 2 + 0.5);
    x.font = '11px "Segoe UI Symbol", sans-serif';
    x.fillText("\u2726", (STAR + 0.5) * CELL_W, CELL_H / 2 + 0.5);
    gl.bindTexture(gl.TEXTURE_2D, galaxy.atlas);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, c);
    galaxy.dpr = dpr;
    galaxy.cell = [cw, ch];
  }

  function drawGalaxy() {
    const dpr = Math.min(2, devicePixelRatio || 1);
    resize(dpr);
    if (galaxy.dpr !== dpr) rasteriseAtlas(dpr);
    const [cw, ch] = galaxy.cell;
    const cols = Math.ceil(canvas.width / cw), rows = Math.ceil(canvas.height / ch), n = cols * rows;
    if (galaxy.cols !== cols || galaxy.rows !== rows) {
      Object.assign(galaxy, { cols, rows, den: new Float32Array(n), peak: new Float32Array(n),
        out: new Uint8Array(n * 4) });
    }
    const stars = galaxy.stars || (galaxy.stars = makeStars());
    const { den, peak, out } = galaxy;
    den.fill(0); peak.fill(0); out.fill(0);

    const at = placeNow(), R = at.r * 3.6, sx = dpr / cw, sy = dpr / ch;
    const ct = Math.cos(1.12), st = Math.sin(1.12), cr = Math.cos(-0.38), sr = Math.sin(-0.38);
    const cell = (rr, a, z) => {
      const x = rr * Math.cos(a), y = rr * Math.sin(a), k = 1040 / (1040 + y * st + z * ct);
      const px = x * k, py = (y * ct - z * st) * k;
      const c = Math.floor((at.x + px * cr - py * sr) * sx), r = Math.floor((at.y + px * sr + py * cr) * sy);
      return c < 0 || r < 0 || c >= cols || r >= rows ? -1 : r * cols + c;
    };
    // The arms turn as one shape and stars drift through them, each fading out
    // and back in before its own drift can smear the spiral away.
    const turn = clock * 0.09, breathe = 1 + 0.2 * Math.sin(clock * 0.9);
    for (let i = 0; i < stars.length; i += 7) {
      const off = stars[i + 6];
      let a = stars[i + 1] + turn, w = stars[i + 4];
      if (off < 0) {
        a = stars[i + 1] + clock * (0.024 + stars[i + 3] * 1.8);
        if (stars[i + 5] === 1) w *= breathe;
      } else {
        const f = fract(clock / ARM_CYCLE + off);
        a += (f - 0.5) * ARM_CYCLE * (stars[i + 3] - 0.06) * 0.35;
        w *= Math.min(1, 5 * Math.min(f, 1 - f)) * 1.1;
      }
      const c = cell(stars[i] * R, a, stars[i + 2] * R);
      if (c >= 0) { den[c] += w; peak[c] += w * stars[i + 5]; }
    }
    for (let c = 0; c < n; c++) {
      const d = den[c];
      if (d < 0.06) continue;
      const l = 1 + clamp(Math.floor(Math.sqrt(d) * 3.6 - 0.6), 0, STAR - 2), pk = peak[c] / d, o = c * 4;
      out[o] = l;
      out[o + 1] = d > 1.6 ? 255 : pk > 0.75 ? 128 : pk > 0.35 ? 64 : 0;
      out[o + 2] = 255 * (0.45 + 0.55 * l / (STAR - 1));
    }
    const put = (c, glyph, bright) => {
      if (c >= 0) { out[c * 4] = glyph; out[c * 4 + 1] = 255; out[c * 4 + 2] = bright; }
    };
    // Distant stars, and a few in the arms that catch the light.
    for (let i = 0; i < 260; i++) {
      const c = Math.floor(fract(Math.sin(i * 12.9898) * 43758.5453) * n), s = Math.sin(clock * 0.4 + i * 2.4);
      if (!out[c * 4]) put(c, 1, 90 + 60 * s);
    }
    for (let i = 0; i < 14; i++) {
      const s = Math.sin(clock * 0.8 + i * 1.9), j = (i * 397 % 6200) * 7;
      if (s > 0.1) put(cell(stars[j] * R, stars[j + 1] + turn, 0), STAR, 235 * s);
    }
    // The hour ring: one turn is an hour of recording. Only drawn while there
    // is a real elapsed time to show.
    if (elapsed >= 0) {
      const done = (elapsed % 3600) / 3600 * 180;
      for (let i = 0; i < 180; i++) {
        put(cell(R * 1.2, -Math.PI / 2 + i / 180 * 6.283, 0), i < done ? 5 : 1, i < done ? 210 : 80);
      }
      put(cell(R * 1.2, -Math.PI / 2 + done / 180 * 6.283, 0), STAR, 255);
    }

    const u = galaxy.u;
    gl.useProgram(galaxy.p);
    gl.activeTexture(gl.TEXTURE0);
    gl.bindTexture(gl.TEXTURE_2D, galaxy.cells);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, cols, rows, 0, gl.RGBA, gl.UNSIGNED_BYTE, out);
    gl.activeTexture(gl.TEXTURE1);
    gl.bindTexture(gl.TEXTURE_2D, galaxy.atlas);
    gl.activeTexture(gl.TEXTURE0);
    gl.uniform1i(u.uCells, 0);
    gl.uniform1i(u.uAtlas, 1);
    gl.uniform2f(u.uSize, canvas.width, canvas.height);
    gl.uniform2i(u.uCell, cw, ch);
    gl.uniform3fv(u.uRamp, wear(galaxy.pal));
    gl.drawArrays(gl.TRIANGLES, 0, 3);
  }

  function draw() {
    raf = 0;
    if (!gl || gl.isContextLost() || mode === "off") return;
    const now = performance.now(), dt = Math.min(0.25, (now - last) / 1000);
    last = now; dts = dt;
    if (mode === "still") warm = warmTo;
    else { clock += dt; warm += (warmTo - warm) * (1 - Math.exp(-dt * 1.1)); }
    if (kind === "hole") drawHole(); else drawGalaxy();
    dirty = false;
    frames++;
    cost += performance.now() - now;
    schedule();
  }
  /* A timer picks the rate and rAF picks the moment, so a hidden window that
   * Chromium has stopped painting costs nothing even if nobody told us. */
  function schedule() {
    clearTimeout(timer);
    timer = 0;
    if (!gl || mode === "off" || raf) return;
    if (mode === "still") {
      if (dirty) raf = requestAnimationFrame(draw);
      return;
    }
    timer = setTimeout(() => { timer = 0; raf = requestAnimationFrame(draw); }, from ? 0 : 1000 / FPS[mode]);
  }
  function redraw() { dirty = true; schedule(); }

  function mount(el) {
    canvas = el;
    try {
      gl = canvas.getContext("webgl2", { alpha: false, antialias: false, depth: false,
        stencil: false, powerPreference: "low-power" });
      if (gl) build();
    } catch (e) {
      console.warn(e);
      gl = null;
    }
    // Without WebGL2 the window keeps its plain ground colour. Everything works.
    canvas.hidden = !gl;
    if (!gl) return false;
    canvas.addEventListener("webglcontextlost", (e) => {
      e.preventDefault();
      clearTimeout(timer); cancelAnimationFrame(raf);
      timer = raf = 0;
    });
    canvas.addEventListener("webglcontextrestored", () => { build(); redraw(); });
    addEventListener("resize", redraw);
    return true;
  }

  /* full, slow, still (keep the last frame) or off (give the memory back). */
  function setMode(next) {
    if (next === mode) return;
    const wasOff = mode === "off";
    mode = next;
    clearTimeout(timer); cancelAnimationFrame(raf);
    timer = raf = 0;
    if (!gl) return;
    if (mode === "off") { canvas.width = canvas.height = 1; return; }
    last = performance.now();
    // A game often takes focus just as recording starts: finish the warm-up
    // rather than hold it halfway.
    if (mode === "still" && (from || Math.abs(warm - warmTo) > 0.01)) { from = null; dirty = true; }
    if (wasOff) { dirty = true; raf = requestAnimationFrame(draw); } else schedule();
  }
  function setKind(next) {
    if (next !== kind) { kind = next === "galaxy" ? "galaxy" : "hole"; redraw(); }
  }
  /* elapsed is seconds of recording, or -1 when there is nothing to count. */
  function setRecording(on, seconds) {
    const to = on ? 1 : 0, sec = on && seconds >= 0 ? seconds : -1;
    if (to === warmTo && sec === elapsed) return;
    // Still mode only repaints for something you could see change.
    if (to !== warmTo || (kind === "galaxy" && Math.floor(sec / 20) !== Math.floor(elapsed / 20))) dirty = true;
    warmTo = to;
    elapsed = sec;
    if (dirty && mode === "still") schedule();
  }

  /* --- the clock --------------------------------------------------------- */
  const BAYER = [0, 8, 2, 10, 12, 4, 14, 6, 3, 11, 1, 9, 15, 7, 13, 5].map((v) => (v + 0.5) / 16);
  const rgbStr = (c) => "rgb(" + c.map(Math.round).join(" ") + ")";  // lint-allow: computed from tokens

  /* Digits in the scene's own material: dithered on the hole, spelt out of
   * characters on the galaxy. Drawn once per change, never per frame. */
  function drawClock(el, text, px, hot) {
    const measure = el.getContext("2d");
    const font = (c, size) => { c.font = "600 condensed " + size + "px Bahnschrift, 'Segoe UI', sans-serif"; };
    font(measure, px);
    const w = Math.ceil(measure.measureText(text).width) + 8, h = Math.ceil(px * 0.74) + 8;
    el.style.width = w + "px";    // lint-allow: sized to its text, once a second
    el.style.height = h + "px";  // lint-allow: as above
    if (kind === "hole") {
      const lw = Math.ceil(w / 2), lh = Math.ceil(h / 2);
      el.width = lw; el.height = lh;
      const x = el.getContext("2d");
      font(x, px / 2);
      x.fillStyle = "white";
      x.fillText(text, 1, lh - 3);
      const ramp = parseStops("--scene-hole-" + (hot ? "rec" : "idle"));
      const im = x.getImageData(0, 0, lw, lh), D = im.data;
      for (let j = 0; j < lh; j++) for (let i = 0; i < lw; i++) {
        const o = (j * lw + i) * 4, a = D[o + 3] / 255;
        if (a < 0.3) { D[o + 3] = 0; continue; }
        const v = 1.9 + a * (1.3 + 0.9 * (1 - j / lh));
        const b = Math.min(4, Math.floor(v) + (fract(v) > BAYER[(j & 3) * 4 + (i & 3)] ? 1 : 0));
        D[o] = ramp[b][0]; D[o + 1] = ramp[b][1]; D[o + 2] = ramp[b][2]; D[o + 3] = 255;
      }
      x.putImageData(im, 0, 0);
      return;
    }
    const cw = 4, ch = 6, s = 2;
    const probe = document.createElement("canvas");
    probe.width = w; probe.height = h;
    const y = probe.getContext("2d");
    font(y, px);
    y.fillText(text, 2, h - 6);
    const M = y.getImageData(0, 0, w, h).data;
    el.width = w * s; el.height = h * s;
    const c = el.getContext("2d");
    c.scale(s, s);
    c.font = "bold 7px 'Cascadia Mono', Consolas, monospace";
    c.textAlign = "center"; c.textBaseline = "middle";
    const [, , edge, core] = parseStops("--scene-galaxy-" + (hot ? "rec" : "idle"));
    for (let r = 0; r < h / ch; r++) for (let k = 0; k < w / cw; k++) {
      let sum = 0, n = 0;
      for (let dy = 1; dy < ch; dy += 2) for (let dx = 1; dx < cw; dx += 2) {
        const yy = r * ch + dy, xx = k * cw + dx;
        if (yy < h && xx < w) { sum += M[(yy * w + xx) * 4 + 3]; n++; }
      }
      const cov = n ? sum / n / 255 : 0;
      if (cov < 0.06) continue;
      c.globalAlpha = 0.4 + 0.6 * cov;
      c.fillStyle = rgbStr(edge.map((v, i) => v + (core[i] - v) * cov));
      c.fillText(RAMP[clamp(Math.round(cov * 9), 3, 9)], (k + 0.5) * cw, (r + 0.5) * ch);
    }
  }

  window.NebScene = { mount, tintRamp, parseStops, setTint(c) { tint = c; redraw(); }, setMode, setKind, setRecording, setPose, place, drawClock, redraw,
    get ok() { return !!gl; }, get kind() { return kind; }, get mode() { return mode; },
    /* For the speed check: frames drawn and CPU milliseconds spent on them. */
    stats() { const o = { frames, cost }; frames = cost = 0; return o; } };
})();
