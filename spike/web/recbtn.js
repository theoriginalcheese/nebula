/* The Record now button: light streaming past a small black hole.
 *
 * Drawn on a 160 x 54 canvas shown at twice the size. Everything that does not
 * move is worked out once; a frame only adds the drifting light. It stops when
 * the button is gone, the window is hidden or a game has focus. */
"use strict";
(() => {
  const W = 160, H = 54, CX = 37, CY = 27;      // canvas size, and the hole's centre
  const HOLE = 7, RING = 8.4, FRAME_MS = 50;
  const BAYER = [0, 8, 2, 10, 12, 4, 14, 6, 3, 11, 1, 9, 15, 7, 13, 5];
  const still = matchMedia("(prefers-reduced-motion: reduce)");
  const clamp = (v) => (v < 0 ? 0 : v > 1 ? 1 : v);
  const smooth = (a, b, v) => { v = clamp((v - a) / (b - a)); return v * v * (3 - 2 * v); };

  // A small table of random values, read with smooth steps between them.
  const N = 64, table = Float32Array.from({ length: N * N }, (_, i) => {
    const s = Math.sin(i * 127.1 + 311.7) * 43758.5453;
    return s - Math.floor(s);
  });
  function noise(x, y) {
    const i = Math.floor(x), j = Math.floor(y);
    let u = x - i, v = y - j;
    u = u * u * (3 - 2 * u); v = v * v * (3 - 2 * v);
    const a = (j & 63) * N, b = ((j + 1) & 63) * N, k = i & 63, l = (i + 1) & 63;
    return (table[a + k] * (1 - u) + table[a + l] * u) * (1 - v) +
      (table[b + k] * (1 - u) + table[b + l] * u) * v;
  }

  // Pixels that are ever drawn, with their fixed parts.
  const dots = [];
  for (let y = 0; y < H; y++) for (let x = 0; x < W; x++) {
    const X = x - CX, Y = y - CY + 0.5, d = Math.hypot(X, Y);
    // How far outside the button's pill shape this is; the right end trails off for longer.
    const out = Math.hypot(Math.max(0, 35 - x, x - 117), Y) - 15;
    const fade = 1 - smooth(-10, x > 100 ? 20 : 11, out);
    const grain = (BAYER[(y & 3) * 4 + (x & 3)] + 0.5) / 16;
    if (d > RING && fade <= grain * 0.6 + table[(y * W + x) % table.length] * 0.4) continue;
    dots.push({
      at: (y * W + x) * 4, x: x / 11, d, grain, fade: d <= RING ? 1 : (0.35 + 0.65 * fade) * (x > 53 && x < 112 && Math.abs(Y) < 8 ? 0.6 : 1),   // dimmer behind the words
      flow: Y * (1 - 64 / (d * d || 1)),                       // the path light takes round the hole
      glow: Math.max(0, 0.75 - (d - RING) / 9), turn: Math.atan2(Y, X) * 2,
    });
  }

  let btn = null, ctx = null, img = null, allowed = () => true;
  let timer = 0, last = 0, drift = 0, hover = 0, over = false, flash = 0, stops = null, drawn = 0;

  function readStops() {
    const css = getComputedStyle(btn);
    stops = [0, 1, 2, 3, 4].map((i) => {
      const v = css.getPropertyValue("--p" + i).trim();
      if (v[0] === "#") return [1, 3, 5].map((k) => parseInt(v.slice(k, k + 2), 16));
      return (v.match(/[\d.]+/g) || [0, 0, 0]).slice(0, 3).map(Number);
    });
  }

  function draw() {
    if (drawn++ % 20 === 0) readStops();        // the colours follow the game
    const px = img.data;
    for (const p of dots) {
      let v;
      if (p.d < HOLE) v = hover * 0.5 * clamp(1 - p.d / 3);
      else if (p.d < RING) v = 1;
      else {
        v = 0.08 + p.glow * (0.7 + 0.3 * Math.sin(p.turn - drift * 2)) +
          (noise(p.x - drift * 1.5 + 4096, p.flow * 0.55 + 20) - 0.27) * (1.05 + hover * 0.45) *
          clamp(1.15 - Math.abs(p.flow) / 20);
        v = clamp(v + flash * 0.35) * p.fade;
      }
      let k = Math.floor(v * 4);
      if (v * 4 - k > p.grain) k++;
      if (!k && p.d >= HOLE) { px[p.at + 3] = 0; continue; }   // dark: let the background through
      const c = stops[k > 4 ? 4 : k];
      px[p.at] = c[0]; px[p.at + 1] = c[1]; px[p.at + 2] = c[2]; px[p.at + 3] = 255;
    }
    ctx.putImageData(img, 0, 0);
  }

  function frame(now) {
    timer = 0;
    if (!btn || !btn.isConnected) { btn = null; return; }
    const dt = Math.min(0.1, (now - last) / 1000);
    last = now;
    hover += ((over ? 1 : 0) - hover) * Math.min(1, dt * 8);
    flash = Math.max(0, flash - dt * 2.2);
    if (!still.matches) drift += dt * (0.8 + hover * 1.2);
    draw();
    const settling = flash > 0 || Math.abs((over ? 1 : 0) - hover) > 0.01;
    if (allowed() && (!still.matches || settling)) next();
  }

  function next() {
    if (!timer && btn) timer = setTimeout(() => requestAnimationFrame(frame), FRAME_MS);
  }

  window.RecButton = {
    /* Called after every page build; the same button is left alone. */
    mount(el, canRun) {
      allowed = canRun;
      if (!el || el === btn) return;
      btn = el;
      over = false;
      const canvas = el.querySelector("canvas");
      canvas.width = W; canvas.height = H;
      ctx = canvas.getContext("2d");
      img = ctx.createImageData(W, H);
      const set = (on) => () => { over = on; next(); };
      el.addEventListener("pointerenter", set(true));
      el.addEventListener("pointerleave", set(false));
      el.addEventListener("focus", set(true));
      el.addEventListener("blur", set(false));
      el.addEventListener("click", () => { flash = 1; next(); });
      drawn = 0;
      draw();
      next();
    },
    wake() { if (allowed()) next(); },
  };
})();
