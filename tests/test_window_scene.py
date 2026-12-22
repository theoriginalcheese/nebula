"""The window scene contract: SCENES inks stay readable, tokens.css carries
the palette, index.html stays one button per page, and everything the page
loads ships in the spec.

    python tests/test_window_scene.py
"""
from __future__ import annotations

import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB = os.path.join(ROOT, "spike", "web")

PASS, FAIL = [], []


def check(name, ok, detail=""):
    (PASS if ok else FAIL).append(name)
    print("%-5s %-52s %s" % ("PASS" if ok else "FAIL", name, detail))


def _lin(c):
    c /= 255.0
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def contrast(fg, bg):
    def lum(h):
        h = h.lstrip("#")
        r, g, b = (int(h[i:i + 2], 16) for i in (0, 2, 4))
        return 0.2126 * _lin(r) + 0.7152 * _lin(g) + 0.0722 * _lin(b)
    la, lb = lum(fg), lum(bg)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


def test_scenes():
    from obsauto.design_v3 import SCENES

    check("scenes are hole and galaxy", set(SCENES) == {"hole", "galaxy"}, sorted(SCENES))
    for name in ("hole", "galaxy"):
        scene = SCENES[name]
        check("%s has idle and rec" % name, set(scene) >= {"idle", "rec"}, sorted(scene))
        for state in ("idle", "rec"):
            ramp = scene[state]["ramp"]
            check("%s %s ramp has 5 colours" % (name, state), len(ramp) == 5, ramp)
            for ink in ("ink", "ink2", "mute"):
                ratio = contrast(scene[state][ink], ramp[0])
                check("%s %s %s reads on ramp[0]" % (name, state, ink),
                      ratio >= 4.5, round(ratio, 2))


def test_tokens():
    css = open(os.path.join(WEB, "tokens.css"), encoding="utf-8").read()
    check("tokens carry --scene-hole-idle", "--scene-hole-idle" in css)
    check("tokens carry galaxy rec selector",
          ':root[data-scene="galaxy"][data-rec]' in css)


def test_index():
    html = open(os.path.join(WEB, "index.html"), encoding="utf-8").read()

    # One button per page inside #tabs, and no page offered twice.
    tabs = html.split('id="tabs"', 1)[1].split("</nav>", 1)[0]
    panes = re.findall(r'data-pane="([^"]+)"', tabs)
    buttons = len(re.findall(r"<button", tabs))
    check("one button per page in #tabs", buttons == len(panes) and len(set(panes)) == len(panes),
          (buttons, panes))
    check("no Save replay or Marker in the window",
          "Save replay" not in html and "Marker" not in html)

    # Everything index.html loads exists in spike/web and ships in the spec.
    loaded = re.findall(r'<script[^>]*src="([^"]+)"', html)
    loaded += re.findall(r'<link[^>]*href="([^"]+)"', html)
    spec = open(os.path.join(ROOT, "nebula-v4.spec"), encoding="utf-8").read()
    for name in loaded:
        check("%s exists in spike/web" % name, os.path.isfile(os.path.join(WEB, name)))
        # Someone else is adding icons.js/scene.js/session.js/window.css to the
        # spec; this stays a failure until they do.
        check("%s is listed in nebula-v4.spec" % name, '"%s"' % name in spec)


def main():
    test_scenes()
    test_tokens()
    test_index()
    print("\n%d passed, %d failed" % (len(PASS), len(FAIL)))
    if FAIL:
        print("FAILED:", ", ".join(FAIL))
        return 1
    print("ALL PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
