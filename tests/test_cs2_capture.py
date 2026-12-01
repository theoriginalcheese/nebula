"""cs2.exe must be recorded without OBS's graphics hook.

    python tests/test_cs2_capture.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import obsauto.monitor as mon
from obsauto.monitor import Monitor, plan_capture_sources

PASS = []
FAIL = []


def check(name, passed, detail=""):
    (PASS if passed else FAIL).append(name)
    if not passed:
        print("  FAIL %s %s" % (name, detail))


def test_plan_parks_cs2_once():
    window = "Counter-Strike 2:SDL_app:cs2.exe"
    first = plan_capture_sources("cs2.exe", window, "window")
    check("cs2 leaves game capture", first["game_enabled"] is False)
    check("cs2 parks a live hook on hotkey",
          first["game_settings"] == {"capture_mode": "hotkey"})
    check("cs2 shows window capture", first["window_enabled"] is True)
    check("cs2 uses graphics capture, not a hook",
          first["window_settings"]["method"] == 2
          and first["window_settings"]["window"] == window)
    again = plan_capture_sources(r"C:\games\cs2.exe", window, "hotkey")
    check("a second hotkey write is not sent", again["game_settings"] is None)
    check("window capture stays up while parked", again["window_enabled"] is True)


def test_plan_keeps_other_games_on_the_hook():
    window = "Zenless Zone Zero:UnityWndClass:ZenlessZoneZero.exe"
    plan = plan_capture_sources("ZenlessZoneZero.exe", window, "hotkey")
    check("other games stay on game capture",
          plan["game_enabled"] is True and plan["blocked"] is False)
    check("other games are pointed at their window",
          plan["game_settings"] == {"capture_mode": "window", "window": window})
    check("window capture is hidden for other games",
          plan["window_enabled"] is False and plan["window_settings"] is None)


class FakeOBS:
    def __init__(self, mode):
        self.mode = mode
        self.calls = []
        self.inputs = [{"inputName": "Game Capture (Auto)"}]
        self.items = [
            {"sourceName": "Game Capture (Auto)", "sceneItemId": 40},
        ]

    def get_input_settings(self, name):
        self.calls.append(("get", name))
        return {"capture_mode": self.mode}

    def get_current_program_scene(self):
        return "Scene"

    def get_scene_item_list(self, _scene):
        return list(self.items)

    def get_input_list(self):
        return list(self.inputs)

    def set_input_settings(self, name, settings, overlay=True):
        self.calls.append(("set", name, dict(settings)))
        if name == "Game Capture (Auto)" and "capture_mode" in settings:
            self.mode = settings["capture_mode"]

    def set_scene_item_enabled(self, scene, item_id, enabled):
        self.calls.append(("enable", scene, item_id, enabled))

    def create_input(self, scene, name, kind, settings):
        self.calls.append(("create", scene, name, kind))
        self.inputs.append({"inputName": name})
        self.items.append({"sourceName": name, "sceneItemId": 50})


def _retarget(obs, exe):
    host = Monitor.__new__(Monitor)
    host.obs = obs
    host.logged = []
    host.log = host.logged.append
    path = r"D:\games\%s" % exe
    mon.list_visible_windows = lambda: [
        (1, path, exe, "Counter-Strike 2", "SDL_app"),
    ]
    host._retarget_game_capture(path)
    return host


def test_retarget_stops_the_hook_before_showing_the_window():
    obs = FakeOBS("window")
    host = _retarget(obs, "cs2.exe")
    sets = [c for c in obs.calls if c[0] == "set"]
    check("hook is parked",
          ("set", "Game Capture (Auto)", {"capture_mode": "hotkey"}) in sets)
    check("game capture is switched off",
          ("enable", "Scene", 40, False) in obs.calls)
    check("window source is created",
          any(c[0] == "create" and c[2] == "Window Capture (Auto)" for c in obs.calls))
    check("window source is shown",
          ("enable", "Scene", 50, True) in obs.calls)
    park = obs.calls.index(("set", "Game Capture (Auto)", {"capture_mode": "hotkey"}))
    create = next(i for i, c in enumerate(obs.calls) if c[0] == "create")
    check("the hook is parked before window capture is added", park < create)
    check("the switch is logged",
          any("cs2.exe" in line and "window" in line for line in host.logged))

    obs2 = FakeOBS("hotkey")
    _retarget(obs2, "cs2.exe")
    check("an already-parked source is not set to hotkey again",
          not any(c[0] == "set" and c[1] == "Game Capture (Auto)" for c in obs2.calls))


def test_retarget_restores_game_capture_for_other_games():
    obs = FakeOBS("hotkey")
    obs.inputs.append({"inputName": "Window Capture (Auto)"})
    obs.items.append({"sourceName": "Window Capture (Auto)", "sceneItemId": 50})
    _retarget(obs, "ZenlessZoneZero.exe")
    check("game capture is switched back on",
          ("enable", "Scene", 40, True) in obs.calls)
    check("window capture is hidden again",
          ("enable", "Scene", 50, False) in obs.calls)
    check("game capture is pointed at the window",
          any(c[0] == "set" and c[1] == "Game Capture (Auto)"
              and c[2].get("capture_mode") == "window" for c in obs.calls))


def main():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in tests:
        try:
            fn()
        except Exception:
            check(fn.__name__, False, "raised")
            import traceback
            traceback.print_exc()
    print("%s (%d checks)" % ("ALL PASS" if not FAIL else "FAILED",
                               len(PASS) + len(FAIL)))
    for name in FAIL:
        print("  FAIL %s" % name)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
