/* Nebula spike - front end.
 *
 * Three jobs:
 *   1. switch pages and keep the chrome honest
 *   2. bind real data from the existing obsauto modules
 *   3. measure, because the only reason this spike exists is the numbers
 *
 * scene.js draws the background, session.js owns the Session page and tells
 * the scene what to do, icons.js holds the pixel icons.
 */

const $ = (id) => document.getElementById(id);

(function bootAsleepFromQuery() {
  try {
    if (new URLSearchParams(location.search).get("asleep") === "1") {
      document.documentElement.classList.add("asleep");
    }
  } catch (_) { /* file:// */ }
})();

const PANE_META = {
  dashboard: { title: "Session", actions: [] },
  clips:     { title: "Clips", actions: "clips" },
  games:     { title: "Games", actions: "games" },
  remote:    { title: "Remote", actions: [] },
  settings:  { title: "Settings", actions: [] },
  // Reached from Settings and from search, so Settings stays lit in the bar.
  activity:  { title: "Activity log", tab: "settings",
    actions: [["btn-log-filter", "All tags"], ["btn-copy-log", "Copy log"]] },
  macropad:  { title: "Macropad", tab: "settings", actions: [] },
};

let currentPane = "dashboard";
let settingsGroup = "appearance";
let bootCfg = null;
let lastSnapshot = null;
/* First successful snapshot. Until then we refuse .asleep — otherwise a
   boot race (visibilitychange / page_awake / renderer suspend) skips load()
   forever and the HTML placeholders (checking…, reading sessions.jsonl…)
   stick for the whole session. */
let dataReady = false;
let clipState = { game: "", query: "", sort: "Newest" };
let paletteState = { open: false, query: "", index: 0, flat: [], total: 0, groups: [] };
let profileState = { basename: "", name: "", profile: null, summary: "", gb: null };
let gamesState = { tab: "games", query: "" };
let settingsAdvanced = false;
let pendingGameSelect = "";

const PROFILE_ENCODERS = {
  "obs_x264": "x264 (CPU)",
  "nvenc_h264": "NVENC H.264",
  "nvenc_hevc": "NVENC HEVC",
  "jim_nvenc": "NVENC (new)",
  "amd_amf_h264": "AMD H.264",
  "qsv_h264": "QuickSync H.264",
};
const PROFILE_FPS = [24, 30, 48, 60, 120, 144];
const PROFILE_INHERIT = "Inherit default";

/* --- helpers ----------------------------------------------------------- */

function cssNum(name, fallback) {
  const v = parseFloat(getComputedStyle(document.documentElement).getPropertyValue(name));
  return Number.isFinite(v) ? v : fallback;
}

const fmtHMS = (s) => {
  s = Math.max(0, Math.round(s));
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60);
  return h ? `${h}h ${String(m).padStart(2, "0")}m` : `${m}m ${String(s % 60).padStart(2, "0")}s`;
};

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => (
    {"&":"&amp;","<":"&lt;",">":"&gt;","\"":"&quot;","'":"&#39;"}[c]));
}

function boldLabel(label, spans) {
  if (!spans || !spans.length) return esc(label);
  const hit = new Set(spans);
  let out = "";
  for (let i = 0; i < label.length; i++) {
    const ch = label[i];
    out += hit.has(i) ? `<b>${esc(ch)}</b>` : esc(ch);
  }
  return out;
}

/* --- custom listbox (replaces native <select> popups) ------------------ */

let listboxPanel = null;
let listboxState = { host: null, index: 0, options: [], revertValue: null };

function ensureListboxPanel() {
  if (listboxPanel) return listboxPanel;
  listboxPanel = document.createElement("div");
  listboxPanel.id = "listbox-panel";
  listboxPanel.className = "listbox-panel is-hidden";
  listboxPanel.hidden = true;
  listboxPanel.setAttribute("role", "listbox");
  document.body.appendChild(listboxPanel);
  window.addEventListener("scroll", () => {
    if (listboxState.host) positionListboxPanel(listboxState.host);
  }, true);
  window.addEventListener("resize", () => {
    if (listboxState.host) positionListboxPanel(listboxState.host);
  });
  return listboxPanel;
}

function listboxOptionsData(host) {
  const raw = host.getAttribute("data-listbox-options");
  if (!raw) return [];
  try { return JSON.parse(raw); } catch (_) { return []; }
}

function listboxLabelFor(host, value) {
  const hit = listboxOptionsData(host).find((o) => o.value === value);
  return hit ? hit.label : value;
}

function listboxHtml({ id, className, ariaLabel, options, value, profile, setting, capture }) {
  const selected = options.find((o) => o.value === value) || options[0];
  const attrs = [`data-listbox-options="${esc(JSON.stringify(options))}"`, `data-value="${esc(value)}"`];
  if (profile) attrs.push(`data-profile="${esc(profile)}"`);
  if (setting) attrs.push(`data-setting="${esc(setting)}"`);
  if (capture) attrs.push(`data-capture="${esc(capture)}"`);
  return `<div class="listbox ${className || ""}" ${id ? `id="${esc(id)}"` : ""}
    ${ariaLabel ? `aria-label="${esc(ariaLabel)}"` : ""} ${attrs.join(" ")}>
    <button type="button" class="listbox-trigger no-drag" aria-haspopup="listbox" aria-expanded="false">
      <span class="listbox-value">${esc(selected ? selected.label : "")}</span>
      <span class="listbox-chevron" aria-hidden="true"></span>
    </button>
  </div>`;
}

/* Three or four answers fit in one line, so they are all on show. It carries the
   same data attributes and fires the same change event as the listbox. */
function segHtml({ options, value, label, attrs }) {
  return `<div class="seg no-drag" role="group" aria-label="${esc(label || "")}" data-value="${esc(value)}" ${attrs || ""}>
    ${options.map((o) => `<button type="button" data-seg="${esc(o.value)}" aria-pressed="${o.value === value}">${esc(o.label)}</button>`).join("")}
  </div>`;
}

function bindListboxValue(host) {
  if (!host) return;
  const val = host.dataset.value ?? "";
  host.value = val;
  const valEl = host.querySelector(".listbox-value");
  if (valEl) valEl.textContent = listboxLabelFor(host, val);
}

function listboxSetValue(host, value, silent) {
  host.dataset.value = value;
  host.value = value;
  const valEl = host.querySelector(".listbox-value");
  if (valEl) valEl.textContent = listboxLabelFor(host, value);
  if (!silent) host.dispatchEvent(new Event("change", { bubbles: true }));
}

function positionListboxPanel(host) {
  const panel = ensureListboxPanel();
  const trigger = host.querySelector(".listbox-trigger");
  if (!trigger) return;
  const rect = trigger.getBoundingClientRect();
  // lint-allow: a fixed-position popover placed once when it opens. It is not
  // in the document flow, so this reflows nothing behind it, and there is no
  // transform spelling of "sit under that trigger".
  const k = uiScale();        // the panel is zoomed, the rect is in window pixels
  panel.style.top = `${rect.bottom / k + 4}px`;
  panel.style.left = `${rect.left / k}px`;
  panel.style.minWidth = `${rect.width / k}px`;
}

function paintListboxPanel() {
  const panel = ensureListboxPanel();
  const { host, index, options } = listboxState;
  if (!host) return;
  const cur = host.dataset.value;
  panel.innerHTML = options.map((o, i) =>
    `<div class="listbox-option palette-row ${i === index ? "is-active" : ""}"
          role="option" id="listbox-opt-${i}" data-listbox-value="${esc(o.value)}"
          aria-selected="${o.value === cur ? "true" : "false"}">${esc(o.label)}</div>`
  ).join("");
  const active = panel.querySelector(".listbox-option.is-active");
  if (active) active.scrollIntoView({ block: "nearest" });
}

function openListbox(host) {
  if (!host) return;
  if (listboxState.host === host) return;
  closeListboxPanel(false);
  const options = listboxOptionsData(host);
  if (!options.length) return;
  const cur = host.dataset.value;
  let index = options.findIndex((o) => o.value === cur);
  if (index < 0) index = 0;
  listboxState = { host, index, options, revertValue: cur };
  const trigger = host.querySelector(".listbox-trigger");
  if (trigger) trigger.setAttribute("aria-expanded", "true");
  positionListboxPanel(host);
  paintListboxPanel();
  const panel = ensureListboxPanel();
  panel.hidden = false;
  panel.classList.remove("is-hidden");
  requestAnimationFrame(() => panel.classList.add("is-open"));
}

function closeListboxPanel(revert) {
  const { host, revertValue } = listboxState;
  if (!host) {
    listboxState = { host: null, index: 0, options: [], revertValue: null };
    return;
  }
  const trigger = host.querySelector(".listbox-trigger");
  if (trigger) trigger.setAttribute("aria-expanded", "false");
  if (revert && revertValue != null) {
    host.dataset.value = revertValue;
    host.value = revertValue;
    const valEl = host.querySelector(".listbox-value");
    if (valEl) valEl.textContent = listboxLabelFor(host, revertValue);
  }
  const panel = listboxPanel;
  if (panel) {
    panel.classList.remove("is-open");
    setTimeout(() => {
      panel.classList.add("is-hidden");
      panel.hidden = true;
      panel.innerHTML = "";
    }, cssNum("--pane-change-ms", 260));
  }
  listboxState = { host: null, index: 0, options: [], revertValue: null };
}

function selectListboxOption(value) {
  const { host } = listboxState;
  if (!host) return;
  closeListboxPanel(false);
  if (host.dataset.value !== value) listboxSetValue(host, value, false);
  host.querySelector(".listbox-trigger")?.focus();
}

function paletteHotkeyLabel() {
  const fields = (lastSnapshot && lastSnapshot.settings && lastSnapshot.settings.fields) || [];
  const f = fields.find((x) => x.key === "palette_hotkey");
  const raw = (f && f.value) || "ctrl+k";
  return raw.replace(/\+/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());
}

function paletteHotkeyMatch(e) {
  const fields = (lastSnapshot && lastSnapshot.settings && lastSnapshot.settings.fields) || [];
  const f = fields.find((x) => x.key === "palette_hotkey");
  const raw = ((f && f.value) || "ctrl+k").toLowerCase();
  const parts = raw.split("+").map((p) => p.trim());
  const needCtrl = parts.includes("ctrl") || parts.includes("control");
  const needAlt = parts.includes("alt");
  const needShift = parts.includes("shift");
  const keyPart = parts.filter((p) => !["ctrl", "control", "alt", "shift"].includes(p))[0] || "k";
  if (needCtrl !== (e.ctrlKey || e.metaKey)) return false;
  if (needAlt !== e.altKey) return false;
  if (needShift !== e.shiftKey) return false;
  return e.key.toLowerCase() === keyPart;
}

/* --- pane switching ---------------------------------------------------- */

function showPane(name, classic = false) {
  if (!PANE_META[name]) return;
  classicPage = classic;
  closeListboxPanel(false);
  currentPane = name;
  const lit = PANE_META[name].tab || name;
  document.querySelectorAll(".page-btn").forEach((b) => {
    const on = b.dataset.pane === lit;
    b.classList.toggle("is-active", on);
    if (on) b.setAttribute("aria-current", "page"); else b.removeAttribute("aria-current");
  });
  document.documentElement.dataset.page = name;
  document.querySelectorAll(".pane-body").forEach((el) => {
    const on = el.dataset.pane === name;
    el.classList.toggle("is-active", on);
    el.hidden = !on;
  });
  const meta = PANE_META[name];
  $("pane-title").textContent = meta.title;
  const actions = $("pane-actions");
  actions.innerHTML = "";
  if (name === "clips") {
    actions.innerHTML = `
      <input class="search-input no-drag" id="clip-search" type="search" aria-label="Search clips"
             placeholder="Search" value="${esc(clipState.query)}" autocomplete="off">
      ${listboxHtml({
        id: "clip-game",
        className: "plain-select",
        ariaLabel: "Show clips from",
        options: clipGameOptions((lastSnapshot && lastSnapshot.clips_panel) || {}),
        value: clipState.game,
      })}
      ${listboxHtml({
        id: "clip-sort",
        className: "plain-select",
        ariaLabel: "Sort clips",
        options: ["Newest", "Oldest", "Largest"].map((v) => ({ value: v, label: v })),
        value: clipState.sort,
      })}
      <button class="row-act no-drag" id="btn-refresh-clips" type="button" title="Look for new clips" aria-label="Look for new clips">&#xE72C;</button>`;
    actions.querySelectorAll(".listbox").forEach(bindListboxValue);
  } else if (name === "games") {
    actions.innerHTML = `
      <input class="search-input no-drag" id="game-search" type="search" aria-label="Search games"
             placeholder="Search" value="${esc(gamesState.query)}" autocomplete="off">
      <button class="row-act no-drag" id="btn-rescan" type="button" title="Look for new Steam games" aria-label="Look for new Steam games">&#xE72C;</button>`;
  } else {
    for (const [id, label] of meta.actions) {
      const b = document.createElement("button");
      b.className = "text-btn no-drag";
      b.id = id;
      b.textContent = label;
      actions.appendChild(b);
    }
  }

  // load() skips panes that are off screen. Paint this one from the latest
  // snapshot now, before its entrance animation starts, so it never opens
  // stale or empty. No snapshot yet (boot): load() paints it on arrival.
  if (lastSnapshot && staleSections.has(name)) paintPane(name, lastSnapshot);

  const body = document.querySelector(`.pane-body[data-pane="${name}"]`);
  if (body) {
    body.classList.remove("switching");
    void body.offsetWidth;
    body.classList.add("switching");
    // Take the entrance animation off again once it has played.
    //
    // `pane-in` animates transform, and an element with an animation that
    // *can* apply a transform is a containing block for position:fixed
    // descendants for as long as the animation is attached, not just while it
    // runs. Anything fixed inside a page would then be placed from the page.
    const done = () => body.classList.remove("switching");
    body.addEventListener("animationend", done, { once: true });
    // prefers-reduced-motion cancels the animation, so animationend never
    // fires and the class would stick.
    setTimeout(done, cssNum("--pane-change-ms", 260) + 60);
  }
  paneShown();
}

/* --- renderers --------------------------------------------------------- */

/* Write innerHTML only when the markup differs from what this helper last
   wrote. Polls every second while recording and most of them carry identical
   tiles / log rows; re-assigning identical markup still tears down and
   rebuilds the subtree (layout + paint). Only for elements nothing else
   writes to. */
function setHtmlIfChanged(el, html) {
  if (!el || el._lastHtml === html) return;
  el._lastHtml = html;
  el.innerHTML = html;
}

