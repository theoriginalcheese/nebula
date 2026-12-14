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
CS2_WINDOW = "Counter-Strike 2:SDL_app:cs2.exe"
CS2_WINDOW_SETTINGS = {"window": CS2_WINDOW, "method": 2, "priority": 2}


def check(name, passed, detail=""):
    (PASS if passed else FAIL).append(name)
    if not passed:
        print("  FAIL %s %s" % (name, detail))


def test_plan_parks_cs2_once_and_films_its_window():
    first = plan_capture_sources("cs2.exe", CS2_WINDOW, "window")
    check("cs2 leaves game capture", first["game_enabled"] is False)
    check("cs2 parks a live hook on hotkey",
          first["game_settings"] == {"capture_mode": "hotkey"})
    check("cs2 is filmed by window capture",
          first["window_enabled"] is True)
    check("window capture uses WGC matched by exe",
          first["window_settings"] == CS2_WINDOW_SETTINGS)
    again = plan_capture_sources(r"C:\games\cs2.exe", CS2_WINDOW, "hotkey")
    check("a second hotkey write is not sent", again["game_settings"] is None)
    check("window capture stays on while parked", again["window_enabled"] is True)


def test_plan_parks_roblox_and_films_its_window():
    window = "Roblox:WINDOWSCLIENT:RobloxPlayerBeta.exe"
    first = plan_capture_sources("RobloxPlayerBeta.exe", window, "window")
    check("roblox leaves game capture", first["game_enabled"] is False)
    check("roblox parks a live hook on hotkey",
          first["game_settings"] == {"capture_mode": "hotkey"})
    check("roblox is filmed by window capture",
          first["window_enabled"] is True)
    check("roblox window capture uses WGC matched by exe",
          first["window_settings"] == {
              "window": window, "method": 2, "priority": 2,
          })
    again = plan_capture_sources(r"C:\games\RobloxPlayerBeta.exe", window, "hotkey")
    check("roblox is not given a second hotkey write", again["game_settings"] is None)


def test_plan_keeps_other_games_on_the_hook():
    window = "Zenless Zone Zero:UnityWndClass:ZenlessZoneZero.exe"
    plan = plan_capture_sources("ZenlessZoneZero.exe", window, "hotkey")
    check("other games stay on game capture",
          plan["game_enabled"] is True and plan["blocked"] is False)
    check("other games are pointed at their window",
          plan["game_settings"] == {"capture_mode": "window", "window": window,
                                    "capture_audio": True})
    check("window capture is hidden for other games",
          plan["window_enabled"] is False and plan["window_settings"] is None)


class FakeOBS:
    def __init__(self, mode):
        self.mode = mode
        self.calls = []
        self.inputs = [{"inputName": "Game Capture (Auto)"}]
        self.items = [
            {"sourceName": "Display Capture", "sceneItemId": 26,
             "inputKind": "monitor_capture", "sceneItemEnabled": True},
            {"sourceName": "Game Capture (Auto)", "sceneItemId": 40,
             "inputKind": "game_capture", "sceneItemEnabled": False},
        ]
        self.settings = {}

    def get_input_settings(self, name):
        self.calls.append(("get", name))
        if name == "Game Capture (Auto)":
            return {"capture_mode": self.mode}
        return dict(self.settings.get(name, {}))

    def get_current_program_scene(self):
        return "Scene"

    def get_scene_item_list(self, _scene):
        return [dict(i) for i in self.items]

    def get_input_list(self):
        return list(self.inputs)

    def set_input_settings(self, name, settings, overlay=True):
        self.calls.append(("set", name, dict(settings)))
        self.settings.setdefault(name, {}).update(settings)
        if name == "Game Capture (Auto)" and "capture_mode" in settings:
            self.mode = settings["capture_mode"]

    def set_scene_item_enabled(self, scene, item_id, enabled):
        self.calls.append(("enable", scene, item_id, enabled))
        for item in self.items:
            if item["sceneItemId"] == item_id:
                item["sceneItemEnabled"] = enabled

    def create_input(self, scene, name, kind, settings):
        self.calls.append(("create", scene, name, kind, dict(settings)))
        self.inputs.append({"inputName": name})
        self.settings[name] = dict(settings)
        self.items.append({"sourceName": name, "sceneItemId": 50,
                           "inputKind": kind, "sceneItemEnabled": True})


