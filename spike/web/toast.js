/* Toast — one slot, one tick chain, replace in place (frame 2i).
   Status and prompt share one 60px row. Prompt is only wider, for the buttons. */

const $ = (id) => document.getElementById(id);

const DEFAULT_CFG = {
  w: 384,
  h: 60,
  prompt_w: 456,
  prompt_h: 60,
  drain_h: 2,
  life_ms: 4000,
  prompt_life_ms: 15000,
  in_ms: 420,
  in_rise: 28,
  out_ms: 320,
  dust: [],
};

const state = {
  cfg: null,
  remaining: 0,
  life: 4000,
  hovering: false,
  dismissing: false,
  ticking: false,
  tickHandle: null,
  dustStyle: "drift",
  prompt: false,
  actions: [],
  choices: null,
  picking: false,
  focus: 0,
  pickGlyph: "",
  pulseRaf: 0,
  gen: 0,
};

function setAsleep(on) {
  document.documentElement.classList.toggle("asleep", !!on);
  if (!on) return;
  if (state.tickHandle) clearTimeout(state.tickHandle);
  state.tickHandle = null;
  state.ticking = false;
  if (state.pulseRaf) {
    cancelAnimationFrame(state.pulseRaf);
    state.pulseRaf = 0;
    const toast = $("toast");
    if (toast) {
      toast.style.opacity = "";
      toast.classList.remove("is-swap");
    }
  }
}
window.setAsleep = setAsleep;
/* Python's sleep script runs on a worker thread and can land after the next
   toastReplace. A sleep stamped with an older generation would stop the
   tick chain under a live toast, so it is refused. */
window.toastSleepOk = function (gen) {
  return typeof gen !== "number" || gen >= state.gen;
};

async function waitForConfig() {
  // pywebview creates api before it installs this window's methods.
  let delay = 16;
  while (typeof window.pywebview?.api?.config !== "function") {
    await new Promise(resolve => setTimeout(resolve, delay));
    delay = Math.min(delay * 2, 1000);
  }
}

function ensureCfg(cfg) {
  if (cfg && typeof cfg === "object") {
    state.cfg = Object.assign({}, DEFAULT_CFG, cfg);
  } else if (!state.cfg) {
    state.cfg = Object.assign({}, DEFAULT_CFG);
  }
  return state.cfg;
}

function applyTokens(cfg, prompt, width) {
  const root = document.documentElement;
  const w = prompt
    ? (width || cfg.prompt_w || DEFAULT_CFG.prompt_w)
    : cfg.w;
  const h = prompt ? (cfg.prompt_h || DEFAULT_CFG.prompt_h) : cfg.h;
  root.style.setProperty("--toast-w", w + "px");
  root.style.setProperty("--toast-h", h + "px");
  root.style.setProperty("--toast-drain-h", cfg.drain_h + "px");
  root.style.setProperty("--toast-in-ms", cfg.in_ms + "ms");
  root.style.setProperty("--toast-in-rise", cfg.in_rise + "px");
  root.style.setProperty("--toast-out-ms", cfg.out_ms + "ms");
}

function setDrain(fraction) {
  document.documentElement.style.setProperty(
    "--drain-frac",
    String(Math.max(0, Math.min(1, fraction))),
  );
}

function dustSeat(content) {
  // Seats from Nebula Toast Row, in the 3px-inset core.
  // Status 348 / .7, stop (meta) 372 / .3, prompt 34 / .5.
  const event = content.event || "";
  const prompt = Boolean(content.prompt) || (content.actions && content.actions.length);
  if (prompt || event === "prompt") return { cx: 34, k: 0.5 };
  if (event === "stop") return { cx: 372, k: 0.3 };
  return { cx: 348, k: 0.7 };
}

