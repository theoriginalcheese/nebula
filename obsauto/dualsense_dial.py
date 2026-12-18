"""DualSense touchpad as a second dial for the K762 menu.

The pad is read the same way as ``gamepad_activity``: shared, read-only HID,
beside whatever the game already has open. Nothing is swallowed, so a game
still sees the click. Gestures become the same kinds the knob already uses:

  click the pad     mute     open, or run the highlighted row
  swipe down / up   nav      walk the list
  swipe left        nav_no   close, or keep the current game on the chooser

USB report 0x01 (64 bytes) and Bluetooth full report 0x31 (78 bytes) carry
the touchpad. A Bluetooth pad that is still sending the short 0x01 report
has no touch data; Nebula does not switch the pad into full reports, because
that change is visible to every program reading it. Steam or a game usually
turns the full reports on.

Touch bytes, including the report id:
  USB  click = byte 10 bit 1; fingers at 33 and 37
  BT   click = byte 11 bit 1; fingers at 34 and 38
Each finger is 4 bytes: bit 7 of the first is set when that finger is up.
X is 12 bits (0..1919), Y is 12 bits (0..1079), Y grows downward.
"""
from __future__ import annotations

import ctypes
import os
import threading
import time
from ctypes import wintypes

from .gamepad_activity import pad_paths

# One row per this many touch units. The pad is 1080 tall, so a short flick
# is one row and a longer drag keeps walking.
SWIPE_Y = 140
# Left to close. Wider than a vertical step so a slightly diagonal swipe
# still counts as moving the highlight.
SWIPE_X = 220
RESCAN_SECONDS = 5.0
CLICK_GAP_S = 0.40          # a second click this soon is the open, not a run
DRIFT = 80                  # rebase after this much travel that did not swipe

_GENERIC_READ = 0x80000000
_FILE_SHARE_READ = 0x1
_FILE_SHARE_WRITE = 0x2
_OPEN_EXISTING = 3
_INVALID_HANDLE = ctypes.c_void_p(-1).value


def _finger(buf, offset):
    """(active, ident, x, y) for one 4-byte touch slot, or None if short."""
    if offset + 4 > len(buf):
        return None
    contact, x_lo, mixed, y_hi = buf[offset:offset + 4]
    active = (contact & 0x80) == 0
    ident = contact & 0x7F
    x = x_lo | ((mixed & 0x0F) << 8)
    y = (mixed >> 4) | (y_hi << 4)
    return active, ident, x, y


def parse_touch(report):
    """``(click, finger)`` from one input report, or None.

    ``finger`` is ``(ident, x, y)`` while a finger is down, else None. The
    dial follows one finger: the lowest slot that is down. The ident is what
    tells a lift-and-replace apart from a swipe.
    """
    if not report:
        return None
    rid = report[0]
    if rid == 0x31 and len(report) >= 42:
        click = bool(report[11] & 0x02)
        slots = (34, 38)
    elif rid == 0x01 and len(report) >= 41:
        click = bool(report[10] & 0x02)
        slots = (33, 37)
    else:
        return None
    finger = None
    for offset in slots:
        parsed = _finger(report, offset)
        if parsed and parsed[0]:
            finger = (parsed[1], parsed[2], parsed[3])
            break
    return click, finger


class TouchGestures:
    """Turns a stream of ``parse_touch`` samples into dial kinds."""

    def __init__(self):
        self._click = False
        self._last_click = 0.0
        self._origin = None
        self._ident = None
        self._closed_swipe = False
        self._suppress_swipe = False

    def feed(self, sample, now=None):
        """Kinds produced by this sample, in order. Empty when nothing happened."""
        if sample is None:
            return []
        now = time.monotonic() if now is None else now
        click, finger = sample
        kinds = []
        if click and not self._click:
            if now - self._last_click >= CLICK_GAP_S:
                kinds.append("mute")
                self._last_click = now
            # A click is a press, even if the finger also slid. Don't also
            # treat that slide as a swipe.
            self._suppress_swipe = True
            self._origin = None
        self._click = click

        if finger is None:
            self._origin = None
            self._ident = None
            self._closed_swipe = False
            if not click:
                self._suppress_swipe = False
            return kinds

        ident, x, y = finger
        if self._suppress_swipe or click:
            return kinds

        # A new contact, or the other finger taking over after a lift, is a
        # fresh start. The jump between the two positions is not a swipe.
        if self._origin is None or ident != self._ident:
            self._ident = ident
            self._origin = (x, y)
            return kinds

        dx = x - self._origin[0]
        dy = y - self._origin[1]
        if (not self._closed_swipe and dx <= -SWIPE_X
                and abs(dx) > abs(dy)):
            kinds.append("nav_no")
            self._closed_swipe = True
            self._origin = (x, y)
            return kinds
        if abs(dy) >= SWIPE_Y and abs(dy) >= abs(dx):
            kinds.append("nav_down" if dy > 0 else "nav_up")
            self._origin = (x, y)
            return kinds
        # Sideways drift would otherwise pin the origin and make the next
        # vertical swipe fail the axis check. Incomplete vertical travel
        # keeps the origin, so a slow swipe still counts.
        if abs(dx) >= DRIFT and abs(dx) > abs(dy):
            self._origin = (x, y)
        return kinds


