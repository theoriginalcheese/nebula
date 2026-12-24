"""v4 host — tray, hotkeys, window lifecycle, Monitor + OBS wiring.

Single instance, the tray icon and its menu, global hotkeys, and the window
lifecycle rule that frame 2j states outright:

    "Both - and x hide to tray. Quit exists only in this menu."

`tray_app.py`, `icon_art.py` and `hotkey.py` are the shipping v3 modules.
This file is the adapter that lets them drive a webview instead of Tk.
"""
import atexit
import ctypes
import os
import queue
import random
import subprocess
import threading
import time

import psutil

from obsauto import hotkey as hotkey_mod
from obsauto import replay as replay_mod
from spike.dial import (
    DELETE_CONFIRM, DELETE_ROW, RECORD_ROW, ROW_LABELS, DialKnob,
    background_for_open, pause_label, record_label, row_action, status_word,
)
from spike.windows import NebulaWindows, _run_on_gui
from spike.winsize import WindowSizer
from obsauto import tray_app
from obsauto.app_log import log_to_file
from obsauto.config import save_config
from obsauto.monitor import Monitor, ensure_obs_running, is_obs_running
from obsauto.obs_client import OBSError, OBSClient
from spike.webview_power import apply_webview_power, gpu_page_state, window_on_screen

ERROR_ALREADY_EXISTS = 183
ERROR_ACCESS_DENIED = 5
_INSTANCE_MUTEX = None
_WAKE_HANDLE = None
# Second-launch pulse — the live host waits on this and calls show().
WAKE_EVENT_NAME = "Local\\Nebula.Wake"
_kernel32 = ctypes.windll.kernel32 if os.name == "nt" else None


def _running_elevated():
    """True when this process has an admin token.

    HoYoPlay and Star Rail launch elevated. A normal Nebula never hears
    the knob while one of those windows is in front: Windows does not
    deliver low-level keys across that boundary. On Linux the grab sits
    below the game, so this is already true and no prompt is raised.
    """
    if os.name != "nt":
        return True
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def claim_single_instance(name="Nebula.SingleInstance"):
    """True if we are the only live process holding ``name``.

    The kernel drops a mutex when the last handle closes, so a crashed
    instance cannot leave it held. A *live* second launch sees
    ERROR_ALREADY_EXISTS and must exit. An elevated copy owns a mutex a
    normal process cannot open: that comes back as ERROR_ACCESS_DENIED,
    and it is the same "already running" answer. Treating it as a fresh
    start is how a cancelled UAC prompt used to leave two Nebulas on one OBS.
    ``bInitialOwner=True`` so we own the object we created;
    ``release_single_instance`` is atexit + quit.
    """
    global _INSTANCE_MUTEX
    if _INSTANCE_MUTEX:
        return True
    if _kernel32 is None:
        from obsauto.linux_plat import try_lock
        handle = try_lock(name)
        if handle is None:
            return False
        _INSTANCE_MUTEX = handle
        atexit.register(release_single_instance)
        return True
    try:
        handle = _kernel32.CreateMutexW(None, True, name)
        err = _kernel32.GetLastError()
        if not handle:
            return err != ERROR_ACCESS_DENIED
        if err == ERROR_ALREADY_EXISTS:
            _kernel32.CloseHandle(handle)
            return False
        _INSTANCE_MUTEX = handle
        atexit.register(release_single_instance)
        return True
    except Exception:
        return True


def focus_existing_instance():
    """Ask the already-running Nebula to show, then exit this process.

    Pulses :data:`WAKE_EVENT_NAME`. The live host's listener calls ``show()``,
    which wakes the page. Showing the HWND directly leaves a hidden boot on
    screen with the page still asleep, which is a black window.
    """
    if _kernel32 is None:
        from obsauto.linux_plat import pulse_wake
        return pulse_wake(WAKE_EVENT_NAME)
    signaled = False
    try:
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenEventW(0x00100002, False, WAKE_EVENT_NAME)  # SYNCHRONIZE|EVENT_MODIFY_STATE
        if handle:
            kernel32.SetEvent(handle)
            kernel32.CloseHandle(handle)
            signaled = True
    except Exception:
        pass
    return signaled


def arm_wake_event():
    """Create the wake event as soon as this process owns the mutex.

    Manual-reset, so a second launch can signal it before the listener
    thread exists and the signal stays set until that thread reads it.
    """
    global _WAKE_HANDLE
    if _WAKE_HANDLE:
        return True
    if _kernel32 is None:
        from obsauto.linux_plat import arm_wake
        _WAKE_HANDLE = arm_wake(WAKE_EVENT_NAME)
        return _WAKE_HANDLE is not None
    try:
        # CreateEventW(lpAttributes, bManualReset, bInitialState, lpName)
        handle = _kernel32.CreateEventW(None, True, False, WAKE_EVENT_NAME)
        if not handle:
            return False
        _WAKE_HANDLE = handle
        return True
    except Exception:
        return False


def release_single_instance():
    """Drop our mutex handle. Safe to call twice."""
    global _INSTANCE_MUTEX
    handle = _INSTANCE_MUTEX
    _INSTANCE_MUTEX = None
    if not handle:
        return
    if _kernel32 is None:
        from obsauto.linux_plat import unlock
        unlock(handle)
        return
    try:
        _kernel32.ReleaseMutex(handle)
    except Exception:
        pass
    try:
        _kernel32.CloseHandle(handle)
    except Exception:
        pass


def kill_own_webviews(pid=None):
    """Kill this process's msedgewebview2 children only — never by name."""
    try:
        root = psutil.Process(pid or os.getpid())
        for child in root.children(recursive=True):
            try:
                if "msedgewebview2" in (child.name() or "").lower():
                    child.kill()
            except psutil.Error:
                continue
    except psutil.Error:
        pass


