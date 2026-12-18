"""When a PlayStation controller was last touched (Windows only).

Windows' idle clock (GetLastInputInfo) only sees keyboard and mouse. A
DualSense driving an emulator is invisible to it, so a long cutscene-free
session on the pad looks idle and the recording pauses. This reads the pad's
HID input reports directly - shared, read-only, beside whatever the game has
open - and remembers when a stick, trigger or button last moved.

No dependency: hid.dll and setupapi.dll through ctypes. Reading starts on
the first ``idle_seconds()`` call and stops by itself once nobody has asked
for a while, so the pad is only watched while it matters.

Report layouts (DualSense / DualSense Edge):
  USB          id 0x01, 64 bytes: sticks [1:5], L2 R2 [5:7], buttons [8:11]
  Bluetooth    id 0x31 (full):    sticks [2:6], L2 R2 [6:8], buttons [9:12]
  Bluetooth    id 0x01 (simple):  sticks [1:5], buttons [5:8], L2 R2 [8:10]
The motion sensors change in every report, so they are never looked at.
"""

import ctypes
import os
import threading
import time
from ctypes import wintypes

SONY_VID = 0x054C
PAD_PIDS = (0x0CE6, 0x0DF2)   # DualSense, DualSense Edge

STICK_DEADZONE = 28           # out of 0..255, centre 128
TRIGGER_DEADZONE = 24
RESCAN_SECONDS = 5.0          # look for a pad that was plugged in / paired late
STOP_AFTER_UNASKED = 30.0     # nobody asked for this long: close the pad

_lock = threading.Lock()
_last_active = 0.0            # time.monotonic() of the last real input
_last_asked = 0.0
_worker = None


def _ids_from_path(path):
    p = path.lower()
    for vid_tag in ("vid_%04x" % SONY_VID, "vid&0002%04x" % SONY_VID):
        if vid_tag in p:
            for pid in PAD_PIDS:
                if ("pid_%04x" % pid) in p or ("pid&%04x" % pid) in p:
                    return True
    return False


def parse_state(report):
    """(sticks, triggers, buttons) from one input report, or None.

    Buttons come back with the d-pad 'neutral' value and the report counters
    stripped, so an untouched pad always gives the same tuple.
    """
    if not report:
        return None
    rid = report[0]
    if rid == 0x31 and len(report) >= 12:
        sticks, trig, btn = report[2:6], report[6:8], report[9:12]
    elif rid == 0x01 and len(report) >= 11 and len(report) < 20:
        sticks, btn, trig = report[1:5], report[5:8], report[8:10]
    elif rid == 0x01 and len(report) >= 11:
        sticks, trig, btn = report[1:5], report[5:7], report[8:11]
    else:
        return None
    buttons = (btn[0], btn[1], btn[2] & 0x07)
    return tuple(sticks), tuple(trig), buttons


def is_active(state, previous):
    """True when this report shows someone using the pad."""
    if state is None:
        return False
    sticks, trig, buttons = state
    if any(abs(v - 128) > STICK_DEADZONE for v in sticks):
        return True
    if any(v > TRIGGER_DEADZONE for v in trig):
        return True
    dpad = buttons[0] & 0x0F
    if dpad != 0x08 or buttons[0] & 0xF0 or buttons[1] or buttons[2]:
        return True
    if previous is not None and previous[2] != buttons:
        return True
    return False


def mark_active(now=None):
    global _last_active
    with _lock:
        _last_active = time.monotonic() if now is None else now


def idle_seconds():
    """Seconds since the pad was last used; inf when never seen in use."""
    global _last_asked
    with _lock:
        _last_asked = time.monotonic()
        last = _last_active
    _ensure_worker()
    if not last:
        return float("inf")
    return max(0.0, time.monotonic() - last)


# --- Windows HID plumbing --------------------------------------------------

class _GUID(ctypes.Structure):
    _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
                ("Data3", wintypes.WORD), ("Data4", ctypes.c_ubyte * 8)]


class _SP_DEVICE_INTERFACE_DATA(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("InterfaceClassGuid", _GUID),
                ("Flags", wintypes.DWORD), ("Reserved", ctypes.c_void_p)]


_DIGCF_PRESENT = 0x02
_DIGCF_DEVICEINTERFACE = 0x10
_GENERIC_READ = 0x80000000
_FILE_SHARE_READ = 0x1
_FILE_SHARE_WRITE = 0x2
_OPEN_EXISTING = 3
_INVALID_HANDLE = ctypes.c_void_p(-1).value


def pad_paths():
    """Device paths of every connected DualSense HID interface."""
    return _pad_paths()


