"""Nebula v4 spike - the same chassis, rendered by WebView2 instead of tk.Canvas.

    python spike/app.py

What this is testing, in order of how much it matters:

 1. Does the backdrop the spec asks for - drifting aurora, parallax star
    layers, pointer spotlight, pointer lean, pulsing live block - run at 60fps
    for ~0% CPU? On tk.Canvas it measured p50 110ms at 95% CPU and had to be
    baked static. Every one of those is live here.
 2. Does it cost less than gui.py at idle, in RAM and CPU, *while a game is in
    the foreground*? That is the constraint that actually governs Nebula: it is
    a tray app that runs the whole time you are playing.
 3. Do the existing modules drop straight in? Nothing in obsauto/ is modified
    by this file. It imports session_log, forecast, config and thumbs exactly
    as they are and renders what they return.

The HUD in the bottom right is the answer to 1 and 2. Watch `frame p50`.
"""
import ctypes
import base64
import os
import re
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import psutil
try:
    import webview
except ImportError:
    webview = None

from obsauto import app_icons
from obsauto import design_v3 as dv
from obsauto import forecast as forecast_mod
from obsauto import palette as palette_mod
from obsauto import profiles as profiles_mod
from obsauto import session_log
from obsauto import settings_spec
from obsauto.app_log import (
    LOG_FILE,
    install_excepthooks,
    log_to_file,
    setup_logging,
)
from obsauto.classifier import Classifier
from obsauto.obs_client import OBSClient
from obsauto.config import CONFIG_FILE, DEFAULTS, load_config, save_config
from obsauto.gamesync import GameSync, MultiGameSync, NasGameSync
from obsauto.clip_catalog import ClipCatalog
from obsauto.offload import Offloader
from obsauto.paths import RESOURCE_DIR
from obsauto import fsprobe
from obsauto import recycle
from obsauto import game_art as art_store
from obsauto import thumbs
from obsauto import steam_scanner
from obsauto import classifier as classifier_module
from spike import host as host_mod
from spike.webview_power import prepare_webview_process
from spike.winsize import opening_size

# Main script is flattened to _MEIPASS/app.py under PyInstaller onefile, so
# dirname(__file__) is _MEIPASS — not spike/. Web assets live at spike/web/.
INDEX = os.path.join(RESOURCE_DIR, "spike", "web", "index.html")


def start_hidden_for(argv, setup_needed):
    """Tray boot stays hidden. First-run setup has to be on screen."""
    return "--show" not in argv and not setup_needed


def spike_page_url(index, url_args="", start_hidden=False):
    """WebView start URL. Hidden boots paint under ``.asleep`` from frame 0."""
    parts = []
    extra = (url_args or "").lstrip("?")
    if extra:
        parts.append(extra)
    bits = extra.split("&") if extra else []
    if start_hidden and "asleep=1" not in bits:
        parts.append("asleep=1")
    if not parts:
        return index
    return index + "?" + "&".join(parts)

VIDEO_EXT = (".mkv", ".mp4", ".mov", ".flv")

# Same map as gui.py. BUILD-SPEC: "log tag colours stay as LOG_TAG_COLORS in
# gui.py" — the one place non-accent hues are allowed. Duplicated here so the
# webview can paint tags without importing gui.py (and its Tk deps).
LOG_TAG_COLORS = {
    "OBS": "#8B7CF6",
    "Monitor": "#7FB7F0",
    "Steam": "#4FD1C5",
    "Manual": "#F5A623",
    "Classifier": "#F0A6CA",
    "Audio": "#3DDC84",
}

# Palette label overrides for panes. dv.PANE_TITLES names the rail; the
# palette is allowed to call a page something else ("dashboard" reads as
# "Session" here). Keys must be real dv.PANES entries.
_PALETTE_PANE_LABELS = {
    "dashboard": "Session",
}


def _apply_sync_folder(config):
    """Legacy folder-based sync — repoint games.json before Classifier loads."""
    sync_folder = config.get("sync_folder")
    if not sync_folder:
        return
    if not os.path.isabs(sync_folder):
        sync_folder = os.path.join(os.path.expanduser("~"), sync_folder)
    os.makedirs(sync_folder, exist_ok=True)
    classifier_module.DATA_FILE = os.path.join(sync_folder, "games.json")
    steam_scanner.CACHE_FILE = os.path.join(sync_folder, "steam_appid_cache.json")


def _seed_nas_games_from_legacy(config, classifier, log):
    """If NAS hub is empty, copy the current local/OneDrive list once."""
    try:
        nas = NasGameSync(config, on_log=log)
        if not nas.enabled or not nas._nas_reachable():
            return
        remote = nas.fetch()
        if remote is None:
            return
        if remote.get("games") or remote.get("non_games"):
            return  # already seeded
        snap = classifier.snapshot() if classifier else None
        if not snap or not (snap.get("games") or snap.get("non_games")):
            return
        if nas.push(snap) is not None:
            log("[Sync] Seeded NAS game list from this machine (%d games)."
                % len(snap.get("games") or {}))
    except Exception as exc:
        try:
            log("[Sync] NAS seed skipped: %s" % exc)
        except Exception:
            pass


class _GameListSync:
    """Pull remote classifications at startup and on a timer.

    A pull only at startup is how the laptop and the desktop drifted for
    days while both stayed open. The timer absorbs the other machine and
    pushes the merge back, same as startup.
    """

    INTERVAL_S = 15 * 60

    def __init__(self, gamesync, classifier, log, config=None):
        self._sync = gamesync
        self._classifier = classifier
        self._log = log
        self._config = config or {}
        self._timer = None
        self._periodic = None
        self._lock = threading.Lock()
        self._pull_lock = threading.Lock()

    def _shared_url(self):
        if "shared_games_url" in self._config:
            return (self._config.get("shared_games_url") or "").strip()
        from obsauto.gamesync import DEFAULT_SHARED_URL
        return DEFAULT_SHARED_URL

    def pull_at_startup(self):
        def worker():
            if self._sync.enabled:
                self._pull_private()
            try:
                self._pull_shared()
            except Exception as exc:
                self._log("[Sync] Shared list skipped: %s" % exc)

        threading.Thread(target=worker, daemon=True).start()
        self._arm_periodic()

    def _arm_periodic(self):
        # One chain. A second timer would pull twice and race the push.
        if self._periodic is not None:
            self._periodic.cancel()
        self._periodic = threading.Timer(self.INTERVAL_S, self._periodic_pull)
        self._periodic.daemon = True
        self._periodic.start()

    def _periodic_pull(self):
        try:
            if self._sync.enabled:
                self._pull_private()
        finally:
            self._arm_periodic()

    def _pull_private(self):
        if not self._pull_lock.acquire(blocking=False):
            return
        try:
            self._pull_private_locked()
        finally:
            self._pull_lock.release()

    def _pull_private_locked(self):
        remote = self._sync.fetch()
        if remote is None:
            self._log("[Sync] GitHub fetch failed — local games.json unchanged.")
            return
        added = self._classifier.absorb(remote)
        n_games = len(remote.get("games") or {})
        n_non = len(remote.get("non_games") or {})
        if added:
            self._log("[Sync] Pulled %d new classification(s) from GitHub "
                      "(%d games, %d apps on remote)."
                      % (added, n_games, n_non))
        else:
            self._log("[Sync] Game list matches GitHub "
                      "(%d games, %d apps)." % (n_games, n_non))
        merged = self._sync.push(self._classifier.snapshot())
        if merged is None:
            self._sync._last_ok = False
            self._log("[Sync] GitHub push skipped or failed — "
                      "will retry on the next local save.")
            return
        extra = self._classifier.absorb(merged)
        self._sync._last_ok = True
        if extra:
            self._log("[Sync] Adopted %d extra classification(s) from the merge."
                      % extra)
        self._log("[Sync] Game list synced with GitHub.")

    def _pull_shared(self):
        from obsauto.gamesync import fetch_public_list
        url = self._shared_url()
        if not url:
            return
        remote = fetch_public_list(url)
        if not remote:
            self._log("[Sync] Shared game list unavailable — local list unchanged.")
            return
        added = self._classifier.absorb(remote)
        n_games = len(remote.get("games") or {})
        n_non = len(remote.get("non_games") or {})
        if added:
            self._log("[Sync] Pulled %d classification(s) from the shared list "
                      "(%d games, %d non-games)." % (added, n_games, n_non))
        else:
            self._log("[Sync] Shared list matches this PC "
                      "(%d games, %d non-games)." % (n_games, n_non))

    def on_saved(self, _data):
        if not self._sync.enabled:
            return
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
            self._timer = threading.Timer(3.0, self._push_now)
            self._timer.daemon = True
            self._timer.start()

    def _push_now(self, attempt=0):
        try:
            result = self._sync.push(self._classifier.snapshot())
        except Exception as exc:
            self._log("[Sync] push failed: %s" % exc)
            result = None
        if result is None and attempt < 4:
            delay = min(60.0, 5.0 * (2 ** attempt))
            t = threading.Timer(delay, lambda: self._push_now(attempt + 1))
            t.daemon = True
            t.start()


def _proc_tree():
    """This process plus every child.

    WebView2 is multi-process - the browser, GPU and renderer are separate
    msedgewebview2.exe children. Measuring only os.getpid() would report the
    Python host alone and flatter the spike by a wide margin, which would make
    the whole exercise pointless.
    """
    me = psutil.Process(os.getpid())
    out = [me]
    try:
        out += me.children(recursive=True)
    except psutil.Error:
        pass
    return out


def _sample(procs):
    rss = 0
    cpu = 0.0
    for p in procs:
        try:
            rss += p.memory_info().rss
            cpu += p.cpu_percent(None)
        except psutil.Error:
            continue
    return rss, cpu


def _short_obs_version(raw):
    """'30.1.2' out of whatever GetVersion returned."""
    return str((raw or "")).strip()


def _friendly_obs_error(exc):
    """Say which of the three things went wrong, not just that one did.

    Onboarding is the one place where the person reading this has never seen
    OBS's WebSocket settings page, so 'ConnectionRefusedError(10061)' is worse
    than useless - it reads as "the app is broken" rather than "tick a box".
    """
    text = str(exc) or exc.__class__.__name__
    low = text.lower()
    if "refused" in low or "10061" in low:
        return ("OBS isn't accepting connections. In OBS: Tools -> WebSocket "
                "Server Settings -> tick 'Enable WebSocket server'.")
    if "auth" in low or "password" in low or "401" in low:
        return "OBS rejected the password. Copy it from that same OBS panel."
    if "timed out" in low or "timeout" in low:
        return "No answer from that host and port. Is OBS running there?"
    return text


