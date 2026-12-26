"""Detect whether Discord currently has an *active voice/video call*.

Used by the monitor to hold a recording across game switches while Anthony is
in a call with friends — not merely because Discord or RustCord is open in
the background (the common case).

Signals, any one is enough:
  1. One Discord process holds a microphone and a speaker open at once. That
     is its voice engine. A full-screen stream hides every label below, and
     this still sees the call.
  2. UI Automation names on Discord's HWNDs that only appear in a live call
     ("Voice Connected", "Return to Call", "Leave Call", …).
  3. Discord window titles that explicitly mention a call / voice connected.

No Discord developer app, no OAuth, no new dependencies. comtypes is already
pulled in by pycaw for AudioKeepAlive.

Honesty rule: return False when Discord is not running, when UIA/title probes
fail, or when nothing matches. Never invent a call from "Discord is open" or
from WASAPI peaks alone (YouTube-in-Discord would false-positive). Playback
without an open microphone, or a microphone without playback (a voice
message), is not a call.

The voice label's ``CurrentName`` is blank on current Discord builds. The
name lives on the UIA Name property (30005), so that is what the walk reads.
A null child pointer from comtypes is not ``None``; treating it as a real
node aborts the walk as "unknown" and the recording is then allowed to stop
in the middle of a call.
"""

from __future__ import annotations

import ctypes
import threading
import time
try:
    from ctypes import wintypes
except ImportError:
    wintypes = None

# Deferred, not module-level: comtypes + psutil cost ~27 ms together and
# Discord detection first runs from the monitor's poll loop - long after the
# window exists (same pattern as steam_scanner/gamesync). Tri-state globals:
# None = not probed yet, module = ok, False = tried and unavailable.
comtypes = None
_COMTYPES = None
psutil = None
_PSUTIL = None


def _comtypes_mod():
    global comtypes, _COMTYPES
    if _COMTYPES is None:
        try:
            import comtypes as _ct
            import comtypes.client  # noqa: F401 - GetModule needs it wired
            comtypes = _ct
            _COMTYPES = True
        except Exception:  # pragma: no cover - optional at runtime
            comtypes = False
            _COMTYPES = False
    return comtypes or None


def _psutil_mod():
    global psutil, _PSUTIL
    if _PSUTIL is None:
        try:
            import psutil as _p
            psutil = _p
            _PSUTIL = True
        except Exception:  # pragma: no cover - optional at runtime
            psutil = False
            _PSUTIL = False
    return psutil or None

# Names Discord exposes in its a11y tree / titles only while a call is live.
# Kept lowercase; matching is substring on the lowered name.
_VOICE_NAME_HINTS = (
    "voice connected",
    "return to call",
    "leave call",
    "end call",
    "disconnect from voice",
    "you are still in the voice channel",
)

# Title-only hints (main Chrome_WidgetWin_1 title is usually "Server - Discord"
# even in a call; these catch PiP / legacy / overlay chrome when present).
_VOICE_TITLE_HINTS = (
    "voice connected",
    "discord call",
    "in a call",
)

# Walking Discord's Electron tree is expensive. The monitor reads the cache
# and a background refresh fills it, so a poll tick never waits on the tree.
_CACHE_TTL_S = 2.0
# One failed look must not forget a clean yes/no. Unknown is "could not
# tell", and treating it as "no" would stop a recording mid-call.
_CLEAN_HOLD_S = 15.0
_cache_until = 0.0
_cache_state = "unknown"
_clean_until = 0.0
_refreshing = False
_refresh_lock = threading.Lock()
# Bumped at the start of every look. A slow look that finishes after a
# newer one must not overwrite it.
_probe_gen = 0

# UIA Name property. CurrentName is blank on the voice-status element.
_UIA_NAME_PROPERTY = 30005

# Depth/breadth caps so a hung a11y tree can't stall the refresh.
_MAX_DEPTH = 30
_MAX_NODES = 2500

# Core Audio values: EDataFlow, DEVICE_STATE_ACTIVE, AudioSessionStateActive.
_RENDER = 0
_CAPTURE = 1
_DEVICE_STATE_ACTIVE = 1
_SESSION_ACTIVE = 1

_DISCORD_EXES = frozenset({
    "discord.exe", "discordptb.exe", "discordcanary.exe", "rustcord.exe",
})
# The Electron client window. Closing Discord to the tray hides this
# window; it does not minimise it, and the call stays up.
_CLIENT_CLASS = "Chrome_WidgetWin_1"
# RustCord is a native window, not Electron. Its live class is "Window Class".
_RUSTCORD_CLASS = "Window Class"


def _discord_pids():
    psutil_mod = _psutil_mod()
    if psutil_mod is None:
        return set()
    out = set()
    try:
        for proc in psutil_mod.process_iter(["name", "pid"]):
            name = (proc.info.get("name") or "").lower()
            if name in _DISCORD_EXES:
                out.add(proc.info["pid"])
    except Exception:
        return set()
    return out


