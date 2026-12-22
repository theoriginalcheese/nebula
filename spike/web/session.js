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
  placeOnScene();
  addEventListener("resize", placeOnScene);
  reducedMotion.addEventListener("change", syncScene);
  syncScene();
}

/* The hole's position, for CSS. The orbit menu and the OBS view are placed from
   these, so they stay on the hole at any window size. */
function placeOnScene() {
  const at = NebScene.place(), style = document.documentElement.style;
  style.setProperty("--hole-x", at.x.toFixed(1) + "px");
  style.setProperty("--hole-y", at.y.toFixed(1) + "px");
  style.setProperty("--hole-r", at.r.toFixed(1) + "px");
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
  syncObsView();
}

function applyScene(a) {
  const root = document.documentElement;
  const scene = a.scene === "galaxy" ? "galaxy" : "hole";
  const layout = a.layout === "orbit" ? "orbit" : "bar";
  sceneMotion = { subtle: "slow", off: "still" }[a.motion] || "full";
  if (root.dataset.scene !== scene || root.dataset.layout !== layout) {
    root.dataset.scene = scene;
    root.dataset.layout = layout;
    heroClock = "";
  }
  NebScene.setKind(scene);
  placeOnScene();
  syncScene();
}

function paneShown() {
  syncScene();
}

/* --- the cluster ------------------------------------------------------- */

const elapsedSeconds = (hms) => (hms || "").split(":").reduce((t, n) => t * 60 + (parseInt(n, 10) || 0), 0);

function renderHero(d) {
  const h = d.hero;
  const recording = h.state === "recording" || h.state === "paused";
  $("hero").dataset.state = h.state === "disconnected" && h.connecting ? "connecting" : h.state;
  document.documentElement.toggleAttribute("data-rec", recording);
  NebScene.setRecording(recording, elapsedSeconds(h.elapsed));

  $("hero-eyebrow").textContent = h.eyebrow;
  $("hero-title").textContent = h.title;
  $("hero-source").textContent = h.source || "";
  $("hero-hint").textContent = h.hint || "";
  $("hero-hint").classList.toggle("is-hidden", !h.hint);

  const showClock = !!(h.show_readouts && h.elapsed);
  $("hero-readouts").classList.toggle("is-hidden", !showClock);
  $("hero-facts").classList.toggle("is-hidden", !h.show_readouts);
  $("hero-size").textContent = (h.show_readouts && h.size) || "";
  $("hero-bitrate").textContent = (h.show_readouts && h.bitrate) || "";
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
  $("preview-video").textContent = h.video || "";
  $("view-empty").textContent = h.state === "disconnected"
    ? "OBS isn't connected, so there is no picture yet."
    : "Waiting for a picture from OBS.";
}

/* --- OBS view ---------------------------------------------------------- */

const obsView = { open: false, live: false, seq: 0, run: 0 };

function toggleObsView() {
  // From any other page the button means "show me", never "hide it".
  const open = currentPane === "dashboard" ? !obsView.open : true;
  if (currentPane !== "dashboard") showPane("dashboard");
  if (open === obsView.open) return;
  obsView.open = open;
  $("btn-view").setAttribute("aria-pressed", String(open));
  document.documentElement.toggleAttribute("data-view", open);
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
  syncObsView();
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