class Api:
    def __init__(self):
        # Read before load_config(), which writes the file when it is missing -
        # so "has this machine ever run Nebula" has to be asked first. A
        # missing config.json is the only honest first-run signal: a flag
        # inside the file cannot be false on a machine that has no file, and
        # adding one would have re-run setup for every existing install.
        self._fresh_install = not os.path.exists(CONFIG_FILE)
        self.cfg = load_config()
        _apply_sync_folder(self.cfg)
        # Underscore-prefixed on purpose. pywebview walks the api object's
        # public attributes to expose them to JS; a pywebview Window has a
        # .native.browser.webview whose COM properties throw when touched off
        # the UI thread, and that exception aborts the whole bridge - every
        # api call then fails with no message on the JS side.
        self._window = None
        self._host = None
        self._gamesync = None
        self._moonlight_proc = None
        self._procs = _proc_tree()
        _sample(self._procs)                 # prime cpu_percent's baseline
        self._classifier = Classifier(on_log=self._api_log)
        self._settings_saved_at = None
        self._update_pending = None
        self._update_offer = None
        self._update_last_message = ""
        self._update_busy = False
        self._log_filter = "All"
        self._goto_pane = None
        self._clips_cache = None
        self._clips_error = None
        self._clips_root = ""
        self._clip_durations = {}
        self._thumb_data_cache = {}
        self._thumbs_added = 0
        self._clips_dirty = True
        self._thumb_scan_busy = False
        self._clips_scan_busy = False
        self._clips_scanned_at = 0.0
        self._clips_backfill_busy = False
        self._clips_backfill_at = 0.0
        self._nas_root_seen = ""
        self._clip_catalog = ClipCatalog(self.cfg, on_log=self._api_log)
        self._open_clip_busy = set()
        # Instant paint from durable index — never wait on NAS for first list.
        self._seed_clips_from_index()
        self._ensure_clips_scan()
        self._backfill_icon_paths()

    def _backfill_icon_paths(self):
        """Learn exe paths for anything already running, off the UI thread.

        The Monitor records a path each time it sees a process, so the Games
        pane fills in over time on its own. This is the head start: whatever is
        running at launch gets its real icon on the first visit rather than
        after its next restart.
        """
        def worker():
            try:
                snap = self._classifier.snapshot()
                names = list(snap.get("games", {})) + list(snap.get("non_games", {}))
                found = app_icons.backfill_from_running(names)
                if found:
                    self._api_log("[Icons] Resolved %d app icon%s from running processes."
                                  % (found, "" if found == 1 else "s"))
            except Exception as exc:
                log_to_file("[Icons] Backfill failed: %s" % exc)

        threading.Thread(target=worker, daemon=True).start()

    # --- chassis -------------------------------------------------------

    def config(self):
        """Hand the BACKGROUND spec to the front end rather than re-typing it.

        design_v3.py stays the one place a v3 number lives. The stylesheet gets
        the static tokens via gen_tokens.py; the layout maths (blob counts,
        size fractions, alphas, motion cycles) comes through here as JSON.
        """
        try:
            return self._build_config()
        except Exception as exc:
            import traceback
            log_to_file("[UI] config call failed: %s\n%s" % (
                exc, traceback.format_exc()))
            raise

    def _build_config(self):
        bg = dict(dv.BACKGROUND)
        bg["motion"] = dict(dv.BACKGROUND_MOTION_UNUSED)
        return {
            "background": bg,
            "hero_states": {k: dict(v) for k, v in dv.HERO_STATES.items()},
            "paused_timer_opacity": dv.PAUSED_TIMER_OPACITY,
            "log_tags": dict(LOG_TAG_COLORS),
            "idle_timeout_seconds": int(self.cfg.get("idle_timeout_seconds") or 4),
            "reconnect_interval_seconds": int(
                self.cfg.get("reconnect_interval_seconds") or 10),
            "min_clip_seconds": int(self.cfg.get("min_clip_seconds") or 10),
            "toggle_hotkey": self.cfg.get("toggle_hotkey") or "",
            # At boot too, not only in the snapshot: the chrome should already
            # be the user's accent and density on the first paint.
            "appearance": self.appearance(),
            "version": self._version_payload(),
            "setup": {
                "needed": self.setup_needed(),
                "values": {k: _settings_display(settings_spec.BY_KEY[k], self.cfg.get(k))
                           for k in ("obs_host", "obs_port", "obs_password",
                                     "recording_root", "toggle_hotkey")
                           if k in settings_spec.BY_KEY},
            },
        }

    def _version_payload(self):
        from obsauto.version import version_info
        return version_info()

    # --- first run (mockup 1l) -----------------------------------------

    def setup_needed(self):
        """Show onboarding only on a machine that has never run Nebula."""
        return bool(self._fresh_install) and not self.cfg.get("setup_complete")

    def setup_test_obs(self, host, port, password):
        """Probe obs-websocket with the details typed in step 2.

        Its own short-lived client, deliberately: the host's OBSClient may be
        mid-reconnect against the *old* settings, and the point of this button
        is to answer a question about what was just typed. Blocking is fine -
        pywebview runs api calls off the GUI thread.
        """
        try:
            port = int(str(port).strip() or 4455)
        except ValueError:
            return {"ok": False, "error": "Port needs to be a whole number."}
        probe = OBSClient(str(host or "localhost").strip(), port,
                          str(password or ""), on_log=lambda m: None)
        try:
            probe.connect(timeout=4)
        except Exception as exc:
            return {"ok": False, "error": _friendly_obs_error(exc)}
        try:
            version = _short_obs_version(probe.get_version())
        except Exception:
            version = ""
        ms = probe.last_handshake_ms
        try:
            probe.disconnect()
        except Exception:
            pass
        detail = []
        if version:
            detail.append("OBS %s" % version)
        if ms is not None:
            detail.append("responds in %d ms" % ms)
        return {"ok": True, "text": "Connected", "detail": " · ".join(detail)}

    def setup_choose_folder(self, current=""):
        """Native folder picker for step 3."""
        if not self._window:
            return {"ok": False, "error": "no window"}
        try:
            picked = self._window.create_file_dialog(
                webview.FOLDER_DIALOG, directory=current or "")
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        if not picked:
            return {"ok": False, "cancelled": True}
        path = picked[0] if isinstance(picked, (list, tuple)) else picked
        return {"ok": True, "path": str(path)}

    def setup_scan_steam(self):
        """Step 4's scan, synchronous so the step can report what it found."""
        try:
            self._classifier.refresh_steam_index()
            self._classifier.register_all_steam_games()
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        snap = self._classifier.snapshot()
        return {"ok": True, "games": len(snap.get("games", {}))}

    def setup_finish(self, values=None, skipped=False):
        """Write what setup collected, then behave like a normal launch.

        Every field goes through settings_spec.parse, so onboarding cannot
        write a value the Settings pane would refuse - one validator, not two.
        """
        errors = []
        for key, raw in (values or {}).items():
            field = settings_spec.BY_KEY.get(key)
            if field is None:
                continue
            value, error = settings_spec.parse(field, raw)
            if error:
                errors.append("%s: %s" % (field.label, error))
            else:
                self.cfg[key] = value
                settings_spec.drop_pinned_scancode(self.cfg, key)
        if errors:
            return {"ok": False, "errors": errors}
        root = str(self.cfg.get("recording_root") or "").strip()
        if root:
            try:
                os.makedirs(root, exist_ok=True)
            except OSError as exc:
                return {"ok": False, "errors": [
                    "Couldn't create the clips folder (%s)." % exc]}
        self.cfg["setup_complete"] = True
        save_config(self.cfg)
        self._fresh_install = False
        self._api_log("[Setup] First-run setup %s."
                      % ("skipped" if skipped else "complete"))
        if self._host:
            try:
                self._host.config.update(self.cfg)
                obs = getattr(self._host, "obs", None)
                if obs is not None:
                    obs.host = self.cfg.get("obs_host") or "localhost"
                    obs.port = int(self.cfg.get("obs_port") or 4455)
                    obs.password = self.cfg.get("obs_password") or ""
                    try:
                        obs.disconnect()
                    except Exception:
                        pass
                self._host.call_soon(self._host.start_hotkeys)
                self._host.call_soon(self._host.autostart)
            except Exception as exc:
                self._api_log("[Setup] Couldn't start monitoring: %s" % exc)
        return {"ok": True}

    def _api_log(self, message):
        if self._host:
            self._host._log(message)
        else:
            log_to_file(message)

    # Frame 2j: "Both - and x hide to tray. Quit exists only in this menu."
    # So neither button destroys anything - both land on the same call.
    def close(self):
        if self._host:
            self._host.hide()

    def minimise(self):
        if self._host:
            self._host.hide()

    def begin_resize(self, edge):
        """An edge or corner was pressed: size the window until it is let go."""
        return self._size("drag", str(edge))

    def step_window(self, direction):
        """Bigger (1), smaller (-1) or the usual size (0)."""
        return self._size("step", int(direction))

    def toggle_fullscreen(self):
        return {"full": bool(self._size("toggle_full"))}

    def _size(self, what, *args):
        if not self._host:
            return False
        try:
            return getattr(self._host.sizer, what)(*args)
        except Exception as exc:
            self._host._log("[Window] %s failed: %s" % (what, exc))
            return self._host.sizer.full if what == "toggle_full" else False

    def tray(self):
        """Let the window show what the tray thinks the state is."""
        if not self._host:
            return {"state": "disconnected", "heading": "", "detail": "",
                    "monitoring": False, "bound": [], "pending": {}}
        s = self._host.tray_status()
        s["bound"] = self._host.hotkeys.bound()
        s["pending"] = self._host.hotkeys.pending()
        return s

    # --- measurement ---------------------------------------------------

    def proc(self):
        self._procs = _proc_tree()
        rss, cpu = _sample(self._procs)
        return {"rss_mb": rss / 1048576.0,
                "cpu_pct": cpu / (psutil.cpu_count() or 1),
                "procs": len(self._procs)}

    def page_awake(self):
        """Sleep flag for JS to poll — evaluate_js from the watcher is best-effort."""
        return {"awake": self._host.awake() if self._host else True}

    def preview_still(self):
        """OBS scene still for the hero tile. Empty uri when there is no real frame."""
        if not self._host:
            return {"uri": "", "seq": 0, "scene": ""}
        return self._host.preview_still()

    def set_preview_live(self, on):
        """The OBS view opened or closed; only fetch pictures while it is open."""
        if not self._host:
            return {"ok": False}
        self._host.set_preview_live(bool(on))
        return {"ok": True}

    def bench(self, seconds=10):
        """Average over a window, which is the only honest way to read CPU."""
        procs = _proc_tree()
        _sample(procs)
        time.sleep(seconds)
        rss, cpu = _sample(procs)
        return {"rss_mb": rss / 1048576.0,
                "cpu_pct": cpu / (psutil.cpu_count() or 1),
                "procs": len(procs), "seconds": seconds}

    # --- real data, straight out of the existing modules ----------------

    # --- snapshot caches -------------------------------------------------
    #
    # snapshot() runs on the JS-bridge thread every second while recording and
    # the page waits for it. Anything that shells out (git, tailscale), probes
    # a NAS path or re-reads a log is served from its last real result and
    # refreshed on a worker, so that cost never lands on the bridge thread.

    SWR_TTL = {
        "offload_status": 3.0,   # path_mode() re-probes SMB roots every 30s
        "remote_probe": 3.0,     # Moonlight log reads + tailscale status
        "version": 30.0,         # three git shell-outs once the 60s cache expires
        "games": 5.0,            # hundreds of rows, each with an icon
        "forecast": 10.0,        # disk_usage on recording_root + session log
    }
    MEMO_TTL = 5.0
    ICON_URL_CAP = 2048

    def _swr_state(self):
        state = getattr(self, "_swr", None)
        if state is None:
            with _SWR_INIT_LOCK:
                state = getattr(self, "_swr", None)
                if state is None:
                    state = self._swr = {"lock": threading.Lock(), "values": {},
                                         "busy": set(), "gen": {}, "faults": set()}
        return state

    def _swr_get(self, key, fn, ttl=None):
        """Last real value for `key`, refreshed on a worker once it is `ttl` old.

        The first call has nothing to serve, so it computes inline. A failed
        refresh keeps the previous value rather than inventing one.
        """
        ttl = self.SWR_TTL.get(key, 5.0) if ttl is None else ttl
        st = self._swr_state()
        now = time.monotonic()
        with st["lock"]:
            hit = st["values"].get(key)
            gen = st["gen"].get(key, 0)
            spawn = (hit is not None and now - hit[1] >= ttl
                     and key not in st["busy"])
            if spawn:
                st["busy"].add(key)
        if hit is None:
            value = fn()
            self._swr_put(key, value, gen)
            return value
        if spawn:
            threading.Thread(target=self._swr_refresh, args=(key, fn, gen),
                             daemon=True, name="nebula-snap-%s" % key).start()
        return hit[0]

    def _swr_refresh(self, key, fn, gen):
        st = self._swr_state()
        try:
            value = fn()
        except Exception as exc:
            fault = "%s:%s" % (key, type(exc).__name__)
            with st["lock"]:
                st["busy"].discard(key)
                first = fault not in st["faults"]
                st["faults"].add(fault)
            if first:
                log_to_file("[UI] snapshot %s refresh failed: %s" % (key, exc))
            return
        with st["lock"]:
            st["busy"].discard(key)
        self._swr_put(key, value, gen)

    def _swr_put(self, key, value, gen=None):
        """Store a fresh value. A refresh carries the generation it started
        from, so one that began before a mutation can't put the old answer
        back after it."""
        st = self._swr_state()
        with st["lock"]:
            current = st["gen"].get(key, 0)
            if gen is not None and gen != current:
                return
            st["gen"][key] = current + 1
            st["values"][key] = (value, time.monotonic())

    def _swr_drop(self, key):
        """Forget `key` so the next read computes inline (after a user action)."""
        st = self._swr_state()
        with st["lock"]:
            st["values"].pop(key, None)
            st["gen"][key] = st["gen"].get(key, 0) + 1

    def _memo_get(self, key, fn, fingerprint):
        """Inline TTL cache that also recomputes the moment `fingerprint` moves."""
        memo = getattr(self, "_snapshot_memo", None)
        if memo is None:
            memo = self._snapshot_memo = {}
        now = time.monotonic()
        hit = memo.get(key)
        if hit is not None and hit[1] == fingerprint and now - hit[2] < self.MEMO_TTL:
            return hit[0]
        value = fn()
        memo[key] = (value, fingerprint, now)
        return value

    def _offload_status(self):
        if not self._host:
            return None
        status = self._swr_get("offload_status", self._host.offload_status)
        if status and status.get("pending") is not None:
            pending = status["pending"]
            if pending < getattr(self, "_clips_pending", pending):
                self._clips_dirty = True
            self._clips_pending = pending
        return status

    def _snapshot_games(self):
        return dict(self._swr_get("games", self._build_games),
                    art_rev=getattr(self, "_art_rev", 1))

    def game_art(self, have=None):
        """Pictures the page does not have yet, as {game: art}.

        ``have`` maps a game to the version the page holds. A game with no
        picture is queued here, so a new game finds its own art without
        anybody asking for it.
        """
        have = have if isinstance(have, dict) else {}
        app_dir = getattr(self._clip_catalog, "_app_dir", None)
        if not app_dir:
            return {}
        worker = self._art_worker_for(app_dir)
        out = {}
        for name, appid, posters, programs in self._art_wanted(app_dir):
            meta = art_store.cached(app_dir, name)
            # A game with no picture gets another go once it has its first clip.
            first_clip = False
            if posters and meta and not meta.get("file"):
                try:
                    first_clip = os.path.getmtime(posters[0]) > (meta.get("tried") or 0)
                except OSError:
                    pass            # the thumbnail went while we were looking
            if (first_clip or art_store.needs_retry(meta)
                    or art_store.custom_changed(app_dir, name, meta)):
                worker.submit(name, appid=appid, poster=posters, aliases=programs)
            if not meta or not meta.get("file"):
                continue
            version = str(meta.get("mtime") or "")
            if have.get(name) == version:
                continue
            url = art_store.data_url(app_dir, meta)
            if url:
                out[name] = {"url": url, "version": version, "src": meta.get("src", ""),
                             **{k: meta[k] for k in ("ar", "fx", "fy", "col")}}
        return out

    def _art_worker_for(self, app_dir):
        worker = getattr(self, "_art_worker", None)
        if worker is None:
            def done(name, meta):
                if meta and meta.get("file"):
                    self._art_rev = getattr(self, "_art_rev", 1) + 1

            worker = self._art_worker = art_store.ArtWorker(
                app_dir, on_done=done, on_log=self._api_log,
                is_busy=lambda: bool(self._host) and self._host.hero_state() in ("recording", "paused"))
            worker.start()
        return worker

    def _art_wanted(self, app_dir):
        """(name, steam appid, newest clip pictures, programs), games with clips first."""
        appids, programs = {}, {}
        for exe, info in (self._classifier.snapshot().get("games") or {}).items():
            if isinstance(info, dict) and info.get("display_name"):
                programs.setdefault(info["display_name"], []).append(os.path.splitext(exe)[0])
                appid = str(info.get("appid") or info.get("steam_appid") or "")
                appids[info["display_name"]] = appids.get(info["display_name"]) or appid
        posters = {}
        for c in sorted(self._clips_cache or (), key=lambda c: -c.get("mtime", 0)):
            mine = posters.setdefault(c["game"], [])
            if len(mine) >= 12:
                continue
            path = thumbs.poster_path(app_dir, c["rel"])
            if not os.path.exists(path):
                path = ""
                if (c.get("location") or "local") == "local" and c.get("path"):
                    root = self._clips_root or self.cfg.get("recording_root") or ""
                    path = next((p for p in thumbs.frame_paths(root, c["path"])[1:]
                                 if os.path.exists(p)), "")
            if path:
                mine.append(path)
        # The shared list also names games this person doesn't have: leave those.
        mine = {g["name"] for g in self._snapshot_games()["games"] if g.get("mine")}
        for name in list(posters) + sorted((set(appids) & mine) - set(posters), key=str.lower):
            yield name, appids.get(name, ""), posters.get(name, []), programs.get(name, ())

    def _snapshot_forecast(self):
        return self._swr_get("forecast", self._forecast)

    def _snapshot_ribbon(self):
        state = self._host.hero_state() if self._host else "disconnected"
        return self._memo_get("ribbon", self._ribbon,
                              (state, session_log.day_start()))

    def _snapshot_clips_panel(self):
        self._seed_clips_from_index()
        self._ensure_clips_scan()
        cache = self._clips_cache
        revision, thumbs_revision = self._clips_revisions(cache)
        fingerprint = (revision, self._nas_up_hint(),
                       bool(getattr(self, "_clips_backfill_busy", False)))
        meta = self._memo_get("clips_panel", lambda: self._build_clips_panel(cache, False),
                              fingerprint)
        return dict(meta, rows="deferred", revision=revision, thumbs_revision=thumbs_revision)

    def _clips_revisions(self, cache):
        # NAS up/down has to move the revision too. Row badges are restamped
        # only when the Clips pane fetches rows, and that fetch waits on this.
        online = bool(ClipCatalog.online_from_reachability(self._nas_up_hint()))
        key = (len(cache) if cache is not None else -1, self._clips_error,
               self._clips_root or self.cfg.get("recording_root"), online)
        if (cache is not getattr(self, "_revision_cache", None)
                or key != getattr(self, "_revision_key", None)):
            self._revision_cache = cache
            self._revision_key = key
            self._clips_revision = getattr(self, "_clips_revision", 0) + 1
        return self._clips_revision, len(self._thumb_data_cache) + getattr(self, "_thumbs_added", 0)

    def clips_rows(self):
        return self._clips_panel()

    def snapshot(self):
        """UI payload. Each section is isolated so one hang/fault cannot blank the rest."""
        timings = {}

        def part(name, fn, fallback):
            t = time.perf_counter()
            try:
                return fn()
            except Exception as exc:
                seen = getattr(self, "_snapshot_faults", None)
                if seen is None:
                    self._snapshot_faults = seen = {}
                key = "%s:%s" % (name, type(exc).__name__)
                if key not in seen:
                    seen[key] = True
                    log_to_file("[UI] snapshot %s failed: %s" % (name, exc))
                return fallback
            finally:
                timings[name] = (time.perf_counter() - t) * 1000.0

        t0 = time.perf_counter()
        try:
            return {
                "obs": part("obs", self._obs, {
                    "connected": False, "live": False,
                    "label": "Not connected · no sessions logged",
                    "state": "disconnected",
                }),
                "hero": part("hero", self._hero, {
                    "state": "disconnected", "eyebrow": "OBS disconnected",
                    "tint": "", "title": "Looking for OBS", "source": "",
                    "hint": "", "show_readouts": False, "elapsed": "",
                    "size": "", "bitrate": "", "scene": "", "video": "",
                    "preview_seq": 0, "actions": ["Retry now"],
                    "actions_enabled": ["Retry now"], "connecting": True,
                }),
                "tiles": part("tiles", self._tiles, []),
                "activity": part("activity", self._activity,
                                 {"rows": [], "tags": ["All"], "filter": "All"}),
                "ribbon": part("ribbon", self._snapshot_ribbon, {
                    "spans": [], "total_s": 0,
                    "axis": ["00:00", "06:00", "12:00", "18:00", "24:00"],
                    "by_game": [], "now_pct": 0, "hour_marks": [],
                }),
                "clips_panel": part("clips_panel", self._snapshot_clips_panel, {
                    "scanning": False, "indexing": False, "root": "",
                    "error": None, "clips": [], "games": [], "rows": "deferred",
                    "revision": 0, "thumbs_revision": 0,
                    "summary": {"count": 0, "total_bytes": 0, "total_label": ""},
                    "min_clip_note": "", "ffmpeg": False,
                }),
                "forecast": part("forecast", self._snapshot_forecast, {
                    "label": "Not enough history",
                    "rate": "", "used_pct": 0,
                }),
                "games": part("games", self._snapshot_games, {
                    "pending": [], "games": [], "non_games": [],
                    "foot_games": "", "foot_non": "",
                }),
                "settings": part("settings", self._settings_payload, {
                    "groups": [], "fields": [], "saved_at": None,
                    "config_path": "", "appearance": {},
                }),
                "macropad": part("macropad", self._macropad, {
                    "empty": True, "title": "", "body": "", "foot": "",
                }),
                "remote": part("remote", self._remote, {
                    "moonlight": {}, "tailscale": {}, "blurb": "",
                }),
                "update_offer": self._update_offer_payload(),
            }
        except Exception as exc:
            # Section faults are swallowed by part(). Anything that still
            # escapes used to die inside pywebview's bridge logger, which
            # pythonw never shows — the page just sat on "data stuck".
            import traceback
            log_to_file("[UI] snapshot call failed: %s\n%s" % (
                exc, traceback.format_exc()))
            raise
        finally:
            ms = (time.perf_counter() - t0) * 1000.0
            if ms >= 750:
                log_to_file("[UI] snapshot slow: %.0f ms" % ms)
                log_to_file("[UI] snapshot slow sections: %s"
                            % _slow_sections(timings))

    def _obs(self):
        """One source of truth for connection state: the host.

        An earlier version of this guessed the state from sessions.jsonl - if
        the last span was still open and spans() had just stamped its end with
        now, call it live. That is not a heuristic that can work, and a
        screenshot caught it claiming "Recording" while the tray, three inches
        away, correctly said "OBS disconnected".

        The reason it cannot work: spans() stamps `end = now` on *every* open
        span, so a genuine live recording and a log abandoned mid-recording are
        byte-for-byte identical. sessions.jsonl simply does not carry the
        answer. Only OBS's own GetRecordStatus does, and that arrives in step 2.

        So until then this reports the host's state, which is honestly
        "disconnected", and offers the last clip's age as the fact the log
        *can* support.
        """
        s = (self._host.tray_status() if self._host else
             {"state": "disconnected", "heading": "OBS disconnected"})
        state = s["state"]

        label = s["heading"]
        if state == "disconnected":
            spans = session_log.spans()
            if spans:
                ago = time.time() - max(sp["end"] or 0 for sp in spans)
                label = "Not connected · last clip %s ago" % _ago(ago)
            else:
                label = "Not connected · no sessions logged"

        return {"connected": state != "disconnected",
                "live": state in ("recording", "paused"),
                "label": label,
                "state": state}

    def _hero(self):
        """Frame 2a / 2f–2h. One state enum from the host; nothing fabricated."""
        if not self._host:
            state = "disconnected"
            s = {"heading": "OBS disconnected", "detail": ""}
            readouts = {"elapsed": "", "size": "", "bitrate": ""}
            meta = {"scene": "", "video_label": ""}
        else:
            state = self._host.hero_state()
            s = self._host.tray_status()
            readouts = self._host.hero_readouts()
            meta = self._host.obs_meta()

        recording = state in ("recording", "paused")
        if getattr(self, "_clips_recording", False) and not recording:
            self._clips_dirty = True
        self._clips_recording = recording
        hero_key = "watching" if state in ("idle", "monitoring_paused") else state
        spec = dv.HERO_STATES.get(hero_key, dv.HERO_STATES["disconnected"])
        idle = int(self.cfg.get("idle_timeout_seconds") or 4)
        reconnect = int(self.cfg.get("reconnect_interval_seconds") or 10)
        pause_reason = self._host.pause_reason() if self._host else None
        connecting = bool(self._host and getattr(self._host, "is_connecting", lambda: False)())
        if state == "paused" and pause_reason == "session":
            paused_eyebrow = "Paused, stream ended"
        else:
            paused_eyebrow = "Paused, no input for %d s" % idle

        eyebrow = {
            "disconnected": "Connecting" if connecting else "OBS disconnected",
            "idle": "Idle — watching",
            "recording": "Recording",
            "paused": paused_eyebrow,
            "monitoring_paused": "Monitoring paused",
        }.get(state, spec["eyebrow"])

        title = s.get("heading") or {
            "disconnected": "Looking for OBS" if connecting else "Can't reach OBS",
            "idle": "No game in focus",
            "recording": "Recording",
            "paused": "Paused",
            "monitoring_paused": "Monitoring paused",
        }.get(state, "Nebula")

        hint = ""
        source = ""
        # The hero names what is on the file, not just that something is.
        if recording and s.get("game"):
            title = s["game"]
        if state == "disconnected" and connecting:
            host = (self.cfg.get("obs_host") or "localhost")
            port = self.cfg.get("obs_port") or 4455
            hint = ("Scanning %s:%s — starting OBS in the background if it isn't open."
                    % (host, port))
            title = "Looking for OBS"
        elif state == "disconnected":
            hint = ("Retrying every %ds — launching from obs_path if it's set."
                    % reconnect)
            title = "Can't reach OBS"
        elif state == "idle":
            hint = ("Standing by — recording starts by itself the moment a "
                    "game launches.")
            detail = (s.get("detail") or "").strip()
            if detail and detail != "No game in focus":
                source = detail
        elif state == "paused" and pause_reason == "session":
            source = "Moonlight stream ended — recording held"
        elif state == "paused" and pause_reason == "idle":
            hint = ("Resumes on its own when the game you were recording is "
                    "back in the foreground.")
        elif state == "monitoring_paused":
            hint = ("You paused monitoring — OBS is still connected, nothing "
                    "will start or stop by itself until you resume.")
        show_readouts = state in ("recording", "paused")
        # Frame 2f's pair is wrong here: it offers "Pause monitoring" on a card
        # that is already paused, and no way back.
        actions = tuple(spec.get("actions") or ())
        if state == "monitoring_paused":
            actions = ("Resume monitoring", "Record anyway")
        scene = meta.get("scene") or ""
        video = meta.get("video_label") or ""
        seq = 0
        if self._host:
            try:
                seq = int(getattr(self._host, "preview_still_seq", lambda: 0)() or 0)
            except Exception:
                seq = 0
        return {
            "state": state,
            "eyebrow": eyebrow,
            "tint": spec.get("tint") or "",
            "title": title,
            "source": source,
            "hint": hint,
            "show_readouts": show_readouts,
            "elapsed": readouts["elapsed"],
            "size": readouts["size"],
            "bitrate": readouts["bitrate"],
            "scene": scene,
            "video": video,
            "preview_seq": seq,
            "connecting": connecting and state == "disconnected",
            "actions": list(actions),
            "actions_enabled": [a for a in actions if a != "Mark clip"],
        }

    def _tiles(self):
        """Dashboard stat tiles (FRAMES.md 2a / gui.py 6.3). Real zeros are fine."""
        t = session_log.today()
        min_clip = int(self.cfg.get("min_clip_seconds") or 10)
        idle = int(self.cfg.get("idle_timeout_seconds") or 4)
        return [
            {"k": "Clips today", "v": str(t["clips"]),
             "u": "", "sub": "finished today"},
            {"k": "Recorded", "v": _hm(t["recorded_seconds"]),
             "u": "", "sub": "today"},
            {"k": "Auto-culled", "v": str(t["culled"]),
             "u": "", "sub": "under %ds" % min_clip},
            {"k": "Idle pauses", "v": str(t["idle_pauses"]),
             "u": "", "sub": "after %ds idle" % idle},
        ]

    def _activity(self):
        """Newest-first rows from the host buffer (and the log file as fallback)."""
        lines = []
        if self._host:
            lines = self._host.log_lines()
        if not lines:
            lines = _tail_log_file(80)
        rows = []
        for ts, message in reversed(lines[-120:]):
            tag, body = _split_log_tag(message)
            rows.append({
                "ts": time.strftime("%H:%M:%S", time.localtime(ts)),
                "tag": tag,
                "text": body,
                "color": LOG_TAG_COLORS.get(tag, ""),
            })
        tags = ["All"] + sorted(LOG_TAG_COLORS.keys())
        return {"rows": rows, "tags": tags, "filter": self._log_filter}

    def set_log_filter(self, name):
        name = (name or "All").strip()
        if name != "All" and name not in LOG_TAG_COLORS:
            return {"ok": False, "filter": self._log_filter}
        self._log_filter = name
        return {"ok": True, "filter": self._log_filter}

    def copy_log(self):
        rows = self._activity()["rows"]
        text = "\n".join("%s  [%s]  %s" % (r["ts"], r["tag"] or "—", r["text"])
                         for r in rows)
        try:
            import tkinter as tk
            r = tk.Tk()
            r.withdraw()
            r.clipboard_clear()
            r.clipboard_append(text)
            r.update()
            r.destroy()
            return {"ok": True, "n": len(rows)}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def _macropad(self):
        """Frame 2e — deliberately empty. No HID layer exists."""
        binding = self.cfg.get("toggle_hotkey") or "—"
        return {
            "empty": True,
            "title": "No device layer yet",
            "body": (
                "The design pairs Nebula with a 3×3 HID macropad: keys bound to "
                "start/stop, pause, mark clip and scene switches, with per-game "
                "profiles that follow whatever you launch.\n\n"
                "Nothing here talks to hardware, so rather than show a mock keypad "
                "that does nothing, this page stays empty until the binding layer "
                "exists."
            ),
            "foot": (
                "Meanwhile the global hotkey  %s  toggles monitoring from "
                "anywhere, bound by scan code so it can't swallow a neighbouring "
                "key." % binding
            ),
        }

    def _remote_probe(self):
        """The slow half of _remote: log reads, a process walk, tailscale CLI."""
        from obsauto import session_detect as sd
        from obsauto import tailscale as ts
        from obsauto import moonlight as moon_mod

        available = ts.available()
        status = ts.status() if available else None
        ips = [p["ips"][0] for p in (status or {}).get("peer_list") or []
               if p.get("online") and p.get("ips")]
        return {
            "moon": sd.moonlight_session_active(),
            "log": moon_mod.log_details(),
            "ts_available": available,
            "ts_status": status,
            "stream_ips": moon_mod.streamable(ips) if self.cfg.get("remote_page") else (),
        }

    def _remote(self):
        """Moonlight + Tailscale — honest status only, nothing fabricated."""
        from obsauto import tailscale as ts
        from obsauto import moonlight as moon_mod

        probe = self._swr_get("remote_probe", self._remote_probe)
        moon = probe["moon"]
        log = probe["log"]
        host_hint = log.get("last_host") or ""
        addr_hint = log.get("last_address") or ""

        if moon is True:
            where = host_hint or addr_hint
            moonlight = {
                "state": "live",
                "label": "Stream live",
                "detail": (
                    (("Streaming %s. " % where) if where else "Video stream is up. ")
                    + "Recording follows the stream — local idle is ignored."
                ),
            }
        elif moon is False:
            moonlight = {
                "state": "idle",
                "label": "No live stream",
                "detail": (
                    "Moonlight is installed, but nothing is streaming right now."
                ),
            }
        else:
            moonlight = {
                "state": "unknown",
                "label": "Moonlight not seen",
                "detail": (
                    "No recent Moonlight log. Open Moonlight once so Nebula "
                    "can see stream start/stop."
                ),
            }

        pause_reason = self._host.pause_reason() if self._host else None
        moonlight["note"] = (
            "Recording is paused — stream ended."
            if pause_reason == "session" else "")

        path_cfg = (self.cfg.get("moonlight_path") or "").strip()
        host_cfg = (self.cfg.get("moonlight_host") or "").strip()
        app_cfg = (self.cfg.get("moonlight_app") or "").strip() or "Desktop"
        mode_cfg = (self.cfg.get("moonlight_display_mode") or "borderless").strip()
        exe = moon_mod.find_exe(path_cfg)
        proc = self._moonlight_proc
        client_running = bool(proc is not None and proc.poll() is None)
        if proc is not None and proc.poll() is not None:
            self._moonlight_proc = None
            client_running = False

        moonlight["control"] = {
            "installed": bool(exe),
            "exe": exe or "",
            "host": host_cfg,
            "app": app_cfg,
            "display_mode": mode_cfg,
            "can_connect": bool(exe and host_cfg),
            "client_running": client_running or moon is True,
            "needs_host": not bool(host_cfg),
        }
        own_app = (self.cfg.get("remote_app_path") or "").strip()
        moonlight["own_app"] = os.path.splitext(os.path.basename(own_app))[0]

        # Quiet extras — version in the header, host as its own chip.
        moonlight["version"] = log.get("version") or ""
        moonlight["meta"] = log.get("log_age") or ""
        host_chip = None
        if host_hint or addr_hint:
            host_chip = {
                "name": host_hint,
                "addr": addr_hint,
            }
        moonlight["host"] = host_chip
        moonlight["log"] = {k: log[k] for k in (
            "version", "last_host", "last_address", "stream", "log_age",
            "tailscale_ips") if k in log}

        def _peer_rows(st, highlight=""):
            if not st:
                return []
            hi = (highlight or "").lower()
            rows = []
            for p in st.get("peer_list") or []:
                name = p.get("hostname") or ""
                ips = p.get("ips") or []
                if p.get("active"):
                    status = "Active"
                elif p.get("online"):
                    status = "Online"
                else:
                    status = "Offline"
                rows.append({
                    "name": name,
                    "ip": ips[0] if ips else "",
                    "streams": bool(ips and ips[0] in probe["stream_ips"]),
                    "status": status,
                    "online": bool(p.get("online")),
                    "active": bool(p.get("active")),
                    "nas": bool(hi and (
                        name.lower() == hi
                        or hi in (p.get("dns") or "").lower()
                        or hi in ips)),
                })
            return rows

        def _tail_meta(st):
            if not st:
                return ""
            bits = []
            ver = st.get("version_short") or ""
            if ver:
                bits.append(ver)
            self_info = st.get("self") or {}
            ips = self_info.get("ips") or []
            if ips:
                bits.append(ips[0])
            dns = self_info.get("dns") or ""
            if dns:
                bits.append(dns)
            return " · ".join(bits)

        if not probe["ts_available"]:
            nas = any((self.cfg.get(key) or "").strip() for key in (
                "nas_offload_root", "nas_offload_root_lan",
                "nas_offload_root_remote"))
            moon = (self.cfg.get("moonlight_host") or "").strip()
            if not nas and not moon:
                tail = {
                    "state": "off",
                    "label": "Not used",
                    "detail": (
                        "Optional. Only needed if you offload clips to a "
                        "NAS or play over Tailscale."
                    ),
                    "backend": "",
                    "peer": "",
                    "meta": "",
                    "peers": [],
                }
            else:
                tail = {
                    "state": "missing",
                    "label": "Tailscale not found",
                    "detail": (
                        "CLI missing from PATH. Offload still checks the NAS path "
                        "directly."
                    ),
                    "backend": "",
                    "peer": "",
                    "meta": "",
                    "peers": [],
                }
        else:
            # Never force=True here — that shelled tailscale (+ conhost flash)
            # every beat. The probe refreshes off the bridge thread.
            st = probe["ts_status"]
            root = (self.cfg.get("nas_offload_root") or "").strip()
            peer = ts.peer_for_path(root) if root else None
            if st is None:
                tail = {
                    "state": "down",
                    "label": "Tailscale unreachable",
                    "detail": "CLI is there, but status did not return.",
                    "backend": "",
                    "peer": peer or "",
                    "meta": "",
                    "peers": [],
                }
            elif not st["self_online"] or (
                    st["backend"] and st["backend"] != "Running"):
                self_h = (st.get("self") or {}).get("hostname") or "This machine"
                tail = {
                    "state": "down",
                    "label": "Tailscale down",
                    "detail": "%s is offline on the tailnet." % self_h,
                    "backend": st.get("backend") or "",
                    "peer": peer or "",
                    "meta": _tail_meta(st),
                    "peers": _peer_rows(st, peer or ""),
                }
            else:
                peer_online = ts.peer_online(peer, st) if peer else None
                self_h = (st.get("self") or {}).get("hostname") or "This machine"
                n_on = st.get("online_peers")
                n_all = st.get("peer_count")
                count = ""
                if isinstance(n_on, int) and isinstance(n_all, int) and n_all:
                    count = "%d of %d online" % (n_on, n_all)
                if peer and peer_online is False:
                    tail = {
                        "state": "peer_down",
                        "label": "NAS peer offline",
                        "detail": (
                            "%s is up, but %s is offline%s."
                            % (self_h, peer,
                               (" · " + count) if count else "")
                        ),
                        "backend": st.get("backend") or "Running",
                        "peer": peer,
                        "meta": _tail_meta(st),
                        "peers": _peer_rows(st, peer),
                    }
                else:
                    detail = self_h
                    if count:
                        detail = "%s · %s" % (self_h, count)
                    if peer:
                        detail += " · NAS %s" % peer
                    tail = {
                        "state": "up",
                        "label": "Tailscale up",
                        "detail": detail,
                        "backend": st.get("backend") or "Running",
                        "peer": peer or "",
                        "meta": _tail_meta(st),
                        "peers": _peer_rows(st, peer or ""),
                    }

        offload = {"enabled": False, "text": ""}
        if self._host:
            st_off = self._offload_status() or {}
            if st_off.get("enabled"):
                offload["enabled"] = True
                reach = st_off.get("reachability")
                pending = st_off.get("pending") or 0
                mode = (st_off.get("path_mode") or "").strip()
                mode_bit = ""
                if st_off.get("auto_lan") and mode.startswith("lan"):
                    mode_bit = " · LAN"
                elif st_off.get("auto_lan") and mode.startswith("remote"):
                    mode_bit = " · Tailscale"
                if not reach:
                    offload["text"] = "Checking the NAS connection…"
                elif pending:
                    offload["text"] = (
                        "%d clip%s waiting on the NAS%s."
                        % (pending, "" if pending == 1 else "s", mode_bit))
                elif str(reach).startswith("nas_down"):
                    clause = ts.diagnose_label(reach)
                    offload["text"] = (
                        "NAS unreachable"
                        + ((" · %s" % clause) if clause else "")
                        + ".")
                else:
                    clause = ts.diagnose_label(reach) if reach else ""
                    offload["text"] = "NAS offload ready" + mode_bit + (
                        (" · %s." % clause) if clause else ".")

        return {
            "moonlight": moonlight,
            "tailscale": tail,
            "offload": offload,
            "blurb": (
                "Connect starts Moonlight hidden and only shows it once the "
                "stream is live. Disconnect kills the client quietly — no "
                "home-screen flash."
            ),
        }

    def remote_app_open(self):
        """Open the streaming app the user chose in place of Moonlight."""
        path = (self.cfg.get("remote_app_path") or "").strip()
        if not os.path.isfile(path):
            return {"ok": False, "error": "That streaming app isn't there any more. "
                                          "Pick it again in Settings, under Remote streaming."}
        try:
            subprocess_open(path)
        except OSError as exc:
            return {"ok": False, "error": "Couldn't open it: %s" % exc}
        return {"ok": True}

    def moonlight_connect(self, host=""):
        """Start Moonlight hidden; reveal only once the video stream is live.

        `host` is the PC picked on the Remote page; without it, the saved one.
        """
        from obsauto import moonlight as moon_mod

        host = (host or self.cfg.get("moonlight_host") or "").strip()
        app = (self.cfg.get("moonlight_app") or "").strip() or "Desktop"
        path = (self.cfg.get("moonlight_path") or "").strip()
        mode = (self.cfg.get("moonlight_display_mode") or "borderless").strip()
        if not host:
            return {"ok": False,
                    "error": "Set moonlight_host in Settings → Remote streaming."}
        if self._moonlight_proc is not None and self._moonlight_proc.poll() is None:
            return {"ok": True, "already": True,
                    "message": "Moonlight is already running from Nebula."}
        if getattr(self, "_moonlight_connecting", False):
            return {"ok": True, "pending": True,
                    "message": "Already connecting…"}

        # Moonlight is a session-gated "game" — pre-mark so Connect never
        # trips the unrecognized-app review toast mid-stream.
        if self._classifier is not None:
            try:
                kind, _ = self._classifier.classify(
                    path or "Moonlight.exe", "moonlight.exe")
                if kind == "unknown":
                    self._classifier.mark_game(
                        "moonlight.exe", "Moonlight", source="remote")
            except Exception as exc:
                self._api_log("[Moonlight] Classifier seed skipped: %s" % exc)

        self._moonlight_connecting = True
        abort = threading.Event()
        self._moonlight_abort = abort

        def worker():
            try:
                from obsauto import session_detect as sd
                log_path = sd._newest_moonlight_log()
                baseline = 0
                if log_path:
                    try:
                        baseline = os.path.getsize(log_path)
                    except OSError:
                        baseline = 0
                proc, err = moon_mod.start_stream(
                    host, app, configured_path=path, display_mode=mode)
                if err:
                    self._api_log("[Moonlight] Connect failed: %s" % err)
                    return
                self._moonlight_proc = proc
                result = moon_mod.wait_until_streaming(
                    proc, timeout=90.0, abort_event=abort, hide=True,
                    baseline_len=baseline)
                if abort.is_set() or result == "aborted":
                    self._api_log("[Moonlight] Connect cancelled.")
                    moon_mod.end_session(
                        self._moonlight_proc, host=host, configured_path=path)
                    self._moonlight_proc = None
                    return
                if result != "live":
                    # Quiet fail — do NOT flash-reveal then kill (looks like
                    # "opened for a second then disappeared").
                    msg = {
                        "timeout": "Timed out waiting for the remote desktop.",
                        "dead": "Moonlight exited before the stream started.",
                    }.get(result, "Could not start the stream.")
                    self._api_log("[Moonlight] Connect %s: %s" % (result, msg))
                    moon_mod.end_session(
                        self._moonlight_proc, host=host, configured_path=path)
                    self._moonlight_proc = None
                    return
                if not moon_mod.reveal_client_windows(path):
                    self._api_log(
                        "[Moonlight] Stream live but window reveal failed — "
                        "try Alt+Tab to Moonlight.")
                # Keep tucking the blank host-list chrome if Moonlight
                # respawns it over the stream.
                moon_mod.start_chrome_guard(path)
                self._api_log(
                    "[Moonlight] Streaming %s → %s (%s)." % (host, app, mode))
            except Exception as exc:
                self._api_log("[Moonlight] Connect error: %s" % exc)
                try:
                    moon_mod.end_session(
                        self._moonlight_proc, host=host, configured_path=path)
                except Exception:
                    pass
                self._moonlight_proc = None
            finally:
                self._moonlight_connecting = False

        threading.Thread(
            target=worker, name="moonlight-connect", daemon=True).start()
        return {"ok": True, "pending": True,
                "message": "Connecting — Moonlight stays hidden until live…"}

    def moonlight_disconnect(self):
        """Quiet end: hide Moonlight, kill every client process, quit host app."""
        from obsauto import moonlight as moon_mod

        abort = getattr(self, "_moonlight_abort", None)
        if abort is not None:
            abort.set()
        host = (self.cfg.get("moonlight_host") or "").strip()
        path = (self.cfg.get("moonlight_path") or "").strip()
        result = moon_mod.end_session(
            self._moonlight_proc, host=host, configured_path=path)
        self._moonlight_proc = None
        quit_err = result.get("host_quit_error")
        closed = bool(result.get("client_closed"))
        if quit_err:
            self._api_log("[Moonlight] Host quit: %s" % quit_err)
        elif host:
            self._api_log("[Moonlight] Asked host to quit the running app.")
        if closed:
            self._api_log("[Moonlight] Client closed.")
        return {"ok": True, "client_closed": closed,
                "host_quit_error": quit_err}

    def moonlight_open(self):
        """Open Moonlight's UI for pairing / host list."""
        from obsauto import moonlight as moon_mod

        path = (self.cfg.get("moonlight_path") or "").strip()
        proc, err = moon_mod.open_ui(configured_path=path)
        if err:
            return {"ok": False, "error": err}
        self._api_log("[Moonlight] Opened UI.")
        return {"ok": True}

    # --- Settings (frame 2c) -------------------------------------------

    def _settings_payload(self):
        groups = [{"key": k, "title": t, "blurb": b}
                  for k, t, b in settings_spec.GROUPS]
        fields = []
        for field in settings_spec.FIELDS:
            raw = self.cfg.get(field.key)
            fields.append({
                "key": field.key,
                "label": field.label,
                "kind": field.kind,
                "group": field.group,
                "hint": field.hint or "",
                "restart": field.restart or False,
                "choices": list(field.choices or ()),
                "value": _settings_display(field, raw),
                "unit": "seconds" if field.key.endswith("_seconds") else "",
                "advanced": field.key in settings_spec.ADVANCED_KEYS,
            })
        saved = ""
        if self._settings_saved_at:
            saved = time.strftime("%H:%M:%S", time.localtime(self._settings_saved_at))
        return {
            "groups": groups,
            "fields": fields,
            "config_path": CONFIG_FILE,
            "saved_at": saved,
            "obs_footer": self._settings_obs_footer(),
            "sync_footer": self._settings_sync_footer(),
            "updates_footer": self._settings_updates_footer(),
            "appearance": self.appearance(),
        }

    def appearance(self):
        """Appearance keys, validated against design_v3's menus.

        Sent with every snapshot rather than only at boot so a change applies
        live. An unknown value falls back to the default.
        """
        def pick(key, menu, fallback):
            value = self.cfg.get(key)
            return value if value in menu else fallback

        motion = pick("appearance_motion", dv.MOTION_MODES, dv.MOTION_DEFAULT)
        return {
            "density": pick("appearance_density", dv.DENSITIES, dv.DENSITY_DEFAULT),
            "radius": pick("appearance_radius", dv.RADII, dv.RADIUS_DEFAULT),
            "motion": motion,
            "scene": pick("appearance_scene", dv.SCENES, dv.SCENE_DEFAULT),
            "layout": pick("appearance_layout", dv.LAYOUTS, dv.LAYOUT_DEFAULT),
            "densities": dict(dv.DENSITIES),
            "radii": dict(dv.RADII),
        }

    def _settings_obs_footer(self):
        """Real OBS version / handshake from the last connect."""
        if not self._host or self._host.hero_state() == "disconnected":
            return {"text": "OBS not connected", "can_test": True}
        meta = self._host.obs_meta()
        parts = []
        if meta.get("version"):
            parts.append("OBS %s" % meta["version"])
        ms = meta.get("handshake_ms")
        if ms is not None:
            parts.append("%d ms handshake" % ms)
        text = " · ".join(parts) if parts else "Connected"
        return {"text": text, "can_test": True}

    def _settings_updates_footer(self):
        """Version + what the Updates pane can do right now."""
        info, checkout_root = self._swr_get("version", _version_facts)
        frozen = info["frozen"]
        pending = getattr(self, "_update_pending", None) or {}
        last = getattr(self, "_update_last_message", "") or ""
        blurb = ("Running Nebula %s. Nebula checks GitHub for you; when "
                 "something newer is there, Update now installs it and "
                 "restarts." % info["display"])
        if last:
            blurb = last
        can_install = bool(
            pending.get("status") == "update" and pending.get("release", {}).get("asset_url")
            and frozen)
        can_sync = (not frozen) and bool(checkout_root)
        can_update = bool(pending.get("status") == "update") and (
            can_install or can_sync)
        local_work = bool(pending.get("dirty")) or (
            pending.get("local_ahead") or 0) > 0
        return {
            "text": blurb,
            "kind": info["channel"],
            "version": info["release"],
            "display": info["display"],
            "detail": info["detail"],
            "status": pending.get("status") or "",
            "changes": [c.get("subject", "") for c in
                        (pending.get("changes") or [])][:30],
            "tag": (pending.get("release") or {}).get("tag") or "",
            "can_install": can_install,
            "can_update": can_update,
            "can_pull": False,
            "can_load": False,
            # Save stays for pushing this PC's own work, shown only when a
            # check found some.
            "can_save": can_sync and local_work,
            "busy": bool(getattr(self, "_update_busy", False)),
        }

    def _settings_sync_footer(self):
        """NAS offload status, plus the shared-list note for Game list sync."""
        from obsauto import tailscale as ts

        st = self._offload_status() if self._host else None
        if st is None:
            st = {"pending": 0, "reachability": None, "enabled": False,
                  "can_sync": False}

        pending = st.get("pending") or 0
        reach = st.get("reachability") or ""
        enabled = bool(st.get("enabled"))
        peer = st.get("peer") or ""
        peer_online = st.get("peer_online")
        reach_label = st.get("reach_label") or (
            ts.diagnose_label(reach) if reach else "")

        if pending > 0:
            headline = "%d clip%s queued" % (
                pending, "" if pending == 1 else "s")
            if str(reach).startswith("nas_down"):
                headline = "%d waiting — NAS unreachable" % pending
        elif enabled:
            if not reach:
                headline = "Checking NAS…"
            elif str(reach).startswith("nas_down"):
                headline = "NAS unreachable"
            else:
                headline = "Up to date"
        else:
            headline = "Offload off"

        rows = []
        if enabled and st.get("root"):
            rows.append({"label": "NAS", "value": st.get("root")})
        if enabled and st.get("auto_lan"):
            mode = (st.get("path_mode") or "").strip() or "?"
            if mode.startswith("lan"):
                path_val = "LAN (home)"
            elif mode.startswith("remote"):
                path_val = "Tailscale (away)"
            else:
                path_val = mode
            rows.append({"label": "Path", "value": path_val})
        if enabled and st.get("mode"):
            rows.append({"label": "Mode", "value": st.get("mode")})
        if enabled and st.get("transfer"):
            rows.append({"label": "Transfer", "value": st.get("transfer")})
        if peer:
            if peer_online is True:
                peer_val = "%s · online" % peer
            elif peer_online is False:
                peer_val = "%s · offline" % peer
            else:
                peer_val = peer
            rows.append({"label": "Tailscale peer", "value": peer_val})
        elif enabled and reach_label:
            rows.append({"label": "Tailscale", "value": reach_label})
        if enabled:
            if st.get("last_success_ago"):
                rows.append({"label": "Last verified",
                             "value": st["last_success_ago"]})
            elif st.get("last_scan_ago"):
                rows.append({"label": "Last scan",
                             "value": st["last_scan_ago"]})
            hours = st.get("interval_hours")
            if hours:
                nxt = st.get("next_scan_in_s")
                if nxt is None:
                    auto = "every %dh" % hours
                elif nxt <= 0:
                    auto = "every %dh · due now" % hours
                else:
                    auto = "every %dh · next in %s" % (hours, _ago(nxt))
                rows.append({"label": "Auto sync", "value": auto})
            else:
                rows.append({"label": "Auto sync", "value": "off (manual only)"})
        if st.get("message"):
            rows.append({"label": "Last run", "value": st["message"]})

        gamesync_note = (
            "Pulls the shared GitHub list on launch. Upload sends this PC's "
            "games and non-games (names only)."
        )

        text = headline
        if reach_label and reach_label not in text:
            text = "%s  ·  %s" % (text, reach_label)

        return {
            "text": text,
            "headline": headline,
            "rows": rows,
            "gamesync_note": gamesync_note,
            "can_sync": bool(st.get("can_sync")),
            "busy": bool(st.get("busy")),
            "pending": pending,
            "reachability": reach,
            "enabled": enabled,
            "can_test": False,
        }

    SYNC_NOW_WAIT_S = 3.0

    def sync_offload_now(self):
        """Settings → Offload → Sync now. Scans the recording root onto the NAS.

        sync_now() starts with a bare isdir() on the NAS root and a Tailscale
        diagnose, which sit 20-60s on a dead share. It runs on a worker; the
        bridge waits a few seconds for it and otherwise lets the footer report
        the result when it lands.
        """
        offloader = None
        if self._host:
            offloader = getattr(self._host, "offloader", None)
        if offloader is None:
            return {"ok": False, "message": "Offloader not running.",
                    "sync_footer": self._settings_sync_footer()}
        if getattr(self, "_sync_now_busy", False):
            return {"ok": False, "message": "A sync is already running.",
                    "sync_footer": self._settings_sync_footer()}
        self._sync_now_busy = True
        box = {}
        root = self.cfg.get("recording_root")

        def work():
            try:
                box["result"] = offloader.sync_now(root)
                self._clips_dirty = True
                if self._host:
                    try:
                        self._host.on_offload_state(
                            offloader.pending_count(), offloader.reachability())
                    except Exception:
                        pass
                self._swr_drop("offload_status")
            except Exception as exc:
                box["result"] = {"ok": False, "message": "Sync failed: %s" % exc}
            finally:
                self._sync_now_busy = False

        worker = threading.Thread(target=work, daemon=True,
                                  name="nebula-offload-sync-now")
        worker.start()
        worker.join(self.SYNC_NOW_WAIT_S)
        result = box.get("result")
        if result is None:
            out = {"ok": True, "pending": True,
                   "message": "Still checking the NAS. The result will show "
                              "here when it finishes."}
        else:
            out = dict(result)
        out["sync_footer"] = self._settings_sync_footer()
        return out


    def hero_action(self, label):
        """Route a hero button press to the host transport layer."""
        if not self._host:
            return {"ok": False, "error": "no host"}
        label = (label or "").strip()
        routes = {
            "Retry now": lambda: self._host.autostart(force=True),
            "Record anyway": self._host._toggle_record,
            "Pause monitoring": self._host.pause_monitoring,
            "Resume monitoring": self._host.resume_monitoring,
            "Stop recording": lambda: self._host._transport("stop"),
            "Pause": self._host._toggle_pause,
            "Resume": self._host._toggle_pause,
            "Stop & save": lambda: self._host._transport("stop"),
        }
        fn = routes.get(label)
        if not fn:
            return {"ok": False, "error": "unknown action"}
        self._host.call_soon(fn)
        return {"ok": True}

    def set_setting(self, key, raw):
        """Write on blur. Merge over the live dict; never drop unknown keys."""
        field = settings_spec.BY_KEY.get(key)
        if field is None:
            return {"ok": False, "error": "unknown key"}
        old = self.cfg.get(key)
        if isinstance(raw, str) and field.key.endswith("_seconds"):
            # The field shows "10 s"; strip the unit before parse.
            raw = raw.strip()
            if raw.endswith(" s"):
                raw = raw[:-2].strip()
            elif len(raw) > 1 and raw[-1] in "sS" and raw[:-1].strip().isdigit():
                raw = raw[:-1].strip()
        if field.kind == "bool":
            text = str(raw).strip().lower()
            value = text in ("1", "true", "yes", "on")
            error = None
        else:
            value, error = settings_spec.parse(field, raw)
        if error:
            return {"ok": False, "error": error,
                    "value": _settings_display(field, old)}
        if value == old:
            return {"ok": True, "unchanged": True,
                    "value": _settings_display(field, old)}
        self.cfg[key] = value
        settings_spec.drop_pinned_scancode(self.cfg, key)
        save_config(self.cfg)
        self._settings_saved_at = time.time()
        self._api_log("[Manual] %s = %s" % (key, settings_spec.log_value(field, value)))
        # Hotkeys that claim live apply: rebind through the host when we can.
        if key == "run_as_administrator" and self._host:
            want = bool(value)
            self._host.call_soon(lambda w=want: self._host.apply_run_as_admin(w))
        if (self._host and key in (
                "toggle_hotkey", "toggle_hotkey_scancode",
                "replay_hotkey", "replay_hotkey_scancode",
                "palette_hotkey", "replay_udp_port",
                "dial_from_dualsense")):
            try:
                # Rebind the keys only. start_replay() built a new
                # ReplayBuffer at armed=False while OBS's buffer kept
                # running, and nothing would disarm it after that.
                self._host.start_hotkeys()
            except Exception as exc:
                self._api_log("[Manual] Couldn't rebind after %s: %s" % (key, exc))
        if self._host and key in (
                "replay_enabled", "replay_arm_with_monitoring",
                "replay_only_for_games"):
            self._host._replay_off_pushed = False
            try:
                self._host._sync_replay_arming()
            except Exception as exc:
                self._api_log("[Replay] Couldn't apply %s: %s" % (key, exc))
        if self._host and key in ("obs_host", "obs_port", "obs_password"):
            try:
                self._host.apply_obs_endpoint()
            except Exception as exc:
                self._api_log("[Manual] Couldn't apply %s: %s" % (key, exc))
        if key.startswith("nas_offload") and self._host and getattr(
                self._host, "offloader", None):
            try:
                self._host.offloader.refresh()
            except Exception as exc:
                self._api_log("[Manual] Offload refresh after %s: %s" % (key, exc))
        if (key.startswith("github_") or key in ("games_sync_nas", "nas_offload_root")
                ) and self._gamesync is not None:
            try:
                self._gamesync.configure(self.cfg)
            except Exception as exc:
                self._api_log("[Manual] Game sync reconfigure after %s: %s"
                              % (key, exc))
        return {"ok": True, "value": _settings_display(field, value),
                "saved_at": time.strftime("%H:%M:%S",
                                          time.localtime(self._settings_saved_at)),
                "appearance": self.appearance(),
                "restart": bool(field.restart)}

    def check_for_update(self):
        """Hit GitHub Releases. Safe to call from the UI thread — short timeout."""
        from obsauto import updater as updater_mod

        if self._update_busy:
            return {"ok": False, "error": "busy",
                    "updates_footer": self._settings_updates_footer()}
        self._update_busy = True
        try:
            result = updater_mod.check_for_update(
                token=self.cfg.get("github_token") or None)
            self._remember_update(result)
            rel = result.get("release") or {}
            tag = rel.get("tag") or rel.get("version") or "?"
            msg = result.get("message") or ""
            if not msg:
                if result["status"] == "current":
                    msg = "You're on the latest (%s)." % result["local"]
                elif result["status"] == "no_asset":
                    msg = ("%s is on GitHub but has no .exe asset yet." % tag)
                else:
                    msg = "%s is available (you have %s)." % (
                        tag, result["local"])
            self._update_last_message = msg
            self._api_log("[Update] %s" % msg)
            out = {"ok": True, "status": result["status"], "message": msg,
                   "tag": tag}
        except Exception as exc:
            msg = "Update check failed: %s" % exc
            self._update_last_message = msg
            self._api_log("[Update] %s" % msg)
            out = {"ok": False, "error": str(exc), "message": msg}
        finally:
            self._update_busy = False
        out["updates_footer"] = self._settings_updates_footer()
        return out

    def _remember_update(self, result):
        """Store a check and rebuild the corner prompt from the same result."""
        from obsauto import updater as updater_mod

        self._update_pending = result
        self._update_offer = updater_mod.offer_from_check(
            result, self.cfg.get("update_dismissed_tag") or "")

    def _update_offer_payload(self):
        offer = getattr(self, "_update_offer", None)
        if not offer:
            return None
        dismissed = self.cfg.get("update_dismissed_tag") or ""
        if offer.get("tag") and offer.get("tag") == dismissed:
            return None
        return offer

    def dismiss_update(self, tag=""):
        """Hide the corner prompt for this version until a newer one exists."""
        tag = str(tag or "").strip()
        if not tag and self._update_offer:
            tag = self._update_offer.get("tag") or ""
        if tag:
            self.cfg["update_dismissed_tag"] = tag
            save_config(self.cfg)
        self._update_offer = None
        return {"ok": True}

    def upload_shared_games(self):
        """Push this PC's games and non-games to the shared GitHub file.

        Names only. Needs a token with repo scope, kept in local config.
        """
        from obsauto.gamesync import (
            DEFAULT_SHARED_BRANCH, DEFAULT_SHARED_PATH, DEFAULT_SHARED_REPO,
            DEFAULT_SHARED_URL, GameSync, names_only,
        )

        token = (self.cfg.get("github_token") or "").strip()
        if not token:
            return {
                "ok": False,
                "message": (
                    "Add a GitHub token in this section first. It needs repo "
                    "scope and stays on this PC."
                ),
            }
        url = self.cfg.get("shared_games_url")
        if url is None:
            url = DEFAULT_SHARED_URL
        url = str(url).strip()
        if not url:
            return {
                "ok": False,
                "message": "Shared list is turned off. Put the GitHub address back first.",
            }
        if url.rstrip("/") != DEFAULT_SHARED_URL.rstrip("/"):
            return {
                "ok": False,
                "message": (
                    "Upload writes the shared GitHub list. This Shared list "
                    "address is somewhere else, so other PCs would not see it."
                ),
            }
        payload = names_only(self._classifier.snapshot())
        sync = GameSync(
            {
                "github_token": token,
                "github_gamedata_repo": DEFAULT_SHARED_REPO,
                "github_gamedata_path": DEFAULT_SHARED_PATH,
                "github_gamedata_branch": DEFAULT_SHARED_BRANCH,
            },
            on_log=self._api_log,
        )
        try:
            if not sync.ensure_branch():
                return {
                    "ok": False,
                    "message": sync._last_error or "Couldn't open the shared list on GitHub.",
                }
            merged = sync.push(payload, protect_remote_games=True)
        except Exception as exc:
            merged = None
            sync._last_error = str(exc)
        if merged is None:
            return {
                "ok": False,
                "message": sync._last_error or "Upload failed. The local list is unchanged.",
            }
        self._classifier.absorb(merged)
        msg = "Uploaded names only. Other installs pick them up on their next launch."
        self._api_log("[Sync] %s" % msg)
        return {"ok": True, "message": msg}

    def apply_update(self):
        """Download the pending release and replace this packaged build.

        Schedules a helper that waits for us to quit, then swaps the exe and
        relaunches. Source checkouts should call ``pull_source_update`` instead.
        """
        from obsauto import updater as updater_mod

        if self._update_busy:
            return {"ok": False, "error": "busy",
                    "updates_footer": self._settings_updates_footer()}
        if not updater_mod.is_frozen():
            return {"ok": False,
                    "error": "Packaged builds only — use Update now on a source checkout.",
                    "updates_footer": self._settings_updates_footer()}
        pending = self._update_pending or {}
        release = pending.get("release") or {}
        if pending.get("status") != "update" or not release.get("asset_url"):
            return {"ok": False, "error": "Nothing to install — check first.",
                    "updates_footer": self._settings_updates_footer()}

        self._update_busy = True
        self._update_last_message = "Downloading %s…" % (
            release.get("asset_name") or "update")
        installed = False
        try:
            dest = updater_mod.default_download_path(release.get("asset_name"))
            path = updater_mod.download_update(
                release["asset_url"], dest,
                token=self.cfg.get("github_token") or None,
                expected_size=release.get("asset_size") or None,
                expected_sha256=release.get("asset_sha256") or None)
            updater_mod.install_and_relaunch(
                path,
                size=release.get("asset_size") or None,
                sha256=release.get("asset_sha256") or None)
            self._update_last_message = (
                "Installing %s — Nebula will close and show the update window."
                % (release.get("tag") or "update"))
            self._api_log("[Update] %s" % self._update_last_message)
            if self._host:
                threading.Timer(0.4, self._host.quit).start()
            installed = True
            out = {"ok": True, "message": self._update_last_message,
                   "relaunching": True}
        except Exception as exc:
            msg = "Install failed: %s" % exc
            self._update_last_message = msg
            self._api_log("[Update] %s" % msg)
            out = {"ok": False, "error": str(exc), "message": msg}
        finally:
            if not installed:
                self._update_busy = False
        out["updates_footer"] = self._settings_updates_footer()
        return out

    def update_now(self):
        """The one Update button: install what the last check found.

        Packaged: download + swap the exe. Source: back up local edits to a
        branch, match origin/main, then restart into the new code. Checks
        first if nothing has been checked yet this session.
        """
        from obsauto import updater as updater_mod

        if updater_mod.is_frozen():
            pending = self._update_pending or {}
            if pending.get("status") != "update":
                checked = self.check_for_update()
                if (self._update_pending or {}).get("status") != "update":
                    return checked
            return self.apply_update()

        if self._update_busy:
            return {"ok": False, "error": "busy",
                    "updates_footer": self._settings_updates_footer()}
        self._update_busy = True
        restarting = False
        try:
            self._update_last_message = "Updating…"
            result = updater_mod.update_source_now()
            msg = result.get("message") or ""
            self._api_log("[Update] %s" % msg)
            for change in result.get("changes") or []:
                self._api_log("[Update]   • %s" % change.get("subject", ""))
            if result.get("ok") and result.get("updated"):
                relaunch = updater_mod.relaunch_source()
                if relaunch.get("ok"):
                    restarting = True
                    msg += " Restarting…"
                    host = self._host
                    threading.Timer(
                        0.8, lambda: host.quit() if host else None).start()
                else:
                    msg += " Restart Nebula to use it (%s)." % (
                        relaunch.get("message") or "relaunch failed")
                self._update_pending = None
                self._update_offer = None
            elif result.get("ok"):
                self._update_pending = None
                self._update_offer = None
            self._update_last_message = msg
            out = {"ok": bool(result.get("ok")), "message": msg,
                   "updated": bool(result.get("updated")),
                   "relaunching": restarting,
                   "backup": result.get("backup") or ""}
        except Exception as exc:
            msg = "Update failed: %s" % exc
            self._update_last_message = msg
            self._api_log("[Update] %s" % msg)
            out = {"ok": False, "error": str(exc), "message": msg}
        finally:
            if not restarting:
                self._update_busy = False
        out["updates_footer"] = self._settings_updates_footer()
        return out

    def pull_source_update(self):
        """Load origin/main. Kept as the old API name so older UI still works."""
        return self.load_source_update()

    def load_source_update(self):
        """Make this checkout match origin/main."""
        return self._run_source_snapshot("load")

    def save_source_update(self):
        """Commit this working tree onto main and push it."""
        return self._run_source_snapshot("save")

    def restart_source_update(self):
        """Relaunch the checkout so Load-latest code actually runs.

        Python never re-imports itself, so after a pull the footer's "then
        restart" is a manual step. This detaches a waiter that starts
        ``pythonw spike/app.py --show`` once this process is gone (same argv
        as the Start Menu shortcut), then quits for real - hide-to-tray
        would keep the old process and its single-instance mutex alive.
        """
        from obsauto import updater as updater_mod

        if self._update_busy:
            return {"ok": False, "error": "busy",
                    "updates_footer": self._settings_updates_footer()}
        self._update_busy = True
        try:
            result = updater_mod.relaunch_source()
        except Exception as exc:
            self._update_busy = False
            return {"ok": False, "error": str(exc),
                    "message": "Couldn't restart: %s" % exc,
                    "updates_footer": self._settings_updates_footer()}
        if result.get("ok"):
            host = self._host
            threading.Timer(0.8, lambda: host.quit() if host else None).start()
        else:
            self._update_busy = False
        return {"ok": bool(result.get("ok")),
                "message": result.get("message") or "",
                "updates_footer": self._settings_updates_footer()}

    def _run_source_snapshot(self, action):
        from obsauto import updater as updater_mod

        if self._update_busy:
            return {"ok": False, "error": "busy",
                    "updates_footer": self._settings_updates_footer()}
        if updater_mod.is_frozen():
            return {"ok": False,
                    "error": "Source checkouts only — use Install & relaunch.",
                    "updates_footer": self._settings_updates_footer()}
        self._update_busy = True
        out = {"ok": False, "message": "", "head": ""}
        try:
            if action == "save":
                result = updater_mod.save_source_snapshot()
            else:
                result = updater_mod.load_source_snapshot()
            self._update_last_message = result.get("message") or ""
            self._api_log("[Update] %s" % self._update_last_message)
            out = {"ok": bool(result.get("ok")),
                   "message": self._update_last_message,
                   "head": result.get("head") or ""}
        except Exception as exc:
            msg = "%s failed: %s" % (action.title(), exc)
            self._update_last_message = msg
            self._api_log("[Update] %s" % msg)
            out = {"ok": False, "error": str(exc), "message": msg}
        finally:
            self._update_busy = False
        out["updates_footer"] = self._settings_updates_footer()
        return out
    def open_releases_page(self):
        import webbrowser
        pending = self._update_pending or {}
        release = pending.get("release") or {}
        url = (release.get("html_url")
               or "https://github.com/theoriginalcheese/nebula/releases/latest")
        webbrowser.open(url)
        return {"ok": True}

    # --- 7e: command palette -------------------------------------------

    def _palette_rows(self):
        """Every action the palette can offer, built fresh each open.

        `palette.Row` has no destructive variant *by construction* - the module
        refuses to carry one, because "a delete that is two keystrokes after a
        typo is a trap". So nothing here can add one either; deletion stays in
        the Clips pane behind its own confirm.
        """
        rows = []
        add = rows.append

        for pane in dv.PANES:
            if pane == "remote" and not self.cfg.get("remote_page"):
                continue
            add(palette_mod.Row("Actions", "Go to %s" % _PALETTE_PANE_LABELS.get(pane, pane.title()),
                                ("goto", pane), hint="pane"))
        # A page the window opens but the rail does not list (dv.PANES stays
        # the rail's). "activity" is reachable from here and nowhere else.
        add(palette_mod.Row("Actions", "Go to Activity log",
                            ("goto", "activity"), hint="pane"))

        host = self._host
        state = host.tray_status()["state"] if host else "disconnected"
        if state in ("recording", "paused"):
            add(palette_mod.Row("Actions", "Stop recording", ("transport", "record")))
            add(palette_mod.Row("Actions",
                                "Resume recording" if state == "paused" else "Pause recording",
                                ("transport", "pause")))
        elif state == "idle":
            add(palette_mod.Row("Actions", "Record anyway", ("transport", "record")))
        elif state == "monitoring_paused":
            add(palette_mod.Row("Actions", "Resume monitoring",
                                ("monitoring", "resume")))

        if host and host.replay and host.replay.enabled:
            add(palette_mod.Row("Actions",
                                "Save the last %ds" % host.replay.seconds,
                                ("replay", "save")))
            add(palette_mod.Row("Actions",
                                "Disarm the buffer" if host.replay.armed
                                else "Arm the buffer",
                                ("replay", "arm")))

        add(palette_mod.Row("Actions", "Open recording folder", ("open", "recordings")))
        add(palette_mod.Row("Settings", "Open config.json", ("open", "config")))

        # Real games from the classifier - recency so recent ones rank first.
        try:
            snap = self._classifier.snapshot()
            for name in sorted(snap.get("games") or {}):
                add(palette_mod.Row("Games", name, ("game", name),
                                    hint="per-game profile"))
        except Exception:
            pass
        return rows

    def palette_search(self, query=""):
        """Filter/rank/group - all of it palette.py's, none of it ours."""
        rows = self._palette_rows()
        grouped = palette_mod.search(rows, query or "")
        out = []
        for group, items in grouped:
            out.append({
                "group": group,
                "rows": [{"label": r.label, "hint": r.hint,
                          "spans": list(r.spans or ()),
                          "action": list(r.action)} for r in items],
            })
        return {"groups": out, "total": palette_mod.count_all(rows, query or "")}

    def palette_run(self, action):
        """Execute one row. `action` is the [kind, arg] the row carried."""
        try:
            kind, arg = action[0], action[1]
        except (TypeError, IndexError):
            return {"ok": False, "error": "malformed action"}

        host = self._host
        if kind == "goto":
            self._goto_pane = arg
            return {"ok": True, "goto": arg}
        if kind == "transport" and host:
            (host._toggle_record if arg == "record" else host._toggle_pause)()
            return {"ok": True}
        # Host queue, like hero_action: pausing waits on the monitor's OBS
        # lock (held through a 15s readiness wait while OBS starts), and the
        # buffer calls are OBS requests with their own 5s timeouts.
        if kind == "monitoring" and host:
            host.call_soon(host.resume_monitoring if arg == "resume"
                           else host.pause_monitoring)
            return {"ok": True}
        if kind == "replay" and host:
            host.call_soon(host._save_replay if arg == "save"
                           else host.toggle_replay_arm)
            return {"ok": True}
        if kind == "open":
            (self.open_recording_root if arg == "recordings" else self.reveal_config)()
            return {"ok": True}
        if kind == "game":
            self._goto_pane = "games"
            return {"ok": True, "goto": "games", "select": arg}
        return {"ok": False, "error": "unknown action %r" % kind}

    # --- 7d: per-game profiles ------------------------------------------

    def profile_get(self, basename):
        """The saved profile for a game, plus what it would mean in practice."""
        try:
            prof = profiles_mod.for_game(self._classifier, basename) or {}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True, "basename": basename, "profile": prof,
                "summary": profiles_mod.summary(prof) if prof else "",
                "gb_per_hour": profiles_mod.estimated_gb_per_hour(
                    prof.get("bitrate_kbps")) if prof.get("bitrate_kbps") else None}

    def profile_save(self, basename, raw):
        """Sanitise then save. The scope guard in profiles.py runs on write."""
        try:
            clean = profiles_mod.sanitise(raw or {})
            profiles_mod.save(self._classifier, basename, clean)
        except Exception as exc:
            self._api_log("[Profiles] Save failed for %s: %s" % (basename, exc))
            return {"ok": False, "error": str(exc)}
        self._api_log("[Profiles] Saved profile for %s." % basename)
        return {"ok": True, "profile": clean,
                "summary": profiles_mod.summary(clean)}

    def reveal_config(self):
        path = CONFIG_FILE
        try:
            if os.path.isfile(path):
                subprocess_reveal(path)
            else:
                subprocess_reveal(os.path.dirname(path) or ".")
            return {"ok": True}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def consume_goto_pane(self):
        """One-shot pane switch. Two sources, in-memory first.

        The palette sets `_goto_pane` when a "Go to" row runs; tools/shoot.py
        writes shots/goto_pane.txt. Both are one-shot: read once, then cleared,
        so a switch never repeats on the next poll.
        """
        pending, self._goto_pane = self._goto_pane, None
        if pending:
            return {"pane": pending}

        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "shots", "goto_pane.txt")
        if getattr(sys, "frozen", False):
            return {"pane": None}
        if not os.path.isfile(path):
            return {"pane": None}
        try:
            with open(path, "r", encoding="utf-8") as f:
                raw = f.read().strip().lower()
            os.remove(path)
        except OSError:
            return {"pane": None}
        group = None
        pane = raw
        if ":" in raw:
            pane, group = raw.split(":", 1)
            pane, group = pane.strip(), group.strip()
        # "activity" is a page the window opens but dv.PANES does not list.
        if pane in ("dashboard", "clips", "games", "remote", "macropad",
                    "settings", "activity"):
            out = {"pane": pane}
            if group:
                out["group"] = group
            return out
        return {"pane": None}

    def open_recording_root(self):
        root = self.cfg.get("recording_root") or ""
        # Bounded: a recording root on a dead mapped drive blocks isdir 20-60s.
        if not root or not fsprobe.isdir_within(root):
            return {"ok": False, "error": "recording root missing"}
        try:
            subprocess_reveal(root)
            return {"ok": True}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def refresh_clips(self):
        """Force a rescan of recording_root (frame 2b Refresh)."""
        self._clips_scanned_at = 0.0
        self._ensure_clips_scan(force=True)
        return {"ok": True}

    def _cached_nas_root(self):
        """Offloader's last path or the configured root — never isdir()."""
        offloader = self._offloader()
        if offloader is not None:
            cached = getattr(offloader, "cached_root", None)
            if callable(cached):
                try:
                    root = (cached() or "").strip()
                    if root:
                        return root
                except Exception:
                    pass
        return self._clip_catalog.nas_root()

    def _resolved_nas_root(self):
        """Prefer Offloader's live root (LAN/remote auto); else any live candidate.

        Probes - workers only. The answer is kept for _bridge_nas_root().
        """
        preferred = ""
        offloader = self._offloader()
        if offloader is not None:
            try:
                preferred = (offloader.root or "").strip()
            except Exception:
                preferred = ""
        root = self._clip_catalog.resolve_active_root(preferred)
        self._nas_root_seen = root
        return root

    def _bridge_nas_root(self):
        """The root a worker last resolved, else _cached_nas_root(). Never probes.

        For click handlers on the JS bridge. Resolving live shells out to
        tailscale and timed-isdirs every share - seconds when the NAS is
        down. The clip helpers fed this root still try every candidate, so
        a stale pick only changes which mount is asked first.
        """
        return getattr(self, "_nas_root_seen", "") or self._cached_nas_root()

    def _nas_up_hint(self):
        """Offloader diagnose when available — never probes on the UI thread."""
        offloader = self._offloader()
        if offloader is None:
            return None
        try:
            return offloader.reachability(probe=False)
        except TypeError:
            try:
                return offloader.reachability()
            except Exception:
                return None
        except Exception:
            return None

    def _merge_clips(self, local_clips, nas_root=None):
        nas_root = nas_root or self._resolved_nas_root()
        reach = self._nas_up_hint()
        nas_up = self._clip_catalog.nas_online(nas_root, reachability=reach)
        return self._clip_catalog.merge_with_local(
            local_clips, nas_root=nas_root, nas_up=nas_up)

    def _offloader(self):
        if self._host and getattr(self._host, "monitor", None):
            return getattr(self._host.monitor, "offloader", None)
        if self._host:
            return getattr(self._host, "offloader", None)
        return None

    def _find_clip(self, path_or_rel):
        key = (path_or_rel or "").replace("\\", "/").strip()
        if not key:
            return None
        norm = os.path.normpath(path_or_rel) if path_or_rel else ""
        for c in self._clips_cache or []:
            if c.get("rel") == key or c.get("path") == norm:
                return c
            if c.get("nas_path") and os.path.normpath(c["nas_path"]) == norm:
                return c
        return None

    def reveal_clip(self, path):
        """Reveal local/cache file, or NAS path when reachable. Never fetches."""
        clip = self._find_clip(path)
        rel = (clip or {}).get("rel") or ""
        location = (clip or {}).get("location") or ""

        local = None
        if rel:
            local = (self._clip_catalog.local_path(rel)
                     or self._clip_catalog.cached_file(rel))
        if not local and location in ("local", "cached", ""):
            candidate = os.path.normpath(path or "")
            if candidate and os.path.isfile(candidate):
                local = candidate

        if local and os.path.isfile(local):
            try:
                subprocess_reveal(local)
                return {"ok": True, "where": "local"}
            except Exception as exc:
                return {"ok": False, "error": str(exc)}

        nas_root = self._bridge_nas_root()
        nas_path = (clip or {}).get("nas_path") or ""
        if not nas_path and rel:
            nas_path = self._clip_catalog.resolve_nas_path(rel, nas_root) or ""
        if nas_path and fsprobe.isfile_within(nas_path):
            try:
                subprocess_reveal(nas_path)
                return {"ok": True, "where": "nas"}
            except Exception as exc:
                return {"ok": False, "error": str(exc)}
        if location == "remote" or (rel and not local):
            if not self._clip_catalog.nas_online(
                    nas_root, reachability=self._nas_up_hint()):
                return {
                    "ok": False,
                    "error": (
                        "This clip lives on the NAS, which isn't reachable "
                        "right now. Open it once it's online to download a "
                        "temporary local copy."
                    ),
                }
            # Try every mount — stored path may be Z: while live root is UNC.
            found = self._clip_catalog.resolve_nas_path(rel, nas_root)
            if found:
                try:
                    subprocess_reveal(found)
                    return {"ok": True, "where": "nas"}
                except Exception as exc:
                    return {"ok": False, "error": str(exc)}
            return {"ok": False, "error": "Clip not found on the NAS."}
        return {"ok": False, "error": "clip not found"}

    def open_clip(self, path_or_rel):
        """Ensure a local/cache file exists, then open with the OS default player.

        Remote clips download into APP_DIR/clip_cache (re-evictable). Poll
        ``clip_fetch_status`` while ``state`` is ``downloading``.
        """
        clip = self._find_clip(path_or_rel)
        rel = (clip or {}).get("rel") or path_or_rel
        if not rel:
            return {"ok": False, "error": "clip not found"}
        key = rel
        if key in self._open_clip_busy:
            st = self._clip_catalog.fetch_status(rel)
            return {"ok": True, "started": True, "status": st}

        def work():
            self._open_clip_busy.add(key)
            try:
                result = self._clip_catalog.ensure_local(
                    rel, nas_root=self._resolved_nas_root())
                if not result.get("ok"):
                    return
                path = result.get("path") or ""
                if not path or not os.path.isfile(path):
                    return
                try:
                    subprocess_open(path)
                except OSError as exc:
                    self._clip_catalog._set_fetch(
                        rel, state="error",
                        error="Couldn't open player: %s" % exc)
                    self._api_log("[Clips] Open failed %s: %s" % (rel, exc))
                    return
                # Cache hit → ensure a list poster exists for next visit.
                try:
                    app_dir = self._clip_catalog._app_dir
                    if app_dir and not thumbs.have_poster(app_dir, rel):
                        if thumbs.extract_poster(app_dir, rel, path):
                            self._thumbs_added += 1
                except Exception:
                    pass
            finally:
                self._open_clip_busy.discard(key)

        # Fast path: already local/cached — open on this thread after ensure.
        local = self._clip_catalog.local_path(rel) if clip else None
        cached = self._clip_catalog.cached_file(rel) if clip else None
        if not local and not cached and clip and clip.get("location") == "local":
            p = clip.get("path") or ""
            if p and os.path.isfile(p):
                local = p
        if local or cached:
            # fetch=False: a corrupt cache (or one evicted since the check
            # above) would otherwise re-download right here on the bridge.
            result = self._clip_catalog.ensure_local(
                rel, nas_root=self._bridge_nas_root(), fetch=False)
            if result.get("needs_fetch"):
                local = cached = None
            elif not result.get("ok"):
                return result
        if local or cached:
            try:
                subprocess_open(result["path"])
            except OSError as exc:
                return {"ok": False, "error": "Couldn't open player: %s" % exc}
            return {"ok": True, "started": False, "path": result["path"],
                    "location": result.get("location"), "status":
                    self._clip_catalog.fetch_status(rel)}

        self._clip_catalog._set_fetch(
            rel, state="downloading", path="", error="")
        threading.Thread(target=work, daemon=True).start()
        return {
            "ok": True,
            "started": True,
            "status": self._clip_catalog.fetch_status(rel),
        }

    def clip_fetch_status(self, path_or_rel):
        clip = self._find_clip(path_or_rel)
        rel = (clip or {}).get("rel") or path_or_rel
        return self._clip_catalog.fetch_status(rel)

    def pause_clip_fetch(self, path_or_rel):
        clip = self._find_clip(path_or_rel)
        rel = (clip or {}).get("rel") or path_or_rel
        return self._clip_catalog.pause_fetch(rel)

    def resume_clip_fetch(self, path_or_rel):
        """Resume a paused download (same worker stays alive)."""
        clip = self._find_clip(path_or_rel)
        rel = (clip or {}).get("rel") or path_or_rel
        return self._clip_catalog.resume_fetch(rel)

    def cancel_clip_fetch(self, path_or_rel):
        clip = self._find_clip(path_or_rel)
        rel = (clip or {}).get("rel") or path_or_rel
        return self._clip_catalog.cancel_fetch(rel)

    def evict_clip_cache(self, path_or_rel=""):
        """Drop re-evictable cache bytes. Never touches NAS or recording_root."""
        if not path_or_rel:
            n = self._clip_catalog.evict_all()
            return {"ok": True, "evicted": n}
        clip = self._find_clip(path_or_rel)
        rel = (clip or {}).get("rel") or path_or_rel
        ok = self._clip_catalog.evict(rel)
        if ok and self._clips_cache is not None:
            self._clips_scanned_at = 0.0
            self._ensure_clips_scan(force=True)
        return {"ok": True, "evicted": 1 if ok else 0}

    def delete_clip(self, path, confirm=False, remove_index=False):
        """Manual delete with NAS-safe defaults.

        - Local file under recording_root: delete local only; keep index if a
          NAS copy is known (row becomes remote).
        - Cached only: evict cache; NAS untouched; index kept unless
          ``remove_index``.
        - Remote only: refuse NAS delete. With confirm+remove_index, drop the
          listing only — never deletes the NAS file from this API.
        """
        clip = self._find_clip(path)
        if clip is None:
            return {"ok": False, "error": "clip not found"}

        rel = clip["rel"]
        location = clip.get("location") or "local"
        local_path = self._clip_catalog.local_path(rel)
        if not local_path and location == "local" and clip.get("path"):
            p = os.path.normpath(clip["path"])
            if os.path.isfile(p):
                local_path = p
        cache_path = self._clip_catalog.cached_file(rel)
        nas_path = clip.get("nas_path") or self._clip_catalog.resolve_nas_path(
            rel, self._bridge_nas_root()) or ""

        pending = set()
        offloader = self._offloader()
        if offloader and offloader.enabled:
            try:
                pending = offloader.pending_paths()
            except Exception:
                pending = set()
        if local_path and local_path in pending:
            return {
                "ok": False,
                "refused": True,
                "message": (
                    "%s hasn't been copied to the NAS and verified yet.\n\n"
                    "Nebula won't delete a clip that has no second copy. It'll be "
                    "safe to remove once the offload queue has drained."
                ) % clip["name"],
            }

        # "Not in the queue" is not the same as "safely on the NAS": the queue
        # file can be empty because it was never queued (offload was off at
        # the time), or because a previous run lost it. With offloading on,
        # the local copy only goes once the indexed NAS copy is actually
        # there and the same size. Never probed unbounded on this thread.
        offload_on = bool(offloader and offloader.enabled)
        nas_proof = None
        if local_path and os.path.isfile(local_path):
            nas_proof = self._nas_copy_proof(local_path, nas_path)
            if offload_on and not nas_proof["ok"]:
                return {
                    "ok": False,
                    "refused": True,
                    "message": "%s: %s\n\nNebula won't delete a clip that has "
                               "no verified second copy." % (
                                   clip["name"], nas_proof["reason"]),
                }

        # Remote-only: never auto-delete NAS.
        if location == "remote" and not local_path and not cache_path:
            if not confirm:
                return {
                    "ok": False,
                    "need_confirm": True,
                    "policy": "index_only",
                    "rel": rel,
                    "size_label": _format_bytes(clip["size"]),
                    "message": (
                        "%s is only on the NAS.\n\n"
                        "Nebula will remove it from this list. The NAS file "
                        "will not be deleted."
                    ) % clip["name"],
                }
            if not remove_index:
                return {
                    "ok": False,
                    "refused": True,
                    "message": (
                        "Refusing to delete the NAS copy. Confirm removing "
                        "it from Nebula's list only."
                    ),
                }
            self._clip_catalog.remove_index_entry(rel)
            if self._clips_cache is not None:
                self._clips_cache = [
                    c for c in self._clips_cache if c.get("rel") != rel]
            self._api_log("[Manual] Removed from index (NAS untouched): %s" % rel)
            return {"ok": True, "removed": "index", "nas_deleted": False}

        # How the local file would go, decided before asking so the confirm
        # text tells the truth. Recycle Bin whenever the volume has one; a
        # hard delete only when a verified NAS copy exists (that is the
        # copy-verify-then-delete rule, same as the offloader's move mode);
        # otherwise refuse - Nebula has no third option that isn't "destroy
        # the only copy".
        via = None
        if local_path and os.path.isfile(local_path):
            if recycle.recyclable(local_path):
                via = "recycle"
            elif nas_proof and nas_proof["ok"]:
                via = "remove"
            else:
                return {
                    "ok": False,
                    "refused": True,
                    "message": (
                        "%s is on a drive with no Recycle Bin and has no "
                        "verified NAS copy.\n\nNebula won't permanently delete "
                        "the only copy of a recording."
                    ) % clip["name"],
                }

        if not confirm:
            if via == "recycle":
                how = "The local file goes to the Recycle Bin"
            elif via == "remove":
                how = "The local file is deleted (its NAS copy is verified)"
            else:
                how = "Only Nebula's cached copy is removed"
            return {
                "ok": False,
                "need_confirm": True,
                "policy": "local_or_cache",
                "rel": rel,
                "size_label": _format_bytes(clip["size"]),
                "location": location,
                "via": via,
                "message": "Delete local copy of %s?\n\n%s · %s. The NAS copy "
                           "(if any) is left alone." % (
                               rel, _format_bytes(clip["size"]), how),
            }

        deleted_local = False
        if via:
            try:
                if via == "recycle":
                    recycle.to_recycle_bin(local_path)
                else:
                    os.remove(local_path)
                deleted_local = True
            except (OSError, recycle.RecycleError) as exc:
                self._api_log("[Manual] Couldn't delete %s: %s" % (
                    clip["name"], exc))
                return {"ok": False, "error": str(exc)}
            root = self.cfg.get("recording_root") or ""
            thumbs.purge(root, local_path)
            self._clip_durations.pop(local_path, None)
            self._thumb_data_cache.pop(local_path, None)

        if cache_path:
            self._clip_catalog.evict(rel)

        # Keep index when a NAS copy is known so the row becomes remote.
        if nas_path or self._clip_catalog.get(rel):
            if nas_path:
                entry = self._clip_catalog.get(rel) or {}
                self._clip_catalog.upsert(
                    game=clip["game"], name=clip["name"],
                    size=clip.get("size") or entry.get("size") or 0,
                    mtime=clip.get("mtime") or entry.get("mtime") or 0,
                    sha256=entry.get("sha256") or "",
                    nas_path=nas_path,
                    offloaded_at=entry.get("offloaded_at"),
                )
            if remove_index and not nas_path:
                self._clip_catalog.remove_index_entry(rel)
        elif remove_index:
            self._clip_catalog.remove_index_entry(rel)

        if self._clips_cache is not None:
            # Rescan merge on next panel read; drop local path immediately.
            self._clips_scanned_at = 0.0
            self._ensure_clips_scan(force=True)

        what = {"recycle": "Recycled local", "remove": "Deleted local"}.get(
            via, "Evicted cache for")
        self._api_log("[Manual] %s %s (NAS untouched)" % (what, rel))
        return {
            "ok": True,
            "deleted_local": deleted_local,
            "via": via,
            "nas_deleted": False,
        }

    def _nas_copy_proof(self, local_path, nas_path):
        """Is there a verified second copy of ``local_path`` on the NAS?

        ``{"ok": bool, "reason": str}``. Proof means: the index names a NAS
        path, that file answers within the probe timeout, and its size
        matches the local file. Anything less - no index entry, NAS not
        answering, size differs - is a reason to refuse, spelled out so the
        user knows which one it was.
        """
        if not nas_path:
            return {"ok": False,
                    "reason": "no NAS copy is recorded for this clip"}
        try:
            local_size = os.path.getsize(local_path)
        except OSError as exc:
            return {"ok": False, "reason": "can't read the local file (%s)" % exc}
        remote_size = fsprobe.filesize_within(nas_path)
        if remote_size is None:
            return {"ok": False,
                    "reason": "the NAS copy isn't reachable right now"}
        if remote_size != local_size:
            return {"ok": False,
                    "reason": "the NAS copy is a different size (%s vs %s)" % (
                        _format_bytes(remote_size), _format_bytes(local_size))}
        return {"ok": True, "reason": ""}

    # --- Games (frame 2d) ----------------------------------------------

    def _games(self):
        """Fresh Games payload, also stored as what snapshot() serves next."""
        value = self._build_games()
        self._swr_put("games", value)
        return value

    def _icon_url(self, basename, display_name):
        """app_icons.data_url, kept per row and keyed on the learned exe path.

        app_icons' own memo holds 128 and a real games.json has hundreds of
        apps, so walking the list every poll evicted it every poll."""
        cache = getattr(self, "_icon_urls", None)
        if cache is None:
            cache = self._icon_urls = {}
        key = ((basename or "").lower(), display_name or "",
               app_icons.known_path(basename))
        url = cache.get(key)
        if url is None:
            url = app_icons.data_url(basename, display_name)
            if len(cache) >= self.ICON_URL_CAP:
                cache.clear()
            cache[key] = url
        return url

    def _games_here(self):
        """{name key: when it was last played} for this person's own games.

        Everybody pulls the same shared list of known games, so being on the
        list doesn't mean this person has the game. Installed through Steam or
        played with Nebula running does. Games with clips are added by the page.
        """
        from obsauto import steam_scanner
        here = {}
        try:
            for app in steam_scanner.scan_app_manifests().values():
                here[art_store._norm_name(app["name"])] = app.get("last_played") or 0
            for row in session_log.read():
                if row.get("game"):
                    key = art_store._norm_name(row["game"])
                    here[key] = max(here.get(key, 0), int(row.get("ts") or 0))
        except Exception as exc:
            self._api_log("[Games] Couldn't tell which games are yours: %s" % exc)
        return here

    def _build_games(self):
        snap = self._classifier.snapshot()
        games_raw, non_raw = snap.get("games", {}), snap.get("non_games", {})
        by_name = {}
        for key, value in games_raw.items():
            if isinstance(value, dict):
                name = value.get("display_name") or key
                source = value.get("source", "")
                appid = value.get("appid") or value.get("steam_appid") or ""
            else:
                name, source, appid = key, "", ""
            entry = by_name.setdefault(name, {"exes": [], "source": source,
                                              "appid": str(appid or "")})
            entry["exes"].append(key)
            if source != "shared":
                entry["source"] = source    # one they added themselves counts
            if not entry["appid"] and appid:
                entry["appid"] = str(appid)

        games = []
        here = self._games_here()
        default_capture = "record"
        raw_default = (self.cfg.get("default_capture_mode") or "record").strip().lower()
        if raw_default in ("record", "buffer", "both"):
            default_capture = raw_default
        for name in sorted(by_name, key=str.lower):
            e = by_name[name]
            capture = ""
            for exe in e["exes"]:
                info = games_raw.get(exe)
                if isinstance(info, dict) and info.get("capture") in (
                        "record", "buffer", "both"):
                    capture = info["capture"]
                    break
            games.append({
                "name": name,
                "exes": e["exes"],
                "meta": e["appid"] or e["source"] or e["exes"][0],
                "icon": self._icon_url(e["exes"][0], name),
                "capture": capture,
                "mine": e["source"] != "shared" or art_store._norm_name(name) in here,
                "played": here.get(art_store._norm_name(name), 0),
            })

        keep = {p.lower() for p in self.cfg.get("keep_alive_audio_processes", [])}
        non_games = []
        for basename in sorted(non_raw, key=str.lower):
            non_games.append({
                "name": basename,
                "meta": "keep-alive" if basename.lower() in keep else "",
                "icon": self._icon_url(basename, basename),
            })

        pending = []
        with self._classifier._lock:
            for key, (basenames, suggested) in self._classifier._pending_manual.items():
                pending.append({
                    "key": key,
                    "name": suggested or key,
                    "basenames": list(basenames),
                    "sub": "%s · awaiting classification" % (
                        ", ".join(basenames[:3]) + (
                            " +%d" % (len(basenames) - 3) if len(basenames) > 3 else "")
                    ),
                })

        synced = bool(self._gamesync and self._gamesync.enabled)
        foot = "Stored in games.json · this machine only"
        if synced and hasattr(self._gamesync, "status_label"):
            foot = "Stored in games.json · %s" % self._gamesync.status_label()
        elif synced:
            foot = "Stored in games.json · shared via GitHub"
        foot = "%s · rename changes future folders only" % foot
        return {
            "pending": pending,
            "games": games,
            "non_games": non_games,
            "default_capture": default_capture,
            "foot_games": foot,
            "foot_non": "Right-click a row to move it back to Games.",
        }

    def rename_game(self, name_or_basename, new_display_name):
        """Update display_name for a known game (future recording folders)."""
        needle = (name_or_basename or "").strip()
        new_name = (new_display_name or "").strip()
        if not needle:
            return {"ok": False, "error": "empty key"}
        if not new_name:
            return {"ok": False, "error": "empty display name"}
        from obsauto.monitor import sanitize_folder_name
        # The sanitiser never returns empty - it returns "Unknown" for names
        # that cannot be a folder ("..", ".", "???"). A rename that would
        # silently file every future clip under Unknown is not a rename.
        if sanitize_folder_name(new_name) == "Unknown" and new_name != "Unknown":
            return {"ok": False, "error": "name is not a usable folder name"}

        snap = self._classifier.snapshot()
        games = snap.get("games") or {}
        targets = []
        for key, value in games.items():
            if key.lower() == needle.lower():
                targets.append(key)
                continue
            if isinstance(value, dict):
                dn = value.get("display_name") or key
            else:
                dn = key
            if dn == needle:
                targets.append(key)
        if not targets:
            return {"ok": False, "error": "game not found"}

        for key in targets:
            if not self._classifier.set_display_name(key, new_name):
                return {"ok": False, "error": "could not rename %s" % key}
        self._api_log("[Games] Renamed %s -> %s" % (", ".join(targets), new_name))
        return {"ok": True, "name": new_name, "exes": targets,
                "games": self._games()}

    def classify_pending(self, key, is_game, display_name=None):
        key = (key or "").strip()
        item = self._classifier.pop_pending_item(key)
        if not item:
            return {"ok": False, "error": "nothing pending under that key"}
        basenames, suggested = item
        name = (display_name or "").strip() or suggested or (
            basenames[0] if basenames else key)
        self._classifier.resolve_review(basenames, bool(is_game),
                                        display_name=name)
        self._classifier.finish_review(key)
        return {"ok": True, "games": self._games()}

    def promote_non_game(self, basename, display_name=None):
        basename = (basename or "").strip().lower()
        if not basename:
            return {"ok": False, "error": "empty"}
        display = (display_name or "").strip() or os.path.splitext(basename)[0]
        self._classifier.mark_game(basename, display, source="manual")
        return {"ok": True, "games": self._games()}

    def set_game_capture(self, basename, mode):
        """Per-game launch behaviour. Blank mode follows the settings default."""
        from obsauto.classifier import CAPTURE_MODES

        mode = (mode or "").strip().lower()
        if mode in ("", "default"):
            stored = None
        elif mode in CAPTURE_MODES:
            stored = mode
        else:
            return {"ok": False, "error": "must be recording, buffer, or both"}
        needle = (basename or "").strip().lower()
        games = (self._classifier.snapshot().get("games") or {})
        entry = games.get(needle)
        if not isinstance(entry, dict):
            return {"ok": False, "error": "not a game"}
        name = (entry.get("display_name") or "").strip().lower()
        targets = {needle}
        if name:
            for key, info in games.items():
                if (isinstance(info, dict)
                        and (info.get("display_name") or "").strip().lower() == name):
                    targets.add(key)
        for key in targets:
            self._classifier.set_capture(key, stored)
        return {"ok": True, "games": self._games()}

    def rescan_steam(self):
        """Kick a Steam rescan on a worker. Returns immediately."""
        def work():
            try:
                self._classifier.refresh_steam_index()
                self._classifier.register_all_steam_games()
            except Exception as exc:
                self._api_log("[Steam] Rescan failed: %s" % exc)
        threading.Thread(target=work, daemon=True).start()
        return {"ok": True, "started": True}

    def _ribbon(self):
        """7b, as a fraction of the day. The block geometry is the only thing
        computed here; the spans themselves are session_log's."""
        now = time.time()
        start = session_log.day_start()
        day = 86400.0
        spans = [s for s in session_log.spans() if (s["end"] or now) >= start]
        # Same trap as _obs(): a span's `live` flag means "no rec_stop was
        # seen", which an abandoned span satisfies forever. Painting the ember
        # pulse from it made the ribbon glow for a recording that had already
        # been killed. Nothing is live until step 2 can ask OBS.
        recording = self._host and self._host.tray_status()["state"] == "recording"
        blocks = []
        for s in spans:
            a = max(s["start"], start)
            b = min(s["end"] or now, start + day)
            if b <= a:
                continue
            # The bar's geometry stays wall clock - it answers *when* you
            # were in a session. The duration does not: it is what OBS
            # actually wrote, so a span left paused does not read back as
            # footage. That is why a block's label can be shorter than the
            # block looks.
            blocks.append({"game": s["game"],
                           "live": bool(recording and s is spans[-1]),
                           "duration_s": session_log.span_recorded_seconds(
                               s, now=now, window=(a, b)),
                           # Clock labels, so a span can say when it was
                           # without the reader converting a percentage of a
                           # day back into a time in their head.
                           "start_label": time.strftime("%H:%M", time.localtime(a)),
                           "end_label": time.strftime("%H:%M", time.localtime(b)),
                           "start_pct": (a - start) / day,
                           "width_pct": (b - a) / day})
        total = sum(b["duration_s"] for b in blocks)

        # What was actually recorded, biggest first. The bar shows *when*; this
        # is the part that answers *what*, which previously lived only in a
        # native tooltip one span at a time.
        per_game = {}
        for b in blocks:
            name = b["game"] or "unknown"
            row = per_game.setdefault(name, {"game": name, "seconds": 0.0, "count": 0})
            row["seconds"] += b["duration_s"]
            row["count"] += 1
        by_game = sorted(per_game.values(), key=lambda r: -r["seconds"])

        axis = ["00:00", "06:00", "12:00", "18:00", "24:00"]
        return {"spans": blocks, "total_s": total, "axis": axis,
                "by_game": by_game,
                # Where "now" is in the day, so the empty half of the track
                # reads as "not yet" rather than "nothing happened".
                "now_pct": max(0.0, min(1.0, (now - start) / day)),
                "hour_marks": [h / 24.0 for h in range(3, 24, 3)]}

    CLIP_LIST_CAP = 400

    def _seed_clips_from_index(self):
        """Publish index-only rows immediately (no NAS walk, no local scan)."""
        if self._clips_cache is not None:
            return
        try:
            # Index only — never isdir() NAS/SMB on this thread. A dead
            # mapped drive hangs 20–60s and freezes first paint / tray restore.
            self._clips_cache = self._clip_catalog.merge_with_local(
                [], nas_root="", nas_up=False)
            self._clips_root = self.cfg.get("recording_root") or ""
            self._clips_error = None
        except Exception as exc:
            self._api_log("[Clips] Index seed failed: %s" % exc)

    def _ensure_clips_scan(self, force=False):
        """Background scan — never block snapshot()."""
        self._seed_clips_from_index()
        if self._clips_scan_busy:
            if force:
                self._clips_dirty = True
            return
        age = time.time() - self._clips_scanned_at
        if not force and not getattr(self, "_clips_dirty", True) and age < 300:
            # Still allow a quiet NAS reconcile in the background.
            self._schedule_nas_backfill(force=False)
            return
        self._clips_scan_busy = True
        # An invalidation during this scan replaces its token with True.
        scan_token = self._clips_dirty = object()

        def worker():
            try:
                self._scan_clips(force=force)
                if self._clips_dirty is scan_token:
                    self._clips_dirty = False
            finally:
                self._clips_scanned_at = time.time()
                self._clips_scan_busy = False

        threading.Thread(target=worker, daemon=True).start()

    def _scan_clips(self, force=False):
        """Fast path: local disk + durable index. NAS tree walk is async."""
        root = self.cfg.get("recording_root") or ""
        local_clips, error = [], None
        try:
            if root and os.path.isdir(root):
                for game in sorted(os.listdir(root)):
                    folder = os.path.join(root, game)
                    if not os.path.isdir(folder) or game.startswith("."):
                        continue
                    with os.scandir(folder) as inner:
                        for f in inner:
                            if not (f.is_file()
                                    and f.name.lower().endswith(VIDEO_EXT)):
                                continue
                            if f.name.endswith(".part"):
                                continue
                            st = f.stat()
                            local_clips.append({
                                "game": game,
                                "name": f.name,
                                "path": f.path,
                                "rel": "%s/%s" % (game, f.name),
                                "size": st.st_size,
                                "mtime": st.st_mtime,
                            })
        except Exception as exc:
            error = exc

        nas_root = self._resolved_nas_root()
        try:
            clips = self._merge_clips(local_clips, nas_root=nas_root)
        except Exception as exc:
            self._api_log("[Clips] Catalog merge failed: %s" % exc)
            clips = []
            for raw in local_clips:
                row = dict(raw)
                row["location"] = "local"
                row["availability"] = "online"
                row["nas_path"] = ""
                row["sha256"] = ""
                row["offloaded_at"] = 0.0
                clips.append(row)
            if error is None:
                error = exc

        self._clips_cache = clips
        self._clips_error = error
        self._clips_root = root
        # Local clips: full 4-frame thumbs under recording_root.
        # Remote/cached: one APP_DIR poster (from NAS path or cached file).
        thumb_src = [
            c for c in clips
            if c.get("location") == "local" and c.get("path")
            and os.path.isfile(c["path"])
        ]
        self._queue_thumb_work(thumb_src, root)
        self._queue_poster_work(clips)
        # Reconcile index with NAS in the background — never blocks the list.
        # Not forced unless the user asked for this scan: the pane re-scans
        # every 30s on its own, and forcing here walked the whole share (and
        # wrote an activity line) every time.
        self._schedule_nas_backfill(force=force)

    def _schedule_nas_backfill(self, force=False):
        """Walk NAS into the index off the list path.

        snapshot() reaches this on the JS-bridge thread, so only config is
        read here. Resolving the root is not cheap: offloader.root shells out
        to tailscale and timed-isdirs up to three shares, then
        resolve_active_root probes each candidate again - 2s apiece when the
        NAS is down, which froze the window every five minutes.
        """
        if self._clips_backfill_busy:
            return
        age = time.time() - self._clips_backfill_at
        if not force and age < 300:
            return
        if not self._clip_catalog.candidate_nas_roots():
            return
        self._clips_backfill_busy = True

        def worker():
            try:
                nas_root = self._resolved_nas_root()
                if not nas_root:
                    return
                result = self._clip_catalog.backfill_from_nas(nas_root)
                if result.get("ok") and int(result.get("added") or 0) > 0:
                    # Re-merge so new index rows appear without a full local rescan.
                    local = [
                        c for c in (self._clips_cache or [])
                        if c.get("location") == "local" and c.get("path")
                    ]
                    # Prefer a fresh local scan payload shape.
                    local_rows = [{
                        "game": c["game"], "name": c["name"], "path": c["path"],
                        "rel": c["rel"], "size": c["size"], "mtime": c["mtime"],
                    } for c in local]
                    try:
                        self._clips_cache = self._merge_clips(
                            local_rows, nas_root=nas_root)
                    except Exception as exc:
                        self._api_log("[Clips] Post-backfill merge failed: %s" % exc)
                    self._queue_poster_work(self._clips_cache or [])
            except Exception as exc:
                self._api_log("[Clips] NAS backfill failed: %s" % exc)
            finally:
                self._clips_backfill_busy = False
                self._clips_backfill_at = time.time()

        threading.Thread(target=worker, daemon=True).start()

    def _queue_thumb_work(self, clips, root_dir):
        """Single-flight backfill for Length + thumbnails (7f)."""
        if not thumbs.available() or not clips:
            return
        if self._thumb_scan_busy:
            return
        self._thumb_scan_busy = True
        newest = sorted(clips, key=lambda c: -c["mtime"])[:40]

        def worker():
            try:
                for clip in newest:
                    path = clip["path"]
                    if path not in self._clip_durations:
                        seconds = thumbs.duration_of(path)
                        if seconds:
                            self._clip_durations[path] = seconds
                    if not thumbs.have_frames(root_dir, path):
                        dur = self._clip_durations.get(path)
                        if thumbs.extract(root_dir, path, duration=dur):
                            self._thumbs_added += 1
            finally:
                self._thumb_scan_busy = False

        threading.Thread(target=worker, daemon=True).start()

    def _queue_poster_work(self, clips):
        """Pull mid-frame posters for remote/cached rows without full download."""
        if not thumbs.available() or not clips:
            return
        if getattr(self, "_poster_scan_busy", False):
            return
        app_dir = getattr(self._clip_catalog, "_app_dir", None)
        if not app_dir:
            return
        candidates = []
        for c in clips:
            loc = c.get("location") or "local"
            if loc == "local" or c.get("availability") == "offline":
                continue
            rel = c.get("rel") or ""
            if not rel:
                continue
            src = ""
            if loc == "cached":
                src = c.get("path") or self._clip_catalog.cache_path(rel)
            src = src or c.get("nas_path")
            if src:
                candidates.append((c.get("mtime", 0), rel, src))
        newest = []
        probes = 0
        for mtime, rel, src in sorted(candidates, key=lambda item: item[0], reverse=True):
            if thumbs.have_poster(app_dir, rel) and not self._needs_length(mtime, rel, src):
                continue
            probes += 1
            if os.path.isfile(src):
                newest.append((rel, src))
            if len(newest) == 8 or probes == 24:
                break
        if not newest:
            return
        self._poster_scan_busy = True

        def worker():
            try:
                for rel, src in newest:
                    seconds = self._clip_durations.get(src)
                    if not seconds:
                        seconds = thumbs.duration_of(src)
                        self._clip_durations[rel] = seconds or None
                        if seconds:
                            self._clip_durations[src] = seconds
                    if thumbs.have_poster(app_dir, rel):
                        self._thumbs_added += bool(seconds)
                    elif thumbs.extract_poster(app_dir, rel, src, duration=seconds):
                        self._thumbs_added += 1
            finally:
                self._poster_scan_busy = False

        threading.Thread(target=worker, daemon=True).start()

    def _needs_length(self, mtime, rel, src):
        """Today's clips need a length for the line on the Clips page. Lengths
        are only kept in memory, so ask once more after a restart."""
        return (mtime >= session_log.day_start() and rel not in self._clip_durations
                and not self._clip_durations.get(src))

    def _clips_panel(self):
        self._seed_clips_from_index()
        self._ensure_clips_scan()
        cache = self._clips_cache
        revision, thumbs_revision = self._clips_revisions(cache)
        panel = self._build_clips_panel(cache, True)
        return dict(panel, revision=revision, thumbs_revision=thumbs_revision)

    def _build_clips_panel(self, cache, include_rows):
        min_clip = int(self.cfg.get("min_clip_seconds") or 10)
        note = (
            "Clips under min_clip_seconds (%ds) are deleted automatically "
            "and never listed here." % min_clip)
        root = self._clips_root or self.cfg.get("recording_root") or ""
        indexing = bool(getattr(self, "_clips_backfill_busy", False))
        if cache is None:
            return {
                "scanning": True,
                "indexing": indexing,
                "root": root,
                "error": None,
                "clips": [],
                "games": [],
                "summary": {"count": 0, "total_bytes": 0, "total_label": ""},
                "min_clip_note": note,
                "ffmpeg": thumbs.available(),
                "nas_configured": bool(self._cached_nas_root()),
            }
        if self._clips_error is not None:
            return {
                "scanning": False,
                "root": root,
                "error": str(self._clips_error),
                "clips": [],
                "games": [],
                "summary": {"count": 0, "total_bytes": 0, "total_label": ""},
                "min_clip_note": note,
                "ffmpeg": thumbs.available(),
            }

        nas_root = self._cached_nas_root()
        reach = self._nas_up_hint()
        known = ClipCatalog.online_from_reachability(reach)
        nas_online = bool(known)
        # Seed often runs before Offloader attaches and only sees a dead Z:
        # mapping. When any live root (or Offloader) says online, restamp
        # Offline badges without waiting for the 30s rescan timer.
        if include_rows and cache:
            for c in cache:
                if c.get("location") != "remote":
                    continue
                c["availability"] = "online" if nas_online else "offline"

        ranked = sorted(cache, key=lambda c: -c.get("mtime", 0))
        capped = ranked[: self.CLIP_LIST_CAP]
        clips = []
        app_dir = getattr(self._clip_catalog, "_app_dir", None)
        for raw in capped if include_rows else ():
            path = raw.get("path") or ""
            loc = raw.get("location") or "local"
            rel = raw["rel"]
            thumb = ""
            seconds = None
            if loc == "local" and path:
                thumb = self._thumb_data_url(root, path)
                seconds = self._clip_durations.get(path)
            else:
                # Prefer APP_DIR poster; fall back to leftover local 4-frame
                # cache keyed by stem (survives move-mode offload).
                thumb = self._poster_data_url(app_dir, rel)
                if not thumb and root:
                    ghost = os.path.join(root, *rel.split("/"))
                    thumb = self._thumb_data_url(root, ghost)
                seconds = (
                    self._clip_durations.get(rel)
                    or self._clip_durations.get(path)
                    or self._clip_durations.get(raw.get("nas_path") or "")
                )
            clips.append({
                "path": path,
                "rel": rel,
                "game": raw["game"],
                "name": raw["name"],
                "title": os.path.splitext(raw["name"])[0],
                "size_bytes": raw["size"],
                "size_label": _format_bytes(raw["size"]),
                "mtime": raw["mtime"],
                "recorded": _recorded_label(raw["mtime"]),
                "length": _length_label(seconds),
                "initials": _initials(raw["game"]),
                "thumb": thumb,
                "location": loc,
                "availability": raw.get("availability") or "online",
                "nas_path": raw.get("nas_path") or "",
            })

        counts = {}
        for c in capped:
            counts[c["game"]] = counts.get(c["game"], 0) + 1
        games = [{"key": "", "name": "All clips", "count": len(capped)}]
        for game, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0].lower())):
            games.append({"key": game, "name": game, "count": n})

        total = sum(c["size"] for c in capped)
        remote_n = sum(1 for c in capped if (c.get("location") or "") == "remote")
        local_n = sum(1 for c in capped if (c.get("location") or "") == "local")
        cached_n = sum(1 for c in capped if (c.get("location") or "") == "cached")
        # Honest empty guidance — especially when everything was offloaded.
        if not capped:
            if nas_root and not nas_online:
                empty_kind = "nas_offline"
                empty_title = "No local clips — NAS is offline"
                empty_body = (
                    "Offloaded clips stay listed when indexed. "
                    "Reconnect the NAS, then Refresh to reconcile."
                )
            elif nas_root:
                empty_kind = "empty_indexed"
                empty_title = "No clips yet"
                empty_body = (
                    "Offloaded clips appear here once indexed. "
                    "Use Sync / Refresh when the NAS is up."
                )
            else:
                empty_kind = "empty_local"
                empty_title = "No clips yet"
                empty_body = note
        else:
            empty_kind = ""
            empty_title = ""
            empty_body = ""
        return {
            "scanning": False,
            "root": root,
            "error": None,
            "clips": clips,
            "games": games,
            "summary": {
                "count": len(capped),
                "total_bytes": total,
                "total_label": _format_bytes(total),
                "local": local_n,
                "remote": remote_n,
                "cached": cached_n,
            },
            "min_clip_note": note,
            "ffmpeg": thumbs.available(),
            "capped": len(cache) > self.CLIP_LIST_CAP,
            "cap": self.CLIP_LIST_CAP,
            "nas_online": nas_online,
            "nas_configured": bool(nas_root),
            "indexing": indexing,
            "empty_kind": empty_kind,
            "empty_title": empty_title,
            "empty_body": empty_body,
            "empty_hint": (
                "Refresh when the NAS is up · Sync from Settings → Offload"
                if nas_root else
                "Play a game and the clip shows up here."
            ),
            "delete_policy": (
                "Local deletes use the Recycle Bin when the drive has one. "
                "A permanent local delete only happens after a verified NAS "
                "copy. NAS-only rows can leave this list; the NAS file stays."
                if nas_root else
                "Deletes go to the Recycle Bin when the drive has one. "
                "Nebula won't erase the only copy of a recording."
            ),
        }

    def _thumb_data_url(self, root, clip_path):
        """WebView2 blocks cross-path file:// loads — inline the frame instead."""
        clip_path = os.path.normpath(clip_path)
        cached = self._thumb_data_cache.get(clip_path)
        if cached is not None:
            return cached
        if not root or not thumbs.have_frames(root, clip_path):
            return ""
        frame = thumbs.frame_paths(root, clip_path)[thumbs.DEFAULT_FRAME]
        if not os.path.isfile(frame):
            return ""
        try:
            with open(frame, "rb") as f:
                data = base64.b64encode(f.read()).decode("ascii")
        except OSError:
            return ""
        url = "data:image/webp;base64," + data
        self._thumb_data_cache[clip_path] = url
        return url

    def _poster_data_url(self, app_dir, rel):
        if not app_dir or not rel:
            return ""
        key = "poster:" + rel
        cached = self._thumb_data_cache.get(key)
        if cached is not None:
            return cached
        frame = thumbs.poster_path(app_dir, rel)
        if not frame or not os.path.isfile(frame):
            return ""
        try:
            with open(frame, "rb") as f:
                data = base64.b64encode(f.read()).decode("ascii")
        except OSError:
            return ""
        url = "data:image/webp;base64," + data
        self._thumb_data_cache[key] = url
        return url

    def _forecast(self):
        root = self.cfg.get("recording_root") or "C:/"
        drive = os.path.splitdrive(os.path.abspath(root))[0] + os.sep
        try:
            usage = psutil.disk_usage(drive)
        except OSError:
            return {"label": "drive unavailable", "rate": drive, "used_pct": 0}
        f = forecast_mod.forecast(usage.free, usage.total)
        # `ready` is False until three days of activity. The spec shows a
        # distinct state for that rather than a first-day guess, so honour it.
        if f["ready"]:
            label = forecast_mod.days_left_label(f["days_left"]) + " left"
            rate = "%.1f GB free · %.1f GB/h" % (usage.free / 1073741824.0, f["gb_per_hour"])
        else:
            label = "Not enough history"
            need = f["days_needed"]
            rate = "%.1f GB free · %d more day%s" % (
                usage.free / 1073741824.0, need, "" if need == 1 else "s")
        return {"label": label, "rate": rate,
                "used_pct": usage.used / float(usage.total or 1)}