class PadDial:
    """Watches every DualSense and calls ``on_kind`` for each gesture."""

    def __init__(self, on_kind, on_log=lambda msg: None):
        self._on_kind = on_kind
        self._log = on_log
        self._stop = threading.Event()
        self._thread = None
        self._readers = {}
        self._handles = {}
        self._hlock = threading.Lock()
        self._gestures = {}     # path -> TouchGestures
        self._logged = False
        self._short_logged = False

    def start(self):
        if os.name != "nt":
            return
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, name="dualsense-dial", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        self._close_all()
        thread = self._thread
        self._thread = None
        if thread is not None:
            thread.join(timeout=1.5)
        for reader in list(self._readers.values()):
            reader.join(timeout=0.5)
        self._readers = {}

    def _run(self):
        while not self._stop.is_set():
            try:
                for path in pad_paths():
                    if path not in self._readers:
                        t = threading.Thread(
                            target=self._read, args=(path,),
                            name="dualsense-dial-read", daemon=True)
                        self._readers[path] = t
                        t.start()
            except OSError:
                pass
            self._readers = {p: t for p, t in self._readers.items()
                             if t.is_alive()}
            self._stop.wait(RESCAN_SECONDS)
        self._close_all()

    def _close_all(self):
        if os.name != "nt":
            return
        k32 = ctypes.windll.kernel32
        with self._hlock:
            for handle in self._handles.values():
                k32.CancelIoEx(ctypes.c_void_p(handle), None)
                k32.CloseHandle(ctypes.c_void_p(handle))
            self._handles.clear()

    def _open(self, path):
        k32 = ctypes.windll.kernel32
        k32.CreateFileW.restype = ctypes.c_void_p
        k32.CreateFileW.argtypes = [
            ctypes.c_wchar_p, wintypes.DWORD, wintypes.DWORD,
            ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
        share = _FILE_SHARE_READ | _FILE_SHARE_WRITE
        handle = k32.CreateFileW(
            path, _GENERIC_READ, share, None, _OPEN_EXISTING, 0, None)
        if not handle or handle == _INVALID_HANDLE:
            return None
        return handle

    def _read(self, path):
        k32 = ctypes.windll.kernel32
        k32.ReadFile.argtypes = [
            ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
        handle = self._open(path)
        if handle is None:
            return
        with self._hlock:
            self._handles[path] = handle
        gestures = self._gestures.setdefault(path, TouchGestures())
        buf = ctypes.create_string_buffer(1024)
        got = wintypes.DWORD()
        try:
            while not self._stop.is_set():
                if not k32.ReadFile(handle, buf, len(buf), ctypes.byref(got), None):
                    break
                raw = buf.raw[:got.value]
                sample = parse_touch(raw)
                if sample is None:
                    if (raw and raw[0] == 0x01 and len(raw) < 41
                            and not self._short_logged):
                        self._short_logged = True
                        self._log("[Dial] DualSense is sending short "
                                  "Bluetooth reports, so the touchpad is "
                                  "quiet until a game or Steam asks for "
                                  "the full ones")
                    continue
                if not self._logged:
                    self._logged = True
                    self._log("[Dial] DualSense touchpad is watching")
                for kind in gestures.feed(sample):
                    try:
                        self._on_kind(kind)
                    except Exception as exc:
                        self._log("[Dial] pad gesture failed: %s" % exc)
        finally:
            with self._hlock:
                if self._handles.pop(path, None) is not None:
                    k32.CloseHandle(ctypes.c_void_p(handle))
