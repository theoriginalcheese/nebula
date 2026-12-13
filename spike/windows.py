"""Toast (2i), mini overlay (2k) and the K762 dial menu as separate pywebview windows.

These are deliberately *not* part of the main ``index.html`` surface — another
agent owns ``spike/app.py`` and ``spike/host.py``. This module defines the
windows, their JS APIs, and the interface the host must call.

Wire-up (for the host agent):

    windows = NebulaWindows(host, config)
    host._windows = windows

    # on monitor notify:
    host._on_notify -> windows.toast_replace(event, display_name, details)

    # after poll when recording state changes:
    windows.overlay_sync()

    # palette / tray "Show mini overlay":
    windows.overlay_show()

    # on quit:
    windows.destroy()
"""
from __future__ import annotations

import atexit
import ctypes
import ctypes.wintypes
import json
import os
import random
import threading
import time

import psutil
try:
    import webview
except ImportError:
    webview = None

from obsauto import design_v3 as dv
from obsauto.config import save_config
from spike.dial import (
    CLOSE_MS, DODGE_MS, OPEN_TOTAL_MS, ROW_COUNT, close_pose, corner_dy,
    fit_corner,
    dodge_lift, open_pose,
)
from spike.webview_power import SleepGate, apply_webview_power, prepare_webview_process

HERE = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.join(HERE, "web")
TOAST_HTML = os.path.join(WEB, "toast.html")
OVERLAY_HTML = os.path.join(WEB, "overlay.html")

# Match the Tk capsule tokens (design C). The HWND is clipped to a true pill
# in _clip_capsule (corner diameter = height). Width, height, dust and copy
# track obsauto/design_v3.py TOAST_*.
TOAST_W, TOAST_H = dv.TOAST_W, dv.TOAST_H
TOAST_PROMPT_W, TOAST_PROMPT_H = dv.TOAST_PROMPT_W, dv.TOAST_PROMPT_H
# The drawn menu: 3px well inset, 30px header, 2px row pad, 8px slack,
# then one 38px row each. Three rows were 160px. Five are 236.
DIAL_W = 320
DIAL_H = 46 + ROW_COUNT * 38
DIAL_HTML = os.path.join(WEB, "dial.html")

# Segoe Fluent Icons — same verified codepoints as gui.py, keyed by Phosphor name.
_ICON_CODEPOINTS = {
    "record": 0xE7C8,
    "circle-dashed": 0xEA3A,  # watching - see obsauto/gui.py for why this ring
    "pause": 0xE769,
    "play": 0xE768,
    "scissors": 0xE8C6,
    "square": 0xE73B,
    "arrows-in-simple": 0xE73F,
    "plugs": 0xEB55,
}
ICON_GLYPHS = {name: chr(cp) for name, cp in _ICON_CODEPOINTS.items()}

GWL_EXSTYLE = -20
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_APPWINDOW = 0x00040000
WS_EX_NOACTIVATE = 0x08000000
WM_CLOSE = 0x0010
SW_SHOWNOACTIVATE = 4
HWND_TOPMOST = -1
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020
# A game or another overlay can take the topmost band after we do.
# Re-assert often enough that the toast and the dial do not stay covered,
# without taking focus.
_TOAST_TOP_MS = 100
EVENT_SYSTEM_FOREGROUND = 0x0003
WINEVENT_SKIPOWNPROCESS = 0x0002

# Pointer-sized SetWindowPos. The shared user32 binding has no argtypes, so
# a bare -1 (HWND_TOPMOST) is passed as a 32-bit int. On 64-bit that is not
# the all-ones HWND, and the call quietly does not raise the window.
_SET_WINDOW_POS = None

_LIVENESS_INTERVAL = 3.0
_AUXILIARY_TITLES = frozenset(("Nebula Toast", "Nebula Overlay", "Nebula Dial"))


# --- monitor geometry -------------------------------------------------------

def _toast_workarea():
    """Work area of the monitor the cursor is on (frame 2i positioning)."""
    try:
        from ctypes import Structure, byref, c_long, c_ulong, c_wchar, sizeof, windll

        class POINT(Structure):
            _fields_ = [("x", c_long), ("y", c_long)]

        class RECT(Structure):
            _fields_ = [("left", c_long), ("top", c_long),
                        ("right", c_long), ("bottom", c_long)]

        class MONITORINFOEXW(Structure):
            _fields_ = [("cbSize", c_ulong), ("rcMonitor", RECT),
                        ("rcWork", RECT), ("dwFlags", c_ulong),
                        ("szDevice", c_wchar * 32)]

        pt = POINT()
        windll.user32.GetCursorPos(byref(pt))
        monitor = windll.user32.MonitorFromPoint(pt, 2)
        info = MONITORINFOEXW()
        info.cbSize = sizeof(MONITORINFOEXW)
        if windll.user32.GetMonitorInfoW(monitor, byref(info)):
            r = info.rcWork
            return r.left, r.top, r.right, r.bottom, monitor
    except Exception:
        pass
    return 0, 0, 1920, 1040, None


def _monitor_scale(monitor_handle):
    """pywebview positions in logical px; ``GetMonitorInfo`` is physical."""
    if monitor_handle is None:
        return 1.0
    try:
        from ctypes import byref, c_ulong, windll
        dpi_x = c_ulong()
        dpi_y = c_ulong()
        windll.shcore.GetDpiForMonitor(monitor_handle, 0, byref(dpi_x), byref(dpi_y))
        return dpi_x.value / 96.0
    except Exception:
        return 1.0


def _toast_place(right, bottom, monitor_handle, prompt=False):
    """Logical x/y for ``create_window``, on the PRIMARY monitor.

    pywebview multiplies ``x``/``y`` by the DPI of the monitor the window is
    *created* on - always the primary - while ``GetMonitorInfo`` work areas are
    physical. Dividing by some *other* monitor's scale therefore lands the
    window at (that monitor's coords x primary scale), which on a mixed-DPI
    desktop is nowhere useful: aiming at the bottom of the 100% screen put the
    toast at y=1452 on a desktop 1440 tall, i.e. off the bottom edge.

    Both halves now use the primary, so the division and pywebview's
    multiplication cancel exactly. 2i asks for the cursor's monitor and this
    deliberately does not do that - a toast you cannot see is worse than one on
    the wrong screen, and every attempt to place it cross-monitor
    (SetWindowPos, SetThreadDpiAwarenessContext) was silently virtualised.

    ``right``/``bottom``/``monitor_handle`` are ignored, kept so the call sites
    and _toast_workarea() need not change.
    """
    rect = (ctypes.c_long * 4)()
    ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0)
    scale = _primary_scale()
    w = TOAST_PROMPT_W if prompt else TOAST_W
    h = TOAST_PROMPT_H if prompt else TOAST_H
    x = (rect[2] / scale) - w - dv.TOAST_MARGIN
    y = (rect[3] / scale) - h - dv.TOAST_MARGIN
    return x, y


def _dial_place():
    """Logical x/y for the dial, bottom-right of the primary work area."""
    rect = (ctypes.c_long * 4)()
    ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0)
    scale = _primary_scale()
    x = (rect[2] / scale) - DIAL_W - dv.TOAST_MARGIN
    y = (rect[3] / scale) - DIAL_H - dv.TOAST_MARGIN
    return x, y


def _form_alive(window):
    """True when this slot still has a window we can show.

    A disposed WinForms form stays on the Python object. The toast then
    looks open, the dial keeps the gap, and nothing on screen is actually
    there. A window with no native host yet is still the slot — tests, and
    the moment before the form exists — so only a real ``IsDisposed``
    counts as dead.
    """
    if window is None:
        return False
    try:
        form = window.native
    except AttributeError:
        return True
    except Exception:
        return False
    if form is None:
        return True
    try:
        return not bool(form.IsDisposed)
    except Exception:
        return True


def _toast_painted(window, toast):
    """The toast is actually in the corner, not a hidden warm slot.

    A window at opacity 0 that is not fading in is invisible. Holding the
    dial up for it looks exactly like a toast that is not there. A form
    with no opacity yet (tests, the moment before the native exists) still
    counts, so a live toast keeps its gap.
    """
    try:
        form = window.native
    except Exception:
        return True
    if form is None:
        return True
    try:
        visible = form.Visible
    except Exception:
        visible = None
    if visible is not None and not bool(visible):
        return False
    try:
        opacity = float(form.Opacity)
    except Exception:
        return True
    if opacity >= 0.05:
        return True
    return getattr(toast, "_fade_dir", 0) == 1


def _window_physical_size(window):
    """The HWND's real width and height, in physical pixels."""
    try:
        handle = window.native.Handle
        hwnd = int(handle.ToInt64() if hasattr(handle, "ToInt64") else int(handle))
    except Exception:
        return None
    if not hwnd:
        return None
    rect = ctypes.wintypes.RECT()
    get_rect = ctypes.WINFUNCTYPE(
        ctypes.c_bool, ctypes.c_void_p, ctypes.POINTER(ctypes.wintypes.RECT),
    )(("GetWindowRect", ctypes.windll.user32))
    if not get_rect(ctypes.c_void_p(hwnd), ctypes.byref(rect)):
        return None
    width = int(rect.right - rect.left)
    height = int(rect.bottom - rect.top)
    if width < 8 or height < 8:
        return None
    return width, height


def _corner_physical(w_css, h_css, lift=0):
    """Bottom-right of the primary work area, in PHYSICAL screen pixels.

    ``lift`` raises it by that many physical pixels, so two windows can share
    the corner without sharing the spot.
    """
    # PRIMARY monitor, deliberately - not the one the cursor is on.
    #
    # 2i says "the monitor the cursor is on", and that is what this did. But a
    # cross-monitor SetWindowPos from this process gets its coordinates
    # virtualised whenever the target monitor's DPI differs from the primary's:
    # asking for (-360, 968) on the 100% screen landed the window at
    # (-540, 1452) - the same numbers times the primary's 1.5, off the bottom
    # of the desktop. Asking for a point already on the primary came back
    # exact, every time. SetThreadDpiAwarenessContext did not hold.
    #
    # A toast the user cannot see is worse than a toast on the wrong monitor,
    # and this is the one case that is reliably correct. Revisit if the
    # placement ever needs to follow the cursor again.
    rect = (ctypes.c_long * 4)()
    ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0)
    right, bottom = rect[2], rect[3]
    scale = _primary_scale()
    margin = int(dv.TOAST_MARGIN * scale)
    x = right - int(w_css * scale) - margin
    y = bottom - int(h_css * scale) - margin - lift
    return x, y


def _per_monitor_v2(fn):
    """Run ``fn`` with this thread PER_MONITOR_AWARE_V2, then restore.

    A system-aware thread gets rectangles virtualised on a mixed-DPI desktop,
    so a window that is really off-screen can read back as on it.
    """
    prev_ctx = None
    setter = None
    try:
        setter = ctypes.windll.user32.SetThreadDpiAwarenessContext
        setter.argtypes = [ctypes.c_void_p]
        setter.restype = ctypes.c_void_p
        prev_ctx = setter(ctypes.c_void_p(-4))
    except Exception:
        prev_ctx = None
    try:
        return fn()
    finally:
        if prev_ctx and setter is not None:
            try:
                setter(ctypes.c_void_p(prev_ctx))
            except Exception:
                pass


def _window_on_virtual_screen(window):
    """False only when the HWND's rect provably misses every monitor.

    Must run on the GUI thread (``.Handle``). Anything it cannot read counts
    as on-screen, so a failed probe never moves a toast that was fine.
    """
    try:
        handle = window.native.Handle
        hwnd = int(handle.ToInt64() if hasattr(handle, "ToInt64") else int(handle))
    except Exception:
        return True
    if not hwnd:
        return True

    def probe():
        rect = ctypes.wintypes.RECT()
        get_rect = ctypes.WINFUNCTYPE(
            ctypes.c_bool, ctypes.c_void_p, ctypes.POINTER(ctypes.wintypes.RECT),
        )(("GetWindowRect", ctypes.windll.user32))
        if not get_rect(ctypes.c_void_p(hwnd), ctypes.byref(rect)):
            return True
        metric = ctypes.windll.user32.GetSystemMetrics
        vx, vy = metric(76), metric(77)       # SM_X/YVIRTUALSCREEN
        vw, vh = metric(78), metric(79)       # SM_CX/CYVIRTUALSCREEN
        if vw <= 0 or vh <= 0:
            return True
        return (rect.right > vx and rect.left < vx + vw
                and rect.bottom > vy and rect.top < vy + vh)

    try:
        return bool(_per_monitor_v2(probe))
    except Exception:
        return True


def _clamp_to_primary(x, y, w_css, h_css):
    """Pull a physical point back inside the primary work area."""
    rect = (ctypes.c_long * 4)()
    ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0)
    left, top, right, bottom = rect[0], rect[1], rect[2], rect[3]
    scale = _primary_scale()
    w = int(w_css * scale)
    h = int(h_css * scale)
    x = max(left, min(int(x), right - w))
    y = max(top, min(int(y), bottom - h))
    return x, y


