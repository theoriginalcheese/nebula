/* Nebula v10 look: direction C, "in orbit". Ported from the design's C code.
 * The core (look-core.js) renders the OBS view itself, so session() must keep
 * the area right of centre free when ST.view is true, as the design does. */
"use strict";

(() => {
  const { ST, h } = Look;
  const DW = 1264, DH = 769;   // the design's own stage size

  /* --- data shortcuts (never cached: Look.D is replaced on every update) -------- */
  const games = () => (Look.D && Look.D.games) || [];
  const folders = () => (Look.D && Look.D.folders) || [];
  const clipsAll = () => (Look.D && Look.D.clips) || [];
  const byKey = (k) => (Look.D && Look.D.byKey ? Look.D.byKey[k] : null);

  /* The tunnel shows at most the newest 24 clips. */
  const tunnelClips = () => clipsAll().slice(0, 24);

  /* Games page tokens: the 14 games with most clips; the chosen one is always
   * among them (it replaces the last when it falls outside the top 14). */
  function tokenGames() {
    const top = games().slice(0, 14);
    if (ST.game && !top.some((g) => g.k === ST.game)) {
      const g = byKey(ST.game);
      if (g && top.length) top[top.length - 1] = g;
      else if (g) top.push(g);
    }
    return top;
  }

  /* --- stage geometry ----------------------------------------------------------- */
  /* Design x against 1264: left stays, 632 -> W/2, right side -> W-(1264-x).
   * Middle y scales by H/769. */
  const X = (x, W) => (x === DW / 2 ? W / 2 : x > DW / 2 ? W - (DW - x) : x);
  const Y = (y, H) => y * H / DH;

  /* Games page ring sizes: the outer ring shrinks so tokens stay inside the stage.
   * One shared function returns them; the drag hit-test uses the same numbers. */
  function gamesRings() {
    const sz = Look.size();
    const rx = Math.min(560, sz.W / 2 - 90);
    const ry = Math.min(230, sz.H * 0.30);
    return { both: [rx * 176 / 560, ry * 84 / 262], record: [rx * 312 / 560, ry * 142 / 262], buffer: [rx * 440 / 560, ry * 202 / 262], "": [rx, ry] };
  }

  /* --- pose: row C of the design's pose() --------------------------------------- */
  function pose(st, W, H) {
    if (st.view) return [W / 2, 196 + (H - DH) * 0.4, 74];
    const o = st.folder && st.page === "clips" && st.clips === "folders";
    const row = {
      A: null,
      B: null,
      C: {
        session: [DW / 2, 318, 150],
        clips: o ? [DW / 2, 96, 60]
          : st.clips === "recent" ? [990, 232, 84] : [DW / 2, 274, 92],
        games: [DW / 2, 330, 54],
        remote: [DW / 2, 304, 80],
        settings: [40, 372, 200],
      },
    };
    const p = row.C[st.page] || row.C.session;
    return [X(p[0], W), Y(p[1], H), p[2]];
  }

  /* --- small builders ----------------------------------------------------------- */
  /* A clip picture: C.thumb, else the game's art url, else its colour. */
  function clipIm(C) {
    const g = byKey(C.g);
    const url = C.thumb || (g && g.art && g.art.url) || "";
    if (url) return "background-image:url(" + h.esc(url) + ")";
    const col = (g && g.art && g.art.col) || [120, 90, 130];
    return "background-color:rgb(" + col.join(",") + ")";  // lint-allow: computed
  }

  /* A games-page token background: the game's art at its focus point. */
  function tokBg(x) {
    const a = x.art || {};
    if (a.url) {
      return "background-image:url(" + h.esc(a.url) + ");background-position:" +
        ((a.fx || 0.5) * 100).toFixed(0) + "% 30%";
    }
    const col = a.col || [120, 90, 130];
    return "background-color:rgb(" + col.join(",") + ")";  // lint-allow: computed
  }

  /* The design's rings(): one ellipse plus its label under it. */
  function rings(list, cy) {
    const sz = Look.size();
    const cx = sz.W / 2;
    return list.map((r) =>
      '<div class="orbit" data-o="' + h.esc(r[0]) + '" style="left:' + (cx - r[2]) +
      "px;top:" + (cy - r[3]) + "px;width:" + r[2] * 2 + "px;height:" + r[3] * 2 + 'px"></div>' +
      '<span class="olab" style="left:' + cx + "px;top:" + (cy + r[3]) + 'px">' +
      h.esc(r[1]) + "</span>").join("");
  }

  /* --- pages --------------------------------------------------------------------- */
  function sessionPage() {
    let out = "";
    // In view the picture starts at x 324, so the title keeps to its left.
    out += '<div class="abs" style="left:40px;bottom:32px' + (ST.view ? ";width:270px" : "") + '">' +
      h.cluster(84) + "</div>";
    out += '<div class="abs" style="right:48px;bottom:' + (ST.view ? 8 : 32) + 'px">' + h.ecl() + "</div>";
    return out;
  }

  function clipsPage() {
    const D = Look.D;
    if (!D || !D.clips.length) {
      // Keep the line, but also draw the flip buttons above it (line at top:140px).
      return '<div class="abs" style="left:40px;top:72px;z-index:9">' + h.flip() + "</div>" +
        '<div class="abs" style="left:40px;top:140px"><div class="i2">' +
        "Nothing recorded yet. Your first clip gets its own folder.</div></div>";
    }
    if (ST.clips === "recent") {
      const REC = tunnelClips();
      let out = '<div class="abs" style="left:40px;top:72px;z-index:9">' + h.flip() + "</div>";
      out += '<div class="ring" id="tun">';
      REC.forEach((c, i) => {
        const g = byKey(c.g);
        out += '<button class="card lit" data-ti="' + i + '" aria-label="' +
          h.esc((g ? g.n : c.title) + " " + c.time) + '" style="width:560px;height:315px;' +
          clipIm(c) + '"></button>';
      });
      return out + "</div><div class=\"abs\" id=\"tlab\" style=\"left:60px;top:" + (Y(236, Look.size().H) + 340) + "px;z-index:60\"></div>";
    }
    if (ST.folder) {
      const g = byKey(ST.folder);
      if (!g) return "";
      const mine = D.clips.filter((c) => c.g === g.k);
      const sz = Look.size(), top = Y(96, sz.H) + 16;   // the hole looks over its edge
      let out = '<div class="open3 lit" style="left:' + (sz.W / 2 - 420) + "px;top:" + top + 'px;width:840px;height:330px;' +
        'z-index:2;' + h.bpos(g, 840, 330) + '">' +
        '<div class="abs" style="inset:0;background:linear-gradient(transparent 40%,rgba(6,3,8,.88))"></div>' +
        '<div class="abs" style="left:28px;bottom:18px;z-index:3">' +
        '<div class="big" style="font-size:72px;line-height:76px">' + h.esc(g.n) + "</div>" +
        '<div class="i2">' + h.count(g) + ", " + h.esc(g.size) + " recorded</div></div></div>";
      out += '<button class="lnk abs" style="left:40px;top:80px" data-back>All folders</button>';
      out += '<div class="abs scrx" style="left:0;right:0;top:' + (top + 354) + 'px;padding:4px 40px">' +
        '<div style="display:flex;gap:16px">';
      mine.forEach((c) => {
        out += '<div style="flex:none;width:224px">' + h.clip(c) + "</div>";
      });
      return out + "</div></div>";
    }
    // Folders ring. A card with no picture shows the game's short name instead.
    let out = '<div class="abs" style="left:40px;top:72px;z-index:200">' + h.flip() + "</div>";
    out += '<div class="ring" id="ring">';
    folders().forEach((g) => {
      const a = g.art || {};
      const nm = a.url ? "" : '<span style="position:absolute;inset:0;display:flex;' +
        'align-items:center;justify-content:center;font-size:24px;color:var(--ink);' +
        'text-align:center;padding:8px">' + h.esc(g.s || g.n) + "</span>";
      out += '<button class="card lit" data-ri="' + h.esc(g.k) + '" aria-label="' +
        h.esc(g.n + ", " + h.count(g)) + '" style="width:440px;height:248px;' +
        h.bpos(g, 440, 248) + '">' + nm + "</button>";
    });
    return out + "</div><div class=\"abs\" id=\"rlab\" style=\"left:0;right:0;top:" + (ringCentre().cy + 308) + "px;" +
      'text-align:center;pointer-events:none"></div>';
  }

  /* Games page ring sizes are shared with the drag hit-test via gamesRings(). */

  function gamesPage() {
    const g = byKey(ST.game) || tokenGames()[0];
    if (!g) return '<div class="abs h1" style="left:40px;bottom:28px;width:420px">' + h.noGames + "</div>";
    const rr = gamesRings();
    let out = rings([
      ["both", "Record and replay", rr.both[0], rr.both[1]],
      ["record", "Record", rr.record[0], rr.record[1]],
      ["buffer", "Replay only", rr.buffer[0], rr.buffer[1]],
      ["", "As usual", rr[""][0], rr[""][1]],
    ], Y(330, Look.size().H));
    tokenGames().forEach((x) => {
      const a = x.art || {};
      // A token with no picture shows the game's short name, centred, so it is
      // never anonymous. 13px, var(--ink).
      const nm = a.url ? "" : '<span style="position:absolute;inset:0;display:flex;' +
        'align-items:center;justify-content:center;font-size:13px;color:var(--ink);' +
        'text-align:center;padding:4px">' + h.esc(x.s || x.n) + "</span>";
      out += '<button class="tok lit' + (x.k === ST.game ? " on" : "") + '" data-tok="' +
        h.esc(x.k) + '" aria-label="' + h.esc(x.n) + '" style="width:128px;height:74px;' +
        tokBg(x) + '">' + nm + "</button>";
    });
    out += '<div class="abs" style="left:40px;bottom:28px"><div class="h1">' + h.esc(g.n) +
      '</div><div style="margin-top:6px">' + h.startOpts(g) + "</div></div>";
    return out;
  }

  function remotePage() {
    const D = Look.D;
    if (!D || !D.remote) return "";
    const DEV = D.remote.devs || [];
    const st = h.stream();
    const words = '<div class="abs" style="left:40px;bottom:28px"><div class="h1">' + h.esc(st.t) +
      '</div><div class="i2" style="margin-top:4px">' + h.esc(st.n) + "</div></div>" +
      '<div class="abs" style="right:48px;bottom:32px">' + h.liveBtn(st) + "</div>";
    if (!DEV.length) return words;
    const sz = Look.size();
    const cx = sz.W / 2, cy = Y(304, sz.H);
    // Two rings: Online (awake) and Asleep. The asleep ring is smaller.
    let out = rings([["on", "Ready", 360, 170], ["asleep", "Asleep", Math.min(520, sz.W / 2 - 100), 215]], cy);
    const on = DEV.filter((x) => x.awake);
    const off = DEV.filter((x) => !x.awake);
    // Online ring starts at 35 degrees right of the front; asleep at Math.PI/2 + 0.9.
    const place = (list, ring, isOn) => {
      const r = ring;
      let s = "";
      list.forEach((x, i) => {
        const w = 128, hh = 74;
        const base = isOn ? Math.PI / 2 - 0.61 : Math.PI / 2 + 0.9;
        const a = list.length === 1 ? base
          : base + Math.PI * 2 * (i / list.length);
        const px = cx + Math.cos(a) * r[0], py = cy + Math.sin(a) * r[1];
        // Online devices show the live or last game's art, dimmed.
        let bg = "background:#151019";
        if (isOn) {
          const gk = D.liveGame || D.lastGame;
          const ga = gk ? byKey(gk) : null;
          const gurl = ga && ga.art && ga.art.url ? ga.art.url : "";
          bg = gurl
            ? "background-image:linear-gradient(rgba(8,5,10,.35),rgba(8,5,10,.35))," +
              "url(" + h.esc(gurl) + ");background-size:cover;background-position:center"
            : "background-color:rgb(70,60,95)";  // lint-allow: computed
        }
        s += '<button class="tok lit' + (x.k === ST.dev ? " on" : "") + '" data-dev="' +
          h.esc(x.k) + '" aria-label="' + h.esc(x.n) + '" style="cursor:pointer;width:' +
          w + "px;height:" + hh + "px;transform:translate(" + (px - w / 2) + "px," +
          (py - hh / 2) + "px);" + bg +
          ";box-shadow:inset 0 0 0 4px #0b080d,0 0 0 1px var(--line)\"></button>" +
          '<span class="abs i2" style="left:' + px + "px;top:" + (py + hh / 2 + 6) +
          'px;transform:translateX(-50%)">' + h.esc(x.n) + "</span>";
      });
      return s;
    };
    out += place(on, [360, 170], true);
    out += place(off, [Math.min(520, sz.W / 2 - 100), 215], false);
    return out + words;
  }

  function settingsPage() {
    const D = Look.D;
    if (!D || !D.sets) return "";
    const SETS = D.sets;
    let cur = null;
    for (const s of SETS) if (s.k === ST.set) cur = s;
    if (!cur) cur = SETS[0];
    if (!cur) return "";
    let out = "";
    const cy = Y(372, Look.size().H);
    SETS.forEach((x, j) => {
      const a = (j - 2.5) * 0.31;
      out += '<button class="arc" data-set="' + h.esc(x.k) + '" aria-pressed="' +
        (x.k === ST.set) + '" style="left:' + (40 + Math.cos(a) * 430) + "px;top:" +
        (cy + Math.sin(a) * 330) + 'px">' + h.esc(x.n) + "</button>";
    });
    out += '<div class="abs" style="left:700px;top:' + (cy - 222) + 'px;width:484px">' +
      '<div style="height:112px">' + h.fact(cur, 104) + "</div>" +
      '<div class="h1" style="margin:12px 0 20px">' + h.esc(cur.v) + "</div>" +
      h.setRows(cur) + "</div>";
    return out;
  }

  /* --- ring and tunnel animation -------------------------------------------------- */
  const RI = { rx: 478, ry: 138 };   // the folders ring's ellipse, design sizes
  let ang = 0, angTo = 0;            // folders ring rotation
  let tp = 0, tpTo = 0;              // tunnel position

  function ringCentre() {
    const sz = Look.size();
    return { cx: sz.W / 2, cy: Y(304, sz.H) };
  }

  /* The folders ring: place every card on the ellipse, front one biggest.
   * At most 13 are visible; those furthest from the front are hidden. */
  function drawRing(ui) {
    const F = folders();
    if (!F.length) return;
    const c = ringCentre();
    const n = F.length;
    let f = null, fd = -2;
    const zOf = [];
    F.forEach((g, i) => {
      const e = ui.querySelector('[data-ri="' + cssEsc(g.k) + '"]');
      if (!e) return;
      const a = Math.PI / 2 + (i / n) * Math.PI * 2 - ang;
      const z = Math.sin(a);
      zOf.push([e, z]);
      const k = (z + 1) / 2;
      const s = 0.24 + 0.76 * Math.pow(k, 1.7);
      const x = c.cx + Math.cos(a) * RI.rx * (1 - 0.12 * Math.max(0, z));
      const y = c.cy + z * RI.ry + (z > 0 ? z * 22 : 0);
      e.style.transform = "translate(" + (x - 220) + "px," + (y - 124) + "px) scale(" +
        s.toFixed(3) + ")";
      e.style.zIndex = Math.round(k * 100) + 1;
      e.style.filter = "brightness(" + (0.34 + 0.66 * k * k).toFixed(2) + ")";
      if (z > fd) { fd = z; f = g; }
    });
    if (n > 13) {
      zOf.sort((p, q) => q[1] - p[1]);
      for (let i = 13; i < zOf.length; i++) zOf[i][0].style.visibility = "hidden";
    } else {
      zOf.forEach((p) => { p[0].style.visibility = ""; });
    }
    const L = ui.querySelector("#rlab");
    if (f && L && L.dataset.k !== f.k) {
      L.dataset.k = f.k;
      L.innerHTML = '<div class="h1">' + h.esc(f.n) + '</div><div class="i2">' +
        h.count(f) + ", " + h.esc(f.size) + " recorded</div>";
    }
    // The front card becomes the chosen game once the ring has settled.
    if (f && ST.game !== f.k && Math.abs(angTo - ang) < 0.12) {
      Look.set({ game: f.k });
    }
  }

  /* The tunnel: each step back is a constant fraction closer to the hole. */
  function drawTun(ui) {
    const REC = tunnelClips();
    if (!REC.length) return;
    tpTo = Math.min(tpTo, REC.length - 1);   // clips can go while the page is open
    const sz = Look.size();
    const xEnd = sz.W - 274;   // the recent pose's x, mapped like the design's 990
    REC.forEach((c, i) => {
      const e = ui.querySelector('[data-ti="' + i + '"]');
      if (!e) return;
      const d = i - tp;
      const s = d < 0 ? 1 + (-d) * 0.5 : Math.pow(0.75, d);
      const q = 1 - Math.pow(0.75, Math.max(d, 0));
      const x = 60 + q * (xEnd - 60) - (d < 0 ? -d * 620 : 0);
      const y = Y(236, sz.H) + (Y(232, sz.H) - Y(236, sz.H)) * q + (d < 0 ? -d * 120 : 0);
      e.style.transform = "translate(" + x + "px," + y + "px) scale(" + s.toFixed(3) + ")";
      e.style.transformOrigin = "0 0";
      e.style.zIndex = 50 - i;
      e.style.opacity = h.clamp(1 + d * 1.6, 0, 1);
      e.style.filter = "brightness(" + h.clamp(1 - d * 0.1, 0.3, 1).toFixed(2) + ")";
      e.style.pointerEvents = d < -0.5 ? "none" : "auto";
    });
    const i = h.clamp(Math.round(tp), 0, REC.length - 1);
    const c = REC[i];
    const g = byKey(c.g);
    const L = ui.querySelector("#tlab");
    if (L && L.dataset.k !== "" + i) {
      L.dataset.k = "" + i;
      L.innerHTML = '<div class="h1">' + h.esc(g ? g.n : c.title) + '</div><div class="i2">' +
        h.esc([c.day + " " + c.time, c.len, c.size].filter(Boolean).join(", ")) + "</div>";
    }
  }

  /* --- games page tokens: spread each ring, keeping its front free ---------------- */
  function placeToks(ui) {
    const sz = Look.size();
    const cx = sz.W / 2, cy = Y(330, sz.H);
    const RR = gamesRings();
    Object.keys(RR).forEach((k) => {
      const list = tokenGames().filter((g) => g.start === k);
      const n = list.length;
      list.forEach((g, i) => {
        const e = ui.querySelector('[data-tok="' + cssEsc(g.k) + '"]');
        if (!e || e.classList.contains("drag")) return;
        let a = Math.PI / 2 + Math.PI * 2 * ((i + 1) / (n + 1));
        if (n === 1) a += 0.95;
        else if (n === 2) a += i ? 0.52 : -0.52;
        const r = RR[k];
        e.style.transform = "translate(" + (cx + Math.cos(a) * r[0] - 64) + "px," +
          (cy + Math.sin(a) * r[1] - 37) + "px)";
      });
    });
  }

  /* --- lifecycle hooks -------------------------------------------------------------- */
  function after(ui) {
    if (!ui) return;
    if (ST.page === "games" && !ST.view) placeToks(ui);
    if (ui.querySelector("#ring")) drawRing(ui);
    if (ui.querySelector("#tun")) drawTun(ui);
  }

  function tick(ui) {
    if (!ui) return false;
    let go = false;
    if (ui.querySelector("#ring")) {
      ang += (angTo - ang) * (Look.reduced ? 1 : 0.14);
      if (Math.abs(angTo - ang) < 0.0004) ang = angTo; else go = true;
      drawRing(ui);
    }
    if (ui.querySelector("#tun")) {
      tp += (tpTo - tp) * (Look.reduced ? 1 : 0.14);
      if (Math.abs(tpTo - tp) < 0.001) tp = tpTo; else go = true;
      drawTun(ui);
    }
    return go;
  }

  /* --- ring and tunnel stepping ------------------------------------------------------ */
  function frontFolder() {
    const F = folders(), n = F.length;
    if (!n) return "";
    return F[((Math.round(angTo / (Math.PI * 2 / n)) % n) + n) % n].k;
  }

  function ringTo(k) {
    const F = folders();
    const n = F.length;
    if (!n) return;
    let i = 0;
    for (let j = 0; j < n; j++) if (F[j].k === k) i = j;
    const t = (i / n) * Math.PI * 2;
    const d = ((t - angTo) % (Math.PI * 2) + Math.PI * 3) % (Math.PI * 2) - Math.PI;
    angTo += d;
    Look.loop();
  }

  function step(n) {
    const ui = document.getElementById("look-ui");
    if (!ui) return;
    if (ui.querySelector("#ring")) {
      const count = folders().length;
      if (count) angTo += n * Math.PI * 2 / count;
    } else if (ui.querySelector("#tun")) {
      tpTo = h.clamp(tpTo + n, 0, tunnelClips().length - 1);
    } else if ((ST.page === "clips" && !ST.folder && ST.clips === "folders") ||
        ST.page === "games") {
      const list = ST.page === "clips" ? folders() : tokenGames();
      if (!list.length) return;
      let i = 0;
      for (let j = 0; j < list.length; j++) if (list[j].k === ST.game) i = j;
      const k = list[h.clamp(i + n, 0, list.length - 1)].k;
      if (k && k !== ST.game) {
        if (ST.page === "clips") Look.set({ game: k, folder: k });
        else Look.set({ game: k });
      }
    } else return;
    Look.loop();
  }

  /* --- the direction's own clicks ------------------------------------------------------ */
  function click(e, d) {
    if ("ti" in d) {
      // The front one plays; any other comes to the front first.
      const i = +d.ti, c = tunnelClips()[i];
      if (i === Math.round(tpTo) && c) openClip(c.rel, e.target);
      tpTo = i;
      Look.loop();
      return true;
    }
    if (d.ri) {
      // The front one opens; any other comes to the front first.
      if (d.ri === frontFolder()) {
        Look.set({ game: d.ri, folder: d.ri });
        return true;
      }
      ringTo(d.ri);
      Look.set({ game: d.ri });
      return true;
    }
    if (d.tok) {
      Look.set({ game: d.tok });
      return true;
    }
    return false;
  }

  /* --- drag: tokens onto rings, ring and tunnel by hand --------------------------------- */
  let dr = null;
  let movedDist = 0;

  function down(e) {
    movedDist = 0;
    dr = null;               // a drag the window lost never lands later
    const t = e.target.closest("[data-tok]");
    const r = e.target.closest("#ring,#tun");
    if (t) {
      const k = Look.size().k;
      dr = { t: t, x: e.clientX, y: e.clientY, k: k, o: parseTranslate(t.style.transform) };
      return true;
    }
    if (r) {
      dr = { r: r, x: e.clientX, y: e.clientY, a: r.id === "ring" ? angTo : tpTo };
      return true;
    }
    return false;
  }

  function parseTranslate(t) {
    const m = (t || "").match(/-?[\d.]+/g);
    return m ? m.map(Number) : [0, 0];
  }

  /* Which ring a stage point is nearest to, for token drops on the games page. */
  function near(x, y) {
    const sz = Look.size();
    const cx = sz.W / 2, cy = Y(330, sz.H);
    const RR = gamesRings();
    let b = null, m = 1e9;
    Object.keys(RR).forEach((k) => {
      const r = RR[k];
      const d = Math.abs(Math.hypot((x - cx) / r[0], (y - cy) / r[1]) - 1) * r[0];
      if (d < m) { m = d; b = k; }
    });
    return b;
  }

  function move(e) {
    if (!dr) return;
    const dx = e.clientX - dr.x, dy = e.clientY - dr.y;
    movedDist = Math.max(movedDist, Math.hypot(dx, dy));
    if (movedDist < 5) return;
    if (dr.t) {
      dr.t.classList.add("drag");
      const x = dr.o[0] + dx / dr.k, y = dr.o[1] + dy / dr.k;
      dr.t.style.transform = "translate(" + x + "px," + y + "px)";
      dr.n = near(x + 64, y + 37);
      [].slice.call(document.querySelectorAll("#look-ui .orbit")).forEach((o) => {
        o.classList.toggle("hot", o.dataset.o === dr.n);
      });
    } else if (dr.r.id === "ring") {
      angTo = dr.a - dx / 420;
      Look.loop();
    } else {
      tpTo = h.clamp(dr.a - dx / 220, 0, tunnelClips().length - 1);
      Look.loop();
    }
  }

  function up() {
    if (!dr) return;
    const q = dr;
    dr = null;
    if (q.t) {
      q.t.classList.remove("drag");
      // Dropping a token calls setStart with the ring's value.
      if (q.n !== undefined) Look.setStart(byKey(q.t.dataset.tok), q.n);
      const g = byKey(q.t.dataset.tok);
      if (g && ST.game !== g.k) Look.set({ game: g.k });
    } else if (movedDist > 5) {
      if (q.r.id === "ring") {
        const n = folders().length;
        if (n) {
          const s = Math.PI * 2 / n;
          angTo = Math.round(angTo / s) * s;
        }
      } else {
        tpTo = Math.round(tpTo);
      }
      Look.loop();
    }
  }

  /* Attribute values can hold quotes; escape for use inside a selector. */
  function cssEsc(s) {
    return String(s).replace(/["\\]/g, "\\$&");
  }

  Look.register("orbit", {
    pose: pose,
    pages: {
      session: sessionPage,
      clips: clipsPage,
      games: gamesPage,
      remote: remotePage,
      settings: settingsPage,
    },
    backdrop: () => null,
    after: after,
    tick: tick,
    click: click,
    step: step,
    down: down,
    move: move,
    up: up,
  });
})();