def _discord_hwnds(pids):
    """Discord client windows and their titles.

    Official Discord counts only the Electron client window. RustCord counts
    its native "Window Class" window. Overlay traps, IME popups and empty
    helper HWNDs are not a call signal. A visible client window wins.
    Closing Discord to the tray hides that window rather than minimising
    it, so a hidden client window is used when nothing is on screen.
    """
    if not pids:
        return []
    user32 = ctypes.windll.user32
    visible = []
    hidden = []
    EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

    def cb(hwnd, _lparam):
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value not in pids:
            return True
        cls = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(hwnd, cls, 256)
        if cls.value not in (_CLIENT_CLASS, _RUSTCORD_CLASS):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        row = (int(hwnd), buf.value or "")
        if user32.IsWindowVisible(hwnd):
            visible.append(row)
        else:
            hidden.append(row)
        return True

    try:
        user32.EnumWindows(EnumWindowsProc(cb), 0)
    except Exception:
        return []
    return visible or hidden


def _active_audio_pids(flow):
    """Process ids with a running audio session, or None if unreadable.

    ``flow`` is ``_CAPTURE`` or ``_RENDER``. Every active endpoint is read,
    because Discord can use a device that is not the Windows default.
    """
    ct = _comtypes_mod()
    if ct is None:
        return None
    try:
        ct.CoInitialize()
    except Exception:
        pass
    try:
        from pycaw.api.audiopolicy import (
            IAudioSessionControl2,
            IAudioSessionManager2,
        )
        from pycaw.api.mmdeviceapi import IMMDeviceEnumerator
        from pycaw.constants import CLSID_MMDeviceEnumerator
        endpoints = ct.CoCreateInstance(
            CLSID_MMDeviceEnumerator, IMMDeviceEnumerator,
            ct.CLSCTX_INPROC_SERVER,
        ).EnumAudioEndpoints(flow, _DEVICE_STATE_ACTIVE)
        count = endpoints.GetCount()
    except Exception:
        return None
    pids = set()
    failed = False
    for index in range(count):
        try:
            sessions = endpoints.Item(index).Activate(
                IAudioSessionManager2._iid_, ct.CLSCTX_ALL, None,
            ).QueryInterface(IAudioSessionManager2).GetSessionEnumerator()
            for number in range(sessions.GetCount()):
                session = sessions.GetSession(number).QueryInterface(
                    IAudioSessionControl2)
                if session.GetState() == _SESSION_ACTIVE:
                    pids.add(session.GetProcessId())
        except Exception:
            # One device unplugged mid-read must not hide the others.
            failed = True
    return None if failed and not pids else pids


def _audio_call_state(pids):
    """"yes", "no", or "unknown" from Discord's own open audio streams."""
    capture = _active_audio_pids(_CAPTURE)
    if capture is None:
        return "unknown"
    talking = capture & set(pids)
    if not talking:
        return "no"
    render = _active_audio_pids(_RENDER)
    if render is None:
        return "unknown"
    return "yes" if talking & render else "no"


def _title_says_call(title):
    low = (title or "").lower()
    return any(h in low for h in _VOICE_TITLE_HINTS)


def _name_says_call(name):
    low = (name or "").lower()
    return any(h in low for h in _VOICE_NAME_HINTS)


def _pointer_alive(element):
    """False for a missing element and for comtypes' null COM pointer.

    ``GetFirstChildElement`` / ``GetNextSiblingElement`` return a pointer
    object when there is no sibling. That object is not ``None``, and
    walking it throws. The old walk treated the throw as "unknown" and
    gave up before it reached "Voice Connected".
    """
    if element is None:
        return False
    try:
        return bool(ctypes.cast(element, ctypes.c_void_p).value)
    except Exception:
        return False


def _element_name(element):
    """The accessible name. The Name property, then ``CurrentName``.

    On the voice-status element ``CurrentName`` is blank while property
    30005 still says "Voice Connected". Reading only ``CurrentName`` misses
    a live call.
    """
    try:
        value = element.GetCurrentPropertyValue(_UIA_NAME_PROPERTY)
    except Exception:
        value = None
    if not value:
        try:
            value = element.CurrentName
        except Exception:
            return ""
    return value or ""