_SWR_INIT_LOCK = threading.Lock()


def _version_facts():
    from obsauto import updater as updater_mod
    from obsauto.version import version_info
    return version_info(), updater_mod.source_checkout_root()


def _slow_sections(timings, limit=4):
    """'games 612 ms, remote 140 ms' — the sections that ate a slow snapshot."""
    ranked = sorted(timings.items(), key=lambda kv: -kv[1])
    shown = ["%s %.0f ms" % (name, ms) for name, ms in ranked[:limit] if ms >= 1]
    return ", ".join(shown) or "no single section (bridge or GIL contention)"


def _settings_display(field, value):
    if field.kind == "bool":
        return "on" if value else "off"
    # A stored value the menu no longer offers (an old "aurora" motion, say)
    # shows as the default, which is what appearance() uses for it.
    if field.group == "appearance" and field.kind == "choice" and value not in field.choices:
        value = DEFAULTS[field.key]
    rendered = settings_spec.render(field, value)
    if field.key.endswith("_seconds") and rendered != "":
        return "%s s" % rendered
    return rendered


def _split_log_tag(message):
    """'[OBS] Recording started' -> ('OBS', 'Recording started')."""
    message = (message or "").strip()
    if message.startswith("[") and "]" in message:
        tag, _, rest = message[1:].partition("]")
        return tag.strip(), rest.strip()
    return "", message


