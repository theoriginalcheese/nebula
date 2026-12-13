"""PS5 pad counts as input only while an emulator game is recorded.

No pad needed: reports are built by hand, the pad clock is faked.

    python tests/test_gamepad_activity.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from obsauto import gamepad_activity as gp
from obsauto import monitor as mon

PASS, FAIL = [], []


def check(name, ok, detail=""):
    (PASS if ok else FAIL).append(name)
    print("%-5s %s %s" % ("PASS" if ok else "FAIL", name, detail))


def bt(lx=128, ly=128, rx=128, ry=128, l2=0, r2=0, b0=0x08, b1=0, b2=0,
       counter=0, gyro=0):
    """Bluetooth full report 0x31 (78 bytes)."""
    r = bytearray(78)
    r[0] = 0x31
    r[1] = counter
    r[2:8] = bytes([lx, ly, rx, ry, l2, r2])
    r[8] = counter
    r[9:12] = bytes([b0, b1, b2 | (counter & 0xF0)])
    r[16:28] = bytes([gyro] * 12)
    return bytes(r)


def usb(lx=128, b0=0x08):
    r = bytearray(64)
    r[0] = 0x01
    r[1:5] = bytes([lx, 128, 128, 128])
    r[8:11] = bytes([b0, 0, 0])
    return bytes(r)


rest = gp.parse_state(bt())
check("resting pad (as read live) is idle",
      not gp.is_active(gp.parse_state(bt(129, 129, 127, 130)), rest))
check("gyro and counters alone are idle",
      not gp.is_active(gp.parse_state(bt(counter=0xA7, gyro=77)), rest))
check("left stick pushed is active", gp.is_active(gp.parse_state(bt(lx=250)), rest))
check("R2 pulled is active", gp.is_active(gp.parse_state(bt(r2=200)), rest))
check("cross held is active", gp.is_active(gp.parse_state(bt(b0=0x28)), rest))
check("d-pad up is active", gp.is_active(gp.parse_state(bt(b0=0x00)), rest))
check("PS button is active", gp.is_active(gp.parse_state(bt(b2=0x01)), rest))
check("USB report stick is active", gp.is_active(gp.parse_state(usb(lx=10)), None))
check("USB report resting is idle", not gp.is_active(gp.parse_state(usb()), None))
check("unknown report ignored", gp.parse_state(b"\x05" + bytes(40)) is None)

# --- idle clock -----------------------------------------------------------
real_input, real_pad = mon._input_idle_duration, gp.idle_seconds
pad_calls = []
mon._input_idle_duration = lambda: 600.0           # keyboard untouched 10 min
gp.idle_seconds = lambda: pad_calls.append(1) or 2.0   # pad used 2 s ago
try:
    mon.set_gamepad_counts(False)
    check("outside an emulator the pad is ignored",
          mon.get_idle_duration() == 600.0)
    check("and not even read", pad_calls == [])
    mon.set_gamepad_counts(True)
    check("in an emulator game the pad keeps you active",
          mon.get_idle_duration() == 2.0)
finally:
    mon.set_gamepad_counts(False)
    mon._input_idle_duration, gp.idle_seconds = real_input, real_pad

print("\n%d passed, %d failed" % (len(PASS), len(FAIL)))
sys.exit(1 if FAIL else 0)
