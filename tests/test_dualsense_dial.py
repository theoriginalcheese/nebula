"""DualSense touchpad gestures for the dial. No pad, no Nebula, no OBS.

    python tests/test_dualsense_dial.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from obsauto.dualsense_dial import (
    CLICK_GAP_S, DRIFT, SWIPE_X, SWIPE_Y, TouchGestures, parse_touch,
)
from spike.dial import DialKnob

PASS, FAIL = [], []


def check(name, ok, detail=""):
    (PASS if ok else FAIL).append(name)
    print("%-5s %s %s" % ("PASS" if ok else "FAIL", name, detail))


def _pack_finger(buf, offset, x, y, active=True, ident=1):
    buf[offset] = (0 if active else 0x80) | (ident & 0x7F)
    buf[offset + 1] = x & 0xFF
    buf[offset + 2] = ((x >> 8) & 0x0F) | ((y & 0x0F) << 4)
    buf[offset + 3] = (y >> 4) & 0xFF


def usb(click=False, finger=None, finger2=None):
    r = bytearray(64)
    r[0] = 0x01
    r[8] = 0x08
    r[10] = 0x02 if click else 0
    r[33] = 0x80
    r[37] = 0x80
    if finger is not None:
        ident = finger[2] if len(finger) > 2 else 1
        _pack_finger(r, 33, finger[0], finger[1], active=True, ident=ident)
    if finger2 is not None:
        ident = finger2[2] if len(finger2) > 2 else 2
        _pack_finger(r, 37, finger2[0], finger2[1], active=True, ident=ident)
    return bytes(r)


def bt(click=False, finger=None):
    r = bytearray(78)
    r[0] = 0x31
    r[9] = 0x08
    r[11] = 0x02 if click else 0
    r[34] = 0x80
    r[38] = 0x80
    if finger is not None:
        _pack_finger(r, 34, finger[0], finger[1], active=True)
    return bytes(r)


# --- parse ----------------------------------------------------------------
check("USB rest is no click, no finger", parse_touch(usb()) == (False, None))
check("USB click", parse_touch(usb(click=True)) == (True, None))
check("USB finger", parse_touch(usb(finger=(100, 200))) == (False, (1, 100, 200)))
check("BT click", parse_touch(bt(click=True)) == (True, None))
check("BT finger", parse_touch(bt(finger=(960, 540))) == (False, (1, 960, 540)))
check("short BT report ignored", parse_touch(b"\x01" + bytes(9)) is None)
check("unknown report ignored", parse_touch(b"\x05" + bytes(40)) is None)
check("two fingers report the first slot",
      parse_touch(usb(finger=(100, 200, 1), finger2=(800, 200, 2)))
      == (False, (1, 100, 200)))

# --- gestures -------------------------------------------------------------
g = TouchGestures()
check("idle feed is empty", g.feed(parse_touch(usb()), now=1.0) == [])
check("click is mute", g.feed(parse_touch(usb(click=True)), now=1.1) == ["mute"])
check("held click is not a second mute",
      g.feed(parse_touch(usb(click=True)), now=1.12) == [])
check("release is empty", g.feed(parse_touch(usb()), now=1.2) == [])
check("a click inside the settle gap is ignored",
      g.feed(parse_touch(usb(click=True)), now=1.1 + CLICK_GAP_S - 0.05) == [])
g.feed(parse_touch(usb()), now=1.5)
check("later click is mute again",
      g.feed(parse_touch(usb(click=True)), now=1.1 + CLICK_GAP_S + 0.05) == ["mute"])
g.feed(parse_touch(usb()), now=1.7)

g = TouchGestures()
g.feed(parse_touch(usb(finger=(400, 200))), now=2.0)
check("small slide is not a swipe",
      g.feed(parse_touch(usb(finger=(400, 200 + SWIPE_Y - 1))), now=2.1) == [])
check("swipe down is nav_down",
      g.feed(parse_touch(usb(finger=(400, 200 + SWIPE_Y))), now=2.2) == ["nav_down"])
check("continued drag steps again",
      g.feed(parse_touch(usb(finger=(400, 200 + SWIPE_Y * 2))), now=2.3)
      == ["nav_down"])

g = TouchGestures()
g.feed(parse_touch(usb(finger=(400, 400))), now=3.0)
check("swipe up is nav_up",
      g.feed(parse_touch(usb(finger=(400, 400 - SWIPE_Y))), now=3.1) == ["nav_up"])

g = TouchGestures()
g.feed(parse_touch(usb(finger=(800, 400))), now=4.0)
check("swipe left is nav_no",
      g.feed(parse_touch(usb(finger=(800 - SWIPE_X, 400))), now=4.1) == ["nav_no"])
check("left swipe fires once",
      g.feed(parse_touch(usb(finger=(800 - SWIPE_X * 2, 400))), now=4.2) == [])

g = TouchGestures()
g.feed(parse_touch(usb(click=True, finger=(400, 200))), now=5.0)
check("a click swallows the slide that came with it",
      g.feed(parse_touch(usb(click=True, finger=(400, 200 + SWIPE_Y))), now=5.1)
      == [])

g = TouchGestures()
g.feed(parse_touch(usb(finger=(200, 200, 1), finger2=(900, 200, 2))), now=6.0)
check("lifting the first finger is not a swipe to the second",
      g.feed(parse_touch(usb(finger2=(900, 200, 2))), now=6.1) == [])
check("the second finger can still swipe after that",
      g.feed(parse_touch(usb(finger2=(900, 200 + SWIPE_Y, 2))), now=6.2)
      == ["nav_down"])

g = TouchGestures()
g.feed(parse_touch(usb(finger=(400, 400))), now=7.0)
check("sideways drift does not swipe",
      g.feed(parse_touch(usb(finger=(400 + DRIFT + 40, 400))), now=7.1) == [])
check("a vertical swipe still works after that drift",
      g.feed(parse_touch(usb(finger=(400 + DRIFT + 40, 400 + SWIPE_Y))), now=7.2)
      == ["nav_down"])

# --- knob accepts the same kinds -----------------------------------------
knob = DialKnob()
opened = knob.handle_kind("mute")
check("pad click opens", opened and opened.get("type") == "open")
moved = knob.handle_kind("nav_down")
check("pad swipe moves", moved and moved.get("type") == "move"
      and moved.get("index") == 1)
closed = knob.handle_kind("nav_no")
check("pad swipe left closes", closed and closed.get("type") == "close")
check("unknown kind is ignored", knob.handle_kind("jump") is None)

knob = DialKnob()
check("chooser takes the pad", knob.offer_choices(2, 0) == 0)
moved = knob.handle_kind("nav_down")
check("pad swipe walks the chooser",
      moved and moved.get("type") == "choice_move" and moved.get("index") == 1)
picked = knob.handle_kind("mute")
check("pad click records the highlighted game",
      picked and picked.get("type") == "choice_pick" and picked.get("index") == 1)
knob.offer_choices(2, 0)
left = knob.handle_kind("nav_no")
check("pad swipe left keeps the current game",
      left and left.get("type") == "choice_dismiss")

print("\n%d passed, %d failed" % (len(PASS), len(FAIL)))
sys.exit(1 if FAIL else 0)
