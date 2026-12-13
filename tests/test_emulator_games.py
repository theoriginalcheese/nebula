"""An emulator is recorded as the game it runs, never as itself.

No window, no OBS, no footage. The Monitor is real; windows are faked.

    python tests/test_emulator_games.py
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from obsauto import emulators
from obsauto import monitor as mon

PASS, FAIL = [], []


def check(name, ok, detail=""):
    (PASS if ok else FAIL).append(name)
    print("%-5s %s %s" % ("PASS" if ok else "FAIL", name, detail))


LICHII_EXE = r"D:\Games\Lichii\lichii.exe"
IDLE = "Lichii | build-650 | Clang 22.1.8"
ZA = ("Lichii | build-650 | Clang 22.1.8 | Pokemon Legends Z-A Switch 2 "
      "Edition (64-bit) | 6.0.0 | NVIDIA GeForce RTX 5090 | Vulkan")
VIOLET = ("Lichii | build-650 | Clang 22.1.8 | Pokemon Violet (64-bit) | "
          "3.0.0 | NVIDIA GeForce RTX 5090 | Vulkan")


def lichii(title):
    return (50, LICHII_EXE, "lichii.exe", title, "Qt683QWindowIcon")


# --- title parsing ---------------------------------------------------------
check("idle title has no game", emulators.game_from_title(IDLE) is None)
check("Z-A title names the game",
      emulators.game_from_title(ZA) == "Pokemon Legends Z-A Switch 2 Edition",
      repr(emulators.game_from_title(ZA)))
check("32-bit game segment",
      emulators.game_from_title("yuzu 1734 | Mario Kart 8 Deluxe (32-bit) | 1.0")
      == "Mario Kart 8 Deluxe")
check("empty title", emulators.game_from_title("") is None)
check("lichii.exe is an emulator", emulators.is_emulator("Lichii.exe"))


# --- monitor ---------------------------------------------------------------
class Classifier:
    """Says lichii.exe is a game, as if someone had answered the prompt
    'yes' earlier: the title must still win."""

    def __init__(self):
        self.asked = []

    def classify(self, path, name):
        base = os.path.basename(path or "").lower()
        if base == "lichii.exe":
            return "game", "Lichii"
        return "unknown", None

    peek = classify

    def queue_for_manual_review(self, basename):
        self.asked.append(basename)
        return False

    def snapshot(self):
        return {"games": {}}


class World:
    def __init__(self):
        self.fg = None
        self.visible = []

    def install(self):
        self._orig = (mon.get_foreground_window_info, mon.list_visible_windows,
                      mon._process_info, mon.app_icons.remember)
        mon.get_foreground_window_info = lambda: self.fg
        mon.list_visible_windows = lambda: list(self.visible)
        mon._process_info = self.process_info
        mon.app_icons.remember = lambda *a, **k: None

    def restore(self):
        (mon.get_foreground_window_info, mon.list_visible_windows,
         mon._process_info, mon.app_icons.remember) = self._orig

    def process_info(self, pid):
        for w in self.visible:
            if w[0] == pid:
                return w[1], w[2]
        return None, None

    def show(self, window):
        self.fg = window
        self.visible = [window]


world = World()
world.install()
try:
    classifier = Classifier()
    root = tempfile.mkdtemp(prefix="nebula-emu-")
    m = mon.Monitor(object(), classifier, {"recording_root": root})
    m._recording_gate_open = lambda basename: True
    m._scene_display_hint = lambda: None

    world.show(lichii(IDLE))
    check("idle Lichii is not a game", m._find_new_game_target() is None)
    check("idle Lichii is never asked about", classifier.asked == [],
          repr(classifier.asked))

    world.show(lichii(ZA))
    target = m._find_new_game_target()
    check("Z-A found as its own game",
          target is not None
          and target[2] == "Pokemon Legends Z-A Switch 2 Edition",
          repr(target))
    check("Z-A gets its own folder",
          target is not None and target[3].endswith(
              "Pokemon Legends Z-A Switch 2 Edition"), repr(target))

    m._recording_target = target
    check("Z-A still running while its title is up",
          m._current_target_still_running())

    clock = [1000.0]
    real_monotonic = mon.time.monotonic
    mon.time.monotonic = lambda: clock[0]
    try:
        world.show(lichii(IDLE))
        check("a title blink does not end the recording",
              m._current_target_still_running())
        clock[0] += 5
        check("still held 5 s into the blink",
              m._current_target_still_running())
        world.show(lichii(ZA))
        check("title back: still the same recording",
              m._current_target_still_running())
        world.show(lichii(VIOLET))
        clock[0] += 1
        check("new game: held during the grace",
              m._current_target_still_running())
        clock[0] += m.EMULATOR_GRACE_S
        check("switching game ends the Z-A target after the grace",
              not m._current_target_still_running())
    finally:
        mon.time.monotonic = real_monotonic
    m._emu_gone = None
    nxt = m._find_new_game_target()
    check("Violet picked up next",
          nxt is not None and nxt[2] == "Pokemon Violet", repr(nxt))

    m._recording_target = nxt
    world.show(lichii(IDLE))
    m._emu_gone = (nxt, -1e9)
    check("back to the library ends the recording (after the grace)",
          not m._current_target_still_running())

    # Pause monitoring keeps the file; Quit stops it.
    class Obs:
        connected = True
    stops = []
    m.obs = Obs()
    m._stop_current_recording = lambda name: stops.append(name) or True
    m._recording_target = nxt
    m.stop(keep_recording=True)
    check("pause monitoring leaves the recording rolling", stops == [],
          repr(stops))
    m._recording_target = nxt
    m.stop()
    check("quit still stops it", stops == ["Pokemon Violet"], repr(stops))
    check("and nothing new is picked", m._find_new_game_target() is None)
finally:
    world.restore()

print("\n%d passed, %d failed" % (len(PASS), len(FAIL)))
sys.exit(1 if FAIL else 0)
