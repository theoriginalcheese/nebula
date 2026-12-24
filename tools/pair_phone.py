"""Pair the iPhone app: scan the code this prints with the phone's camera.

    python tools/pair_phone.py            the QR code
    python tools/pair_phone.py --text     the address and token, to type in

Run it in the folder Nebula runs from. The code holds the phone token, so
treat a picture of it like a password. The phone needs Tailscale switched on.
"""
import argparse
import os
import sys
from urllib.parse import urlencode

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from obsauto import qr  # noqa: E402
from obsauto import tailscale as ts  # noqa: E402
from obsauto.config import load_config  # noqa: E402
from obsauto.mobile_agent import DEFAULT_PORT  # noqa: E402
from obsauto.phone_commands import device_token  # noqa: E402


def pair_link(host, port, token):
    return "nebula://pair?" + urlencode({"host": host, "port": port, "token": token})


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--text", action="store_true", help="print the values instead of a code")
    args = parser.parse_args(argv)
    try:
        ips = ((ts.status() or {}).get("self") or {}).get("ips") or []
    except Exception:
        ips = []
    if not ips:
        print("Tailscale has no address on this PC. Open Tailscale, sign in, and try again.")
        return 1
    token = device_token(load_config())
    if args.text:
        print("Address  %s\nPort     %d\nToken    %s" % (ips[0], DEFAULT_PORT, token))
        return 0
    if os.name == "nt":
        os.system("")                       # lets the console read colour codes
        sys.stdout.reconfigure(encoding="utf-8")
    print(qr.terminal(qr.matrix(pair_link(ips[0], DEFAULT_PORT, token))))
    print("\nPoint the iPhone's camera at the code, then tap Nebula.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