def _host(obs):
    host = Monitor.__new__(Monitor)
    host.obs = obs
    host.logged = []
    host.log = host.logged.append
    host._hidden_display = []
    return host


def _retarget(obs, exe, host=None):
    host = host or _host(obs)
    path = r"D:\games\%s" % exe
    mon.list_visible_windows = lambda: [
        (1, path, exe, "Counter-Strike 2", "SDL_app"),
    ]
    host._retarget_game_capture(path)
    return host


def test_retarget_parks_the_hook_and_shows_the_window():
    obs = FakeOBS("window")
    host = _retarget(obs, "cs2.exe")
    sets = [c for c in obs.calls if c[0] == "set"]
    check("hook is parked",
          ("set", "Game Capture (Auto)", {"capture_mode": "hotkey"}) in sets)
    check("game capture is switched off",
          ("enable", "Scene", 40, False) in obs.calls)
    created = [c for c in obs.calls
               if c[0] == "create" and c[2] == "Window Capture (Auto)"]
    check("window capture is added with WGC settings",
          created and created[0][4] == CS2_WINDOW_SETTINGS)
    check("the monitor is not switched on",
          ("enable", "Scene", 26, True) not in obs.calls)
    park = obs.calls.index(("set", "Game Capture (Auto)", {"capture_mode": "hotkey"}))
    made = obs.calls.index(created[0]) if created else -1
    check("the hook is parked before the window is shown", park < made)
    check("the switch is logged",
          any("cs2.exe" in line and "window" in line for line in host.logged))

    obs2 = FakeOBS("hotkey")
    obs2.inputs.append({"inputName": "Window Capture (Auto)"})
    obs2.items.append({"sourceName": "Window Capture (Auto)", "sceneItemId": 50,
                       "inputKind": "window_capture", "sceneItemEnabled": False})
    _retarget(obs2, "cs2.exe")
    check("an already-parked source is not set to hotkey again",
          not any(c[0] == "set" and c[1] == "Game Capture (Auto)" for c in obs2.calls))
    check("an existing window source is re-aimed",
          ("set", "Window Capture (Auto)", CS2_WINDOW_SETTINGS) in obs2.calls)
    check("an existing window source is switched on",
          ("enable", "Scene", 50, True) in obs2.calls)


def test_poll_does_not_rewrite_an_aimed_window():
    obs = FakeOBS("window")
    host = _retarget(obs, "cs2.exe")
    host._recording_target = (1, "cs2.exe", "Counter-Strike 2", r"V:\cs2")
    mon._process_info = lambda pid: (r"D:\games\cs2.exe", "cs2.exe")
    check("the window source counts as aimed at cs2",
          host._capture_aimed_at() == "cs2.exe")
    before = len(obs.calls)
    host._follow_recorded_game()
    host._follow_recorded_game()
    rewrites = [c for c in obs.calls[before:] if c[0] in ("set", "create", "enable")]
    check("polling does not rewrite capture settings", not rewrites, rewrites)


def test_monitor_alone_is_retargeted_to_the_window():
    obs = FakeOBS("hotkey")
    host = _host(obs)
    host._recording_target = (1, "cs2.exe", "Counter-Strike 2", r"V:\cs2")
    mon._process_info = lambda pid: (r"D:\games\cs2.exe", "cs2.exe")
    mon.list_visible_windows = lambda: [
        (1, r"D:\games\cs2.exe", "cs2.exe", "Counter-Strike 2", "SDL_app"),
    ]
    check("display capture alone is not aimed at cs2",
          host._capture_aimed_at() == "monitor")
    host._follow_recorded_game()
    check("the poll moves cs2 onto window capture",
          host._capture_aimed_at() == "cs2.exe")


LICHII_TITLE = ("Lichii | build-650 | Clang 22.1.8 | Splatoon Raiders (64-bit)"
                " | 1.1.0 | Nvidia")