function renderActivity(d) {
  const a = d.activity;
  const filt = a.filter || "All";
  const tagBtn = $("btn-log-filter");
  if (tagBtn) tagBtn.textContent = filt === "All" ? "All tags" : filt;
  const rows = a.rows.filter((r) => filt === "All" || r.tag === filt);
  if (!rows.length) {
    setHtmlIfChanged($("activity"), `<div class="empty">No activity yet</div>`);
    return;
  }
  setHtmlIfChanged($("activity"), rows.map((r) => `
    <div class="log-row">
      <span class="ts">${esc(r.ts)}</span>
      <span class="tag" style="${r.color ? `color:${r.color}` : ""}">[${esc(r.tag || "—")}]</span>
      <span class="msg">${esc(r.text)}</span>
    </div>`).join(""));
}

/* Today on one line, drawn from the clips themselves: each ran for its length and
   ended when its file was last written. (The session log also holds sessions
   that never closed, so its total could pass the hours in the day.) At rest the
   line says how much was recorded; point at a stretch and it says which game
   and when. */
function todaySpans(d) {
  const day = 864e5, start = new Date().setHours(0, 0, 0, 0), now = Date.now(), spans = [];
  const add = (game, from, to, live) => {
    const a = Math.max(from, start), b = Math.min(to, now);
    if (b > a) spans.push({ game, a, b, live, left: (a - start) / day, width: (b - a) / day });
  };
  const live = d.hero.state === "recording" || d.hero.state === "paused";
  const clips = (fullClipsPanel && fullClipsPanel.clips) || [];
  for (const c of clips) if (c.length) add(c.game, c.mtime * 1000 - elapsedSeconds(c.length) * 1000, c.mtime * 1000);
  if (live) add(isUnfinished(clips[0], d) ? clips[0].game : d.hero.title, now - elapsedSeconds(d.hero.elapsed) * 1000, now, true);
  return spans;
}

/* The newest file has no length until OBS closes it. */
const isUnfinished = (c, d) => !!c && !c.length && ["recording", "paused"].includes(d.hero.state);

const clockLabel = (t) => new Date(t).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" });

/* 61260 -> "17h 1m". Under a minute is not worth a number. */
function spokenTime(seconds) {
  const m = Math.floor((seconds || 0) / 60), h = Math.floor(m / 60);
  if (!m) return "Under a minute";
  return h ? `${h}h ${m % 60}m` : `${m}m`;
}

function renderRibbon(d) {
  const track = $("ribbon"), line = $("ribbon-meta");
  if (currentPane !== "clips") return;
  const spans = todaySpans(d), total = spans.reduce((t, s) => t + (s.b - s.a) / 1000, 0);
  const rest = spans.length ? `<b>${esc(spokenTime(total))}</b> recorded today` : "Nothing recorded today";
  const pct = (v) => (v * 100).toFixed(2);
  setHtmlIfChanged(track, spans.map((s, i) => `<div class="blk ${s.live ? "live" : ""}" data-span="${i}"
      style="left:${pct(s.left)}%;width:${pct(s.width)}%"></div>`).join("")
    + `<span class="ribbon-now" style="left:${pct((d.ribbon || {}).now_pct || 0)}%"></span>`);
  setHtmlIfChanged($("ribbon-axis"), ((d.ribbon || {}).axis || []).map((a) => `<span>${esc(a)}</span>`).join(""));
  if (!track.matches(":hover")) line.innerHTML = rest;
  track.onpointerleave = () => { line.innerHTML = rest; };
  track.onpointerover = (e) => {
    const blk = e.target.closest(".blk"), s = blk && spans[Number(blk.dataset.span)];
    if (s) line.innerHTML = `<b>${esc(s.game || "Unknown game")}</b> ${clockLabel(s.a)} to ${s.live ? "now" : clockLabel(s.b)}, ${esc(spokenTime((s.b - s.a) / 1000))}`;
  };
}

function filterClips(clips) {
  let rows = clips || [];
  const q = clipState.query.trim().toLowerCase();
  if (clipState.game) {
    rows = rows.filter((c) => c.game === clipState.game);
  }
  if (q) {
    rows = rows.filter((c) =>
      (c.rel || "").toLowerCase().includes(q) ||
      (c.game || "").toLowerCase().includes(q) ||
      (c.name || "").toLowerCase().includes(q) ||
      (c.title || "").toLowerCase().includes(q));
  }
  rows = [...rows];
  if (clipState.sort === "Oldest") {
    rows.sort((a, b) => a.mtime - b.mtime);
  } else if (clipState.sort === "Largest") {
    rows.sort((a, b) => b.size_bytes - a.size_bytes);
  } else {
    rows.sort((a, b) => b.mtime - a.mtime);
  }
  return rows;
}

function clipGameOptions(cp) {
  const games = cp.games && cp.games.length ? cp.games : [{ key: "", name: "All clips" }];
  return games.map((g) => ({ value: g.key || "", label: g.key ? `${g.name} (${g.count})` : "All games" }));
}

function renderClipGames(cp) {
  const host = $("clip-game");
  if (!host || listboxState.host === host) return;
  const options = clipGameOptions(cp);
  // The last clip of a game can go while it is the filter.
  if (!options.some((o) => o.value === clipState.game)) clipState.game = "";
  host.dataset.listboxOptions = JSON.stringify(options);
  listboxSetValue(host, clipState.game, true);
}

/* ---- On-demand NAS clips (interaction states) -------------------------
   States a screenshot cannot show: remote → downloading (bytes) → cached,
   offline, error. Motion is transform/opacity only; chrome exits faster
   than it enters. */

const CLIP_GLYPH = {
  play: "\uE768",       /* Play */
  pause: "\uE769",      /* Pause */
  download: "\uE896",   /* Download */
  offline: "\uEBB5",    /* CloudOffline */
  error: "\uE783",      /* Error */
  cached: "\uE8F1",     /* Soft landing / saved-ish */
  cancel: "\uE711",     /* Cancel */
};

const clipFetchTimers = {};
const clipFetchUi = {};  // rel -> {state, bytes, total, error}

function formatClipBytes(n) {
  n = Number(n) || 0;
  if (n < 1024) return n + " B";
  if (n < 1048576) return (n / 1024).toFixed(0) + " KB";
  if (n < 1073741824) return (n / 1048576).toFixed(1) + " MB";
  return (n / 1073741824).toFixed(2) + " GB";
}

function clipUiState(c) {
  const rel = c.rel || c.path || "";
  const live = clipFetchUi[rel];
  if (live && live.state === "downloading") return "downloading";
  if (live && live.state === "paused") return "paused";
  if (live && live.state === "error") return "error";
  const loc = c.location || "local";
  const avail = c.availability || "online";
  if (loc === "local") return "local";
  if (loc === "cached") return "cached";
  if (avail === "offline") return "offline";
  if (avail === "missing") return "missing";
  return "remote";
}

function clipBadge(state) {
  switch (state) {
    case "local": return null;
    case "remote":
      return { cls: "clip-badge clip-badge-remote", label: "NAS",
        title: "On the NAS. Play downloads a temporary copy." };
    case "downloading":
      return { cls: "clip-badge clip-badge-downloading", label: "Fetching",
        title: "Downloading into local cache" };
    case "paused":
      return { cls: "clip-badge clip-badge-paused", label: "Paused",
        title: "Download paused — resume or cancel" };
    case "offline":
      return { cls: "clip-badge clip-badge-offline", label: "Offline",
        title: "Indexed on NAS, but the share is unreachable" };
    case "missing":
      return { cls: "clip-badge clip-badge-missing", label: "Missing",
        title: "Indexed, but the NAS file was not found" };
    case "error":
      return { cls: "clip-badge clip-badge-error", label: "Error",
        title: "Last fetch failed" };
    default: return null;
  }
}

function clipPlayGlyph(state) {
  if (state === "downloading") return CLIP_GLYPH.pause;
  if (state === "paused") return CLIP_GLYPH.play;
  if (state === "offline") return CLIP_GLYPH.offline;
  if (state === "error" || state === "missing") return CLIP_GLYPH.error;
  if (state === "remote") return CLIP_GLYPH.download;
  return CLIP_GLYPH.play;
}

function clipPlayTitle(state) {
  if (state === "downloading") return "Pause download";
  if (state === "paused") return "Resume download";
  if (state === "offline") return "NAS offline — can't play yet";
  if (state === "missing") return "Clip missing on NAS";
  if (state === "error") return "Retry download & play";
  if (state === "remote") return "Download & play";
  if (state === "cached") return "Play cached copy";
  return "Play";
}

function clipStatusLine(c, state) {
  const rel = c.rel || "";
  const live = clipFetchUi[rel];
  if ((state === "downloading" || state === "paused") && live) {
    const total = Number(live.total) || 0;
    const bytes = Number(live.bytes) || 0;
    const verb = state === "paused" ? "Paused" : "Downloading";
    if (total > 0) {
      const pct = Math.max(0, Math.min(100, Math.round(100 * bytes / total)));
      return `${verb} ${formatClipBytes(bytes)} / ${formatClipBytes(total)} · ${pct}%`;
    }
    return bytes ? `${verb} ${formatClipBytes(bytes)}…` : (state === "paused" ? "Paused" : "Starting download…");
  }
  if (state === "error" && live && live.error) return live.error;
  if (state === "offline") return "On the NAS, which is offline";
  if (state === "missing") return "Missing from the NAS";
  return c.facts || "";
}

function clipProgressPct(rel) {
  const live = clipFetchUi[rel];
  if (!live || (live.state !== "downloading" && live.state !== "paused")) return 0;
  const total = Number(live.total) || 0;
  const bytes = Number(live.bytes) || 0;
  if (total <= 0) return 0;
  return Math.max(0, Math.min(1, bytes / total));
}

function updateClipRowProgress(rel) {
  if (window.Look) Look.fetching(clipFetchUi[rel]);
  const row = document.querySelector(`.clip-row[data-rel="${CSS.escape(rel)}"]`);
  if (!row) return;
  const live = clipFetchUi[rel] || {};
  const state = live.state || row.dataset.ui || "";
  const ui = (state === "downloading" || state === "paused" || state === "error")
    ? state
    : (row.dataset.ui || "remote");
  const sub = row.querySelector(".sub");
  const badge = row.querySelector(".clip-badge");
  const play = row.querySelector("[data-open]");
  const cancel = row.querySelector("[data-cancel-fetch]");
  const meter = row.querySelector(".clip-fetch-meter > i");
  const wrap = row.querySelector(".clip-fetch-meter");
  if (sub) {
    const stub = { rel, facts: row.dataset.facts };
    sub.textContent = clipStatusLine(stub, ui);
  }
  if (play) {
    play.textContent = clipPlayGlyph(ui);
    play.title = clipPlayTitle(ui);
    play.classList.toggle("is-fetching", ui === "downloading");
    play.classList.toggle("is-paused", ui === "paused");
    play.disabled = false;
    play.setAttribute("aria-busy", ui === "downloading" ? "true" : "false");
  }
  if (cancel) {
    const show = ui === "downloading" || ui === "paused";
    cancel.hidden = !show;
    cancel.disabled = !show;
  }
  if (badge) {
    const b = clipBadge(ui);
    if (b) {
      badge.className = b.cls;
      badge.textContent = b.label;
      badge.title = b.title;
      badge.hidden = false;
    }
  }
  const pct = clipProgressPct(rel);
  if (wrap && meter) {
    wrap.classList.toggle("is-on", ui === "downloading" || ui === "paused");
    wrap.classList.toggle("is-paused", ui === "paused");
    meter.style.transform = "scaleX(" + pct.toFixed(4) + ")";
  }
  row.classList.toggle("is-fetching", ui === "downloading");
  row.classList.toggle("is-paused", ui === "paused");
  row.classList.toggle("is-fetch-exit", state === "ready");
  row.dataset.ui = ui === "downloading" || ui === "paused" ? ui : row.dataset.ui;
}

async function openClip(rel, btn) {
  if (!rel || !window.pywebview || !window.pywebview.api) return;
  const row = btn
    ? btn.closest(".clip-row")
    : document.querySelector(`.clip-row[data-rel="${CSS.escape(rel)}"]`);
  const playBtn = (btn && btn.matches("[data-open]"))
    ? btn
    : (row && row.querySelector("[data-open]"));
  const live = clipFetchUi[rel];
  const ui = (live && (live.state === "downloading" || live.state === "paused"))
    ? live.state
    : ((row && row.dataset.ui) || "local");

  if (ui === "downloading") {
    return pauseClipFetch(rel);
  }
  if (ui === "paused") {
    return resumeClipFetch(rel);
  }
  if (ui === "offline") {
    alert("This clip is on the NAS, which isn't reachable right now.\n\nIt stays in the list — try again when the share is up.");
    return;
  }
  if (ui === "missing") {
    alert("This clip is indexed but wasn't found on the NAS.\n\nRefresh when the NAS is up to reconcile the list.");
    return;
  }
  if (playBtn) {
    playBtn.classList.add("is-fetching");
  }
  try {
    const res = await window.pywebview.api.open_clip(rel);
    if (!res || res.ok === false) {
      clipFetchUi[rel] = {
        state: "error",
        bytes: 0,
        total: 0,
        error: (res && res.error) || "Couldn't open clip",
      };
      updateClipRowProgress(rel);
      alert((res && res.error) || "Couldn't open clip");
      return;
    }
    if (res.started) {
      clipFetchUi[rel] = Object.assign(
        { state: "downloading", bytes: 0, total: 0, error: "" },
        res.status || {});
      updateClipRowProgress(rel);
      pollClipFetch(rel, playBtn);
      return;
    }
    // Instant local/cached open — clear any prior error chrome quickly.
    delete clipFetchUi[rel];
    if (row) {
      row.classList.add("is-fetch-exit");
      setTimeout(() => row.classList.remove("is-fetch-exit"), 120);
    }
  } catch (err) {
    alert(String(err && err.message || err || "Couldn't open clip"));
  } finally {
    if (playBtn && !clipFetchTimers[rel]) {
      playBtn.classList.remove("is-fetching");
    }
  }
}

async function pauseClipFetch(rel) {
  try {
    const res = await window.pywebview.api.pause_clip_fetch(rel);
    if (res && res.status) {
      clipFetchUi[rel] = Object.assign(
        { state: "paused", bytes: 0, total: 0, error: "" },
        res.status);
      updateClipRowProgress(rel);
    }
  } catch (err) {
    alert(String(err && err.message || err || "Couldn't pause"));
  }
}

