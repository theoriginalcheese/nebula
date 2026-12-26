"""Main polling loop: figures out which (if any) game should be recording
right now, and drives OBS accordingly.

State model: once locked onto a game, we stay locked onto it (sticky) even if
you alt-tab to Discord/a browser/whatever - only releasing when that game's
process actually exits. The open file keeps rolling through that alt-tab,
still pointed at the same game window. Display Capture sits under that
source while a game is open, and it is hidden for the length of the file
so an alt-tab cannot show the desktop through a hole. When no game is
open, the game sources are taken off the scene and Display Capture is
the picture. Recording pauses when you go idle, or when you pause it
yourself. A session-gated app (Moonlight) still pauses when its stream
drops, because local idle is meaningless there. Picking a *new* game to
lock onto prefers whichever window currently has focus, falling back to
scanning all visible windows only if the foreground window isn't a
classified game (e.g. a launcher window is briefly focused while the game
itself loads in the background).

On a change, we stop whatever OBS is currently recording and, if there's a
new target, create its folder, retarget capture at the right window, and
start a fresh recording. Most games use the shared Game Capture source.
cs2.exe refuses that hook (Trusted Mode), and Roblox cannot be game
captured at all, so those are filmed by Window Capture through Windows
Graphics Capture, matched by exe. Game Capture is parked so it does not
keep injecting. This covers
game-switch, game-close, and idle-pause/resume with one piece of logic.

Exception: while Discord has an *active voice/video call* (see
``discord_detect.discord_voice_active``), a game switch does **not** stop the
recording. Capture is retargeted in place and ``SetRecordDirectory`` points at
the new game's folder for any subsequent segment OBS opens. When the call ends
and no game is in focus, idle/stop behaviour resumes as usual.
"""

import ctypes
import os
import re
import shutil
import subprocess
import threading
import time

import psutil

from . import app_icons
from . import emulators
from . import gamepad_activity
from . import profiles
from . import session_log
from .classifier import resolve_capture

try:
    import win32gui
    import win32process
except ImportError:  # pragma: no cover
    win32gui = None
    win32process = None

from .obs_client import OBSError, is_not_ready_error
from .recycle import RecycleError, to_recycle_bin
from . import discord_detect
from . import audio_routes
from .window_id import encode_obs_window_id
from . import mic_policy
from .obs_layout import apply_obs_layout, clear_stop_hotkey
from . import session_detect
from .audio_detect import AudioKeepAlive

_INVALID_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
# Device names Windows refuses as file/folder names regardless of extension
# or case: CreateDirectory("CON") fails, "NUL.mkv" writes nowhere.
_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)
_UNSET = object()


def _review_label(title, basename):
    """A short name for the "record this?" toast. Prefer the window title."""
    stem = os.path.splitext(basename or "")[0] or (basename or "this app")
    text = " ".join((title or "").split())
    if not text or len(text) > 60:
        return stem
    if text.lower() in {(basename or "").lower(), stem.lower()}:
        return stem
    return text


GAME_CAPTURE_INPUT_NAME = "Game Capture (Auto)"
WINDOW_CAPTURE_INPUT_NAME = "Window Capture (Auto)"
# These exes reject OBS's graphics hook. CS2 Trusted Mode refuses
# graphics-hook64.dll unless the game runs with -allow_third_party_software.
# Roblox's own compatibility entry says Game Capture cannot capture it.
# Game Capture then respawns its inject helper every few seconds, and that
# message hook stalls the game thread. Setting hotkey a second time re-arms
# the hook, so a source that is already on hotkey must be left alone.
# Window Capture method 2 (Windows Graphics Capture) films them instead. It
# keeps the game window even when another window is in front, but a
# minimised window (exclusive fullscreen after alt-tab) is a black frame.
HOOK_BLOCKED_EXES = frozenset({"cs2.exe", "robloxplayerbeta.exe"})
WINDOW_CAPTURE_WGC = 2
WINDOW_PRIORITY_EXE = 2

# HoYoverse games win whenever more than one game is open. Matched by exe,
# by install path (HoYoPlay puts every title under a HoYoverse folder) and by
# display name, so a renamed or newly released title still counts.
HOYO_EXES = frozenset({
    "zenlesszonezero.exe", "genshinimpact.exe", "yuanshen.exe",
    "starrail.exe", "bh3.exe",
})
HOYO_PATH_HINTS = ("hoyoverse", "mihoyo", "hoyoplay", "cognosphere")
HOYO_NAME_HINTS = ("zenless", "genshin", "honkai", "star rail")
# Launchers live in the same folders and are never the game.
HOYO_LAUNCHERS = frozenset({"hyp.exe", "hoyoplay.exe", "launcher.exe",
                            "hyplauncher.exe"})


def is_hoyo_game(basename, exe_path=None, display_name=None):
    """True for a HoYoverse game (ZZZ, Genshin, Star Rail, Honkai)."""
    base = (basename or os.path.basename(exe_path or "")).lower()
    if not base or base in HOYO_LAUNCHERS:
        return False
    if base in HOYO_EXES:
        return True
    path = (exe_path or "").lower()
    if any(hint in path for hint in HOYO_PATH_HINTS):
        return True
    name = (display_name or "").lower()
    return any(hint in name for hint in HOYO_NAME_HINTS)

# Apps whose recording should track a live *session*, not just the process
# being open. For a normal game, "process has a window" == "should record".
# For a streaming client like Moonlight, the app stays open at its host-list
# screen between streams, so recording is instead gated on whether a stream
# is actually live. Each value returns True (record) / False (pause) / None
# (can't tell - treated as record). Keyed by lowercase exe basename.
SESSION_GATES = {
    "moonlight.exe": session_detect.moonlight_session_active,
}


def sanitize_folder_name(name):
    """Turn a display name into exactly one folder name *inside* the
    recording root.

    Stripping the obviously-invalid characters is not enough: a name of
    ``..`` (or ``.``) survives that and ``os.path.join(root, "..")`` is the
    *parent* of the recording root - OBS would happily record to ``D:\\``.
    Windows also silently drops trailing dots and spaces, so ``"Foo."`` and
    ``"Foo"`` are the same folder, and reserved device names (``CON``,
    ``NUL``, ``COM1``...) cannot be created at all. Every one of those maps
    to a plain, single path segment here so the caller never has to think
    about it.
    """
    cleaned = _INVALID_CHARS.sub("_", name or "").strip()
    # Trailing dots/spaces are dropped by Win32; strip them ourselves so
    # ".", "..", "..." and "Game ." cannot mean "a different directory".
    cleaned = cleaned.rstrip(". ").strip()
    if not cleaned:
        return "Unknown"
    if cleaned.split(".", 1)[0].upper() in _RESERVED_NAMES:
        # Win32 checks the stem before the first dot, so "CON.mkv" is as
        # reserved as "CON"; a leading underscore changes the stem itself.
        cleaned = "_" + cleaned
    return cleaned


def game_folder_under(root, display_name):
    """``root/<sanitised display_name>``, guaranteed to stay under ``root``.

    ``sanitize_folder_name`` already makes escape impossible; this is the
    belt to its braces for the one call that hands OBS a record directory.
    If the joined path somehow lands outside the root, fall back to the
    ``Unknown`` folder rather than record anywhere else on the drive.
    """
    root_abs = os.path.abspath(root)
    folder = os.path.join(root, sanitize_folder_name(display_name))
    try:
        contained = os.path.commonpath([root_abs, os.path.abspath(folder)]) == root_abs
    except ValueError:  # different drives - definitely not under root
        contained = False
    if not contained:
        return os.path.join(root, "Unknown")
    return folder


def hook_blocked(exe):
    """Filmed through its window, never hooked. Anti-cheat refuses the hook
    in cs2 and Roblox. Emulators draw with Vulkan inside a Qt window: the
    hook went black on Lichii after the source had been parked for Roblox
    (2026-12-14, Splatoon Raiders), and Windows Graphics Capture does not
    depend on it at all."""
    exe = os.path.basename(exe or "").lower()
    return exe in HOOK_BLOCKED_EXES or emulators.is_emulator(exe)


def plan_capture_sources(exe, window_id, current_game_mode):
    """How to point OBS at this window without hooking a game that refuses it.

    A blocked exe is filmed by Window Capture through Windows Graphics
    Capture, matched by exe, and Game Capture is parked on hotkey, once.
    Sending hotkey again re-arms the hook. Every other game keeps the
    shared Game Capture source and the window source is hidden.
    """
    blocked = hook_blocked(exe)
    if blocked:
        game_settings = None
        if current_game_mode != "hotkey":
            game_settings = {"capture_mode": "hotkey"}
        return {
            "blocked": True,
            "game_settings": game_settings,
            "game_enabled": False,
            "window_settings": {
                "window": window_id,
                "method": WINDOW_CAPTURE_WGC,
                "priority": WINDOW_PRIORITY_EXE,
            },
            "window_enabled": True,
        }
    return {
        "blocked": False,
        # Audio on: whichever game capture wins the hook must carry the
        # game's sound, or the file has silent tracks.
        "game_settings": {"capture_mode": "window", "window": window_id,
                          "capture_audio": True},
        "game_enabled": True,
        "window_settings": None,
        "window_enabled": False,
    }


# Set by the monitor each tick: True while the game being recorded runs in an
# emulator, where a PlayStation pad is the usual input and Windows' idle
# clock cannot see it. Everywhere else the pad is not looked at at all.
_count_gamepad = False


def set_gamepad_counts(enabled):
    global _count_gamepad
    _count_gamepad = bool(enabled)


def get_idle_duration():
    idle = _input_idle_duration()
    if _count_gamepad:
        try:
            idle = min(idle, gamepad_activity.idle_seconds())
        except Exception:
            pass
    return idle


def _input_idle_duration():
    if os.name != "nt":
        from .linux_plat import idle_seconds
        return idle_seconds()

    class LASTINPUTINFO(ctypes.Structure):
        _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]

    lii = LASTINPUTINFO()
    lii.cbSize = ctypes.sizeof(lii)
    if ctypes.windll.user32.GetLastInputInfo(ctypes.byref(lii)):
        millis = ctypes.windll.kernel32.GetTickCount() - lii.dwTime
        return millis / 1000.0
    return 0.0


def _same_folder(a, b):
    """Whether two record paths name the same folder (OBS mixes slashes)."""
    if not a or not b:
        return False
    norm = lambda p: os.path.normcase(os.path.normpath(str(p)))
    return norm(a) == norm(b)


def _process_info(pid):
    try:
        proc = psutil.Process(pid)
        return proc.exe(), proc.name()
    except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
        return None, None


def is_obs_running():
    for proc in psutil.process_iter(["name"]):
        try:
            name = (proc.info["name"] or "").lower()
            if name in ("obs64.exe", "obs32.exe", "obs.exe", "obs"):
                return True
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return False


OBS_LAUNCH_TASK_NAME = "NebulaLaunchOBS"
# Flags OBS still documents. --disable-shutdown-check was removed in OBS 32,
# so the safe-mode prompt is cleared by deleting its sentinel instead.
OBS_LAUNCH_ARGS = (
    "--minimize-to-tray",
    "--disable-missing-files-check",
    "--disable-updater",
)
# OBS 32 leaves a directory. Older builds left a file named safe_mode.
_UNCLEAN_SENTINELS = (".sentinel", "safe_mode")