def _primary_scale():
    """Primary monitor's logical-to-physical scale."""
    try:
        dc = ctypes.windll.user32.GetDC(0)
        dpi = ctypes.windll.gdi32.GetDeviceCaps(dc, 88)   # LOGPIXELSX
        ctypes.windll.user32.ReleaseDC(0, dc)
        return (dpi or 96) / 96.0
    except Exception:
        return 1.0


def _make_transparent(window, host=None):
    """Round the HWND via DWM and kill the grey frame border.

    pywebview ``shadow=True`` calls ``DwmExtendFrameIntoClientArea`` with a 1px
    margin so DWM will round a frameless popup — that also paints a visible
    hairline window border (≈#383838 on the desktop composite). The page used
    to add a second grey enclosure (shell stroke + rounded core); that is gone
    in toast.css. This clears the *host* stroke while keeping DWM's round.

    ``transparent=True`` is still avoided: pywebview's path leaves a white form
    BackColor. Full chromakey remains the FINDINGS limit for a true H/2 pill.
    """
    def apply():
        try:
            hwnd = int(window.native.Handle.ToInt64())
            # Plain Python ints for hwnd/attr — wrapping them in c_void_p /
            # c_int blows up on some Python 3.12 builds with
            # TypeError: 'c_long' object cannot be interpreted as an integer.
            round_pref = ctypes.c_int(2)          # DWMWCP_ROUND
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                hwnd, 33, ctypes.byref(round_pref), ctypes.sizeof(round_pref))
            # DWMWA_BORDER_COLOR + DWMWA_COLOR_NONE — no drawn window border.
            no_border = ctypes.c_int(0xFFFFFFFE)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                hwnd, 34, ctypes.byref(no_border), ctypes.sizeof(no_border))
            # DWMWA_SYSTEMBACKDROP_TYPE = NONE — pywebview's dark-theme path
            # sets Mica on the form; a toast must not pick up that wash.
            no_backdrop = ctypes.c_int(1)         # DWMSBT_NONE
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                hwnd, 38, ctypes.byref(no_backdrop), ctypes.sizeof(no_backdrop))
        except Exception as exc:
            if host is not None and hasattr(host, "_log"):
                host._log("[Windows] DWM chrome failed: %s" % exc)

    _run_on_gui(host, apply)


def _clip_capsule(window, host=None):
    """Clip the toast HWND to a capsule (corner diameter = window height).

    Two rectangular plates show past the curve if they are left on. The OS
    shadow is one (the toast window is created with ``shadow=False``). The
    other is Mica: pywebview turns on ``DWMSBT_MAINWINDOW`` for a dark theme,
    and that wash fills the window rectangle even after the region is a pill.
    Drop the extended frame, turn the backdrop off, then clip.
    """
    def apply():
        rgn = None
        try:
            hwnd = int(window.native.Handle.ToInt64())
            rect = ctypes.wintypes.RECT()
            if not ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                return
            w = int(rect.right - rect.left)
            h = int(rect.bottom - rect.top)
            if w < 8 or h < 8:
                return

            class _MARGINS(ctypes.Structure):
                _fields_ = [
                    ("cxLeftWidth", ctypes.c_int),
                    ("cxRightWidth", ctypes.c_int),
                    ("cyTopHeight", ctypes.c_int),
                    ("cyBottomHeight", ctypes.c_int),
                ]

            # pywebview's shadow extends the frame by 1px on each side. That
            # plate is square. Zero it so nothing is drawn outside the curve.
            margins = _MARGINS(0, 0, 0, 0)
            ctypes.windll.dwmapi.DwmExtendFrameIntoClientArea(
                hwnd, ctypes.byref(margins))
            # DONOTROUND — our region is the silhouette. DWM's 8px round
            # would otherwise fight the capsule ends.
            donot = ctypes.c_int(1)            # DWMWCP_DONOTROUND
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                hwnd, 33, ctypes.byref(donot), ctypes.sizeof(donot))
            no_border = ctypes.c_int(0xFFFFFFFE)  # DWMWA_COLOR_NONE
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                hwnd, 34, ctypes.byref(no_border), ctypes.sizeof(no_border))
            # DWMSBT_NONE. Mica (value 2) is the grey square in the corners.
            no_backdrop = ctypes.c_int(1)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                hwnd, 38, ctypes.byref(no_backdrop), ctypes.sizeof(no_backdrop))
            rgn = ctypes.windll.gdi32.CreateRoundRectRgn(0, 0, w + 1, h + 1, h, h)
            if not rgn:
                return
            # SetWindowRgn takes ownership of the region.
            if ctypes.windll.user32.SetWindowRgn(hwnd, rgn, True):
                rgn = None
        except Exception as exc:
            if host is not None and hasattr(host, "_log"):
                host._log("[Windows] capsule clip failed: %s" % exc)
        finally:
            if rgn:
                ctypes.windll.gdi32.DeleteObject(rgn)

    _run_on_gui(host, apply)


def _clip_round_rect(window, radius_css, host=None):
    """Clip an HWND to a rounded rectangle. Radius is CSS px, not a capsule.

    Diameter is ``2 * radius`` scaled by the window's physical width over
    its CSS width, so a 16px corner stays 16px on a 150% monitor.
    """
    def apply():
        rgn = None
        try:
            hwnd = int(window.native.Handle.ToInt64())
            rect = ctypes.wintypes.RECT()
            if not ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                return
            w = int(rect.right - rect.left)
            h = int(rect.bottom - rect.top)
            if w < 8 or h < 8:
                return
            css_w = float(DIAL_W) if DIAL_W else float(w)
            diameter = max(2, int(round(2 * radius_css * w / css_w)))
            donot = ctypes.c_int(1)  # DWMWCP_DONOTROUND — our region is the corner
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                hwnd, 33, ctypes.byref(donot), ctypes.sizeof(donot))
            no_border = ctypes.c_int(0xFFFFFFFE)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                hwnd, 34, ctypes.byref(no_border), ctypes.sizeof(no_border))
            no_backdrop = ctypes.c_int(1)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                hwnd, 38, ctypes.byref(no_backdrop), ctypes.sizeof(no_backdrop))
            rgn = ctypes.windll.gdi32.CreateRoundRectRgn(
                0, 0, w + 1, h + 1, diameter, diameter)
            if not rgn:
                return
            if ctypes.windll.user32.SetWindowRgn(hwnd, rgn, True):
                rgn = None
        except Exception as exc:
            if host is not None and hasattr(host, "_log"):
                host._log("[Dial] round clip failed: %s" % exc)
        finally:
            if rgn:
                ctypes.windll.gdi32.DeleteObject(rgn)

    _run_on_gui(host, apply)


def _place_physical(window, x, y, host=None):
    """Move a window by PHYSICAL screen pixels, bypassing pywebview.

    ``move()`` and the ``x``/``y`` given to ``create_window`` are *logical*
    pixels, converted with ``GetDpiForWindow`` of the monitor the window is on
    **at that moment** - which, before it has been positioned, is the primary.
    On a mixed-DPI desktop that is not the monitor the position was computed
    for, and the two scales multiply out:

        1920x1080 @100% work area -> y = 1080 - 88 - 16 = 976 logical
        applied on the 150% primary               -> 976 * 1.5 = 1464 physical

    on a desktop only 1440 tall. The toast was landing completely off-screen
    whenever the cursor sat on the lower-DPI monitor. Placing in physical
    pixels has no conversion to disagree about.

    ``.Handle`` is a WinForms property, so this has to run on the GUI thread.
    """
    def apply():
        try:
            import ctypes
            hwnd = int(window.native.Handle.ToInt64())
            flags = SWP_NOSIZE | SWP_NOACTIVATE
            # The *thread* has to be per-monitor aware, not just the process.
            # WinForms leaves this GUI thread on a system-aware context, and a
            # system-aware caller gets its coordinates virtualised: asking for
            # (-360, 968) on the 100% monitor landed the window at
            # (-540, 1452) - the same numbers times the primary's 1.5 - which
            # is off the bottom of the desktop. Asking for a point already on
            # the primary came back exact, which is what made this look
            # intermittent rather than systematic.
            prev_ctx = None
            try:
                fn = ctypes.windll.user32.SetThreadDpiAwarenessContext
                fn.argtypes = [ctypes.c_void_p]
                fn.restype = ctypes.c_void_p
                prev_ctx = fn(ctypes.c_void_p(-4))   # PER_MONITOR_AWARE_V2
            except Exception:
                prev_ctx = None
            try:
                _set_window_pos(hwnd, HWND_TOPMOST, flags, int(x), int(y))
            finally:
                if prev_ctx:
                    try:
                        fn(ctypes.c_void_p(prev_ctx))
                    except Exception:
                        pass
        except Exception as exc:
            if host is not None and hasattr(host, "_log"):
                host._log("[Windows] physical placement failed: %s" % exc)

    _run_on_gui(host, apply)


def _monitor_key(x, y):
    """Key for ``mini_overlay_positions`` — matches gui.py / test_step7."""
    try:
        from ctypes import Structure, byref, c_long, c_ulong, c_wchar, sizeof, windll

        class POINT(Structure):
            _fields_ = [("x", c_long), ("y", c_long)]

        class RECT(Structure):
            _fields_ = [("left", c_long), ("top", c_long),
                        ("right", c_long), ("bottom", c_long)]

        class MONITORINFOEXW(Structure):
            _fields_ = [("cbSize", c_ulong), ("rcMonitor", RECT),
                        ("rcWork", RECT), ("dwFlags", c_ulong),
                        ("szDevice", c_wchar * 32)]

        monitor = windll.user32.MonitorFromPoint(POINT(int(x), int(y)), 2)
        info = MONITORINFOEXW()
        info.cbSize = sizeof(MONITORINFOEXW)
        if windll.user32.GetMonitorInfoW(monitor, byref(info)):
            r = info.rcWork
            return "%d,%d,%d,%d" % (r.left, r.top, r.right, r.bottom), (
                r.left, r.top, r.right, r.bottom)
    except Exception:
        pass
    return "primary", (0, 0, 1920, 1080)


def _get_exstyle(hwnd):
    """Extended style via GetWindowLongPtrW.

    GetWindowLongW takes a 32-bit HWND. On 64-bit that truncates the handle,
    the call fails, and the topmost bit is never stored — so a later border
    change drops the window back under whatever is in front.
    """
    get_long = ctypes.WINFUNCTYPE(
        ctypes.c_ssize_t, ctypes.c_void_p, ctypes.c_int,
    )(("GetWindowLongPtrW", ctypes.windll.user32))
    return int(get_long(ctypes.c_void_p(int(hwnd)), GWL_EXSTYLE))


def _set_exstyle(hwnd, style):
    set_long = ctypes.WINFUNCTYPE(
        ctypes.c_ssize_t, ctypes.c_void_p, ctypes.c_int, ctypes.c_ssize_t,
    )(("SetWindowLongPtrW", ctypes.windll.user32))
    set_long(ctypes.c_void_p(int(hwnd)), GWL_EXSTYLE, int(style))


def _hide_from_taskbar(window, on_log=None):
    """Toast / overlay: no taskbar button, no activation flash.

    Sets ``WS_EX_TOOLWINDOW``, clears ``WS_EX_APPWINDOW``, and adds
    ``WS_EX_NOACTIVATE`` so Show/replace never steals focus or bounces the
    taskbar. ``SetWindowPos(... FRAMECHANGED | NOACTIVATE)`` forces the shell
    to re-read the styles — without that, a later ``Form.Show()`` can put the
    button back.

    ⚠️ Must run on the GUI thread. ``native.Handle`` is a WinForms property and
    reading it from another thread throws - which, under the old bare
    ``except: pass``, meant this silently did nothing and the overlay kept its
    taskbar entry.
    """
    try:
        hwnd = int(window.native.Handle.ToInt64())
        style = _get_exstyle(hwnd)
        style = (
            style | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
        ) & ~WS_EX_APPWINDOW
        _set_exstyle(hwnd, style)
        # Shell only picks up EXSTYLE changes after a frame change.
        # HWND_TOPMOST here as well: a frame change that only says
        # NOZORDER leaves a game that grabbed the band in front.
        _set_window_pos(
            hwnd, HWND_TOPMOST,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_FRAMECHANGED,
        )
    except Exception as exc:
        if on_log:
            on_log("[Windows] taskbar hide failed: %s" % exc)


def _set_window_pos(hwnd, insert_after, flags, x=0, y=0):
    """SetWindowPos with a pointer-sized insert-after handle.

    A bare ``-1`` through the shared user32 binding is a 32-bit int. On
    64-bit that is not ``HWND_TOPMOST``, and the call moves the window
    without raising it.
    """
    global _SET_WINDOW_POS
    if _SET_WINDOW_POS is None:
        _SET_WINDOW_POS = ctypes.WINFUNCTYPE(
            ctypes.c_bool,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_uint,
        )(("SetWindowPos", ctypes.windll.user32))
    return bool(_SET_WINDOW_POS(
        ctypes.c_void_p(int(hwnd)),
        ctypes.c_void_p(int(insert_after)),
        int(x), int(y), 0, 0,
        int(flags),
    ))


