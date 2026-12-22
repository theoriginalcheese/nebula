/* look-data.js — pure data transform: snapshot + clip rows -> D (see CONTRACT.md).
   No DOM, no api calls, never throws on missing fields. */
"use strict";
(() => {
  // Art supplied by the picture direction via LookData.setArt({gameName: A}).
  let artMap = {};

  // Stable colour from a name so every game without art still gets one hue.
  const hashCol = (name) => {
    let h = 2166136261;
    for (let i = 0; i < name.length; i++) {
      h ^= name.charCodeAt(i);
      h = Math.imul(h, 16777619);
    }
    const r = (h >>> 16) & 255, g = (h >>> 8) & 255, b = h & 255;
    // Keep it dark enough to sit behind white text.
    return [Math.round(r * 0.55), Math.round(g * 0.55), Math.round(b * 0.55)];
  };

  const defaultArt = (name) => ({
    url: "", ar: 1.78, fx: 0.5, fy: 0.4, col: hashCol(name || "?"), src: ""
  });

  // "Honkai: Star Rail" -> "Star Rail"; "Zenless Zone Zero" -> "ZZZ".
  const shortName = (name) => {
    const n = name || "";
    const colon = n.lastIndexOf(":");
    if (colon >= 0) {
      const tail = n.slice(colon + 1).trim();
      if (tail && tail.length <= 12) return tail;
    }
    if (n.length <= 12) return n;
    const words = n.split(/\s+/).filter(Boolean);
    if (words.length >= 3) {
      const ini = words.slice(0, 3).map((w) => w[0].toUpperCase()).join("");
      if (ini.length <= 12) return ini;
    }
    return words[0] || n;
  };

  // 640*1024*1024 -> "640 MB"; 118 GB likewise. Under a MB stays honest.
  const fmtSize = (bytes) => {
    const b = bytes || 0;
    if (b >= 1024 ** 3) return (b / 1024 ** 3).toFixed(b / 1024 ** 3 >= 10 ? 0 : 1) + " GB";
    if (b >= 1024 ** 2) return Math.round(b / 1024 ** 2) + " MB";
    if (b >= 1024) return Math.round(b / 1024) + " kB";
    return b + " B";
  };

  // "1:20:12" or "20:12" -> seconds; anything else -1.
  const parseElapsed = (hms) => {
    if (!hms) return -1;
    const parts = String(hms).split(":").map((p) => parseInt(p, 10));
    if (parts.some((p) => isNaN(p))) return -1;
    return parts.reduce((t, p) => t * 60 + p, 0);
  };

  // "7:32" -> "7 min"; over an hour reads like the rest of the UI.
  const fmtLen = (length) => {
    const s = parseElapsed(length);
    if (s < 0) return "";
    const m = Math.floor(s / 60), h = Math.floor(m / 60);
    if (!m) return "Under a minute";
    return h ? h + "h " + (m % 60) + "m" : m + " min";
  };

  const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
                  "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

  // Day label for a clip: the panel's own "Today"/"Yesterday" prefix wins,
  // otherwise the mtime date as "22 Dec".
  const dayLabel = (c) => {
    const rec = c.recorded || "";
    if (/^today/i.test(rec)) return "Today";
    if (/^yesterday/i.test(rec)) return "Yesterday";
    const d = new Date((c.mtime || 0) * 1000), midnight = new Date().setHours(0, 0, 0, 0);
    if (d >= midnight) return "Today";
    if (d >= midnight - 864e5) return "Yesterday";
    return d.getDate() + " " + MONTHS[d.getMonth()];
  };

  const timeLabel = (c) => {
    const rec = c.recorded || "";
    const m = rec.match(/(\d{1,2}):(\d{2})/);
    if (m) return m[1].padStart(2, "0") + ":" + m[2];
    const d = new Date((c.mtime || 0) * 1000);
    return String(d.getHours()).padStart(2, "0") + ":" +
      String(d.getMinutes()).padStart(2, "0");
  };

  // Spoken total like app.js spokenTime: 9840 -> "2h 44m".
  const spokenTotal = (seconds) => {
    const m = Math.floor(seconds / 60), h = Math.floor(m / 60);
    if (!m) return "";
    return h ? h + "h " + (m % 60) + "m" : m + "m";
  };

  // One settings row from a field, or null when the field is absent.
  const rowFor = (fields, key, label) => {
    const f = fields.find((x) => x.key === key);
    if (!f) return null;
    const row = { n: label || f.label, key: f.key };
    if (f.kind === "bool") {
      row.kind = "bool";
      row.value = f.value === "on" ? "on" : "off";
    } else if (f.kind === "choice") {
      row.kind = "choice";
      row.value = f.value || "";
      row.choices = (f.choices || []).slice();
    } else {
      // Everything else is shown here, edited in the classic pane.
      row.kind = "info";
      row.value = f.value == null ? "" : String(f.value);
    }
    return row;
  };

  const rowsOf = (fields, spec) => {
    const out = [];
    for (const [key, label] of spec) {
      if (out.length >= 5) break;
      const r = rowFor(fields, key, label);
      if (r) out.push(r);
    }
    return out;
  };

  // Group fields in spec order, skipping password-like keys.
  const groupRows = (fields, group, skipKeys) => {
    const out = [];
    for (const f of fields) {
      if (out.length >= 5) break;
      if (f.group !== group) continue;
      if (skipKeys && skipKeys.indexOf(f.key) >= 0) continue;
      if (/password|secret/i.test(f.key)) continue;
      const r = rowFor(fields, f.key);
      if (r) out.push(r);
    }
    return out;
  };

  const findValue = (fields, key) => {
    const f = fields.find((x) => x.key === key);
    return f ? f.value : undefined;
  };

  const from = (snapshot, clipRows) => {
    const snap = snapshot || {};
    const hero = snap.hero || {};
    const obs = snap.obs || {};
    const panel = snap.clips_panel || {};
    const fields = (snap.settings && snap.settings.fields) || [];
    const value = {};
    for (const f of fields) value[f.key] = f.value;

    // ---- clips (newest first) ------------------------------------------------
    // One game can own several folders on disk ("ZZZ", "zenlesszonezero.exe").
    // They show as one: a folder belongs to the game whose name or program it matches.
    const plain = (s) => String(s || "").toLowerCase().replace(/\.exe$/, "").replace(/[^\p{L}\p{N}+]/gu, "");
    const owner = {};
    for (const g of (snap.games || {}).games || []) {
      for (const e of g.exes || []) owner[plain(e)] = g.name;
    }
    for (const g of (snap.games || {}).games || []) owner[plain(g.name)] = g.name;
    const gameOf = (folder) => (plain(folder) && owner[plain(folder)]) || folder;
    // The best picture any of its names found; a clip frame is the last resort.
    const arts = {};
    for (const n of Object.keys(artMap)) {
      const k = gameOf(n), a = artMap[n];
      if (!arts[k] || (arts[k].src === "clip" && a.src !== "clip")) arts[k] = a;
    }
    // The same recording often sits on this PC and on the NAS. It shows once,
    // from this PC when it is here.
    const once = new Map();
    for (const c of Array.isArray(clipRows) ? clipRows : []) {
      const key = c.name && c.size_bytes ? c.name + "|" + c.size_bytes : c.path || c.rel;
      const held = once.get(key);
      if (!held || (held.location === "remote" && c.location !== "remote")) once.set(key, c);
    }
    const rows = [...once.values()].map((c) => Object.assign({}, c, { game: gameOf(c.game) }));
    rows.sort((a, b) => (b.mtime || 0) - (a.mtime || 0));
    const clips = rows.map((c) => ({
      rel: c.rel || "",
      path: c.path || "",
      g: c.game || "",
      day: dayLabel(c),
      time: timeLabel(c),
      len: fmtLen(c.length),
      size: c.size_label || fmtSize(c.size_bytes),
      thumb: c.thumb || "",
      remote: c.location === "remote",
      title: c.title || c.name || ""
    }));

    // ---- games ---------------------------------------------------------------
    // Counts come from the clip rows when they have arrived, else from the
    // panel's per-game counts (the "All clips" entry has key "").
    const counts = {};
    if (Array.isArray(clipRows)) {
      for (const c of rows) counts[c.game] = (counts[c.game] || 0) + 1;
    } else {
      for (const g of panel.games || []) {
        if (g.key) counts[gameOf(g.key)] = (counts[gameOf(g.key)] || 0) + (g.count || 0);
      }
    }
    const sizeByGame = {};
    for (const c of rows) {
      sizeByGame[c.game] = (sizeByGame[c.game] || 0) + (c.size_bytes || 0);
    }

    const gamesPayload = snap.games || {};
    const known = []
      .concat((gamesPayload.games || []).filter((g) => g.mine !== false || counts[g.name]))
      .concat(gamesPayload.non_games || []);
    // Real known games first so their exes/capture win; then any game that
    // only exists in the clip counts gets a bare entry.
    const haveName = {}, notGame = {};
    for (const g of gamesPayload.non_games || []) notGame[g.name] = true;
    for (const g of known) haveName[g.name] = true;
    for (const n of Object.keys(counts)) {
      if (!haveName[n]) known.push({ name: n, exes: [], meta: "", icon: "", capture: "default" });
    }

    const defaultCapture = gamesPayload.default_capture || "record";
    const byKey = {};
    const gList = known.map((g) => {
      const k = g.name;
      const exe0 = (g.exes && g.exes[0]) || "";
      const G = {
        k: k,
        n: k,
        s: shortName(k),
        c: counts[k] || 0,
        size: fmtSize(sizeByGame[k] || 0),
        played: g.played || 0,
        exe: exe0.replace(/^.*[\\/]/, ""),
        // "" when it follows the default. A mode the user chose stays shown as
        // chosen, even when it happens to equal the default.
        start: ["record", "buffer", "both"].indexOf(g.capture) >= 0
          ? g.capture : "",
        art: arts[k] || defaultArt(k)
      };
      byKey[k] = G;
      return G;
    });
    // Most clips first, then most recently played, then name. Folders keep the same order, clips only.
    gList.sort((a, b) => (b.c - a.c) || (b.played - a.played) || a.n.localeCompare(b.n));

    // ---- hero / rec ----------------------------------------------------------
    const state = hero.state || "";
    const recMap = {
      recording: "recording", paused: "paused",
      idle: "waiting", waiting: "waiting",
      disconnected: "offline", connecting: "offline"
    };
    const rec = recMap[state] || "waiting";
    const liveStates = ["recording", "paused"];
    const liveGame = liveStates.indexOf(state) >= 0 ? (hero.title || "") : "";
    // Nothing recorded yet: the first of this person's own games stands in.
    const lastGame = clips.length ? clips[0].g
      : (gList.find((g) => !notGame[g.k] && g.art && g.art.url) || { k: "" }).k;

    // ---- today's spans -------------------------------------------------------
    // Each finished clip ran for its length and ended at its mtime; the live
    // session runs from now minus elapsed. Clamped to today, 0..1 of the day.
    const spans = [];
    const startOfDay = new Date().setHours(0, 0, 0, 0);
    const now = Date.now();
    const dayMs = 864e5;
    const addSpan = (game, fromMs, toMs) => {
      const a = Math.max(fromMs, startOfDay), b = Math.min(toMs, now);
      if (b > a) spans.push({ left: (a - startOfDay) / dayMs,
                              width: (b - a) / dayMs, game: game || "" });
    };
    for (const c of rows) {
      if (dayLabel(c) !== "Today") continue;
      const end = (c.mtime || 0) * 1000;
      const lenS = parseElapsed(c.length);
      addSpan(c.game, end - (lenS > 0 ? lenS * 1000 : 0), end);
    }
    if (liveStates.indexOf(state) >= 0) {
      const el = parseElapsed(hero.elapsed);
      addSpan(liveGame || hero.title || "", now - (el > 0 ? el * 1000 : 0), now);
    }
    const totalS = spans.reduce((t, s) => t + s.width * dayMs / 1000, 0);

    // ---- settings sets --------------------------------------------------------
    const forecast = snap.forecast || {};
    const remote = snap.remote || {};
    const tailscale = remote.tailscale || {};
    const moonlight = remote.moonlight || {};
    const control = moonlight.control || {};

    // look — the scene card. v names the current background in words.
    const sceneVal = value.appearance_scene;
    const lookSet = {
      k: "look", n: "Look", i: "hole",
      v: sceneVal === "galaxy" ? "Galaxy" : "Black hole",
      r: []
    };
    const styleRow = rowFor(fields, "appearance_layout", "Style");
    if (styleRow) {
      styleRow.kind = "style";
      // The design's three directions, in the order they appear on screen.
      styleRow.choices = ["picture", "stones", "orbit"];
      lookSet.r.push(styleRow);
    }
    const bgRow = rowFor(fields, "appearance_scene", "Background");
    if (bgRow) { bgRow.kind = "bg"; lookSet.r.push(bgRow); }
    const motionRow = rowFor(fields, "appearance_motion", "Background motion");
    if (motionRow) lookSet.r.push(motionRow);

    // record — capture behaviour. f would be frames a second; no field has it,
    // so the card carries the eye icon instead.
    const capVal = value.default_capture_mode || defaultCapture;
    const recSet = {
      k: "record", n: "Recording", i: "eye",
      v: capVal === "buffer" ? "Buffer only"
        : capVal === "both" ? "Record and buffer" : "Record on launch",
      r: []
    };
    recSet.r = rowsOf(fields, [
      ["default_capture_mode", "When a game launches"],
      ["idle_timeout_seconds", "Idle timeout"],
      ["min_clip_seconds", "Minimum clip length"],
      ["replay_enabled", "Instant replay"]
    ]);

    // store — disk forecast. f is the days number, fill the used fraction.
    const fcLabel = forecast.label || "";
    const daysMatch = fcLabel.match(/^(\d+)/);
    const storeSet = {
      k: "store", n: "Storage",
      v: fcLabel || "No forecast",
      r: []
    };
    if (daysMatch) storeSet.f = daysMatch[1];
    if (typeof forecast.used_pct === "number") storeSet.fill = forecast.used_pct;
    const rootVal = value.recording_root || "";
    const rootName = rootVal ? rootVal.replace(/[\\/]+$/, "").split(/[\\/]/).pop() : "";
    storeSet.r.push({ n: "Free space", kind: "info", value: forecast.rate || "" });
    if (rootName) {
      storeSet.r.push({ n: "Recording folder", kind: "info", value: rootName });
    }
    const offloadRows = groupRows(fields, "offload", null);
    for (const r of offloadRows) {
      if (storeSet.r.length >= 5) break;
      storeSet.r.push(r);
    }

    // keys — the hotkey card.
    const keysSet = {
      k: "keys", n: "Hotkey", i: "key",
      v: value.toggle_hotkey || "Not set",
      r: rowsOf(fields, [["toggle_hotkey", "Toggle key"]])
        .concat(groupRows(fields, "hotkey", ["toggle_hotkey"]))
        .slice(0, 5)
    };

    // obs — connection card. Never carries the password.
    const obsSet = {
      k: "obs", n: "OBS", i: "obs",
      v: obs.connected ? "Connected" : "Offline",
      r: []
    };
    obsSet.r.push({ n: "Connection", kind: "info", value: obs.label || "" });
    const obsRows = groupRows(fields, "obs", ["obs_password"]);
    for (const r of obsRows) {
      if (obsSet.r.length >= 4) break;   // connection info + 3 fields
      obsSet.r.push(r);
    }

    // upd — updates card. f is the release number on offer or installed.
    const footer = (snap.settings && snap.settings.updates_footer) || {};
    const offer = snap.update_offer || null;
    const relNum = (offer && offer.tag) || footer.version || "";
    const updSet = {
      k: "upd", n: "Updates",
      v: offer ? "Update ready" : "Up to date",
      r: []
    };
    if (relNum) updSet.f = String(relNum).replace(/^v/, "");
    updSet.r.push({ n: "Installed", kind: "info", value: footer.display || footer.version || "" });
    for (const f of fields) {
      if (updSet.r.length >= 5) break;
      if ((f.group === "updates" || f.group === "gamesync") && f.kind === "bool") {
        const r = rowFor(fields, f.key);
        if (r) updSet.r.push(r);
      }
    }

    const remoteRow = rowFor(fields, "remote_page", "Remote page");
    if (remoteRow) lookSet.r.push(remoteRow);

    const sets = [lookSet, recSet, storeSet, keysSet, obsSet, updSet];

    // ---- remote ----------------------------------------------------------------
    const savedHost = (control.host || "").toLowerCase();
    const isSaved = (p) => !!savedHost && [p.name, p.ip].some((v) => (v || "").toLowerCase() === savedHost);
    // Only PCs that can be streamed from: the ones answering now, and the saved one.
    const devs = (tailscale.peers || [])
      .filter((p) => p.streams || isSaved(p))
      .map((p) => ({
        k: p.ip || p.name || "", n: p.name || "",
        awake: !!p.streams,
        note: p.streams ? "Ready to stream" : p.online ? "On, but not answering" : "Asleep"
      }))
      .sort((a, b) => b.awake - a.awake)
      .slice(0, 5);        // the rest are under Details
    if (savedHost && !(tailscale.peers || []).some(isSaved)) {
      devs.push({ k: control.host, n: control.host, awake: true, note: "Saved in Settings" });
    }
    const live = !!(control.client_running || moonlight.state === "live");
    const stream = {
      live: live,
      installed: !!control.installed,
      own: moonlight.own_app || "",
      host: (moonlight.host && moonlight.host.name) || control.host || "",
      label: live ? "Stop streaming" : "Start streaming"
    };

    // ---- pending ---------------------------------------------------------------
    // Apps seen but never classified. TODO: the snapshot has no dedicated
    // counter; games.pending is the closest honest number.
    const pending = (gamesPayload.pending || []).length;

    return {
      games: gList.filter((g) => !notGame[g.k]),
      folders: gList.filter((g) => g.c > 0),
      byKey: byKey,
      clips: clips,
      rec: rec,
      hero: {
        title: hero.title || "",
        sub: hero.source || "",
        note: hero.state === "idle" ? "Recording starts by itself when you open a game." : hero.eyebrow || hero.hint || "",
        seconds: parseElapsed(hero.elapsed),
        actions: (hero.actions || []).slice(),
        enabled: (hero.actions_enabled || []).slice()
      },
      liveGame: liveGame,
      lastGame: lastGame,
      today: { spans: spans, total: spokenTotal(totalS) },
      sets: sets,
      remote: { shown: value.remote_page === "on", devs: stream.own ? [] : devs, stream: stream },
      pending: pending
    };
  };

  window.LookData = {
    from: from,
    setArt: (map) => { artMap = map || {}; }
  };

  // Settings pixel icons from the design. Only add what app.js lacks.
  if (typeof PIXEL_ICONS !== "undefined") {
    if (!PIXEL_ICONS.key) {
      PIXEL_ICONS.key = ['............', '.4444444443.', '.4333333332.',
        '.4344333332.', '.4334433332.', '.4333433332.', '.4333333332.',
        '.4333333332.', '.3222222222.', '.2222222222.', '............',
        '............'];
    }
    if (!PIXEL_ICONS.hole) {
      PIXEL_ICONS.hole = ['............', '...444443...', '..44...443..',
        '.44.....33..', '.4.......3..', '.4.......32.',
        '444......322', '344444433333', '.33333333222',
        '.33.....22..', '..333.222...', '....222.....'];
    }
    if (!PIXEL_ICONS.obs) {
      PIXEL_ICONS.obs = ['...444444...', '..43333333..', '.4333443332.',
        '433344433332', '433443333332', '433433344332',
        '433333344432', '433333334432', '433344444332', '.3333443322.',
        '..33333322..', '...222222...'];
    }
  }
})();
