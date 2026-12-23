/* The Session page, and everything that tells the scene what to do.
 *
 * The scene fills the window and the page adds one cluster of text to it, so
 * this file is small: bind the hero, open the OBS view, put the orbit menu
 * where the hole is, and decide how hard the scene may work. */
"use strict";

const reducedMotion = matchMedia("(prefers-reduced-motion: reduce)");
let sceneMotion = "full";
let heroClock = "";

function startSession() {
  paintIcons(document);
  NebScene.mount($("scene"));
  if (window.Look) Look.mount();
  const fit = () => {
    document.documentElement.style.setProperty("--ui-k", uiScale().toFixed(4));
    placeOnScene();
  };
  fit();
  addEventListener("resize", fit);
  reducedMotion.addEventListener("change", syncScene);
  syncScene();
}

/* How much bigger than designed the window is. 1 near the usual size, so its
   text stays exactly as drawn. */
function uiScale() {
  const k = Math.min(innerWidth / 1280, innerHeight / 808);
  return Math.abs(k - 1) < 0.02 ? 1 : k;
}

/* The hole's position, for CSS. The orbit menu and the OBS view are placed from
   these, so they stay on the hole at any window size. */
function placeOnScene() {
  const at = NebScene.place(), style = document.documentElement.style, k = uiScale();
  style.setProperty("--hole-x", (at.x / k).toFixed(1) + "px");
  style.setProperty("--hole-y", (at.y / k).toFixed(1) + "px");
  style.setProperty("--hole-r", (at.r / k).toFixed(1) + "px");
}

/* One place decides the frame rate. Hidden: nothing, and the memory goes back.
   Behind a game or being dragged: hold the last frame. Behind another page:
   half rate, because it is mostly veiled. */
function syncScene() {
  const root = document.documentElement.classList;
  let mode = sceneMotion;
  if (root.contains("asleep")) mode = "off";
  else if (root.contains("quiet") || root.contains("moving") || reducedMotion.matches) mode = "still";
  else if (mode === "full" && currentPane !== "dashboard") mode = "slow";
  NebScene.setMode(mode);
  // A look places the scene itself; the older pages only need it out of the way.
  if (!lookShown()) {
    NebScene.setTint(null);
    NebScene.setPose("page");
  }
  placeOnScene();
  syncObsView();
}

function applyScene(a) {
  const root = document.documentElement;
  const scene = a.scene === "galaxy" ? "galaxy" : "hole";
  const layout = ["stones", "orbit"].includes(a.layout) ? a.layout : "picture";
  sceneMotion = { subtle: "slow", off: "still" }[a.motion] || "full";
  if (root.dataset.scene !== scene || root.dataset.layout !== layout) {
    root.dataset.scene = scene;
    root.dataset.layout = layout;
    heroClock = "";
  }
  NebScene.setKind(scene);
  if (window.Look) Look.applyStyle(layout);
  placeOnScene();
  syncScene();
}

/* The five pages are drawn by a look. "Classic" is the plain page behind each
   one, with search, renaming and every setting. */
const LOOK_PAGES = { dashboard: "session", clips: "clips", games: "games", remote: "remote", settings: "settings" };
let classicPage = false;

function lookShown() {
  return !!window.Look && !classicPage && currentPane in LOOK_PAGES;
}

function paneShown() {
  const shown = lookShown();
  document.documentElement.classList.toggle("has-look", shown);
  if (window.Look) {
    Look.visible(shown);
    if (shown) Look.showPage(LOOK_PAGES[currentPane]);
  }
  syncScene();
}