def _raise_visible_aux(host):
    """Put the open dial, then the open toast, above every other window.

    The toast is last so it stays above the dial when they share the
    corner. Returns False when this host has no auxiliary facade yet,
    so the caller can still raise the one window it owns.
    """
    windows = getattr(host, "_windows", None) if host is not None else None
    if windows is None:
        return False
    for ctrl in (
        getattr(windows, "dial", None),
        getattr(windows, "toast", None),
    ):
        if ctrl is None or not getattr(ctrl, "_showing", False):
            continue
        win = getattr(ctrl, "_window", None)
        if _form_alive(win):
            _raise_above(win)
    return True


_ONTOP_HOOK = None
_ONTOP_PROC = None


def _ensure_ontop_hook(host):
    """Re-raise the moment some other process becomes the foreground.

    The timer covers a game that grabs the topmost band without a focus
    change. This covers the focus change itself, which is when a
    fullscreen window otherwise covers the corner until the next tick.
    Installed on the GUI thread: an out-of-context hook is delivered
    there, and ``native.Handle`` is only safe on that thread.
    """
    global _ONTOP_HOOK, _ONTOP_PROC
    if _ONTOP_HOOK:
        return

    def _proc(_hook, _event, _hwnd, _id_obj, _id_child, _thread, _time_ms):
        try:
            _raise_visible_aux(host)
        except Exception:
            pass

    try:
        proc_type = ctypes.WINFUNCTYPE(
            None,
            ctypes.c_void_p,
            ctypes.c_uint,
            ctypes.c_void_p,
            ctypes.c_long,
            ctypes.c_long,
            ctypes.c_uint,
            ctypes.c_uint,
        )
        _ONTOP_PROC = proc_type(_proc)
        set_hook = ctypes.WINFUNCTYPE(
            ctypes.c_void_p,
            ctypes.c_uint,
            ctypes.c_uint,
            ctypes.c_void_p,
            proc_type,
            ctypes.c_uint,
            ctypes.c_uint,
            ctypes.c_uint,
        )(("SetWinEventHook", ctypes.windll.user32))
        hook = set_hook(
            EVENT_SYSTEM_FOREGROUND,
            EVENT_SYSTEM_FOREGROUND,
            None,
            _ONTOP_PROC,
            0,
            0,
            WINEVENT_SKIPOWNPROCESS,
        )
    except Exception:
        _ONTOP_PROC = None
        return
    if hook:
        _ONTOP_HOOK = hook


def _release_ontop_hook(host=None):
    """Drop the foreground hook on the thread that installed it.

    ``UnhookWinEvent`` only works from that thread. Clearing the callback
    first would leave a live hook pointing at freed memory.
    """
    if not _ONTOP_HOOK:
        return

    def _unhook():
        global _ONTOP_HOOK, _ONTOP_PROC
        current = _ONTOP_HOOK
        if not current:
            return
        try:
            unhook = ctypes.WINFUNCTYPE(
                ctypes.c_bool, ctypes.c_void_p,
            )(("UnhookWinEvent", ctypes.windll.user32))
            ok = bool(unhook(ctypes.c_void_p(int(current))))
        except Exception:
            ok = False
        if ok:
            _ONTOP_HOOK = None
            _ONTOP_PROC = None

    _run_on_gui(host, _unhook)


def _raise_above(window):
    """Put this HWND above every other window, without taking focus.

    pywebview sets ``Form.TopMost`` before ``FormBorderStyle.None``, and that
    border change drops the topmost bit. A later ``on_top = True`` from the
    push worker is cross-thread and gets swallowed. ``ShowWindow`` with
    ``SW_SHOWNOACTIVATE`` does not raise z-order either, so a game or
    browser that was already in front stays in front.

    Do not set ``Form.TopMost``. That property's own SetWindowPos omits
    ``SWP_NOACTIVATE`` and steals the foreground — a toast would yank a
    game out of focus. A pointer-sized ``HWND_TOPMOST`` plus ``NOACTIVATE``
    raises the window and leaves focus where it was.

    Must run on the GUI thread (``native.Handle``).
    """
    try:
        hwnd = int(window.native.Handle.ToInt64())
    except Exception:
        return
    if not hwnd:
        return
    flags = SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE
    try:
        style = _get_exstyle(hwnd)
        want = (
            style | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
        ) & ~WS_EX_APPWINDOW
        if want != style:
            _set_exstyle(hwnd, want)
            flags |= SWP_FRAMECHANGED
    except Exception:
        pass
    try:
        _set_window_pos(hwnd, HWND_TOPMOST, flags)
    except Exception:
        pass


def _show_noactivate(window, on_log=None):
    """Show an auxiliary HWND without a taskbar button or activation flash.

    Prefer ``ShowWindow(SW_SHOWNOACTIVATE)`` over pywebview ``show()`` —
    WinForms ``Show()`` activates and can re-expose ``WS_EX_APPWINDOW``.
    Re-applies taskbar hide on every call (create-time hide alone is not enough).
    Falls back to ``window.show()`` when there is no native handle (tests).
    Always re-asserts topmost afterwards: show itself does not.
    """
    _hide_from_taskbar(window, on_log)
    try:
        hwnd = int(window.native.Handle.ToInt64())
        ctypes.windll.user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
    except Exception:
        try:
            window.show()
        except Exception as exc:
            if on_log:
                on_log("[Windows] show failed: %s" % exc)
            return
        # show() may have restored APPWINDOW — hide again.
        _hide_from_taskbar(window, on_log)
    _raise_above(window)


def _format_bytes(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return "%.0f %s" % (n, unit) if unit == "B" else "%.1f %s" % (n, unit)
        n /= 1024.0
    return "%.1f GB" % n


def _master_window(host):
    """The primary pywebview window — child windows must be born on its thread."""
    if host and getattr(host, "window", None):
        return host.window
    if webview.windows:
        return webview.windows[0]
    return None


def _run_on_gui(host, fn, wait=True):
    """Run ``fn`` on pywebview's WinForms thread (same as ``gui.py``'s ``_ui()``).

    ``create_window`` after ``webview.start()`` only registers a native HWND when
    called from that thread. Worker threads (Monitor, ``call_soon`` drain, hotkeys)
    otherwise get a Python ``Window`` handle that never appears in the shell.

    ``wait=False`` posts with ``BeginInvoke`` instead of ``Invoke``. Use it for
    anything that *creates* a window. pywebview's own winforms backend already
    marshals a secondary ``create_window`` to this same thread::

        _main_window_created.wait()
        i = list(BrowserView.instances.values())[0]
        i.Invoke(Func[Type](create))

    so a blocking ``Invoke`` from a worker nests one synchronous hop inside
    another and pins the GUI thread for the whole of WebView2's construction -
    measured at ~20s here, during which the app is frozen and PrintWindow on it
    hangs. Posting instead lets the delegate run as an ordinary queued message
    with the pump still turning. The caller gets no return value and no
    exception, which is fine for fire-and-forget window work and wrong for
    anything whose result is read back.
    """
    master = _master_window(host)
    if master is None:
        fn()
        return
    try:
        native = master.native
    except Exception:
        fn()
        return
    try:
        if native.InvokeRequired:
            from System import Func, Type
            if wait:
                native.Invoke(Func[Type](fn))
            else:
                native.BeginInvoke(Func[Type](fn))
        else:
            fn()
    except Exception as exc:
        host = host or type("_", (), {"_log": print})()
        log = getattr(host, "_log", None)
        if log:
            log("[Windows] GUI dispatch failed: %s" % exc)
        fn()


def _off_gui(fn):
    """Run ``fn`` anywhere EXCEPT pywebview's WinForms thread.

    The exact inverse of ``_run_on_gui``, and just as load-bearing. pywebview's
    ``evaluate_js`` is::

        self.webview.Invoke(... ExecuteScriptAsync(script).ContinueWith(
            callback, self.syncContextTaskScheduler))
        semaphore.acquire()

    The continuation is scheduled on the synchronisation context - the GUI
    thread - and then the *caller* blocks on the semaphore. Call it from the
    GUI thread and that thread waits forever on work only it can run. The
    window stops pumping, Windows substitutes a ``class='Ghost'`` stand-in, and
    any WebView2 created around then never initialises: its page never loads,
    so its script never executes.

    That is one deadlock behind two symptoms - the toast freezing the app on
    its first event, and the mini overlay coming up permanently blank.

    ``evaluate_js`` marshals to the GUI thread by itself, so a plain worker
    thread is not just safe here, it is the only correct caller.
    """
    threading.Thread(target=fn, daemon=True).start()


def _pid_alive(pid):
    """True if ``pid`` still exists."""
    try:
        return psutil.pid_exists(pid)
    except Exception:
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False


def _hwnd_alive(hwnd):
    try:
        import ctypes
        return bool(ctypes.windll.user32.IsWindow(int(hwnd)))
    except Exception:
        return False


def _iter_auxiliary_windows():
    """Yield ``(hwnd, title, pid)`` for every visible toast/overlay window."""
    try:
        import ctypes
        import ctypes.wintypes as wt

        user32 = ctypes.windll.user32
        out = []

        @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
        def cb(hwnd, _):
            if not user32.IsWindowVisible(hwnd):
                return True
            n = user32.GetWindowTextLengthW(hwnd)
            if n <= 0:
                return True
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, buf, n + 1)
            title = buf.value
            if title not in _AUXILIARY_TITLES:
                return True
            pid = wt.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            out.append((int(hwnd), title, int(pid.value)))
            return True

        user32.EnumWindows(cb, 0)
        return out
    except Exception:
        return []


def _close_foreign_window(hwnd, pid):
    """Ask a foreign toast/overlay HWND to go away."""
    try:
        import ctypes
        user32 = ctypes.windll.user32
        if not _pid_alive(pid):
            user32.DestroyWindow(hwnd)
            return True
        if user32.PostMessageW(hwnd, WM_CLOSE, 0, 0):
            return True
        user32.EndTask(hwnd, False, True)
        return True
    except Exception:
        return False


def reclaim_orphan_windows(keep_pid=None):
    """Close toast/overlay windows owned by a dead Nebula process.

    The single-instance mutex guarantees at most one live host, so any
    auxiliary window whose PID is not ``keep_pid`` is an orphan.
    """
    keep_pid = keep_pid if keep_pid is not None else os.getpid()
    closed = []
    for hwnd, title, pid in _iter_auxiliary_windows():
        if pid == keep_pid:
            continue
        if _close_foreign_window(hwnd, pid):
            closed.append((hwnd, title, pid))
    return closed


def _host_process_alive(host, pid):
    if not _pid_alive(pid):
        return False
    if host is None:
        return False
    if getattr(host, "_quitting", False):
        return False
    master = _master_window(host)
    if master is None:
        return True
    try:
        hwnd = int(master.native.Handle.ToInt64())
    except Exception:
        return True
    return _hwnd_alive(hwnd)


def _force_destroy_window(win):
    if win is None:
        return
    try:
        win.destroy()
    except Exception:
        pass


class _LivenessWatch:
    """Close auxiliary windows when the host process or main window is gone."""

    def __init__(self, windows):
        self._windows = windows
        self._pid = os.getpid()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="NebulaAuxLiveness",
                                         daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()

    def _loop(self):
        while not self._stop.wait(_LIVENESS_INTERVAL):
            host = self._windows._host
            if not _host_process_alive(host, self._pid):
                self._windows._teardown_without_host()
                return


def _force_destroy_controller(ctl):
    """Best-effort destroy that does not need a live host GUI thread."""
    if ctl is None:
        return
    gate = getattr(ctl, "_sleep_gate", None)
    if gate is not None:
        gate.cancel()
        ctl._renderer_asleep = False
    ctl._alive = getattr(ctl, "_alive", False)
    if hasattr(ctl, "_open"):
        ctl._open = False
    if hasattr(ctl, "_showing"):
        ctl._showing = False
    if getattr(ctl, "_ready", None):
        ctl._ready.clear()
    _force_destroy_window(getattr(ctl, "_window", None))
    ctl._window = None


def _humanise(event):
    """'rec_start' -> 'Rec start'. Never an invented sentence - the event name
    is the only thing actually known about an unmapped event."""
    text = str(event or "").replace("_", " ").replace("-", " ").strip()
    return text[:1].upper() + text[1:] if text else "Nebula"


