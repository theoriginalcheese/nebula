"""The Recordings and Games lists must actually populate.

Deliberately runs under a real `mainloop()`. Both lists are filled from a worker
thread whose result comes back through `_ui()` -> `root.after`, and Tk refuses a
cross-thread `after()` when it's being driven by `update()` instead of a
mainloop. `_ui()` swallows that, so an update()-pumped test sees the list stuck
on "Scanning..." forever and would happily pass a broken implementation - or,
worse, fail a working one. This bit twice during development; hence its own file.

    python tests/test_list_views.py
"""
import os
import sys
import tempfile
import traceback

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from obsauto import config as config_module, gui, hotkey

hotkey.register = lambda *a, **k: None
gui.ensure_obs_running = lambda *a, **k: None
config_module.save_config = lambda *a, **k: None

from obsauto.classifier import Classifier
from obsauto.config import load_config
from obsauto.gui import AppWindow

# One clip in a folder of our own: a fresh PC has no recording folder yet, and
# a real one can take longer to scan than this test waits.
_root = tempfile.mkdtemp(prefix="nebula-list-views-")
os.makedirs(os.path.join(_root, "Some Game"))
with open(os.path.join(_root, "Some Game", "2026-07-23 21-14-02.mkv"), "wb") as _f:
    _f.write(b"x" * 4096)
app = AppWindow(dict(load_config(), recording_root=_root), Classifier(),
                on_close_to_tray=lambda: None)
app.root.withdraw()

callback_errors = []
app.root.report_callback_exception = lambda t, v, tb: callback_errors.append(
    "".join(traceback.format_exception(t, v, tb))
)

captured = {}
results = []


def check(name, passed, detail=""):
    results.append((name, bool(passed), str(detail)))


def labels(frame):
    """Every text label currently rendered inside a scroll list.

    Walks the whole subtree: a v3 clip row nests its title and relative path
    inside a sub-frame, so a one-level scan misses exactly the text that
    identifies the row.
    """
    found = []

    def walk(widget):
        try:
            text = widget.cget("text")
        except Exception:
            text = None
        if text:
            found.append(text)
        for child in widget.winfo_children():
            walk(child)

    for child in frame.winfo_children():
        walk(child)
    return found


def open_clips():
    app._show_view("clips")
    app.root.after(2000, capture_clips)


def capture_clips():
    captured["clips"] = labels(app._rec_list)
    app._show_view("games")
    app.root.after(1500, capture_games)


def capture_games():
    captured["games"] = labels(app._games_list)
    app.root.quit()


app.root.after(50, open_clips)
app.root.after(15000, app.root.quit)  # safety net
app.root.mainloop()

rec = captured.get("clips", [])
games = captured.get("games", [])

check("clips list resolved", rec and not any("Scanning" in r for r in rec),
      f"{len(rec)} labels")
# v3 lists the clips themselves, not per-game folders. Each row carries a
# relative path like "Game/2026-07-23 21-14-02.mkv". Either real rows or the
# min-clip note as the empty state - never a stuck spinner.
check("clips shows rows or the min-clip empty state",
      any("/" in r for r in rec) or any("min_clip_seconds" in r for r in rec),
      rec[0][:60] if rec else "(nothing)")
check("games list resolved", bool(games), f"{len(games)} labels")
check("games shows entries or an empty state",
      any("Nothing classified" in g for g in games) or len(games) >= 2,
      games[0][:60] if games else "(nothing)")
check("no callback exceptions", not callback_errors,
      callback_errors[0].strip().splitlines()[-1] if callback_errors else "clean")

passed_all = all(p for _, p, _ in results)
for name, passed, detail in results:
    print(f"{'PASS' if passed else 'FAIL'}  {name:<44} {detail}")
print(f"\n{'ALL PASS' if passed_all else 'FAILURES PRESENT'} ({len(results)} checks)")

app.root.destroy()
sys.exit(0 if passed_all else 1)
