"""Sizing the main window: drags, steps, full screen and changing monitor.

    python tests/test_winsize.py
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from obsauto import design_v3 as dv  # noqa: E402
from spike import winsize as ws  # noqa: E402

FAILED = []


def check(name, got, want):
    ok = got == want
    print("%-5s %-58s %s" % ("PASS" if ok else "FAIL", name, "" if ok else "%r != %r" % (got, want)))
    if not ok:
        FAILED.append(name)


class FakeWin:
    def __init__(self, rect, moves=(), scale=1.0, monitor=(0, 0, 2560, 1440)):
        self.r, self.k, self.monitor = rect, scale, monitor
        self.path, self.placed = list(moves), []

    def rect(self, hwnd):
        return self.r

    def place(self, hwnd, rect):
        self.r = tuple(rect)
        self.placed.append(self.r)

    def screen(self, hwnd):
        m = self.monitor
        return m, (m[0], m[1], m[2], m[3] - 48)

    def scale(self, hwnd):
        return self.k

    def cursor(self):
        return self.path.pop(0) if self.path else (0, 0)

    def dragging(self):
        return bool(self.path)


def sizer(win):
    kept = []
    return ws.WindowSizer(lambda: 1, lambda w, h: kept.append((w, h)), win), kept


R = (100, 100, 1380, 908)
MIN = (900, 560)
check("right edge", ws.drag_rect(R, "e", 50, 9, *MIN), (100, 100, 1430, 908))
check("top left corner", ws.drag_rect(R, "nw", -20, -30, *MIN), (80, 70, 1380, 908))
check("left edge stops at the smallest, right stays put", ws.drag_rect(R, "w", 900, 0, *MIN), (480, 100, 1380, 908))
check("bottom stops at the smallest", ws.drag_rect(R, "s", 0, -900, *MIN), (100, 100, 1380, 660))

win = FakeWin(R, [(1380, 500), (1400, 500), (1480, 500)])
s, kept = sizer(win)
check("drag runs", s.drag("e"), True)
check("drag follows the mouse", win.r, (100, 100, 1480, 908))
check("drag keeps the size", kept, [(1380, 808)])

win = FakeWin(R, [(5, 5)])
s, kept = sizer(win)
s.drag("e")
check("a press with no movement changes nothing", (win.placed, kept), ([], []))
check("an unknown edge is refused", s.drag("x"), False)

win = FakeWin(R)
s, kept = sizer(win)
s.step(1)
check("bigger is a tenth bigger", (win.r[2] - win.r[0], win.r[3] - win.r[1]), (1408, 889))
for _ in range(20):
    s.step(1)
check("bigger stops inside the screen, taskbar clear", ws.fit_rect(win.r, (0, 0, 2560, 1392)), win.r)
for _ in range(30):
    s.step(-1)
w, h = win.r[2] - win.r[0], win.r[3] - win.r[1]
check("smaller stops at the smallest", (w >= 900 and h >= 560, w < 930), (True, True))
s.step(0)
check("ctrl 0 is the design size", (win.r[2] - win.r[0], win.r[3] - win.r[1]), (dv.WIDTH, dv.HEIGHT))

win = FakeWin((100, 100, 1684, 961))
s, kept = sizer(win)
s.set_size(1600, 900)
check("opening puts back the trimmed pixels", (win.r[2] - win.r[0], win.r[3] - win.r[1], kept), (1600, 900, []))

win = FakeWin(R)
s, kept = sizer(win)
check("full screen", (s.toggle_full(), win.r), (True, (0, 0, 2560, 1440)))
check("no edge drags or steps while full", (s.drag("e"), s.step(1)), (False, False))
check("back to where it was", (s.toggle_full(), win.r), (False, R))
check("full screen is not kept as a size", kept, [])

win = FakeWin(R)
s, _ = sizer(win)
s.rescale(96, 144)
check("a 150% monitor keeps the logical size", win.r, (100, 100, 2020, 1312))
win = FakeWin(R)
s, _ = sizer(win)
s.toggle_full()
win.monitor = (2560, 0, 6400, 2160)
s.rescale(96, 144)
check("full screen refits the new monitor", win.r, (2560, 0, 6400, 2160))

win = FakeWin(R, [(1380, 500), (1400, 500), (1480, 500)])
s, kept = sizer(win)
real = win.place
win.place = lambda h, r: (real(h, r), s.full or s.toggle_full())
s.drag("e")
check("F11 in the middle of a drag wins", (win.r, s.full, kept), ((0, 0, 2560, 1440), True, []))

win = FakeWin(R, [(1380, 500), (1480, 500)], scale=1.5)
s, kept = sizer(win)
s.drag("e")
dropped = win.r
s.rescale(96, 144)
check("a size dragged across the join is left alone", win.r, dropped)
s.rescale(144, 96)
check("and scales when it moves back", win.r[2] - win.r[0], round((dropped[2] - dropped[0]) / 1.5))

BIG = (2560, 1392)
check("no saved size", ws.opening_size({}, BIG), (dv.WIDTH, dv.HEIGHT))
check("a saved size", ws.opening_size({"window_size": [1600, 900]}, BIG), (1600, 900))
check("a size from a bigger screen", ws.opening_size({"window_size": [3800, 2100]}, BIG), BIG)
check("a broken size", ws.opening_size({"window_size": "wide"}, BIG), (dv.WIDTH, dv.HEIGHT))

print("\n%d failed" % len(FAILED))
sys.exit(1 if FAILED else 0)
