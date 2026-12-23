/* Nebula v10 look: design B — the full picture. One game's art fills the
 * stage behind a dither mask; the UI sits on top of it. */
"use strict";

(() => {
  const { ST, h } = Look;

  // Stage width, refreshed once per backdrop() call (see correction: pose must
  // not call Look.size() per pixel).
  let SW = 1264, SH = 769;

  /* --- poses ------------------------------------------------------------------ */
  // The core may call pose(ST, W, H); fB/dimB call pose(ST) per pixel, so the
  // width falls back to SW, which backdrop() refreshes once per call.
  function pose(ST, W, H) {
    const w = W || SW, tall = (H || SH) - 769;
    if (ST.view) return [w - 388, 176 + tall * 0.4, 70];
    const P = {
      session: [392, 268, 124],
      clips: !Look.D || !Look.D.clips.length ? [w - 420, 300, 124] : ST.clips === "recent" ? [276, 284, 82] : [250, 236, 72],
      games: [300, 210, 84],
      remote: [300, 210, 84],
      settings: [w - 288, 318, 142],
    };
    return P[ST.page] || P.session;
  }

  /* --- backdrop --------------------------------------------------------------- */
  function fB(x, y) {
    const p = pose(ST);
    const d = Math.hypot(x - p[0], (y - p[1]) * 1.2) / p[2];
    return h.clamp((d - 1.7) / 3.6, 0, 1) *
      h.clamp((SH - 69 - y) / 330, 0, 1) *
      h.clamp((x + 40) / 560, 0.1, 1) *
      h.clamp((y + 30) / 110, 0.25, 1);
  }

  function dimB(x, y) {
    return fB(x, y) * h.clamp((x - 340) / 520, 0.06, 1);
  }

  function backdrop(ST, D, W, H) {
    // Read the stage width once per call: fB/dimB use it through pose().
    SW = Look.size().W;
    SH = Look.size().H;
    if (ST.view) return null;
    const g = (key) => D.byKey[key] || null;
    const u = (G) => {
      if (!G || !G.art.url) return null;
      return { url: G.art.url, pos: G.art.fx * 100 + "% " + G.art.fy * 100 + "%" };
    };

    if (ST.page === "session") {
      const key = D.liveGame || D.lastGame;
      if (!key) return null;
      const o = u(g(key));
      if (!o) return null;
      o.f = fB;
      o.m = "Bs";
      return o;
    }

    if (ST.page === "clips") {
      if (ST.clips === "folders") {
        const key = ST.folder || ST.game;
        if (!key) return null;
        const o = u(g(key));
        if (!o) return null;
        o.f = fB;
        o.m = "Bc" + (ST.folder ? 1 : 0);
        return o;
      }
      // Recent clips: the clip's own thumb, pixelated.
      const C = D.clips[ST.ci];
      if (!C) return null;
      const CG = g(C.g);
      const url = C.thumb || (CG ? h.artUrl(CG) : "");
      if (!url) return null;
      return { url, pos: "50% 40%", px: true, f: (x, y) => fB(x, y), m: "Br" };
    }

    if (ST.page === "games") {
      const G = g(ST.game);
      if (!G) return null;
      const o = u(G);
      if (!o) return null;
      o.f = dimB;
      o.m = "Bg";
      return o;
    }

    if (ST.page === "remote") {
      // The design parked remote behind the same art as session.
      const key = D.liveGame || D.lastGame;
      if (!key) return null;
      const o = u(g(key));
      if (!o) return null;
      o.f = dimB;
      o.m = "Bg";
      return o;
    }

    return null;
  }

  /* --- strip ------------------------------------------------------------------ */
  function strip(list, cur, attr, urlFn) {
    let html = '<div class="strip"><div class="in" data-strip="' + cur + '">';
    for (let i = 0; i < list.length; i++) {
      const x = list[i];
      html += '<button class="tile lit' + (i === cur ? " on" : "") + '" ' +
        attr + '="' + h.esc(x[0]) + '" aria-label="' + h.esc(x[1]) + '" style="' +
        urlFn(x) + ';background-position:' + (x[2] || "50% 30%") + '"></button>';
    }
    html += "</div></div>";
    return html;
  }

  function gs(list) {
    const out = [];
    for (const G of list) {
      out.push([G.k, G.n, G.art.fx * 100 + "% " + G.art.fy * 100 + "%"]);
    }
    return out;
  }

  function gu(x) {
    // x is [key, name, pos]; we need the game's art url.
    const G = Look.D.byKey[x[0]];
    return G ? h.pic(G) : "";
  }

  function cu(C) {
    // One recent tile: its own thumb, else that clip's game art, else colour.
    if (C.thumb) return "background-image:url(" + h.esc(C.thumb) + ")";
    const G = Look.D.byKey[C.g];
    return G ? h.pic(G) : "";
  }

  /* --- pages ------------------------------------------------------------------ */
  const pages = {};

  pages.session = function () {
    // View mode keeps a title, clock and button block bottom left, like look-stones.
    if (ST.view) {
      return '<div class="abs" style="left:40px;bottom:112px">' +
        h.cluster(84) + h.ecl() + "</div>";
    }
    let out = '<div class="abs" style="left:40px;bottom:44px">' + h.cluster(196) + "</div>";
    out += '<div class="abs" style="right:48px;bottom:44px">' + h.ecl() + "</div>";
    return out;
  };

  pages.clips = function () {
    const D = Look.D;
    const rec = ST.clips === "recent";

    if (ST.folder && !rec) {
      // One folder open: show its clips.
      const G = D.byKey[ST.folder];
      if (!G) return "";
      let out = '<div class="abs" style="left:40px;top:' + (330 + Look.size().tall) + 'px">' +
        '<button class="lnk" data-back>All folders</button>' +
        '<div class="big">' + h.esc(G.n) + "</div>" +
        '<div class="i2" style="margin-top:6px">' + h.count(G) + ", " + G.size + " recorded</div></div>";
      out += '<div class="abs scrx" style="left:0;right:0;bottom:20px;padding:8px 40px">';
      out += '<div style="display:flex;gap:16px">';
      const clips = D.clips.filter((c) => c.g === G.k);
      for (const C of clips) {
        out += '<div style="flex:none;width:252px">' + h.clip(C, false) + "</div>";
      }
      out += "</div></div>";
      return out;
    }

    if (rec) {
      // Recently recorded: the newest 60 clips.
      const recent = D.clips.slice(0, 60);
      if (!recent.length) return '<div class="abs" style="left:40px;top:78px">Nothing recorded yet.</div>';
      const C = recent[ST.ci] || recent[0];
      const G = D.byKey[C.g];
      let out = '<div class="abs" style="left:40px;top:78px">' + h.flip() + "</div>";
      out += '<div class="abs" style="left:40px;top:' + (424 + Look.size().tall) + 'px">';
      out += '<div class="big">' + h.esc(G ? G.n : C.title) + "</div>";
      out += '<div style="display:flex;gap:28px;align-items:center;margin-top:8px">';
      out += '<span class="i2">' + h.esc([C.day + " " + C.time, C.len, C.size].filter(Boolean).join(", ")) + "</span>";
      out += '<button class="act" data-clip="' + h.esc(C.rel) + '">Play</button>';
      out += "</div></div>";
      // Strip of all recent clips: each tile shows its own clip and game name.
      const list = recent.map((c, i) => {
        const g2 = D.byKey[c.g];
        return [i, (g2 ? g2.n : c.title) + " " + c.time];
      });
      out += strip(list, ST.ci, "data-ci", (x) => cu(recent[x[0]]));
      return out;
    }

    // Folders: one door per game with clips.
    if (!D.folders.length) {
      let out = '<div class="abs" style="left:40px;top:78px">' + h.flip() + "</div>";
      out += '<div class="abs" style="left:40px;top:140px">Nothing recorded yet. Your first clip gets its own folder.</div>';
      return out;
    }
    const G = D.byKey[ST.game];
    if (!G) return "";
    let out = '<div class="abs" style="left:40px;top:78px">' + h.flip() + "</div>";
    out += '<div class="abs" style="left:40px;top:' + (424 + Look.size().tall) + 'px">';
    out += '<div class="big">' + h.esc(G.n) + "</div>";
    out += '<div style="display:flex;gap:28px;align-items:center;margin-top:8px">';
    out += '<span class="i2">' + h.count(G) + ", " + G.size + " recorded</span>";
    out += '<button class="act" data-open="' + h.esc(G.k) + '">Open folder</button>';
    out += "</div></div>";
    // Strip of all folders (games with clips). Clicking the chosen tile again
    // opens it: the core handles that for data-door.
    const list = gs(D.folders);
    out += strip(list, list.findIndex((x) => x[0] === ST.game), "data-door", gu);
    return out;
  };

  pages.games = function () {
    const D = Look.D;
    const G = D.byKey[ST.game];
    if (!G) return '<div class="abs sent" style="left:40px;top:' + (326 + Look.size().tall) + 'px;width:860px">' + h.noGames + "</div>";
    const startLabel = { "": "treat it like the others", both: "record it and keep a replay", record: "record it", buffer: "only keep a replay" }[G.start] || "treat it like the others";
    let out = '<div class="abs sent" style="left:40px;top:' + (326 + Look.size().tall) + 'px;width:560px">When <span style="color:var(--p4)">' + h.esc(G.n) + "</span> starts, ";
    out += '<span style="white-space:nowrap"><button class="pick" data-cs>' + startLabel + "</button>.</span> It saves in the " + h.esc(G.n) + " folder.</div>";
    // Strip of all games.
    const list = gs(D.games);
    out += strip(list, list.findIndex((x) => x[0] === ST.game), "data-game", gu);
    return out;
  };

  pages.remote = function () {
    const D = Look.D;
    const s = h.stream();
    let out = '<div class="abs" style="left:40px;top:' + (326 + Look.size().tall) + 'px;width:800px"><div class="sent">' + h.esc(s.t) + "</div>";
    if (s.n) out += '<div class="i2" style="margin-top:10px">' + h.esc(s.n) + "</div>";
    out += '<div style="margin-top:22px">' + h.liveBtn(s) + "</div></div>";
    if (D.remote.devs.length > 1) {
      out += '<div class="abs" style="left:40px;bottom:44px;display:flex;gap:20px">';
      for (const d of D.remote.devs) {
        out += '<button class="gt" style="width:210px" data-dev="' + h.esc(d.k) + '" aria-pressed="' + (d.k === ST.dev) + '"><b>' + h.esc(d.n) + "</b>" + h.esc(d.note) + "</button>";
      }
      out += "</div>";
    }
    return out;
  };

  pages.settings = function () {
    const D = Look.D;
    const s = (D.sets || []).find((x) => x.k === ST.set);
    if (!s) return "";
    let out = '<div class="abs" style="left:40px;top:96px">';
    out += '<div class="i2" style="font-size:16px">' + h.esc(s.n) + "</div>";
    out += '<div class="big" style="margin-top:4px">' + h.esc(s.v) + "</div></div>";
    out += '<div class="abs" style="left:40px;top:252px;width:470px">' + h.setRows(s) + "</div>";
    // Settings cards along the bottom.
    out += '<div class="abs" style="left:40px;right:40px;bottom:44px;display:flex;gap:20px">';
    for (const x of D.sets || []) {
      out += '<button class="gt" style="width:auto;flex:1" data-set="' + h.esc(x.k) + '" aria-pressed="' + (x.k === ST.set) + '"><b>' + h.esc(x.n) + "</b>" + h.esc(x.v) + "</button>";
    }
    out += "</div>";
    return out;
  };

  /* --- after: position the strip on render ------------------------------------ */
  function after(ui) {
    const s = ui.querySelector("[data-strip]");
    if (!s) return;
    const i = +s.dataset.strip;
    const max = Math.max(0, s.children.length * 160 + 116 - (Look.size().W - 40));
    s.style.transform = "translateX(" + (-Math.min(max, Math.max(0, i - 2) * 160)) + "px)";
  }

  /* --- step: arrow keys and wheel --------------------------------------------- */
  function step(n) {
    if (ST.page === "clips" && ST.clips === "recent") {
      const D = Look.D;
      const recent = D.clips.slice(0, 60);
      Look.set({ ci: h.clamp(ST.ci + n, 0, recent.length - 1) });
    } else if ((ST.page === "clips" && !ST.folder && ST.clips === "folders") || ST.page === "games") {
      // Clips steps through folders (only changes the choice); Games steps
      // through all games. Neither opens anything by itself.
      const D = Look.D;
      const list = ST.page === "clips" ? gs(D.folders) : gs(D.games);
      const cur = list.findIndex((x) => x[0] === ST.game);
      const next = h.clamp(cur + n, 0, list.length - 1);
      if (list[next] && list[next][0] !== ST.game) {
        Look.set({ game: list[next][0] });
      }
    }
  }

  /* --- click: the direction's own data-* -------------------------------------- */
  function click(e, d) {
    if ("cs" in d) {
      // Cycle start option: "", both, record, buffer.
      const D = Look.D;
      const G = D.byKey[ST.game];
      if (!G) return false;
      const order = ["", "both", "record", "buffer"];
      const i = order.indexOf(G.start);
      Look.setStart(G, order[(i + 1) % order.length]);
      return true;
    }
    return false;
  }

  /* --- register ---------------------------------------------------------------- */
  Look.register("picture", {
    pose,
    pages,
    backdrop,
    after,
    step,
    click,
  });
})();