def _format_bytes(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return "%.0f %s" % (n, unit) if unit == "B" else "%.1f %s" % (n, unit)
        n /= 1024
    return "%.1f GB" % n


def _short_obs_version(raw):
    if not raw:
        return ""
    parts = str(raw).strip().split(".")
    if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
        return "%s.%s" % (parts[0], parts[1])
    return str(raw).strip()


def _format_video_label(settings):
    if not settings:
        return ""
    w = settings.get("baseWidth") or settings.get("outputWidth")
    h = settings.get("baseHeight") or settings.get("outputHeight")
    num = settings.get("fpsNumerator")
    den = settings.get("fpsDenominator") or 1
    if not w or not h or not num or not den:
        return ""
    fps = float(num) / float(den)
    fps_s = ("%.0f" % fps if abs(fps - round(fps)) < 0.05
             else ("%.2f" % fps).rstrip("0").rstrip("."))
    return "%d\u00d7%d \u00b7 %s fps" % (int(w), int(h), fps_s)


def compute_bitrate(prev, duration_ms, written_bytes):
    """Return an Mbps string, or None if there is not enough data yet."""
    if not prev:
        return None
    d_ms = duration_ms - prev[0]
    d_bytes = written_bytes - prev[1]
    if d_ms < 500 or d_bytes < 0:
        return None
    mbits = (d_bytes * 8.0) / (d_ms / 1000.0) / 1_000_000.0
    return "%.1f Mb/s" % mbits


class HotkeyManager:
    """Registration with matching unregistration."""

    def __init__(self, on_log=lambda m: None):
        self._handles = {}
        self._pending = {}
        self._log = on_log
        # (kind, value) -> action name, for same-key collision warnings.
        self._by_key = {}

    @staticmethod
    def _effective_key(binding, scancode):
        """Identity of the physical trigger we can honestly compare.

        A scancode pins an exact physical key. A name is only comparable to
        another name - resolving names to scancodes is layout-dependent
        (the "`"-vs-apostrophe trap hotkey.py documents), so a scancode vs
        a name is reported as no conflict even when they'd collide.
        """
        if scancode is not None:
            return ("scan", int(scancode))
        if binding:
            return ("name", str(binding).strip().lower())
        return None

    def bind(self, name, binding, callback, scancode=None, suppress=True):
        self.unbind(name)
        handle = hotkey_mod.register(binding, callback, suppress=suppress,
                                     on_log=self._log, scancode=scancode)
        if handle:
            self._handles[name] = handle
            self._pending.pop(name, None)
            key = self._effective_key(binding, scancode)
            if key is not None:
                other = self._by_key.get(key)
                if other and other != name:
                    self._log("[Hotkey] '%s' and '%s' share %s - both will "
                              "fire on that key." % (other, name, key[1]))
                self._by_key[key] = name
        return bool(handle)

    def defer(self, name, binding, waiting_for):
        self.unbind(name)
        if binding:
            self._pending[name] = (binding, waiting_for)
            self._log("[Hotkey] '%s' (%s) not bound yet - %s."
                      % (name, binding, waiting_for))

    def unbind(self, name):
        handle = self._handles.pop(name, None)
        # Drop this action's claim so rebinding elsewhere doesn't warn about
        # a key nobody holds anymore.
        self._by_key = {k: v for k, v in self._by_key.items() if v != name}
        return hotkey_mod.unregister(handle, on_log=self._log)

    def unbind_all(self):
        for name in list(self._handles):
            self.unbind(name)
        self._by_key.clear()

    def bound(self):
        return sorted(self._handles)

    def pending(self):
        return dict(self._pending)


def _stop_taskbar_flash(user32, hwnd):
    """Clear a taskbar-button blink if one was already queued.

    ``dwFlags`` 0 is ``FLASHW_STOP``. Showing the window must not leave
    the button orange.
    """
    class FLASHWINFO(ctypes.Structure):
        _fields_ = [
            ("cbSize", ctypes.c_uint),
            ("hwnd", ctypes.c_void_p),
            ("dwFlags", ctypes.c_uint),
            ("uCount", ctypes.c_uint),
            ("dwTimeout", ctypes.c_uint),
        ]

    info = FLASHWINFO()
    info.cbSize = ctypes.sizeof(FLASHWINFO)
    info.hwnd = int(hwnd)
    user32.FlashWindowEx(ctypes.byref(info))


_TASKBAR_LISTS = {}


def drop_taskbar_tab(hwnd, log=None):
    """Take ``hwnd``'s taskbar button away with ITaskbarList::DeleteTab.

    The tray icon is Nebula's only taskbar presence. ``Form.ShowInTaskbar``
    would do this, but its setter recreates the HWND once the handle exists
    (pywebview creates it in the form's constructor), and the WebView2 child
    goes with it. Style bits need SWP_FRAMECHANGED, which blanks WebView2 on
    this frameless form. DeleteTab touches neither, but the shell re-adds the
    button on the next show, so callers re-apply after every show.

    Call on the GUI thread: the COM object is apartment-bound and cached per
    thread.
    """
    if os.name != "nt" or not hwnd:
        return False
    try:
        tid = ctypes.windll.kernel32.GetCurrentThreadId()
        ptr = _TASKBAR_LISTS.get(tid)
        if ptr is None:
            ole32 = ctypes.windll.ole32
            clsid = (ctypes.c_byte * 16)()
            iid = (ctypes.c_byte * 16)()
            ole32.CLSIDFromString(
                "{56FDF344-FD6D-11d0-958A-006097C9A090}", ctypes.byref(clsid))
            ole32.CLSIDFromString(
                "{56FDF342-FD6D-11d0-958A-006097C9A090}", ctypes.byref(iid))
            out = ctypes.c_void_p()
            create = ole32.CoCreateInstance
            create.restype = ctypes.c_long
            hr = create(ctypes.byref(clsid), None, 1,       # INPROC_SERVER
                        ctypes.byref(iid), ctypes.byref(out))
            if hr == -2147221008:                           # CO_E_NOTINITIALIZED
                ole32.CoInitializeEx(None, 2)               # APARTMENTTHREADED
                hr = create(ctypes.byref(clsid), None, 1,
                            ctypes.byref(iid), ctypes.byref(out))
            if hr < 0 or not out.value:
                if log:
                    log("[Window] Taskbar list unavailable (0x%08X)."
                        % (hr & 0xFFFFFFFF))
                return False
            vtbl = ctypes.cast(
                out, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
            hr_init = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p)(vtbl[3])
            if hr_init(out) < 0:
                return False
            ptr = out.value
            _TASKBAR_LISTS[tid] = ptr
        vtbl = ctypes.cast(
            ctypes.c_void_p(ptr),
            ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
        delete_tab = ctypes.WINFUNCTYPE(
            ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p)(vtbl[5])
        return delete_tab(ctypes.c_void_p(ptr), ctypes.c_void_p(int(hwnd))) >= 0
    except Exception as exc:
        if log:
            log("[Window] Taskbar button removal failed: %s" % exc)
        return False


class NebulaHost:
    """What the tray, the hotkeys and the window lifecycle all talk to."""

    def __init__(self, config, window=None):
        self.config = config
        self.window = window
        self.replay = None
        self.obs = None
        self.monitor = None
        self.classifier = None
        self.offloader = None
        self._visible = False
        self._awake = True
        self._quiet = False
        # Serialises the setAwake/setQuiet pushes and lets an overtaken one
        # drop itself, so the page can't end up asleep over a visible window.
        self._gpu_push_lock = threading.Lock()
        self._gpu_gen = 0
        self._suspended = False
        # A sleep push is between its script and its TrySuspend. The 1s
        # watcher must not suspend under it: the script would resume it.
        self._suspend_queued = False
        self._suspend_seen = set()
        # Defer WebView TrySuspend until first paint has had a chance.
        # A false "off screen" at boot freezes the HTML placeholders.
        self._suspend_after = time.time() + 20.0
        self._quitting = False
        self._tray = None
        self._tray_state = None
        self._log_lines = []
        self._lock = threading.Lock()
        self._state_lock = threading.Lock()

        # OBS / hero state — one poll chain owns these.
        self._obs_connected = False
        self._is_recording = False
        self._is_paused = False
        self._pause_reason = None   # "idle" | "session" | None — monitor auto-pause
        self._monitoring_on = False
        # You pressed "Pause monitoring". Kept apart from _monitoring_on,
        # which is also false while OBS is simply unreachable - the whole
        # point is that a deliberate pause must not read as a fault.
        self._monitoring_paused = False
        self._connecting = False
        self._connect_gen = 0
        self._abort_connect = False
        self._transport_busy = False
        self._poll_timer = None
        self._poll_lock = threading.Lock()
        self._poll_running = threading.Lock()
        self._bitrate_sample = None
        self._bitrate_text = ""
        self._last_written_bytes = 0
        self._tray_elapsed = ""
        self._tray_game = None
        self._current_game = None
        self._capture_mode = None
        self._replay_sync_lock = threading.Lock()
        self._replay_sync_running = False
        self._replay_want = None
        self._obs_version = ""
        self._handshake_ms = None
        self._video_label = ""
        self._scene_name = ""
        self._offload_pending = 0
        self._offload_reachability = None
        self._taskbar_icon_stop = threading.Event()
        self._taskbar_icon_thread = None
        self._taskbar_icon_handles = []  # keep HICONs alive
        # drop_taskbar_button removes the main window's button, so the hover
        # orbit has nothing of ours to hit-test.
        self._no_taskbar_button = True
        self._preview_live = False
        self._preview_still_seq = 0
        self._preview_uri = ""
        self._preview_last_fetch = 0.0

        self.hotkeys = HotkeyManager(on_log=self._log)
        self._dial = DialKnob(on_log=self._log, visible=self._dial_menu_visible)
        self._dial_hook = None
        self._windows = NebulaWindows(self, config)

        self._calls = queue.Queue()
        self._pump = threading.Thread(target=self._drain, daemon=True)
        self._pump.start()

    # --- backend --------------------------------------------------------

    def attach_backend(self, classifier, offloader=None):
        """Wire OBSClient + Monitor. Call once before start_hotkeys/autostart."""
        self.classifier = classifier
        self.offloader = offloader
        self.obs = OBSClient(
            self.config["obs_host"], self.config["obs_port"],
            self.config.get("obs_password", ""),
            on_log=self._log,
        )
        self.monitor = Monitor(
            self.obs, classifier, self.config,
            on_log=self._log,
            on_state=self._on_monitor_state,
            on_notify=self._on_notify,
            on_connection_change=self._on_connection_change,
            offloader=offloader,
            on_record_prompt=self._on_record_prompt,
            on_unknown_app=self._on_unknown_app,
            on_game_choice=self._on_game_choice,
        )

    def on_offload_state(self, pending, reachability=None):
        """Offloader worker callback — pending count + Tailscale-aware code."""
        self._offload_pending = pending
        if reachability is not None:
            self._offload_reachability = reachability

    def pause_reason(self):
        return self._pause_reason

    def offload_status(self):
        """Snapshot for Settings → Offload. Prefer the offloader's full status."""
        offloader = getattr(self, "offloader", None)
        if offloader is not None:
            try:
                snap = offloader.status_snapshot()
                self._offload_pending = snap.get("pending") or 0
                reach = snap.get("reachability")
                if reach:
                    self._offload_reachability = reach
                return snap
            except Exception:
                pass
        pending = self._offload_pending
        reach = self._offload_reachability
        return {"pending": pending, "reachability": reach,
                "enabled": bool(offloader and offloader.enabled),
                "can_sync": False, "busy": False, "message": "",
                "peer": "", "reach_label": "", "mode": "", "root": "",
                "last_scan_ago": "", "last_success_ago": "",
                "interval_hours": 0, "next_scan_in_s": None}

    # --- marshalling ----------------------------------------------------

    def call_soon(self, fn):
        """Run `fn` on the host's serial queue."""
        self._calls.put(fn)

    def _drain(self):
        while True:
            fn = self._calls.get()
            if fn is None:
                return
            try:
                fn()
            except Exception as exc:
                self._log("[Host] %s failed: %s" % (getattr(fn, "__name__", fn), exc))

    # --- logging --------------------------------------------------------

    def _log(self, message):
        with self._lock:
            self._log_lines.append((time.time(), message))
            del self._log_lines[:-500]
        log_to_file(message)

    def log_lines(self):
        with self._lock:
            return list(self._log_lines)

    # --- hero state (single enum) ---------------------------------------

    def is_connecting(self):
        """True while a connect/launch worker is in flight (hero 'looking')."""
        return bool(self._connecting)

    def hero_state(self):
        """disconnected | idle | recording | paused — the one source of truth."""
        with self._state_lock:
            return self._hero_state_unlocked()

    def _hero_state_unlocked(self):
        if not self._obs_connected:
            return "disconnected"
        if self._is_recording and self._is_paused:
            return "paused"
        if self._is_recording:
            return "recording"
        # Below the recording states on purpose: pausing the watcher does not
        # touch a recording that is already running, so "Recording" stays the
        # honest answer while one is open.
        if self._monitoring_paused:
            return "monitoring_paused"
        return "idle"

    def hero_readouts(self):
        """Elapsed / size / bitrate. Empty strings when not applicable."""
        with self._state_lock:
            state = self._hero_state_unlocked()
            if state not in ("recording", "paused"):
                return {"elapsed": "", "size": "", "bitrate": ""}
            size = _format_bytes(self._last_written_bytes) if self._last_written_bytes else ""
            return {
                "elapsed": self._tray_elapsed,
                "size": size,
                "bitrate": self._bitrate_text,
            }

    def obs_meta(self):
        """Titlebar / preview metadata from the last successful connect."""
        with self._state_lock:
            return {
                "version": self._obs_version,
                "handshake_ms": self._handshake_ms,
                "video_label": self._video_label,
                "scene": self._scene_name,
            }

    # Hero still: WebView only (img data-URI). Safe here — unlike Tk canvas,
    # this does not force a window composite. Fetch on the poll thread while
    # recording/paused + window visible; serve cache from the API bridge.
    _PREVIEW_INTERVAL_S = 0.9
    _PREVIEW_INTERVAL_PLAYING_S = 3.0   # a game has focus; OBS is busy with it
    _PREVIEW_W = 960
    _PREVIEW_H = 540

    def preview_still_seq(self):
        """Bump when a new OBS still is available. 0 = none yet (honest empty)."""
        with self._state_lock:
            return int(self._preview_still_seq or 0)

    def preview_still(self):
        """Cached OBS scene still for the OBS view (no live OBS call)."""
        with self._state_lock:
            return {
                "uri": self._preview_uri or "",
                "seq": int(self._preview_still_seq or 0),
                "scene": self._scene_name or "",
            }

    def set_preview_live(self, on):
        """The OBS view opened or closed. Closed costs OBS nothing at all."""
        with self._state_lock:
            changed = self._preview_live != bool(on)
            self._preview_live = bool(on)
        if not on:
            self._clear_preview_still()
        elif changed:
            self._schedule_poll(0)

    def _clear_preview_still(self):
        with self._state_lock:
            self._preview_uri = ""
            self._preview_still_seq = 0
            self._preview_last_fetch = 0.0

    def _refresh_preview_still(self):
        """Grab a scaled program-scene still while the OBS view is open.

        Recording or not: the picture is what OBS is showing, and seeing it
        before you record is half the point.
        """
        with self._state_lock:
            live = self._preview_live
            visible = bool(self._visible)
            last = float(self._preview_last_fetch or 0.0)
        if not live:
            return
        if not self.obs or not self.obs.connected:
            self._clear_preview_still()
            return
        if not visible:
            return
        now = time.monotonic()
        every = self._PREVIEW_INTERVAL_PLAYING_S if self._quiet else self._PREVIEW_INTERVAL_S
        if (now - last) < every:
            return
        try:
            # Asked every time: OBS changes scene by itself (idle to recording).
            scene = self.obs.get_current_program_scene() or ""
            if not scene:
                return
            with self._state_lock:
                self._scene_name = scene
            uri = self.obs.get_source_screenshot(
                scene,
                image_width=self._PREVIEW_W,
                image_height=self._PREVIEW_H,
                image_format="jpg",
                compression_quality=60,
            )
        except OBSError:
            return
        if not isinstance(uri, str) or not uri.startswith("data:image/"):
            return
        with self._state_lock:
            if not self._preview_live:
                return              # closed while OBS was answering
            self._preview_uri = uri
            self._preview_still_seq = int(self._preview_still_seq or 0) + 1
            self._preview_last_fetch = now

    # --- window lifecycle: frame 2j -------------------------------------

    def attach(self, window):
        self.window = window

    @property
    def sizer(self):
        """Edge drags, bigger/smaller and full screen. See winsize.py."""
        if getattr(self, "_sizer", None) is None:
            self._sizer = WindowSizer(
                lambda: self._main_hwnd(ctypes.windll.user32), self._keep_window_size)
        return self._sizer

    def _keep_window_size(self, w, h):
        self.config["window_size"] = [w, h]
        # Ctrl and the wheel make a run of sizes: write the last one, once.
        if getattr(self, "_size_timer", None):
            self._size_timer.cancel()
        self._size_timer = threading.Timer(0.6, save_config, (self.config,))
        self._size_timer.daemon = True
        self._size_timer.start()

    def show(self):
        if not self.window:
            return
        try:
            self._visible = True
            # pywebview's show()/restore() call Form.Show()+Activate(), and
            # the old raise toggled TOPMOST around SetForegroundWindow.
            # Both run off the foreground thread (wake listener, tray), so
            # Windows refuses the focus and blinks the taskbar button.
            if not self._raise_existing():
                self.window.show()
                self.window.restore()
                self.drop_taskbar_button()
            self._sleep(True)
        except Exception as exc:
            self._log("[Window] Show failed: %s" % exc)

    def drop_taskbar_button(self):
        """No taskbar button for the main window, hidden or shown.

        Posted to the GUI thread and safe to repeat. See drop_taskbar_tab.
        """
        if not self.window:
            return

        def go():
            hwnd = self._main_hwnd(ctypes.windll.user32)
            if hwnd:
                drop_taskbar_tab(hwnd, self._log)

        try:
            _run_on_gui(self, go, wait=False)
        except Exception as exc:
            self._log("[Window] Taskbar button removal failed: %s" % exc)

    def _raise_existing(self):
        """Show this window and bring it forward without a taskbar blink.

        ``Form.Show`` runs on the UI thread. That thread is not the
        foreground one (wake listener, tray), so a bare ``Activate`` makes
        Windows blink the taskbar button instead of focusing us. Joining
        the foreground thread first lets the focus succeed. Returns False
        only when there is no native handle yet — a failed raise must not
        fall through to ``window.show()``, which blinks again.
        """
        native = getattr(self.window, "native", None)
        handle = getattr(native, "Handle", None) if native is not None else None
        if handle is None:
            return False

        def go():
            user32 = ctypes.windll.user32
            kernel32 = ctypes.windll.kernel32
            hwnd = int(native.Handle.ToInt64())
            if not hwnd:
                return
            fg = user32.GetForegroundWindow()
            our = kernel32.GetCurrentThreadId()
            attached = False
            fg_thread = 0
            if fg and int(fg) != hwnd:
                pid = ctypes.wintypes.DWORD()
                fg_thread = user32.GetWindowThreadProcessId(
                    fg, ctypes.byref(pid))
                if fg_thread and int(fg_thread) != int(our):
                    attached = bool(user32.AttachThreadInput(
                        int(fg_thread), int(our), True))
            try:
                if user32.IsIconic(hwnd):
                    from System.Windows.Forms import FormWindowState
                    native.WindowState = FormWindowState.Normal
                if not bool(native.Visible):
                    native.Show()
                user32.BringWindowToTop(hwnd)
                user32.SetForegroundWindow(hwnd)
            finally:
                if attached:
                    user32.AttachThreadInput(int(fg_thread), int(our), False)
            _stop_taskbar_flash(user32, hwnd)
            # Show puts the button back; the tray is the only presence.
            drop_taskbar_tab(hwnd, self._log)

        try:
            if getattr(native, "InvokeRequired", False):
                from System import Action
                native.Invoke(Action(go))
            else:
                go()
        except Exception as exc:
            error = exc
            self._log("[Window] Raise failed: %s" % error)
        return True

    def hide(self):
        if not self.window:
            return
        try:
            self._visible = False
            self.window.hide()
            self._sleep(False)
        except Exception as exc:
            self._log("[Window] Hide failed: %s" % exc)

    def toggle_window(self):
        self.hide() if self._visible else self.show()

    def apply_run_as_admin(self, want):
        """Restart so the dial hook matches the setting.

        On means an administrator copy, which is the only way the knob is
        delivered while HoYoPlay is in front. Off drops back to a normal
        process. A live recording is left alone; the saved switch applies
        the next time Nebula starts.
        """
        from obsauto.admin_launch import (
            is_elevated, relaunch_elevated, relaunch_unelevated,
        )
        want = bool(want)
        if want == is_elevated():
            return
        if self._recording_active():
            self._log("[App] Run as administrator is saved. It applies "
                      "the next time Nebula starts — not during a recording.")
            return
        release_single_instance()
        ok = relaunch_elevated() if want else relaunch_unelevated()
        if not ok:
            if not claim_single_instance():
                self._log("[App] Another Nebula took the lock while "
                          "Windows was asking. Leaving.")
                self.quit()
                return
            self._log("[App] Windows did not change administrator rights. "
                      "Nebula stayed as it was.")
            return
        self.quit()

    def _recording_active(self):
        obs = getattr(self, "obs", None)
        if obs is None or not getattr(obs, "connected", False):
            return False
        try:
            status = obs.get_record_status()
        except Exception:
            return False
        return bool(status.get("outputActive"))

    def quit(self):
        if self._quitting:
            return
        self._quitting = True
        self._unbind_dial()
        self._abort_connect = True
        self._taskbar_icon_stop.set()
        self._stop_poll()
        self._log("[App] Quitting.")
        self.hotkeys.unbind_all()
        trigger = getattr(self, "_udp_trigger", None)
        if trigger is not None:
            try:
                trigger.stop()
            except Exception:
                pass
        if self.monitor:
            try:
                self.monitor.stop()
            except Exception:
                pass
        # Offloader may be attached on the host without a Monitor yet.
        offloader = getattr(self, "offloader", None)
        if offloader is None and self.monitor:
            offloader = getattr(self.monitor, "offloader", None)
        if offloader is not None:
            try:
                stop = getattr(offloader, "stop", None)
                if callable(stop):
                    stop()
            except Exception:
                pass
        if self.obs and self.obs.connected:
            try:
                self.obs.disconnect()
            except Exception:
                pass
        try:
            if self._tray:
                self._tray.visible = False
                self._tray.stop()
        except Exception:
            pass
        try:
            self._windows.destroy()
        except Exception:
            pass
        self._calls.put(None)
        try:
            if self.window:
                self.window.destroy()
        except Exception:
            pass
        kill_own_webviews()
        release_single_instance()

    # --- page sleep (GPU) ------------------------------------------------

    def _sleep(self, awake):
        """Back-compat: on-screen + focused if awake, else full tray sleep."""
        self._apply_page_gpu(bool(awake), focused=bool(awake))

    def _apply_page_gpu(self, on_screen, focused):
        """Drive .asleep / .quiet / TrySuspend from real window state."""
        st = gpu_page_state(on_screen, focused)
        # Each push used to get its own unsynchronised thread, so a hide
        # quickly followed by a show could deliver them in either order and
        # leave the page wearing .asleep - backdrop frozen, animations
        # stopped - over a window that was visible and focused. Serialise
        # them, and let a push that has been overtaken drop itself.
        #
        # ExecuteScript resumes a suspended renderer, so the script and the
        # suspend share one worker: sleep scripts first and suspends after,
        # wake resumes first because a suspended page never answers. The
        # suspend/resume runs on the GUI thread, never under the push lock.
        suspend = st["suspend"]
        with self._gpu_push_lock:
            self._gpu_gen += 1
            gen = self._gpu_gen
            self._suspend_queued = bool(suspend)
        self._awake = st["awake"]
        self._quiet = st["quiet"]
        if self.window:
            js = "setAwake(%s); setQuiet(%s)" % (
                "true" if st["awake"] else "false",
                "true" if st["quiet"] else "false",
            )
            window = self.window

            def run_js():
                with self._gpu_push_lock:
                    if gen != self._gpu_gen:
                        return False    # a newer state already went out
                    try:
                        window.evaluate_js(js)
                    except Exception as exc:
                        error = exc
                        self._log("[Window] setAwake/setQuiet failed: %s" % error)
                return True

            def power_on_gui():
                if gen == self._gpu_gen:
                    self._suspend_webview(suspend)

            def push():
                try:
                    if suspend:
                        if run_js() and gen == self._gpu_gen:
                            _run_on_gui(self, power_on_gui)
                    else:
                        if gen != self._gpu_gen:
                            return
                        _run_on_gui(self, power_on_gui)
                        run_js()
                finally:
                    if suspend:
                        with self._gpu_push_lock:
                            if gen == self._gpu_gen:
                                self._suspend_queued = False

            threading.Thread(target=push, daemon=True).start()
        else:
            self._suspend_queued = False
        try:
            self._windows.sleep_aux(st["suspend"])
        except Exception:
            pass

    def _suspend_webview(self, suspend):
        """Suspend / resume the Edge WebView2 renderer (UI thread).

        Three things here are load-bearing, and the first two shipped wrong:

        1. ``.CoreWebView2`` is itself a COM property read and throws
           E_NOINTERFACE off the UI thread - so *every* touch of the control,
           the lookup included, has to sit inside the marshalled closure.
           Reading it before the Invoke throws before the Invoke that exists
           to prevent it, so this logged its own failure on every launch.
        2. The method is ``TrySuspendAsync``. There is no ``TrySuspend``;
           calling it raised AttributeError, which the outer catch then
           swallowed into the same generic line.
        3. WebView2 refuses to suspend a *visible* control, so the control is
           hidden first. Nothing is on screen at this point anyway - we only
           get here once the window is minimised or hidden to the tray.

        MemoryUsageTargetLevel.Low rides the same path so hidden VRAM tiles
        (shared iGPU memory on this laptop) actually get released.
        """
        if not self.window:
            return
        if suspend and time.time() < getattr(self, "_suspend_after", 0):
            return
        # Measurement switch, in the same spirit as the page's ?nowind=1 /
        # ?nosheet=1. This is how the ~115 MB in FINDINGS.md was attributed to
        # the suspend rather than to the .asleep CSS that landed alongside it:
        #   NEBULA_NO_SUSPEND=1 python tools/bench.py --launch spike --minimised
        if os.environ.get("NEBULA_NO_SUSPEND"):
            return
        # Idempotent. start_window_watch polls, so without this every tick
        # re-asks for the state it is already in - and the very first tick
        # would resume a renderer that has never suspended.
        if suspend == self._suspended:
            return
        ok = apply_webview_power(
            self.window, suspend, log=self._log, prefix="[Window]")
        if not ok:
            return
        self._suspended = suspend
        # Once per direction, never per minimise - silence here would be
        # ambiguous (an early return looks exactly like a success), and
        # this is the only evidence the renderer really does stop.
        if suspend not in self._suspend_seen:
            self._suspend_seen.add(suspend)
            self._log("[Window] Renderer %s."
                      % ("suspend requested" if suspend else "resumed"))

    def awake(self):
        """Last sleep state the host asked for (for tests / API polling)."""
        return self._awake

    def quiet(self):
        """True when the window is on screen but aurora should stay frozen."""
        return self._quiet

    # --- tray -----------------------------------------------------------

    def start_window_watch(self):
        """Sleep the page whenever the window is not actually on screen.

        Routing sleep through hide() alone is not enough: the window can also
        be minimised from the taskbar, by Win+D, or by any other app - none of
        which go through our code, and none of which fire `document.hidden` on
        a frameless WebView2. Measured with only the hide() path wired: 41.5%
        of the integrated GPU with the window minimised.

        So ask Windows directly, once a second. IsIconic is a cheap call and
        this only acts on a *change* of state.
        """
        import ctypes

        def watch():
            user32 = ctypes.windll.user32
            hwnd = 0
            last_key = None
            last_dpi = 0
            while not self._quitting:
                time.sleep(1.0)
                try:
                    if not hwnd:
                        hwnd = self._main_hwnd(user32)
                        if not hwnd:
                            continue
                    on_screen = window_on_screen(
                        self._visible,
                        user32.IsWindowVisible(hwnd),
                        user32.IsIconic(hwnd),
                    )
                    fg = user32.GetForegroundWindow()
                    focused = bool(fg) and (
                        fg == hwnd or bool(user32.IsChild(hwnd, fg)))
                    key = (on_screen, focused)
                    if key != last_key:
                        prev_screen = None if last_key is None else last_key[0]
                        last_key = key
                        self._apply_page_gpu(on_screen, focused)
                        if prev_screen is None or on_screen != prev_screen:
                            self._overlay_follow(on_screen)
                            if on_screen:
                                # A restore that bypassed show() re-adds it.
                                self.drop_taskbar_button()
                    elif (not on_screen and not self._suspended
                          and not self._suspend_queued):
                        # First TrySuspend can miss (CoreWebView2 not ready).
                        # Do not wait for another visibility edge.
                        self._suspend_webview(True)
                    dpi = self._window_dpi(hwnd)
                    if dpi and dpi != last_dpi:
                        if last_dpi:
                            self._rescale_for_dpi(last_dpi, dpi)
                        last_dpi = dpi
                except Exception:
                    hwnd = 0
                    last_key = None

        threading.Thread(target=watch, daemon=True).start()
        self._arm_move_quiet()

    def _arm_move_quiet(self):
        """Drop the live glass blur while the window is being dragged.

        WebView2 flashes a transparent page when a backdrop-filter is
        resampled mid-move. One class for the drag, cleared once the
        form has sat still. LocationChanged arrives on the GUI thread,
        and evaluate_js from that thread deadlocks, so the script runs
        on a worker.
        """
        def go():
            native = getattr(self.window, "native", None)
            if native is None or getattr(self, "_move_hooked", False):
                return

            def on_change(_sender, _args):
                self._note_window_motion()

            self._move_handler = on_change
            try:
                native.LocationChanged += on_change
                native.SizeChanged += on_change
                self._move_hooked = True
            except Exception as exc:
                self._log("[Window] move quiet hook failed: %s" % exc)

        try:
            _run_on_gui(self, go, wait=False)
        except Exception as exc:
            self._log("[Window] move quiet hook failed: %s" % exc)

    def _note_window_motion(self):
        self._move_until = time.monotonic() + 0.2
        if getattr(self, "_move_watch", False):
            return
        self._move_watch = True

        def run():
            self._set_moving(True)
            try:
                while not self._quitting and time.monotonic() < self._move_until:
                    time.sleep(0.05)
            finally:
                self._move_watch = False
                if not self._quitting:
                    self._set_moving(False)

        threading.Thread(target=run, name="NebulaMoveQuiet", daemon=True).start()

    def _set_moving(self, on):
        win = getattr(self, "window", None)
        if win is None:
            return
        try:
            win.evaluate_js(
                "window.setMoving && window.setMoving(%s)"
                % ("true" if on else "false"))
        except Exception:
            pass

    def start_wake_listener(self):
        """Second Start Menu launch pulses WAKE_EVENT_NAME → show this window."""
        def listen():
            kernel32 = ctypes.windll.kernel32
            # CreateEventW(lpAttributes, bManualReset, bInitialState, lpName)
            handle = kernel32.CreateEventW(None, True, False, WAKE_EVENT_NAME)
            if not handle:
                return
            try:
                while not self._quitting:
                    # WAIT_OBJECT_0 == 0
                    rc = kernel32.WaitForSingleObject(handle, 500)
                    if rc == 0:
                        kernel32.ResetEvent(handle)
                        self.call_soon(self.show)
            finally:
                try:
                    kernel32.CloseHandle(handle)
                except Exception:
                    pass

        threading.Thread(target=listen, name="NebulaWake", daemon=True).start()

    def _main_hwnd(self, user32):
        """This process's main form, not a leftover 'Nebula' title."""
        native = getattr(self.window, "native", None) if self.window else None
        if native is not None:
            handle = getattr(native, "Handle", None)
            if handle is not None:
                try:
                    value = int(handle)
                except (TypeError, ValueError):
                    value = 0
                    for name in ("ToInt64", "ToInt32"):
                        fn = getattr(handle, name, None)
                        if fn is not None:
                            try:
                                value = int(fn())
                            except Exception:
                                value = 0
                            break
                if value:
                    return value
        return user32.FindWindowW(None, "Nebula")

    @staticmethod
    def _window_dpi(hwnd):
        """Effective DPI of the monitor this window is on, or 0."""
        try:
            return int(ctypes.windll.user32.GetDpiForWindow(hwnd))
        except Exception:
            return 0

    def _rescale_for_dpi(self, old_dpi, new_dpi):
        """Keep the window's logical size when it changes to other scaling.

        Per-monitor awareness means Windows stops stretching for us and sends
        WM_DPICHANGED expecting the app to resize itself. WinForms under
        pythonnet does not, so the window kept its *physical* size: 1280x808 of
        design units is 1920x1212 physical at 150%, and dragging that onto a
        100% monitor leaves a 1920px-wide window - it "goes huge". WebView2
        rescales its own content on the DPI change, so only the frame is wrong.

        Polling at 1s rather than handling WM_DPICHANGED because subclassing
        the WndProc through pythonnet is far more machinery than a resize that
        can lag a frame.
        """
        try:
            rect = self.sizer.rescale(old_dpi, new_dpi)
            self._log("[Window] Monitor DPI %d -> %d, now %s." % (old_dpi, new_dpi, rect))
        except Exception as exc:
            self._log("[Window] DPI rescale failed: %s" % exc)

    def _overlay_follow(self, on_screen):
        """The mini overlay is retired. Hide one left over from an older run.

        It used to stand in for the main window while a recording was going
        and this window was off screen. That bar is not wanted.
        """
        try:
            self.hide_mini()
        except Exception as exc:
            self._log("[Overlay] %s" % exc)

    def start_tray(self):
        self._tray = tray_app.build_tray_icon(self, None)
        return self._tray

    def start_taskbar_icon(self):
        """Hover-only orbit on the taskbar / Alt-Tab icon.

        Resting = static mark. Cursor on our taskbar button → orbit frames via
        Form.Icon / WM_SETICON. Constant spin is too distracting and was
        deliberately retired; see spike/taskbar_icon.py.
        """
        from spike import taskbar_icon
        taskbar_icon.start(self)

    def tray_status(self):
        """Everything the menu and tooltip need, in one snapshot."""
        state = self.hero_state()
        heading = {
            "recording": "Recording",
            "paused": ("Paused — stream ended"
                       if self._pause_reason == "session" else "Paused"),
            "idle": "Watching for a game",
            "monitoring_paused": "Monitoring paused",
            "disconnected": ("Looking for OBS" if self._connecting
                             else "OBS disconnected"),
        }[state]

        game = self._current_game or self._tray_game
        elapsed = self._tray_elapsed
        if state in ("recording", "paused") and game:
            detail = "%s \u00b7 %s" % (game, elapsed) if elapsed else game
            if state == "paused" and self._pause_reason == "session":
                detail = ("%s \u00b7 stream ended" % detail) if detail else "stream ended"
        elif state == "disconnected":
            detail = "%s:%s" % (self.config.get("obs_host", "localhost"),
                                self.config.get("obs_port", 4455))
        elif state == "monitoring_paused":
            detail = "Nothing will record until you resume"
        elif game:
            detail = game
        else:
            detail = "No game in focus"

        pending = self._offload_pending
        reach = self._offload_reachability
        if pending and reach and str(reach).startswith("nas_down"):
            wait = "%d clip%s waiting on NAS" % (
                pending, "s" if pending != 1 else "")
            if state == "idle" and detail == "No game in focus":
                detail = wait
            elif state == "idle":
                detail = "%s \u00b7 %s" % (detail, wait)

        monitoring = bool(self.monitor and self.monitor._running)
        return {"state": state, "heading": heading, "detail": detail,
                "monitoring": monitoring,
                # Only the live target: _tray_game can be the last game seen,
                # and the hero must never name a game that is not on the file.
                "game": (self._current_game
                         if state in ("recording", "paused") else None)}

    def refresh_tray_icon(self):
        if not self._tray:
            return
        state = self.tray_status()["state"]
        icon_state = ("recording" if state in ("recording", "paused") else
                      "disconnected" if state == "disconnected" else "idle")
        if icon_state == self._tray_state:
            return
        # tray_app owns the swap so the recording arc has one implementation
        # for both renderers - see set_tray_state.
        tray_app.set_tray_state(self._tray, icon_state)
        self._tray_state = icon_state

    # --- OBS connect ----------------------------------------------------

    def autostart(self, force=False):
        """Launch OBS if needed, connect on a worker, start the monitor.

        ``force=True`` (hero Retry) cancels an in-flight attempt so a hung
        websocket handshake cannot block every later click.
        """
        if not self.monitor or not self.obs:
            return
        if self._quitting:
            return
        already_up = bool(self.obs.connected and self.monitor._running)
        if already_up and not force:
            return
        if self._connecting and not force:
            return
        self._connect_gen += 1
        gen = self._connect_gen
        self._connecting = True
        self._abort_connect = False
        self._clear_obs_meta()
        host = self.config.get("obs_host") or "localhost"
        port = self.config.get("obs_port") or 4455
        self._log("[OBS] Looking for OBS on %s:%s..." % (host, port))

        def worker():
            meta = {}
            try:
                ensure_obs_running(self.config.get("obs_path"), log=self._log)
                if gen != self._connect_gen or self._abort_connect:
                    return
                self.obs.connect()
                if gen != self._connect_gen or self._abort_connect:
                    try:
                        self.obs.disconnect()
                    except Exception:
                        pass
                    return
                meta = self._fetch_obs_meta()
            except Exception as exc:
                error = exc
                # OBS often needs a few seconds after process start before
                # obs-websocket accepts Hello. Keep trying while the process
                # is up; do not sit here if OBS never launched.
                if is_obs_running() and not self._abort_connect:
                    deadline = time.monotonic() + 20.0
                    last = error
                    while time.monotonic() < deadline:
                        if gen != self._connect_gen or self._abort_connect:
                            return
                        try:
                            self.obs.connect()
                            if gen != self._connect_gen or self._abort_connect:
                                try:
                                    self.obs.disconnect()
                                except Exception:
                                    pass
                                return
                            meta = self._fetch_obs_meta()
                            last = None
                            break
                        except Exception as retry_exc:
                            last = retry_exc
                            time.sleep(0.5)
                    if last is None:
                        self.call_soon(lambda m=meta: self._connect_succeeded(m))
                        return
                    error = last
                if gen == self._connect_gen:
                    self.call_soon(lambda: self._connect_failed(error))
                return
            finally:
                if gen == self._connect_gen:
                    self._connecting = False
            # Every other checkpoint in this worker is generation-guarded;
            # the success path was not. "Retry now" while a previous attempt
            # was still in _fetch_obs_meta() therefore let the *old* attempt
            # report success - with stale version/scene/handshake - and
            # _connect_succeeded could not tell, because autostart() clears
            # _abort_connect for the new attempt on its way in.
            if gen != self._connect_gen or self._abort_connect:
                return
            self.call_soon(lambda m=meta: self._connect_succeeded(m))

        threading.Thread(target=worker, daemon=True).start()

    def _fetch_obs_meta(self):
        meta = {
            "handshake_ms": self.obs.last_handshake_ms,
            "version": "",
            "video_label": "",
            "scene": "",
        }
        try:
            meta["version"] = _short_obs_version(self.obs.get_version())
        except OBSError:
            pass
        try:
            meta["video_label"] = _format_video_label(self.obs.get_video_settings())
        except OBSError:
            pass
        try:
            meta["scene"] = self.obs.get_current_program_scene() or ""
        except OBSError:
            pass
        return meta

    def _apply_obs_meta(self, meta):
        if not meta:
            return
        with self._state_lock:
            self._handshake_ms = meta.get("handshake_ms")
            self._obs_version = meta.get("version") or ""
            self._video_label = meta.get("video_label") or ""
            self._scene_name = meta.get("scene") or ""

    def _clear_obs_meta(self):
        with self._state_lock:
            self._obs_version = ""
            self._handshake_ms = None
            self._video_label = ""
            self._scene_name = ""
        self._clear_preview_still()

    def _connect_failed(self, error):
        if self._abort_connect:
            return
        try:
            delay = float(self.config.get("reconnect_interval_seconds") or 10)
        except (TypeError, ValueError):
            delay = 10.0
        delay = max(1.0, min(delay, 30.0))
        if is_obs_running():
            self._log("[Monitor] OBS is running but its WebSocket server isn't "
                      "accepting connections. In OBS: Tools -> WebSocket Server "
                      "Settings -> tick 'Enable WebSocket server' (or restart OBS). "
                      "Retrying in %.0fs..." % delay)
        else:
            self._log("[Monitor] OBS not available yet (%s); retrying in %.0fs..."
                      % (error, delay))
        self._schedule_retry(delay)

    def _connect_succeeded(self, meta=None):
        if self._abort_connect:
            if self.obs.connected:
                self.obs.disconnect()
            self._clear_obs_meta()
            return
        self._apply_obs_meta(meta or {})
        self._monitoring_on = True
        with self._state_lock:
            self._obs_connected = True
            self._monitoring_paused = False
        self.monitor.start()
        self._log("[Monitor] Auto-started.")
        self._sync_replay_arming()
        self.refresh_tray_icon()
        self._poll_now()

    def _schedule_retry(self, delay):
        if self._quitting:
            return

        def retry():
            if not self._quitting:
                self.autostart()

        threading.Timer(delay, retry).start()

    def _on_connection_change(self, connected):
        with self._state_lock:
            self._obs_connected = bool(connected)
        if connected:
            def refresh():
                try:
                    meta = self._fetch_obs_meta()
                except Exception:
                    meta = {}
                self.call_soon(lambda m=meta: self._apply_obs_meta(m))
                self.call_soon(self.refresh_tray_icon)
            threading.Thread(target=refresh, daemon=True).start()
        else:
            self._clear_obs_meta()
            self.call_soon(self.refresh_tray_icon)

    def _on_monitor_state(self, **kwargs):
        def apply():
            if "game" in kwargs:
                self._current_game = kwargs["game"]
                if kwargs["game"]:
                    self._tray_game = kwargs["game"]
                if "capture" in kwargs:
                    self._capture_mode = kwargs.get("capture")
                elif not kwargs["game"]:
                    self._capture_mode = None
                self._sync_replay_arming()
            self.refresh_tray_icon()
        self.call_soon(apply)

    def _on_notify(self, event, display_name, details=None):
        details = details or {}
        if event == "pause" and "reason" in details:
            self._pause_reason = details.get("reason")
        elif event in ("resume", "stop", "start"):
            self._pause_reason = None
        self._log("[Monitor] %s %s" % (event, display_name))
        # 2i: one slot for the whole process life - replace in place,
        # never stack. The window owns that rule; this only feeds it.
        try:
            self._windows.toast_replace(event, display_name, details)
        except Exception as exc:
            self._log("[Toast] %s" % exc)
        self.call_soon(self.refresh_tray_icon)

    # --- status poll ----------------------------------------------------

    def start_poll(self):
        """Begin the single self-rescheduling GetRecordStatus chain."""
        self._poll_now()

    def _stop_poll(self):
        with self._poll_lock:
            if self._poll_timer:
                self._poll_timer.cancel()
                self._poll_timer = None

    def _schedule_poll(self, delay):
        if self._quitting:
            return
        with self._poll_lock:
            if self._poll_timer:
                self._poll_timer.cancel()
            self._poll_timer = threading.Timer(delay, self._poll_tick)
            self._poll_timer.daemon = True
            self._poll_timer.start()

    def _poll_tick(self):
        if self._quitting:
            return
        self._poll_obs_status()
        delay = 1.0 if self._visible else 5.0
        self._schedule_poll(delay)

    def _poll_now(self):
        with self._poll_lock:
            if self._poll_timer:
                self._poll_timer.cancel()
                self._poll_timer = None
        self._poll_tick()

    def _poll_obs_status(self):
        # Timer.cancel() cannot stop a callback that has already begun, so
        # _poll_now() - called from the connect path and from pause/resume
        # monitoring - could start a second poll on top of a running one:
        # two GetRecordStatus round trips, and two preview screenshots
        # racing on the same check-then-set of _preview_last_fetch. If one
        # is already in flight, come back in a moment instead.
        if not self._poll_running.acquire(blocking=False):
            self._schedule_poll(0.05)
            return
        try:
            self._poll_obs_status_locked()
        finally:
            self._poll_running.release()

    def _poll_obs_status_locked(self):
        is_recording = False
        is_paused = False
        if self.obs and self.obs.connected:
            try:
                status = self.obs.get_record_status()
                is_recording = bool(status.get("outputActive"))
                is_paused = bool(status.get("outputPaused"))
                if is_recording:
                    total_seconds = status.get("outputDuration", 0) // 1000
                    hh, rem = divmod(total_seconds, 3600)
                    mm, ss = divmod(rem, 60)
                    elapsed = "%02d:%02d:%02d" % (hh, mm, ss)
                    written = status.get("outputBytes", 0)
                    duration_ms = status.get("outputDuration", 0)
                    with self._state_lock:
                        self._tray_elapsed = elapsed
                        self._last_written_bytes = written
                        text = compute_bitrate(self._bitrate_sample, duration_ms, written)
                        self._bitrate_sample = (duration_ms, written)
                        if text:
                            self._bitrate_text = text
            except OBSError:
                pass

        with self._state_lock:
            was = (self._is_recording, self._is_paused, self._obs_connected)
            self._is_paused = is_paused
            self._is_recording = is_recording
            if self.obs:
                self._obs_connected = bool(self.obs.connected)
            now = (self._is_recording, self._is_paused, self._obs_connected)
            if not is_recording:
                self._bitrate_sample = None
                self._bitrate_text = ""
                self._tray_elapsed = ""
                self._last_written_bytes = 0

        if was != now:
            self.refresh_tray_icon()
            try:
                self._windows.dial_refresh()
            except Exception as exc:
                error = exc
                self._log("[Dial] status refresh failed: %s" % error)

        # Scene still for the OBS view, only while it is open.
        try:
            self._refresh_preview_still()
        except Exception as exc:
            self._log("[Preview] %s" % exc)

        # 2k: the overlay never shows while idle, so it is driven by the
        # same poll that owns the recording state rather than by a timer
        # of its own - one source of truth, one chain.
        try:
            self._windows.overlay_sync()
        except Exception as exc:
            self._log("[Overlay] %s" % exc)

    # --- transport ------------------------------------------------------

    def _toggle_record(self):
        self._transport("record")

    def _toggle_pause(self):
        self._transport("pause")

    def remote_command(self, action, timeout=8.0):
        """One verb from the phone, on the same path as the card's buttons.

        The buttons toggle; a phone's view can be seconds old, so each verb
        names the state it expects and a mismatch does nothing.
        """
        if action == "replay":
            if not self.replay or not self.replay.armed:
                return {"ok": False, "problem": "The replay buffer isn't running."}
            saved = self.replay.save()
            return {"ok": bool(saved), "outcome": "Replay saved." if saved else None,
                    "problem": None if saved else "OBS would not save the replay."}
        verb, want = {
            "start": ("record", ("idle",)),
            "stop": ("stop", ("recording", "paused")),
            "pause": ("pause", ("recording",)),
            "resume": ("pause", ("paused",)),
        }[action]
        box = {"problem": "Nebula is still working on that."}
        finished = threading.Event()

        def done(result):
            box["problem"] = result.get("problem")
            box["outcome"] = result.get("outcome")
            finished.set()

        self.call_soon(lambda: self._transport(verb, want=want, done=done))
        finished.wait(timeout)
        return {"ok": not box["problem"], "outcome": box.get("outcome"),
                "problem": box["problem"]}

    def _transport(self, action, want=None, done=None):
        if not self.obs:
            self._log("[Manual] Ignored %s — OBS is not connected." % action)
            if done:
                done({"problem": "OBS isn't connected."})
            return
        if self._transport_busy:
            self._log("[Manual] Ignored %s — another transport is still running."
                      % action)
            if done:
                done({"problem": "Nebula is busy with another command."})
            return
        self._transport_busy = True
        prior = self.monitor._recording_target if self.monitor else None
        hold_basename = prior[1] if prior else None
        hold_name = prior[2] if prior else None

        def worker():
            result = {"action": action, "stopped": False, "event": None,
                      "outcome": None, "problem": None,
                      "hold_basename": hold_basename, "hold_name": hold_name}
            try:
                status = self.obs.get_record_status()
                recording = bool(status.get("outputActive"))
                paused = bool(status.get("outputPaused"))
                state = ("paused" if paused else "recording") if recording else "idle"
                if want is not None and state not in want:
                    result["problem"] = {
                        "idle": "Nothing is recording.",
                        "paused": "The recording is already paused.",
                        "recording": "It is already recording.",
                    }[state]
                elif action == "stop" or (action == "record" and recording):
                    if not recording:
                        result["outcome"] = "Nothing is recording."
                    else:
                        # Before StopRecord. The monitor polls on its own
                        # clock, and a stop it has not been told about looks
                        # like the game is still there and the recording
                        # simply ended, so it starts another. The hero's
                        # Stop button is action "record", so it has to arm
                        # the hold-off on this path too, not only "stop".
                        if self.monitor:
                            self.monitor.note_manual_stop(
                                hold_basename, hold_name)
                            result["hold_noted"] = True
                        self.obs.stop_record()
                        result.update(stopped=True, event="stop",
                                      outcome="Recording stopped.")
                elif action == "record":
                    if (self.monitor and self.monitor._hold_off
                            and self.monitor._hold_off_pending is not None):
                        self.monitor.accept_record_prompt()
                        result.update(event="start",
                                      outcome="Recording started.")
                    elif self.monitor and self.monitor._running:
                        # Same scan as the dial's Record a game: the file
                        # lands in the game's folder. A bare StartRecord
                        # wrote into whichever folder OBS was last given,
                        # and the monitor then cut it for the real game.
                        target, candidates = self.monitor.record_now()
                        live = bool((self.obs.get_record_status() or {})
                                    .get("outputActive"))
                        if target is None and (live or candidates):
                            if not live:
                                raise OBSError("a game was found but "
                                               "recording did not start")
                        elif target is None:
                            # Nothing to name it after (Record pressed in
                            # Nebula's own window, say): film the desktop,
                            # filed as Desktop rather than the last game.
                            from obsauto.monitor import game_folder_under
                            folder = game_folder_under(
                                self.config["recording_root"], "Desktop")
                            os.makedirs(folder, exist_ok=True)
                            self.obs.set_record_directory(folder)
                            self.obs.start_record()
                            result["game"] = "Desktop"
                        result.update(event="start",
                                      outcome="Recording started.")
                    else:
                        self.obs.start_record()
                        result.update(event="start", outcome="Recording started.")
                elif not recording:
                    result["outcome"] = "Nothing is recording - nothing to pause."
                elif paused:
                    self.obs.resume_record()
                    result.update(event="resume", outcome="Recording resumed.")
                else:
                    self.obs.pause_record()
                    result.update(event="pause", outcome="Recording paused.")
            except OBSError as exc:
                result["problem"] = str(exc)
            except Exception as exc:
                # Not just OBSError: a dropped websocket raises out of
                # OBSClient.call()'s send() as a plain socket error. That
                # killed this thread before it could hand back, leaving
                # _transport_busy stuck True - after which every Record,
                # Pause and Stop, on the card, the palette and the overlay,
                # silently did nothing until the app was restarted.
                result["problem"] = "%s: %s" % (type(exc).__name__, exc)
            finally:
                self.call_soon(lambda r=result: self._transport_done(r))
                if done:
                    self.call_soon(lambda r=result: done(r))

        threading.Thread(target=worker, daemon=True).start()

    def _transport_done(self, result):
        self._transport_busy = False
        if result["problem"]:
            verb = {
                "record": "start/stop",
                "stop": "stop",
                "pause": "pause/resume",
            }.get(result["action"], result["action"])
            self._log("[Manual] Could not %s recording: %s" % (verb, result["problem"]))
        else:
            self._log("[Manual] %s" % result["outcome"])
            if result.get("stopped"):
                # A manual stop bypasses the monitor's on_state, so the hero
                # would keep naming the game that just stopped.
                self._current_game = None
            if result.get("game"):
                self._current_game = result["game"]
            if result.get("stopped") and self.monitor:
                self.monitor._recording_target = None
                if not result.get("hold_noted"):
                    self.monitor.note_manual_stop(
                        result.get("hold_basename"), result.get("hold_name"))
                try:
                    name = result.get("hold_name") or "Recording"
                    self._windows.toast_replace("stop", name)
                except Exception as exc:
                    self._log("[Toast] %s" % exc)
            elif result.get("event") == "start" and self.monitor:
                self.monitor.clear_hold_off()
        self._poll_now()

    def _on_record_prompt(self, basename, display_name, reason, target):
        b, n, r = basename, display_name, reason

        def show():
            if reason == "same":
                title = "Record again?"
                sub = n or b or "this game"
            else:
                title = "Record this game?"
                sub = n or b or "this game"
            self._log("[Monitor] Prompt: %s (%s)" % (sub, r))

            def accept():
                if self.monitor:
                    self.monitor.accept_record_prompt()
                self._poll_now()

            def dismiss():
                if self.monitor:
                    self.monitor.dismiss_record_prompt(b)

            try:
                self._windows.toast_replace(
                    "prompt", sub, {"title": title},
                    actions=[("Record", accept), ("Not now", dismiss)],
                    on_timeout=dismiss,
                )
            except Exception as exc:
                self._log("[Toast] %s" % exc)

        self.call_soon(show)

    def _on_unknown_app(self, basename, display_name):
        """One toast for a foreground app Nebula has never classified."""
        b = basename
        n = display_name or basename

        def show():
            self._log("[Monitor] Asking about %s" % n)

            def accept():
                self._resolve_unknown(b, True, n)

            def dismiss():
                self._resolve_unknown(b, False, n)

            try:
                self._windows.toast_replace(
                    "prompt", n, {"title": "Record this?"},
                    actions=[("It's a game", accept), ("Not a game", dismiss)],
                )
            except Exception as exc:
                self._log("[Toast] %s" % exc)

        self.call_soon(show)

    def _resolve_unknown(self, basename, is_game, display_name):
        classifier = getattr(self, "classifier", None)
        if classifier is None:
            return
        try:
            item = classifier.pop_pending_item(basename)
        except Exception:
            item = None
        basenames = item[0] if item else [basename]
        try:
            classifier.resolve_review(
                basenames, is_game, display_name if is_game else None)
            classifier.finish_review(basename)
        except Exception as exc:
            self._log("[Classifier] %s" % exc)
        self._poll_now()

    def _stop(self):
        self._abort_connect = True
        if self.monitor:
            self.monitor.stop()
        if self.obs and self.obs.connected:
            self.obs.disconnect()
        self._clear_obs_meta()
        self._monitoring_on = False
        with self._state_lock:
            self._obs_connected = False
            self._is_recording = False
            self._is_paused = False
            self._monitoring_paused = False
        self.refresh_tray_icon()

    # --- actions the tray menu can reach --------------------------------

    def open_palette(self):
        """Global hotkey -> show the window, then open the palette in it.

        7e's palette is in-window, so a *global* binding has two jobs: surface
        the window (it is a tray app, so it is usually hidden) and then tell the
        page to open. Doing only the second silently does nothing when hidden -
        which is what an in-window keydown alone already gives you.

        Runs on `keyboard`'s hook thread, so it goes through call_soon rather
        than touching the window from there.
        """
        def run():
            was_hidden = not self._visible
            if was_hidden:
                self.show()
            if not self.window:
                return
            try:
                # Give a freshly-shown window a moment to be focusable, or the
                # palette opens behind and the input never takes the caret.
                if was_hidden:
                    time.sleep(0.15)
                self.window.evaluate_js(
                    "window.openPalette && window.openPalette()")
            except Exception as exc:
                self._log("[Palette] Could not open: %s" % exc)

        self.call_soon(run)

    def show_mini(self):
        """The mini overlay stays hidden. Kept so older callers still resolve."""
        self.hide_mini()

    def hide_mini(self, restore=False):
        try:
            self._windows.overlay_hide(restore=restore)
        except Exception as exc:
            self._log("[Overlay] Could not hide: %s" % exc)

    def _open_recording_root(self):
        root = self.config.get("recording_root") or ""
        if not root or not os.path.isdir(root):
            self._log("[Tray] recording_root does not exist: %r" % root)
            return
        try:
            subprocess.Popen(["explorer", os.path.normpath(root)])
        except Exception as exc:
            self._log("[Tray] Could not open %s: %s" % (root, exc))

    def _toggle_monitoring(self):
        if not self.monitor:
            return
        if self.monitor._running:
            self.pause_monitoring()
        else:
            self.resume_monitoring()

    def pause_monitoring(self):
        """Stop watching for games, but keep the OBS websocket up.

        This used to go through `_stop()`, which disconnects. The hero card
        then had no way to tell "you pressed Pause monitoring" apart from
        "OBS fell over", so it showed the ember frame 2h - `Can't reach OBS`,
        `Retry now` - for a connection that was never lost. Hold the socket,
        stop only the watcher, and let the card say what actually happened.

        A recording already in progress is deliberately left alone: pausing
        the watcher means "stop starting and stopping things for me", not
        "cut the clip I'm in the middle of".
        """
        self.monitor.stop(keep_recording=True)
        self._monitoring_on = False
        with self._state_lock:
            self._monitoring_paused = True
        self._log("[Monitor] Monitoring paused - OBS stays connected.")
        self._sync_replay_arming()
        self.refresh_tray_icon()
        self._poll_now()

    def resume_monitoring(self):
        """Watch for games again. Reconnects first if OBS went away meanwhile."""
        with self._state_lock:
            self._monitoring_paused = False
        if self.obs and self.obs.connected:
            self.monitor.start()
            self._monitoring_on = True
            self._log("[Monitor] Monitoring resumed.")
            self._sync_replay_arming()
            self.refresh_tray_icon()
            self._poll_now()
        else:
            self.autostart()

    def _save_replay(self):
        """Save the buffered seconds. Reachable from the tray and the hotkey."""
        if not self.replay or not self.replay.armed:
            self._log("[Replay] Nothing armed - nothing to save.")
            return
        try:
            self.replay.save()
        except Exception as exc:
            self._log("[Replay] Save failed: %s" % exc)

    def start_replay(self):
        """Attach the buffer. Armed only if the user asked for it.

        v3 armed the buffer whenever monitoring started, so OBS held the last
        N seconds in RAM for the whole session whether or not anyone ever
        pressed the key. `replay.ram_estimate_mb()` puts that at ~33 MB at this
        machine's measured ~7.8 Mb/s (a 633 MB clip over 10:52) - real, but far
        from the memory sink it looked like. Still: it is a side feature, so it
        is now opt-in.

        `replay_arm_with_monitoring` is the switch and already exists in
        config.json. False means the buffer is only armed when explicitly
        asked for, via the tray or the hotkey.
        """
        if not self.obs:
            return None
        self.replay = replay_mod.ReplayBuffer(
            self.obs, self.config, on_log=self._log,
            on_saved=lambda path, game: self._log(
                "[Replay] Saved %s%s" % (path, " (%s)" % game if game else "")),
            on_state=lambda armed: self._log(
                "[Replay] Buffer %s." % ("armed" if armed else "disarmed")))

        if not self.replay.enabled:
            self._log("[Replay] Disabled in config - not attaching.")
            return self.replay

        if self.obs:
            # OBS announces the saved path later, on ReplayBufferSaved.
            # Without this hook the hotkey asks OBS to write a file and
            # Nebula never moves it into the game folder.
            self.obs.on_event = self.replay.handle_event

        seconds = self.replay.seconds
        est = replay_mod.ram_estimate_mb(self._bitrate_mbps() or 8.0, seconds)
        if self.config.get("replay_arm_with_monitoring"):
            self._log("[Replay] Arming with monitoring - OBS will hold ~%.0f MB "
                      "for the last %ds." % (est, seconds))
        else:
            self._log("[Replay] Available but not armed (~%.0f MB when armed). "
                      "Arm it from the tray or press the replay hotkey."
                      % est)
        return self.replay

    def _sync_replay_arming(self):
        """Arm or disarm from monitoring, the detected game, and its capture mode.

        A game set to buffer or both always arms while it is the current game.
        Record-only games follow the existing switches: arm with monitoring,
        and stay disarmed off a game when Games only is on.
        """
        replay = self.replay
        game = self._current_game
        capture = self._capture_mode
        if not replay or not replay.enabled:
            if (capture in ("buffer", "both") and game
                    and not getattr(self, "_replay_off_pushed", False)):
                self._log("[Replay] %s is set to the buffer, but instant "
                          "replay is off in Settings." % game)
            if replay and not getattr(self, "_replay_off_pushed", False):
                self._replay_off_pushed = True

                def push_off():
                    try:
                        ok = replay.release()
                    except Exception:
                        ok = False
                    if not ok:
                        self._replay_off_pushed = False

                threading.Thread(
                    target=push_off, name="ReplayOff", daemon=True).start()
            return
        self._replay_off_pushed = False
        replay.set_game(game)
        connected = bool(self.obs and self.obs.connected)
        monitoring = bool(self._monitoring_on)
        want = monitoring and connected
        if self.config.get("replay_only_for_games", True):
            want = want and bool(game)
        if not self.config.get("replay_arm_with_monitoring", True):
            want = want and bool(game)
        if capture in ("buffer", "both") and game and monitoring and connected:
            want = True

        def work():
            while True:
                with self._replay_sync_lock:
                    want_now = self._replay_want
                    game_now = self._replay_want_game
                    capture_now = self._replay_want_capture
                replay.set_game(game_now)
                if want_now == replay.armed:
                    with self._replay_sync_lock:
                        if (want_now == self._replay_want
                                and game_now == self._replay_want_game
                                and want_now == replay.armed):
                            self._replay_sync_running = False
                            return
                    continue
                if want_now:
                    ok = replay.arm(game_now)
                    if (not ok and replay.unavailable
                            and capture_now in ("buffer", "both")):
                        replay.enable_in_obs()
                else:
                    replay.disarm()
                with self._replay_sync_lock:
                    # Arm failed and nothing newer arrived: stop, don't spin.
                    # A later state change calls this again.
                    if (self._replay_want == want_now
                            and replay.armed != want_now):
                        self._replay_sync_running = False
                        return

        with self._replay_sync_lock:
            self._replay_want = want
            self._replay_want_game = game
            self._replay_want_capture = capture
            if self._replay_sync_running:
                return
            if want == replay.armed:
                return
            self._replay_sync_running = True
        threading.Thread(target=work, daemon=True).start()

    def toggle_replay_arm(self):
        """Arm or disarm on demand - what makes this a side feature."""
        if not self.replay or not self.replay.enabled:
            self._log("[Replay] Not available.")
            return
        try:
            if self.replay.armed:
                self.replay.disarm()
            else:
                self.replay.arm()
        except Exception as exc:
            self._log("[Replay] Could not toggle: %s" % exc)

    def _bitrate_mbps(self):
        """Last measured encoder rate, or None. Never a guessed default."""
        text = getattr(self, "_bitrate_text", "") or ""
        try:
            return float(text.split()[0])
        except (ValueError, IndexError):
            return None

    def _on_toggle_hotkey(self):
        self.call_soon(self._toggle_monitoring)

    # --- hotkeys ---------------------------------------------------------

    def start_hotkeys(self):
        cfg = self.config
        if self.monitor is not None:
            self.hotkeys.bind(
                "toggle", cfg.get("toggle_hotkey"),
                self._on_toggle_hotkey,
                scancode=cfg.get("toggle_hotkey_scancode"))
        else:
            self.hotkeys.defer("toggle", cfg.get("toggle_hotkey"),
                               "monitoring arrives in v4 step 2")
        if self.replay is not None and self.replay.enabled:
            self.hotkeys.bind("replay", cfg.get("replay_hotkey"),
                              self._save_replay,
                              scancode=cfg.get("replay_hotkey_scancode"))
        else:
            self.hotkeys.defer("replay", cfg.get("replay_hotkey"),
                               "replay is disabled in config")
        self.hotkeys.bind("palette", cfg.get("palette_hotkey"),
                          self.open_palette)
        # Local UDP trigger shares the hotkey's save path. Off unless a port
        # is configured; started here so its lifetime matches the hotkeys'.
        # Rebinding a hotkey calls this again. The previous socket is still
        # bound, so a second start fails and then quit() stops the new
        # (unbound) trigger and leaves the old one listening.
        old_trigger = getattr(self, "_udp_trigger", None)
        if old_trigger is not None:
            try:
                old_trigger.stop()
            except Exception:
                pass
            self._udp_trigger = None
        if cfg.get("replay_udp_port"):
            from .udp_trigger import UdpTrigger
            self._udp_trigger = UdpTrigger(self._save_replay, on_log=self._log)
            self._udp_trigger.start(cfg.get("replay_udp_port"))
        self._bind_dial()
        return self.hotkeys

    def _dial_menu_visible(self):
        """True once the plate is actually on screen.

        The knob opens on the first 0 while the window is still
        transparent. A second 0 in that moment would run row 0 and the
        menu would look like it never opened.

        The page bridge's ``ready()`` used to be required here as well.
        That call is one-shot, and it often lands before ``api.ready``
        exists, so the flag stayed clear for the whole open. Highlight
        and Esc do not consult it, which is why 8/2 and Esc worked and
        0 logged "menu not on screen yet" on a menu Anthony could see.
        Opacity is the signal that the plate has painted.
        """
        windows = getattr(self, "_windows", None)
        dial = getattr(windows, "dial", None) if windows is not None else None
        if dial is None:
            return True
        try:
            return (bool(dial._showing) and not bool(dial._closing)
                    and float(dial._opacity) > 0.5)
        except (TypeError, ValueError, AttributeError):
            return True

    def dial_status(self):
        """Header word and the pause-row label from the last OBS poll."""
        state = self.hero_state()
        armed = getattr(self._dial, "_armed", None) == DELETE_ROW
        return {
            "status": status_word(state),
            "pauseLabel": pause_label(state),
            "pauseStarts": state not in ("recording", "paused"),
            "recordLabel": record_label(state),
            "deleteLabel": DELETE_CONFIRM if armed else ROW_LABELS[DELETE_ROW],
            "deleteArmed": armed,
        }

    def _bind_dial(self):
        self._unbind_dial()
        self._dial_hook = hotkey_mod.hook(
            self._on_dial_event, suppress=True, on_log=self._log)
        self._bind_pad_dial()
        if self._dial_hook:
            self._log("[Dial] watching numpad 0 (Num Lock either way), "
                      "numpad 8/2 to move, 6 to run, 3 to close, "
                      "VK_VOLUME_UP 0xAF, VK_VOLUME_DOWN 0xAE, "
                      "VK_VOLUME_MUTE 0xAD")
            if _running_elevated():
                self._log("[Dial] Running elevated, so the knob still works "
                          "while an admin window is in front.")
            else:
                self._log("[Dial] Not elevated. An admin window in front "
                          "hides the knob.")

    def _unbind_dial(self):
        handle = getattr(self, "_dial_hook", None)
        self._dial_hook = None
        hotkey_mod.unhook(handle, on_log=self._log)
        self._unbind_pad_dial()

    def _bind_pad_dial(self):
        self._unbind_pad_dial()
        if not self.config.get("dial_from_dualsense", True):
            return
        from obsauto.dualsense_dial import PadDial
        watcher = PadDial(self._on_pad_dial, on_log=self._log)
        self._pad_dial = watcher
        watcher.start()
        self._log("[Dial] DualSense touchpad: click to open, swipe to move, "
                  "click to run, swipe left to close")

    def _unbind_pad_dial(self):
        watcher = getattr(self, "_pad_dial", None)
        self._pad_dial = None
        if watcher is not None:
            try:
                watcher.stop()
            except Exception as exc:
                self._log("[Dial] pad watcher stop failed: %s" % exc)

    def _on_pad_dial(self, kind):
        if self._quitting:
            return
        action = self._dial.handle_kind(kind)
        if action:
            self.call_soon(lambda a=action: self._dial_perform(a))

    def _on_dial_event(self, event):
        if self._quitting:
            return True
        allow, action = self._dial.handle(event)
        if action:
            self.call_soon(lambda a=action: self._dial_perform(a))
        return allow

    def _dial_perform(self, action):
        kind = action.get("type")
        windows = getattr(self, "_windows", None)
        if kind == "open":
            status = self.dial_status()
            self._log("[Dial] open status=%s" % status["status"])
            if windows is None:
                self._dial.abandon()
                return
            payload = dict(status)
            payload["index"] = self._dial.index
            payload["seed"] = random.randrange(1, 2 ** 31)
            bg, chosen_at = background_for_open(
                getattr(self, "_dial_bg", None),
                getattr(self, "_dial_bg_at", None),
                time.monotonic(),
                random.random,
            )
            self._dial_bg = bg
            self._dial_bg_at = chosen_at
            payload["bg"] = bg
            payload["epoch"] = action.get("epoch")
            windows.dial_open(payload)
        elif kind == "move":
            index = action.get("index", 0)
            self._log("[Dial] highlight %s" % self._dial_row_name(index))
            if windows is not None:
                windows.dial_highlight(index)
                windows.dial_refresh()
        elif kind == "arm":
            self._log("[Dial] delete armed — press again")
            if windows is not None:
                windows.dial_refresh()
        elif kind == "activate":
            index = action.get("index", 0)
            name = self._dial_row_name(index)
            self._log("[Dial] run %s" % name)
            token = action.get("token")
            try:
                self._dial_run(index)
            finally:
                if windows is None:
                    self._dial.note_closed(token)
                else:
                    windows.dial_close(token)
        elif kind == "close":
            self._log("[Dial] close")
            token = action.get("token")
            if windows is None:
                self._dial.note_closed(token)
                return
            windows.dial_close(token)
        elif kind == "choice_move":
            if windows is not None:
                windows.toast_choice("focus", action.get("index", 0))
        elif kind == "choice_pick":
            index = action.get("index", 0)
            self._log("[Dial] chooser pick %s" % index)
            if windows is not None:
                windows.toast_choice("pick", index)
        elif kind == "choice_dismiss":
            self._log("[Dial] chooser kept the current game")
            if windows is not None:
                windows.toast_choice("leave")

    def dial_choice_open(self, count, best_index):
        """Toast: the chooser is up. The knob walks its tiles until it closes."""
        self._dial.offer_choices(count, best_index)

    def dial_choice_closed(self):
        """Toast: the chooser is gone. The knob is the volume again."""
        self._dial.end_choices()

    def dial_point(self, index):
        """Highlight the row under the pointer. Does not run it."""
        action = self._dial.point(index)
        if action:
            self._dial_perform(action)

    def dial_choose(self, index):
        """Run the row that was clicked, including the delete confirm."""
        action = self._dial.choose(index)
        if action:
            self._dial_perform(action)

    def _dial_row_name(self, index):
        status = self.dial_status()
        if index == 1:
            return status["pauseLabel"]
        if index == RECORD_ROW:
            return status["recordLabel"]
        if index == DELETE_ROW:
            return status["deleteLabel"]
        if 0 <= index < len(ROW_LABELS):
            return ROW_LABELS[index]
        return "row %s" % index

    def _dial_run(self, index):
        action = row_action(index)
        if action == "show":
            self.show()
        elif action == "pause":
            # The row reads "Start recording" while nothing is recording.
            if self.hero_state() in ("recording", "paused"):
                self._toggle_pause()
            else:
                self._dial_record()
        elif action == "stop":
            self._transport("stop")
        elif action == "record":
            self._dial_record()
        elif action == "discard":
            self._discard_recording()

    def _dial_record(self):
        """Dial row 3: scan for open games now.

        Nothing recording: start the best game (HoYoverse first), or the
        window in front when no known game is open. Recording: offer the
        chooser with every open game. The scan is a full classify, so a game
        the background loop missed gets a second look.
        """
        monitor = self.monitor
        if not self.obs or monitor is None:
            self._log("[Dial] OBS is not connected - cannot record.")
            return
        if self._transport_busy:
            self._log("[Dial] Busy - record did not run.")
            return
        self._transport_busy = True

        def worker():
            result = {"mode": None, "target": None, "candidates": [],
                      "problem": None}
            try:
                status = self.obs.get_record_status() or {}
                if status.get("outputActive"):
                    result["mode"] = "switch"
                    result["candidates"] = monitor.rescan_games()
                    result["target"] = monitor._recording_target
                else:
                    result["mode"] = "start"
                    target, candidates = monitor.record_now()
                    result["target"] = target
                    result["candidates"] = candidates
            except Exception as exc:
                result["problem"] = "%s: %s" % (type(exc).__name__, exc)
            finally:
                self.call_soon(lambda r=result: self._dial_record_done(r))

        threading.Thread(target=worker, name="DialRecord", daemon=True).start()

    def _dial_record_done(self, result):
        self._transport_busy = False
        target = result.get("target")
        candidates = result.get("candidates") or []
        if result.get("problem"):
            self._log("[Dial] Record failed: %s" % result["problem"])
            self._toast_safe("error", "Recording", {"title": "Could not record"})
        elif result.get("mode") == "switch":
            current = target[1] if target else None
            if len(candidates) >= 2 or (candidates and current
                                        and candidates[0][1] != current):
                self._show_game_choice(candidates, current, switching=True)
            else:
                name = target[2] if target else "this game"
                self._log("[Dial] Only %s is open." % name)
                self._toast_safe("resume", name, {"title": "Only game open"})
        elif target is None:
            self._log("[Dial] No game found to record.")
            self._toast_safe("error", "Bring the game to the front",
                             {"title": "No game found"})
        elif len(candidates) >= 2:
            self._show_game_choice(candidates, target[1])
        # A single game: the monitor's own start toast already says so.
        self._poll_now()

    def _toast_safe(self, event, name, details=None):
        try:
            self._windows.toast_replace(event, name, details)
        except Exception as exc:
            self._log("[Toast] %s" % exc)

    # Chooser shows at most this many games; the rest are lower ranked.
    GAME_CHOICE_MAX = 3

    def _on_game_choice(self, candidates, chosen_basename):
        """Monitor thread: several games are open and the best is recording."""
        self.call_soon(lambda: self._show_game_choice(
            candidates, chosen_basename))

    def _show_game_choice(self, candidates, chosen_basename, switching=False):
        """The chooser toast: one tile per open game, with its real icon.

        The best game is already recording. Ignoring the toast keeps it;
        a tap on another tile switches the recording to that game.
        """
        from obsauto import app_icons
        games = list(candidates)[:self.GAME_CHOICE_MAX]
        if chosen_basename and chosen_basename not in {t[1] for t in games}:
            match = next((t for t in candidates if t[1] == chosen_basename),
                         None)
            if match is not None:
                games[-1] = match
        choices = []
        actions = []
        monitor = self.monitor
        for target in games:
            basename, name = target[1], target[2] or target[1]
            # The real exe icon. The monitor saw the full path this scan;
            # recording it first means a game Nebula has never drawn before
            # gets its own icon here, not a monogram.
            try:
                path = monitor.exe_path_for(basename) if monitor else None
                if path:
                    app_icons.remember(path)
                icon = app_icons.data_url(basename, name)
            except Exception as exc:
                self._log("[Toast] icon for %s: %s" % (basename, exc))
                icon = ""
            choices.append({"label": name, "icon": icon,
                            "best": basename == chosen_basename})
            actions.append((name, lambda b=basename, n=name: self._pick_game(b, n)))
        self._log("[Monitor] Chooser: %s" % ", ".join(c["label"] for c in choices))
        title = "Switch game?" if switching else "Which game?"
        try:
            self._windows.toast_replace(
                "pick", "", {"title": title}, actions=actions,
                choices=choices)
        except Exception as exc:
            self._log("[Toast] %s" % exc)

    def _pick_game(self, basename, name=None):
        monitor = self.monitor
        if monitor is None:
            return

        def worker():
            ok = False
            try:
                ok = monitor.choose_game(basename)
            except Exception as exc:
                self._log("[Monitor] Pick failed: %s" % exc)
            finally:
                if not ok:
                    self.call_soon(lambda: self._toast_safe(
                        "error", name or basename,
                        {"title": "Could not switch"}))
                self.call_soon(self._poll_now)

        threading.Thread(target=worker, name="GamePick", daemon=True).start()

    def _discard_recording(self):
        """Stop the live recording and move that file to the Recycle Bin.

        A second press is what reaches here. Nothing is recording, a drive
        with no bin, or a recycle that fails: the file stays on disk.
        """
        if not self.obs:
            self._log("[Dial] OBS is not connected — nothing to delete.")
            return
        if self._transport_busy:
            self._log("[Dial] Busy — delete did not run.")
            return
        self._transport_busy = True
        prior = self.monitor._recording_target if self.monitor else None
        hold_basename = prior[1] if prior else None
        hold_name = prior[2] if prior else None

        def worker():
            result = {
                "stopped": False, "recycled": False, "problem": None,
                "hold_basename": hold_basename, "hold_name": hold_name,
            }
            try:
                status = self.obs.get_record_status()
                if not status.get("outputActive"):
                    result["problem"] = "Nothing is recording."
                    return
                response = self.obs.stop_record() or {}
                result["stopped"] = True
                if self.monitor:
                    self.monitor.note_manual_stop(hold_basename, hold_name)
                path = response.get("outputPath")
                if not path:
                    result["problem"] = (
                        "OBS did not name the file. Left it on disk.")
                    return
                from obsauto.recycle import RecycleError, to_recycle_bin
                # Reject explicit shares here; the recycler checks the actual
                # volume (including mapped drives) before moving a local path.
                if path.startswith(("\\\\", "//")):
                    result["problem"] = (
                        "That drive has no Recycle Bin. The clip is still on disk.")
                    return
                last_error = None
                for _attempt in range(5):
                    try:
                        to_recycle_bin(path)
                        result["recycled"] = True
                        return
                    except RecycleError as exc:
                        last_error = exc
                        time.sleep(0.2)
                result["problem"] = (
                    "Could not recycle it (%s). The clip is still on disk."
                    % last_error)
            except Exception as exc:
                error = exc
                result["problem"] = "%s: %s" % (type(error).__name__, error)
            finally:
                self.call_soon(lambda r=result: self._discard_done(r))

        threading.Thread(target=worker, name="DialDiscard", daemon=True).start()

    def _discard_done(self, result):
        self._transport_busy = False
        if result.get("problem"):
            self._log("[Dial] %s" % result["problem"])
        elif result.get("recycled"):
            self._log("[Dial] Moved the recording to the Recycle Bin.")
        if result.get("stopped"):
            self._current_game = None
        if result.get("stopped") and self.monitor:
            self.monitor._recording_target = None
        if result.get("recycled"):
            try:
                name = result.get("hold_name") or "Recording"
                self._windows.toast_replace(
                    "stop", name, {"title": "Clip in the Recycle Bin"})
            except Exception as exc:
                error = exc
                self._log("[Toast] %s" % error)
        elif result.get("stopped") and result.get("problem"):
            try:
                self._windows.toast_replace(
                    "error", "Recording", {"title": "Clip kept"})
            except Exception as exc:
                error = exc
                self._log("[Toast] %s" % error)
        self._poll_now()

    def apply_obs_endpoint(self):
        """Point the live client at the saved host, port and password.

        ``OBSClient`` copies those at construction. Saving them in Settings
        used to update the log line and leave ``connect()`` on the old port.
        """
        obs = getattr(self, "obs", None)
        if obs is None:
            return
        obs.host = self.config.get("obs_host") or "localhost"
        try:
            obs.port = int(self.config.get("obs_port") or 4455)
        except (TypeError, ValueError):
            obs.port = 4455
        obs.password = self.config.get("obs_password") or ""
        try:
            obs.disconnect()
        except Exception:
            pass
        # A forced autostart clears a deliberate monitoring pause, and it
        # races the monitor's own reconnect (two connect() calls, one socket).
        # If the monitor is already looping, disconnect is enough: the next
        # tick dials the host and port we just wrote onto the client.
        if self._monitoring_paused:
            self._log("[OBS] Saved the connection settings. They apply "
                      "when monitoring resumes.")
            return
        if self.monitor is not None and getattr(self.monitor, "_running", False):
            self._log("[OBS] Saved the connection settings — reconnecting.")
            return
        self.call_soon(lambda: self.autostart(force=True))