def _toast_content(event, display_name, details):
    tint_name = {
        "start": "ember", "stop": "ember", "error": "ember",
        "pause": "accent", "resume": "accent", "prompt": "accent",
        "pick": "accent",
    }.get(event, "accent")
    role = {"start": "start", "stop": "square", "pause": "pause",
            "resume": "resume", "error": "disconnected",
            "prompt": "start", "pick": "start"}.get(event, "start")
    if role in dv.ICONS:
        glyph_key = dv.ICONS[role]
    else:
        glyph_key = role
    glyph = ICON_GLYPHS.get(glyph_key) or ICON_GLYPHS.get(role, "")
    # The five keys above are exactly what obsauto emits through on_notify, so
    # the fallback should never fire in practice. It exists because when it did
    # fire - a probe passing a session_log type like "rec_start" - the raw
    # identifier was rendered straight at the user. A future event name would do
    # the same silently. Humanise it instead: still honest about which event it
    # was, but readable.
    title = {
        "start": "Recording started",
        "stop": "Recording stopped",
        "pause": "Recording paused",
        "resume": "Recording resumed",
        "error": "Something went wrong",
        "prompt": "Record again?",
        "pick": "Which game?",
    }.get(event) or _humanise(event)
    if event == "pause" and isinstance(details, dict) and details.get("reason") == "session":
        title = "Stream ended — paused"
    if isinstance(details, dict) and details.get("title"):
        title = details["title"]
    parts = []
    if details:
        if isinstance(details, str):
            parts.append(details)
        else:
            duration = details.get("duration")
            if duration is not None:
                mm, ss = divmod(int(duration), 60)
                parts.append("%02d:%02d" % (mm, ss))
            size = details.get("size")
            if size is not None:
                parts.append(_format_bytes(size))
    # Dust motion matches Tk: event-flavoured style + fresh amplitude per show
    # so the same event never repeats the identical dance.
    style = dv.TOAST_DUST_STYLE.get(event, "drift")
    # Occasional spice (same hybrid feel as gui._toast_seed_dust).
    if random.random() < 0.08:
        style = random.choice(tuple(set(dv.TOAST_DUST_STYLE.values())))
    anchor = dv.TOAST_DUST_ANCHOR.get(style, "left")
    amp = random.uniform(0.65, 1.15)
    return {
        "tint": tint_name,
        "glyph": glyph,
        "title": title,
        "sub": display_name or "",
        "detail": " · ".join(parts),
        "event": event,
        "dust_style": style,
        "dust_anchor": anchor,
        "dust_amp": round(amp, 3),
    }


# --- toast ------------------------------------------------------------------

class ToastApi:
    """JS bridge for the toast window."""

    def __init__(self, controller):
        self._ctl = controller
        self._window = None

    def config(self):
        return {
            "w": TOAST_W,
            "h": TOAST_H,
            "prompt_w": TOAST_PROMPT_W,
            "prompt_h": TOAST_PROMPT_H,
            "life_ms": dv.TOAST_LIFE_MS,
            "prompt_life_ms": dv.TOAST_PROMPT_LIFE_MS,
            "drain_h": dv.TOAST_DRAIN_H,
            "margin": dv.TOAST_MARGIN,
            "in_ms": dv.TOAST_IN_MS,
            "in_rise": dv.TOAST_IN_RISE,
            "out_ms": dv.TOAST_OUT_MS,
            # Constellation homes from design_v3 — JS seeds motion per show.
            "dust": [list(spec) for spec in dv.TOAST_DUST],
        }

    def consume_pending(self):
        return self._ctl._take_pending()

    def ready(self):
        self._ctl._on_ready()

    def focus_main(self):
        self._ctl._focus_main()

    def on_expired(self):
        self._ctl._on_expired()

    def action(self, index):
        self._ctl._on_action(index)


