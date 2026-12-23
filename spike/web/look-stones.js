/* Nebula v10 look: direction A, the standing stones. Ported from the design's
 * dir "A" in page.js. The core (look-core.js) owns the OBS view, the top bar,
 * the data-* clicks and the light; this file only poses the hole, builds the
 * five pages and sizes the door pictures afterwards. */
"use strict";

(() => {
  const { ST, h } = Look;

  /* app.js globals ($, esc, paintIcons...) are never redeclared here. */
  const $$ = (s, r) => [].slice.call((r || document).querySelectorAll(s));

  /* The design's start-option labels, for the small tag on a chosen game. */
  const START_LABEL = { "": "As usual", both: "Record and replay", record: "Record", buffer: "Replay only" };

  const D = () => Look.D;   // the getter: never null once a snapshot has landed

  /* --- pose ---------------------------------------------------------------------
   * Row A of the design's pose(). Design x against 1264: left stays, 632 is
   * W/2, right side becomes W-(1264-x). y counts from the top, unless the
   * page under the hole stands on the floor: then it moves down with it. */
  function pose(s, W, H) {
    const tall = H - 769;
    if (s.view) return [W - 388, 176 + tall * 0.4, 70];
    const folders = s.folder && s.page === "clips" && s.clips === "folders";
    const rx = (x) => (x < 632 ? x : x === 632 ? W / 2 : W - (1264 - x));
    let p;
    if (s.page === "session") p = [700, 312 + tall * 0.3, 158];
    else if (s.page === "clips") {
      p = folders ? [250, 196, 70] : s.clips === "recent" ? [930, 214, 84] : [884, 250 * H / 769, 108];
    } else if (s.page === "games") p = [716, 262, 118];
    else if (s.page === "remote") p = [800, 236, 116];
    else p = [632, 206 + tall, 130];   // settings
    return [rx(p[0]), p[1], p[2]];
  }

  /* --- backdrop ------------------------------------------------------------------
   * The design gave stones one backdrop only: a folder's own art behind its
   * clips, masked away from the hole. */
  function backdrop(s, d, W, H) {
    if (s.view || !d) return null;
    if (!(s.page === "clips" && s.folder && s.clips === "folders")) return null;
    const g = d.byKey ? d.byKey[s.folder] : null;
    const url = g ? h.artUrl(g) : "";
    if (!url) return null;
    // wide(g) in the design became the game's own fx/fy percentages.
    let pos = g.art.fx * 100 + "% " + g.art.fy * 100 + "%";
    if (s.folder === "starrail") pos = "50% 14%";   // the design's one override
    const f = function (x, y) {
      const q = pose(s, W, H);
      const r = Math.hypot(x - q[0], (y - q[1]) * 1.3) / q[2];
      return h.clamp((r - 1.5) / 3.4, 0, 1) * h.clamp((470 - y) / 190, 0, 1) *
        h.clamp((y + 40) / 120, 0.3, 1);
    };
    return { url: url, pos: pos, m: "Af", f: f };
  }

  /* --- pages ---------------------------------------------------------------------- */

  function session() {
    const d = D();
    const rec = !!(d && (d.rec === "recording" || d.rec === "paused"));
    // While recording the stone wears the live game's art; in the OBS view the
    // right of centre belongs to the view, so no stand at all.
    let stand = "";
    if (rec && !ST.view) {
      const g = d.byKey ? d.byKey[d.liveGame] : null;
      // the design's right-hand slab, only when the live game has art to show
      if (g && g.art && g.art.url) {
        const W = Look.size().W;
        stand = '<div class="slab lit" style="left:' + (W - 230) + 'px;bottom:56px;width:150px;height:440px">' +
          '<div class="im" style="' + h.bpos(g, 150, 440) + '"></div></div>';
      }
    }
    return '<div class="floor"></div>' +
      '<div class="abs" style="left:40px;bottom:96px">' + h.cluster(104) + h.ecl() + "</div>" +
      stand;
  }

  function clips() {
    const d = D();
    if (!d) return "";
    // No clips yet: one plain line, nothing else.
    if (!d.clips.length) {
      return '<div class="floor"></div><div class="abs" style="left:40px;top:78px">' +
        '<span class="i2">Nothing recorded yet. Your first clip gets its own folder.</span></div>';
    }
    if (ST.clips === "recent") return clipsRecent(d);
    if (ST.folder) return clipsFolder(d);
    return clipsDoors(d);
  }

  /* Recently recorded: the design's Today / Earlier grids, on real clips. */
  function clipsRecent(d) {
    const list = d.clips.slice(0, 60);   // at most the newest 60
    const grid = (rows) => '<div style="display:grid;grid-template-columns:repeat(4,1fr);gap:20px">' +
      rows.map((c) => h.clip(c)).join("") + "</div>";
    let body = "";
    const today = list.filter((c) => c.day === "Today");
    const earlier = list.filter((c) => c.day !== "Today");
    if (today.length) {
      body += '<div class="i2" style="margin:0 0 12px">Today</div>' + grid(today);
    }
    if (earlier.length) {
      body += '<div class="i2" style="margin:24px 0 12px">Earlier</div>' + grid(earlier);
    }
    return '<div class="abs" style="left:40px;top:78px">' + h.flip() + "</div>" +
      '<div class="abs scr" style="left:40px;right:28px;top:144px;bottom:92px;padding:0 12px 16px 0">' +
      body + "</div>" + tonight(d);
  }

  /* One folder open: its header and a scrolling grid of its clips. */
  function clipsFolder(d) {
    const g = d.byKey ? d.byKey[ST.folder] : null;
    if (!g) return "";
    const rows = d.clips.filter((c) => c.g === g.k);
    return '<div class="abs" style="left:40px;top:300px">' +
      '<button class="lnk" data-back>All folders</button>' +
      '<div class="big">' + h.esc(g.n) + "</div>" +
      '<div class="i2" style="margin-top:6px">' + h.count(g) + ", " + h.esc(g.size) + "</div></div>" +
      '<div class="abs scr" style="left:40px;right:28px;top:478px;bottom:0;padding:4px 12px 24px 0">' +
      '<div style="display:grid;grid-template-columns:repeat(4,1fr);gap:20px">' +
      rows.map((c) => h.clip(c)).join("") + "</div></div>";
  }

  /* The doors: at most 14 at once, a window around the chosen game. The wheel
   * and the arrow keys move the choice through step(). */
  function clipsDoors(d) {
    const list = d.folders;
    if (!list.length) return "";
    const sz = Look.size();
    let maxC = 1;
    for (const g of list) maxC = Math.max(maxC, g.c);
    let gi = 0;
    for (let i = 0; i < list.length; i++) if (list[i].k === ST.game) { gi = i; break; }
    const start = h.clamp(gi - 6, 0, Math.max(0, list.length - 14));
    let out = '<div class="abs" style="left:40px;top:78px;z-index:3">' + h.flip() + "</div>" +
      '<div class="floor"></div><div class="doors">';
    for (const g of list.slice(start, start + 14)) {
      // Door height from the design, scaled by H/769.
      const ht = Math.round((236 + 268 * Math.sqrt(g.c / maxC)) * sz.H / 769);
      out += '<button class="door lit' + (g.k === ST.game ? " on" : "") + '" data-door="' + h.esc(g.k) +
        '" style="height:' + ht + 'px" aria-label="' + h.esc(g.n) + ", " + h.count(g) + '">' +
        '<span class="im" data-g="' + h.esc(g.k) + '"></span><span class="sh"></span>' +
        '<span class="v" style="height:100%;overflow:hidden;text-overflow:ellipsis">' + h.esc(g.s) + "</span>" +
        '<span class="o"><b>' + h.esc(g.n) + '</b><span class="i2">' + h.count(g) + ", " +
        h.esc(g.size) + "</span></span></button>";
    }
    return out + "</div>";
  }

  /* The day bar under Recently recorded, on D.today's real spans. */
  function tonight(d) {
    const t = d && d.today;
    if (!t) return "";
    let bars = "";
    for (const s of t.spans || []) {
      bars += '<i style="position:absolute;bottom:0;height:16px;left:' + (s.left * 100) +
        "%;width:" + Math.max(s.width * 100 - 0.3, 0.8) + '%;background:repeating-conic-gradient(var(--p3) 0 25%,transparent 0 50%) 0 0/4px 4px"></i>';
    }
    return '<div class="abs" style="left:40px;right:40px;bottom:24px">' +
      '<div style="position:relative;height:22px;border-bottom:1px solid var(--line)">' + bars + "</div>" +
      '<div class="mute" style="display:flex;justify-content:space-between;font-size:13px;margin-top:4px">' +
      "<span>00:00</span><span>" + h.esc(t.total) + " recorded today</span><span>24:00</span></div></div>";
  }

  function games() {
    const d = D();
    if (!d) return "";
    const g = d.byKey ? d.byKey[ST.game] : null;
    if (!d.games.length) return '<div class="floor"></div><div class="abs h1" style="left:40px;top:172px;width:420px">' + h.noGames + "</div>";
    // The names list scrolls (class scr): real libraries are big.
    let names = "";
    for (const x of d.games) {
      names += '<button data-game="' + h.esc(x.k) + '" aria-pressed="' + (x.k === ST.game) + '">' +
        h.esc(x.n) + (x.k === ST.game && g ? "<small>" + START_LABEL[g.start] + "</small>" : "") +
        "</button>";
    }
    let panel = "";
    if (g) {
      panel = '<div class="i2" style="margin-bottom:4px">When it starts</div>' + h.startOpts(g) +
        '<div class="row" style="margin-top:12px"><span>Folder</span><span class="i2">' +
        h.esc(g.n) + "</span></div>";
    }
    const sz = Look.size();
    // wide enough for the small start label beside the chosen name; scrolls
    // vertically only, never past the stage bottom.
    const sh = Math.min(610, sz.H - 160);
    return '<div class="floor"></div>' +
      '<div class="abs names scr" style="left:40px;top:92px;width:600px;max-height:' +
      (sz.H - 182) + 'px;overflow-y:auto;overflow-x:hidden">' + names + "</div>" +
      (g ? '<div class="slab lit" style="left:' + (sz.W - 480) + 'px;bottom:56px;width:440px;height:' + sh + 'px">' +
        '<div class="im" style="' + h.bpos(g, 440, sh) + '"></div>' +
        '<div class="abs" style="inset:0;background:linear-gradient(transparent 34%,rgba(8,5,10,.93) 66%)"></div>' +
        '<div class="abs" style="left:28px;right:28px;bottom:20px;z-index:3">' + panel + "</div></div>" : "");
  }

  function remote() {
    const d = D();
    if (!d) return "";
    const devs = (d.remote && d.remote.devs) || [];
    const stream = (d.remote && d.remote.stream) || null;
    const s = h.stream();
    const w = 600;                     // every screen is 16:9
    const hh = Math.round(w * 9 / 16);
    let names = "";
    for (const x of devs) {
      names += '<button data-dev="' + h.esc(x.k) + '" aria-pressed="' + (x.k === ST.dev) + '">' +
        h.esc(x.n) + "</button>";
    }
    if (!devs.length) names = '<div class="h1" style="width:380px">' + h.esc(s.t) + "</div>";
    // The design hung the screen 40px from the right edge: W-40-w.
    const left = Look.size().W - 40 - w;
    const art = d.byKey ? d.byKey[d.liveGame || d.lastGame] : null;
    return '<div class="floor"></div>' +
      '<div class="abs names" style="left:40px;top:172px">' + names + "</div>" +
      '<div class="abs" style="left:' + (devs.length ? 56 : 40) + 'px;top:' + (devs.length ? 196 + devs.length * 54 : 268) + 'px;width:380px">' +
      '<div class="i2" style="margin-bottom:20px">' + h.esc(stream && stream.live ? s.t : s.n) + "</div>" + h.liveBtn(s) + "</div>" +
      '<div class="slab lit" style="left:' + left + 'px;bottom:56px;width:' + w + "px;height:" + hh +
      'px;border:10px solid #0b080d;border-bottom-width:14px;box-shadow:0 0 0 1px var(--line)">' +
      '<div class="im" style="' + h.bpos(art, w, hh) + ";" +
      (stream && stream.live ? "" : "filter:brightness(.55)") + '"></div></div>';
  }

  function settings() {
    const d = D();
    if (!d) return "";
    let out = '<div class="floor"></div><div class="doors">';
    for (const s of d.sets || []) {
      const on = s.k === ST.set;
      out += '<div class="door sdoor lit' + (on ? " on" : "") + '"' +
        (on ? "" : ' role="button" tabindex="0" data-set="' + h.esc(s.k) + '"') + ">" +
        (s.fill ? '<div class="fill" style="height:' + s.fill * 100 + '%"></div>' : "") +
        '<div class="fact">' + h.fact(s, 76) + "</div>" +
        "<h3>" + h.esc(s.n) + "<small>" + h.esc(s.v || "") + "</small></h3>" +
        (on ? '<div class="set">' + h.setRows(s) + "</div>" : "") + "</div>";
    }
    return out + "</div>";
  }

  /* --- after: size the door pictures, as the design's doorArt() ------------------ */
  function doorArt(ui) {
    const d = D();
    if (!d) return;
    // How wide the chosen slab ends up, worked out: it is still growing now.
    const n = ui.querySelectorAll(".door").length;
    const wide = Math.max(320, (Look.size().W - 80 - 8 * (n - 1)) * 4.6 / (n + 3.6));
    $$(".door .im[data-g]", ui).forEach(function (e) {
      const g = d.byKey ? d.byKey[e.dataset.g] : null;
      if (!g) return;
      const ht = e.parentNode.offsetHeight;
      const ar = (g.art && g.art.ar) || 1.78;
      const on = e.parentNode.classList.contains("on");
      const half = on ? Math.max(186, wide / 2 + 1) : 60;
      const iw = Math.max(ht * ar, 420, half * 2), ih = Math.max(ht, iw / ar);
      const col = (g.art && g.art.col) || [120, 90, 130];
      const bg = g.art && g.art.url
        ? "background:url(" + h.esc(g.art.url) + ") 0 " + (-(ih - ht) * ((g.art && g.art.fy) || 0.4)).toFixed(0) + "px/" + iw.toFixed(0) + "px " + ih.toFixed(0) + "px"
        : "background-color:rgb(" + col.join(",") + ")";   // lint-allow: computed
      e.style.cssText = "left:50%;right:auto;width:" + iw.toFixed(0) + "px;margin-left:" +
        (-g.art.fx * iw + (on && g.art.fx > 0.7 ? 30 : 0)).toFixed(0) + "px;" + bg;
      // never let the picture's edge show when the slab is wide
      let l = -g.art.fx * iw;
      const r = l + iw;
      if (l > -half) l = -half;
      if (r < half) l = half - iw;
      e.style.marginLeft = l.toFixed(0) + "px";
    });
  }

  /* The doors page has no ring or strip for the core's wheel handler to grab,
   * so the wheel steps the choice itself. uiEl survives every render, so one
   * listener is enough. */
  function after(ui) {
    doorArt(ui);
    if (!ui._stonesWheel) {
      ui._stonesWheel = true;
      ui.addEventListener("wheel", function (e) {
        if (ST.view || ST.page !== "clips" || ST.folder || ST.clips !== "folders") return;
        e.preventDefault();
        step(Math.sign(e.deltaY));
      }, { passive: false });
    }
  }

  /* --- step: wheel and arrows move the chosen game ------------------------------ */
  function step(n) {
    const d = D();
    if (!d) return;
    let list = null;
    if (ST.page === "clips" && !ST.folder && ST.clips === "folders") list = d.folders;
    else if (ST.page === "games") list = d.games;
    if (!list || !list.length) return;
    let gi = 0;
    for (let i = 0; i < list.length; i++) if (list[i].k === ST.game) { gi = i; break; }
    const k = list[h.clamp(gi + n, 0, list.length - 1)].k;
    if (k !== ST.game) Look.set({ game: k });
  }

  /* No clicks of its own: the core routes data-door on the button, and the
   * picture span's data-g is only read by doorArt() for sizing. Handling it
   * here too would fire twice for one click. */

  Look.register("stones", {
    pose: pose,
    pages: {
      session: session,
      clips: clips,
      games: games,
      remote: remote,
      settings: settings,
    },
    backdrop: backdrop,
    after: after,
    step: step,
  });
})();