/* Feed the look: the snapshot, then clip rows and pictures only when they changed. */
let lookClips = "", lookArt = "";
const artHeld = {}, artMap = {};
/* A picture is used in several places; a short link to one copy keeps the page light. */
function blobUrl(dataUrl) {
  const [head, body] = dataUrl.split(","), raw = atob(body);
  const bytes = Uint8Array.from(raw, (c) => c.charCodeAt(0));
  return URL.createObjectURL(new Blob([bytes], { type: head.slice(5, head.indexOf(";")) }));
}
function feedLook(d) {
  if (!window.Look) return;
  const panel = d.clips_panel || {}, rev = panel.revision + ":" + panel.thumbs_revision;
  if (rev !== lookClips && !clipsRowsPending) {
    lookClips = rev;
    loadClipRows(() => Look.setRows(fullClipsPanel));
  }
  // New pictures, a new game or a new clip: any of them can mean art to fetch.
  const g = d.games || {}, art = [g.art_rev || 0, (g.games || []).length, rev].join();
  if (art !== lookArt && typeof window.pywebview.api.game_art === "function") {
    lookArt = art;
    window.pywebview.api.game_art(artHeld)
      .then((fresh) => {
        for (const [name, art] of Object.entries(fresh)) {
          artHeld[name] = art.version;
          if (artMap[name]) URL.revokeObjectURL(artMap[name].url);
          art.url = blobUrl(art.url);
        }
        LookData.setArt(Object.assign(artMap, fresh));
        Look.update(lastSnapshot);
      })
      .catch((e) => fail("art", e));
  }
  Look.update(d);
}

/* --- the cluster ------------------------------------------------------- */

const elapsedSeconds = (hms) => (hms || "").split(":").reduce((t, n) => t * 60 + (parseInt(n, 10) || 0), 0);

function renderHero(d) {
  const h = d.hero;
  const recording = h.state === "recording" || h.state === "paused";
  $("hero").dataset.state = h.state === "disconnected" && h.connecting ? "connecting" : h.state;
  document.documentElement.toggleAttribute("data-rec", recording);
  NebScene.setRecording(recording, elapsedSeconds(h.elapsed));

  // The state and the size share a line, and neither repeats the title.
  const size = (h.show_readouts && h.size) || "";
  const state = h.eyebrow.startsWith(h.title) ? h.eyebrow.slice(h.title.length).replace(/^, ?/, "") : h.eyebrow;
  const line = [state, size].filter(Boolean).join(", ");
  $("hero-eyebrow").textContent = line.charAt(0).toUpperCase() + line.slice(1);
  $("hero-title").textContent = h.title;
  $("hero-source").textContent = h.source || "";
  $("hero-hint").textContent = h.hint || "";
  $("hero-hint").classList.toggle("is-hidden", !h.hint);

  const showClock = !!(h.show_readouts && h.elapsed);
  $("hero-readouts").classList.toggle("is-hidden", !showClock);
  if (showClock) {
    // Hours only once there are some.
    const text = h.elapsed.replace(/^00:(?=\d\d:)/, "");
    const key = [text, NebScene.kind, recording].join();
    if (key !== heroClock) {
      heroClock = key;
      $("hero-elapsed").textContent = h.elapsed;
      NebScene.drawClock($("hero-clock"), text, 120, recording);
    }
  }

  // The first action is the eclipse; Stop takes that place whenever it exists.
  const labels = (h.actions_enabled || []).slice();
  const stop = labels.findIndex((l) => l.startsWith("Stop"));
  if (stop > 0) labels.unshift(labels.splice(stop, 1)[0]);
  setHtmlIfChanged($("hero-actions"), labels.map((label, i) =>
    `<button class="${i ? "text-btn" : "eclipse"}${label.startsWith("Stop") ? " is-stop" : ""} no-drag" type="button"
      data-hero-action="${esc(label)}">${i ? "" : `<i aria-hidden="true"></i>`}<span>${esc(label)}</span></button>`).join(""));

  $("preview-info").textContent = h.scene ? `Scene: ${h.scene}` : "";
  $("preview-video").textContent = [h.video, h.show_readouts && h.bitrate].filter(Boolean).join(", ");
  $("view-empty").textContent = h.state === "disconnected"
    ? "OBS isn't connected, so there is no picture yet."
    : "Waiting for a picture from OBS.";
}

/* --- OBS view ---------------------------------------------------------- */

const obsView = { open: false, live: false, seq: 0, run: 0 };