class ToastController:
    """One toast for the process life — replace in place, never a stack."""

    TITLE = "Nebula Toast"
    # How long after ready/push we insist the DOM has visible painted copy.
    _PAINT_CHECK_MS = 700

    def __init__(self, host):
        self._host = host
        self._api = ToastApi(self)
        self._window = None
        self._ready = threading.Event()
        self._pending = None
        self._alive = False
        # Bumped on every replace. Expire must not tear down a newer show.
        self._generation = 0
        self._showing = False
        self._prompt = False
        # Chooser width while a game-pick toast owns the slot, else None.
        self._width = None
        # True while the game chooser is the toast on screen. The dial knob
        # walks its tiles for exactly that long.
        self._choosing = False
        # Click and knob fallback can both reach _on_action; one wins.
        self._action_lock = threading.Lock()
        self._action_callbacks = []
        self._on_timeout = None
        self._fading = False
        self._fade_gen = 0
        self._fade_timer = None
        self._top_timer = None
        # 0 = idle, 1 = HWND appear, -1 = HWND dismiss.
        self._fade_dir = 0
        # True after create/hide — next paint soft-fades the HWND in.
        self._needs_appear = True
        self._renderer_asleep = False
        self._page_needs_wake = False
        self._sleep_gate = SleepGate()

    def _set_renderer_sleep(self, asleep):
        """Pause toast motion while the warm slot is hidden.

        The HWND is already hide()'d. TrySuspend is not used here: a script
        against a suspended renderer never returns, and the next toast stays
        at opacity 0.
        """
        if not self._window or asleep == self._renderer_asleep:
            return
        gate = self._sleep_gate
        if asleep:
            # Stamped, so the page drops it if a newer toast got there first.
            script = ("(!window.toastSleepOk||window.toastSleepOk(%d))"
                      "&&setAsleep(true)" % self._generation)
        else:
            script = "setAsleep(false)"
        gate.set(
            self._window, asleep,
            script=script,
            log=self._log, prefix="[Toast]",
            off_gui=_off_gui,
            run_on_gui=lambda fn: _run_on_gui(self._host, fn),
            power=False)
        self._renderer_asleep = gate.asleep

    def _wake_for_show(self):
        """A show owns the HWND. Cancel sleep and resume if it was suspended."""
        if self._renderer_asleep or self._sleep_gate.asleep:
            # Cancelling the gate clears the flag; the page still has to hear it.
            self._page_needs_wake = True
        self._sleep_gate.cancel()
        self._renderer_asleep = False
        if self._window:
            apply_webview_power(
                self._window, False, log=self._log, prefix="[Toast]")

    def _arm_fail_visible(self, gen):
        """If the fade never leaves opacity 0, put the window up anyway."""
        def check():
            time.sleep(0.9)
            if gen != self._generation or not self._showing:
                return

            def force():
                if gen != self._generation or not self._showing or not self._window:
                    return
                try:
                    opacity = float(self._window.native.Opacity)
                except Exception:
                    opacity = 0.0
                if opacity >= 0.2:
                    return
                self._log("[Toast] still invisible — forcing the window up")
                self._wake_for_show()
                _show_noactivate(self._window, self._log)
                self._set_form_opacity(1.0)
                self._fade_dir = 0

            _run_on_gui(self._host, force, wait=False)

        threading.Thread(target=check, name="ToastFailVisible", daemon=True).start()

    def suspend_if_hidden(self):
        # The watch thread and the toast's own reveal both used to
        # check-then-set _renderer_asleep. Posting onto the GUI thread
        # serialises them with _replace_gui.
        _run_on_gui(self._host, self._suspend_if_hidden_gui, wait=False)

    def _suspend_if_hidden_gui(self):
        if self._showing or self._fade_dir == 1:
            return
        self._set_renderer_sleep(True)

    def replace(self, event, display_name, details=None, actions=None,
                on_timeout=None, choices=None):
        try:
            content = _toast_content(event, display_name, details)
        except Exception as exc:
            self._log("[Toast] content failed: %s" % exc)
            return
        action_list = list(actions or [])
        # JS only needs labels; callbacks stay in Python.
        content["actions"] = [label for label, _cb in action_list]
        content["prompt"] = bool(action_list) or event == "prompt"
        if choices:
            # Game chooser: one tile per action, with icon and best flag.
            picks = list(choices)[:len(action_list) or None]
            content["choices"] = [
                {"label": str(c.get("label") or ""),
                 "icon": str(c.get("icon") or ""),
                 "best": bool(c.get("best"))}
                for c in picks
            ]
            content["w"] = dv.toast_pick_width(len(picks))
            content["life_ms"] = dv.TOAST_PICK_LIFE_MS
            # The pick turns the line into "Recording started · game".
            try:
                content["pick_glyph"] = _toast_content("start", "")["glyph"]
            except Exception:
                content["pick_glyph"] = ""
        callbacks = [cb for _label, cb in action_list]
        timeout_cb = on_timeout
        # Posted, not blocking. The first toast of a session is the one that
        # builds the window, and doing that inside a synchronous Invoke pins
        # the GUI thread for the whole of WebView2's construction - the app
        # goes "not responding" until it finishes. Every later toast only
        # mutates the existing window and would be fine either way, but the
        # first one is exactly the case being reported. See _run_on_gui.
        # Callbacks are applied in _replace_gui, with the generation bump.
        # Setting them here let a fade that was already in its last tick
        # clear the new prompt's buttons before the replace landed.
        _run_on_gui(self._host, lambda: self._replace_gui(
            content, callbacks, timeout_cb), wait=False)

    def _replace_gui(self, content, callbacks=None, timeout_cb=None):
        self._generation += 1
        self._stop_fade_timer()
        self._action_callbacks = list(callbacks or [])
        self._on_timeout = timeout_cb
        self._showing = True
        self._fading = False
        self._fade_dir = 0
        self._wake_for_show()
        self._arm_fail_visible(self._generation)
        # Track prompt before create/ready — JS may consume_pending and skip
        # _push, which used to leave the HWND at status 60px (buttons clipped).
        self._prompt = bool(content.get("prompt") or content.get("actions"))
        self._width = content.get("w") if self._prompt else None
        content["gen"] = self._generation
        self._note_choosing(content.get("choices"))
        if self._window is not None and not _form_alive(self._window):
            self._log("[Toast] window was disposed — building a new one")
            self._window = None
            self._ready.clear()
            self._alive = False
        if self._window is None:
            self._pending = content
            self._create()
            # Create must stay hidden=False (Invoke deadlock — see overlay
            # note). Hold the HWND at 0 until content + appear fade.
            self._needs_appear = True
            self._set_form_opacity(0.0)
        elif self._ready.is_set():
            # Push consumes content now — leave _pending clear so a concurrent
            # expire does not think a newer show is still waiting and no-op.
            self._pending = None
            self._push(content)
        else:
            # First boot still loading — JS consume_pending / ready will paint.
            self._pending = content
            self._needs_appear = True
            self._set_form_opacity(0.0)
        self._arm_topmost()
        self._tell_dial()

    def _tell_dial(self):
        """Ask the dial to clear this corner while the toast owns it."""
        windows = getattr(self._host, "_windows", None)
        dial = getattr(windows, "dial", None) if windows is not None else None
        if dial is None:
            return
        if self._showing and _form_alive(self._window):
            _w, height = self._dims(self._prompt)
            dial.note_toast(height + dv.TOAST_MARGIN)
        else:
            dial.note_toast(0)

    def _arm_topmost(self):
        """Keep the toast above whatever else is on screen, until it hides.

        One raise at show is not enough: a game or overlay can take the
        topmost band afterwards. The timer only runs while ``_showing``.
        """
        if not self._window or not self._showing:
            return
        _ensure_ontop_hook(self._host)
        if not _raise_visible_aux(self._host):
            _raise_above(self._window)
        timer = self._top_timer
        if timer is None:
            try:
                from System.Windows.Forms import Timer
            except Exception:
                return
            timer = Timer()
            timer.Interval = _TOAST_TOP_MS

            def on_tick(_sender, _args):
                if not self._showing or not self._window:
                    try:
                        _sender.Enabled = False
                    except Exception:
                        pass
                    return
                if not _raise_visible_aux(self._host):
                    _raise_above(self._window)

            timer.Tick += on_tick
            self._top_timer = timer
        try:
            timer.Start()
        except Exception:
            pass

    def _stop_topmost(self):
        timer = self._top_timer
        if timer is None:
            return
        try:
            timer.Stop()
        except Exception:
            pass

    def _take_pending(self):
        out = self._pending
        self._pending = None
        return out

    def _create(self):
        # Approximate only - correct on a single-DPI desktop, and superseded by
        # _reposition()'s physical placement on the first push either way.
        # create_window has no physical-pixel option, so this is as good as the
        # starting point gets. Start at status size; _push resizes for prompts.
        left, top, right, bottom, monitor = _toast_workarea()
        x, y = _toast_place(right, bottom, monitor, prompt=False)

        # Kill foreign toast HWNDs left by a crashed --toast-demo before we
        # mint ours — otherwise the user stares at a blank zombie forever.
        try:
            closed = reclaim_orphan_windows()
            if closed:
                self._log("[Toast] reclaimed %d orphan window(s)" % len(closed))
        except Exception as exc:
            self._log("[Toast] reclaim failed: %s" % exc)

        win = webview.create_window(
            self.TITLE,
            TOAST_HTML,
            js_api=self._api,
            width=TOAST_W,
            height=TOAST_H,
            # pywebview defaults min_size=(200, 100) and the winforms backend
            # applies it as MinimumSize, so an 88px-tall toast was silently
            # clamped to 100 - an opaque always-on-top dead band below the
            # card, on a frameless window with no way to see where it ends.
            # Floor at status size; prompt grows via resize() on push.
            min_size=(TOAST_W, TOAST_H),
            x=x,
            y=y,
            frameless=True,
            easy_drag=False,
            on_top=True,
            hidden=False,
            resizable=False,
            # No OS shadow. It is a square plate, and it shows past the
            # capsule curve. The region in _clip_capsule is the edge.
            shadow=False,
            focus=False,
            background_color=dv.GROUND_DEEP,
        )
        if win is None:
            self._log("[Toast] create_window returned None")
            return
        self._window = win
        self._api._window = win
        self._alive = True
        # Handle exists once create_window returns (opacity path reads it).
        # Hide from the taskbar immediately — do not wait for ready()/show().
        _hide_from_taskbar(win, self._log)

    def _on_ready(self):
        self._ready.set()
        # Clear the host border, then clip the HWND to a true capsule.
        # Without the region the rectangular window shows around the pill.
        _make_transparent(self._window, self._host)
        _clip_capsule(self._window, self._host)
        # Re-apply: create-time styles can be overwritten before the page loads.
        _hide_from_taskbar(self._window, self._log)
        # Place it here, unconditionally. _reposition() otherwise only runs
        # from _push(), and on the *first* toast _push never runs: toast.js
        # pulls the content itself via consume_pending() before calling
        # ready(), so _pending is already None by the time we get here. That
        # left the first toast - the only one most sessions ever show - sitting
        # wherever pywebview's create-time x/y put it, which on a mixed-DPI
        # desktop is off-screen entirely.
        self._reposition()
        if self._pending:
            self._push(self._pending)
            self._pending = None
        elif self._showing and self._needs_appear:
            # JS already painted via consume_pending — still need prompt size
            # (create starts at status 384×60; actions live below that fold).
            self._resize_for_mode(self._prompt)
            self._reposition()
            _show_noactivate(self._window, self._log)
            self._needs_appear = False
            self._set_renderer_sleep(False)
            self._start_appear()
        self._schedule_paint_check(self._generation)

    def _push(self, content):
        if not self._window or not self._alive:
            return
        gen = self._generation
        prompt = bool(content.get("prompt") or content.get("actions"))
        self._prompt = prompt
        appear = bool(self._needs_appear)

        def reveal():
            if gen != self._generation or not self._showing:
                return
            # Show before the script. evaluate_js on a suspended renderer
            # never returns, and waiting for it left the capsule at opacity 0.
            self._wake_for_show()
            self._resize_for_mode(prompt)
            self._reposition()
            _show_noactivate(self._window, self._log)
            self._needs_appear = False
            if appear:
                self._set_form_opacity(0.0)
                self._start_appear()
            else:
                self._set_form_opacity(1.0)
            _clip_capsule(self._window, self._host)

        _run_on_gui(self._host, reveal, wait=False)

        def run():
            try:
                if gen != self._generation or not self._showing:
                    return
                if self._renderer_asleep:
                    self._set_renderer_sleep(False)
                if self._page_needs_wake:
                    self._page_needs_wake = False
                    self._window.evaluate_js("setAsleep(false)")
                payload = json.dumps(content, ensure_ascii=False)
                self._window.evaluate_js("window.toastReplace(%s)" % payload)
                self._schedule_paint_check(gen)
            except Exception as exc:
                self._log("[Toast] push failed: %s" % exc)

        # Every caller of this reaches it on the GUI thread (_replace_gui via
        # _run_on_gui, _on_ready via the bridge), and evaluate_js deadlocks
        # there. See _off_gui.
        _off_gui(run)

    def _dims(self, prompt):
        """(w, h) of the HWND: status, prompt, or the wider game chooser."""
        if prompt:
            return (self._width or TOAST_PROMPT_W), TOAST_PROMPT_H
        return TOAST_W, TOAST_H

    def _resize_for_mode(self, prompt):
        """Grow/shrink the warm toast HWND between status and prompt sizes."""
        if not self._window:
            return
        w, h = self._dims(prompt)
        try:
            if hasattr(self._window, "resize"):
                self._window.resize(w, h)
            else:
                self._window.width = w
                self._window.height = h
        except Exception as exc:
            self._log("[Toast] resize failed: %s" % exc)
        _clip_capsule(self._window, self._host)

    def _schedule_paint_check(self, generation):
        """Fail-visible: if the DOM never painted copy, force a rescue paint."""
        delay = self._PAINT_CHECK_MS / 1000.0

        def check():
            time.sleep(delay)
            if generation != self._generation or not self._showing:
                return
            win = self._window
            if not win or not self._alive or not self._ready.is_set():
                return

            def probe():
                try:
                    raw = win.evaluate_js(
                        "(function(){var t=document.getElementById('toast');"
                        "var cs=t?getComputedStyle(t):null;"
                        "var title=(document.getElementById('title')||{}).textContent||'';"
                        "return JSON.stringify({"
                        "ok:!!(t&&cs&&parseFloat(cs.opacity)>0.2&&title.trim().length>0),"
                        "opacity:cs?cs.opacity:'',"
                        "title:title,"
                        "classes:t?t.className:''});})()"
                    )
                    data = json.loads(raw) if isinstance(raw, str) else (raw or {})
                except Exception as exc:
                    self._log("[Toast] paint check failed: %s" % exc)
                    return
                if data.get("ok"):
                    return
                self._log(
                    "[Toast] blank surface detected (opacity=%s title=%r) — forcing visible"
                    % (data.get("opacity"), data.get("title"))
                )
                try:
                    win.evaluate_js(
                        "if(window.toastForceVisible) window.toastForceVisible();"
                    )
                except Exception as exc:
                    self._log("[Toast] force-visible failed: %s" % exc)
                    return
                _run_on_gui(
                    self._host,
                    lambda: _show_noactivate(win, self._log),
                )

            _off_gui(probe)

        threading.Thread(target=check, name="ToastPaintCheck", daemon=True).start()

    def _reposition(self):
        if not self._window:
            return
        # Physical pixels on the primary, through a per-monitor-aware thread.
        # move() goes through GetDpiForWindow and has put the toast off the
        # bottom of a mixed-DPI desktop. The primary is the one target that
        # measured exact; never aim at the cursor's monitor here.
        w, h = self._dims(self._prompt)
        x, y = _corner_physical(w, h, 0)
        _place_physical(self._window, x, y, self._host)

        def verify():
            if not _window_on_virtual_screen(self._window):
                self._log("[Toast] off-screen at (%d, %d) — clamping to the "
                          "primary work area" % (x, y))
                cx, cy = _clamp_to_primary(x, y, w, h)
                _place_physical(self._window, cx, cy, self._host)

        _run_on_gui(self._host, verify)
        # Z-order is _raise_above, not Form.TopMost. The property activates.

    def _focus_main(self):
        host = self._host
        if host and hasattr(host, "show"):
            host.call_soon(host.show)

    def _on_action(self, index, gen=None):
        try:
            i = int(index)
        except (TypeError, ValueError):
            return
        with self._action_lock:
            # Read before anything is queued: the settle below must belong
            # to this toast, not one that replaced it meanwhile.
            current = self._generation
            if gen is not None and gen != current:
                return
            cbs = list(self._action_callbacks or [])
            if i < 0 or i >= len(cbs):
                return
            callback = cbs[i]
            # Clear timeout so a late expire doesn't also dismiss after Accept.
            self._on_timeout = None
            self._action_callbacks = []
        picked = self._choosing
        self._note_choosing(None)
        if callback:
            try:
                self._host.call_soon(callback) if hasattr(self._host, "call_soon") else callback()
            except Exception as exc:
                self._log("[Toast] Action failed: %s" % exc)
        # Hide after the action — Accept/Dismiss both consume the slot.
        if not picked:
            self._start_dismiss()
            return
        # The chooser plays its pick (tile pulse, the rest fold away, the
        # status line) before the capsule fades. A newer toast wins.
        def settle():
            if current == self._generation and self._showing:
                self._start_dismiss()

        timer = threading.Timer(dv.TOAST_PICK_SETTLE_MS / 1000.0, settle)
        timer.daemon = True
        timer.start()

    def _note_choosing(self, choices):
        """Hand the dial knob to the chooser, or give it back."""
        was = self._choosing
        self._choosing = bool(choices)
        try:
            if self._choosing:
                best = next((i for i, c in enumerate(choices)
                             if isinstance(c, dict) and c.get("best")), 0)
                hook = getattr(self._host, "dial_choice_open", None)
                if hook:
                    hook(len(choices), best)
            elif was:
                hook = getattr(self._host, "dial_choice_closed", None)
                if hook:
                    hook()
        except Exception as exc:
            self._log("[Toast] dial hand-off failed: %s" % exc)

    def choice(self, verb, index=None):
        """Dial input for the chooser: focus a tile, pick it, or leave.

        Pick goes through the page so the knob gets the same animation as a
        click; the page then calls ``action`` like a click does.
        """
        if not self._choosing:
            return
        try:
            i = int(index or 0)
        except (TypeError, ValueError):
            i = 0
        # The knob already let go of the chooser on a pick or leave, so the
        # press must land: without the page, do it without the animation.
        gen = self._generation

        def fallback():
            if verb == "pick":
                self._on_action(i, gen)
            elif verb == "leave" and gen == self._generation:
                self._on_expired()

        if not self._window or not self._alive or not self._ready.is_set():
            fallback()
            return
        # The page refuses a call stamped for an older chooser ("stale") and
        # says "none" when it has no chooser painted yet.
        scripts = {
            "focus": "window.toastChoiceFocus(%d, %d)" % (i, gen),
            "pick": "window.toastChoicePick(%d, %d)" % (i, gen),
            "leave": "window.toastChoiceLeave(%d)" % gen,
        }
        script = scripts.get(verb)
        if not script:
            return
        window = self._window

        def run():
            try:
                result = window.evaluate_js(script)
            except Exception as exc:
                self._log("[Toast] chooser %s failed: %s" % (verb, exc))
                result = "none"
            if result == "none":
                fallback()

        # evaluate_js deadlocks on the GUI thread. See _off_gui.
        _off_gui(run)

    def _stop_fade_timer(self, dispose=True):
        timer = self._fade_timer
        self._fade_timer = None
        if timer is not None:
            try:
                timer.Stop()
            except Exception:
                pass
            # Disposing from inside Tick throws and skips the hide.
            if dispose:
                try:
                    timer.Dispose()
                except Exception:
                    pass
        try:
            ctypes.windll.winmm.timeEndPeriod(1)
        except Exception:
            pass

    def _run_fade(self, direction, duration_ms, on_done):
        """Fade the HWND on the window thread.

        A cross-thread timer only landed about a dozen frames, so the fade
        stepped. This clock runs on the WinForms thread at 8ms, against a
        1ms timer period, and the opacity follows elapsed time.
        """
        if not self._window:
            return
        gen = self._generation
        self._fade_dir = direction
        self._fade_gen = gen
        duration_ms = max(1, int(duration_ms))

        def start():
            self._stop_fade_timer()
            if gen != self._generation or not self._window:
                self._fade_dir = 0
                return
            try:
                from System.Windows.Forms import Timer
            except ImportError:
                # No WinForms clock: land on the end state, or a dismiss
                # never reaches its hide and the toast sticks.
                self._set_form_opacity(1.0 if direction == 1 else 0.0)
                if direction == 1:
                    self._fade_dir = 0
                if on_done:
                    on_done()
                return
            try:
                ctypes.windll.winmm.timeBeginPeriod(1)
            except Exception:
                pass
            started = time.perf_counter()
            timer = Timer()
            timer.Interval = 8
            self._fade_timer = timer

            def on_tick(_sender, _args):
                if gen != self._generation or self._fade_dir != direction:
                    self._stop_fade_timer(dispose=False)
                    if gen != self._generation:
                        self._fading = False
                        self._fade_dir = 0
                        self._set_form_opacity(1.0)
                    return
                if not self._window:
                    self._stop_fade_timer(dispose=False)
                    self._fading = False
                    self._fade_dir = 0
                    return
                elapsed = (time.perf_counter() - started) * 1000.0
                t = min(1.0, elapsed / float(duration_ms))
                eased = t * t * (3.0 - 2.0 * t)
                value = eased if direction == 1 else (1.0 - eased)
                self._set_form_opacity(value)
                if t < 1.0:
                    return
                self._stop_fade_timer(dispose=False)
                self._set_form_opacity(1.0 if direction == 1 else 0.0)
                if direction == 1:
                    self._fade_dir = 0
                if on_done:
                    on_done()

            timer.Tick += on_tick
            on_tick(None, None)
            if self._fade_timer is timer:
                timer.Start()

        _run_on_gui(self._host, start)

    def _start_appear(self):
        """Fade the whole capsule in. The page stays opaque while this runs."""
        if not self._showing or not self._window:
            return
        if self._fade_dir == 1 and self._fade_gen == self._generation:
            return
        self._run_fade(1, dv.TOAST_IN_MS, None)
        # Claim the corner once the fade has actually started. A warm slot
        # still at opacity 0 must not keep the dial raised.
        self._tell_dial()

    def _set_form_opacity(self, value):
        """WinForms Form.Opacity — fades the whole HWND (fill + DWM round)."""
        win = self._window
        if not win:
            return
        try:
            form = getattr(win, "native", None)
            if form is not None and hasattr(form, "Opacity"):
                form.Opacity = float(max(0.0, min(1.0, value)))
        except Exception:
            pass

    def _start_dismiss(self):
        """Aesthetic exit: soft HWND opacity fade, then hide.

        CSS must not fade the page to transparent — the WebView fill is
        GROUND_DEEP and reads as a solid black bar. Form.Opacity composites
        the whole rounded popup (including OS shadow) as one surface.
        """
        if not self._showing:
            return
        if self._fade_dir == -1 and self._fade_gen == self._generation:
            return
        self._fading = True

        def finished():
            # fade_dir is still -1, so this hides instead of starting again.
            self._on_expired()

        self._run_fade(-1, dv.TOAST_OUT_MS, finished)

    def _on_expired(self):
        # First call fades the HWND. The fade's last tick calls this again
        # and hides. Fading the page instead leaves a black capsule behind.
        if self._showing and self._fade_dir != -1:
            self._start_dismiss()
            return
        # A newer replace must win — hiding mid-replace left a blank HWND
        # zombie (opacity 0, no tick chain) that --toast-demo kept on screen.
        self._expire_if_current(self._generation)

    def _expire_if_current(self, gen):
        def expire():
            if gen != self._generation:
                return
            # Only the generation that started this fade may clear the
            # buttons. Doing it before the check wiped a prompt that had
            # already replaced this toast.
            timeout_cb = self._on_timeout
            self._on_timeout = None
            self._action_callbacks = []
            self._note_choosing(None)
            self._showing = False
            self._fading = False
            self._fade_dir = 0
            self._stop_fade_timer()
            self._stop_topmost()
            self._tell_dial()
            self._needs_appear = True
            if timeout_cb:
                try:
                    timeout_cb()
                except Exception as exc:
                    self._log("[Toast] Timeout action failed: %s" % exc)
            # Hide, do not destroy. Recreating WebView2 is what produced the
            # blank "Nebula Toast" chrome; one warm slot is the frame-2i rule.
            if self._window:
                try:
                    self._window.hide()
                except Exception:
                    pass
                # Next show fades in from 0 — leave the form dark while hidden.
                self._set_form_opacity(0.0)
                self._set_renderer_sleep(True)
            # Shrink back to status size so the next non-prompt event isn't
            # sitting in a tall empty HWND.
            self._prompt = False
            self._width = None
            try:
                self._resize_for_mode(False)
            except Exception:
                pass

        _run_on_gui(self._host, expire)

    def destroy(self):
        def teardown():
            self._alive = False
            self._showing = False
            self._ready.clear()
            self._stop_fade_timer()
            self._stop_topmost()
            timer = self._top_timer
            self._top_timer = None
            if timer is not None:
                try:
                    timer.Dispose()
                except Exception:
                    pass
            if self._window:
                try:
                    self._window.destroy()
                except Exception:
                    pass
            self._window = None
            self._sleep_gate.cancel()
            self._renderer_asleep = False

        _run_on_gui(self._host, teardown)

    def _log(self, msg):
        host = self._host
        if host and hasattr(host, "_log"):
            host._log(msg)