async function resumeClipFetch(rel) {
  try {
    const res = await window.pywebview.api.resume_clip_fetch(rel);
    if (res && res.status) {
      clipFetchUi[rel] = Object.assign(
        { state: "downloading", bytes: 0, total: 0, error: "" },
        res.status);
      updateClipRowProgress(rel);
      pollClipFetch(rel);
    }
  } catch (err) {
    alert(String(err && err.message || err || "Couldn't resume"));
  }
}

async function cancelClipFetch(rel) {
  try {
    await window.pywebview.api.cancel_clip_fetch(rel);
    delete clipFetchUi[rel];
    if (clipFetchTimers[rel]) {
      clearInterval(clipFetchTimers[rel]);
      delete clipFetchTimers[rel];
    }
    // Progress was drawn straight onto the card, so draw the wall afresh.
    $("rows")._cards = "";
    if (lastSnapshot) renderClips(lastSnapshot);
  } catch (err) {
    alert(String(err && err.message || err || "Couldn't cancel"));
  }
}

function pollClipFetch(rel, playBtn) {
  if (clipFetchTimers[rel]) clearInterval(clipFetchTimers[rel]);
  // No wall-clock cap on total download time — multi-GB NAS fetches over
  // Tailscale can run for hours. Only stall (no byte progress) times out.
  const STALL_MS = 5 * 60 * 1000;
  const POLL_MS = 500;
  let lastBytes = -1;
  let lastProgressAt = Date.now();
  clipFetchTimers[rel] = setInterval(async () => {
    let st = null;
    try {
      st = await window.pywebview.api.clip_fetch_status(rel);
    } catch (_) {
      st = null;
    }
    if (!st) return;
    const bytes = Number(st.bytes) || 0;
    const state = st.state || "idle";
    if (state === "downloading") {
      if (bytes !== lastBytes) {
        lastBytes = bytes;
        lastProgressAt = Date.now();
      }
    } else if (state === "paused") {
      // Paused on purpose — don't count as a stall.
      lastProgressAt = Date.now();
    }
    clipFetchUi[rel] = {
      state,
      bytes,
      total: st.total || 0,
      error: st.error || "",
    };
    updateClipRowProgress(rel);
    if (state === "paused") {
      return;
    }
    if (state === "ready") {
      clearInterval(clipFetchTimers[rel]);
      delete clipFetchTimers[rel];
      // Exit chrome faster than enter (press beat).
      const row = document.querySelector(`.clip-row[data-rel="${CSS.escape(rel)}"]`);
      if (row) {
        row.classList.remove("is-fetching", "is-paused");
        row.classList.add("is-fetch-exit");
        const wrap = row.querySelector(".clip-fetch-meter");
        if (wrap) wrap.classList.remove("is-on", "is-paused");
        setTimeout(() => {
          row.classList.remove("is-fetch-exit");
          delete clipFetchUi[rel];
          load();
        }, 120);
      } else {
        delete clipFetchUi[rel];
        load();
      }
      if (playBtn) {
        playBtn.classList.remove("is-fetching", "is-paused");
      }
      return;
    }
    if (state === "idle") {
      // Cancelled.
      clearInterval(clipFetchTimers[rel]);
      delete clipFetchTimers[rel];
      delete clipFetchUi[rel];
      updateClipRowProgress(rel);
      if (playBtn) playBtn.classList.remove("is-fetching", "is-paused");
      return;
    }
    if (state === "error") {
      clearInterval(clipFetchTimers[rel]);
      delete clipFetchTimers[rel];
      if (playBtn) {
        playBtn.classList.remove("is-fetching", "is-paused");
      }
      alert(st.error || "Download failed");
      return;
    }
    if (state === "downloading" && (Date.now() - lastProgressAt) > STALL_MS) {
      clearInterval(clipFetchTimers[rel]);
      delete clipFetchTimers[rel];
      if (playBtn) {
        playBtn.classList.remove("is-fetching", "is-paused");
      }
      clipFetchUi[rel] = {
        state: "error",
        bytes,
        total: st.total || 0,
        error: "Download stalled — no progress for 5 minutes. Check the NAS, then retry.",
      };
      updateClipRowProgress(rel);
      alert(clipFetchUi[rel].error);
    }
  }, POLL_MS);
}

let fullClipsPanel = null;
let clipsRowsPending = false;

function sameClipsRevision(a, b) {
  return a && b && a.revision === b.revision && a.thumbs_revision === b.thumbs_revision;
}

function renderClips(d) {
  if (currentPane !== "clips") return;
  const light = d.clips_panel || {};
  let cp = light;
  if (light.rows === "deferred") {
    if (!sameClipsRevision(light, fullClipsPanel)) {
      loadClipRows(() => { if (lastSnapshot && currentPane === "clips") { renderClips(lastSnapshot); renderRibbon(lastSnapshot); } });
    }
    cp = { ...light, clips: fullClipsPanel ? fullClipsPanel.clips : [] };
  }
  const rows = $("rows");
  if (!rows) return;
  renderClipGames(cp);

  if (cp.scanning && !(cp.clips && cp.clips.length)) {
    rows.innerHTML = `<div class="empty clips-empty clips-empty-rich">
      <div class="clips-empty-title">Scanning…</div>
      <div class="clips-empty-body">${cp.nas_configured
        ? "Checking local recordings and the NAS index."
        : "Checking your clips folder."}</div>
    </div>`;
    return;
  }
  if (cp.error) {
    rows.innerHTML = `<div class="empty clips-empty clips-empty-rich">
      <div class="clips-empty-title">Couldn't read clips</div>
      <div class="clips-empty-body">${esc(cp.root || "")}<br>${esc(cp.error)}</div>
    </div>`;
    return;
  }

  const all = cp.clips || [];
  const filtered = filterClips(all);
  if (!filtered.length) {
    // Rows are fetched after the light snapshot. Until they land, a library
    // that has clips must not paint as an empty search.
    if (!all.length && light.rows === "deferred" && (light.summary || {}).count) {
      rows.innerHTML = `<div class="empty clips-empty clips-empty-rich">
        <div class="clips-empty-title">Scanning…</div>
        <div class="clips-empty-body">Checking your clips folder.</div>
      </div>`;
      return;
    }
    if (!all.length && (cp.empty_title || cp.empty_body)) {
      rows.innerHTML = `<div class="empty clips-empty clips-empty-rich" data-kind="${esc(cp.empty_kind || "")}">
        <div class="clips-empty-title">${esc(cp.empty_title || "No clips yet")}</div>
        <div class="clips-empty-body">${esc(cp.empty_body || cp.min_clip_note || "")}</div>
        <div class="clips-empty-hint">${esc(cp.empty_hint || "Play a game and the clip shows up here.")}</div>
      </div>`;
      return;
    }
    rows.innerHTML = `<div class="empty clips-empty clips-empty-rich">
      <div class="clips-empty-title">No matches</div>
      <div class="clips-empty-body">${esc(cp.min_clip_note || "Try another search or game filter.")}</div>
    </div>`;
    return;
  }

  // Grouped by day while they are in date order; "Largest" is one long run.
  let day = "";
  const cards = filtered.map((c) => {
    const id = esc(c.rel || c.path);
    const state = clipUiState(c);
    const busy = state === "downloading" || state === "paused";
    const when = new Date(c.mtime * 1000);
    const label = clipState.sort === "Largest" ? "" : dayLabel(when);
    const head = label && label !== day ? `<h2 class="wall-day">${esc(label)}</h2>` : "";
    day = label;
    const clock = clockLabel(when);
    const facts = isUnfinished(c, d) && c === all[0] ? "Recording now" : [label ? clock : shortDate(when), c.length ? spokenLength(c.length) : "", c.size_label].filter(Boolean).join("  ");
    const badge = clipBadge(state);
    const flags = [busy ? "is-fetching" : "", state === "paused" ? "is-paused" : "", state === "offline" ? "is-offline" : "",
      state === "error" || state === "missing" ? "is-error" : ""].filter(Boolean).join(" ");
    return `${head}
    <article class="clip-row ${flags}" data-rel="${id}" data-path="${esc(c.path || "")}" data-facts="${esc(facts)}"
         data-ui="${esc(state)}" tabindex="0" role="button" title="${id}"
         aria-label="Play ${esc(c.game)}, ${esc(facts)}">
      <div class="thumb">${c.thumb ? `<img src="${c.thumb}" alt="" decoding="async">` : `<span class="init">${esc(c.initials)}</span>`}
        ${badge ? `<span class="${badge.cls}" title="${esc(badge.title)}">${esc(badge.label)}</span>` : ""}
        <div class="acts">
          <button class="row-act no-drag" type="button" data-open="${id}" title="${esc(clipPlayTitle(state))}">${clipPlayGlyph(state)}</button>
          <button class="row-act no-drag" type="button" data-cancel-fetch="${id}" title="Cancel download" ${busy ? "" : "hidden disabled"}>${CLIP_GLYPH.cancel}</button>
          <button class="row-act no-drag" type="button" data-reveal="${id}" title="Show in folder">&#xE838;</button>
          <button class="row-act no-drag" type="button" data-delete="${id}" title="Delete">&#xE74D;</button>
        </div>
        <div class="clip-fetch-meter${busy ? " is-on" : ""}" aria-hidden="true"><i style="transform:scaleX(${clipProgressPct(c.rel || "").toFixed(4)})"></i></div>
      </div>
      <div class="name">${esc(c.game)}</div>
      <div class="sub">${esc(clipStatusLine({ rel: c.rel, facts }, state))}</div>
    </article>`;
  });
  if (cp.capped && filtered.length >= (cp.cap || 400)) {
    cards.push(`<p class="wall-day quiet-text">These are the newest ${cp.cap}. Older ones are in the folder.</p>`);
  }
  const html = cards.join("");
  // The empty states above write here too, so compare with what is on screen.
  if (rows._cards === html && rows.querySelector(".clip-row")) return;
  rows._cards = html;
  rows.innerHTML = html;
}

const shortDate = (when) => when.toLocaleDateString("en-GB", { day: "numeric", month: "short" });
function dayLabel(when) {
  const midnight = new Date().setHours(0, 0, 0, 0), days = Math.ceil((midnight - when) / 864e5);
  if (days <= 0) return "Today";
  if (days === 1) return "Yesterday";
  return when.toLocaleDateString("en-GB", { weekday: "long", day: "numeric", month: "long" });
}
/* "4:21:30" -> "4h 21m", "0:04" -> "4s" */
function spokenLength(text) {
  const s = text.split(":").reduce((t, n) => t * 60 + (parseInt(n, 10) || 0), 0);
  return s < 60 ? `${s}s` : spokenTime(s);
}

function renderForecast(d) {
  const f = d && d.forecast;
  if (!f) return;
  $("fc-days").textContent = f.label || "";
  $("fc-rate").textContent = (f.rate || "").split(" · ")[0];
}

function renderConn(d) {
  const el = $("conn");
  el.className = "conn " + (d.obs.live ? "live" : d.obs.connected ? "ok" : "");
  $("conn-label").textContent = d.obs.label;
}

/* The row's icon: the executable's own where Nebula has seen it run, and a
   monogram tile from the name otherwise. Both arrive as a data URL from
   app_icons.py, so this does not have to know which it got - and the empty
   .ico square stays as the fallback if a row somehow has neither. */
function appIconImg(row, size) {
  if (!row || !row.icon) return "";
  return `<img src="${esc(row.icon)}" alt="" width="${size}" height="${size}">`;
}

const CAPTURE_OPTIONS = [
  { value: "default", label: "Usual" },
  { value: "record", label: "Record" },
  { value: "buffer", label: "Replay only" },
  { value: "both", label: "Both" },
];
const gameKey = (name) => (name || "").toLowerCase();

function renderPending(p) {
  const host = $("pending-core");
  host.hidden = !p;
  // Leave the name alone while it is being typed.
  if (!p || (host.contains(document.activeElement) && document.activeElement.matches("input"))) return;
  setHtmlIfChanged(host, `
    <p class="pending-ask">Is <b>${esc(p.name)}</b> a game?</p>
    <input class="field-input no-drag" data-pending-name type="text" aria-label="Folder name"
           value="${esc(p.name)}" autocomplete="off">
    <button class="pill primary no-drag" data-classify="1" data-key="${esc(p.key)}">Yes, record it</button>
    <button class="text-btn no-drag" data-classify="0" data-key="${esc(p.key)}">No, ignore it</button>`);
}

function renderGames(d) {
  const g = d.games;
  renderPending((g.pending || [])[0]);

  const ignored = gamesState.tab === "ignored";
  $("games-list").closest(".split").dataset.tab = gamesState.tab;
  const tab = (key, label, n) =>
    `<button type="button" data-games-tab="${key}" aria-pressed="${gamesState.tab === key}">${label} <span>${n}</span></button>`;
  setHtmlIfChanged($("games-tab"), tab("games", "Games", g.games.length) + tab("ignored", "Ignored", g.non_games.length));

  const q = gamesState.query.trim().toLowerCase();
  const rows = (ignored ? g.non_games : g.games).filter((r) => !q || r.name.toLowerCase().includes(q));
  const list = $("games-list");
  if (!rows.length) {
    setHtmlIfChanged(list, `<p class="quiet-text">${q ? "No matches." : ignored ? "Nothing ignored yet."
      : "No games yet. Start one and Nebula asks once."}</p>`);
  } else if (ignored) {
    setHtmlIfChanged(list, rows.map((r) => `
      <div class="grow-row is-app" data-promote="${esc(r.name)}">
        <span class="ico">${appIconImg(r, 24)}</span><span class="nm">${esc(r.name)}</span>
        <button class="text-btn no-drag" type="button" data-promote-btn>It's a game</button>
      </div>`).join(""));
  } else {
    // What you actually record comes first; the rest of the library follows.
    const clips = {};
    for (const c of (d.clips_panel || {}).games || []) if (c.key) clips[gameKey(c.key)] = c.count;
    const count = (r) => clips[gameKey(r.name)] || 0;
    const played = rows.filter(count).sort((a, b) => count(b) - count(a)), rest = rows.filter((r) => !count(r));
    const line = (r) => {
      const exe = (r.exes && r.exes[0]) || "";
      return `<button class="grow-row no-drag" type="button" data-game="${esc(r.name)}" data-basename="${esc(exe)}"
          aria-pressed="${!!exe && profileState.basename === exe}">
        <span class="ico">${appIconImg(r, 24)}</span><span class="nm">${esc(r.name)}</span>
        ${count(r) ? `<span class="meta">${count(r)}</span>` : ""}</button>`;
    };
    setHtmlIfChanged(list, (played.length ? `<h3>Recorded</h3>${played.map(line).join("")}` : "")
      + (rest.length ? `<h3>${played.length ? "Everything else" : "Library"}</h3>${rest.map(line).join("")}` : ""));
    // Open on the game you record most, so the page never starts half empty.
    const first = played.concat(rest).find((r) => r.exes && r.exes[0]);
    if (!profileState.basename && !pendingGameSelect && first) pendingGameSelect = first.name;
  }

  if (pendingGameSelect) {
    const want = g.games.find((r) => r.name === pendingGameSelect);
    pendingGameSelect = "";
    if (want && want.exes && want.exes[0]) selectGame(want.exes[0], want.name);
  }
}

