"""The pairing code must read back as the exact link.

    python tests/test_qr.py

Read back with OpenCV when it is installed; the shape checks run anywhere.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from obsauto import qr  # noqa: E402
from tools.pair_phone import pair_link  # noqa: E402

failed = 0


def check(name, ok, detail=""):
    global failed
    failed += not ok
    print("%s  %s %s" % ("PASS" if ok else "FAIL", name, detail))


link = pair_link("100.64.0.1", 8770, "abc-DEF_123" * 3)
check("the link names host, port and token",
      link == "nebula://pair?host=100.64.0.1&port=8770&token=" + "abc-DEF_123" * 3)
rows = qr.matrix(link)
check("the code is square", all(len(row) == len(rows) for row in rows))
check("the terminal drawing has no text of the token", "abc" not in qr.terminal(rows))
try:
    qr.matrix("x" * 214)
    check("too much text is refused", False)
except ValueError:
    check("too much text is refused", True)

try:
    import cv2
    import numpy as np
except ImportError:
    print("SKIP  reading back (no OpenCV)")
else:
    for length in (10, 20, 35, 55, 80, 100, 120, 145, 175, 205):
        text = ("nebula://pair?token=" + "aZ09-_" * 40)[:length]
        rows = np.array(qr.matrix(text))
        size = len(rows)
        picture = np.pad(np.where(rows, 0, 255).astype("uint8"), 4, constant_values=255)
        picture = cv2.resize(picture, None, fx=8, fy=8, interpolation=cv2.INTER_NEAREST)
        read = cv2.QRCodeDetector().detectAndDecode(picture)[0]
        check("version %d reads back" % ((size - 17) // 4), read == text, "" if read == text else repr(read))
sys.exit(1 if failed else 0)