def _pad_paths():
    """Device paths of every connected DualSense HID interface."""
    if os.name != "nt":
        return []
    hid = ctypes.windll.hid
    setup = ctypes.windll.setupapi
    setup.SetupDiGetClassDevsW.restype = ctypes.c_void_p
    setup.SetupDiGetClassDevsW.argtypes = [ctypes.POINTER(_GUID), ctypes.c_wchar_p,
                                           ctypes.c_void_p, wintypes.DWORD]
    setup.SetupDiEnumDeviceInterfaces.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(_GUID), wintypes.DWORD,
        ctypes.POINTER(_SP_DEVICE_INTERFACE_DATA)]
    setup.SetupDiGetDeviceInterfaceDetailW.argtypes = [
        ctypes.c_void_p, ctypes.POINTER(_SP_DEVICE_INTERFACE_DATA), ctypes.c_void_p,
        wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
    setup.SetupDiDestroyDeviceInfoList.argtypes = [ctypes.c_void_p]

    guid = _GUID()
    hid.HidD_GetHidGuid(ctypes.byref(guid))
    devs = setup.SetupDiGetClassDevsW(ctypes.byref(guid), None, None,
                                      _DIGCF_PRESENT | _DIGCF_DEVICEINTERFACE)
    if not devs or devs == _INVALID_HANDLE:
        return []
    paths = []
    try:
        index = 0
        while True:
            iface = _SP_DEVICE_INTERFACE_DATA()
            iface.cbSize = ctypes.sizeof(iface)
            if not setup.SetupDiEnumDeviceInterfaces(devs, None, ctypes.byref(guid),
                                                     index, ctypes.byref(iface)):
                break
            index += 1
            needed = wintypes.DWORD()
            setup.SetupDiGetDeviceInterfaceDetailW(devs, ctypes.byref(iface), None, 0,
                                                   ctypes.byref(needed), None)
            if not needed.value:
                continue
            buf = ctypes.create_string_buffer(needed.value)
            # SP_DEVICE_INTERFACE_DETAIL_DATA_W.cbSize: 8 on 64-bit, 6 on 32-bit
            ctypes.c_uint32.from_buffer(buf).value = 8 if ctypes.sizeof(ctypes.c_void_p) == 8 else 6
            if not setup.SetupDiGetDeviceInterfaceDetailW(devs, ctypes.byref(iface), buf,
                                                          needed, None, None):
                continue
            path = ctypes.wstring_at(ctypes.addressof(buf) + 4)
            if _ids_from_path(path):
                paths.append(path)
    finally:
        setup.SetupDiDestroyDeviceInfoList(devs)
    return paths


class _Worker(threading.Thread):
    """Reads every connected pad until nobody has asked for a while."""

    def __init__(self):
        super().__init__(name="gamepad-activity", daemon=True)
        self._readers = {}    # path -> thread
        self._handles = {}    # path -> handle
        self._hlock = threading.Lock()

    def run(self):
        global _worker
        try:
            while True:
                with _lock:
                    unasked = time.monotonic() - _last_asked
                if unasked > STOP_AFTER_UNASKED:
                    break
                try:
                    for path in _pad_paths():
                        if path not in self._readers:
                            t = threading.Thread(target=self._read, args=(path,),
                                                 name="gamepad-read", daemon=True)
                            self._readers[path] = t
                            t.start()
                except OSError:
                    pass
                self._readers = {p: t for p, t in self._readers.items() if t.is_alive()}
                time.sleep(RESCAN_SECONDS)
        finally:
            self._close_all()
            with _lock:
                if _worker is self:
                    _worker = None

    def _close_all(self):
        k32 = ctypes.windll.kernel32
        with self._hlock:
            for handle in self._handles.values():
                k32.CancelIoEx(ctypes.c_void_p(handle), None)
                k32.CloseHandle(ctypes.c_void_p(handle))
            self._handles.clear()

    def _read(self, path):
        k32 = ctypes.windll.kernel32
        k32.CreateFileW.restype = ctypes.c_void_p
        k32.CreateFileW.argtypes = [ctypes.c_wchar_p, wintypes.DWORD, wintypes.DWORD,
                                    ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD,
                                    ctypes.c_void_p]
        k32.ReadFile.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD,
                                 ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
        handle = k32.CreateFileW(path, _GENERIC_READ,
                                 _FILE_SHARE_READ | _FILE_SHARE_WRITE,
                                 None, _OPEN_EXISTING, 0, None)
        if not handle or handle == _INVALID_HANDLE:
            return
        with self._hlock:
            self._handles[path] = handle
        buf = ctypes.create_string_buffer(1024)
        got = wintypes.DWORD()
        previous = None
        try:
            while True:
                if not k32.ReadFile(handle, buf, len(buf), ctypes.byref(got), None):
                    break   # unplugged, or cancelled by _close_all
                state = parse_state(buf.raw[:got.value])
                if is_active(state, previous):
                    mark_active()
                if state is not None:
                    previous = state
        finally:
            with self._hlock:
                if self._handles.pop(path, None) is not None:
                    k32.CloseHandle(ctypes.c_void_p(handle))


def _ensure_worker():
    global _worker
    if os.name != "nt":
        return
    with _lock:
        if _worker is not None and _worker.is_alive():
            return
        _worker = _Worker()
        _worker.start()