function seedDust(content) {
  const host = $("dust");
  if (!host) return;
  host.innerHTML = "";
  const style = content.dust_style || "drift";
  const anchor = content.dust_anchor || "left";
  host.dataset.style = style;
  host.dataset.anchor = anchor;

  const seat = dustSeat(content);
  const mirror = -1;
  const specs = (state.cfg && state.cfg.dust) || [];
  specs.forEach((spec, i) => {
    const [dx, dy, r, a] = spec;
    const el = document.createElement("span");
    const size = Math.max(1.5, r * 1.6);
    const x = seat.cx + dx * seat.k * mirror;
    const y = 30 + dy * 0.7;
    // lint-allow: speck size is set once when the toast is seeded, then never
    // written again — motion is transform/opacity on the same nodes.
    el.style.width = size + "px";
    el.style.height = size + "px";
    el.style.left = x + "px";
    el.style.top = y + "px";
    el.style.opacity = String(a);
    el.style.setProperty("--dust-dx", (dx * mirror) + "px");
    el.style.setProperty("--dust-dy", dy + "px");
    el.style.setProperty("--dust-a", String(a));
    el.style.setProperty("--dust-orbit", (3 + (i % 3) * 2) + "px");
    el.style.animationDelay = (-i * 0.23) + "s";
    host.appendChild(el);
  });
  state.dustStyle = style;
}

function ensureButtons(host, count) {
  // The two static buttons cover Record / Not now. The chooser can need a
  // third; extra slots are made once and hidden when unused.
  for (let i = 0; i < count; i++) {
    if ($("btn" + i)) continue;
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "toast-btn toast-btn-secondary";
    btn.id = "btn" + i;
    btn.setAttribute("data-i", String(i));
    host.appendChild(btn);
  }
}

function resetButton(btn, i) {
  btn.classList.remove("toast-choice", "is-best", "is-focus", "is-pulse", "is-fold");
  btn.classList.toggle("toast-btn-primary", i === 0);
  btn.classList.toggle("toast-btn-secondary", i !== 0);
  btn.removeAttribute("title");
}

function monogram(label) {
  const words = String(label || "?").trim().split(/\s+/).filter(Boolean);
  const text = words.length > 1
    ? words[0][0] + words[1][0]
    : (words[0] || "?").slice(0, 2);
  let hash = 0;
  for (const ch of String(label || "")) hash = (hash * 31 + ch.charCodeAt(0)) % 360;
  return { text: text.toUpperCase(), hue: hash };
}

function span(cls, text) {
  const el = document.createElement("span");
  el.className = cls;
  if (text) el.textContent = text;
  return el;
}

function paintChoices(host, choices) {
  // One tile per open game: real icon + name. The best one is recording.
  // Geometry and deal delays come from --i / --n in toast.css.
  ensureButtons(host, choices.length);
  const toast = $("toast");
  toast.style.setProperty("--n", String(choices.length));
  state.choices = choices;
  state.picking = false;
  state.focus = Math.max(0, choices.findIndex((c) => c && c.best));
  host.querySelectorAll(".toast-btn").forEach((btn) => {
    const i = parseInt(btn.getAttribute("data-i") || "0", 10);
    const choice = choices[i];
    if (!choice) {
      btn.hidden = true;
      return;
    }
    btn.hidden = false;
    btn.className = "toast-btn toast-choice" + (choice.best ? " is-best" : "");
    btn.style.setProperty("--i", String(i));
    const label = choice.label || "Game";
    btn.title = choice.best ? label + " (recording)" : "Record " + label;
    btn.setAttribute("aria-label", btn.title);
    btn.textContent = "";
    if (choice.best) btn.appendChild(span("toast-choice-comet"));
    btn.appendChild(span("toast-choice-fill"));
    const ic = span("toast-choice-ic");
    if (choice.icon) {
      const img = document.createElement("img");
      img.alt = "";
      img.src = choice.icon;
      ic.appendChild(img);
    } else {
      const mono = monogram(label);
      const m = span("toast-choice-mono", mono.text);
      m.style.setProperty("--hue", String(mono.hue));
      ic.appendChild(m);
    }
    btn.appendChild(ic);
    const nm = span("toast-choice-nm");
    nm.appendChild(span("toast-choice-n1", label));
    const n2 = span("toast-choice-n2");
    n2.appendChild(span("toast-choice-verb", "Record"));
    n2.appendChild(document.createTextNode(" " + label));
    nm.appendChild(n2);
    btn.appendChild(nm);
    if (choice.best) btn.appendChild(span("toast-choice-rec"));
  });
  // The knob starts on the game already recording.
  markFocus(state.focus);
}