# --- overlay ------------------------------------------------------------------

class OverlayApi:
    """JS bridge for the mini overlay."""

    def __init__(self, controller):
        self._ctl = controller
        self._window = None

    def config(self):
        return {
            "w": dv.MINI_W,
            "h": dv.MINI_H,
            "fade_after_ms": dv.MINI_FADE_AFTER_MS,
            "faded_opacity": dv.MINI_FADED_OPACITY,
            "snap_px": dv.MINI_SNAP_PX,
            "glyphs": {
                "record": ICON_GLYPHS["record"],
                "pause": ICON_GLYPHS["pause"],
                "resume": ICON_GLYPHS["play"],
                "square": ICON_GLYPHS["square"],
                "mark_clip": ICON_GLYPHS["scissors"],
                "collapse_mini": ICON_GLYPHS["arrows-in-simple"],
            },
        }

    def consume_snapshot(self):
        return self._ctl._take_snapshot()

    def ready(self):
        self._ctl._on_ready()

    def drag_by(self, dx, dy):
        self._ctl._drag_by(dx, dy)

    def drag_end(self):
        self._ctl._snap()

    def action(self, name):
        self._ctl._action(name)


class OverlayController:
    """296×54 always-on-top overlay — never while idle."""

    TITLE = "Nebula Overlay"

    def __init__(self, host, config):
        self._host = host
        self._config = config
        self._api = OverlayApi(self)
        self._window = None
        self._ready = threading.Event()
        self._snapshot = None
        self._open = False
        self._renderer_asleep = False

    def _set_renderer_sleep(self, asleep):
        if not self._window or asleep == self._renderer_asleep:
            return
        apply_webview_power(
            self._window, asleep, log=self._log, prefix="[Overlay]")
        self._renderer_asleep = asleep

    def suspend_if_hidden(self):
        if not self._open:
            self._set_renderer_sleep(True)

    def _state_allows(self):
        host = self._host
        if not host:
            return False
        state = host.hero_state() if hasattr(host, "hero_state") else "idle"
        return state in ("recording", "paused")

    def _readout(self):
        host = self._host
        if not host:
            return {"elapsed": "", "game": "", "paused": False}
        state = host.hero_state() if hasattr(host, "hero_state") else "idle"
        readouts = host.hero_readouts() if hasattr(host, "hero_readouts") else {}
        game = getattr(host, "_current_game", None) or getattr(host, "_tray_game", None)
        return {
            "elapsed": readouts.get("elapsed") or "",
            "game": game or "",
            "paused": state == "paused",
        }

    def show(self):
        # Retired. The bar read as a second toast and is not wanted.
        return

    def _show_gui(self):
        if self._window is None:
            self._create()
        self._snapshot = self._readout()
        if self._ready.is_set():
            self._push(self._snapshot)
        try:
            self._set_renderer_sleep(False)
            _show_noactivate(self._window, self._log)
            self._window.on_top = True
        except Exception:
            pass
        self._open = True
        # host.hide() -> host._sleep(False) -> evaluate_js on the MAIN window,
        # and we are on the GUI thread here. Calling it inline deadlocks that
        # thread, which is what left the just-created overlay a Ghost window
        # with a page that never loaded. See _off_gui.
        if self._host and hasattr(self._host, "hide"):
            _off_gui(self._host.hide)

    def hide(self, restore=False):
        _run_on_gui(self._host, lambda: self._hide_gui(restore))

    def _hide_gui(self, restore=False):
        self._open = False
        if self._window:
            try:
                self._window.hide()
            except Exception:
                pass
            self._set_renderer_sleep(True)
        # host.show() → _sleep(True) → evaluate_js on the MAIN window. We are
        # on the GUI thread here (hide() uses _run_on_gui), so calling show()
        # inline deadlocks the pump — Windows marks Nebula Not Responding and
        # the overlay/toast stick on screen. Same trap as _show_gui → hide.
        if restore and self._host and hasattr(self._host, "show"):
            _off_gui(self._host.show)

    def sync(self):
        """Mirror host poll onto the overlay; close when recording ends."""
        _run_on_gui(self._host, self._sync_gui)

    def _sync_gui(self):
        if not self._open and self._window is None:
            return
        if not self._state_allows():
            self._hide_gui(restore=False)
            if self._window:
                try:
                    self._window.destroy()
                except Exception:
                    pass
            self._window = None
            self._renderer_asleep = False
            self._ready.clear()
            return
        if not self._open:
            return
        data = self._readout()
        if not data["elapsed"]:
            return
        self._push(data)

    def _take_snapshot(self):
        out = self._snapshot
        self._snapshot = None
        return out

    def _create(self):
        sw, sh = dv.MINI_W, dv.MINI_H
        x, y = self._saved_position(sw, sh)
        win = webview.create_window(
            self.TITLE,
            OVERLAY_HTML,
            js_api=self._api,
            width=sw,
            height=sh,
            # As the toast: without this, pywebview's min_size=(200, 100)
            # clamps the 54px overlay to 100, so nearly half the window was an
            # opaque always-on-top band hanging below the visible card.
            min_size=(sw, sh),
            x=x,
            y=y,
            frameless=True,
            easy_drag=False,
            on_top=True,
            # NOT hidden=True. _create() runs inside _run_on_gui's *synchronous*
            # native.Invoke, i.e. on the WinForms thread. create_window(hidden)
            # then waits on a window event that only that same thread can
            # deliver, so it deadlocks: the Invoke never returns, _show_gui
            # never runs, and the overlay never appears - silently, because
            # nothing throws. The toast never hit this because it creates
            # visible. _create() is only ever called when we are about to show
            # the overlay anyway, so there is nothing to hide it from.
            resizable=False,
            # As the toast: shadow=True extends the frame, which is what lets
            # DWM round the window. See _make_transparent.
            shadow=True,
            focus=False,
            background_color=dv.GROUND_DEEP,
        )
        if win is None:
            self._log("[Overlay] create_window returned None")
            return
        self._window = win
        self._api._window = win
        # Immediate + delayed: handle may exist now; a late Show can restore
        # APPWINDOW, so re-apply after the form settles.
        _hide_from_taskbar(win, self._log)
        threading.Timer(0.5, self._apply_taskbar_hide).start()

    def _apply_taskbar_hide(self):
        if not self._window:
            return
        # Fired from a threading.Timer, i.e. not the GUI thread, and
        # _hide_from_taskbar reads a WinForms property. Marshal it. Safe to
        # block here: no window creation and no evaluate_js on this path.
        _run_on_gui(self._host,
                    lambda: _hide_from_taskbar(self._window, self._log))

    def _saved_position(self, sw, sh):
        left, top, right, bottom, monitor = _toast_workarea()
        scale = _monitor_scale(monitor)
        key, _rect = _monitor_key((left + right) / 2, (top + bottom) / 2)
        saved = (self._config.get("mini_overlay_positions") or {}).get(key)
        if saved and len(saved) == 2:
            x, y = int(saved[0]), int(saved[1])
            x = max(left, min(x, right - int(sw * scale)))
            y = max(top, min(y, bottom - int(sh * scale)))
            return x / scale, y / scale
        # Default clear of the toast's slot. Both windows are bottom-right,
        # always-on-top, and the toast arrives unannounced - sharing the corner
        # means the first rec_start covers the overlay with a toast. Stack the
        # overlay directly above the toast band instead. Only the *default*
        # moves; a dragged position is whatever the user chose.
        margin = dv.TOAST_MARGIN
        x = (right / scale) - sw - margin
        y = (bottom / scale) - sh - margin - TOAST_H - margin
        return x, y

    def _drag_by(self, dx, dy):
        if not self._window:
            return
        try:
            self._window.move(self._window.x + int(dx), self._window.y + int(dy))
        except Exception:
            pass

    def _snap(self):
        if not self._window:
            return
        sw, sh = dv.MINI_W, dv.MINI_H
        x, y = self._window.x, self._window.y
        key, (left, top, right, bottom) = _monitor_key(x + sw / 2, y + sh / 2)
        snap = dv.MINI_SNAP_PX
        if abs(x - left) <= snap:
            x = left
        elif abs((x + sw) - right) <= snap:
            x = right - sw
        if abs(y - top) <= snap:
            y = top
        elif abs((y + sh) - bottom) <= snap:
            y = bottom - sh
        try:
            self._window.move(x, y)
        except Exception:
            pass
        positions = dict(self._config.get("mini_overlay_positions") or {})
        positions[key] = [x, y]
        self._config["mini_overlay_positions"] = positions
        save_config(self._config)

    def _action(self, name):
        host = self._host
        if not host:
            return
        if name == "collapse":
            self.hide(restore=True)
            def teardown():
                if self._window:
                    try:
                        self._window.destroy()
                    except Exception:
                        pass
                self._window = None
                self._ready.clear()
            _run_on_gui(self._host, teardown)
            return
        if name == "pause":
            host.call_soon(host._toggle_pause)
        elif name == "stop":
            host.call_soon(host._toggle_record)
        elif name == "mark":
            host.call_soon(lambda: self._mark_clip())

    def _mark_clip(self):
        host = self._host
        if not host or not getattr(host, "_is_recording", False):
            return
        try:
            from obsauto import session_log
            game = getattr(host, "_current_game", None) or getattr(host, "_tray_game", None)
            session_log.append({"type": "mark", "game": game or ""})
            host._log("[Manual] Mark recorded.")
        except Exception as exc:
            host._log("[Manual] Mark failed: %s" % exc)

    def _on_ready(self):
        self._ready.set()
        _make_transparent(self._window, self._host)
        if self._snapshot:
            self._push(self._snapshot)
        # _show_gui's show() runs in the same breath as _create(), which can be
        # before the native window is realised; that show is lost inside an
        # `except: pass`. Showing again here - after the page has handshaked -
        # is the reliable point, and matches how the toast has always done it.
        if self._open and self._window:
            try:
                _show_noactivate(self._window, self._log)
                self._window.on_top = True
            except Exception as exc:
                self._log("[Overlay] show on ready failed: %s" % exc)

    def _push(self, data):
        if not self._window:
            return

        def run():
            try:
                payload = json.dumps(data, ensure_ascii=False)
                self._window.evaluate_js("window.overlayUpdate(%s)" % payload)
            except Exception as exc:
                self._log("[Overlay] push failed: %s" % exc)

        # _show_gui and _sync_gui both reach here on the GUI thread, where
        # evaluate_js deadlocks. See _off_gui.
        _off_gui(run)

    def destroy(self):
        def teardown():
            self._open = False
            if self._window:
                try:
                    self._window.destroy()
                except Exception:
                    pass
            self._window = None
            self._renderer_asleep = False

        _run_on_gui(self._host, teardown)

    def _log(self, msg):
        host = self._host
        if host and hasattr(host, "_log"):
            host._log(msg)