/* One setting to a line: what it is on the left, the control on the right. The
   config key is in the tooltip for anyone who edits the file by hand. */
function lineHtml({ key, label, hint, control, err, wide, attrs }) {
  const [short, more] = splitHint(hint);
  return `<div class="line${wide ? " is-wide" : ""}${err ? " is-error" : ""}" ${attrs || ""}>
    <div class="line-copy">
      <span class="line-label" title="${esc(key || "")}">${esc(label)}</span>
      ${short ? `<p class="line-hint">${esc(short)}${more
        ? ` <button type="button" class="more no-drag" data-more>More</button><span hidden>${esc(more)}</span>` : ""}</p>` : ""}
      ${err ? `<p class="field-error">${esc(err)}</p>` : ""}
    </div>
    <div class="line-control">${control}</div>
  </div>`;
}

/* First sentence, and whatever follows it. */
function splitHint(hint) {
  const m = /^(.{12,}?(?<!\be\.g|\bi\.e)[.?!])\s+(?=[A-Z0-9])(.+)$/s.exec(hint || "");
  return m ? [m[1], m[2]] : [hint || "", ""];
}

const switchHtml = (attr, key, on, label) =>
  `<button type="button" class="switch no-drag ${on ? "is-on" : ""}" ${attr}="${esc(key)}" aria-pressed="${on}" aria-label="${esc(label)}"></button>`;

function profileLine(key, label, hint, value, err) {
  const menu = key === "fps" ? PROFILE_FPS.map((n) => ({ value: String(n), label: `${n} fps` }))
    : key === "encoder" ? Object.entries(PROFILE_ENCODERS).map(([id, nm]) => ({ value: id, label: nm })) : null;
  const text = value == null ? "" : String(value);
  const control = menu
    ? listboxHtml({ className: "field-select", ariaLabel: label, profile: key, value: text,
      options: [{ value: "", label: PROFILE_INHERIT }].concat(menu) })
    : `<input class="field-input no-drag" data-profile="${esc(key)}" aria-label="${esc(label)}"
         value="${esc(text)}" placeholder="${PROFILE_INHERIT}" autocomplete="off">`;
  return lineHtml({ key, label, hint, control, err });
}

/* The newest still Nebula has of this game, so the page shows the game itself. */
function gameStill(name) {
  const clip = ((fullClipsPanel && fullClipsPanel.clips) || [])
    .filter((c) => c.thumb && gameKey(c.game) === gameKey(name)).sort((a, b) => b.mtime - a.mtime)[0];
  return clip ? clip.thumb : "";
}

function renderProfilePanel(errs) {
  const host = $("profile-body");
  if (!host) return;
  // The page repaints every second or so. Never under somebody's typing.
  if (!errs && (host.contains(document.activeElement) && document.activeElement.matches("input")
    || (listboxState.host && host.contains(listboxState.host)))) return;
  if (!profileState.basename) { setHtmlIfChanged(host, ""); return; }
  errs = errs || {};
  const p = profileState.profile || {};
  const row = lastSnapshot && lastSnapshot.games.games.find((r) => (r.exes || [])[0] === profileState.basename);
  const usual = { record: "records it", buffer: "keeps a replay ready", both: "does both" };
  const def = (lastSnapshot && lastSnapshot.games.default_capture) || "record";
  const still = gameStill(profileState.name);
  setHtmlIfChanged(host, `
    <header class="game-head">
      ${still ? `<img class="game-still" src="${still}" alt="">` : `<span class="game-icon">${appIconImg(row, 48)}</span>`}
      <h2 class="game-name">${esc(profileState.name)}</h2>
    </header>
    ${lineHtml({ key: profileState.basename, label: "When it starts", hint: `Usual ${usual[def] || usual.record}.`, wide: true,
      control: segHtml({ label: "When it starts", options: CAPTURE_OPTIONS, value: (row && row.capture) || "default",
        attrs: `data-capture="${esc(profileState.basename)}"` }) })}
    ${lineHtml({ label: "Folder name", hint: "New recordings only. Old folders stay where they are.",
      control: `<input class="field-input no-drag" data-game-name type="text" aria-label="Folder name"
        value="${esc(profileState.name)}" autocomplete="off">
        <button type="button" class="text-btn no-drag" data-rename-game hidden>Save</button>` })}
    <details class="advanced" data-advanced="game" ${profileState.open || Object.keys(errs).length ? "open" : ""}>
      <summary class="no-drag">Picture quality <span>${esc(profileState.summary || "same as every game")}</span></summary>
      ${lineHtml({ key: "enabled", label: "Use these for this game", control: switchHtml("data-profile-toggle", "enabled", p.enabled !== false, "Use these for this game"), err: errs.enabled })}
      ${profileLine("res", "Resolution", "For example 2560x1440.", p.res, errs.res)}
      ${profileLine("fps", "Frame rate", "", p.fps, errs.fps)}
      ${profileLine("encoder", "Encoder", "", p.encoder, errs.encoder)}
      ${profileLine("bitrate_kbps", "Bitrate", profileState.gb
        ? `In kb/s. About ${profileState.gb.toFixed(1)} GB an hour.` : "In kb/s, for example 18000.", p.bitrate_kbps, errs.bitrate_kbps)}
      ${profileLine("scene", "OBS scene", "", p.scene, errs.scene)}
    </details>`);
  host.querySelectorAll(".listbox").forEach(bindListboxValue);
}

async function saveGameDisplayName() {
  if (!profileState.basename) return;
  const host = $("profile-body");
  const input = host && host.querySelector("[data-game-name]");
  const name = input ? input.value.trim() : "";
  if (!name) {
    fail("games", "Folder name can’t be empty");
    return;
  }
  const r = await window.pywebview.api.rename_game(profileState.basename, name);
  if (!r || !r.ok) {
    fail("games", (r && r.error) || "rename failed");
    return;
  }
  profileState.name = r.name || name;
  pendingGameSelect = r.name || name;
  await load();
  if (profileState.basename) {
    await selectGame(profileState.basename, profileState.name);
  }
}

async function selectGame(basename, name) {
  basename = (basename || "").trim();
  name = (name || "").trim();
  if (!basename) return;
  profileState = { basename, name, profile: null, summary: "", gb: null, open: profileState.open };
  const r = await window.pywebview.api.profile_get(basename);
  if (!r.ok) {
    fail("profile", r.error || "load failed");
    renderProfilePanel();
    if (lastSnapshot) renderGames(lastSnapshot);
    return;
  }
  profileState.profile = r.profile || {};
  profileState.summary = r.summary || "";
  profileState.gb = r.gb_per_hour != null ? r.gb_per_hour : null;
  renderProfilePanel();
  if (lastSnapshot) renderGames(lastSnapshot);
  // Its picture comes from the clip list, which only the Clips page has asked for.
  if (!fullClipsPanel) loadClipRows(() => renderProfilePanel());
}

function loadClipRows(then) {
  if (clipsRowsPending) return;
  clipsRowsPending = true;
  window.pywebview.api.clips_rows().then((panel) => { fullClipsPanel = panel; then(); })
    .catch((e) => fail("clips", e)).finally(() => { clipsRowsPending = false; });
}

function collectProfileRaw() {
  const host = $("profile-body");
  if (!host || !profileState.basename) return { enabled: true };
  const raw = { enabled: true };
  const toggle = host.querySelector("[data-profile-toggle='enabled']");
  if (toggle) raw.enabled = toggle.classList.contains("is-on");
  host.querySelectorAll("[data-profile]").forEach((el) => {
    const key = el.dataset.profile;
    let val = el.value;
    if (key === "fps" || key === "bitrate_kbps") {
      val = val.trim();
      if (val === "") raw[key] = null;
      else raw[key] = key === "fps" ? parseInt(val, 10) : parseInt(val, 10);
    } else {
      raw[key] = val.trim();
    }
  });
  return raw;
}

async function commitProfile(key) {
  if (!profileState.basename) return;
  const raw = collectProfileRaw();
  const r = await window.pywebview.api.profile_save(profileState.basename, raw);
  if (!r.ok) {
    const errs = {};
    errs[key || "scene"] = r.error || "Save rejected";
    renderProfilePanel(errs);
    return;
  }
  profileState.profile = r.profile || {};
  profileState.summary = r.summary || "";
  const kbps = profileState.profile && profileState.profile.bitrate_kbps;
  profileState.gb = kbps ? (kbps * 1000 * 3600 / 8 / (1024 ** 3)) : null;
  renderProfilePanel();
}

/* Segoe Fluent Icons — verified codepoints from gui.py._ICON_CODEPOINTS.
   Pick from row.action only; never sniff row.label. */
const PALETTE_GLYPHS = {
  goto: {
    dashboard: "\uE704",
    clips: "\uE714",
    games: "\uE7FC",
    remote: "\uE701",       /* Wifi */
    macropad: "\uE765",
    settings: "\uE9E9",
  },
  transport: {
    record: "\uE7C8",
    pause: "\uE769",
  },
  replay: "\uE892",       /* Previous — Fluent has no ph-rewind twin */
  open: "\uE8DA",
  game: "\uE7FC",
};

function paletteRowGlyph(row) {
  const action = row && row.action;
  if (!action || !action.length) return "";
  const kind = action[0];
  const arg = action[1];
  switch (kind) {
    case "goto":
      return PALETTE_GLYPHS.goto[arg] || "";
    case "transport":
      return (PALETTE_GLYPHS.transport[arg] || "");
    case "replay":
      return PALETTE_GLYPHS.replay;
    case "open":
      return PALETTE_GLYPHS.open;
    case "game":
      return PALETTE_GLYPHS.game;
    default:
      return "";
  }
}

function paletteRowIconHtml(row) {
  const glyph = paletteRowGlyph(row);
  if (!glyph) {
    return `<span class="palette-row-icon palette-row-icon--empty" aria-hidden="true"></span>`;
  }
  return `<span class="palette-row-icon palette-glyph" aria-hidden="true">${glyph}</span>`;
}

function flattenPaletteGroups(groups) {
  const flat = [];
  for (const g of groups || []) {
    for (const row of g.rows || []) flat.push(row);
  }
  return flat;
}

async function paintPalette() {
  const list = $("palette-list");
  const foot = $("palette-foot");
  if (!list || !foot) return;
  const q = paletteState.query;
  let data = null;
  for (let attempt = 0; attempt < 3; attempt++) {
    try {
      if (!window.pywebview || !window.pywebview.api) throw new Error("bridge");
      data = await window.pywebview.api.palette_search(q);
      break;
    } catch (e) {
      if (attempt === 2) {
        /* Say WHAT failed. Swallowing the exception left a palette that opened,
           returned nothing, and passed every gate check - with no way to tell a
           missing bridge from a raising Api method. */
        const why = String((e && (e.message || e.name)) || e).slice(0, 140);
        list.innerHTML =
          `<div class="palette-empty">Couldn't reach the palette.<br>` +
          `<span class="palette-why">${why}</span></div>`;
        foot.innerHTML = `<span class="kbd">Esc</span> close`;
        console.error("palette_search failed", e);
        return;
      }
      await new Promise((r) => setTimeout(r, 120));
    }
  }
  paletteState.groups = data.groups || [];
  paletteState.flat = flattenPaletteGroups(paletteState.groups);
  paletteState.total = data.total || paletteState.flat.length;
  paletteState.index = Math.min(paletteState.index,
    Math.max(0, paletteState.flat.length - 1));

  if (!paletteState.flat.length) {
    const msg = q.trim()
      ? `Nothing matches "${esc(q.trim())}"<br><span style="color:var(--text-tertiary);font-size:var(--t-meta-size)">Try a game name, a clip date, or an action</span>`
      : "Nothing to suggest right now.";
    list.innerHTML = `<div class="palette-empty">${msg}</div>`;
    foot.innerHTML = `<span class="kbd">Esc</span> close`;
    return;
  }

  let html = "";
  let pos = 0;
  for (const g of paletteState.groups) {
    html += `<div class="palette-group">${esc(g.group)}</div>`;
    for (const row of g.rows || []) {
      const active = pos === paletteState.index;
      html += `<div class="palette-row ${active ? "is-active" : ""}" data-palette-idx="${pos}">
        ${paletteRowIconHtml(row)}
        <span class="palette-label">${boldLabel(row.label, row.spans)}</span>
        ${row.hint ? `<span class="palette-hint">${esc(row.hint)}</span>` : ""}
      </div>`;
      pos++;
    }
  }
  list.innerHTML = html;
  const shown = paletteState.flat.length;
  foot.innerHTML = `
    <span><span class="kbd">↑↓</span> navigate</span>
    <span><span class="kbd">↵</span> run</span>
    <span><span class="kbd">Esc</span> close</span>
    <span class="spacer"></span>
    <span>${shown} of ${paletteState.total} results</span>`;

  const activeRow = list.querySelector(".palette-row.is-active");
  if (activeRow) activeRow.scrollIntoView({ block: "nearest" });
}

function openPalette() {
  const backdrop = $("palette-backdrop");
  const input = $("palette-input");
  const kbd = $("palette-kbd");
  if (!backdrop || !input) return;
  paletteState = { open: true, query: "", index: 0, flat: [], total: 0, groups: [] };
  backdrop.hidden = false;
  backdrop.classList.remove("is-hidden");
  requestAnimationFrame(() => backdrop.classList.add("is-open"));
  if (kbd) kbd.textContent = paletteHotkeyLabel();
  input.value = "";
  paintPalette();
  setTimeout(() => input.focus(), 0);
}

function closePalette() {
  const backdrop = $("palette-backdrop");
  if (!backdrop || !paletteState.open) return;
  paletteState.open = false;
  backdrop.classList.remove("is-open");
  setTimeout(() => {
    backdrop.classList.add("is-hidden");
    backdrop.hidden = true;
  }, cssNum("--pane-change-ms", 260));
}