function choiceTiles() {
  const host = $("actions");
  if (!host) return [];
  return Array.from(host.querySelectorAll(".toast-choice")).filter((b) => !b.hidden);
}

function dealChoices() {
  // Restart the entrance on every chooser paint, including a swap.
  const toast = $("toast");
  toast.classList.remove("is-dealing", "is-picked", "is-leaving");
  void toast.offsetWidth;
  toast.classList.add("is-dealing");
}

/* Python stamps knob calls with the toast generation. A call meant for a
   chooser that has since been replaced must not act on the new one. */
function choiceCallState(gen) {
  // Newer than the page: that chooser has not been painted yet, so Python
  // runs the pick without the animation rather than lose the press.
  if (typeof gen === "number" && gen > state.gen) return "none";
  if (typeof gen === "number" && gen < state.gen) return "stale";
  if (!state.choices) return "none";
  if (state.picking) return "stale";
  return "";
}

function markFocus(index) {
  state.focus = index;
  choiceTiles().forEach((btn) => {
    const i = parseInt(btn.getAttribute("data-i") || "0", 10);
    btn.classList.toggle("is-focus", i === index);
  });
}

/* Dial knob: highlight a tile ("Record <game>" slides in). */
window.toastChoiceFocus = function (index, gen) {
  const refused = choiceCallState(gen);
  if (refused) return refused;
  markFocus(index);
  return "ok";
};

/* Click or dial press: pulse that tile, fold the rest into it, show the
   status line, then tell Python. Python waits for the settle before the
   capsule fades, so the pick is seen. */
window.toastChoicePick = function (index, gen) {
  const refused = choiceCallState(gen);
  if (refused) return refused;
  const choices = state.choices;
  if (!choices[index]) return "stale";
  state.picking = true;
  const toast = $("toast");
  const choice = choices[index];
  toast.style.setProperty("--pi", String(index));
  choiceTiles().forEach((btn) => {
    const i = parseInt(btn.getAttribute("data-i") || "0", 10);
    btn.classList.remove("is-focus");
    btn.classList.add(i === index ? "is-pulse" : "is-fold");
  });
  toast.classList.add("is-picked");
  $("title").textContent = choice.best ? "Still recording" : "Recording started";
  $("sub").textContent = choice.label || "";
  $("sub").hidden = !choice.label;
  $("sep").hidden = !choice.label;
  if (!choice.best) {
    toast.classList.add("is-ember");
    if (state.pickGlyph) $("icon").textContent = state.pickGlyph;
  }
  state.hovering = false;
  state.remaining = Math.max(state.remaining, 2000);
  onActionClick(index);
  return "ok";
};

/* Numpad 3, or the drain ran out: tiles slide out, the best keeps going. */
window.toastChoiceLeave = function (gen) {
  const refused = choiceCallState(gen);
  if (refused) return refused;
  state.picking = true;
  $("toast").classList.add("is-leaving");
  setDrain(0);
  fadeOut();
  return "ok";
};

function paintActions(actions, choices) {
  const host = $("actions");
  const list = Array.isArray(actions) ? actions : [];
  state.actions = list;
  if (!host) return;
  if (!list.length) {
    host.hidden = true;
    return;
  }
  host.hidden = false;
  if (Array.isArray(choices) && choices.length) {
    paintChoices(host, choices);
    return;
  }
  host.querySelectorAll(".toast-btn").forEach((btn) => {
    const i = parseInt(btn.getAttribute("data-i") || "0", 10);
    resetButton(btn, i);
    if (i >= 2) btn.hidden = true;
  });
  list.forEach((entry, i) => {
    const btn = $("btn" + i);
    if (!btn) return;
    const label = Array.isArray(entry)
      ? entry[0]
      : (typeof entry === "string" ? entry : (entry && entry.label) || "");
    btn.textContent = label || (i === 0 ? "Record" : "Not now");
    btn.hidden = !label;
  });
  // Hide unused slots when fewer than two actions arrive.
  for (let i = list.length; i < 2; i++) {
    const btn = $("btn" + i);
    if (btn) btn.hidden = true;
  }
}