def test_emulators_are_filmed_through_their_window():
    window = LICHII_TITLE + ":Qt683QWindowIcon:lichii.exe"
    plan = plan_capture_sources(r"D:\Games\Lichii\lichii.exe", window, "window")
    check("an emulator is not hooked", plan["blocked"] is True
          and plan["game_enabled"] is False)
    check("an emulator gets window capture", plan["window_enabled"] is True
          and plan["window_settings"]["window"] == window)


def test_hooked_black_lichii_moves_to_its_window():
    """00:47 live state: Game Capture on and aimed at Lichii (black, no
    hook), Window Capture still on and aimed at the closed Roblox."""
    class LiveOBS(FakeOBS):
        def get_input_settings(self, name):
            self.calls.append(("get", name))
            if name == "Game Capture (Auto)":
                return {"capture_mode": self.mode,
                        "window": LICHII_TITLE + ":Qt683QWindowIcon:lichii.exe"}
            return dict(self.settings.get(name, {}))

    obs = LiveOBS("window")
    obs.items[0]["sceneItemEnabled"] = False
    obs.items[1]["sceneItemEnabled"] = True
    obs.inputs.append({"inputName": "Window Capture (Auto)"})
    obs.items.append({"sourceName": "Window Capture (Auto)", "sceneItemId": 50,
                      "inputKind": "window_capture", "sceneItemEnabled": True})
    obs.settings["Window Capture (Auto)"] = {
        "window": "Roblox:WINDOWSCLIENT:RobloxPlayerBeta.exe"}
    host = _host(obs)
    path = r"D:\Games\Lichii\lichii.exe"
    host._recording_target = (7, "lichii.exe", "Splatoon Raiders", r"V:\s")
    mon._process_info = lambda pid: (path, "lichii.exe")
    mon.list_visible_windows = lambda: [
        (7, path, "lichii.exe", LICHII_TITLE, "Qt683QWindowIcon")]
    host._follow_recorded_game()
    check("game capture is switched off for Lichii",
          ("enable", "Scene", 40, False) in obs.calls)
    check("window capture is aimed at Lichii",
          obs.settings["Window Capture (Auto)"].get("window", "").endswith(
              ":lichii.exe"), obs.settings["Window Capture (Auto)"])
    before = len(obs.calls)
    host._follow_recorded_game()
    check("once right, the poll leaves it alone",
          not [c for c in obs.calls[before:] if c[0] in ("set", "create", "enable")])


def test_no_game_uses_the_desktop_camera():
    obs = FakeOBS("hotkey")
    obs.inputs.append({"inputName": "Window Capture (Auto)"})
    obs.items.append({"sourceName": "Window Capture (Auto)", "sceneItemId": 50,
                      "inputKind": "window_capture", "sceneItemEnabled": True})
    obs.items[0]["sceneItemEnabled"] = False
    host = _host(obs)
    host._hidden_display = [("Scene", 26)]
    host._show_desktop_camera()
    check("the desktop camera comes on",
          ("enable", "Scene", 26, True) in obs.calls)
    check("the closed game's window capture is taken off",
          ("enable", "Scene", 50, False) in obs.calls)
    check("game capture is not switched on",
          ("enable", "Scene", 40, True) not in obs.calls)
    check("the hook is not rewritten for the desktop",
          not any(c[0] == "set" for c in obs.calls))
    before = len(obs.calls)
    host._show_desktop_camera()
    check("the desktop is left alone once it is already showing",
          obs.calls[before:] == [])


def test_display_capture_is_hidden_for_cs2():
    obs = FakeOBS("hotkey")
    host = _retarget(obs, "cs2.exe")
    host._hide_display_capture()
    check("display capture is hidden while cs2 records",
          ("enable", "Scene", 26, False) in obs.calls)


def test_retarget_restores_game_capture_for_other_games():
    obs = FakeOBS("hotkey")
    obs.inputs.append({"inputName": "Window Capture (Auto)"})
    obs.items.append({"sourceName": "Window Capture (Auto)", "sceneItemId": 50,
                      "inputKind": "window_capture", "sceneItemEnabled": True})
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