# --- dial menu --------------------------------------------------------------

class DialApi:
    """JS bridge for the dial window. The Window stays on ``_window``."""

    def __init__(self, controller):
        self._ctl = controller
        self._window = None

    def ready(self):
        # The page calls this off the WinForms thread. Pose timers only tick
        # there, and window.show() from anywhere else takes focus.
        _run_on_gui(self._ctl._host, self._ctl._on_ready, wait=False)

    def point(self, index):
        """Pointer entered a row. The host queue owns the knob lock."""
        host = self._ctl._host
        if host is None or not hasattr(host, "dial_point"):
            return
        host.call_soon(lambda i=index: host.dial_point(i))

    def choose(self, index):
        """A row was clicked. Same result as numpad 6 on that row."""
        host = self._ctl._host
        if host is None or not hasattr(host, "dial_choose"):
            return
        host.call_soon(lambda i=index: host.dial_choose(i))


class DialController:
    """One menu for the process. Opens in place, never a stack.

    The panel's rise and leave are Form.Opacity plus a no-activate move.
    CSS transform inside a 160px HWND would clip them. A toast in the same
    corner lifts that rest point and eases it back when the toast hides.
    Rows, the pill and the background stay in the page.
    """

    TITLE = "Nebula Dial"

    def __init__(self, host):
        self._host = host
        self._api = DialApi(self)
        self._window = None
        self._ready = threading.Event()
        self._pending = None
        self._alive = False
        self._generation = 0
        self._showing = False
        self._rest = None
        self._opacity = 0.0
        self._offset = 0.0
        self._lift = 0.0
        self._lift_target = 0.0
        self._pose_timer = None
        self._pose_retired = None
        self._pose_dir = 0
        self._dodge_timer = None
        self._dodge_retired = None
        self._dodge_token = None
        self._close_token = None
        self._finished_token = None
        self._closing = False
        self._open_epoch = None
        self._top_timer = None
        self._renderer_asleep = False
        self._sleep_gate = SleepGate()
        self._pose_tick = None

    # If the fade never moves, show the plate anyway. Longer than the 220ms
    # rise, short enough that a dead timer does not feel like a missed key.
    OPEN_STALL_S = 0.6
    # Close is 200ms. If the timer never ticks, hide anyway so the knob
    # is not left in "closing" with every key swallowed.
    CLOSE_STALL_S = 0.45

    def open(self, payload):
        _run_on_gui(self._host, lambda: self._open_gui(payload), wait=False)

    def highlight(self, index):
        index = int(index)
        if isinstance(self._pending, dict):
            self._pending["index"] = index
        if not self._showing or self._closing:
            return
        script = "window.dialHighlight(%d)" % index
        self._eval(script)

    def refresh_status(self):
        host = self._host
        if not self._showing or not hasattr(host, "dial_status"):
            return
        try:
            payload = host.dial_status()
        except Exception as exc:
            error = exc
            self._log("[Dial] status failed: %s" % error)
            return
        self._eval("window.dialStatus(%s)" % json.dumps(payload))

    def close(self, token):
        _run_on_gui(self._host, lambda: self._close_gui(token), wait=False)

    def suspend_if_hidden(self):
        _run_on_gui(self._host, self._suspend_if_hidden_gui, wait=False)

    def _suspend_if_hidden_gui(self):
        # Suspending before the page has called ready() stops it loading.
        # The next 0 then opens a menu that can never paint.
        if not self._showing and self._ready.is_set():
            self._set_renderer_sleep(True)

    def _set_renderer_sleep(self, asleep):
        if not self._window or asleep == self._renderer_asleep:
            return
        # The gate resumes before any script on wake (a suspended page does
        # not answer evaluate_js, which left the menu invisible) and lets the
        # script land before TrySuspend on sleep.
        gate = self._sleep_gate
        gate.set(
            self._window, asleep,
            script="setAsleep(%s)" % ("true" if asleep else "false"),
            log=self._log, prefix="[Dial]",
            off_gui=_off_gui,
            run_on_gui=lambda fn: _run_on_gui(self._host, fn))
        self._renderer_asleep = gate.asleep

    def _open_gui(self, payload):
        self._closing = False
        self._generation += 1
        gen = self._generation
        # A previous open can leave this at 1 while the form is hidden.
        # The knob treats that as "on screen" and the next 0 runs a row.
        self._opacity = 0.0
        self._open_epoch = payload.get("epoch") if isinstance(payload, dict) else None
        self._stop_pose()
        self._showing = True
        self._finished_token = None
        try:
            self._rest = _corner_physical(DIAL_W, DIAL_H)
        except Exception:
            self._rest = None
        # A toast whose window has died never sends the all-clear. Drop the
        # gap before the rise, or the menu opens in an empty slot.
        self._reconcile_lift(glide=False)
        self._arm_open_deadline(gen, self._open_epoch)
        if self._window is None:
            self._pending = payload
            self._create()
            self._set_form_opacity(0.0)
            if self._window is None:
                return
        # The hidden menu is TrySuspended. evaluate_js on that renderer
        # never returns, so the pose never starts and the open deadline
        # throws the menu away. Wake it, then show, then paint the rows.
        self._set_renderer_sleep(False)
        if self._ready.is_set():
            self._pending = None
            self._reveal(gen)
            self._push(payload, gen, reveal=False)
        else:
            # Fade the HWND now. Rows arrive when the page calls ready().
            # Leaving opacity at 0 until then is what made 0 look dead.
            self._pending = payload
            self._reveal(gen)
        self._arm_topmost()

    def _arm_open_deadline(self, gen, epoch):
        """If the fade never runs, show the menu anyway.

        The old deadline hid the window and TrySuspended it. That ran
        before the page had called ready(), so the load stopped and every
        later 0 press opened an invisible menu.
        """
        def fire():
            time.sleep(self.OPEN_STALL_S)

            def decide():
                if gen != self._generation or not self._showing or self._closing:
                    return
                if self._opacity > 0.5:
                    return
                if not self._window:
                    self._log("[Dial] open had no window — releasing keys")
                    knob = getattr(self._host, "_dial", None)
                    if knob is not None:
                        knob.abandon(epoch)
                    return
                self._log("[Dial] open pose stalled — showing the menu")
                self._set_renderer_sleep(False)
                _show_noactivate(self._window, self._log)
                self._stop_pose()
                self._apply_pose(1.0, 0.0)

            _run_on_gui(self._host, decide, wait=False)

        threading.Thread(
            target=fire, name="DialOpenDeadline", daemon=True).start()

    def _arm_close_deadline(self, gen, token):
        """Hide the menu if the leave animation never finishes.

        A pose timer that does not tick leaves the knob in ``closing``.
        Every later key is swallowed and the plate stays on screen.
        """
        def fire():
            time.sleep(self.CLOSE_STALL_S)

            def decide():
                if gen != self._generation or self._pose_dir != -1:
                    return
                if not self._showing:
                    return
                self._log("[Dial] close pose stalled — hiding the menu")
                self._finish_close(gen, token)

            _run_on_gui(self._host, decide, wait=False)

        threading.Thread(
            target=fire, name="DialCloseDeadline", daemon=True).start()

    def _close_gui(self, token):
        if not self._showing:
            self._tell_closed(token)
            return
        if self._closing:
            return
        # Drop any open push/reveal still queued for this show. _showing
        # stays true until the leave finishes, so the generation and the
        # flag are what stop that push from starting the open again.
        self._closing = True
        self._generation += 1
        self._pending = None
        self._close_token = token
        gen = self._generation
        self._start_pose("close", gen, token)
        self._arm_close_deadline(gen, token)

    def _create(self):
        x, y = _dial_place()
        try:
            closed = reclaim_orphan_windows()
            if closed:
                self._log("[Dial] reclaimed %d orphan window(s)" % len(closed))
        except Exception as exc:
            error = exc
            self._log("[Dial] reclaim failed: %s" % error)
        win = webview.create_window(
            self.TITLE,
            DIAL_HTML,
            js_api=self._api,
            width=DIAL_W,
            height=DIAL_H,
            min_size=(DIAL_W, DIAL_H),
            x=x,
            y=y,
            frameless=True,
            easy_drag=False,
            on_top=True,
            hidden=False,
            resizable=False,
            shadow=False,
            focus=False,
            background_color=dv.GROUND,
        )
        if win is None:
            self._log("[Dial] create_window returned None")
            return
        self._window = win
        self._api._window = win
        self._alive = True
        _hide_from_taskbar(win, self._log)
        self._set_form_opacity(0.0)

    def _on_ready(self):
        self._ready.set()
        _make_transparent(self._window, self._host)
        _clip_round_rect(self._window, 16, self._host)
        _hide_from_taskbar(self._window, self._log)
        if self._closing or not self._showing:
            return
        if self._pending:
            payload = self._pending
            self._pending = None
            # Reveal already started the fade. Pushing must not restart it
            # from opacity 0 once the plate is up.
            already = self._opacity > 0.5 or self._pose_dir != 0
            self._push(payload, self._generation, reveal=not already)
        else:
            self._reveal(self._generation)

    def _push(self, payload, gen, reveal=True):
        if not self._window or not self._alive:
            return

        def run():
            try:
                if gen != self._generation or not self._showing or self._closing:
                    return
                body = dict(payload)
                body["index"] = self._index_now(body.get("index", 0))
                text = json.dumps(body, ensure_ascii=False)
                if gen != self._generation or not self._showing or self._closing:
                    return
                self._window.evaluate_js("window.dialOpen(%s)" % text)
            except Exception as exc:
                error = exc
                self._log("[Dial] push failed: %s" % error)
            if reveal:
                _run_on_gui(self._host, lambda: self._reveal(gen), wait=False)

        _off_gui(run)

    def _index_now(self, fallback):
        """Knob wins. The open payload freezes the index too early."""
        knob = getattr(self._host, "_dial", None)
        if knob is None:
            return int(fallback or 0)
        try:
            return int(knob.index)
        except (TypeError, ValueError):
            return int(fallback or 0)

    def _reveal(self, gen):
        if (gen != self._generation or not self._showing or self._closing
                or not self._window):
            return
        self._set_renderer_sleep(False)
        _show_noactivate(self._window, self._log)
        _clip_round_rect(self._window, 16, self._host)
        self._arm_topmost()
        self._start_pose("open", gen, None)

    def _eval(self, script):
        win = self._window
        if not win:
            return

        def run():
            try:
                win.evaluate_js(script)
            except Exception as exc:
                error = exc
                self._log("[Dial] eval failed: %s" % error)

        _off_gui(run)

    def _can_pose(self):
        native = getattr(self._window, "native", None)
        return native is not None and hasattr(native, "Opacity")

    def _toast_holds_corner(self):
        windows = getattr(self._host, "_windows", None)
        toast = getattr(windows, "toast", None) if windows is not None else None
        if toast is None or not getattr(toast, "_showing", False):
            return False
        win = getattr(toast, "_window", None)
        if not _form_alive(win):
            return False
        return _toast_painted(win, toast)

    def _reconcile_lift(self, glide=False):
        """Come back to the corner when nothing is actually in it."""
        if self._toast_holds_corner():
            return
        if self._lift_target <= 0 and self._lift <= 0.5:
            return
        if self._lift_target <= 0:
            if self._dodge_timer is not None:
                return
            self._lift = 0.0
            if self._window and self._rest:
                self._place()
            return
        self._lift_target = 0.0
        if glide and self._showing and self._window and self._rest:
            self._start_dodge()
            return
        self._lift = 0.0
        self._stop_dodge()
        if self._window and self._rest:
            self._place()

    def note_toast(self, clearance_css):
        """Reserve CSS px above the corner. ``0`` once the toast has gone."""
        target = max(0.0, float(clearance_css))
        _run_on_gui(self._host, lambda: self._note_toast_gui(target))

    def _note_toast_gui(self, target):
        if abs(target - self._lift_target) < 0.5:
            return
        self._lift_target = target
        if target > 0:
            self._yield_to_toast()
        if not self._showing or not self._window or not self._rest:
            self._lift = target
            self._stop_dodge()
            return
        self._start_dodge()

    def _yield_to_toast(self):
        """The toast keeps the top slot. The dial glides up behind it."""
        windows = getattr(self._host, "_windows", None)
        toast = getattr(windows, "toast", None) if windows is not None else None
        if toast is None or not getattr(toast, "_showing", False):
            return
        win = getattr(toast, "_window", None)
        if win is not None:
            _raise_above(win)

    def _apply_pose(self, opacity, offset_y):
        self._opacity = float(opacity)
        self._offset = float(offset_y)
        self._set_form_opacity(self._opacity)
        self._place()

    def _place(self):
        if not self._window or not self._rest:
            return
        x, y = self._rest
        scale = _primary_scale()
        size = _window_physical_size(self._window)
        if size is not None:
            x, y = fit_corner(
                x, y,
                int(DIAL_W * scale), int(DIAL_H * scale),
                size[0], size[1],
            )
        dy = corner_dy(self._offset, self._lift, scale)
        _place_physical(self._window, x, y + dy, self._host)
        if self._lift_target > 0:
            self._yield_to_toast()

    def _start_pose(self, direction, gen, token):
        self._retire_pose()
        self._stop_pose(dispose=True)
        if direction == "close":
            self._pose_dir = -1
            self._close_token = token
        else:
            self._pose_dir = 1
            self._opacity = 0.0
            self._offset = 8.0
        if not self._can_pose():
            if direction == "close":
                self._finish_close(gen, token)
            else:
                self._apply_pose(1.0, 0.0)
                self._pose_dir = 0
            return
        if direction == "open":
            self._apply_pose(0.0, 8.0)

        origin_y = self._offset
        origin_o = self._opacity
        try:
            ctypes.windll.winmm.timeBeginPeriod(1)
        except Exception:
            pass
        try:
            from System.Windows.Forms import Timer
        except Exception:
            if direction == "close":
                self._finish_close(gen, token)
            else:
                self._apply_pose(1.0, 0.0)
                self._pose_dir = 0
            return

        started = time.perf_counter()
        timer = Timer()
        timer.Interval = 8
        self._pose_timer = timer
        pose_dir = self._pose_dir

        def on_tick(sender, _args):
            # A tick already queued for the previous timer must not stop
            # the one that replaced it. pythonnet wraps the sender in a
            # new object on every tick, so identity against ``timer`` is
            # always false and would drop the fade and the close.
            if sender is not None and self._pose_timer is not timer:
                return
            if gen != self._generation or self._pose_dir != pose_dir:
                if self._pose_timer is timer:
                    self._stop_pose(dispose=False)
                return
            elapsed = (time.perf_counter() - started) * 1000.0
            if pose_dir == 1:
                opacity, offset = open_pose(elapsed)
                limit = OPEN_TOTAL_MS
            else:
                opacity, offset = close_pose(elapsed, origin_y, origin_o)
                limit = CLOSE_MS
            self._apply_pose(opacity, offset)
            if elapsed < limit:
                return
            self._stop_pose(dispose=False)
            self._pose_dir = 0
            if pose_dir == 1:
                self._apply_pose(1.0, 0.0)
            else:
                self._finish_close(gen, token)

        self._pose_tick = on_tick
        timer.Tick += on_tick
        on_tick(None, None)
        if self._pose_timer is timer:
            try:
                timer.Start()
            except Exception as exc:
                self._log("[Dial] pose timer failed: %s" % exc)
                if direction == "open":
                    self._apply_pose(1.0, 0.0)
                    self._pose_dir = 0
                else:
                    self._finish_close(gen, token)

    def _stop_pose(self, dispose=True):
        timer = self._pose_timer
        self._pose_timer = None
        if timer is None:
            return
        try:
            timer.Stop()
        except Exception:
            pass
        if dispose:
            try:
                timer.Dispose()
            except Exception:
                pass
        else:
            self._pose_retired = timer
        try:
            ctypes.windll.winmm.timeEndPeriod(1)
        except Exception:
            pass

    def _retire_pose(self):
        timer = self._pose_retired
        self._pose_retired = None
        if timer is None:
            return
        try:
            timer.Dispose()
        except Exception:
            pass

    def _start_dodge(self):
        self._retire_dodge()
        self._stop_dodge(dispose=True)
        origin = self._lift
        target = self._lift_target
        if abs(origin - target) < 0.5 or not self._can_pose():
            self._lift = target
            self._place()
            if target <= 0 and self._window:
                _raise_above(self._window)
            return
        token = object()
        self._dodge_token = token
        try:
            from System.Windows.Forms import Timer
        except Exception:
            self._lift = target
            self._place()
            return
        try:
            ctypes.windll.winmm.timeBeginPeriod(1)
        except Exception:
            pass

        started = time.perf_counter()
        timer = Timer()
        timer.Interval = 8
        self._dodge_timer = timer

        def on_tick(_sender, _args):
            if self._dodge_token is not token:
                self._stop_dodge(dispose=False)
                return
            elapsed = (time.perf_counter() - started) * 1000.0
            self._lift = dodge_lift(elapsed, origin, target, DODGE_MS)
            self._place()
            if elapsed < DODGE_MS:
                return
            self._lift = target
            self._place()
            self._stop_dodge(dispose=False)
            if target > 0:
                self._yield_to_toast()
            elif self._window:
                _raise_above(self._window)

        timer.Tick += on_tick
        on_tick(None, None)
        if self._dodge_timer is timer:
            try:
                timer.Start()
            except Exception:
                pass

    def _stop_dodge(self, dispose=True):
        timer = self._dodge_timer
        self._dodge_timer = None
        self._dodge_token = None
        if timer is None:
            return
        try:
            timer.Stop()
        except Exception:
            pass
        if dispose:
            try:
                timer.Dispose()
            except Exception:
                pass
        else:
            self._dodge_retired = timer
        try:
            ctypes.windll.winmm.timeEndPeriod(1)
        except Exception:
            pass

    def _retire_dodge(self):
        timer = self._dodge_retired
        self._dodge_retired = None
        if timer is None:
            return
        try:
            timer.Dispose()
        except Exception:
            pass

    def _finish_close(self, gen, token):
        if token is not None and token == self._finished_token:
            return
        if gen != self._generation:
            return
        self._finished_token = token
        self._showing = False
        self._closing = False
        self._pose_dir = 0
        self._stop_pose()
        self._stop_dodge()
        self._lift = self._lift_target
        self._stop_topmost()
        self._opacity = 0.0
        self._set_form_opacity(0.0)
        if self._window:
            try:
                self._window.hide()
            except Exception:
                pass
            if self._ready.is_set():
                self._set_renderer_sleep(True)
        self._tell_closed(token)

    def _tell_closed(self, token):
        knob = getattr(self._host, "_dial", None)
        if knob is not None and token is not None:
            knob.note_closed(token)

    def _set_form_opacity(self, value):
        win = self._window
        if not win:
            return
        try:
            form = getattr(win, "native", None)
            if form is not None and hasattr(form, "Opacity"):
                form.Opacity = float(max(0.0, min(1.0, value)))
        except Exception:
            pass

    def _raise_with_toast(self):
        """Stay in the topmost band, with the toast still above this menu."""
        if _raise_visible_aux(self._host):
            return
        _raise_above(self._window)
        if self._lift_target > 0:
            self._yield_to_toast()

    def _arm_topmost(self):
        if not self._window or not self._showing:
            return
        _ensure_ontop_hook(self._host)
        self._raise_with_toast()
        timer = self._top_timer
        if timer is None:
            try:
                from System.Windows.Forms import Timer
            except Exception:
                return
            timer = Timer()
            timer.Interval = _TOAST_TOP_MS

            def on_tick(_sender, _args):
                if not self._showing or not self._window:
                    try:
                        _sender.Enabled = False
                    except Exception:
                        pass
                    return
                self._reconcile_lift(glide=True)
                self._raise_with_toast()

            timer.Tick += on_tick
            self._top_timer = timer
        try:
            timer.Start()
        except Exception:
            pass

    def _stop_topmost(self):
        timer = self._top_timer
        if timer is None:
            return
        try:
            timer.Stop()
        except Exception:
            pass

    def destroy(self):
        def teardown():
            self._alive = False
            self._showing = False
            self._ready.clear()
            self._stop_pose()
            self._retire_pose()
            self._stop_dodge()
            self._retire_dodge()
            self._stop_topmost()
            timer = self._top_timer
            self._top_timer = None
            if timer is not None:
                try:
                    timer.Dispose()
                except Exception:
                    pass
            if self._window:
                try:
                    self._window.destroy()
                except Exception:
                    pass
            self._window = None
            self._sleep_gate.cancel()
            self._renderer_asleep = False

        _run_on_gui(self._host, teardown)

    def _log(self, msg):
        host = self._host
        if host and hasattr(host, "_log"):
            host._log(msg)


