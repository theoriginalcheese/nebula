"""Sizing the main window: edge drags, bigger/smaller steps and full screen.

The window is frameless, so Windows offers none of this. Turning its own sizing
back on means changing the window's style bits, and that blanks WebView2, so
the rectangle is moved directly instead. Sizes saved in config are logical.
"""
import ctypes
import time
from ctypes import wintypes

from obsauto import design_v3 as dv

MIN_SIZE = (dv.MIN_WIDTH, dv.MIN_HEIGHT)
EDGES = ("n", "s", "e", "w", "ne", "nw", "se", "sw")
STEP = 1.1
_NOZORDER_NOACTIVATE = 0x0004 | 0x0010


def drag_rect(rect, edge, dx, dy, min_w, min_h):
    """``rect`` with ``edge`` moved by dx, dy. The opposite edge stays put."""
    left, top, right, bottom = rect
    if "w" in edge:
        left = min(left + dx, right - min_w)
    if "e" in edge:
        right = max(right + dx, left + min_w)
    if "n" in edge:
        top = min(top + dy, bottom - min_h)
    if "s" in edge:
        bottom = max(bottom + dy, top + min_h)
    return left, top, right, bottom


def fit_rect(rect, area):
    """``rect`` moved, then shrunk if it has to be, so it sits inside ``area``."""
    w = min(rect[2] - rect[0], area[2] - area[0])
    h = min(rect[3] - rect[1], area[3] - area[1])
    left = max(area[0], min(rect[0], area[2] - w))
    top = max(area[1], min(rect[1], area[3] - h))
    return left, top, left + w, top + h


def scale_rect(rect, factor, area, min_w, min_h):
    """``rect`` grown about its centre, keeping its shape, inside ``area``."""
    w, h = rect[2] - rect[0], rect[3] - rect[1]
    factor = min(factor, (area[2] - area[0]) / w, (area[3] - area[1]) / h)
    factor = max(factor, min_w / w, min_h / h)
    nw, nh = round(w * factor), round(h * factor)
    left, top = rect[0] + (w - nw) // 2, rect[1] + (h - nh) // 2
    return fit_rect((left, top, left + nw, top + nh), area)


def _primary_area():
    """The primary monitor without its taskbar, as a logical (w, h)."""
    area = wintypes.RECT()
    user32 = ctypes.WinDLL("user32")
    user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(area), 0)
    k = (user32.GetDpiForSystem() or 96) / 96.0
    return int((area.right - area.left) / k), int((area.bottom - area.top) / k)


def opening_size(config, area=None):
    """The size last chosen, if it still fits the screen, or the design's own."""
    try:
        w, h = (int(v) for v in config.get("window_size") or ())
    except (TypeError, ValueError):
        return dv.WIDTH, dv.HEIGHT
    area = area or _primary_area()
    return max(MIN_SIZE[0], min(w, area[0])), max(MIN_SIZE[1], min(h, area[1]))


class _MonitorInfo(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]


class Win32:
    """The few window calls needed, on a private binding with real types."""

    def __init__(self):
        u = ctypes.WinDLL("user32")
        u.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        u.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND] + [ctypes.c_int] * 4 + [wintypes.UINT]
        u.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
        u.MonitorFromWindow.restype = wintypes.HMONITOR
        u.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(_MonitorInfo)]
        u.GetDpiForWindow.argtypes = [wintypes.HWND]
        u.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
        u.GetAsyncKeyState.restype = ctypes.c_short
        self._u = u

    def rect(self, hwnd):
        r = wintypes.RECT()
        if not self._u.GetWindowRect(hwnd, ctypes.byref(r)):
            raise OSError("no window")
        return r.left, r.top, r.right, r.bottom

    def place(self, hwnd, rect):
        self._u.SetWindowPos(hwnd, None, rect[0], rect[1], rect[2] - rect[0],
                             rect[3] - rect[1], _NOZORDER_NOACTIVATE)

    def screen(self, hwnd):
        """(whole monitor, the part without the taskbar) under the window."""
        info = _MonitorInfo(cbSize=ctypes.sizeof(_MonitorInfo))
        self._u.GetMonitorInfoW(self._u.MonitorFromWindow(hwnd, 2), ctypes.byref(info))
        return tuple((r.left, r.top, r.right, r.bottom) for r in (info.rcMonitor, info.rcWork))

    def scale(self, hwnd):
        return (self._u.GetDpiForWindow(hwnd) or 96) / 96.0

    def cursor(self):
        p = wintypes.POINT()
        self._u.GetCursorPos(ctypes.byref(p))
        return p.x, p.y

    def dragging(self):
        # Left-handed mice swap the buttons underneath this call.
        key = 2 if self._u.GetSystemMetrics(23) else 1
        return bool(self._u.GetAsyncKeyState(key) & 0x8000)