async function runPaletteRow(idx) {
  const row = paletteState.flat[idx];
  if (!row) return;
  closePalette();
  let r;
  try {
    r = await window.pywebview.api.palette_run(row.action);
  } catch (e) {
    fail("palette", e);
    return;
  }
  if (!r.ok) {
    fail("palette", r.error || "action failed");
    return;
  }
  // A chosen game opens on the full page, which can select it.
  if (r.goto) showPane(r.goto, !!r.select);
  if (r.select) pendingGameSelect = r.select;
  await load();
}

window.openPalette = openPalette;

function renderMacropad(d) {
  const m = d.macropad;
  $("macropad-title").textContent = m.title;
  $("macropad-body").textContent = m.body;
  $("macropad-foot").textContent = m.foot;
}

function showText(id, text) {
  const el = $(id);
  el.textContent = text || "";
  el.hidden = !text;
}

function renderRemote(d) {
  const r = d.remote;
  if (!r) return;
  const moon = r.moonlight || {}, ctrl = moon.control || {}, live = moon.state === "live";
  $("moon").dataset.state = moon.state || "unknown";
  $("moon-status").textContent = moon.label || "";
  const host = ctrl.host || (moon.host && (moon.host.name || moon.host.addr)) || "";
  $("moon-detail").textContent = live ? moon.detail || ""
    : moon.note || (!ctrl.installed ? "Moonlight isn't installed, and it's optional."
      : ctrl.host ? `Ready to connect to ${host}.`
        : host ? `Last used with ${host}. Choose a PC in settings to connect from here.`
          : "Choose a PC in settings to connect from here.");
  // Only what can be pressed right now.
  $("btn-moon-connect").hidden = $("btn-moon-connect").disabled = live || !ctrl.can_connect;
  $("btn-moon-disconnect").hidden = !(live || ctrl.client_running);
  $("btn-moon-open").hidden = !ctrl.installed;

  const tail = r.tailscale || {}, peers = tail.peers || [];
  $("tail-status").textContent = tail.state === "up" ? "" : [tail.label, tail.detail].filter(Boolean).join(". ");
  $("tail-status").title = tail.meta || "";
  setHtmlIfChanged($("tail-peers"), peers.filter((p) => p.online || p.active).map((p) => `
    <li><span>${esc(p.name || p.ip || "")}</span><span class="peer-ip">${esc(p.ip || "")}</span>
      <span class="peer-state">${p.active ? "In use" : ""}</span></li>`).join(""));
  const off = peers.filter((p) => !p.online && !p.active).map((p) => p.name || p.ip);
  showText("tail-offline", off.length ? `Offline: ${off.join(", ")}` : "");
  showText("remote-offload", r.offload && r.offload.enabled ? r.offload.text : "");
}

async function moonlightAction(kind) {
  const msg = $("moon-action-msg");
  const setMsg = (text, ok) => {
    if (!msg) return;
    if (!text) { msg.hidden = true; msg.textContent = ""; return; }
    msg.hidden = false;
    msg.textContent = text;
    msg.classList.toggle("is-ok", !!ok);
  };
  try {
    let r;
    if (kind === "connect") r = await window.pywebview.api.moonlight_connect();
    else if (kind === "disconnect") r = await window.pywebview.api.moonlight_disconnect();
    else r = await window.pywebview.api.moonlight_open();
    if (!r || !r.ok) {
      setMsg((r && r.error) || "Moonlight action failed", false);
    } else if (r.message) {
      setMsg(r.message, true);
    } else if (kind === "connect") {
      setMsg(`Connecting to ${r.host} · ${r.app}…`, true);
    } else if (kind === "disconnect") {
      setMsg("Disconnect requested.", true);
    } else {
      setMsg("Moonlight UI opened.", true);
    }
    await load();
  } catch (e) {
    setMsg(String(e), false);
  }
}

let buildInfo = {};
function applyVersion(info) {
  if (info) buildInfo = info;
}

/* Preferences land as a few variables on :root and two data attributes that
   pick the scene's palette and the layout. No second stylesheet. */
function applyAppearance(a) {
  if (!a) return;
  const root = document.documentElement;
  root.style.setProperty("--density", String((a.densities || {})[a.density] ?? 1));
  root.style.setProperty("--radius-scale", String((a.radii || {})[a.radius] ?? 1));
  applyScene(a);
}

/* Settings fields write on blur. The 1–5s snapshot poll used to rebuild
   #settings-fields from the last saved config while you were still typing,
   which wiped the caret and snapped values back mid-edit. Freeze the field
   DOM while focus (or an open listbox) is inside it; nav + footer still
   refresh so Sync now / Updates stay live. */
function settingsFieldsLocked() {
  if (currentPane !== "settings") return false;
  const host = $("settings-fields");
  if (!host) return false;
  const ae = document.activeElement;
  if (ae && host.contains(ae)) return true;
  if (listboxState.host && host.contains(listboxState.host)) return true;
  return false;
}

function renderSettings(d) {
  const s = d.settings;
  if (!s.groups.length) return;
  applyAppearance(s.appearance);
  const group = s.groups.find((g) => g.key === settingsGroup) || s.groups[0];
  settingsGroup = group.key;
  renderSettingsNav(d);
  $("settings-title").textContent = group.title;
  $("settings-blurb").textContent = splitHint(group.blurb)[0];
  $("settings-saved").textContent = s.saved_at ? `Saved at ${s.saved_at.slice(0, 5)}` : "";

  const host = $("settings-fields");
  if (!(settingsFieldsLocked() && host.dataset.group === settingsGroup && host.childElementCount)) {
    const fields = s.fields.filter((f) => f.group === settingsGroup);
    const main = fields.filter((f) => !f.advanced), more = fields.filter((f) => f.advanced);
    const html = main.map(fieldHtml).join("") + (more.length ? `
      <details class="advanced" data-advanced="settings" ${settingsAdvanced ? "open" : ""}>
        <summary class="no-drag">Advanced <span>${more.length} more</span></summary>${more.map(fieldHtml).join("")}</details>` : "");
    if (host._lastHtml !== html) {
      setHtmlIfChanged(host, html);
      host.querySelectorAll(".listbox").forEach(bindListboxValue);
    }
    host.dataset.group = settingsGroup;
  }

  const foot = $("settings-footer");
  if (settingsGroup === "obs") {
    foot.classList.remove("is-hidden");
    foot.classList.remove("settings-footer-stack");
    foot.innerHTML = `
      <span>${esc(s.obs_footer.text)}</span>
      <button class="pill ghost no-drag" id="btn-test-obs">Test again</button>`;
  } else if (settingsGroup === "offload") {
    const sync = s.sync_footer || { text: "", rows: [], can_sync: false };
    const rows = (sync.rows || []).map((r) =>
      `<div class="offload-stat-row"><span class="offload-stat-k">${esc(r.label)}</span>`
      + `<span class="offload-stat-v">${esc(r.value)}</span></div>`).join("");
    const actions = [];
    if (sync.can_sync) {
      actions.push(`<button class="pill primary no-drag" id="btn-sync-offload"${sync.busy ? " disabled" : ""}>Sync now</button>`);
    }
    foot.classList.remove("is-hidden");
    foot.classList.add("settings-footer-stack");
    foot.innerHTML = `
      <div class="offload-stat">
        <div class="offload-stat-head">${esc(sync.headline || sync.text || "")}</div>
        ${rows ? `<div class="offload-stat-rows">${rows}</div>` : ""}
      </div>
      <span class="settings-footer-actions">${actions.join("")}</span>`;
  } else if (settingsGroup === "gamesync" || settingsGroup === "remote") {
    const sync = s.sync_footer || { text: "" };
    foot.classList.remove("settings-footer-stack");
    if (settingsGroup === "remote") {
      foot.classList.remove("is-hidden");
      foot.innerHTML = `<span>Host and app are written on blur — then use Connect on Remote streaming.</span>`;
    } else {
      foot.classList.remove("is-hidden");
      const note = sync.gamesync_note || sync.text || "";
      foot.innerHTML = `<span>${esc(note)}</span>`
        + `<button class="pill primary no-drag" id="btn-upload-games" type="button">Upload new games</button>`;
    }
  } else if (settingsGroup === "updates") {
    const u = s.updates_footer || { text: "", kind: "source" };
    const actions = [];
    actions.push(`<button class="pill ghost no-drag" id="btn-check-update"${u.busy ? " disabled" : ""}>Check for updates</button>`);
    actions.push(`<button class="pill primary no-drag" id="btn-update-now"${(u.busy || !u.can_update) ? " disabled" : ""}>Update now</button>`);
    if (u.can_save) {
      actions.push(`<button class="pill ghost no-drag" id="btn-save-update"${u.busy ? " disabled" : ""}>Save this machine</button>`);
    }
    foot.classList.toggle("settings-footer-stack", Boolean(u.can_save));
    foot.classList.remove("is-hidden");
    const changes = (u.changes || []).filter(Boolean);
    const changeList = changes.length
      ? `<ul class="update-changes">${changes.map(c => `<li>${esc(c)}</li>`).join("")}</ul>`
      : "";
    foot.classList.toggle("settings-footer-stack", Boolean(u.can_save || changes.length));
    foot.innerHTML = `
      <span>${esc(u.text || "")}${changeList}</span>
      <span class="settings-footer-actions">${actions.join("")}</span>`;
  } else {
    foot.classList.add("is-hidden");
    foot.classList.remove("settings-footer-stack");
    foot.innerHTML = "";
  }

}

/* The groups, and the one thing worth knowing about each without opening it. */
const SETTINGS_ORDER = [
  ["appearance", "recording", "replay", "hotkey"],
  ["obs", "storage", "offload", "gamesync", "remote"],
  ["updates", "legacy"],
];

function settingsNote(key, d, value) {
  switch (key) {
    case "appearance": return value.appearance_scene === "galaxy" ? "Galaxy" : "Black hole";
    case "replay": return value.replay_enabled === "on" ? "On" : "Off";
    case "hotkey": return value.toggle_hotkey || "";
    case "obs": return d.obs.connected ? "Connected" : "Offline";
    case "storage": return ((d.forecast || {}).label || "").replace(/^(\d+ days?).*$/, "$1");
    case "offload": return value.nas_offload_root && !/^Offload off/.test((d.settings.sync_footer || {}).text || "") ? "On" : "Off";
    case "updates": return d.update_offer && d.update_offer.tag ? "Ready" : "";
    default: return "";
  }
}

function renderSettingsNav(d) {
  const s = d.settings, value = {};
  for (const f of s.fields) value[f.key] = f.value;
  const known = SETTINGS_ORDER.flat();
  const sets = SETTINGS_ORDER.map((keys) => keys.map((k) => s.groups.find((g) => g.key === k)).filter(Boolean));
  sets[2].push(...s.groups.filter((g) => !known.includes(g.key)));
  const item = (g) => `<button class="settings-nav-item no-drag" type="button" data-group="${esc(g.key)}"
      ${g.key === settingsGroup ? 'aria-current="true"' : ""}><span>${esc(g.title)}</span><em>${esc(settingsNote(g.key, d, value))}</em></button>`;
  setHtmlIfChanged($("settings-nav"), sets.map((set) => `<div>${set.map(item).join("")}</div>`).join("") + `
    <div>
      <button class="settings-nav-item no-drag" type="button" data-pane="activity">Activity log</button>
      <button class="settings-nav-item no-drag" type="button" data-pane="macropad">Macropad</button>
      <button class="settings-nav-item no-drag" type="button" id="btn-reveal-cfg" title="${esc(s.config_path || "")}">Show config file</button>
      <p class="build" title="${esc(buildInfo.detail || "")}">${esc(buildInfo.display || buildInfo.release || "")}</p>
    </div>`);
}

const SCENE_NAMES = { hole: "Black hole", galaxy: "Galaxy" };
const sentence = (t) => t.charAt(0).toUpperCase() + t.slice(1);

let settingsError = {};

function fieldHtml(f) {
  const about = { key: f.key, err: f.key === settingsError.key ? settingsError.text : "", label: f.label, hint: f.hint + (f.restart ? " Takes effect after a restart." : "") };
  if (f.kind === "bool") {
    return lineHtml({ ...about, control: switchHtml("data-toggle", f.key, f.value === "on", f.label) });
  }
  if (f.kind === "choice") {
    const attrs = `data-setting="${esc(f.key)}"`;
    if (f.key === "appearance_scene") {
      return `<div class="scene-pick" role="group" aria-label="Background" data-value="${esc(f.value)}" ${attrs}>
        ${f.choices.map((c) => `<button type="button" class="no-drag" data-seg="${esc(c)}" aria-pressed="${c === f.value}">
          <img src="scene-${esc(c)}.webp" alt=""><span>${esc(SCENE_NAMES[c] || sentence(c))}</span></button>`).join("")}</div>`;
    }
    const options = f.choices.map((c) => ({ value: c, label: sentence(c) }));
    return options.length > 4
      ? lineHtml({ ...about, control: listboxHtml({ className: "field-select", ariaLabel: f.label, options, value: f.value, setting: f.key }) })
      : lineHtml({ ...about, control: segHtml({ label: f.label, options, value: f.value, attrs }) });
  }
  const number = f.kind === "int" || f.kind === "optional_int";
  return lineHtml({ ...about, wide: f.kind === "path" || f.kind === "list",
    control: `<input class="field-input no-drag${number ? " is-number" : ""}" data-setting="${esc(f.key)}" aria-label="${esc(f.label)}"
      value="${esc(f.unit ? String(f.value).replace(/ s$/, "") : f.value)}"${f.kind === "secret" ? ' type="password"' : ""}>${f.unit ? `<span class="unit">${esc(f.unit)}</span>` : ""}` });
}

let loadPromise = null;
let updatePromptError = "";

function paintUpdatePrompt(d) {
  const el = $("update-prompt");
  if (!el) return;
  const offer = d && d.update_offer;
  if (!offer || !offer.tag) {
    updatePromptError = "";
    el.hidden = true;
    return;
  }
  if (el.dataset.tag && el.dataset.tag !== offer.tag) updatePromptError = "";
  el.dataset.tag = offer.tag;
  el.dataset.kind = offer.kind || "release";
  const title = $("update-prompt-title");
  const sub = $("update-prompt-sub");
  const go = $("update-prompt-go");
  if (title) title.textContent = offer.title || "Update available";
  if (sub) sub.textContent = updatePromptError || offer.detail || "";
  if (go && !go.disabled) go.textContent = "Update";
  el.hidden = false;
}

/* Single-flight snapshot fetch: concurrent callers share one in-flight
   promise instead of bouncing off a busy flag. A failed run surfaces via
   fail() and resolves with whatever the last good snapshot was, so fire-
   and-forget callers never need a catch. */