# --- facade -------------------------------------------------------------------

class NebulaWindows:
    """Both auxiliary windows — what ``NebulaHost`` should own."""

    def __init__(self, host, config):
        self._host = host
        self._config = config
        self._teardown_lock = threading.Lock()
        self._teardown_done = False
        reclaim_orphan_windows()
        self.toast = ToastController(host)
        self.overlay = OverlayController(host, config)
        self.dial = DialController(host)
        self._liveness = _LivenessWatch(self)
        atexit.register(self._atexit_teardown)

    def toast_replace(self, event, display_name, details=None, actions=None,
                      on_timeout=None, choices=None):
        self.toast.replace(
            event, display_name, details,
            actions=actions, on_timeout=on_timeout, choices=choices,
        )

    def overlay_show(self):
        self.overlay.show()

    def overlay_hide(self, restore=False):
        self.overlay.hide(restore=restore)

    def sleep_aux(self, _main_hidden=True):
        """Suspend idle toast/overlay so a warm HWND cannot pin the GPU process.

        Visible toast (an event on screen) and the recording overlay stay up.
        ``main_hidden`` is unused except as documentation — aux sleep follows
        each window's own visibility, not the main window's.
        """
        self.toast.suspend_if_hidden()
        self.overlay.suspend_if_hidden()
        self.dial.suspend_if_hidden()

    def overlay_sync(self):
        self.overlay.sync()

    def toast_choice(self, verb, index=None):
        self.toast.choice(verb, index)

    def dial_open(self, payload):
        self.dial.open(payload)

    def dial_highlight(self, index):
        self.dial.highlight(index)

    def dial_close(self, token):
        self.dial.close(token)

    def dial_refresh(self):
        self.dial.refresh_status()

    def _atexit_teardown(self):
        try:
            self.destroy()
        except Exception:
            pass

    def _teardown_without_host(self):
        with self._teardown_lock:
            if self._teardown_done:
                return
            self._teardown_done = True
        if getattr(self, "_liveness", None):
            self._liveness.stop()
        _release_ontop_hook(self._host)
        for name in ("toast", "overlay", "dial"):
            _force_destroy_controller(getattr(self, name, None))

    def destroy(self):
        with self._teardown_lock:
            if self._teardown_done:
                return
            self._teardown_done = True
        if getattr(self, "_liveness", None):
            self._liveness.stop()
        _release_ontop_hook(self._host)
        self.toast.destroy()
        self.overlay.destroy()
        self.dial.destroy()


# --- demo / screenshot helper -----------------------------------------------

class _DemoHost:
    """Minimal host for ``python -m spike.windows`` screenshots."""

    def __init__(self):
        self.window = None
        self._current_game = "Helldivers 2"
        self._tray_game = self._current_game
        self._tray_elapsed = "01:47:22"
        self._is_recording = True
        self._visible = False

    def hero_state(self):
        return "recording"

    def hero_readouts(self):
        return {"elapsed": self._tray_elapsed, "size": "4.2 GB", "bitrate": "12.4 Mb/s"}

    def call_soon(self, fn):
        threading.Thread(target=fn, daemon=True).start()

    def show(self):
        self._visible = True

    def hide(self):
        self._visible = False

    def _toggle_pause(self):
        pass

    def _toggle_record(self):
        pass

    def _log(self, msg):
        print(msg)


def _demo_boot(windows):
    time.sleep(1.2)
    windows.toast_replace("start", "Helldivers 2", {"duration": 107, "size": 4_500_000_000})
    time.sleep(0.8)
    windows.overlay_show()


def demo():
    """Launch toast + overlay for visual verification.

        python -m spike.windows
    """
    from obsauto.config import load_config

    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass

    prepare_webview_process()
    host = _DemoHost()
    cfg = load_config()
    windows = NebulaWindows(host, cfg)

    # Hidden master window — pywebview needs one before start().
    master = webview.create_window(
        "Nebula",
        html="<html><body style='margin:0;background:#0A0812'></body></html>",
        width=400,
        height=300,
        hidden=True,
        frameless=True,
    )
    host.window = master

    def boot():
        threading.Thread(target=_demo_boot, args=(windows,), daemon=True).start()

    webview.start(boot, debug=False)
    windows.destroy()
    try:
        master.destroy()
    except Exception:
        pass


if __name__ == "__main__":
    demo()