def obs_launch_task_exists():
    """True when the one-time NebulaLaunchOBS task is registered."""
    try:
        from .silent_proc import run_kwargs
        result = subprocess.run(
            ["schtasks", "/query", "/tn", OBS_LAUNCH_TASK_NAME],
            capture_output=True, text=True, timeout=8,
            **run_kwargs(),
        )
        return result.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _launch_via_scheduled_task(log):
    """This OBS install is set to always run as Administrator (needed for
    fullscreen capture of some games, e.g. Genshin/ZZZ) - a normal
    subprocess.Popen from this non-elevated app can't silently elevate a
    child process (fails with WinError 740). A pre-created Scheduled Task
    ("run with highest privileges") launches it elevated with no UAC
    prompt, since the one-time admin consent needed to *create* that task
    was already granted separately. No-ops (returns False) if the task
    doesn't exist on this machine - callers should fall back to a normal
    launch attempt."""
    try:
        from .silent_proc import run_kwargs
        result = subprocess.run(
            ["schtasks", "/run", "/tn", OBS_LAUNCH_TASK_NAME],
            capture_output=True, text=True, timeout=10,
            **run_kwargs(),
        )
        if result.returncode == 0:
            return True
        err = (result.stderr or result.stdout or "").strip().replace("\n", " ")
        if err:
            log("[OBS] Scheduled task %s did not run: %s"
                % (OBS_LAUNCH_TASK_NAME, err[:240]))
        return False
    except (OSError, subprocess.TimeoutExpired) as exc:
        log("[OBS] Scheduled task %s: %s" % (OBS_LAUNCH_TASK_NAME, exc))
        return False


def _wait_for_obs(timeout, log):
    """OBS's process can take several seconds to appear after schtasks / Popen."""
    deadline = time.monotonic() + max(0.5, float(timeout))
    while time.monotonic() < deadline:
        if is_obs_running():
            return True
        time.sleep(0.35)
    return is_obs_running()


def _wait_for_obs_exit(timeout, log):
    """Wait until obs64.exe is gone — used after killing a stuck shutdown."""
    deadline = time.monotonic() + max(0.5, float(timeout))
    while time.monotonic() < deadline:
        if not is_obs_running():
            return True
        time.sleep(0.35)
    if not is_obs_running():
        return True
    log("[OBS] OBS process still running after %.0fs; continuing anyway." % timeout)
    return False


def recover_stuck_obs(obs, config, log, on_connection_change=None):
    """Kill a zombie OBS (often hung mid-shutdown) and relaunch elevated."""
    log("[OBS] Frontend stuck not-ready — restarting OBS.")
    try:
        if obs.is_recording():
            log("[OBS] Skipping restart: OBS reports an active recording.")
            return False
    except OBSError:
        pass
    try:
        obs.disconnect()
    except Exception:
        pass
    for proc in psutil.process_iter(["name"]):
        try:
            if (proc.info.get("name") or "").lower() == "obs64.exe":
                proc.kill()
        except (psutil.NoSuchProcess, psutil.AccessDenied) as exc:
            log("[OBS] Could not stop obs64.exe: %s" % exc)
    _wait_for_obs_exit(15.0, log)
    ensure_obs_running(config.get("obs_path"), log=log, wait=25.0)
    deadline = time.monotonic() + 25.0
    last_exc = None
    while time.monotonic() < deadline:
        try:
            obs.connect()
            break
        except Exception as exc:
            last_exc = exc
            time.sleep(0.5)
    else:
        log("[OBS] Reconnect after restart failed: %s" % last_exc)
        if on_connection_change:
            on_connection_change(False)
        return False
    if not obs.wait_until_ready(timeout=60.0):
        log("[OBS] OBS restarted but still not accepting requests.")
        return False
    if on_connection_change:
        on_connection_change(True)
    log("[OBS] Restart complete — OBS is ready.")
    return True


def obs_config_dirs(obs_path=None):
    """Config folders OBS might have used for this install."""
    found = []
    appdata = os.environ.get("APPDATA")
    if appdata:
        found.append(os.path.join(appdata, "obs-studio"))
    if obs_path:
        # <root>/bin/64bit/obs64.exe → portable config at <root>/config/obs-studio
        root = os.path.dirname(os.path.dirname(os.path.dirname(
            os.path.abspath(obs_path))))
        found.append(os.path.join(root, "config", "obs-studio"))
    return found


def clear_unclean_shutdown_prompt(obs_path=None, log=lambda msg: None,
                                  config_dirs=None):
    """Drop the marker that makes OBS ask Safe Mode vs Start Normally.

    OBS writes it at launch and deletes it on a clean exit. A kill, a crash,
    or a forced shutdown leaves it behind, and the next start waits on that
    dialog — including for the websocket, so Nebula cannot drive OBS until
    someone clicks. Safe mode would also turn the websocket off, so the
    marker is removed and OBS starts normally. Never touched while OBS is
    already running: that file is how the live process records a clean exit.
    """
    if is_obs_running():
        return False
    dirs = (list(config_dirs) if config_dirs is not None
            else obs_config_dirs(obs_path))
    removed = False
    for cfg in dirs:
        if not cfg or not os.path.isdir(cfg):
            continue
        cfg_abs = os.path.abspath(cfg)
        for name in _UNCLEAN_SENTINELS:
            path = os.path.join(cfg_abs, name)
            if os.path.commonpath((cfg_abs, path)) != cfg_abs:
                continue
            try:
                if os.path.isdir(path) and not os.path.islink(path):
                    shutil.rmtree(path)
                    removed = True
                elif os.path.lexists(path) and not os.path.isdir(path):
                    os.remove(path)
                    removed = True
            except OSError as exc:
                log("[OBS] Could not clear startup prompt %s: %s" % (path, exc))
    if removed:
        log("[OBS] Unclean-shutdown prompt cleared — OBS will start normally.")
    return removed


def ensure_obs_running(obs_path, log=lambda msg: None, wait=20.0):
    """Launch OBS if it isn't already running. Used both for the initial
    connection (in case OBS isn't set to autostart with Windows) and for
    recovering after OBS crashes/closes mid-session.

    Prefers the elevated scheduled task (no UAC). Falls back to a normal
    ``Popen`` only if that task is missing — that path is not admin and
    will UAC or fail with WinError 740 if OBS is set to run as admin.
    """
    if is_obs_running():
        return True
    # Stop Recording has no key: the old End binding was hit by accident.
    # The cleared binding has to be on disk before OBS reads the profile;
    # a running OBS rewrites that file from its own hotkey list on exit.
    clear_stop_hotkey(obs_config_dirs(obs_path), log=log)
    # Before either launch path. The scheduled task's arguments are fixed
    # at registration time, so the flag-based workaround cannot be passed
    # through schtasks /run. Removing the sentinel covers both paths.
    clear_unclean_shutdown_prompt(obs_path, log=log)
    launched = False
    if _launch_via_scheduled_task(log):
        log("[OBS] Asked scheduled task %s to start OBS (elevated, no UAC)."
            % OBS_LAUNCH_TASK_NAME)
        launched = True
    elif not obs_launch_task_exists():
        log("[OBS] Scheduled task %s is missing — OBS cannot start elevated "
            "without a UAC prompt. Run scripts/setup-obs-elevated-task.ps1 "
            "once (approve UAC that one time)." % OBS_LAUNCH_TASK_NAME)
    if not launched:
        if not obs_path or not os.path.exists(obs_path):
            log("[OBS] obs_path is missing or not a file: %r" % (obs_path,))
            return False
        try:
            # --minimize-to-tray is OBS's own supported flag for this - more
            # reliable than fighting window state externally via CreateProcess
            # show flags, which OBS's own startup routine can just override.
            subprocess.Popen(
                [obs_path, *OBS_LAUNCH_ARGS],
                cwd=os.path.dirname(obs_path),
            )
            log("[OBS] Launched OBS (minimized, not elevated) from %s" % obs_path)
            launched = True
        except OSError as e:
            log("[OBS] Failed to launch OBS: %s" % e)
            if getattr(e, "winerror", None) == 740:
                log("[OBS] Windows refused a non-elevated start (error 740). "
                    "Run scripts/setup-obs-elevated-task.ps1 once so Nebula "
                    "can start OBS as admin without a prompt.")
            return False
    if launched and _wait_for_obs(wait, log):
        return True
    if launched:
        log("[OBS] OBS did not appear within %.0fs; websocket connect will retry."
            % wait)
    return is_obs_running()


def _window_info(hwnd):
    """(pid, exe_path, proc_name, title, class_name) for a single hwnd, or
    None if the process behind it can no longer be inspected."""
    _, pid = win32process.GetWindowThreadProcessId(hwnd)
    exe_path, proc_name = _process_info(pid)
    if exe_path is None:
        return None
    return (pid, exe_path, proc_name, win32gui.GetWindowText(hwnd), win32gui.GetClassName(hwnd))


def list_visible_windows():
    """Return [(pid, exe_path, proc_name, title, class_name)] for every
    process owning a visible, titled top-level window - i.e. things a person
    could actually be sitting in front of, as opposed to every background
    service."""
    if win32gui is None:
        return []

    hwnds = []

    def _callback(hwnd, _):
        if not win32gui.IsWindowVisible(hwnd):
            return True
        if not win32gui.GetWindowText(hwnd):
            return True
        if win32gui.GetParent(hwnd) != 0:
            return True
        hwnds.append(hwnd)
        return True

    win32gui.EnumWindows(_callback, None)

    results = []
    seen_pids = set()
    for hwnd in hwnds:
        info = _window_info(hwnd)
        if info and info[0] not in seen_pids:
            seen_pids.add(info[0])
            results.append(info)
    return results


def get_foreground_window_info():
    if os.name != "nt":
        from .linux_plat import foreground
        return foreground()
    if win32gui is None:
        return None
    hwnd = win32gui.GetForegroundWindow()
    if not hwnd or not win32gui.GetWindowText(hwnd):
        return None
    return _window_info(hwnd)