/* Pane-scoped renderers. Everything here lives inside exactly one pane body,
   so it only needs to run while that pane is on screen. The rest (connection
   badge, hero + preview, the storage forecast, the update prompt) is chrome
   or the always-shown hero and is painted on every snapshot - see load().
   Each pane that was skipped is remembered in `staleSections` and painted
   from `lastSnapshot` the moment showPane() reveals it, so switching never
   shows a stale or blank pane. */
const PANE_SECTIONS = {
  activity: [["activity", renderActivity]],
  clips: [
    ["ribbon", renderRibbon],
    ["clips", renderClips],
  ],
  games: [
    ["games", renderGames],
    ["profile", () => renderProfilePanel()],
  ],
  macropad: [["macropad", renderMacropad]],
  remote: [["remote", renderRemote]],
  settings: [["settings", renderSettings]],
};
const staleSections = new Set(Object.keys(PANE_SECTIONS));

function paintPane(name, d) {
  const list = PANE_SECTIONS[name];
  if (!list || !d) return;
  let ok = true;
  for (const [label, fn] of list) {
    try { fn(d); } catch (e) { ok = false; fail(label, e); }
  }
  if (ok) staleSections.delete(name);
}

function load() {
  if (loadPromise) return loadPromise;
  loadPromise = (async () => {
    try {
      const d = await window.pywebview.api.snapshot();
      lastSnapshot = d;
      try { renderConn(d); } catch (e) { fail("conn", e); }
      try { renderHero(d); } catch (e) { fail("hero", e); }
      try { await applyPreviewStill(d.hero); } catch (e) { fail("preview", e); }
      try { renderForecast(d); } catch (e) { fail("forecast", e); }
      try { feedLook(d); } catch (e) { fail("look", e); }
      // The visible pane repaints from this snapshot; every other pane is
      // marked stale and repaints when it is next shown.
      for (const name of Object.keys(PANE_SECTIONS)) {
        if (name === currentPane) paintPane(name, d);
        else staleSections.add(name);
      }
      // renderSettings also applies the appearance (global CSS vars and
      // the scene). That must follow the snapshot even when Settings is hidden.
      if (currentPane !== "settings") {
        try { applyAppearance(d.settings.appearance); } catch (e) { fail("settings", e); }
      }
      try { paintUpdatePrompt(d); } catch (e) { fail("update", e); }
      dataReady = true;
      return d;
    } catch (e) {
      // Leave the badge on "checking…" — a rejected snapshot is retried by
      // the poll. Stamping "data stuck" here made a boot blip look permanent,
      // and the next line used to wipe the real message fail() just wrote.
      fail("snapshot", e);
      return lastSnapshot;
    } finally {
      loadPromise = null;
    }
  })();
  return loadPromise;
}

/* --- 1l first run ------------------------------------------------------ */
/* "A four-step setup that gets someone from install to auto-recording in
   under a minute — with live connection feedback so there's no guesswork."
   The feedback is the part that matters: step 2 is the only step that can
   fail for a reason the reader cannot guess, so it says which of the three
   things went wrong rather than showing a socket error. */

const SETUP_STEPS = [
  {
    key: "welcome",
    nav: "Welcome",
    title: "Welcome to Nebula",
    body: "Nebula sits in your tray and watches for games. When one starts it tells "
        + "OBS to record, and when you stop playing it files the clip under that "
        + "game's name. Nothing to press. You don't need a NAS — clips stay on "
        + "this PC unless you later choose to copy them. This takes about a "
        + "minute, and you can change any of it later in Settings.",
    fields: [],
  },
  {
    key: "obs",
    nav: "Connect to OBS",
    title: "Connect to OBS",
    body: "Nebula drives OBS over its websocket. In OBS, open Tools → WebSocket Server "
        + "Settings and tick “Enable WebSocket server”, then confirm the details below. "
        + "Nebula can launch OBS for you afterwards.",
    fields: [
      { key: "obs_host", label: "Host", half: true },
      { key: "obs_port", label: "Port", half: true },
      { key: "obs_password", label: "Password", hint: "Blank unless you ticked authentication in OBS.", secret: true },
    ],
    test: "Test connection",
  },
  {
    key: "folder",
    nav: "Choose a recordings folder",
    title: "Where should clips go?",
    body: "Nebula creates one folder per game inside this one. Your Videos folder "
        + "is a fine default. A NAS is optional — leave Offload blank in Settings "
        + "if you don't have one.",
    fields: [{ key: "recording_root", label: "Recording root", browse: true }],
  },
  {
    key: "steam",
    nav: "Scan Steam & set a hotkey",
    title: "Find your games, pick a key",
    body: "Scanning Steam teaches Nebula which of your installed apps are games, so it "
        + "does not have to ask the first time you launch one. The hotkey toggles "
        + "watching on and off from anywhere, even mid-game.",
    fields: [{ key: "toggle_hotkey", label: "Toggle key", hint: "A key name, e.g. ctrl+alt+r or f12. Avoid a bare backtick — it can also swallow apostrophes." }],
    scan: "Scan Steam library",
  },
];

let setupState = { step: 0, values: {}, active: false, busy: false };

function setupFieldHtml(f, value) {
  const secret = f.secret ? ` type="password"` : "";
  const inner = `<div class="field" data-key="${esc(f.key)}">
      <div class="field-head">
        <span class="field-label">${esc(f.label)}</span>
        <span class="field-key">${esc(f.key)}</span>
      </div>
      <input class="field-input no-drag" data-setup="${esc(f.key)}" value="${esc(value || "")}"${secret}>
      ${f.hint ? `<div class="field-hint">${esc(f.hint)}</div>` : ""}
    </div>`;
  if (!f.browse) return inner;
  return `<div class="setup-row is-path">${inner}
    <button class="pill ghost no-drag" id="setup-browse" type="button">Browse…</button></div>`;
}

function renderSetup() {
  const step = SETUP_STEPS[setupState.step];
  $("setup-steps").innerHTML = SETUP_STEPS.map((s, i) => `
    <li class="setup-step ${i === setupState.step ? "is-current" : (i < setupState.step ? "is-done" : "")}">
      <span class="n">${i + 1}</span>${esc(s.nav)}
    </li>`).join("");
  $("setup-eyebrow").textContent = `Step ${setupState.step + 1} of ${SETUP_STEPS.length}`;
  $("setup-title").textContent = step.title;
  $("setup-body").textContent = step.body;

  const halves = step.fields.filter((f) => f.half);
  const rest = step.fields.filter((f) => !f.half);
  $("setup-fields").innerHTML =
    (halves.length
      ? `<div class="setup-row">${halves.map((f) => setupFieldHtml(f, setupState.values[f.key])).join("")}</div>`
      : "") +
    rest.map((f) => setupFieldHtml(f, setupState.values[f.key])).join("");

  const actions = $("setup-actions") || $("setup-next").parentElement;
  let extra = actions.querySelector("#setup-action");
  if (extra) extra.remove();
  const label = step.test || step.scan;
  if (label) {
    extra = document.createElement("button");
    extra.className = "pill ghost no-drag";
    extra.id = "setup-action";
    extra.type = "button";
    extra.textContent = label;
    actions.insertBefore(extra, $("setup-skip"));
  }

  $("setup-back").hidden = setupState.step === 0;
  $("setup-next").textContent =
    setupState.step === SETUP_STEPS.length - 1 ? "Finish" : "Continue";
  setSetupStatus(null);
}

function setSetupStatus(kind, text, detail) {
  const host = $("setup-status");
  if (!kind) {
    host.hidden = true;
    host.className = "setup-status";
    host.innerHTML = "";
    return;
  }
  host.hidden = false;
  host.className = "setup-status" + (kind === "ok" ? " is-ok" : kind === "bad" ? " is-bad" : "");
  host.innerHTML = `<i></i><b>${esc(text)}</b>` + (detail ? `<span>${esc(detail)}</span>` : "");
}

function readSetupFields() {
  document.querySelectorAll("[data-setup]").forEach((el) => {
    setupState.values[el.dataset.setup] = el.value;
  });
}

async function setupTestObs() {
  readSetupFields();
  setSetupStatus("busy", "Trying…");
  const r = await window.pywebview.api.setup_test_obs(
    setupState.values.obs_host, setupState.values.obs_port, setupState.values.obs_password);
  if (r.ok) setSetupStatus("ok", r.text, r.detail);
  else setSetupStatus("bad", "Not connected", r.error);
}

async function setupScanSteam() {
  setSetupStatus("busy", "Scanning your Steam libraries…");
  const r = await window.pywebview.api.setup_scan_steam();
  if (r.ok) {
    setSetupStatus("ok", `${r.games} game${r.games === 1 ? "" : "s"} known`,
                   r.games ? "Nebula will record these without asking." : "Nothing found — it will ask the first time you play.");
  } else {
    setSetupStatus("bad", "Scan failed", r.error);
  }
}

async function setupBrowse() {
  readSetupFields();
  const r = await window.pywebview.api.setup_choose_folder(setupState.values.recording_root || "");
  if (r && r.ok) {
    setupState.values.recording_root = r.path;
    renderSetup();
  }
}

async function finishSetup(skipped) {
  if (setupState.busy) return;
  setupState.busy = true;
  readSetupFields();
  const r = await window.pywebview.api.setup_finish(setupState.values, !!skipped);
  setupState.busy = false;
  if (!r.ok) {
    setSetupStatus("bad", "Couldn't save", (r.errors || []).join(" · "));
    return;
  }
  setupState.active = false;
  $("setup").hidden = true;
  await load();
  showPane("dashboard");
}

function startSetup(cfg) {
  setupState = { step: 0, values: Object.assign({}, cfg.setup.values), active: true, busy: false };
  $("setup").hidden = false;
  renderSetup();
}

function wireSetup() {
  $("setup").addEventListener("click", async (e) => {
    if (!setupState.active) return;
    if (e.target.closest("#setup-back")) {
      readSetupFields();
      setupState.step = Math.max(0, setupState.step - 1);
      renderSetup();
      return;
    }
    if (e.target.closest("#setup-next")) {
      readSetupFields();
      if (setupState.step === SETUP_STEPS.length - 1) {
        await finishSetup(false);
      } else {
        setupState.step += 1;
        renderSetup();
      }
      return;
    }
    if (e.target.closest("#setup-skip")) { await finishSetup(true); return; }
    if (e.target.closest("#setup-browse")) { await setupBrowse(); return; }
    if (e.target.closest("#setup-action")) {
      const step = SETUP_STEPS[setupState.step];
      if (step.test) await setupTestObs();
      else if (step.scan) await setupScanSteam();
    }
  });
}

/* --- perf HUD ---------------------------------------------------------- */

function startHud() {
  let frames = 0, last = performance.now(), prev = last;
  const times = [];

  function tick(now) {
    frames++;
    times.push(now - prev); prev = now;
    if (times.length > 240) times.shift();
    if (now - last >= 1000) {
      const fps = (frames * 1000) / (now - last);
      const sorted = [...times].sort((a, b) => a - b);
      const p50 = sorted[Math.floor(sorted.length / 2)] || 0;
      $("hud-fps").textContent = fps.toFixed(0);
      const p = $("hud-p50");
      p.textContent = p50.toFixed(1) + "ms";
      p.className = p50 > 20 ? "warn" : "";
      frames = 0; last = now;
    }
    requestAnimationFrame(tick);
  }
  // Opt-in only. A permanent rAF loop forces a composite every refresh even
  // when nothing on screen has changed, which is most of what was pinning the
  // integrated GPU. Enable with ?hud=1 when you actually want frame numbers.
  const hudOn = new URLSearchParams(location.search).get("hud") === "1";
  // ...and the *panel* is opt-in too, which it was not: ?hud=1 gated only the
  // frame counter, so the readout shipped visible in the packaged exe. It is
  // absolutely positioned bottom-right of the pane, so it sat on top of the
  // Settings "Test again" button, the last Clips row's actions and the Games
  // "right-click a row" hint. Developer instrumentation is not chrome.
  if (!hudOn) $("hud").classList.add("is-hidden");
  if (hudOn) {
    requestAnimationFrame(tick);
  } else {
    $("hud-fps").textContent = "off";
    $("hud-p50").textContent = "off";
  }

  document.addEventListener("visibilitychange", () => {
    // Frameless WebView2 can report document.hidden at boot even while the
    // Win32 window is on screen. Never sleep on that signal before first paint.
    if (!dataReady) return;
    setAwake(!document.hidden);
  });

  setInterval(async () => {
    if (!window.pywebview) return;
    // proc() walks the whole process tree for RSS and CPU. With the panel
    // hidden nothing consumes the answer, so don't pay for it.
    if (hudOn) {
      const p = await window.pywebview.api.proc();
      $("hud-rss").textContent = p.rss_mb.toFixed(0) + "MB";
      const c = $("hud-cpu");
      c.textContent = p.cpu_pct.toFixed(1) + "%";
      c.className = p.cpu_pct > 8 ? "warn" : "";
    }
    // This one stays unconditional: Python never pushes the sleep state, the
    // page polls for it. Gate this and the backdrop never goes to sleep.
    try {
      const a = await window.pywebview.api.page_awake();
      // Refuse sleep until the first snapshot has painted — otherwise a
      // false "asleep" at boot leaves checking… / reading sessions.jsonl…
      // on screen forever.
      if (!dataReady && !a.awake) return;
      setAwake(a.awake);
    } catch (_) { /* bridge not ready yet */ }
  }, 1000);
}

/* --- awake / asleep ----------------------------------------------------- */

/* Nebula is a tray app: it is hidden for almost all of its life, and it is
   hidden precisely when a game owns the GPU. Measured before this existed:
   76% of the integrated GPU whether the window was visible or minimised,
   because a compositor animation keeps compositing regardless of whether a
   human can see it. `document.hidden` never fired - a Win32 minimise of a
   frameless WebView2 does not background the document - so the Python host
   calls setAwake(false) on hide and setAwake(true) on show. */
function setAwake(on) {
  // First paint wins. Sleep is a GPU optimisation for the tray life; it must
  // never prevent the dashboard from leaving its HTML placeholders.
  if (!on && !dataReady) return;
  const wasAsleep = document.documentElement.classList.contains("asleep");
  document.documentElement.classList.toggle("asleep", !on);
  syncScene();
  const el = document.getElementById("hud-vis");
  if (el) el.textContent = on ? "visible" : "asleep";
  if (on && wasAsleep) {
    try { load(); } catch (_) { /* bridge not ready */ }
  }
}
window.setAwake = setAwake;