function paint(content) {
  const toast = $("toast");
  const tint = content.tint || "accent";
  const actions = content.actions || [];
  const prompt = Boolean(content.prompt) || actions.length > 0;
  state.prompt = prompt;
  toast.classList.toggle("is-ember", tint === "ember");
  const pick = Array.isArray(content.choices) && content.choices.length > 0;
  toast.classList.toggle("is-prompt", prompt);
  toast.classList.toggle("is-pick", pick);
  applyTokens(state.cfg || DEFAULT_CFG, prompt, pick ? content.w : 0);

  $("icon").textContent = content.glyph || "";
  $("title").textContent = content.title || "";

  const sub = (content.sub || "").trim();
  const detail = (content.detail || "").trim();
  const subEl = $("sub");
  const sepEl = $("sep");
  const detailEl = $("detail");

  if (sub) {
    subEl.textContent = sub;
    subEl.hidden = false;
    sepEl.hidden = false;
  } else {
    subEl.textContent = "";
    subEl.hidden = true;
    sepEl.hidden = true;
  }
  if (detail) {
    detailEl.textContent = detail;
    detailEl.hidden = false;
  } else {
    detailEl.textContent = "";
    detailEl.hidden = true;
  }

  state.choices = null;
  state.pickGlyph = content.pick_glyph || "";
  toast.classList.remove("is-dealing", "is-picked", "is-leaving");
  paintActions(actions, content.choices);
  if (pick) dealChoices();
  seedDust(content);
  setDrain(1);
}

function riseIn() {
  const toast = $("toast");
  toast.classList.remove("is-dismissing");
  toast.classList.remove("is-visible");
  toast.classList.remove("is-swap");
  toast.style.opacity = "";
  void toast.offsetWidth;
  toast.classList.add("is-visible");
}

function swapPulse() {
  const toast = $("toast");
  toast.classList.add("is-swap");
  toast.style.opacity = "0.72";
  if (state.pulseRaf) cancelAnimationFrame(state.pulseRaf);
  state.pulseRaf = requestAnimationFrame(() => {
    state.pulseRaf = requestAnimationFrame(() => {
      state.pulseRaf = 0;
      toast.style.opacity = "";
      toast.classList.remove("is-swap");
      toast.classList.add("is-visible");
    });
  });
}

function cancelDismiss() {
  state.dismissing = false;
  const toast = $("toast");
  toast.classList.remove("is-dismissing");
  toast.classList.add("is-visible");
  toast.style.opacity = "";
}

function fadeOut() {
  if (state.choices && !state.picking) {
    // Drain ran out on the chooser: the tiles slide away as the HWND fades.
    state.picking = true;
    $("toast").classList.add("is-leaving");
  }
  state.dismissing = true;
  state.ticking = false;
  state.tickHandle = null;
  // The page stays opaque. Python fades the window, then hides it.
  // Fading the page here reveals the black window fill.
  if (window.pywebview && window.pywebview.api) {
    window.pywebview.api.on_expired();
  }
}

function tick() {
  if (!state.ticking) return;
  if (!state.hovering && !state.dismissing) {
    state.remaining -= 50;
  }
  // A mouseenter with no mouseleave used to hold a status toast forever.
  // Prompt toasts stay while the pointer is on the buttons.
  const held = state.shownAt ? Date.now() - state.shownAt : 0;
  // The chooser holds the dial knob while it is up, so a pointer resting
  // on it may pause it but not keep it (and the volume keys) for ever.
  const cap = state.choices
    ? (state.life || 12000) * 2
    : (state.prompt ? 0 : Math.max((state.life || 4000) * 3, 8000));
  if (cap && held > cap && !state.dismissing) {
    state.ticking = false;
    state.tickHandle = null;
    fadeOut();
    return;
  }
  if (state.remaining <= 0 && !state.dismissing) {
    // Drop the chain before the fade. A replace in the next few hundred
    // milliseconds must be able to start a new one; otherwise the fade
    // timer exits, ticking stays true, and the toast never expires.
    state.ticking = false;
    state.tickHandle = null;
    fadeOut();
    return;
  }
  if (!state.dismissing && state.life > 0) {
    setDrain(state.remaining / state.life);
  }
  state.tickHandle = setTimeout(tick, 50);
}