def _uia_call_state(hwnds):
    """"yes", "no", or "unknown".

    "no" only when every visible window was walked to the end without a
    call label. A missing UI Automation library, a failed window, or the
    node cap is "unknown" — not proof the call is absent.
    """
    ct = _comtypes_mod()
    if ct is None or not hwnds:
        return "unknown"
    try:
        ct.CoInitialize()
    except Exception:
        pass
    try:
        uia_mod = ct.client.GetModule("UIAutomationCore.dll")
        uia = ct.client.CreateObject(
            "{ff48dba4-60ef-4201-aa87-54103eef594e}",
            interface=uia_mod.IUIAutomation,
        )
        walker = uia.ControlViewWalker
    except Exception:
        return "unknown"

    nodes = 0

    def walk(element, depth):
        nonlocal nodes
        if depth > _MAX_DEPTH or nodes >= _MAX_NODES:
            return "unknown"
        nodes += 1
        if _name_says_call(_element_name(element)):
            return "yes"
        try:
            child = walker.GetFirstChildElement(element)
        except Exception:
            # This node's children could not be read. Callers still walk
            # its siblings, so one bad branch does not hide the voice label.
            return "unknown"
        incomplete = False
        while _pointer_alive(child):
            found = walk(child, depth + 1)
            if found == "yes":
                return "yes"
            if found == "unknown":
                incomplete = True
            if nodes >= _MAX_NODES:
                return "unknown"
            try:
                child = walker.GetNextSiblingElement(child)
            except Exception:
                return "unknown"
        return "unknown" if incomplete else "no"

    saw_clean = False
    saw_unknown = False
    for hwnd, _title in hwnds:
        try:
            el = uia.ElementFromHandle(hwnd)
        except Exception:
            saw_unknown = True
            continue
        if el is None:
            saw_unknown = True
            continue
        try:
            found = walk(el, 0)
        except Exception:
            saw_unknown = True
            continue
        if found == "yes":
            return "yes"
        if found == "unknown":
            saw_unknown = True
        else:
            saw_clean = True
    if saw_unknown or not saw_clean:
        return "unknown"
    return "no"


def _probe_call_state():
    """"yes", "no", or "unknown". Never guesses a call from Discord merely being open."""
    if _psutil_mod() is None:
        return "unknown"
    try:
        pids = _discord_pids()
    except Exception:
        return "unknown"
    if not pids:
        return "no"
    audio = _audio_call_state(pids)
    if audio == "yes":
        return "yes"
    try:
        hwnds = _discord_hwnds(pids)
    except Exception:
        return "unknown"
    if any(_title_says_call(title) for _hwnd, title in hwnds):
        return "yes"
    labels = _uia_call_state(hwnds)
    # Missing labels do not prove the call is over when audio is unreadable.
    if labels == "no" and audio == "unknown":
        return "unknown"
    return labels


def _begin_probe():
    """Claim a generation. A newer look invalidates an older one's result."""
    global _probe_gen
    with _refresh_lock:
        _probe_gen += 1
        return _probe_gen


def _remember(state, gen):
    """Store a probe result. A failed or stale look keeps a newer answer."""
    global _cache_until, _cache_state, _clean_until
    if state not in ("yes", "no", "unknown"):
        state = "unknown"
    now = time.time()
    with _refresh_lock:
        if gen != _probe_gen:
            return _cache_state
        if (state == "unknown" and _cache_state in ("yes", "no")
                and now < _clean_until):
            _cache_until = now + _CACHE_TTL_S
            return _cache_state
        _cache_state = state
        _cache_until = now + _CACHE_TTL_S
        if state in ("yes", "no"):
            _clean_until = now + _CLEAN_HOLD_S
        return _cache_state


def _refresh_worker():
    global _refreshing
    gen = _begin_probe()
    try:
        try:
            state = _probe_call_state()
        except Exception:
            state = "unknown"
        _remember(state, gen)
    finally:
        with _refresh_lock:
            _refreshing = False


def discord_call_state(force=False):
    """"yes" when a call is showing, "no" when Discord is absent or a full
    look found nothing, "unknown" when the probe could not finish.

    The first look runs inline. Later looks refresh on a background thread
    so the monitor poll does not wait on Discord's accessibility tree.
    A stale clean answer is kept until that refresh lands.

    Mute decisions must use this. ``discord_voice_active`` collapses
    "unknown" and "no" into False, which is right for "don't hold the
    recording" and wrong for "mute the mic".
    """
    global _refreshing
    with _refresh_lock:
        until = _cache_until
        state = _cache_state
        refreshing = _refreshing
    if force or until == 0.0:
        gen = _begin_probe()
        try:
            probed = _probe_call_state()
        except Exception:
            probed = "unknown"
        return _remember(probed, gen)
    if time.time() < until:
        return state
    if not refreshing:
        start = False
        with _refresh_lock:
            if not _refreshing:
                _refreshing = True
                start = True
        if start:
            try:
                threading.Thread(
                    target=_refresh_worker, name="discord-call", daemon=True,
                ).start()
            except Exception:
                with _refresh_lock:
                    _refreshing = False
    return state


def discord_voice_active(force=False):
    """True only when Discord shows an active voice/video call.

    False covers both "not in a call" and "could not tell". Callers must
    not treat False as "definitely not in a call" for a destructive action.
    Use ``discord_call_state`` when the difference matters.
    """
    return discord_call_state(force) == "yes"


def _reset_cache_for_tests():
    """Test helper — clear the TTL cache between cases."""
    global _cache_until, _cache_state, _clean_until
    with _refresh_lock:
        _cache_until = 0.0
        _cache_state = "unknown"
        _clean_until = 0.0