function toggleObsView() {
  if (window.Look) {
    // The picture lives in the look, so a full page hands over to it.
    if (!lookShown()) showPane("dashboard");
    Look.toggleView();
    return;
  }
  // From any other page the button means "show me", never "hide it".
  const open = currentPane === "dashboard" ? !obsView.open : true;
  if (currentPane !== "dashboard") showPane("dashboard");
  if (open === obsView.open) return;
  obsView.open = open;
  $("btn-view").setAttribute("aria-pressed", String(open));
  document.documentElement.toggleAttribute("data-view", open);
  syncScene();
  const view = $("view");
  clearTimeout(obsView.closing);
  if (open) {
    view.hidden = false;
    void view.offsetWidth;          // so the stand-up plays from lying down
    view.classList.add("is-up");
  } else {
    view.classList.remove("is-up");
    obsView.closing = setTimeout(() => { view.hidden = true; clearStill(); }, 2 * cssNum("--pane-change-ms", 260));
  }
}

/* The host only asks OBS for pictures while somebody can see them. */
function syncObsView() {
  const root = document.documentElement.classList;
  const live = obsView.open && currentPane === "dashboard" && !root.contains("asleep");
  if (live === obsView.live) return;
  obsView.live = live;
  const api = window.pywebview && window.pywebview.api;
  if (!api || typeof api.set_preview_live !== "function") return;
  api.set_preview_live(live).then(() => { if (live) load(); }).catch((e) => fail("view", e));
}

function clearStill() {
  if (window.Look) Look.still("");
  obsView.seq = 0;
  obsView.run++;
  const img = $("preview-still");
  if (img) img.remove();
  $("hero-preview").classList.remove("has-still", "is-resolving");
}

/* A still from OBS. Seq 0 or no picture means the sentence stays, never a
   made-up frame. Fetched only when seq changes, so the snapshot stays small. */
async function applyPreviewStill(h) {
  const seq = (h && h.preview_seq) || 0;
  if (!obsView.live) return;
  if (!seq) { clearStill(); return; }
  if (seq === obsView.seq) return;
  let uri = "";
  try {
    const got = await window.pywebview.api.preview_still();
    uri = (got && typeof got.uri === "string") ? got.uri : "";
  } catch (_) {
    return;
  }
  if (uri.indexOf("data:image/") !== 0) return;
  const current = (lastSnapshot && lastSnapshot.hero && lastSnapshot.hero.preview_seq) || 0;
  if (current !== seq || !obsView.live) return;
  obsView.seq = seq;
  if (window.Look) Look.still(uri);
  if (lookShown()) return;
  const screen = $("hero-preview");
  let img = $("preview-still");
  const first = !img;
  if (first) {
    img = document.createElement("img");
    img.id = "preview-still";
    img.alt = "What OBS is showing now";
    screen.prepend(img);
  }
  img.src = uri;
  try { await img.decode(); } catch (_) { return; }
  screen.classList.add("has-still");
  if (first && !reducedMotion.matches) resolvePicture(img, screen);
}

/* The first picture arrives as big pixels, nearest the hole first, and each
   one breaks into nine before it turns into the real thing. */
function resolvePicture(img, screen) {
  const run = ++obsView.run, cv = $("view-resolve"), W = 480, H = 270, NX = 32, NY = 18;
  const tw = W / NX, th = H / NY;
  const mini = document.createElement("canvas");
  mini.width = NX * 3; mini.height = NY * 3;
  mini.getContext("2d").drawImage(img, 0, 0, mini.width, mini.height);
  cv.width = W; cv.height = H;
  const x = cv.getContext("2d");
  x.imageSmoothingEnabled = false;
  const iw = img.naturalWidth / NX, ih = img.naturalHeight / NY;
  screen.classList.add("is-resolving");
  const t0 = performance.now();
  const step = (now) => {
    if (run !== obsView.run) return;
    const t = (now - t0) / 1100;
    if (t >= 1) { screen.classList.remove("is-resolving"); return; }
    for (let j = 0; j < NY; j++) for (let i = 0; i < NX; i++) {
      const far = Math.hypot((i / NX - 0.5) * 1.2, j / NY) / 1.17, p = t * 1.7 - far;
      if (p <= 0) continue;
      const X = i * tw, Y = j * th;
      if (p < 0.25) x.drawImage(mini, i * 3 + 1, j * 3 + 1, 1, 1, X, Y, tw, th);
      else if (p < 0.5) x.drawImage(mini, i * 3, j * 3, 3, 3, X, Y, tw, th);
      else x.drawImage(img, i * iw, j * ih, iw, ih, X, Y, tw, th);
    }
    requestAnimationFrame(step);
  };
  requestAnimationFrame(step);
}