/* Quiet = play mode: window still on screen but a game owns focus. The host
   pushes this alongside setAwake from _apply_page_gpu. The scene holds its
   last frame, so nothing is drawn and restoring focus never jumps. */
function setQuiet(on) {
  document.documentElement.classList.toggle("quiet", !!on);
  syncScene();
}
window.setQuiet = setQuiet;

/* The host sets this for the duration of a window drag, so the compositor has
   nothing to do but move the window. */
function setMoving(on) {
  document.documentElement.classList.toggle("moving", !!on);
  syncScene();
}
window.setMoving = setMoving;

/* --- wiring ------------------------------------------------------------ */

function ready() {
  /* window.pywebview.api is an empty object the moment the bridge script
     runs, and the methods are attached a tick later. Resolving on the empty
     object calls config() / snapshot() before they exist; both reject, and
     the dashboard stays on the HTML placeholders. Wait until the functions
     are actually there. pywebviewready fires once that attach has happened,
     including when it fired before this script parsed. */
  return new Promise((resolve) => {
    let t = 0;
    const go = () => {
      const api = window.pywebview && window.pywebview.api;
      if (!api || typeof api.snapshot !== "function" || typeof api.config !== "function") {
        return false;
      }
      if (t) clearInterval(t);
      resolve();
      return true;
    };
    if (go()) return;
    window.addEventListener("pywebviewready", go, { once: true });
    t = setInterval(() => { go(); }, 50);
  });
}

function fail(where, err) {
  const msg = String((err && (err.message || err.name)) || err).slice(0, 90);
  console.error(where, err);
  // hud is hidden unless ?hud=1, so a stuck start says why on the page itself.
  const hint = $("hero-hint");
  if (hint && !dataReady) {
    hint.textContent = where + ": " + msg;
    hint.classList.remove("is-hidden");
  }
  const hud = $("hud");
  if (!hud) return;
  const row = document.createElement("div");
  row.className = "hud-row";
  row.style.display = "block";
  row.innerHTML = `<span>${where}</span> <b class="warn">${msg}</b>`;
  hud.appendChild(row);
}

/** Frameless main window: the host sizes it while an edge is held. */
function wireResizeEdges() {
  const root = $("resize-edges");
  if (!root || root.dataset.wired === "1") return;
  root.dataset.wired = "1";
  root.addEventListener("mousedown", (e) => {
    if (e.button !== 0) return;
    const grip = e.target.closest("[data-edge]");
    if (!grip) return;
    const edge = grip.dataset.edge;
    if (!edge) return;
    e.preventDefault();
    e.stopPropagation();
    if (!window.pywebview || !window.pywebview.api || !window.pywebview.api.begin_resize) {
      return;
    }
    try {
      window.pywebview.api.begin_resize(edge);
    } catch (err) {
      console.error("begin_resize", err);
    }
  });
}

const windowApi = () => window.pywebview && window.pywebview.api;
const isFull = () => document.documentElement.classList.contains("is-full");

async function toggleFull() {
  const api = windowApi();
  if (!api || !api.toggle_fullscreen) return;
  const r = await api.toggle_fullscreen();
  const full = !!(r && r.full);
  document.documentElement.classList.toggle("is-full", full);
  const b = $("btn-full"), name = full ? "Leave full screen" : "Full screen";
  b.textContent = full ? "\uE923" : "\uE922";
  b.title = name + " (F11)";
  b.setAttribute("aria-label", name);
  if (window.Look) Look.render();
}

function stepWindow(direction) {
  const api = windowApi();
  if (api && api.step_window && !isFull()) api.step_window(direction);
}

/* F11 fills the screen. Ctrl with +, -, 0 or the wheel sizes the window, in
   place of the browser's own zoom, which would only magnify the page. */
function wireWindowSize() {
  addEventListener("keydown", (e) => {
    if (e.key === "F11") {
      e.preventDefault();
      if (!e.repeat) toggleFull();
    } else if (e.ctrlKey && !e.altKey && "+=-_0".includes(e.key)) {
      e.preventDefault();
      stepWindow(e.key === "0" ? 0 : "+=".includes(e.key) ? 1 : -1);
    }
  }, true);
  let last = 0;
  addEventListener("wheel", (e) => {
    if (!e.ctrlKey) return;
    e.preventDefault();
    e.stopPropagation();
    if (performance.now() - last < 90) return;
    last = performance.now();
    stepWindow(e.deltaY < 0 ? 1 : -1);
  }, { passive: false, capture: true });
  const onBar = (e) => e.target.closest(".pywebview-drag-region") && !e.target.closest("button");
  addEventListener("dblclick", (e) => { if (onBar(e)) toggleFull(); });
  // Full screen has nowhere to be dragged to.
  addEventListener("mousedown", (e) => { if (isFull() && onBar(e)) e.stopPropagation(); }, true);
}

let bootWired = false;

async function ensureBoot() {
  if (bootCfg) return;
  const cfg = await window.pywebview.api.config();
  /* Paint steps must not keep this retrying. A throw here used to
     leave bootCfg unset, so the poll called ensureBoot again on every tick,
     including while the page was asleep. Once config() has answered, one attempt is enough. */
  try {
    applyAppearance(cfg.appearance);
    applyVersion(cfg.version);
    if (!bootWired) {
      bootWired = true;
      wireSetup();
      wireResizeEdges();
      wireWindowSize();
      if (cfg.setup && cfg.setup.needed) startSetup(cfg);
    }
  } catch (e) { fail("boot", e); }
  bootCfg = cfg;
}

(async function init() {
  // Before the bridge answers: a scene that cannot start must not take the
  // snapshot poll down with it.
  try { startSession(); } catch (e) { fail("scene", e); }
  await ready();
  try {
    await ensureBoot();
  } catch (e) { fail("boot", e); }
  try { startHud(); } catch (e) { fail("hud", e); }
  try {
    const bootAsleep = document.documentElement.classList.contains("asleep");
    // Boot never awaits load(): the poll loop below keeps retrying until the
    // first snapshot lands (even asleep, while !dataReady), so a hidden or
    // sleeping start must not force a paint before the window is shown.
    if (!bootAsleep) load();
    let bootPane = "dashboard";
    try {
      const r = await window.pywebview.api.consume_goto_pane();
      if (r && r.pane) bootPane = r.pane;
      if (r && r.group) settingsGroup = r.group;
    } catch (_) { /* bridge not ready */ }
    try { showPane(bootPane); } catch (e) { fail("data", e); }
    let pollMs = 2000;
    const pollLoop = async () => {
      const asleep = document.documentElement.classList.contains("asleep");
      // Keep retrying until the first snapshot lands, even if something
      // flipped .asleep during boot.
      if (!bootCfg) {
        try { await ensureBoot(); } catch (e) { fail("boot", e); }
      }
      if (!asleep || !dataReady) {
        try { await load(); } catch (_) { /* fail() already surfaced */ }
      }
      const live = lastSnapshot && lastSnapshot.hero &&
        (lastSnapshot.hero.state === "recording" || lastSnapshot.hero.state === "paused");
      const onClips = currentPane === "clips";
      const looking = lastSnapshot && lastSnapshot.hero && lastSnapshot.hero.connecting;
      const disc = lastSnapshot && lastSnapshot.hero &&
        lastSnapshot.hero.state === "disconnected";
      if (!dataReady) pollMs = 2000;
      else pollMs = asleep ? 8000 : (live || looking || disc || obsView.live ? 1000 : (onClips ? 3000 : 5000));
      setTimeout(pollLoop, pollMs);
    };
    setTimeout(pollLoop, 400);
    /* Dev shoot-loop: write a pane name to shots/goto_pane.txt (repo root)
       and this polls it, or pass it at boot before the window opens. */
    setInterval(async () => {
      if (document.documentElement.classList.contains("asleep")) return;
      try {
        const r = await window.pywebview.api.consume_goto_pane();
        if (r && r.pane) {
          if (r.group) settingsGroup = r.group;
          showPane(r.pane);
        }
      } catch (_) { /* bridge not ready */ }
    }, 400);
    const bootQ = new URLSearchParams(location.search);
    if (bootQ.get("palette") === "1") openPalette();
    if (bootQ.get("listbox") === "1") {
      showPane("clips", true);
      setTimeout(() => {
        const lb = $("clip-sort");
        if (lb) openListbox(lb);
      }, 900);
    }
    /* ?settings=<group> — the Settings pane opens on "obs", which has no
       boolean fields, so the toggle row could not be photographed at all.
       Same shape as the switches above. e.g. ?settings=replay */
    if (bootQ.get("settings")) {
      settingsGroup = bootQ.get("settings");
      showPane("settings", true);
      if (lastSnapshot) renderSettings(lastSnapshot);
    }
    if (bootQ.get("game")) {
      const gname = bootQ.get("game");
      showPane("games", true);
      const g = (lastSnapshot && lastSnapshot.games && lastSnapshot.games.games) || [];
      const row = g.find((x) => x.name === gname);
      if (row && row.exes && row.exes[0]) await selectGame(row.exes[0], row.name);
    }
  } catch (e) { fail("data", e); }
})();

async function commitSetting(key, raw) {
  const r = await window.pywebview.api.set_setting(key, raw);
  settingsError = r.ok ? {} : { key, text: `Not saved: ${r.error || "Nebula didn't accept that"}` };
  if (!r.ok) {
    fail("settings", r.error || "reject");
    // The markup may match the last paint while the box holds the bad value.
    $("settings-fields")._lastHtml = null;
    await load();
    return;
  }
  if (r.saved_at && lastSnapshot) {
    lastSnapshot.settings.saved_at = r.saved_at;
    // Show it at once. A field you have moved on to keeps its cursor.
    const field = lastSnapshot.settings.fields.find((f) => f.key === key);
    if (field && (field.kind === "choice" || field.kind === "bool")) field.value = raw;
    if (r.appearance) lastSnapshot.settings.appearance = r.appearance;
    if (currentPane === "settings") renderSettings(lastSnapshot);
  }
}

document.addEventListener("keydown", (e) => {
  if (e.key !== "Enter" && e.key !== " ") return;
  const row = e.target.closest && e.target.closest(".clip-row");
  if (!row || e.target.closest(".row-act")) return;
  e.preventDefault();
  openClip(row.dataset.rel || row.dataset.path);
});