def _tail_log_file(n=80):
    """Fallback when the host buffer is empty (fresh process, no tray events)."""
    path = LOG_FILE
    if not os.path.isfile(path):
        return []
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            lines = f.readlines()[-n:]
    except OSError:
        return []
    out = []
    for line in lines:
        line = line.rstrip("\n")
        # Formatter: "%Y-%m-%d %H:%M:%S message"
        ts = time.time()
        msg = line
        if len(line) >= 19 and line[4] == "-" and line[10] == " ":
            try:
                ts = time.mktime(time.strptime(line[:19], "%Y-%m-%d %H:%M:%S"))
                msg = line[20:]
            except ValueError:
                pass
        out.append((ts, msg))
    return out


def subprocess_reveal(path):
    """Explorer select-if-file / open-if-dir, without blocking the UI thread."""
    import subprocess
    path = os.path.normpath(path)
    if os.path.isfile(path):
        subprocess.Popen(["explorer", "/select,", path])
    else:
        subprocess.Popen(["explorer", path])


def subprocess_open(path):
    """Open a file with its shell association from any thread.

    ``os.startfile`` talks to COM and frequently raises
    ``WinError -2146959355`` (CO_E_SERVER_EXEC_FAILURE) when called off the
    UI thread — exactly the path clip downloads finish on. ``cmd /c start``
    and ``ShellExecuteW`` avoid that apartment trap.
    """
    import subprocess
    path = os.path.normpath(path)
    if not os.path.isfile(path):
        raise FileNotFoundError(path)
    try:
        size = os.path.getsize(path)
    except OSError as exc:
        raise OSError("Can't read cached clip: %s" % exc) from exc
    if size <= 0:
        raise OSError("Cached clip is empty — try downloading again.")

    # 1) ShellExecuteW — works when the default player COM server is healthy.
    try:
        import ctypes
        rc = int(ctypes.windll.shell32.ShellExecuteW(
            None, "open", path, None, os.path.dirname(path) or None, 1))
        # Per MSDN: return value > 32 means success.
        if rc > 32:
            return
    except Exception:
        pass

    # 2) cmd start — empty title arg is required when the path is quoted.
    #    Runs out-of-process, so it does not care which thread we are on.
    try:
        subprocess.Popen(
            ["cmd", "/c", "start", "", path],
            close_fds=True,
        )
        return
    except OSError:
        pass

    # 3) Last resort: reveal in Explorer so the user can open manually.
    subprocess_reveal(path)
    raise OSError(
        "Couldn't launch the default player for this clip. "
        "It is selected in Explorer — open it from there."
    )