function ensureTicking() {
  if (state.ticking) return;
  state.ticking = true;
  tick();
}

function lifeFor(content) {
  const cfg = state.cfg || DEFAULT_CFG;
  if (content && content.life_ms > 0) return content.life_ms;
  const prompt = Boolean(content && (content.prompt || (content.actions || []).length));
  return prompt
    ? (cfg.prompt_life_ms || DEFAULT_CFG.prompt_life_ms)
    : (cfg.life_ms || DEFAULT_CFG.life_ms);
}

/* Called from Python via evaluate_js — the replace path. */
window.toastReplace = function (content) {
  // Python resumes the renderer before this call. Drop .asleep here too,
  // so a late setAsleep(true) cannot freeze the entrance under the pill.
  setAsleep(false);
  ensureCfg(state.cfg);
  content = content || {};
  if (typeof content.gen === "number") state.gen = content.gen;
  const wasDismissing = state.dismissing;
  if (state.dismissing) cancelDismiss();
  paint(content);
  state.life = lifeFor(content);
  state.remaining = state.life;
  state.shownAt = Date.now();
  if (wasDismissing) {
    riseIn();
  } else if ($("toast").classList.contains("is-visible")) {
    swapPulse();
  } else {
    riseIn();
  }
  ensureTicking();
};

/* Rescue path for a blank/opacity-0 surface (Python paint check). */
window.toastForceVisible = function () {
  ensureCfg(state.cfg);
  const toast = $("toast");
  toast.classList.remove("is-dismissing");
  toast.classList.add("is-visible");
  toast.style.opacity = "1";
  toast.style.transform = "translateY(0)";
  if (!(document.getElementById("title") || {}).textContent) {
    paint({
      tint: "ember",
      glyph: "",
      title: "Toast ready",
      sub: "",
      detail: "",
    });
  }
  if (!state.ticking) {
    state.life = (state.cfg && state.cfg.life_ms) || DEFAULT_CFG.life_ms;
    state.remaining = state.life;
    ensureTicking();
  }
};

function onActionClick(i) {
  if (window.pywebview && window.pywebview.api && window.pywebview.api.action) {
    window.pywebview.api.action(i);
  }
}

async function boot() {
  await waitForConfig();
  try {
    const cfg = await window.pywebview.api.config();
    ensureCfg(cfg);
  } catch (err) {
    console.warn("Toast config unavailable; using defaults", err);
    ensureCfg(null);
  }
  applyTokens(state.cfg, state.prompt);

  const toast = $("toast");
  toast.addEventListener("mouseenter", () => { state.hovering = true; });
  toast.addEventListener("mouseleave", () => { state.hovering = false; });
  toast.addEventListener("click", (ev) => {
    // Action pills handle their own clicks; body click focuses main.
    if (ev.target && ev.target.closest && ev.target.closest(".toast-btn")) {
      return;
    }
    if (state.prompt) return; // prompt body is not a focus shortcut
    window.pywebview.api.focus_main();
  });
  // Delegated: the chooser adds buttons after boot.
  const actionsHost = $("actions");
  if (actionsHost) {
    actionsHost.addEventListener("click", (ev) => {
      const btn = ev.target && ev.target.closest
        ? ev.target.closest(".toast-btn") : null;
      if (!btn || btn.hidden) return;
      ev.stopPropagation();
      const i = parseInt(btn.getAttribute("data-i") || "0", 10);
      if (state.choices) {
        window.toastChoicePick(i);
        return;
      }
      onActionClick(i);
    });
  }

  try {
    const pending = await window.pywebview.api.consume_pending();
    if (pending) window.toastReplace(pending);
  } catch (err) {
    console.warn("Could not read pending toast", err);
  }
  try {
    await window.pywebview.api.ready();
  } catch (err) {
    /* paint already attempted */
  }

  setTimeout(() => {
    const el = $("toast");
    const cs = el ? getComputedStyle(el) : null;
    const title = (document.getElementById("title") || {}).textContent || "";
    if (!el || !cs) return;
    if (parseFloat(cs.opacity) < 0.2 || !title.trim()) {
      window.toastForceVisible();
    }
  }, 900);
}

boot();