class Monitor:
    # Nebula's own windows, and the OBS it drives. Never worth reporting as
    # "the foreground that isn't a game".
    SELF_PROCESSES = {"nebula.exe", "python.exe", "pythonw.exe", "python3",
                      "obs64.exe", "obs32.exe", "obs.exe", "obs"}

    # After a manual Stop, wait this long before offering "record again?" for
    # the same game. A different game prompts as soon as it debounces in.
    HOLDOFF_SAME_GAME_SECONDS = 60
    # An emulator's title must stop naming the recorded game for this long
    # before that recording ends.
    EMULATOR_GRACE_S = 10.0
    # After a natural game-process exit, quiet window before auto-recording
    # that same basename again. Other games are unaffected.
    REOPEN_COOLDOWN_SECONDS = 30
    # How long OBS may reject every request with 207 before we kill/relaunch.
    NOT_READY_RECOVERY_AFTER_S = 45.0
    # Shorter threshold when OBS was already running at monitor start (zombie).
    NOT_READY_RECOVERY_ZOMBIE_S = 12.0
    # Minimum gap between automatic OBS restarts (stuck mid-shutdown).
    NOT_READY_RECOVERY_COOLDOWN_S = 120.0
    # Rate-limit repeated start-failure logs while OBS is not ready.
    START_FAIL_LOG_INTERVAL_S = 30.0

    def __init__(self, obs_client, classifier, config, on_log=None, on_state=None, on_notify=None,
                 on_connection_change=None, offloader=None, on_record_prompt=None,
                 on_unknown_app=None, on_game_choice=None):
        self.obs = obs_client
        self.classifier = classifier
        self.config = config
        from .idle_scene import GapTown, IdleScene
        self._idle_scene = IdleScene(obs_client, config, self.log)
        self._gap_town = GapTown(obs_client, config, self.log)
        self.offloader = offloader  # optional NAS offloader; None = feature off
        self.on_log = on_log or (lambda msg: None)
        self.on_state = on_state or (lambda **kwargs: None)  # game, folder, idle
        self.on_notify = on_notify or (lambda event, display_name, details=None: None)  # event: "start"|"stop"|"pause"|"resume"
        self.on_connection_change = on_connection_change or (lambda connected: None)
        # Fired when hold-off wants the UI to ask "Record again?" / "Record X?".
        # Args: basename, display_name, reason ("same"|"switch"), target tuple.
        self.on_record_prompt = on_record_prompt or (lambda *a, **k: None)
        # Fired once when the foreground app isn't a known game or non-game.
        # Args: basename, a short label (window title or exe stem).
        self.on_unknown_app = on_unknown_app or (lambda *a, **k: None)
        self._running = False
        self._thread = None
        self._recording_target = None  # (pid, basename, display_name, folder) or None
        self._applied_capture = None   # record | buffer | both for that target
        self._pending_target = _UNSET
        self._pending_count = 0
        self._recording_started_at = None
        self._last_reconnect_attempt = 0.0
        self._was_disconnected = False
        self._reconcile_pending = False
        self._auto_paused = False
        # Manual-stop hold-off: suppress auto StartRecord until the user
        # confirms via toast, starts recording manually, or the held games exit.
        self._hold_off = False
        self._hold_off_since = 0.0
        self._hold_off_basename = None   # game that was recording when Stop hit
        self._hold_off_skip = set()      # basenames the user said "Not now" to
        self._hold_off_prompted = None   # basename we last prompted for
        self._hold_off_pending = None    # full target tuple awaiting Accept
        # Natural close: same-game reopen quiet window (no prompt).
        self._reopen_cooldown_basename = None
        self._reopen_cooldown_until = 0.0
        self._last_foreground = None   # so the hero's foreground line only fires on change
        # (target, monotonic time) since an emulator's title stopped naming
        # the recorded game; see EMULATOR_GRACE_S.
        self._emu_gone = None
        # Which game the open file was on, and from when: [(target, t0), ...].
        # A Discord-call hold keeps one file across games; on stop it moves
        # to the folder of the game it spent longest on.
        self._file_games = []
        # Scene-name hint state (see _scene_display_hint).
        self._scene_cache = None
        self._scene_checked_at = 0.0
        self._last_scene_hint = None   # (scene, proc) last logged, so one line per change
        # Serialises every OBS start/stop transition. The worker loop is not
        # the only caller: the toast "Record" button and the webview transport
        # bar both drive _apply_target from their own threads. Without this,
        # an Accept racing a poll tick could double-start OBS and leave
        # _recording_target=None while OBS is actually recording.
        self._obs_lock = threading.RLock()
        # Bumped by note_manual_stop so an auto-apply that is already past its
        # decision point can notice the user said stop mid-flight.
        self._stop_epoch = 0
        self._audio_keep_alive = AudioKeepAlive(
            config.get("keep_alive_audio_processes", ["discord.exe", "rustcord.exe"]), on_log=self.log,
        )
        self._auto_pause_reason = None
        # Scene items we hid so Display Capture cannot show through Game
        # Capture. Restored when the recording ends. Empty means we hid nothing.
        self._hidden_display = []
        self._layout_applied = False
        self._obs_not_ready_since = None
        self._last_obs_recovery_at = 0.0
        self._last_start_fail_logged_at = 0.0
        self._last_mic_fail_log = 0.0
        self._last_audio_fail_log = 0.0
        self._obs_was_running_at_start = False
        # Set by start(): until then, a file OBS is already writing may be
        # picked up instead of split (see _adopt_running_recording).
        self._adopt_until = None
        # Last clean "in a call" we announced, so the log flips once.
        self._discord_call_open = False
        # More than one game open: ranked candidates from the last scan, the
        # game the user picked on the chooser toast (sticky until it exits),
        # the set we last offered so the chooser shows once per set, and a
        # throttled cache of "a HoYoverse game outranks what is recording".
        self._last_candidates = []
        self._exe_paths = {}
        self._user_pick = None
        self._choice_offered_key = None
        self._choice_offered_at = 0.0
        self._preempt_cache = None
        self._preempt_checked_at = 0.0
        # The loop and the dial/chooser worker threads all scan. One at a
        # time, so scene-hint, foreground and unknown-app state stay sane.
        self._scan_lock = threading.RLock()
        self.on_game_choice = on_game_choice or (lambda *a, **k: None)

    def log(self, msg):
        self.on_log(msg)

    def start(self):
        if self._running:
            return
        self._obs_was_running_at_start = is_obs_running()
        self._adopt_until = time.monotonic() + self.ADOPT_WINDOW_S
        self._running = True
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        self.log("[Monitor] Started.")

    def stop(self, keep_recording=False):
        """Stop watching. ``keep_recording`` leaves an open file rolling.

        Quit stops the recording with the watcher. Pause monitoring does not:
        it means "stop starting and stopping things for me", and the next
        start() takes the running file back (the adopt window).
        """
        self._running = False
        # After a pause the open file is Nebula's own: on resume, take it
        # back only if its game is still open, and don't wait for one.
        self._adopt_no_wait = bool(keep_recording)
        # Bump the epoch BEFORE taking the lock. The loop thread can be
        # sitting just outside _obs_lock with a target it already decided to
        # record; if stop() wins the lock first it finds nothing recording,
        # does nothing, and returns - and the loop then starts a recording
        # that nothing will ever stop, because the Monitor it belonged to is
        # gone. note_manual_stop() already used this epoch for exactly the
        # same race; stop() never did.
        self._stop_epoch += 1
        with self._obs_lock:
            if self.obs.connected and not keep_recording:
                prev_name = self._recording_target[2] if self._recording_target else "unknown"
                self._stop_current_recording(prev_name)
            self._recording_target = None
            self._pending_target = _UNSET
            self._pending_count = 0
            self._auto_paused = False
            self._auto_pause_reason = None
            self.clear_hold_off()
            self.clear_reopen_cooldown()
            # Don't leave OBS on the idle picture when Nebula stops watching:
            # a Record pressed in OBS itself would film the paper town.
            if self.obs.connected:
                # Nor the town over a game nobody is watching for any more.
                try:
                    self._gap_town.hide()
                except Exception as exc:
                    self.log("[Idle scene] Couldn't hide the town: %s" % exc)
                try:
                    self._idle_scene.to_record()
                except Exception as exc:
                    self.log("[Idle scene] Couldn't leave the idle scene: %s" % exc)
        self.log("[Monitor] Stopped.")

    def clear_reopen_cooldown(self):
        was = self._reopen_cooldown_basename
        self._reopen_cooldown_basename = None
        self._reopen_cooldown_until = 0.0
        if was:
            self.log(f"[Monitor] Same-game reopen cooldown cleared ({was}).")

    def _arm_reopen_cooldown(self, basename):
        needle = (basename or "").lower()
        if not needle:
            return
        wait = float(self.config.get(
            "same_game_reopen_cooldown_seconds", self.REOPEN_COOLDOWN_SECONDS))
        if wait <= 0:
            return
        self._reopen_cooldown_basename = needle
        self._reopen_cooldown_until = time.time() + wait
        self.log(f"[Monitor] Same-game reopen cooldown {wait:.0f}s for {needle}.")

    def _reopen_cooldown_active(self, basename):
        needle = (basename or "").lower()
        if not needle or not self._reopen_cooldown_basename:
            return False
        if needle != self._reopen_cooldown_basename:
            return False
        if time.time() >= self._reopen_cooldown_until:
            self.clear_reopen_cooldown()
            return False
        return True

    def note_manual_stop(self, basename=None, display_name=None):
        """UI clicked Stop. Suppress auto-restart until confirm / exit / clear."""
        # Invalidate any auto-apply already in flight on the worker thread:
        # it may have passed its debounce and be seconds into a stop-then-start
        # when this runs. The epoch check in _apply_target turns that apply
        # into an honest abort instead of overriding the user's Stop.
        self._stop_epoch += 1
        if not basename:
            # Runs on the Tk thread (marshalled from the Stop button), so the
            # lookup must be cache-only: peek() never triggers the lazy Steam
            # scan whose synchronous Store request would freeze the UI.
            hinted = self._find_new_game_target(peek_only=True)
            if hinted is not None:
                basename, display_name = hinted[1], hinted[2]
        self._hold_off = True
        self._hold_off_since = time.time()
        self._hold_off_basename = (basename or "").lower() or None
        self._hold_off_skip.clear()
        self._hold_off_prompted = None
        self._hold_off_pending = None
        self._pending_target = _UNSET
        self._pending_count = 0
        label = display_name or basename or "manual"
        self.log(f"[Monitor] Hold-off after manual stop ({label}).")

    def clear_hold_off(self):
        was = self._hold_off
        self._hold_off = False
        self._hold_off_since = 0.0
        self._hold_off_basename = None
        self._hold_off_skip.clear()
        self._hold_off_prompted = None
        self._hold_off_pending = None
        if was:
            self.log("[Monitor] Hold-off cleared.")

    def accept_record_prompt(self):
        """User tapped Record on the hold-off toast — start the pending game."""
        target = self._hold_off_pending
        if target is None:
            return False
        # The toast callback can fire while the worker holds _obs_lock for a
        # long transition. This runs on the UI/callback thread, so never block
        # on that: report busy honestly and leave the prompt pending.
        if not self._obs_lock.acquire(timeout=0.35):
            self.log("[Monitor] Record prompt ignored: an OBS transition is "
                     "already in progress.")
            return False
        try:
            self.clear_hold_off()
            self.clear_reopen_cooldown()
            self._pending_target = _UNSET
            self._pending_count = 0
            if target == self._recording_target:
                self._recording_target = None
            self._apply_target(target)
        finally:
            self._obs_lock.release()
        return True

    def dismiss_record_prompt(self, basename=None):
        """User tapped Not now — don't re-ask for this game until it exits."""
        needle = (basename or (self._hold_off_pending[1] if self._hold_off_pending else "")
                  or "").lower()
        if needle:
            self._hold_off_skip.add(needle)
            self.log(f"[Monitor] Hold-off: skipped {needle} until it exits.")
        self._hold_off_prompted = needle or self._hold_off_prompted
        self._hold_off_pending = None

    @staticmethod
    def _basename_running(basename):
        needle = (basename or "").lower()
        if not needle:
            return False
        for proc in psutil.process_iter(["name"]):
            try:
                name = proc.info.get("name") or ""
                if name.lower() == needle:
                    return True
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        return False

    def _refresh_hold_off(self):
        """Drop exited skip entries; resume normal auto-record when nothing left."""
        if not self._hold_off:
            return
        self._hold_off_skip = {b for b in self._hold_off_skip if self._basename_running(b)}
        if self._hold_off_basename and not self._basename_running(self._hold_off_basename):
            self._hold_off_basename = None
        if not self._hold_off_basename and not self._hold_off_skip:
            self.clear_hold_off()

    def _maybe_prompt_hold_off(self, target):
        """Ask the UI once per game whether to start recording under hold-off."""
        if target is None:
            return
        basename = (target[1] or "").lower()
        display = target[2]
        if not basename or basename in self._hold_off_skip:
            return
        same = self._hold_off_basename and basename == self._hold_off_basename
        if same:
            wait = float(self.config.get(
                "holdoff_same_game_seconds", self.HOLDOFF_SAME_GAME_SECONDS))
            if time.time() - self._hold_off_since < wait:
                return
            reason = "same"
        else:
            reason = "switch"
        if self._hold_off_prompted == basename:
            return
        self._hold_off_prompted = basename
        self._hold_off_pending = target
        try:
            self.on_record_prompt(basename, display, reason, target)
        except Exception as e:
            self.log(f"[Monitor] Record prompt failed: {e}")

    def _stop_current_recording(self, prev_name):
        """Stop whatever's currently recording (retrying once if OBS briefly
        rejects it), then discard the clip if it turned out too short to be
        worth keeping - e.g. a game window that flickered open and shut
        rather than an actual play session."""
        # One GetRecordStatus does both jobs: "is anything running" and
        # "how long has OBS actually been writing". Asking after StopRecord
        # is too late - the output is gone by then.
        try:
            status = self.obs.get_record_status()
        except OBSError:
            status = {}
        if not status.get("outputActive"):
            self._restore_display_capture()
            return True
        recorded_ms = status.get("outputDuration")

        response = None
        for attempt in range(2):
            try:
                response = self.obs.stop_record()
                break
            except OBSError as e:
                self.log(f"[OBS] Stop failed (attempt {attempt + 1}): {e}")
                time.sleep(0.5)
        if response is None:
            self.log("[OBS] Giving up on stop; leaving current recording in place.")
            return False

        # Taken before the wait below, which can run for seconds.
        stopped_at = time.time()
        self._restore_display_capture()
        self.log(f"[OBS] Stopped recording ({prev_name}).")
        # Before touching the file: OBS still has it open until the output
        # drops, and the next game's SetRecordDirectory fails until then.
        self._wait_for_output_stopped()
        # OBS's own duration excludes paused time; wall clock does not. With
        # the idle timeout at several minutes, a session that recorded 8s and
        # then sat paused for half an hour used to log as half an hour - which
        # inflated every "hours recorded" figure downstream and, worse, meant
        # the short-clip cull below never fired on it. Wall clock stays as the
        # fallback for when OBS could not be asked.
        elapsed = (stopped_at - self._recording_started_at) if self._recording_started_at else None
        if isinstance(recorded_ms, (int, float)) and recorded_ms > 0:
            elapsed = float(recorded_ms) / 1000.0
        output_path = response.get("outputPath")
        file_games, self._file_games = self._file_games, []
        if output_path:
            output_path, moved_to = self._file_to_main_game(output_path, file_games)
            if moved_to:
                prev_name = moved_to
        file_size = None
        if output_path:
            # OBS still holds the file open for a moment after StopRecord
            # returns (finalizing the container) - reading the size too
            # early gives 0 rather than the real final size.
            for attempt in range(6):
                try:
                    size = os.path.getsize(output_path)
                except OSError:
                    size = 0
                if size > 0:
                    file_size = size
                    break
                time.sleep(0.2)
        self.on_notify("stop", prev_name, {"duration": elapsed, "size": file_size})

        min_seconds = self.config.get("min_clip_seconds", 0)
        too_short = elapsed is not None and output_path and elapsed < min_seconds
        if too_short:
            # The Recycle Bin, not os.remove: the settings text has always
            # promised a cull is recoverable, and a mis-measured duration
            # taking a real clip must not be final. A recording root on a
            # network drive has no bin, so there the clip is simply kept -
            # never silently destroyed instead.
            #
            # OBS still holds the file open for a moment after StopRecord
            # returns (finalizing the container), so an immediate delete can
            # fail with "file in use" - retry briefly before giving up.
            deleted = False
            last_error = None
            for attempt in range(5):
                try:
                    to_recycle_bin(output_path)
                    deleted = True
                    break
                except RecycleError as e:
                    last_error = e
                    time.sleep(0.5)
            if deleted:
                self.log(f"[Monitor] Culled clip under {min_seconds}s "
                         f"({elapsed:.0f}s recorded) to the Recycle Bin: {output_path}")
            else:
                self.log(f"[Monitor] Kept short clip {output_path} - "
                         f"could not recycle it: {last_error}")
        # One rec_stop either way, flagged with whether the clip survived. The
        # dashboard's "Auto-culled" tile counts the flagged ones (6.3), and 7c's
        # forecast needs the sizes of the ones that didn't get culled.
        # `culled` records what actually happened to the file, not what was
        # intended: a short clip still on disk because the bin refused it is
        # a kept clip, and the Auto-culled tile must not claim otherwise.
        session_log.append("rec_stop", game=prev_name, path=output_path,
                           duration=elapsed, size=file_size,
                           culled=True if (too_short and deleted) else None)

        if not too_short and output_path and self.offloader is not None:
            # A real clip that we're keeping: hand it to the NAS offloader (a
            # no-op unless nas_offload_root is configured). This only queues -
            # the copy/verify/delete happens on the offloader's own thread, so
            # it never delays the monitor loop.
            self.offloader.queue(output_path, prev_name)

        self._recording_started_at = None
        self._auto_paused = False  # a stop finalizes the file; any pause state is moot
        self._auto_pause_reason = None
        return True

    @staticmethod
    def _main_game(file_games, now=None):
        """The target the file spent the most time on, or None. On a tie
        the game that came into the file later wins."""
        if not file_games:
            return None
        now = time.monotonic() if now is None else now
        spent, order = {}, []
        for i, (target, t0) in enumerate(file_games):
            t1 = file_games[i + 1][1] if i + 1 < len(file_games) else now
            key = target[3]
            if key not in spent:
                order.append(target)
                spent[key] = 0.0
            spent[key] += max(0.0, t1 - t0)
        best = None
        for target in order:
            if best is None or spent[target[3]] >= spent[best[3]]:
                best = target
        return best

    def _file_to_main_game(self, path, file_games):
        """A file held across a game switch stays in the first game's
        folder: OBS can't move an open file. Once it is closed, move it to
        the folder of the game it mostly shows. Rename only, never
        overwrite; on any failure the file stays where it is.
        Returns (path, game name or None)."""
        if len(file_games) < 2:
            return path, None
        main = self._main_game(file_games)
        folder = main[3]
        src_dir = os.path.normcase(os.path.dirname(os.path.abspath(path)))
        # Only a file still in the folder it was started in is this list's
        # file. A dial Stop leaves the list behind, and a later Desktop
        # start must not be filed under a game it never showed.
        if src_dir != os.path.normcase(os.path.abspath(file_games[0][0][3])):
            return path, None
        if src_dir == os.path.normcase(os.path.abspath(folder)):
            return path, None
        name = os.path.basename(path)
        dest = os.path.join(folder, name)
        if os.path.exists(dest):
            self.log(f"[OBS] Left {name} in place - {main[2]} already has "
                     "a file with that name.")
            return path, None
        last = None
        for _ in range(10):
            try:
                os.makedirs(folder, exist_ok=True)
                if os.path.exists(dest):
                    raise OSError("%s appeared at the destination" % name)
                size = os.path.getsize(path)
                os.rename(path, dest)
                if os.path.getsize(dest) != size:
                    raise OSError("size changed in the move")
                self.log(f"[OBS] Moved {name} to {main[2]} - most of the "
                         "file is that game.")
                return dest, main[2]
            except OSError as e:
                last = e
                if os.path.exists(dest) and not os.path.exists(path):
                    break
                time.sleep(0.5)
        if os.path.exists(dest) and not os.path.exists(path):
            self.log(f"[OBS] Moved {name} to {main[2]}, but its size "
                     f"could not be confirmed: {last}")
            return dest, main[2]
        self.log(f"[OBS] Could not move {name} to {main[2]}, left it "
                 f"where it is: {last}")
        return path, None

    def _wait_for_output_stopped(self, timeout=8.0):
        """StopRecord returns before OBS has closed the file. Until it has,
        SetRecordDirectory fails, so the next game's start burned its
        retries on "unknown error" (00:29:58, Roblox -> Splatoon, after a
        33-minute file). Wait for outputActive to drop, then a beat more."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                if not self.obs.get_record_status().get("outputActive"):
                    break
            except OBSError:
                break
            time.sleep(0.2)
        time.sleep(0.3)

    def _make_target(self, pid, exe_path, display_name):
        basename = os.path.basename(exe_path).lower()
        # The one place a full path and a basename are both in hand. The Games
        # pane needs the path to draw the app's real icon, and it deliberately
        # cannot live in games.json - that file syncs across machines and a
        # path does not. See obsauto/app_icons.py.
        app_icons.remember(exe_path)
        self._exe_paths[basename] = exe_path
        folder = game_folder_under(self.config["recording_root"], display_name)
        return (pid, basename, display_name, folder)

    def _current_target_still_running(self):
        """Sticky check: is the game we're currently locked onto still
        alive? Compares exe path too, not just PID, since Windows can reuse
        a PID after the original process exits."""
        if not self._recording_target:
            return False
        pid, basename, display_name, _ = self._recording_target
        exe_path, _ = _process_info(pid)
        if exe_path is None or os.path.basename(exe_path).lower() != basename:
            return False
        if emulators.is_emulator(basename):
            # The emulator outlives its games: back at the library, or on to
            # another game, the recording of this one is over - once the
            # title has said so for a few seconds. A blink while the game
            # reloads must not cut the file in two.
            if self._emulated_game(pid) == display_name:
                self._emu_gone = None
                return True
            now = time.monotonic()
            target = self._recording_target
            if self._emu_gone is None or self._emu_gone[0] != target:
                self._emu_gone = (target, now)
            return now - self._emu_gone[1] < self.EMULATOR_GRACE_S
        return True

    @staticmethod
    def _emulated_game(pid):
        """The game an emulator process is running now, from its title."""
        for w_pid, _exe, _name, title, _cls in list_visible_windows():
            if w_pid == pid:
                game = emulators.game_from_title(title)
                if game:
                    return game
        return None

    @staticmethod
    def _classify_window(classify, exe_path, proc_name, title):
        """classify(), except an emulator is judged by the game it runs.

        An idle emulator is never a game and is never asked about.
        """
        basename = os.path.basename(exe_path or proc_name or "").lower()
        if emulators.is_emulator(basename):
            game = emulators.game_from_title(title)
            return ("game", game) if game else ("non_game", None)
        return classify(exe_path, proc_name)

    def _should_auto_pause(self, *, is_idle, is_gated, gate_open,
                           audio_alive, in_discord_call):
        """Whether the open file should pause in place, and why.

        Idle does. A session-gated app (Moonlight) does, once its stream has
        dropped. Alt-tab does not: the lock stays on the game and the file
        keeps rolling. A manual pause never comes through here.
        """
        if is_gated:
            return (not gate_open), "session"
        if not is_idle or audio_alive or in_discord_call:
            return False, "idle"
        return True, "idle"

    def _next_target(self, *, in_discord_call, game_still_running, is_idle):
        """(target, hold_recording) for this tick.

        A live Discord call keeps the open file rolling. A game switch is
        retargeted in place, and the file is not stopped because the game
        process has gone. Discord merely being open is not a call: that
        falls through to the normal idle and stop rules.
        """
        if in_discord_call and self._recording_target is not None:
            # A second game in front is not a switch while the recorded one
            # is still open: alt-tabbing to an idle game mid-call used to
            # retarget the file onto it. Only a game that outranks this one
            # (HoYoverse, or the one picked on the chooser) takes over.
            if game_still_running:
                better = self._outranking_target()
                return (better or self._recording_target), True
            candidate = self._find_new_game_target()
            if candidate is not None:
                return candidate, True
            return self._recording_target, True
        if game_still_running:
            better = self._outranking_target()
            if better is not None:
                return better, False
            return self._recording_target, False
        if is_idle:
            return None, False
        return self._find_new_game_target(), False

    def _hide_display_capture(self):
        """Take Display Capture out of the recorded scene.

        It sits behind Game Capture. When the game window stops presenting
        (alt-tab from a fullscreen game), the hole shows the desktop. Hiding
        the monitor source keeps the file on the game window. A source the
        user already had disabled is left alone, so stopping the recording
        does not turn it back on.
        """
        if self._hidden_display or not hasattr(self.obs, "get_scene_item_list"):
            return
        try:
            scene = self.obs.get_current_program_scene()
            if not scene:
                return
            for item in self.obs.get_scene_item_list(scene):
                kind = item.get("inputKind") or ""
                name = (item.get("sourceName") or "").lower()
                if kind != "monitor_capture" and name != "display capture":
                    continue
                if not item.get("sceneItemEnabled", True):
                    continue
                item_id = item.get("sceneItemId")
                if item_id is None:
                    continue
                self.obs.set_scene_item_enabled(scene, item_id, False)
                self._hidden_display.append((scene, item_id))
            if self._hidden_display:
                self.log("[OBS] Hid Display Capture — alt-tab stays on the game.")
        except Exception as exc:
            self.log("[OBS] Couldn't hide Display Capture: %s" % exc)

    def _restore_display_capture(self):
        """Put back only the Display Capture items this recording hid."""
        saved = getattr(self, "_hidden_display", ())
        self._hidden_display = []
        if not saved or not hasattr(self.obs, "set_scene_item_enabled"):
            return
        for scene, item_id in saved:
            try:
                self.obs.set_scene_item_enabled(scene, item_id, True)
            except Exception as exc:
                self.log("[OBS] Couldn't restore Display Capture: %s" % exc)
        self.log("[OBS] Display Capture restored.")

    def _show_desktop_camera(self):
        """No game is open. Film the main monitor.

        Window Capture of a closed game is a black frame and sits above
        Display Capture, so both game sources are taken off the scene.
        Game Capture's mode is left alone: writing hotkey again re-arms
        the hook.
        """
        if not hasattr(self.obs, "get_scene_item_list"):
            return
        try:
            scene = self.obs.get_current_program_scene()
            if not scene:
                return
            changed = False
            for item in self.obs.get_scene_item_list(scene) or []:
                name = item.get("sourceName") or ""
                item_id = item.get("sceneItemId")
                if item_id is None:
                    continue
                enabled = bool(item.get("sceneItemEnabled", True))
                if name == "Display Capture":
                    want = True
                elif name in (GAME_CAPTURE_INPUT_NAME, WINDOW_CAPTURE_INPUT_NAME):
                    want = False
                else:
                    continue
                if enabled == want:
                    continue
                self.obs.set_scene_item_enabled(scene, item_id, want)
                changed = True
            self._hidden_display = []
            if changed:
                self.log("[OBS] No game open — showing the main desktop.")
        except Exception as exc:
            self.log("[OBS] Couldn't show the desktop camera: %s" % exc)

    def _capture_mode(self, basename):
        """record, buffer, or both. Missing data means recording."""
        override = None
        getter = getattr(self.classifier, "snapshot", None)
        snap = getter() if callable(getter) else None
        if isinstance(snap, dict):
            entry = (snap.get("games") or {}).get((basename or "").lower())
            if isinstance(entry, dict):
                override = entry.get("capture")
        return resolve_capture(override, self.config.get("default_capture_mode"))

    @staticmethod
    def _mode_records(mode):
        return mode in ("record", "both")

    def _nothing_recording(self):
        """True when OBS is not in a session we started.

        A buffer-only game still sets ``_recording_target`` so we stay locked
        on it. That must not count as a live recording, or hold-off and the
        reopen cooldown never see a gap to act in.
        """
        return (self._recording_target is None
                or self._applied_capture == "buffer")

    def _auto_start_blocked(self, target):
        """'hold' or 'cooldown' when this target must not StartRecord."""
        if target is None or self._capture_mode(target[1]) == "buffer":
            return None
        if not self._nothing_recording():
            return None
        if self._hold_off:
            return "hold"
        if self._reopen_cooldown_active(target[1]):
            return "cooldown"
        return None

    def _note_capture_change(self, target):
        """Same game, capture mode edited.

        True when the caller should leave the recording alone (state updated,
        or a hold-off prompt raised). False when a full stop/start is required
        because whether we record at all has changed.
        """
        mode_now = self._capture_mode(target[1])
        if mode_now == self._applied_capture:
            return True
        if self._mode_records(mode_now) == self._mode_records(self._applied_capture):
            self._applied_capture = mode_now
            self.on_state(game=target[2], folder=target[3],
                          basename=target[1], capture=mode_now)
            return True
        if (self._mode_records(mode_now) and self._hold_off
                and not self._mode_records(self._applied_capture)):
            self._maybe_prompt_hold_off(target)
            self.on_state(game=target[2], folder=None,
                          basename=target[1], capture=mode_now)
            return True
        return False

    def _recording_gate_open(self, basename):
        """For session-gated apps (Moonlight), recording should only start/
        continue while a session is actually live - not just because the app
        is open at its menu. Returns True (record) for all normal games."""
        gate = SESSION_GATES.get(basename)
        if gate is None:
            return True
        result = gate()
        return True if result is None else result  # None == "can't tell", assume live

    # How often the scene-name hint may ask OBS for the program scene. Only
    # consulted while the foreground classifies as unknown, so this bounds
    # the extra websocket call to one per few seconds in that state.
    SCENE_HINT_INTERVAL_S = 5.0

    def _scene_display_hint(self):
        """(display_name, known_basename) when the OBS scene names a game.

        Anti-cheat titles can leave the exe unclassifiable; the scene the
        user named after their game is then the only honest signal left.
        Strictly exact case-insensitive match against already-classified
        games via Classifier.display_lookup - generic scenes cannot fire
        because nothing was ever classified under them, and no name is
        ever invented here.
        """
        now = time.monotonic()
        if now - self._scene_checked_at >= self.SCENE_HINT_INTERVAL_S:
            self._scene_checked_at = now
            try:
                self._scene_cache = self.obs.get_current_program_scene()
            except Exception:
                # OBS busy/disconnected - cache as no-hint rather than
                # retry-spamming a failing socket every tick.
                self._scene_cache = None
        scene = (self._scene_cache or "").strip()
        if not scene:
            return None
        basename = self.classifier.display_lookup(scene)
        if basename:
            return scene, basename
        return None

    def _find_new_game_target(self, peek_only=False):
        """The best game to lock onto, or None. See ``_game_candidates``."""
        candidates = self._game_candidates(peek_only=peek_only)
        return candidates[0] if candidates else None

    def _game_candidates(self, peek_only=False):
        """Every open game, best first.

        Looks at the foreground window, then every visible window, so a
        launcher with focus while the game loads still finds the game. A
        session-gated app (Moonlight) only counts once its session is live.

        Ranking: the game picked on the chooser toast, then HoYoverse games,
        then the foreground game, then the order the windows were found.

        ``peek_only`` (UI thread): classify from cache only — no Steam scan,
        no network, and no manual-review queueing.
        """
        with self._scan_lock:
            return self._game_candidates_locked(peek_only)

    def _game_candidates_locked(self, peek_only):
        classify = self.classifier.peek if peek_only else self.classifier.classify
        pending_unknown = None
        found = []
        seen = set()
        fg_basename = None
        fg = get_foreground_window_info()
        if fg:
            pid, exe_path, proc_name, title, cls = fg
            result, display_name = self._classify_window(
                classify, exe_path, proc_name, title)
            basename = os.path.basename(exe_path or "").lower()
            if result == "game" and self._recording_gate_open(basename):
                found.append(self._make_target(pid, exe_path, display_name))
                seen.add(basename)
                fg_basename = basename
            elif result == "unknown" and not peek_only:
                hint = self._scene_display_hint()
                if hint and self._recording_gate_open(basename):
                    scene, _known_basename = hint
                    key = (scene, proc_name)
                    if key != self._last_scene_hint:
                        self._last_scene_hint = key
                        self.log(f"[Monitor] Scene '{scene}' names a known "
                                 f"game - recording {scene} "
                                 f"({basename} unclassified).")
                    found.append(self._make_target(pid, exe_path, scene))
                    seen.add(basename)
                    fg_basename = basename
            if fg_basename is None:
                # Nothing to record here, but the idle hero says what it is
                # looking at rather than a bare "no game detected" (6.6).
                # Reported only when it changes - this loop runs once a
                # second. Never report Nebula itself or the OBS it launched.
                if (proc_name and proc_name != self._last_foreground
                        and proc_name.lower() not in self.SELF_PROCESSES):
                    self._last_foreground = proc_name
                    self.on_state(foreground=(proc_name, result))
                # Don't ask yet. A known game may still be visible behind
                # this window, and the question should be about the game,
                # not Discord.
                if result == "unknown" and not peek_only and exe_path:
                    pending_unknown = (exe_path, proc_name, title)

        for pid, exe_path, proc_name, title, cls in list_visible_windows():
            basename = os.path.basename(exe_path or "").lower()
            if basename in seen:
                continue
            result, display_name = self._classify_window(
                classify, exe_path, proc_name, title)
            if result == "game" and self._recording_gate_open(basename):
                found.append(self._make_target(pid, exe_path, display_name))
                seen.add(basename)
        if not found and pending_unknown:
            self._ask_about_unknown(*pending_unknown)

        if self._user_pick and self._user_pick not in seen and not peek_only:
            self.log(f"[Monitor] {self._user_pick} closed - picking games "
                     f"automatically again.")
            self._user_pick = None
        order = {t[1]: i for i, t in enumerate(found)}
        ranked = sorted(found, key=lambda t: (
            t[1] != self._user_pick,
            not self._is_hoyo_target(t),
            t[1] != fg_basename,
            order[t[1]],
        ))
        if not peek_only:
            self._last_candidates = ranked
        return ranked

    def _is_hoyo_target(self, target):
        if target is None:
            return False
        return is_hoyo_game(target[1], self._exe_paths.get(target[1]),
                            target[2])

    PREEMPT_SCAN_SECONDS = 3.0

    def _outranking_target(self):
        """A HoYoverse game that should take over the current recording.

        Only while the current game is not HoYoverse and was not picked by
        hand. Scanned every few seconds from the classifier cache, and the
        answer is held between scans so the debounce sees it every tick.
        """
        current = self._recording_target
        if current is None:
            return None
        if current[1] == self._user_pick or self._is_hoyo_target(current):
            self._preempt_cache = None
            return None
        now = time.time()
        if now - self._preempt_checked_at < self.PREEMPT_SCAN_SECONDS:
            cached = self._preempt_cache
            if cached is not None and _process_info(cached[0])[0] is None:
                self._preempt_cache = None
            return self._preempt_cache
        self._preempt_checked_at = now
        self._preempt_cache = None
        for pid, exe_path, proc_name, title, cls in list_visible_windows():
            basename = os.path.basename(exe_path or "").lower()
            if basename == current[1] or not is_hoyo_game(basename, exe_path):
                continue
            result, display_name = self.classifier.peek(exe_path, proc_name)
            if result != "game" or not self._recording_gate_open(basename):
                continue
            if not is_hoyo_game(basename, exe_path, display_name):
                continue
            self._preempt_cache = self._make_target(pid, exe_path, display_name)
            self.log(f"[Monitor] {display_name} is open - HoYoverse games "
                     f"take priority over {current[2]}.")
            break
        return self._preempt_cache

    def _maybe_offer_choice(self, target):
        """After a start: if other games are open too, offer the chooser.

        Once per set of open games, so it does not nag every tick. The best
        game is already recording, so ignoring the toast keeps it.
        """
        if target is None or self._recording_target != target:
            return
        if self._user_pick == target[1]:
            return
        try:
            candidates = self._game_candidates(peek_only=True)
        except Exception as exc:
            self.log(f"[Monitor] Game scan for the chooser failed: {exc}")
            return
        if target[1] not in {t[1] for t in candidates}:
            candidates = [target] + candidates
        if len(candidates) < 2:
            self._choice_offered_key = None
            return
        key = frozenset(t[1] for t in candidates)
        if key == self._choice_offered_key:
            return
        self._choice_offered_key = key
        self._choice_offered_at = time.time()
        self._last_candidates = list(candidates)
        self.log("[Monitor] %d games open (%s) - recording %s, chooser "
                 "offered." % (len(candidates),
                               ", ".join(t[2] for t in candidates), target[2]))
        try:
            self.on_game_choice(list(candidates), target[1])
        except Exception as exc:
            self.log(f"[Monitor] Chooser failed: {exc}")

    # Matches design_v3.TOAST_PICK_LIFE_MS plus hover slack: while the
    # chooser can still be on screen, its game list follows what is open.
    CHOICE_LIVE_SECONDS = 20.0

    def _forget_stale_choice(self):
        """Per tick: drop a pick whose game exited, and the offered set once
        nothing records, so the same games after a restart are offered again."""
        if self._user_pick and not self._basename_running(self._user_pick):
            self.log(f"[Monitor] {self._user_pick} closed - picking games "
                     f"automatically again.")
            self._user_pick = None
        if self._recording_target is None:
            self._choice_offered_key = None

    def _refresh_choice(self):
        """Keep an on-screen chooser honest: re-offer if a game opened or closed."""
        self._forget_stale_choice()
        if not self._choice_offered_key or self._recording_target is None:
            return
        if time.time() - self._choice_offered_at > self.CHOICE_LIVE_SECONDS:
            return
        try:
            candidates = self._game_candidates(peek_only=True)
        except Exception:
            return
        target = self._recording_target
        if target[1] not in {t[1] for t in candidates}:
            candidates = [target] + candidates
        key = frozenset(t[1] for t in candidates)
        if key == self._choice_offered_key:
            return
        self._choice_offered_key = key
        if len(candidates) < 2:
            return
        self._choice_offered_at = time.time()
        self._last_candidates = list(candidates)
        self.log("[Monitor] Open games changed - chooser updated (%s)."
                 % ", ".join(t[2] for t in candidates))
        try:
            self.on_game_choice(list(candidates), target[1])
        except Exception as exc:
            self.log(f"[Monitor] Chooser failed: {exc}")

    def exe_path_for(self, basename):
        """The full path last seen for this game, for its real icon."""
        return self._exe_paths.get((basename or "").lower())

    def choose_game(self, basename):
        """The user picked a game on the chooser. Blocking: call off the UI.

        The pick sticks until that game exits, so a HoYoverse game does not
        take the recording straight back.
        """
        needle = (basename or "").lower()
        target = next((t for t in self._last_candidates if t[1] == needle),
                      None)
        if target is None or _process_info(target[0])[0] is None:
            target = next((t for t in self._game_candidates()
                           if t[1] == needle), None)
        if target is None:
            self.log(f"[Monitor] Picked {needle}, but it is not open any more.")
            return False
        with self._obs_lock:
            current = self._recording_target
            if (current is not None and current[1] == needle
                    and self._output_active()):
                self._user_pick = needle
                self._preempt_cache = None
                self.log(f"[Monitor] Keeping {target[2]} (picked).")
                return True
            self.log(f"[Monitor] Switching to {target[2]} (picked).")
            self.clear_hold_off()
            self.clear_reopen_cooldown()
            self._pending_target = _UNSET
            self._pending_count = 0
            if current == target:
                self._recording_target = None
            # In a Discord call the file keeps rolling, as it does for any
            # switch there; otherwise the picked game gets a fresh file.
            self._apply_target(target, hold_recording=self._discord_call_open)
            ok = self._recording_target == target
            if ok:
                self._user_pick = needle
                self._preempt_cache = None
            else:
                self.log(f"[Monitor] Could not switch to {target[2]}.")
        return ok

    def _foreground_target(self):
        """Dial fallback: the app in front, when no known game is open."""
        fg = get_foreground_window_info()
        if not fg:
            return None
        pid, exe_path, proc_name, title, cls = fg
        basename = os.path.basename(exe_path or "").lower()
        if (not basename or basename in self.SELF_PROCESSES
                or basename in ("explorer.exe", "searchhost.exe",
                                "shellexperiencehost.exe",
                                "startmenuexperiencehost.exe")):
            return None
        _result, display_name = self._classify_window(
            self.classifier.peek, exe_path, proc_name, title)
        label = display_name or _review_label(title, basename)
        return self._make_target(pid, exe_path, label)

    def rescan_games(self):
        """Dial: a full scan for open games right now, best first."""
        self.log("[Monitor] Manual game scan.")
        return self._game_candidates()

    def record_now(self):
        """Dial: scan for games and start recording the best one.

        Blocking: call off the UI thread. Clears a manual-stop hold-off and
        the reopen cooldown, because pressing Record is the user's answer.
        Falls back to the foreground app when no known game is found.
        Returns ``(target or None, candidates)``.
        """
        candidates = self.rescan_games()
        target = candidates[0] if candidates else self._foreground_target()
        if target is None:
            self.log("[Monitor] Manual record: no game found.")
            return None, candidates
        if not candidates:
            self.log(f"[Monitor] Manual record: no known game - recording "
                     f"the window in front ({target[2]}).")
        with self._obs_lock:
            self.clear_hold_off()
            self.clear_reopen_cooldown()
            self._pending_target = _UNSET
            self._pending_count = 0
            # The loop may have started this game while we waited for the
            # lock. Restarting would split a file that is seconds old.
            if target == self._recording_target and self._output_active():
                self.log(f"[Monitor] Manual record: {target[2]} is already "
                         f"recording.")
            else:
                if target == self._recording_target:
                    self._recording_target = None
                self._apply_target(target)
        if len(candidates) >= 2:
            self._choice_offered_key = frozenset(t[1] for t in candidates)
            self._choice_offered_at = time.time()
        return (target if self._recording_target == target else None,
                candidates)

    def _ask_about_unknown(self, exe_path, proc_name, title):
        """Ask once about the foreground app. Other windows stay quiet.

        Scanning every visible window used to drop browsers, launchers and
        chat apps into the review queue together. The thing in front is the
        only one that might be the game they just launched.
        """
        basename = os.path.basename(exe_path).lower()
        if not basename or not proc_name:
            return
        if proc_name.lower() in self.SELF_PROCESSES:
            return
        if not self.classifier.queue_for_manual_review(basename):
            return
        label = _review_label(title, basename)
        self.log(f"[Monitor] Unrecognized app awaiting review: {basename}")
        try:
            self.on_unknown_app(basename, label)
        except Exception as exc:
            self.log(f"[Monitor] Couldn't ask about {basename}: {exc}")

    def _ensure_paused(self, reason="idle"):
        """The game's still open but recording should pause in place rather
        than stop (you went idle, or a session-gated app like Moonlight
        dropped its stream) - resuming continues the same file instead of
        starting a fresh clip."""
        if self._auto_paused:
            return
        self._auto_paused = True
        self._auto_pause_reason = reason
        try:
            status = self.obs.get_record_status()
            if status.get("outputActive") and not status.get("outputPaused"):
                self.obs.pause_record()
                name = self._recording_target[2] if self._recording_target else "unknown"
                detail = {
                    "idle": "idle",
                    "session": "session ended",
                }.get(reason, reason)
                self.log(f"[OBS] Paused recording ({name}) - {detail}.")
                self.on_notify("pause", name, {"reason": reason})
                session_log.append("idle_in", game=name, reason=reason)
        except OBSError as e:
            self.log(f"[OBS] Failed to pause: {e}")

    def _ensure_resumed(self):
        if not self._auto_paused:
            return
        self._auto_paused = False
        self._auto_pause_reason = None
        try:
            status = self.obs.get_record_status()
            if status.get("outputActive") and status.get("outputPaused"):
                self.obs.resume_record()
                name = self._recording_target[2] if self._recording_target else "unknown"
                self.log(f"[OBS] Resumed recording ({name}).")
                self.on_notify("resume", name)
                session_log.append("idle_out", game=name)
        except OBSError as e:
            self.log(f"[OBS] Failed to resume: {e}")

    def _scene_item_id(self, scene, source_name):
        for item in self.obs.get_scene_item_list(scene):
            if item.get("sourceName") == source_name and item.get("sceneItemId") is not None:
                return item.get("sceneItemId")
        return None

    def _set_named_source_enabled(self, scene, source_name, enabled):
        item_id = self._scene_item_id(scene, source_name)
        if item_id is None:
            return False
        self.obs.set_scene_item_enabled(scene, item_id, enabled)
        return True

    def _ensure_window_capture(self, scene, settings):
        names = {item.get("inputName") for item in self.obs.get_input_list()}
        if WINDOW_CAPTURE_INPUT_NAME not in names:
            self.obs.create_input(
                scene, WINDOW_CAPTURE_INPUT_NAME, "window_capture", settings,
            )
            return
        self.obs.set_input_settings(WINDOW_CAPTURE_INPUT_NAME, settings)

    def _retarget_game_capture(self, exe_path):
        """Point capture at this window.

        Most games use the shared Game Capture source. A hook-blocked exe
        (cs2.exe, RobloxPlayerBeta.exe) is filmed by Window Capture
        (Windows Graphics Capture), and Game Capture is parked on hotkey
        so OBS stops injecting into the match.
        """
        info = None
        for pid, path, proc_name, title, cls in list_visible_windows():
            if path == exe_path:
                info = (title, cls, os.path.basename(path))
                break
        if not info:
            return
        title, cls, exe = info
        window_id = encode_obs_window_id(title, cls, exe)
        try:
            current = self.obs.get_input_settings(GAME_CAPTURE_INPUT_NAME)
            plan = plan_capture_sources(exe, window_id, current.get("capture_mode"))
            scene = self.obs.get_current_program_scene()
            if plan["blocked"]:
                # Park the hook before the window source is shown. A second
                # hotkey write re-arms inject-helper, so skip it when the
                # source is already parked.
                if plan["game_settings"] is not None:
                    self.obs.set_input_settings(
                        GAME_CAPTURE_INPUT_NAME, plan["game_settings"],
                    )
                self._set_named_source_enabled(
                    scene, GAME_CAPTURE_INPUT_NAME, False,
                )
                self._ensure_window_capture(scene, plan["window_settings"])
                self._set_named_source_enabled(
                    scene, WINDOW_CAPTURE_INPUT_NAME, True,
                )
                self.log("[OBS] %s is recorded through its window, not the "
                         "game hook." % exe)
                return
            self._set_named_source_enabled(
                scene, WINDOW_CAPTURE_INPUT_NAME, False,
            )
            self._set_named_source_enabled(scene, GAME_CAPTURE_INPUT_NAME, True)
            self.obs.set_input_settings(
                GAME_CAPTURE_INPUT_NAME, plan["game_settings"],
            )
        except OBSError as e:
            self.log(f"[OBS] Failed to retarget game capture: {e}")

    def _retarget_live(self, target):
        """Keep the current recording open; point capture + directory at a new game.

        Used only while Discord has an active call. Does not stop/start OBS, so
        friends on the call don't hear a hard cut. The open file stays where it
        was started; SetRecordDirectory affects any later segment OBS opens.
        """
        if target is None or target == self._recording_target:
            return
        prev = self._recording_target
        prev_name = prev[2] if prev else "unknown"
        basename, display_name, folder = target[1], target[2], target[3]
        os.makedirs(folder, exist_ok=True)
        try:
            exe_path, _ = _process_info(target[0])
            if not exe_path:
                for _pid, path, _proc, _title, _cls in list_visible_windows():
                    if path and os.path.basename(path).lower() == basename:
                        exe_path = path
                        break
            if exe_path:
                self._retarget_game_capture(exe_path)
        except Exception as e:
            self.log(f"[OBS] Live retarget capture failed: {e}")
        try:
            self._gap_town.hide()
        except Exception as exc:
            self.log("[Idle scene] Couldn't hide the town: %s" % exc)
        try:
            self.obs.set_record_directory(folder)
        except OBSError as e:
            self.log(f"[OBS] Live retarget directory failed: {e}")
        self._recording_target = target
        # A list left by a stop that skipped _stop_current_recording (the
        # dial's own Stop) belongs to an older file: start it again here.
        if prev is not None and (not self._file_games
                                 or self._file_games[-1][0] != prev):
            self._file_games = [(prev, time.monotonic())]
        self._file_games.append((target, time.monotonic()))
        mode = self._capture_mode(basename)
        self._applied_capture = mode
        self.on_state(game=display_name, folder=folder,
                      basename=basename, capture=mode)
        self.log(
            f"[OBS] Held recording across game switch (Discord call): "
            f"{prev_name} -> {display_name}"
        )

    def _output_active(self):
        """True when OBS is mid-recording (paused counts as still open)."""
        try:
            status = self.obs.get_record_status()
            return bool(status.get("outputActive"))
        except OBSError:
            return False

    def _apply_target(self, target, *, hold_recording=False):
        # Capture before waiting on the lock: a Stop that lands while we queue
        # behind another transition must invalidate this apply too.
        epoch = self._stop_epoch
        with self._obs_lock:
            self._apply_target_locked(target, epoch, hold_recording=hold_recording)

    def _adopt_window_open(self):
        until = self._adopt_until
        return until is not None and time.monotonic() <= until

    def _adopt_running_recording(self, candidates, epoch=None):
        """Carry on with the file OBS is already writing, after a restart.

        A fresh Monitor tracks nothing, so the first game it sees would go
        through _stop_current_recording and split a live session in two.
        For ADOPT_WINDOW_S after start(), while nothing is tracked, the
        open game whose folder OBS is writing into is taken over as-is,
        whichever game would otherwise rank first. Call with _obs_lock held.

        Returns True when picked up, None to wait (OBS can't be asked, or
        no open game matches yet), False when there is nothing to pick up.
        """
        if self._recording_target is not None or self._adopt_until is None:
            return False
        if epoch is not None and epoch != self._stop_epoch:
            self._adopt_until = None
            return False
        if not self._adopt_window_open():
            self._adopt_until = None
            if self._output_active():
                self.log("[OBS] The running recording doesn't match an open "
                         "game; leaving it running.")
            return False
        try:
            status = self.obs.get_record_status() or {}
            folder_now = (self.obs.get_record_directory()
                          if status.get("outputActive") else None)
        except OBSError:
            return None
        if not status.get("outputActive"):
            self._adopt_until = None
            return False
        match = next((t for t in candidates
                      if t is not None and _same_folder(folder_now, t[3])), None)
        if match is None:
            if getattr(self, "_adopt_no_wait", False) and any(
                    t is not None for t in candidates):
                # Resumed after a pause, and the game that file was for has
                # gone: end it and record the game that is open now.
                self._adopt_until = None
                self._adopt_no_wait = False
                self.log("[OBS] The paused-over recording's game is gone - "
                         "starting fresh for the game that's open.")
                return False
            return None
        self._adopt_no_wait = False
        mode = self._capture_mode(match[1])
        self._adopt_until = None
        if mode == "buffer":
            return False
        _, basename, display_name, folder = match
        exe = os.path.basename(basename or "").lower()
        recorded_ms = status.get("outputDuration")
        self._recording_target = match
        self._applied_capture = mode
        self._file_games = [(match, time.monotonic())]
        # No length from OBS means unknown, not "started now": timed from here,
        # a long file stopped soon after would be culled as a short clip.
        self._recording_started_at = (
            time.time() - float(recorded_ms) / 1000.0
            if isinstance(recorded_ms, (int, float)) and recorded_ms > 0 else None)
        # A restart can't tell an idle pause from a manual one. Treated as
        # idle, so it resumes when you're active: a file stuck paused loses
        # footage, an early resume only records a little more.
        self._auto_paused = bool(status.get("outputPaused"))
        self._auto_pause_reason = "idle" if self._auto_paused else None
        # Keep the game OBS was on, even when another one ranks higher
        # (it was picked on the chooser before the restart).
        ranked = [t for t in candidates if t is not None]
        if ranked and ranked[0][1] != match[1]:
            self._user_pick = match[1]
        self._hide_display_capture()
        self.on_state(game=display_name, folder=folder, basename=exe, capture=mode)
        self.log("[OBS] Picked up the running recording: %s (%s in)."
                 % (display_name, status.get("outputTimecode") or "?"))
        return True

    def _adopt_tick(self):
        """Loop step: look for the running file's game, idle or not."""
        if self._adopt_until is None or self._recording_target is not None:
            return
        epoch = self._stop_epoch
        candidates = self._game_candidates()
        with self._obs_lock:
            self._adopt_running_recording(candidates, epoch)

    def _apply_target_locked(self, target, epoch, *, hold_recording=False):
        mode = self._capture_mode(target[1]) if target is not None else None
        if target == self._recording_target and mode == self._applied_capture:
            return

        # A buffer-only target must never inherit a live recording via the
        # Discord-hold path: _retarget_live only repoints capture/directory
        # and leaves OBS running, so a switch onto a buffer-configured game
        # would keep writing a session file under its name while
        # _applied_capture (and therefore _nothing_recording()) claims
        # nothing is recording at all.
        if (hold_recording and target is not None
                and self._recording_target is not None
                and mode != "buffer"
                and self._output_active()):
            self._retarget_live(target)
            return

        if target is not None and self._adopt_until is not None:
            adopted = self._adopt_running_recording(
                [target] + list(self._last_candidates), epoch)
            if adopted is not False:
                return  # picked up, or still waiting: decide next tick

        prev = self._recording_target
        prev_name = prev[2] if prev else "unknown"
        prev_basename = (prev[1] or "").lower() if prev else None
        if not self._stop_current_recording(prev_name):
            return  # still out of sync with OBS - don't touch _recording_target, retry next tick

        # Natural close: previous game process is gone → quiet same-game reopen.
        # Manual Stop clears _recording_target first, so prev is None there.
        if (prev_basename and not hold_recording
                and not self._basename_running(prev_basename)):
            self._arm_reopen_cooldown(prev_basename)

        # Point of no return: everything above stopped the old recording, but
        # nothing user-visible has started yet. If the user hit Stop while the
        # slow stop/reconnect work above ran, starting now would override them.
        # Aborting leaves everything stopped and hold-off armed - exactly what
        # Stop means.
        if epoch != self._stop_epoch:
            self.log("[Monitor] Auto-apply aborted: manual stop landed "
                     "mid-transition.")
            return

        if target is not None:
            _, _, display_name, folder = target
            os.makedirs(folder, exist_ok=True)
            exe = os.path.basename(target[1] or "").lower()

            try:
                self._gap_town.hide()
            except Exception as exc:
                self.log("[Idle scene] Couldn't hide the town: %s" % exc)
            try:
                self._idle_scene.to_record()
            except Exception as exc:
                self.log("[Idle scene] Couldn't leave the idle scene: %s" % exc)

            if mode == "buffer":
                self._recording_started_at = None
                self._auto_paused = False
                self._auto_pause_reason = None
                self.log("[Monitor] %s uses the replay buffer — "
                         "not starting a recording." % display_name)
                self.on_state(game=display_name, folder=folder,
                              basename=exe, capture="buffer")
                self._recording_target = target
                self._applied_capture = "buffer"
                return

            # 7d's apply sequence: the profile goes on *before* StartRecord.
            # The previous recording was stopped above, and the new one hasn't
            # started yet, which is the one safe window there is.
            game_profile = profiles.for_game(self.classifier, exe)
            if game_profile:
                profiles.apply(self.obs, game_profile, is_recording=False,
                               on_log=self.log)

            started = False
            last_error = None
            attempts = 3
            pause_s = 0.5
            if not self._obs_requests_ready():
                attempts = 8
                pause_s = 1.0
                self.obs.wait_until_ready(timeout=min(15.0, attempts * pause_s))
            for attempt in range(attempts):
                try:
                    self._retarget_game_capture(_process_info(target[0])[0])
                    self.obs.set_record_directory(folder)
                    self.obs.start_record()
                    started = True
                    break
                except OBSError as e:
                    last_error = e
                    if is_not_ready_error(e):
                        self._log_start_failure(
                            "[OBS] Start waiting on OBS readiness (attempt %d): %s"
                            % (attempt + 1, e))
                        if attempt + 1 < attempts:
                            self.obs.wait_until_ready(timeout=pause_s)
                            continue
                    else:
                        self.log(f"[OBS] Start failed (attempt {attempt + 1}): {e}")
                    time.sleep(pause_s)
            else:
                if last_error and is_not_ready_error(last_error):
                    self._log_start_failure(
                        "[OBS] Start deferred: OBS not ready (%s)" % last_error)
                    # Leave _recording_target unset; the loop will retry once OBS
                    # accepts requests again (or _recover_stuck_obs clears it).
                else:
                    self.log(f"[OBS] Giving up on start after retries: {last_error}")
                target = None
            # After the loop, not inside it: a successful attempt breaks out
            # before reaching anything below the try. Inside the loop this ran
            # only on failures, so no start was logged, toasted or shown.
            if started:
                self._recording_started_at = time.time()
                self._file_games = [(target, time.monotonic())]
                # The picture is the game window. Hide the monitor so a
                # desktop sitting on top of the game does not show through.
                self._hide_display_capture()
                self.log(f"[OBS] Recording started: {display_name} -> {folder}")
                self.on_state(game=display_name, folder=folder,
                              basename=exe, capture=mode)
                self.on_notify("start", display_name)
                if exe == self._reopen_cooldown_basename:
                    self.clear_reopen_cooldown()
                # No appid field: the classifier has no lookup from an exe back
                # to a Steam AppID yet. The event shape allows one, and 7d adds
                # the source; writing a guess in the meantime would be exactly
                # the fabricated data the spec forbids.
                session_log.append("rec_start", game=display_name)
        else:
            self.on_state(game=None, folder=None, basename=None, capture=None)
            self._show_desktop_camera()

        self._recording_target = target
        self._applied_capture = mode if target is not None else None

    # How long after start() a running OBS file may be picked up. Covers
    # the first game seen after a restart, including OBS still booting.
    ADOPT_WINDOW_S = 120.0

    # A target change only takes effect once it's been seen this many
    # consecutive polls in a row. Closing a game (especially Unity ones with
    # a crash-handler process) can leave its window flickering in and out of
    # existence for a couple of seconds during teardown; without this, that
    # flicker caused several rapid stop/start cycles - and several tiny
    # leftover clips - for what should have been one clean stop.
    DEBOUNCE_TICKS = 2

    def _obs_requests_ready(self):
        """True when OBS accepts ordinary websocket requests."""
        if not self.obs.connected:
            self._obs_not_ready_since = None
            return False
        try:
            self.obs.get_version()
            self._obs_not_ready_since = None
            return True
        except OBSError as exc:
            if is_not_ready_error(exc):
                if self._obs_not_ready_since is None:
                    self._obs_not_ready_since = time.monotonic()
                return False
            raise

    def _maybe_recover_stuck_obs(self):
        """Restart OBS when the websocket is up but the frontend never loads."""
        if self._obs_not_ready_since is None:
            return False
        elapsed = time.monotonic() - self._obs_not_ready_since
        threshold = (self.NOT_READY_RECOVERY_ZOMBIE_S
                     if self._obs_was_running_at_start
                     else self.NOT_READY_RECOVERY_AFTER_S)
        if elapsed < threshold:
            return False
        now = time.monotonic()
        if now - self._last_obs_recovery_at < self.NOT_READY_RECOVERY_COOLDOWN_S:
            return False
        return self._recover_stuck_obs()

    def _recover_stuck_obs(self):
        ok = recover_stuck_obs(
            self.obs, self.config, self.log,
            on_connection_change=self._on_recover_connection,
        )
        if ok:
            self._was_disconnected = False
            self._last_obs_recovery_at = time.monotonic()
            self._obs_not_ready_since = None
        else:
            self._last_obs_recovery_at = time.monotonic()
        return ok

    def _on_recover_connection(self, connected):
        self._was_disconnected = not connected
        self.on_connection_change(bool(connected))

    def _enforce_mic_policy(self, call_state, record_status=None):
        """Point mics off the AirPods and mute them unless a Discord call is live.

        Read-only towards the recording: device and mute only. A failure
        here must not stop the poll loop, and it must not be logged on
        every tick. ``call_state`` is yes / no / unknown; unknown does
        not move the mute.
        """
        target = self._recording_target
        basename = target[1] if target else ""
        display = target[2] if target else ""
        try:
            notes = mic_policy.enforce(
                self.obs, basename, display, call_state, record_status=record_status)
        except Exception as exc:
            error = str(exc)
            now = time.monotonic()
            if now - self._last_mic_fail_log < 30:
                return
            self._last_mic_fail_log = now
            self.log("[Mic] Policy failed: %s" % error)
            return
        for note in notes:
            self.log("[Mic] %s" % note)

    def _capture_aimed_at(self):
        """Executable the enabled game or window source is pointed at.

        None when OBS could not be read. An empty string means a source is
        on but it has no window.
        """
        try:
            scene = self.obs.get_current_program_scene()
            items = self.obs.get_scene_item_list(scene) if scene else []
        except Exception:
            return None
        aimed = ""
        self._game_capture_on = any(
            item.get("sourceName") == GAME_CAPTURE_INPUT_NAME
            and item.get("sceneItemEnabled", True) for item in items or [])
        for item in items or []:
            kind = item.get("inputKind") or ""
            name = (item.get("sourceName") or "").lower()
            # Display Capture has no game exe, so it never counts as aimed.
            if kind == "monitor_capture" or name == "display capture":
                if item.get("sceneItemEnabled", True):
                    aimed = "monitor"
                continue
            if kind not in ("game_capture", "window_capture"):
                continue
            if not item.get("sceneItemEnabled", True):
                continue
            name = item.get("sourceName") or ""
            try:
                settings = self.obs.get_input_settings(name) or {}
            except Exception:
                return None
            exe = audio_routes.exe_of(settings.get("window") or "").lower()
            if exe:
                return exe
            aimed = ""
        return aimed

    def _follow_recorded_game(self):
        """Point the picture at the game this file is actually recording."""
        target = self._recording_target
        if not target:
            return
        want = (target[1] or "").lower()
        if not want:
            return
        aimed = self._capture_aimed_at()
        if aimed is None:
            return
        # Aimed right is not enough for a window-only game: Game Capture
        # left on and aimed at it shows black and wins the aim check.
        if aimed == want and not (hook_blocked(want)
                                  and getattr(self, "_game_capture_on", False)):
            return
        exe_path, _name = _process_info(target[0])
        if not exe_path:
            for pid, path, _proc, _title, _cls in list_visible_windows():
                if path and os.path.basename(path).lower() == want:
                    exe_path = path
                    break
        if exe_path:
            self._retarget_game_capture(exe_path)

    def _enforce_audio_routes(self, record_status=None):
        """Split game, mic, Discord and music onto their own tracks.

        Does not start or stop the recording. A failure is logged at most
        twice a minute so a missing source cannot stall the poll loop.
        The game being recorded is required, so its sound stays on the
        game track even when the hook is parked.
        """
        required = ()
        if self._recording_target:
            required = (self._recording_target[1],)
        try:
            notes = audio_routes.enforce(self.obs, required_exes=required,
                                         record_status=record_status)
        except Exception as exc:
            error = str(exc)
            now = time.monotonic()
            if now - self._last_audio_fail_log < 30:
                return
            self._last_audio_fail_log = now
            self.log("[Audio] Routes failed: %s" % error)
            return
        for note in notes:
            self.log("[Audio] %s" % note)

    def _log_start_failure(self, message):
        now = time.monotonic()
        if now - self._last_start_fail_logged_at < self.START_FAIL_LOG_INTERVAL_S:
            return
        self._last_start_fail_logged_at = now
        self.log(message)

    def _reconcile_after_reconnect(self):
        """Keep the target when OBS is still recording; drop it when it isn't.

        A status call that fails leaves the target alone. Clearing on a
        transient error is the same bug as clearing on the disconnect.
        """
        try:
            active = bool(self.obs.get_record_status().get("outputActive"))
        except Exception:
            # Ask again on the next tick. Clearing here, on a transient
            # error, splits a recording that is still running.
            self._reconcile_pending = True
            return
        self._reconcile_pending = False
        if active:
            return
        self._recording_target = None
        self._auto_paused = False
        self._applied_capture = None

    def _maybe_reconnect(self):
        """If OBS crashes/closes mid-session, the websocket recv loop
        detects it and self.obs.connected goes False - but nothing
        previously tried to get it back. This recovers automatically
        instead of requiring the user to restart the app."""
        if self.obs.connected:
            if self._was_disconnected:
                self._was_disconnected = False
                self._reconcile_pending = True
                self.on_connection_change(True)
                self.log("[OBS] Connection restored.")
            if self._reconcile_pending:
                self._reconcile_after_reconnect()
            return True

        if not self._was_disconnected:
            self._was_disconnected = True
            # A dropped websocket is not evidence OBS stopped recording.
            # Clearing the target here made the next tick stop-and-restart
            # a recording that was still running, or — if the game had
            # closed — leave OBS recording with nothing tracking it.
            self._layout_applied = False
            self._idle_scene.reset()
            self._gap_town.reset()
            self.on_connection_change(False)
            self.log("[OBS] Connection lost - will keep trying to reconnect.")

        now = time.time()
        interval = self.config.get("reconnect_interval_seconds", 10)
        if now - self._last_reconnect_attempt < interval:
            return False
        self._last_reconnect_attempt = now

        ensure_obs_running(self.config.get("obs_path"), log=self.log)
        try:
            self.obs.connect()
        except Exception as e:
            self.log(f"[OBS] Reconnect attempt failed: {e}")
            return self.obs.connected
        return self.obs.connected

    def _loop(self):
        while self._running:
            try:
                if not self._maybe_reconnect():
                    time.sleep(self.config["poll_interval_seconds"])
                    continue

                obs_ready = self._obs_requests_ready()
                if not obs_ready and self._maybe_recover_stuck_obs():
                    time.sleep(self.config["poll_interval_seconds"])
                    continue

                record_status = {}
                target = self._recording_target
                set_gamepad_counts(target is not None
                                   and emulators.is_emulator(target[1]))
                idle_for = get_idle_duration()
                is_idle = idle_for >= self.config["idle_timeout_seconds"]
                game_still_running = self._current_target_still_running()
                # Active Discord *call* (not merely Discord open). Holds stop
                # across game switches and suppresses idle pause while true.
                call_state = discord_detect.discord_call_state()
                in_discord_call = call_state == "yes"
                if in_discord_call and not self._discord_call_open:
                    self.log("[Discord] In a call - recording keeps rolling.")
                    self._discord_call_open = True
                elif call_state == "no" and self._discord_call_open:
                    self.log("[Discord] Call ended.")
                    self._discord_call_open = False
                if obs_ready:
                    self._adopt_tick()
                    # Before the layout pass: it adds sources to the recording
                    # scene, which ensure() learns if OBS opened on idle.
                    self._idle_scene.ensure()
                    if not self._layout_applied:
                        try:
                            self._layout_applied = apply_obs_layout(
                                self.obs, log=self.log)
                        except Exception as exc:
                            self.log("[OBS] Layout was not applied: %s" % exc)
                    try:
                        record_status = self.obs.get_record_status() or {}
                    except OBSError:
                        record_status = {}
                    self._gap_town.tick(
                        recording=(self._recording_target is not None
                                   and bool(record_status.get("outputActive"))),
                        game_gone=not game_still_running,
                        in_call=self._discord_call_open)
                    self._enforce_mic_policy(call_state, record_status)
                    self._follow_recorded_game()
                    self._enforce_audio_routes(record_status)
                    # Manual Stop goes straight to OBS and never passes
                    # _stop_current_recording, so the scene has to be put
                    # back from here. Hide is idempotent once it has run.
                    if (self._recording_target is not None
                            and record_status.get("outputActive")):
                        self._hide_display_capture()
                    elif self._recording_target is None:
                        # Just restarted onto a live file: the game is about
                        # to be picked up, so don't flash the desktop into it.
                        if not (record_status.get("outputActive")
                                and self._adopt_window_open()):
                            self._show_desktop_camera()
                    elif self._hidden_display:
                        self._restore_display_capture()
                is_gated = (
                    game_still_running
                    and self._recording_target is not None
                    and self._recording_target[1] in SESSION_GATES
                )

                if is_gated:
                    # For a session-gated app (Moonlight) local idle is
                    # meaningless - your keyboard/mouse input is being sent to
                    # the remote host, so GetLastInputInfo reports you idle
                    # even while you're actively playing. So ignore idle
                    # entirely and pause ONLY when the stream itself drops.
                    gate_open = self._recording_gate_open(self._recording_target[1])
                else:
                    gate_open = True
                # Alt-tab is not a pause. The sticky lock keeps this file on
                # the game, and Display Capture is hidden so the desktop
                # cannot show through. Idle and a manual pause are the only
                # holds, plus a gated session whose stream has ended.
                should_pause, pause_reason = self._should_auto_pause(
                    is_idle=is_idle,
                    is_gated=is_gated,
                    gate_open=gate_open,
                    audio_alive=self._audio_keep_alive.active(),
                    in_discord_call=in_discord_call,
                )

                # The GUI "Idle" pill reflects whether recording is actually
                # being held idle, not just the raw local input timer - so it
                # won't read "idle" while a stream or a voice call keeps it live.
                self.on_state(idle=should_pause)

                if game_still_running and should_pause:
                    # Pause in place rather than stopping - the game's still
                    # open. Resuming continues the same file instead of
                    # starting a new clip. Skip target resolution this tick.
                    if obs_ready:
                        self._ensure_paused(reason=pause_reason)
                    self._pending_target = _UNSET
                    self._pending_count = 0
                    time.sleep(self.config["poll_interval_seconds"])
                    continue

                if self._auto_paused and obs_ready:
                    self._ensure_resumed()

                target, hold_recording = self._next_target(
                    in_discord_call=in_discord_call,
                    game_still_running=game_still_running,
                    is_idle=is_idle,
                )
                if obs_ready:
                    self._idle_scene.tick(
                        target is None
                        and self._recording_target is None
                        and self._pending_target in (_UNSET, None)
                        and not record_status.get("outputActive"))

                self._refresh_hold_off()
                self._refresh_choice()

                if target == self._recording_target:
                    if (target is not None and obs_ready
                            and not self._note_capture_change(target)):
                        self._apply_target(target)
                    self._pending_target = _UNSET
                    self._pending_count = 0
                else:
                    if target == self._pending_target:
                        self._pending_count += 1
                    else:
                        self._pending_target = target
                        self._pending_count = 1
                    if self._pending_count >= self.DEBOUNCE_TICKS:
                        blocked = self._auto_start_blocked(target)
                        if blocked == "hold":
                            # Manual stop is sticky: never auto-StartRecord.
                            # Prompt for a different game immediately, or the
                            # same game after HOLDOFF_SAME_GAME_SECONDS.
                            self._maybe_prompt_hold_off(target)
                            self.on_state(game=target[2], folder=None,
                                          idle=should_pause,
                                          basename=target[1],
                                          capture=self._capture_mode(target[1]))
                            self._pending_target = _UNSET
                            self._pending_count = 0
                        elif blocked == "cooldown":
                            # Natural close quiet window: same game stays quiet;
                            # other games fall through to _apply_target.
                            self.on_state(game=target[2], folder=None,
                                          idle=should_pause,
                                          basename=target[1],
                                          capture=self._capture_mode(target[1]))
                            self._pending_target = _UNSET
                            self._pending_count = 0
                        else:
                            if obs_ready:
                                self._apply_target(target,
                                                   hold_recording=hold_recording)
                                self._pending_target = _UNSET
                                self._pending_count = 0
                                self._maybe_offer_choice(target)
                            elif target is not None:
                                # Debounce is satisfied but OBS is still
                                # booting — show the game and retry next tick.
                                self.on_state(
                                    game=target[2], folder=None,
                                    idle=should_pause, basename=target[1],
                                    capture=self._capture_mode(target[1]))
            except Exception as e:  # keep the loop alive no matter what
                self.log(f"[Monitor] Error: {e}")
            time.sleep(self.config["poll_interval_seconds"])