class WindowSizer:
    """Sizes one window. ``hwnd()`` finds it; ``save(w, h)`` keeps the size."""

    def __init__(self, hwnd, save, win=None):
        self._hwnd, self._save = hwnd, save
        self._win = win or Win32()
        self._before = None         # where it was before full screen
        self._dpi = None            # the scaling its size was last set for
        self._dragging = False

    @property
    def full(self):
        return self._before is not None

    def _limits(self, hwnd):
        k = self._win.scale(hwnd)
        return round(MIN_SIZE[0] * k), round(MIN_SIZE[1] * k)

    def _keep(self, hwnd):
        k, r = self._win.scale(hwnd), self._win.rect(hwnd)
        self._dpi = round(k * 96)
        self._save(round((r[2] - r[0]) / k), round((r[3] - r[1]) / k))

    def drag(self, edge):
        """Follow the mouse until the button comes up. Blocks: not the GUI thread."""
        hwnd = self._hwnd()
        if edge not in EDGES or not hwnd or self.full:
            return False
        win = self._win
        start, at = win.rect(hwnd), win.cursor()
        limits, last = self._limits(hwnd), at
        self._dragging = True
        try:
            # F11 can arrive mid-drag; full screen wins.
            while win.dragging() and not self.full:
                now = win.cursor()
                if now != last:
                    last = now
                    # Waits for the window to catch up, so moves never queue.
                    win.place(hwnd, drag_rect(start, edge, now[0] - at[0], now[1] - at[1], *limits))
                time.sleep(0.008)
        finally:
            self._dragging = False
        if last != at and not self.full:
            self._keep(hwnd)
        return True

    def step(self, direction):
        """One size up (1), one down (-1), or back to the design size (0)."""
        hwnd = self._hwnd()
        if not hwnd or self.full:
            return False
        if direction:
            win = self._win
            win.place(hwnd, scale_rect(win.rect(hwnd), STEP if direction > 0 else 1 / STEP,
                                       win.screen(hwnd)[1], *self._limits(hwnd)))
        else:
            self.set_size(dv.WIDTH, dv.HEIGHT)
        self._keep(hwnd)
        return True

    def set_size(self, w, h):
        """A logical size, about the same centre. Also puts back the few pixels
        that dropping the frame takes off as the window opens, or a saved size
        would shrink with every start."""
        hwnd = self._hwnd()
        if not hwnd:
            return
        win = self._win
        rect, k = win.rect(hwnd), win.scale(hwnd)
        w, h = round(w * k), round(h * k)
        left, top = (rect[0] + rect[2] - w) // 2, (rect[1] + rect[3] - h) // 2
        win.place(hwnd, fit_rect((left, top, left + w, top + h), win.screen(hwnd)[1]))

    def toggle_full(self):
        """Fill the monitor, or go back to where it was. Returns whether it is full."""
        hwnd = self._hwnd()
        if not hwnd:
            return self.full
        win = self._win
        if self.full:
            before, self._before = self._before, None
            win.place(hwnd, fit_rect(before, win.screen(hwnd)[1]))
        else:
            self._before = win.rect(hwnd)
            win.place(hwnd, win.screen(hwnd)[0])
        return self.full

    def rescale(self, old_dpi, new_dpi):
        """The window changed to a monitor with other scaling: same logical size.

        A size dragged across the join is already the one wanted on this side."""
        hwnd = self._hwnd()
        if not hwnd or self._dragging or self._dpi == new_dpi:
            return None
        win, k = self._win, new_dpi / float(self._dpi or old_dpi)
        self._dpi = new_dpi
        if self.full:
            b = self._before
            self._before = (b[0], b[1], b[0] + round((b[2] - b[0]) * k), b[1] + round((b[3] - b[1]) * k))
            rect = win.screen(hwnd)[0]
        else:
            r = win.rect(hwnd)
            rect = (r[0], r[1], r[0] + round((r[2] - r[0]) * k), r[1] + round((r[3] - r[1]) * k))
        win.place(hwnd, rect)
        return rect