document.addEventListener("click", async (e) => {
  if (e.target.closest("#update-prompt-dismiss")) {
    const el = $("update-prompt");
    const tag = el ? el.dataset.tag : "";
    el.hidden = true;
    if (lastSnapshot) lastSnapshot.update_offer = null;
    try { await window.pywebview.api.dismiss_update(tag); } catch (_) { /* keep it hidden */ }
    return;
  }
  if (e.target.closest("#update-prompt-go")) {
    const el = $("update-prompt");
    const go = $("update-prompt-go");
    const sub = $("update-prompt-sub");
    updatePromptError = "";
    if (go) { go.disabled = true; go.textContent = "Updating…"; }
    const failUpdate = (message) => {
      updatePromptError = message;
      if (sub) sub.textContent = updatePromptError;
      if (go) { go.disabled = false; go.textContent = "Update"; }
    };
    try {
      const r = await window.pywebview.api.update_now();
      if (!r || !r.ok) {
        failUpdate((r && (r.message || r.error)) || "Couldn't install the update.");
      } else if (!r.relaunching) {
        if (sub) sub.textContent = r.message || "Up to date.";
        if (go) { go.disabled = false; go.textContent = "Update"; }
      }
    } catch (err) {
      failUpdate(String(err && err.message || err));
    }
    return;
  }

  const lbOpt = e.target.closest(".listbox-option");
  if (lbOpt && listboxState.host) {
    selectListboxOption(lbOpt.dataset.listboxValue);
    return;
  }

  const lbTrigger = e.target.closest(".listbox-trigger");
  if (lbTrigger) {
    const host = lbTrigger.closest(".listbox");
    if (listboxState.host === host) closeListboxPanel(false);
    else openListbox(host);
    return;
  }

  if (listboxState.host &&
      !e.target.closest(".listbox") &&
      !e.target.closest("#listbox-panel")) {
    closeListboxPanel(false);
  }

  if (e.target.closest("#btn-palette")) {
    openPalette();
    return;
  }

  const paletteRow = e.target.closest(".palette-row");
  if (paletteRow && paletteState.open) {
    const idx = parseInt(paletteRow.dataset.paletteIdx, 10);
    if (Number.isFinite(idx)) await runPaletteRow(idx);
    return;
  }

  if (e.target.closest("#palette-backdrop") === $("palette-backdrop") &&
      !e.target.closest("#palette")) {
    closePalette();
    return;
  }

  const seg = e.target.closest("[data-seg]");
  if (seg) {
    const host = seg.parentElement;
    if (host.dataset.value === seg.dataset.seg) return;
    host.dataset.value = host.value = seg.dataset.seg;
    for (const b of host.children) b.setAttribute("aria-pressed", String(b === seg));
    host.dispatchEvent(new Event("change", { bubbles: true }));
    return;
  }

  const more = e.target.closest("[data-more]");
  if (more) {
    more.nextElementSibling.hidden = false;
    more.remove();
    return;
  }

  const gamesTab = e.target.closest("[data-games-tab]");
  if (gamesTab) {
    gamesState.tab = gamesTab.dataset.gamesTab;
    $("games-list").scrollTop = 0;
    renderGames(lastSnapshot);
    return;
  }

  if (e.target.closest("[data-promote-btn]")) {
    await promoteApp(e.target.closest("[data-promote]"));
    return;
  }

  if (e.target.closest("#btn-moon-setup")) {
    settingsGroup = "remote";
    showPane("settings", true);
    if (lastSnapshot) renderSettings(lastSnapshot);
    return;
  }

  const gameRow = e.target.closest(".grow-row[data-basename]");
  if (gameRow) {
    await selectGame(gameRow.dataset.basename, gameRow.dataset.game);
    return;
  }

  const page = e.target.closest("button[data-pane]");
  if (page) {
    showPane(page.dataset.pane);
    return;
  }

  if (e.target.closest("#btn-view")) {
    toggleObsView();
    return;
  }

  if (e.target.closest("#btn-moon-connect")) {
    return moonlightAction("connect");
  }
  if (e.target.closest("#btn-moon-disconnect")) {
    return moonlightAction("disconnect");
  }
  if (e.target.closest("#btn-moon-open")) {
    return moonlightAction("open");
  }
  if (e.target.closest("#btn-close")) return window.pywebview.api.close();
  if (e.target.closest("#btn-full")) return toggleFull();
  if (e.target.closest("#btn-min")) return window.pywebview.api.minimise();
  if (e.target.closest("#btn-refresh")) return load();
  if (e.target.closest("#btn-refresh-clips")) {
    await window.pywebview.api.refresh_clips();
    await load();
    return;
  }
  if (e.target.closest("#btn-reveal-root")) {
    return window.pywebview.api.open_recording_root();
  }

  const openBtn = e.target.closest("[data-open]");
  if (openBtn) {
    return openClip(openBtn.dataset.open, openBtn);
  }

  const cancelFetch = e.target.closest("[data-cancel-fetch]");
  if (cancelFetch) {
    return cancelClipFetch(cancelFetch.dataset.cancelFetch);
  }

  const clipRow = e.target.closest(".clip-row");
  if (clipRow && !e.target.closest(".row-act")) {
    return openClip(clipRow.dataset.rel || clipRow.dataset.path);
  }

  const reveal = e.target.closest("[data-reveal]");
  if (reveal) {
    const res = await window.pywebview.api.reveal_clip(reveal.dataset.reveal);
    if (res && res.ok === false && res.error) alert(res.error);
    return;
  }

  const delBtn = e.target.closest("[data-delete]");
  if (delBtn) {
    const path = delBtn.dataset.delete;
    let check = await window.pywebview.api.delete_clip(path, false, false);
    if (check.refused) {
      alert(check.message || "Can't delete yet");
      return;
    }
    if (check.need_confirm) {
      const indexOnly = check.policy === "index_only";
      const msg = indexOnly
        ? (check.message || `Remove ${check.rel} from Nebula's list?\n\nThe NAS file will not be deleted.`)
        : (check.message || `Delete local copy of ${check.rel}?\n\n${check.size_label} · the NAS copy (if any) is left alone.`);
      if (!confirm(msg)) return;
      check = await window.pywebview.api.delete_clip(path, true, indexOnly);
    }
    if (!check.ok) {
      if (check.refused) alert(check.message || "Can't delete yet");
      else if (check.error && check.error !== "clip not found") alert(check.error || "Delete failed");
      return;
    }
    await load();
    return;
  }
  if (e.target.closest("#btn-rescan")) {
    await window.pywebview.api.rescan_steam();
    return;
  }
  if (e.target.closest("#btn-bench")) {
    const b = e.target.closest("#btn-bench");
    b.textContent = "measuring…";
    const r = await window.pywebview.api.bench(10);
    b.textContent = `cpu ${r.cpu_pct.toFixed(1)}% · rss ${r.rss_mb.toFixed(0)}MB`;
    setTimeout(() => (b.textContent = "Run 10s bench"), 6000);
    return;
  }

  if (e.target.closest("#btn-copy-log")) {
    await window.pywebview.api.copy_log();
    return;
  }
  if (e.target.closest("#btn-log-filter")) {
    const tags = (lastSnapshot && lastSnapshot.activity.tags) || ["All"];
    const cur = (lastSnapshot && lastSnapshot.activity.filter) || "All";
    const i = tags.indexOf(cur);
    const next = tags[(i + 1) % tags.length];
    await window.pywebview.api.set_log_filter(next);
    await load();
    return;
  }

  const heroAct = e.target.closest("[data-hero-action]");
  if (heroAct) {
    const label = heroAct.dataset.heroAction;
    if (label === "Connection settings") {
      settingsGroup = "obs";
      showPane("settings", true);
      if (lastSnapshot) renderSettings(lastSnapshot);
      return;
    }
    await window.pywebview.api.hero_action(label);
    await load();
    return;
  }

  const classify = e.target.closest("[data-classify]");
  if (classify) {
    const card = classify.closest("#pending-core") || $("pending-core");
    const nameInput = card && card.querySelector("[data-pending-name]");
    const displayName = nameInput ? nameInput.value.trim() : "";
    await window.pywebview.api.classify_pending(
      classify.dataset.key, classify.dataset.classify === "1",
      classify.dataset.classify === "1" ? displayName : null);
    await load();
    return;
  }

  if (e.target.closest("[data-rename-game]")) {
    await saveGameDisplayName();
    return;
  }

  const nav = e.target.closest(".settings-nav-item[data-group]");
  if (nav) {
    settingsGroup = nav.dataset.group;
    document.querySelector(".settings-main").scrollTop = 0;
    if (lastSnapshot) renderSettings(lastSnapshot);
    return;
  }

  if (e.target.closest("#btn-reveal-cfg")) {
    return window.pywebview.api.reveal_config();
  }
  if (e.target.closest("#btn-test-obs")) {
    /* Real handshake lands in step 2. Refresh the honest footer for now. */
    await load();
    return;
  }

  if (e.target.closest("#btn-sync-offload")) {
    const btn = e.target.closest("#btn-sync-offload");
    if (btn) btn.disabled = true;
    try {
      const r = await window.pywebview.api.sync_offload_now();
      if (lastSnapshot && r && r.sync_footer) {
        lastSnapshot.settings.sync_footer = r.sync_footer;
        renderSettings(lastSnapshot);
      } else {
        await load();
      }
    } finally {
      if (btn) btn.disabled = false;
    }
    return;
  }

  if (e.target.closest("#btn-upload-games")) {
    const btn = e.target.closest("#btn-upload-games");
    const span = btn && btn.parentElement && btn.parentElement.querySelector("span");
    if (btn) { btn.disabled = true; btn.textContent = "Uploading…"; }
    try {
      const r = await window.pywebview.api.upload_shared_games();
      if (span && r && r.message) span.textContent = r.message;
    } catch (err) {
      if (span) span.textContent = String((err && err.message) || err);
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = "Upload new games"; }
    }
    return;
  }
  if (e.target.closest("#btn-check-update")) {
    const btn = e.target.closest("#btn-check-update");
    if (btn) btn.disabled = true;
    try {
      const r = await window.pywebview.api.check_for_update();
      if (lastSnapshot && r && r.updates_footer) {
        lastSnapshot.settings.updates_footer = r.updates_footer;
        renderSettings(lastSnapshot);
      } else {
        await load();
      }
    } finally {
      if (btn) btn.disabled = false;
    }
    return;
  }
  if (e.target.closest("#btn-update-now")) {
    const btn = e.target.closest("#btn-update-now");
    if (btn) { btn.disabled = true; btn.textContent = "Updating…"; }
    let r = null;
    try {
      r = await window.pywebview.api.update_now();
      if (lastSnapshot && r && r.updates_footer) {
        lastSnapshot.settings.updates_footer = r.updates_footer;
        renderSettings(lastSnapshot);
      }
    } catch (_) {
      /* bridge gone mid-restart is fine */
    } finally {
      if (btn && !(r && r.relaunching)) { btn.disabled = false; btn.textContent = "Update now"; }
    }
    return;
  }
  if (e.target.closest("#btn-apply-update")) {
    const btn = e.target.closest("#btn-apply-update");
    if (btn) btn.disabled = true;
    try {
      const r = await window.pywebview.api.apply_update();
      if (lastSnapshot && r && r.updates_footer) {
        lastSnapshot.settings.updates_footer = r.updates_footer;
        renderSettings(lastSnapshot);
      }
      if (r && !r.ok && r.message) {
        /* stay on the pane with the error text in the footer */
      }
    } catch (_) {
      /* footer may be stale; button still re-enables in finally */
    } finally {
      if (btn) btn.disabled = false;
    }
    return;
  }
  if (e.target.closest("#btn-load-update") || e.target.closest("#btn-pull-update")) {
    const btn = e.target.closest("#btn-load-update") || e.target.closest("#btn-pull-update");
    if (btn) btn.disabled = true;
    try {
      const r = await window.pywebview.api.load_source_update();
      if (lastSnapshot && r && r.updates_footer) {
        lastSnapshot.settings.updates_footer = r.updates_footer;
        renderSettings(lastSnapshot);
      } else {
        await load();
      }
    } finally {
      if (btn) btn.disabled = false;
    }
    return;
  }
  if (e.target.closest("#btn-save-update")) {
    const btn = e.target.closest("#btn-save-update");
    if (btn) btn.disabled = true;
    try {
      const r = await window.pywebview.api.save_source_update();
      if (lastSnapshot && r && r.updates_footer) {
        lastSnapshot.settings.updates_footer = r.updates_footer;
        renderSettings(lastSnapshot);
      } else {
        await load();
      }
    } finally {
      if (btn) btn.disabled = false;
    }
    return;
  }
  if (e.target.closest("#btn-restart-update")) {
    const btn = e.target.closest("#btn-restart-update");
    if (btn) {
      btn.disabled = true;
      btn.textContent = "Restarting…";
    }
    try {
      await window.pywebview.api.restart_source_update();
    } catch (_) { /* bridge gone mid-quit is fine */ }
    return;
  }
  if (e.target.closest("#btn-open-release")) {
    await window.pywebview.api.open_releases_page();
    return;
  }

  const sw = e.target.closest("[data-toggle]");
  if (sw) {
    const on = !sw.classList.contains("is-on");
    sw.classList.toggle("is-on", on);
    await commitSetting(sw.dataset.toggle, on ? "on" : "off");
    return;
  }

  const psw = e.target.closest("[data-profile-toggle]");
  if (psw) {
    psw.classList.toggle("is-on");
    await commitProfile(psw.dataset.profileToggle);
    return;
  }
});

document.addEventListener("contextmenu", async (e) => {
  const row = e.target.closest("[data-promote]");
  if (!row) return;
  e.preventDefault();
  await promoteApp(row);
});

/* Which folds are open, so a repaint does not close them. */
document.addEventListener("toggle", (e) => {
  const kind = e.target.dataset && e.target.dataset.advanced;
  if (kind === "game") profileState.open = e.target.open;
  if (kind === "settings") settingsAdvanced = e.target.open;
}, true);

async function promoteApp(row) {
  const basename = row.dataset.promote || "";
  const suggested = basename.replace(/\.exe$/i, "");
  let name = suggested;
  try {
    const typed = window.prompt("Folder / display name for this game:", suggested);
    if (typed === null) return;
    name = (typed || "").trim() || suggested;
  } catch (_) {
    /* prompt unavailable — fall back to stem */
  }
  await window.pywebview.api.promote_non_game(basename, name);
  await load();
}

document.addEventListener("focusout", async (e) => {
  const pinput = e.target.closest("[data-profile]");
  if (pinput && pinput.matches("input")) {
    await commitProfile(pinput.dataset.profile);
    return;
  }
  const input = e.target.closest("[data-setting]");
  if (!input || !input.matches("input")) return;
  await commitSetting(input.dataset.setting, input.value);
});

document.addEventListener("input", (e) => {
  if (e.target.id === "palette-input") {
    paletteState.query = e.target.value;
    paletteState.index = 0;
    paintPalette();
    return;
  }
  if (e.target.id === "game-search") {
    gamesState.query = e.target.value;
    if (lastSnapshot) renderGames(lastSnapshot);
    return;
  }
  if (e.target.matches("[data-game-name]")) {
    e.target.nextElementSibling.hidden = e.target.value.trim() === profileState.name;
    return;
  }
  if (e.target.id === "clip-search") {
    clipState.query = e.target.value;
    if (lastSnapshot) renderClips(lastSnapshot);
    return;
  }
});

document.addEventListener("change", async (e) => {
  const lb = e.target.closest(".listbox, .seg, .scene-pick");
  if (!lb) return;
  if (lb.id === "clip-game") {
    clipState.game = lb.value;
    if (lastSnapshot) renderClips(lastSnapshot);
    return;
  }
  if (lb.id === "clip-sort") {
    clipState.sort = lb.value;
    if (lastSnapshot) renderClips(lastSnapshot);
    return;
  }
  if (lb.dataset.profile) {
    await commitProfile(lb.dataset.profile);
    return;
  }
  if (lb.dataset.capture) {
    const basename = lb.dataset.capture;
    const r = await window.pywebview.api.set_game_capture(basename, lb.value);
    if (r && r.games && lastSnapshot) {
      lastSnapshot.games = r.games;
      renderGames(lastSnapshot);
    } else if (r && !r.ok) {
      fail("games", r.error || "Couldn't save that");
    }
    return;
  }
  if (lb.dataset.setting) {
    await commitSetting(lb.dataset.setting, lb.value);
  }
});

document.addEventListener("keydown", async (e) => {
  if (listboxState.host) {
    if (e.key === "Escape") {
      e.preventDefault();
      closeListboxPanel(true);
      return;
    }
    if (e.key === "ArrowDown") {
      e.preventDefault();
      if (listboxState.options.length) {
        listboxState.index = (listboxState.index + 1) % listboxState.options.length;
        paintListboxPanel();
      }
      return;
    }
    if (e.key === "ArrowUp") {
      e.preventDefault();
      if (listboxState.options.length) {
        listboxState.index = (listboxState.index - 1 + listboxState.options.length) %
          listboxState.options.length;
        paintListboxPanel();
      }
      return;
    }
    if (e.key === "Enter") {
      e.preventDefault();
      const opt = listboxState.options[listboxState.index];
      if (opt) selectListboxOption(opt.value);
      return;
    }
    return;
  }

  const lbTrigger = e.target.closest(".listbox-trigger");
  if (lbTrigger && (e.key === "ArrowDown" || e.key === "ArrowUp" || e.key === " " || e.key === "Enter")) {
    e.preventDefault();
    const host = lbTrigger.closest(".listbox");
    openListbox(host);
    if (e.key === "ArrowUp" && listboxState.options.length) {
      listboxState.index = (listboxState.index - 1 + listboxState.options.length) %
        listboxState.options.length;
      paintListboxPanel();
    }
    return;
  }

  if (paletteState.open) {
    if (e.key === "Escape") {
      e.preventDefault();
      closePalette();
      return;
    }
    if (e.key === "ArrowDown") {
      e.preventDefault();
      if (paletteState.flat.length) {
        paletteState.index = (paletteState.index + 1) % paletteState.flat.length;
        paintPalette();
      }
      return;
    }
    if (e.key === "ArrowUp") {
      e.preventDefault();
      if (paletteState.flat.length) {
        paletteState.index = (paletteState.index - 1 + paletteState.flat.length) % paletteState.flat.length;
        paintPalette();
      }
      return;
    }
    if (e.key === "Enter") {
      e.preventDefault();
      await runPaletteRow(paletteState.index);
      return;
    }
    return;
  }

  if (paletteHotkeyMatch(e)) {
    e.preventDefault();
    openPalette();
    return;
  }

  if (e.key === "Escape" && isFull() && !lookShown() && !e.target.matches("input, textarea")) {
    toggleFull();
    return;
  }

  if (e.key !== "Enter") return;
  const input = e.target.closest("input[data-setting]");
  if (!input) return;
  input.blur();
});