def _format_bytes(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return "%.0f %s" % (n, unit) if unit == "B" else "%.1f %s" % (n, unit)
        n /= 1024.0
    return "%.1f GB" % n


def _initials(name):
    words = [w for w in re.split(r"[\s_\-]+", name or "") if w]
    return ("".join(w[0] for w in words[:2]) or (name or "")[:2]).upper()


def _recorded_label(mtime):
    now = time.time()
    delta = now - mtime
    if delta < 3600:
        return "%d min ago" % max(1, int(delta // 60))
    today = time.localtime(now)
    when = time.localtime(mtime)
    if (when.tm_year, when.tm_yday) == (today.tm_year, today.tm_yday):
        return time.strftime("Today %H:%M", when)
    if delta < 86400 * 2:
        return "Yesterday"
    if delta < 86400 * 7:
        return time.strftime("%a", when)
    return time.strftime("%d %b", when)


def _length_label(seconds):
    if not seconds:
        return ""
    hours, rem = divmod(int(seconds), 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return "%d:%02d:%02d" % (hours, minutes, secs)
    return "%d:%02d" % (minutes, secs)


def _hm(seconds):
    seconds = int(seconds)
    h, m = seconds // 3600, (seconds % 3600) // 60
    return "%dh %02dm" % (h, m) if h else "%dm" % m


def _ago(seconds):
    seconds = int(seconds)
    if seconds < 3600:
        return "%dm" % (seconds // 60)
    if seconds < 86400:
        return "%dh" % (seconds // 3600)
    return "%dd" % (seconds // 86400)


def _set_dpi_awareness():
    """Per-monitor-v2 if the OS has it, else v1, else the ancient system flag.

    Returns the level that took, for the log - "which awareness am I actually
    running at" is the first question worth asking when a window misbehaves
    across monitors, and it is otherwise invisible.
    """
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2. Win10 1703+.
        # The context is a HANDLE, so -4 has to be pointer-sized: passing a
        # bare Python int marshals as 32-bit and the call just fails, silently
        # dropping us to v1.
        fn = ctypes.windll.user32.SetProcessDpiAwarenessContext
        fn.argtypes = [ctypes.c_void_p]
        fn.restype = ctypes.c_bool
        if fn(ctypes.c_void_p(-4)):
            return "per-monitor-v2"
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return "per-monitor-v1"
    except Exception:
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
        return "system"
    except Exception:
        return "none"


def main():
    # The update window is a second copy of this exe. It must not take the
    # single-instance mutex, or it would see the copy that's about to quit
    # and exit without replacing anything.
    from obsauto.update_apply import UPDATER_NAME, run_from_argv
    exe_name = os.path.basename(sys.executable).lower()
    if "--apply-update" in sys.argv or exe_name == UPDATER_NAME.lower():
        return run_from_argv(sys.argv) or 0
    # Source Restart now. Same dialog as a packaged swap, and the same rule:
    # this process must not take the mutex or it will see the copy that's
    # about to quit and never start the new one.
    if "--source-update" in sys.argv:
        from obsauto.update_apply import run_source_update
        return run_source_update(sys.argv) or 0
    from obsauto.version import is_frozen
    if is_frozen():
        from obsauto.update_apply import cleanup_updater_copy
        cleanup_updater_copy()

    # Per-monitor DPI aware, so 1280x808 is 1280x808 of design units on a 150%
    # panel rather than a blurry upscale.
    #
    # v2 where it exists, not just shcore's v1. Under v1 Windows sends
    # WM_DPICHANGED when the window crosses onto a different-DPI monitor and
    # expects the *app* to resize itself; WinForms here does not, so dragging
    # from the 150% screen to a 100% one left a 1898px-wide window that is
    # 1898 logical px there - "it goes huge". v2 additionally scales the
    # non-client area and notifies child windows. The resize is still ours to
    # do; see WindowSizer.rescale (same logical size on the new monitor).
    #
    # Must run before any window exists: the first awareness call in a process
    # wins, and pywebview calls the old SetProcessDPIAware() when it builds the
    # master window.
    dpi_level = _set_dpi_awareness()

    # Group the taskbar under Nebula, not "Python". Without this (and without
    # webview.start(icon=…)), Windows uses python.exe's icon.
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Nebula.App")
    except Exception:
        pass

    # Drop a spare console when launched as python.exe (Start-Process / double
    # click). Keep it with --console for debugging. Real day-to-day is pythonw.
    if os.name == "nt" and "--console" not in sys.argv:
        try:
            ctypes.windll.kernel32.FreeConsole()
        except Exception:
            pass

    # Before anything else: log_to_file() is a silent no-op until this runs,
    # and v4 inherits v3's real deployment - pythonw, no console, so a
    # traceback that does not reach the file reaches nobody.
    setup_logging()
    # No Tk root in v4, so gui.py's report_callback_exception safety net does
    # not exist here - catch main-thread and worker/bridge-thread crashes at
    # the process level instead.
    install_excepthooks()

    # Keep Windows Search / Start Menu pointed at this checkout's spike UI —
    # idempotent, fails soft if the shell won't cooperate.
    try:
        import importlib.util
        _repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        _mod_path = os.path.join(_repo, "tools", "install_nebula_shortcut.py")
        _spec = importlib.util.spec_from_file_location(
            "install_nebula_shortcut", _mod_path)
        _mod = importlib.util.module_from_spec(_spec)
        _spec.loader.exec_module(_mod)
        _mod.install_start_menu_shortcut(repo_root=_repo, show=True)
    except Exception as exc:
        log_to_file("[Launch] Start Menu shortcut: %s" % exc)

    # Before the mutex. The Start Menu shortcut launches this file, not
    # main.py, so the admin hand-off has to live here too. A cancelled
    # prompt falls through and this process claims the mutex as usual.
    from obsauto.admin_launch import maybe_relaunch_elevated
    if maybe_relaunch_elevated():
        log_to_file("[App] Restarting as administrator.")
        return 0

    # Single instance always — `--dev` / `--allow-multi` is the only escape
    # hatch (agent smoke tests). The Start Menu shortcut must NOT pass --dev:
    # that used to skip the mutex and left two Nebulas fighting over OBS/hotkeys.
    allow_multi = ("--dev" in sys.argv) or ("--allow-multi" in sys.argv)
    if not allow_multi and not host_mod.claim_single_instance():
        log_to_file("[App] Another Nebula is already running - focusing it.")
        host_mod.focus_existing_instance()
        # pythonw has no stdout - these are dev-run conveniences only.
        for _msg in ("Nebula is already running - brought that window forward.",
                     "Use --allow-multi (or --dev) only when you intentionally "
                     "want two."):

            try:
                print(_msg)
            except (OSError, AttributeError):
                pass
        return 0
    if not allow_multi:
        host_mod.arm_wake_event()

    try:
        from obsauto.mobile_agent import ensure_phone_agent
        ensure_phone_agent()
    except Exception as exc:
        log_to_file("[PHONE] studio did not start: %s" % type(exc).__name__)

    api = Api()
    host = host_mod.NebulaHost(api.cfg)

    def route(msg):
        try:
            host._log(msg)
        except Exception:
            log_to_file(msg)

    gamesync = MultiGameSync(
        [NasGameSync(api.cfg, on_log=route),
         GameSync(api.cfg, on_log=route)],
        on_log=route,
    )
    offloader = Offloader(api.cfg, on_log=route)
    api._gamesync = gamesync
    coordinator = _GameListSync(gamesync, api._classifier, route, api.cfg)
    api._classifier.on_saved = coordinator.on_saved

    host.attach_backend(api._classifier, offloader=offloader)
    api._host = host
    offloader.start(on_state=host.on_offload_state)
    coordinator.pull_at_startup()
    # Seed NAS from the legacy OneDrive games.json once if the hub is empty.
    threading.Thread(
        target=_seed_nas_games_from_legacy,
        args=(api.cfg, api._classifier, route),
        daemon=True,
    ).start()

    # 2j: start hidden. Nebula is a tray app; the window is a thing you open,
    # not the thing that is running. `--show` is for development. First-run
    # setup is the exception — a hidden wizard is a wizard nobody can finish.
    start_hidden = start_hidden_for(sys.argv, api.setup_needed())

    # ?nowind=1 / ?nosheet=1 / ?hud=1 - measurement switches, see app.css.
    url_args = next((x[6:] for x in sys.argv if x.startswith("--url=")), "")
    index = spike_page_url(INDEX, url_args, start_hidden=start_hidden)

    # Browser switches must exist before the WebView2 environment does, and
    # the toast / dial must join this window's environment, not make one.
    if not prepare_webview_process():
        log_to_file("[Window] Shared WebView2 environment hook not installed.")

    width, height = opening_size(api.cfg)
    window = webview.create_window(
        "Nebula",
        index,
        js_api=api,
        width=width,
        height=height,
        # Only a backstop: it is fixed in pixels at launch, so it would be wrong
        # on a monitor with other scaling. winsize.py holds the real minimum.
        min_size=(320, 200),
        frameless=True,          # the v3 titlebar is ours, drawn in HTML
        easy_drag=False,         # .pywebview-drag-region handles it instead
        background_color="#0A0812",
        # Frameless strips the sizing border, so .resize-edge grips in the page
        # call begin_resize and winsize.py moves the rectangle itself.
        resizable=True,
        hidden=start_hidden,
    )
    api._window = window
    host.attach(window)
    host._visible = not start_hidden
    host._awake = not start_hidden

    def _boot():
        host.start_tray()
        # The tray icon is the only taskbar presence. DeleteTab, not
        # ShowInTaskbar (recreates the HWND) or style bits (FRAMECHANGED).
        host.drop_taskbar_button()
        host.start_taskbar_icon()
        host.start_replay()
        host.start_hotkeys()
        host.start_wake_listener()
        if api.cfg.get("window_size"):
            try:
                host.sizer.set_size(width, height)
            except Exception as exc:
                log_to_file("[Window] saved size not applied: %s" % exc)
        host.start_window_watch()
        host.start_poll()
        if api.setup_needed():
            host._log("[Setup] Waiting for first-run setup before monitoring.")
        else:
            host.autostart()

        try:
            from obsauto import updater as _upd
            if not _upd.is_frozen():
                _upd.remember_started_head()
                if _upd.ensure_autopush_hook():
                    log_to_file("[Update] Commits on main push to GitHub automatically.")
        except Exception as exc:
            log_to_file("[Update] start head not recorded: %s" % exc)

        def _offer_update():
            # Packaged builds only. A source checkout offers after auto-sync
            # so two git fetches don't fight over the ref lock.
            try:
                from obsauto import updater as updater_mod
                if not updater_mod.is_frozen():
                    return
                if api._update_busy:
                    return
                api._update_busy = True
                try:
                    result = updater_mod.check_for_update(
                        token=api.cfg.get("github_token") or None)
                    api._remember_update(result)
                finally:
                    api._update_busy = False
            except Exception as exc:
                api._update_busy = False
                log_to_file("[Update] check skipped: %s" % exc)

        timer = threading.Timer(8.0, _offer_update)
        timer.daemon = True
        timer.start()

        # Read-only tailnet surface for the iOS companion. Off unless
        # phone_agent_enabled is set, imported here so its stdlib HTTP stays
        # off the startup import chain, and wrapped because a failure to serve
        # the phone must never cost the desktop app its boot.
        def _start_phone_agent():
            try:
                from obsauto.phone_agent import PhoneAgent
                agent = PhoneAgent(api, api.cfg)
                if agent.enabled:
                    api._phone_agent = agent
                    agent.start()
            except Exception as exc:
                log_to_file("[PHONE] agent did not start: %s" % exc)

        _start_phone_agent()

        # Recording buttons from the phone, over loopback from the detached
        # agent. Same rule: it may fail, it may not cost the boot.
        try:
            from obsauto.phone_commands import CommandServer, device_token
            api._phone_commands = CommandServer(
                host.remote_command, device_token(api.cfg))
            api._phone_commands.start()
        except Exception as exc:
            log_to_file("[PHONE] commands did not start: %s" % exc)

        # Quiet machine-to-machine sync: when the tree is clean, rebase/push
        # origin/main so Alien and Strix stay aligned without opening Settings.
        # Repeats for the life of the process. Once at boot is how a commit
        # on one PC sat unseen on the other until somebody noticed.
        def _auto_sync():
            try:
                from obsauto import updater as updater_mod
                if updater_mod.is_frozen():
                    return
                if not updater_mod.source_checkout_root():
                    return
                if api._update_busy:
                    return
                api._update_busy = True
                try:
                    result = updater_mod.sync_source_checkout()
                    try:
                        checked = updater_mod.check_for_update(
                            token=api.cfg.get("github_token") or None)
                        api._remember_update(checked)
                    except Exception as exc:
                        host._log("[Update] offer check skipped: %s" % exc)
                finally:
                    api._update_busy = False
                msg = (result.get("message") or "").strip()
                if not msg or result.get("skipped"):
                    return  # dirty WIP stays quiet
                api._update_last_message = msg
                host._log("[Update] %s" % msg)
            except Exception as exc:
                api._update_busy = False
                host._log("[Update] auto-sync skipped: %s" % exc)
            finally:
                # Daemon: a non-daemon timer would keep the process up for
                # the whole interval after Quit.
                try:
                    from obsauto import updater as updater_mod
                    if (updater_mod.is_frozen()
                            or not updater_mod.source_checkout_root()):
                        return
                    delay = updater_mod.SOURCE_SYNC_INTERVAL_S
                except Exception:
                    return
                again = threading.Timer(delay, _auto_sync)
                again.daemon = True
                again.start()

        first = threading.Timer(12.0, _auto_sync)
        first.daemon = True
        first.start()
        # --toast-demo: fire real toast events through the real pipeline
        # (host._on_notify -> NebulaWindows.toast_replace), so 2i can be looked
        # at without OBS. Monitor is the only other thing that emits these, and
        # it cannot when obs-websocket is unreachable. Demo only: it changes
        # nothing and records nothing.
        if "--toast-demo" in sys.argv:
            def demo():
                for delay, event in ((3.0, "start"), (9.0, "pause"),
                                     (15.0, "stop"), (21.0, "error")):
                    threading.Timer(
                        delay, host._on_notify, (event, "Honkai Star rail")
                    ).start()
            demo()
        if start_hidden:
            # Page may not be ready on the first watcher tick; nudge asleep once
            # the bridge is likely up so we do not composite blur while hidden.
            # Skip it if a wake already showed the window in those two seconds.
            def _nudge_asleep():
                if not host._visible:
                    host._sleep(False)
            threading.Timer(2.0, _nudge_asleep).start()
        host._log("[App] DPI awareness: %s" % dpi_level)
        host._log("[App] v4 spike up. Tray %s, %d hotkey(s) bound, %d deferred."
                  % ("running" if host._tray else "failed",
                     len(host.hotkeys.bound()), len(host.hotkeys.pending())))

    # gui=None lets pywebview pick; on Windows that is EdgeChromium (WebView2),
    # which is the runtime Tauri would also use. Measuring this measures both.
    # icon= is what stops the taskbar showing python.exe's logo on source runs.
    icon_path = os.path.join(RESOURCE_DIR, "nebula_icon.ico")
    if not os.path.isfile(icon_path):
        icon_path = None
    webview.start(
        _boot,
        debug="--debug" in sys.argv,
        icon=icon_path,
    )
    host.quit()
    return 0


if __name__ == "__main__":
    sys.exit(main())
