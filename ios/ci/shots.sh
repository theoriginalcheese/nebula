#!/bin/bash
# Screenshots of the Debug build in a simulator, against ios/ci/demo_studio.py.
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="$PWD/build/shots"; mkdir -p "$OUT"
APP=$(find build/dd -name Nebula.app -path '*iphonesimulator*' | head -1)
UDID=$(xcrun simctl list devices available -j | python3 -c '
import json,sys
rows=[d for r,ds in sorted(json.load(sys.stdin)["devices"].items()) if "iOS" in r for d in ds]
pro=[d for d in rows if d["name"].endswith(" Pro")] or rows
print(pro[-1]["udid"])')
xcrun simctl boot "$UDID" || true
xcrun simctl bootstatus "$UDID" -b
xcrun simctl status_bar "$UDID" override --time 21:41 --batteryState charged --batteryLevel 100 --cellularBars 4 --wifiBars 3
xcrun simctl install "$UDID" "$APP"

studio() { pkill -f demo_studio.py || true; sleep 0.5; python3 ci/demo_studio.py "$1" & sleep 2; }
inside() { xcrun simctl get_app_container "$UDID" app.nebula.mobile data; }
wait_for() { # file: the app writes it when a page is up; a loaded simulator is slow
  for _ in $(seq 120); do [ -e "$1" ] && return; sleep 1; done; echo "::warning::never saw $1"
}
shot() { # name tab layout background
  xcrun simctl terminate "$UDID" app.nebula.mobile 2>/dev/null || true
  rm -rf "$(inside)"/tmp/ready "$(inside)"/tmp/widgets
  SIMCTL_CHILD_NEBULA_DEMO_HOST=127.0.0.1 SIMCTL_CHILD_NEBULA_DEMO_TOKEN=demo-device \
  SIMCTL_CHILD_NEBULA_DEMO_TAB="$2" SIMCTL_CHILD_NEBULA_DEMO_LAYOUT="${3:-}" \
  SIMCTL_CHILD_NEBULA_DEMO_BG="${4:-}" xcrun simctl launch "$UDID" app.nebula.mobile
  wait_for "$(inside)/tmp/ready"; sleep 3
  xcrun simctl io "$UDID" screenshot --type=png "$OUT/$1.png"
}
widgets() { # name: the pictures the Widgets page made of itself
  mkdir -p "$OUT/widgets-$1"
  wait_for "$(inside)/tmp/widgets/done"
  cp "$(inside)"/tmp/widgets/*.png "$OUT/widgets-$1/" || true
}
source ci/shotlist.sh
pkill -f demo_studio.py || true
