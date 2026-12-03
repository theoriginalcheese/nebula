"""Nebula's OBS layout disables foreign captures and never removes them.

    python tests/test_obs_layout.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from obsauto.obs_layout import (
    STOP_KEY_LINE,
    captures_to_deactivate,
    missing_owned_sources,
    with_stop_hotkey,
)

PASS = []
FAIL = []


def check(name, passed, detail=""):
    (PASS if passed else FAIL).append(name)
    if not passed:
        print("  FAIL %s %s" % (name, detail))


def test_foreign_captures_are_deactivated_not_removed():
    items = [
        {"sourceName": "Display Capture", "sceneItemId": 1,
         "inputKind": "monitor_capture", "sceneItemEnabled": True},
        {"sourceName": "Game Capture", "sceneItemId": 2,
         "inputKind": "game_capture", "sceneItemEnabled": True},
        {"sourceName": "Old desktop", "sceneItemId": 3,
         "inputKind": "monitor_capture", "sceneItemEnabled": True},
        {"sourceName": "Mic", "sceneItemId": 4,
         "inputKind": "wasapi_input_capture", "sceneItemEnabled": True},
        {"sourceName": "Game Capture (Auto)", "sceneItemId": 5,
         "inputKind": "game_capture", "sceneItemEnabled": False},
        {"sourceName": "Already off", "sceneItemId": 6,
         "inputKind": "window_capture", "sceneItemEnabled": False},
    ]
    plan = captures_to_deactivate(items)
    check("the old game capture is switched off", (2, "Game Capture") in plan)
    check("the old desktop capture is switched off", (3, "Old desktop") in plan)
    check("nebula's sources are left to the monitor",
          all(item_id not in (1, 5) for item_id, _name in plan))
    check("the mic is not a picture source",
          all(item_id != 4 for item_id, _name in plan))
    check("an already inactive source is not touched",
          all(item_id != 6 for item_id, _name in plan))
    check("the plan has no delete",
          all(len(row) == 2 for row in plan))


def test_missing_sources_are_only_the_owned_three():
    check("a blank scene needs all three",
          missing_owned_sources([]) == [
              "Display Capture", "Game Capture (Auto)", "Window Capture (Auto)",
          ])
    check("present sources are not recreated",
          missing_owned_sources([
              {"inputName": "Display Capture"},
              {"inputName": "Game Capture (Auto)"},
              {"inputName": "Window Capture (Auto)"},
              {"inputName": "Game Capture"},
          ]) == [])


def test_stop_hotkey_keeps_the_rest_of_the_profile():
    original = (
        "[General]\n"
        "Name=Untitled\n"
        "\n"
        "[Hotkeys]\n"
        "OBSBasic.SaveReplayBuffer={\"bindings\":[]}\n"
        "OBSBasic.StartRecording={\"bindings\":[{\"key\":\"OBS_KEY_PRINT\"}]}\n"
        "\n"
        "[Video]\n"
        "BaseCX=1920\n"
    )
    updated = with_stop_hotkey(original)
    check("stop recording is End", STOP_KEY_LINE in updated)
    check("start recording was not rewritten",
          "OBSBasic.StartRecording=" in updated and "OBS_KEY_PRINT" in updated)
    check("the video section stays", "BaseCX=1920" in updated)
    check("writing it again changes nothing", with_stop_hotkey(updated) == updated)

    fresh = with_stop_hotkey("")
    check("a new profile grows a hotkey section",
          "[Hotkeys]" in fresh and STOP_KEY_LINE in fresh)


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
