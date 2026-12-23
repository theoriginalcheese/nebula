/* Nebula v10 look: the core. One window.Look that the three direction files
 * (look-stones.js, look-picture.js, look-orbit.js) feed through register().
 *
 * The design ran at a fixed 1264x769. Here #look carries CSS zoom:k so every
 * file is written in the design's own pixels and any window size works:
 *   k = min(innerWidth/1264, innerHeight/769); W = innerWidth/k; H = innerHeight/k.
 * Nothing runs until mount(). session.js calls it from startSession(), then
 * drives it through Look.update(snapshot), Look.setRows(rows), showPage,
 * visible and applyStyle. */
"use strict";

(() => {
  const DW = 1264, DH = 769;   // the design's own stage size

  /* app.js, session.js and icons.js all load before this file and own $, esc,
   * showPane, load, commitSetting, openClip, pixelIcon, paintIcons and the
   * rest. None of them is redeclared here. */
  const api = () => (window.pywebview && window.pywebview.api) || {};
  const $$ = (s, r) => [].slice.call((r || document).querySelectorAll(s));

  /* --- state ------------------------------------------------------------------ */
  const ST = {
    page: "session", dir: "picture", game: "", folder: null,
    clips: "folders", set: "look", dev: "", view: false, ci: 0,
  };
  let D = null;          // latest LookData.from(snapshot, rows)
  let rows = null;       // the api.clips_rows() payload, or null
  let shown = false;     // visible(bool)
  let mounted = false;
  let lastHtml = "", lastKey = "";
  let pending = false;   // a render asked for mid-drag or mid-menu
  let artEl = null, uiEl = null;
  let raf = 0, clockTimer = 0, ticks = 0;
  let moved = 0, dragPt = null;
  let lastStill = "";    // the OBS picture for Look.still()
  let resolvedOnce = false;
  const IMPLS = {};
  let impl = null;       // the registered direction in use

  const rootEl = () => document.documentElement;
  const canRun = () => shown && !!D && !document.hidden &&
    !rootEl().classList.contains("asleep") && !rootEl().classList.contains("quiet");

  /* --- size, zoom and pose ------------------------------------------------------ */
  let sizeRaf = 0, sizing = false;   // sizing: the window edge is moving now

  function size() {
    const k = Math.min(innerWidth / DW, innerHeight / DH);
    // tall: how much taller the stage is than the design, for pages to share out.
    return { W: innerWidth / k, H: innerHeight / k, k, tall: innerHeight / k - DH };
  }

  function applyZoom() {
    const el = $("look");
    // The stage is written in design pixels; zoom turns them into window pixels.
    if (el) el.style.zoom = size().k;
  }

  function poseNow() {
    const sc = window.NebScene;
    if (!sc || !impl) return;
    const sz = size();
    const p = impl.pose(ST, sz.W, sz.H);
    // impl poses in stage units; the scene wants window pixels.
    sc.setPose({ px: p[0] * sz.k, py: p[1] * sz.k, pr: p[2] * sz.k }, sizing);
  }

  function register(dir, o) {
    IMPLS[dir] = o;
    if (!impl || ST.dir === dir) impl = o;
    if (mounted && shown) render();
  }

  /* --- shared pieces: the design's helpers, on real data ------------------------ */
  const h = {};

  h.esc = (s) => esc(s);
  h.clamp = (v, a, b) => Math.min(b, Math.max(a, v));

  h.count = (G) => {
    if (!G) return "";
    return G.c + (G.c === 1 ? " clip" : " clips");
  };

  /* The game's picture as one style string. No url means no url() at all:
   * the box falls back to the game's own colour. */
  h.pic = (G) => {
    const a = G && G.art;
    if (!a) return "";
    if (!a.url) {
      const c = a.col || [120, 90, 130];
      return "background-color:rgb(" + c.join(",") + ")";  // lint-allow: computed
    }
    return "background-image:url(" + esc(a.url) + ");background-position:" +
      (a.fx * 100).toFixed(0) + "% " + (a.fy * 100).toFixed(0) + "%";
  };

  h.artUrl = (G) => (G && G.art && G.art.url) || "";

  /* The crop that fits one game's art into a w x h box, sized boxes only. */
  h.bpos = (G, w, hh) => {
    const a = (G && G.art) || {};
    if (!a.url) {
      const c = a.col || [120, 90, 130];
      return "background-color:rgb(" + c.join(",") + ")";  // lint-allow: computed
    }
    const ar = a.ar || 1.78;
    const iw = Math.max(w, hh * ar), ih = iw / ar;
    const x = iw > w ? h.clamp(((a.fx || 0.5) * iw - w / 2) / (iw - w), 0, 1) : 0.5;
    const y = ih > hh ? h.clamp(((a.fy || 0.4) * ih - hh / 2) / (ih - hh), 0, 1) : 0.5;
    return "background-size:" + iw.toFixed(0) + "px auto;background-position:" +
      (-(iw - w) * x).toFixed(0) + "px " + (-(ih - hh) * y).toFixed(0) + "px;" +
      "background-image:url(" + esc(a.url) + ")";
  };

  /* A clip tile. C is one LookData clip row; withName shows the game's name. */
  h.clip = (C, withName) => {
    if (!C) return "";
    const g = D && D.byKey ? D.byKey[C.g] : null;
    // Clip pictures come from C.thumb; an empty thumb falls back to the game.
    const url = C.thumb || h.artUrl(g);
    const col = g && g.art && g.art.col ? g.art.col : [120, 90, 130];
    const im = url ? "background-image:url(" + esc(url) + ")"
      : "background-color:rgb(" + col.join(",") + ")";  // lint-allow: computed
    const name = g ? g.n : (C.title || "");
    return '<button class="clip" data-clip="' + esc(C.rel) + '">' +
      '<span class="im lit" style="' + im + '"></span>' +
      "<b>" + esc(withName ? name : C.day + " " + C.time) + "</b>" +
      "<small>" + esc([withName && C.time, C.len, C.size].filter(Boolean).join(", ")) + "</small></button>";
  };

  h.flip = () => '<div class="flip">' +
    '<button data-flip="folders" aria-pressed="' + (ST.clips === "folders") + '">Folders</button>' +
    '<button data-flip="recent" aria-pressed="' + (ST.clips === "recent") + '">Recently recorded</button>' +
    "</div>";

  /* --- the running clock --------------------------------------------------------- */
  /* secNow re-bases on every snapshot; the 1 s timer only ever writes canvases
   * and #mini, so a ticking clock never causes a render. */
  function secNow() {
    if (!D || !D.hero) return -1;
    const base = D.hero.seconds;
    return base >= 0 ? base + ticks : -1;
  }

  h.clock = () => {
    const s = secNow();
    if (s < 0) return "";
    const p2 = (n) => ("0" + n).slice(-2);
    return Math.floor(s / 3600) + ":" + p2(Math.floor(s / 60) % 60) + ":" + p2(s % 60);
  };

  h.cv = (text, px, extra) => '<canvas data-f="' + esc(text) + '" data-s="' + px + '"' +
    (extra || "") + "></canvas>";

  /* The hero block: the title, the clock while recording, one line of note. */
  h.cluster = (bigPx) => {
    if (!D || !D.hero) return "";
    const H = D.hero;
    const live = D.rec === "recording" || D.rec === "paused";
    let out = '<div class="h1">' + esc(H.title || "Waiting for a game") + "</div>";
    if (live && secNow() >= 0) {
      out += '<div style="margin:14px 0 18px">' + h.cv("", bigPx, ' id="clk"') + "</div>";
    } else if (H.note) {
      out += '<div class="i2" style="margin:8px 0 20px">' + esc(H.note) + "</div>";
    }
    return out;
  };

  /* The eclipse button, plus one quiet text button per other enabled action. */
  h.ecl = () => {
    if (!D || !D.hero) return "";
    const H = D.hero;
    const acts = H.actions || [];
    const en = (H.enabled || []).filter((a) => acts.indexOf(a) !== -1);
    const quiet = (label) => '<button class="hq" data-act="' + esc(label) + '">' + esc(label) + "</button>";
    let out = "";
    if (D.rec === "recording" || D.rec === "paused") {
      // Stop takes the eclipse whenever it exists; the rest go quiet beside it.
      let stop = null;
      for (const a of acts) {
        if (a.indexOf("Stop") === 0) { stop = a; break; }
      }
      out += '<button class="ecl stop" data-act="' + esc(stop || en[0] || "") + '"><i></i>' +
        esc(stop || "Stop") + "</button>";
      for (const a of en) {
        if (a !== stop) out += quiet(a);
      }
    } else {
      const first = en[0];
      if (first) {
        const rec = first === "Record anyway";
        out += '<button class="recbtn' + (rec ? " hole" : "") + '" data-act="' + esc(first) + '">' +
          (rec ? "<canvas></canvas><span>Record now</span>" : esc(first)) + "</button>";
      }
      for (const a of en.slice(1)) out += quiet(a);
    }
    return out;
  };

  /* Remote, in words: one line, one line under it, and whether the button works. */
  h.stream = () => {
    const R = D.remote, st = R.stream;
    if (ST.liveMsg && !st.live) return { t: "That didn't work", n: ST.liveMsg, can: true };
    if (st.own) return { t: "Stream with " + st.own, n: "It opens in its own window.", can: true };
    const dev = R.devs.find((d) => d.k === ST.dev);
    if (st.live) return { t: "Streaming from " + (st.host || "another PC"), n: "", can: true };
    if (!st.installed) return { t: "Streaming needs Moonlight", n: "It isn't installed on this PC.", can: false };
    if (!dev) return { t: "No PC to stream from yet", n: "One shows up here when it's on and running Sunshine.", can: false };
    return { t: "Stream from " + dev.n, n: dev.note, can: dev.awake };
  };
  h.liveBtn = (s) => s.can ? '<button class="act" data-live>' + esc(D.remote.stream.own ? "Open " + D.remote.stream.own : D.remote.stream.label) + "</button>" : "";

  h.noGames = "No games yet. Open one and it shows up here.";

  /* Stored values, in words. */
  const WORDS = {
    hole: "Black hole", galaxy: "Galaxy", picture: "Full picture", stones: "Standing stones", orbit: "In orbit",
    record: "Record", buffer: "Replay only", both: "Record and replay",
  };
  h.word = (v) => WORDS[v] || (v ? String(v).charAt(0).toUpperCase() + String(v).slice(1) : "None");

  const START_LABEL = { "": "As usual", both: "Record and replay", record: "Record", buffer: "Replay only" };
  h.startOpts = (G) => {
    if (!G) return "";
    let out = '<div class="opts">';
    for (const key of ["", "both", "record", "buffer"]) {
      out += '<button data-start="' + key + '" aria-pressed="' + (G.start === key) + '">' +
        START_LABEL[key] + "</button>";
    }
    return out + "</div>";
  };

  /* One settings card's rows. bool toggles; choice, style and bg set a value. */
  h.setRows = (Set) => {
    if (!Set || !Set.r) return "";
    let out = "";
    for (const r of Set.r) {
      let ctl = "";
      if (r.kind === "bool") {
        ctl = '<button class="sw" role="switch" aria-label="' + esc(r.n) + '" data-row="' +
          esc(r.key) + '" aria-checked="' + (r.value === "on") + '"></button>';
      } else if (r.kind === "choice" || r.kind === "style" || r.kind === "bg") {
        let btns = "";
        for (const c of r.choices || []) {
          btns += '<button data-row="' + esc(r.key) + '" data-value="' + esc(c) +
            '" aria-pressed="' + (c === r.value) + '">' + esc(h.word(c)) + "</button>";
        }
        ctl = '<div class="opts">' + btns + "</div>";
      } else {
        ctl = '<span class="i2">' + esc(r.value) + "</span>";
      }
      out += '<div class="row"><span>' + esc(r.n) + "</span>" + ctl + "</div>";
    }
    return out;
  };

  h.fact = (Set, px) => {
    if (!Set) return "";
    if (Set.i) {
      return '<span class="fi" style="width:' + px + "px;height:" + px + 'px">' +
        pixelIcon(Set.i) + "</span>";
    }
    return h.cv(Set.f || "", px);
  };

  /* --- tint, palette and light --------------------------------------------------- */
  function colOf(key) {
    const G = key && D && D.byKey ? D.byKey[key] : null;
    return G && G.art ? G.art.col : null;
  }

  function tintNow() {
    if (ST.view || !D) return null;
    // Clips folders wear the chosen game's colour; games wear the chosen game.
    if (ST.page === "clips" && ST.clips === "folders") return colOf(ST.folder || ST.game);
    if (ST.page === "games") return colOf(ST.game);
    // The picture direction's session page wears the live or last game's colour.
    if (ST.dir === "picture" && ST.page === "session") return colOf(D.liveGame || D.lastGame);
    return null;
  }

  const hexv = (c) => "rgb(" + c.map(Math.round).join(",") + ")";  // lint-allow: computed
  const hot0 = () => !!(D && (D.rec === "recording" || D.rec === "paused"));

  function paint() {
    const sc = window.NebScene;
    if (!sc) return;
    const t = tintNow();
    sc.setTint(t);
    let r;
    if (t) {
      r = sc.tintRamp(t, 5);
    } else {
      const kind = sc.kind === "galaxy" ? "galaxy" : "hole";
      r = sc.parseStops("--scene-" + kind + "-" + (hot0() ? "rec" : "idle"));
      if (r.length === 4) {
        // The galaxy has four stops; the UI needs five. Blend two in between.
        const mix = (a, b, kk) => a.map((v, i) => v + (b[i] - v) * kk);
        r = [r[0], mix(r[0], r[1], 0.16), mix(r[0], r[1], 0.45), r[2], r[3]];
      }
    }
    const el = $("look");
    // The palette rides on #look, so the classic page behind keeps its own.
    if (el) {
      for (let i = 0; i < 5 && r[i]; i++) el.style.setProperty("--p" + i, hexv(r[i]));
    }
    // The HTML never holds the running time, so a tick is not a redraw.
    if (uiEl) {
      writeClock();
      $$("canvas[data-f]", uiEl).forEach((c) => sc.drawClock(c, c.dataset.f, +c.dataset.s, hot0()));
    }
  }

  /* Light from the hole falls on anything marked lit. */
  function light() {
    const sc = window.NebScene;
    if (!sc || !uiEl) return;
    const sz = size();
    const p = impl ? impl.pose(ST, sz.W, sz.H) : [DW / 2, DH / 2, 100];
    const o = uiEl.getBoundingClientRect();
    $$(".lit", uiEl).forEach((e) => {
      const b = e.getBoundingClientRect();
      // Both rects are in window pixels; divide by k to get stage units.
      const x = (b.left + b.width / 2 - o.left) / sz.k - p[0];
      const y = (b.top + b.height / 2 - o.top) / sz.k - p[1];
      const d = Math.hypot(x, y);
      e.style.setProperty("--la", (Math.atan2(y, x) * 180 / Math.PI + 90) + "deg");
      e.style.setProperty("--li", h.clamp(1.12 - d / 900, 0.25, 0.95).toFixed(2));
    });
  }

  /* --- mask and backdrop ---------------------------------------------------------- */
  const BAY = [0, 8, 2, 10, 12, 4, 14, 6, 3, 11, 1, 9, 15, 7, 13, 5];
  const MASKS = {};
  let maskOrder = [];

  /* The dither that breaks a picture up around the hole, drawn at half size. */
  function mask(key, f) {
    if (MASKS[key]) return MASKS[key];
    const sz = size();
    const w = Math.ceil(sz.W / 2), hh = Math.ceil(sz.H / 2);
    const c = document.createElement("canvas");
    c.width = w;
    c.height = hh;
    const x = c.getContext("2d"), m = x.createImageData(w, hh);
    for (let j = 0; j < hh; j++) {
      for (let i = 0; i < w; i++) {
        const on = f(i * 2, j * 2) * 1.02 > (BAY[(j & 3) * 4 + (i & 3)] + 0.5) / 16;
        m.data[(j * w + i) * 4 + 3] = on ? 255 : 0;
      }
    }
    x.putImageData(m, 0, 0);
    const b = document.createElement("canvas");
    b.width = Math.ceil(sz.W);
    b.height = Math.ceil(sz.H);
    const y = b.getContext("2d");
    y.imageSmoothingEnabled = false;
    y.drawImage(c, 0, 0, w * 2, hh * 2);
    const url = "url(" + b.toDataURL() + ")";
    MASKS[key] = url;
    maskOrder.push(key);
    // At most six masks are kept; the oldest goes first.
    while (maskOrder.length > 6) delete MASKS[maskOrder.shift()];
    return url;
  }

  function backdrop(o) {
    if (!artEl) return;
    const sz = size();
    const what = o && o.url ? o.url + "|" + o.m : "";
    const same = !!what && artEl.dataset.what === what;
    // While the edge is moving the mask only stretches; it is redrawn at the end.
    if (same && sizing) {
      $$(".pic.on", artEl).forEach((e) => { e.style.maskSize = "100% 100%"; });
      return;
    }
    const key = what && what + "|" + Math.round(sz.W) + "|" + Math.round(sz.H);
    if (artEl.dataset.k === key) {
      $$(".pic.on", artEl).forEach((e) => { e.style.maskSize = Math.ceil(sz.W) + "px " + Math.ceil(sz.H) + "px"; });
      return;
    }
    artEl.dataset.k = key;
    artEl.dataset.what = what;
    $$(".pic", artEl).forEach((e) => {
      // Same picture at a new size: swap it, with nothing to fade between.
      if (same) { e.remove(); return; }
      e.classList.remove("on");
      setTimeout(() => e.remove(), 600);   // the design's cross-fade
    });
    // A picture with no url is skipped: nothing to dissolve in.
    if (!o || !o.url) return;
    const e = document.createElement("div");
    e.className = "pic";
    e.style.backgroundImage = 'url("' + o.url + '")';
    e.style.backgroundPosition = o.pos || "50% 30%";
    if (o.size) e.style.backgroundSize = o.size;
    // The cache is keyed by the mask plus the stage size it was drawn at.
    const mk = mask(o.m + "|" + Math.round(sz.W) + "|" + Math.round(sz.H), o.f);
    e.style.maskImage = mk;
    e.style.webkitMaskImage = mk;
    e.style.maskSize = Math.ceil(sz.W) + "px " + Math.ceil(sz.H) + "px";
    if (o.px) e.style.imageRendering = "pixelated";
    if (same) e.style.transition = "none";
    artEl.appendChild(e);
    void e.offsetWidth;
    e.classList.add("on");
  }

  /* --- the OBS view ------------------------------------------------------------------ */
  function viewHtml() {
    // The picture stands under the hole, so it follows the hole's own anchor.
    const sz = size();
    const left = ST.dir === "orbit" ? sz.W / 2 - 308 : sz.W - 736;
    const top = (ST.dir === "orbit" ? 250 : 310) + sz.tall * 0.4;
    return '<div class="view lit" style="left:' + left + "px;top:" + top + 'px">' +
      '<canvas id="look-vcv" width="696" height="392"></canvas>' +
      '<p class="ve">Waiting for a picture from OBS</p></div>';
  }

  /* Draw the OBS still: the design's resolve() effect the first time, plainly
   * afterwards. No picture at all leaves the sentence in viewHtml(). */
  function drawStill() {
    const c = $("look-vcv");
    if (!c) return;
    const x = c.getContext("2d");
    if (!lastStill) {
      x.clearRect(0, 0, c.width, c.height);
      return;
    }
    const im = new Image();
    im.onload = () => {
      if (!c.isConnected) return;
      if (resolvedOnce || RMQ()) {
        x.imageSmoothingEnabled = false;
        x.drawImage(im, 0, 0, c.width, c.height);
        return;
      }
      resolvedOnce = true;
      const steps = [29, 16, 8, 4, 2, 1];
      let i = 0;
      (function f() {
        if (!c.isConnected) return;
        const q = steps[i], w = Math.ceil(696 / q), hh = Math.ceil(392 / q);
        const t = document.createElement("canvas");
        t.width = w;
        t.height = hh;
        t.getContext("2d").drawImage(im, 0, 0, w, hh);
        x.imageSmoothingEnabled = false;
        x.drawImage(t, 0, 0, w, hh, 0, 0, w * q, hh * q);
        if (++i < steps.length) setTimeout(f, i === 1 ? 420 : 110);
      })();
    };
    im.src = lastStill;
  }

  const RMQ = () => matchMedia("(prefers-reduced-motion: reduce)").matches;

  /* --- top bar ------------------------------------------------------------------------ */
  const PN = { session: "Session", clips: "Clips", games: "Games", remote: "Remote", settings: "Settings" };
  const PAGES = ["session", "clips", "games", "remote", "settings"];
  /* Remote is optional: Settings, then Look. */
  const pages = () => PAGES.filter((p) => p !== "remote" || (D && D.remote && D.remote.shown));

  function top_() {
    const rec = D && (D.rec === "recording" || D.rec === "paused");
    let r = '<div class="r">';
    if (ST.page !== "session" && rec) {
      r += '<span class="rec"><span id="mini"></span></span>';
    }
    r += '<button class="no-drag" data-view>' + (ST.view ? "Close OBS view" : "OBS view") + "</button>";
    // One quiet link to the full old page, per the brief.
    const more = { clips: "Search and manage", settings: "All settings", remote: "Details" };
    let moreLabel = more[ST.page] || "";
    if (ST.page === "games") {
      moreLabel = "All apps" + (D && D.pending ? " (" + D.pending + " new)" : "");
    }
    if (moreLabel) r += '<button class="lnk no-drag" data-more="' + ST.page + '">' + esc(moreLabel) + "</button>";
    r += '<button class="wb no-drag" data-win="search" aria-label="Search">' + pixelIcon("search") + "</button>";
    r += '<button class="wc no-drag" data-win="min" aria-label="Minimise">&#8211;</button>';
    const full = isFull();
    r += '<button class="wc no-drag" data-win="full" title="' + (full ? "Leave full screen" : "Full screen") + ' (F11)" aria-label="' +
      (full ? "Leave full screen" : "Full screen") + '"><i class="sq' + (full ? " on" : "") + '"></i></button>';
    r += '<button class="wc no-drag" data-win="close" aria-label="Close">&#10005;</button>';
    r += "</div>";
    // The bar drags the window; its own buttons must not.
    return '<div class="top pywebview-drag-region"><img class="mk" alt="Nebula" src="mark.webp">' +
      (ST.dir === "orbit" ? "" : navHtml()) + r + "</div>" +
      (ST.dir === "orbit" ? dockHtml() : "");
  }

  function navHtml() {
    let out = "<nav>";
    for (const p of pages()) {
      out += '<button class="no-drag" data-page="' + p + '"' +
        (p === ST.page ? ' aria-current="page"' : "") + ">" + PN[p] + "</button>";
    }
    return out + "</nav>";
  }

  function dockHtml() {
    let out = '<nav class="dock">';
    for (const p of pages()) {
      out += '<button class="no-drag" data-page="' + p + '" aria-label="' + PN[p] + '"' +
        (p === ST.page ? ' aria-current="page"' : "") + ">" + pixelIcon(p) + "<span>" + PN[p] + "</span></button>";
    }
    return out + "</nav>";
  }

  /* --- render --------------------------------------------------------------------------- */
  function pageKey() {
    return ST.dir + ST.page + ST.clips + (ST.folder || "") + (ST.view ? "v" : "");
  }

  function menuOpen() {
    const pb = $("palette-backdrop");
    if (pb && !pb.hidden) return true;
    const lb = $("listbox-panel");
    return !!(lb && !lb.hidden);
  }

  /* A page always has something chosen: the live game, else the last one
   * recorded, else the first in the list. The user's own pick is kept. */
  function choose() {
    const remote = pages().includes("remote");
    if (ST.page === "remote" && !remote) ST.page = "session";
    const tab = document.querySelector('.page-btn[data-pane="remote"]');
    if (tab) tab.hidden = !remote;      // the full pages have their own tabs
    const list = ST.page === "clips" ? D.folders : D.games;
    const has = (k) => !!k && list.some((g) => g.k === k);
    if (!has(ST.game)) ST.game = [D.liveGame, D.lastGame].find(has) || (list[0] ? list[0].k : "");
    if (ST.folder && !D.folders.some((g) => g.k === ST.folder)) ST.folder = null;
    const devs = (D.remote && D.remote.devs) || [];
    if (!devs.some((d) => d.k === ST.dev)) ST.dev = (devs.find((d) => d.awake) || devs[0] || { k: "" }).k;
    ST.ci = Math.max(0, Math.min(ST.ci, D.clips.length - 1));
  }

  function buildHtml(anim) {
    if (!D || !impl) return "";
    choose();
    const fn = impl.pages[ST.view ? "session" : ST.page];
    const body = fn ? fn() : "";
    return top_() + '<div class="page' + (anim ? " in" : "") + '">' + body + "</div>" +
      (ST.view ? viewHtml() : "");
  }

  function render() {
    if (!mounted || !uiEl) return;
    // Never redraw while the mouse is down (a button replaced mid-press loses
    // its click) or a menu is open.
    if (dragPt || menuOpen()) { pending = true; return; }
    pending = false;
    const el = $("look");
    if (el) el.className = "look d-" + ST.dir;
    const key = pageKey();
    const anim = key !== lastKey;
    const next = buildHtml(anim);
    if (!next) return;
    if (next !== lastHtml) {
      // Keep scroll and focus across the swap, as the design does.
      const sx = $$(".scr,.scrx", uiEl).map((e) => [e.scrollTop, e.scrollLeft]);
      const fo = document.activeElement;
      let fk = null;
      if (fo && uiEl.contains(fo) && fo.attributes) {
        fk = [].slice.call(fo.attributes).filter((a) => a.name.indexOf("data-") === 0)[0] || null;
      }
      uiEl.innerHTML = next;
      if (!anim) {
        $$(".scr,.scrx", uiEl).forEach((e, i) => {
          if (sx[i]) { e.scrollTop = sx[i][0]; e.scrollLeft = sx[i][1]; }
        });
      }
      if (fk) {
        // Attribute values can hold quotes; match by value, not by selector.
        let back = null;
        for (const cand of uiEl.querySelectorAll("[" + fk.name + "]")) {
          if (cand.getAttribute(fk.name) === fk.value) { back = cand; break; }
        }
        if (back) back.focus({ preventScroll: true });
      }
      paintIcons(uiEl);
    }
    lastHtml = next;
    lastKey = key;
    poseNow();
    paint();
    const sz = size();
    backdrop(impl.backdrop ? impl.backdrop(ST, D, sz.W, sz.H) : null);
    if (impl.after) impl.after(uiEl);
    RecButton.mount(uiEl.querySelector(".recbtn.hole"), canRun);
    renderView();
    light();
    setTimeout(light, 650);   // once the entrance animation has settled
    loop();
  }

  function renderView() {
    if (!uiEl) return;
    const ve = uiEl.querySelector(".view .ve");
    if (ve) ve.style.display = lastStill ? "none" : "";
    drawStill();
  }

  /* --- loop and tick ---------------------------------------------------------------------- */
  function tick() {
    raf = 0;
    const go = impl && impl.tick ? impl.tick(uiEl, performance.now()) : false;
    if (go && canRun()) loop();
  }

  function loop() {
    if (raf || !canRun()) return;
    raf = requestAnimationFrame(tick);
  }

  function writeClock() {
    const text = h.clock(), c = $("clk"), m = $("mini");
    if (c) c.dataset.f = text;
    if (m) m.textContent = text;
  }

  /* The running clock: one timer a second, only while recording and visible. */
  function clockTick() {
    ticks++;
    writeClock();
    const sc = window.NebScene, c = $("clk");
    if (sc && c) sc.drawClock(c, c.dataset.f, +c.dataset.s, hot0());
    if (sc && D && D.rec === "recording") sc.setRecording(true, secNow());
  }

  /* Nothing may stay on while #look is hidden, the document is hidden, or
   * <html> is asleep or quiet. */
  function syncTimers() {
    RecButton.wake();
    const run = canRun();
    const wantClock = run && D && D.rec === "recording";
    if (wantClock && !clockTimer) clockTimer = setInterval(clockTick, 1000);
    if (!wantClock && clockTimer) { clearInterval(clockTimer); clockTimer = 0; }
    if (!run) {
      if (raf) { cancelAnimationFrame(raf); raf = 0; }
    } else {
      loop();
      light();
    }
  }

  function flushPending() {
    if (pending && !dragPt && !menuOpen()) { pending = false; render(); }
  }

  /* --- state changes ---------------------------------------------------------- */
  function set(patch) {
    Object.assign(ST, patch);
    render();
  }

  /* --- actions that leave or answer to the rest of the app ---------------------- */
  function heroAct(label) {
    if (!label) return;
    if (label === "Connection settings") {
      // What app.js does for this one: the OBS group of the old settings page.
      if (typeof settingsGroup !== "undefined") settingsGroup = "obs";
      showPane("settings", true);
      if (lastSnapshot && typeof renderSettings === "function") renderSettings(lastSnapshot);
      return;
    }
    const a = api();
    if (a && typeof a.hero_action === "function") {
      const p = a.hero_action(label);
      if (p && p.then) p.then(() => load(), () => {});
    }
  }

  /* One game's start option. Optimistic: the snapshot confirms it on load(). */
  function setStart(G, value) {
    if (!G) return;
    G.start = value;
    render();
    const a = api();
    if (a && typeof a.set_game_capture === "function") {
      const p = a.set_game_capture(G.exe, value);
      if (p && p.then) p.then(() => load(), () => {});
    }
  }

  function rowClick(b) {
    const key = b.dataset.row;
    let row = null;
    if (D && D.sets) {
      for (const s of D.sets) {
        row = (s.r || []).find((r) => r.key === key);
        if (row) break;
      }
    }
    if (!row) return;
    // bool toggles on/off; choice, style and bg set the clicked value.
    const value = row.kind === "bool" ? (row.value === "on" ? "off" : "on") : b.dataset.value;
    if (value === undefined) return;
    const p = commitSetting(row.key, value);
    // commitSetting edits lastSnapshot in place but never re-feeds the look.
    if (p && p.then) p.then(() => update(lastSnapshot), () => {});
  }

  function liveClick() {
    const st = D && D.remote ? D.remote.stream : null;
    const a = api();
    if (st && st.own) {
      if (a && a.remote_app_open) {
        a.remote_app_open().then(liveResult, () => {});
      }
      return;
    }
    const fn = st && st.live ? "moonlight_disconnect" : "moonlight_connect";
    if (a && typeof a[fn] === "function") {
      const p = st.live ? a[fn]() : a[fn](ST.dev || "");
      if (p && p.then) p.then((r) => { liveResult(r); load(); }, () => {});
    }
  }

  /* Says on the page why a stream or app would not start. */
  function liveResult(r) {
    set({ liveMsg: r && !r.ok ? r.error || "That didn't work." : "" });
  }

  function doorClick(k) {
    // First click picks the game, the next opens its folder — as the design.
    if (ST.game === k) set({ folder: k });
    else set({ game: k });
  }

  /* The look's OBS view mirrors session.js's own state so both pages agree. */
  function setViewFlag(open) {
    obsView.open = open;
    const bv = $("btn-view");
    if (bv) bv.setAttribute("aria-pressed", String(open));
    rootEl().toggleAttribute("data-view", open);
    if (!open) resolvedOnce = false;
    syncObsView();   // session.js: OBS is only asked for pictures while this is open
  }

  function toggleView() {
    let open = !ST.view;
    // From another page the button means "show me", never "hide it".
    if (ST.page !== "session") {
      showPane("dashboard");
      open = true;
    }
    setViewFlag(open);
    set({ view: open, page: "session" });
  }

  /* --- the exports session.js drives -------------------------------------------- */
  function showPage(page) {
    if (!page) return;
    const changed = page !== ST.page || ST.view || !!ST.folder;
    if (ST.view) setViewFlag(false);
    ST.page = page;
    ST.liveMsg = "";
    ST.view = false;
    ST.folder = null;
    if (changed && mounted) render();
  }

  function applyStyle(dir) {
    if (dir !== "stones" && dir !== "picture" && dir !== "orbit") return;
    if (ST.dir === dir) return;
    ST.dir = dir;
    impl = IMPLS[dir] || impl;
    if (ST.view) setViewFlag(false);
    ST.view = false;
    ST.folder = null;
    if (mounted) render();
  }

  function visible(on) {
    shown = !!on;
    const el = $("look");
    if (el) el.style.display = shown ? "" : "none";
    if (shown) {
      applyZoom();
      render();
    }
    syncTimers();
  }

  function classic(pane) {
    // Hide the look and show the old pane; showPane flips has-look itself.
    showPane(pane, true);
  }

  function still(url) {
    lastStill = url || "";
    renderView();
  }

  function update(snap) {
    if (typeof LookData === "undefined" || !snap) return;
    D = LookData.from(snap, rows);
    // The snapshot re-bases the clock; local ticks start again from zero.
    ticks = 0;
    if (shown) render();
    syncTimers();
  }

  function setRows(payload) {
    rows = payload && payload.clips ? payload.clips : payload;
    // The rows can arrive after the snapshot: rebuild and repaint at once.
    if (lastSnapshot) update(lastSnapshot);
  }

  /* --- input ---------------------------------------------------------------------- */
  function hasData(el) {
    return !!(el && el.attributes &&
      [].slice.call(el.attributes).some((a) => a.name.indexOf("data-") === 0));
  }

  function routeCore(b) {
    const d = b.dataset;
    if ("page" in d) showPane(d.page === "session" ? "dashboard" : d.page);
    else if ("view" in d) toggleView();
    else if ("flip" in d) set({ clips: d.flip, folder: null, ci: 0 });
    else if ("back" in d) set({ folder: null });
    else if (d.door) doorClick(d.door);
    else if ("open" in d) set({ folder: d.open });
    else if (d.game) set({ game: d.game });
    else if ("start" in d) setStart(D && D.byKey ? D.byKey[ST.game] : null, d.start);
    else if (d.dev) set({ dev: d.dev });
    else if ("live" in d) liveClick();
    else if (d.set) set({ set: d.set });
    else if ("ci" in d) set({ ci: +d.ci });
    else if (d.clip) openClip(d.clip, b);
    else if (d.act) heroAct(d.act);
    else if ("row" in d) rowClick(b);
    else if (d.more) classic(d.more);
    else if (d.win === "min") $("btn-min").click();
    else if (d.win === "full") $("btn-full").click();
    else if (d.win === "close") $("btn-close").click();
    else if (d.win === "search") $("btn-palette").click();
  }

  function onClick(e) {
    e.stopPropagation();      // app.js listens for some of the same data- names
    if (!mounted || !shown) return;
    // A drag that ended on a button is not a click, as in the design.
    if (moved > 6) return;
    let el = e.target;
    while (el && el !== uiEl && !hasData(el)) el = el.parentElement;
    if (!el || el === uiEl) return;
    const d = el.dataset;
    const coreHit = "page" in d || "view" in d || "flip" in d || "back" in d || d.door ||
      "open" in d || d.game || "start" in d || d.dev || "live" in d || d.set ||
      "ci" in d || d.clip || d.act || "row" in d || d.more || d.win;
    if (coreHit) routeCore(el);
    // Anything else belongs to the direction that registered.
    else if (impl && impl.click) impl.click(e, d);
  }

  function bindInput() {
    const el = $("look");
    el.addEventListener("click", onClick);
    el.addEventListener("pointerdown", (e) => {
      moved = 0;
      dragPt = [e.clientX, e.clientY];
      // The direction decides what a drag can grab.
      if (impl && impl.down) impl.down(e);
    });
    const letGo = () => { dragPt = null; flushPending(); };
    addEventListener("pointercancel", letGo);
    addEventListener("blur", letGo);
    addEventListener("pointermove", (e) => {
      if (!dragPt) return;
      const dx = e.clientX - dragPt[0], dy = e.clientY - dragPt[1];
      moved = Math.max(moved, Math.hypot(dx, dy));
      if (impl && impl.move) impl.move(e);
    });
    addEventListener("pointerup", (e) => {
      if (!dragPt) return;
      dragPt = null;
      if (impl && impl.up) impl.up(e);
      // After the click this press makes: a redraw asked for meanwhile lands now.
      setTimeout(() => { moved = 0; flushPending(); }, 0);
    });

    // Wheel: horizontal strips scroll, rings and lists step, as in the design.
    el.addEventListener("wheel", (e) => {
      const ring = uiEl.querySelector("#ring,#tun");
      const sx = uiEl.querySelector(".scrx");
      if (!ring && !sx) return;
      e.preventDefault();
      if (sx) { sx.scrollLeft += e.deltaY; return; }
      // One step per gesture, throttled as the design throttled it.
      if (el._w && performance.now() - el._w < 140) return;
      el._w = performance.now();
      if (impl && impl.step) impl.step(Math.sign(e.deltaY));
    }, { passive: false });

    addEventListener("keydown", (e) => {
      if (!mounted || !shown) return;
      if (/INPUT|TEXTAREA/.test(e.target.tagName)) return;
      if (e.key === "ArrowRight" || e.key === "ArrowLeft") {
        if (impl && impl.step) impl.step(e.key === "ArrowRight" ? 1 : -1);
      } else if (e.key === "Escape") {
        if (ST.view) { set({ view: false }); setViewFlag(false); }
        else if (ST.folder) set({ folder: null });
        else if (isFull()) toggleFull();
      } else if ((e.key === "Enter" || e.key === " ") && e.target.dataset &&
          e.target.dataset.set && e.target.tagName === "DIV") {
        // The stones' setting doors are divs; they answer Enter and Space.
        e.preventDefault();
        set({ set: e.target.dataset.set });
      }
    });
  }

  /* --- mount ------------------------------------------------------------------------ */
  let sizeTimer = 0;
  function onResize() {
    applyZoom();
    // The page follows the edge once a frame. What is slow to draw (the art's
    // dither) waits until the size has settled.
    if (shown && !sizeRaf) {
      sizeRaf = requestAnimationFrame(() => {
        sizeRaf = 0;
        sizing = true;
        try { render(); } finally { sizing = false; }
      });
    }
    clearTimeout(sizeTimer);
    sizeTimer = setTimeout(() => {
      if (shown) render();
      else syncTimers();
    }, 150);
  }

  function mount() {
    if (mounted) return;
    const core = document.querySelector(".core");
    let el = $("look");
    if (!el && core) {
      el = document.createElement("div");
      el.id = "look";
      el.innerHTML = '<div id="look-art"></div><div id="look-ui"></div>';
      const veil = core.querySelector(".veil");
      // Right after .veil: over the scene, under dialogs and the palette.
      if (veil && veil.nextSibling) core.insertBefore(el, veil.nextSibling);
      else core.appendChild(el);
    }
    if (!el) return;
    mounted = true;
    el.className = "look d-" + ST.dir;
    artEl = $("look-art");
    uiEl = $("look-ui");
    applyZoom();
    bindInput();
    // paneShown may have run before this file loaded: adopt the pane anyway.
    if (typeof currentPane !== "undefined" && typeof LOOK_PAGES !== "undefined") {
      const page = LOOK_PAGES[currentPane];
      const classicOn = typeof classicPage !== "undefined" && !!classicPage;
      if (page) {
        ST.page = page;
        shown = !classicOn;
      }
    }
    el.style.display = shown ? "" : "none";
    document.addEventListener("visibilitychange", syncTimers);
    // Nothing may run while the window is asleep or a game owns focus.
    new MutationObserver(syncTimers).observe(rootEl(), { attributes: true, attributeFilter: ["class"] });
    // A deferred render lands when the palette or a listbox closes.
    const mo = new MutationObserver(flushPending);
    ["palette-backdrop", "listbox-panel"].forEach((id) => {
      const n = $(id);
      if (n) mo.observe(n, { attributes: true, attributeFilter: ["hidden", "class"] });
    });
    addEventListener("resize", onResize);
    syncTimers();
    render();
  }

  /* A clip being copied from the NAS: one line, since any style can start it. */
  function fetching(st) {
    let el = $("look-fetch");
    const on = !!st && (st.state === "downloading" || st.state === "paused");
    if (!el) {
      if (!on || !mounted) return;
      el = document.createElement("div");
      el.id = "look-fetch";
      el.setAttribute("role", "status");
      $("look").appendChild(el);
    }
    el.hidden = !on;
    if (!on) return;
    const part = st.total ? " " + Math.floor(100 * st.bytes / st.total) + "%" : "";
    el.textContent = st.state === "paused"
      ? "Paused" + (part && " at" + part) + ". Click the clip to carry on."
      : "Copying from the NAS" + part + ". Click the clip to pause.";
  }

  window.Look = {
    fetching,
    toggleView,
    ST,
    h,
    get D() { return D; },
    size,
    register,
    render,
    set,
    loop,
    get reduced() { return RMQ(); },
    mount,
    update,
    setRows,
    showPage,
    applyStyle,
    visible,
    classic,
    still,
    setStart,
  };
})();