"""Game, mic, Discord and music each have their own OBS track.

    python tests/test_audio_routes.py
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from obsauto import audio_routes as ar

results = []


def check(name, passed, detail=""):
    results.append((name, bool(passed), str(detail)))


def tracks_on(action):
    return {int(key) for key, on in (action.get("tracks") or {}).items() if on}


def run():
    window = "Home - Roblox - Brave:Chrome_WidgetWin_1:brave.exe"
    check("exe survives the colon encoding",
          ar.exe_of("Honkai#3A Star Rail:UnityWndClass:StarRail.exe") == "StarRail.exe")
    check("brave window exe", ar.exe_of(window) == "brave.exe")

    brave = {
        "name": "Brave", "kind": "wasapi_process_output_capture",
        "window": window, "muted": False,
        "tracks": ar.track_map(range(1, 7)),
    }
    spotify = {
        "name": "Spotify", "kind": "wasapi_process_output_capture",
        "window": "Spotify:Chrome_WidgetWin_1:Spotify.exe", "muted": True,
        "tracks": ar.track_map((1,)),
    }
    desktop = {
        "name": "Desktop Audio", "kind": "wasapi_output_capture",
        "window": "", "muted": False, "tracks": ar.track_map(range(1, 7)),
    }
    game = {
        "name": "Game Capture (Auto)", "kind": "game_capture",
        "window": "ZenlessZoneZero:UnityWndClass:ZenlessZoneZero.exe",
        "muted": False, "tracks": ar.track_map(range(1, 7)), "capture_audio": True,
    }
    mic = {
        "name": "mini mic", "kind": "wasapi_input_capture",
        "window": "", "muted": True, "tracks": ar.track_map(range(1, 7)),
    }
    discord = {
        "name": "discord", "kind": "wasapi_process_output_capture",
        "window": "Friends - Discord:Chrome_WidgetWin_1:Discord.exe",
        "muted": False, "tracks": ar.track_map(range(1, 7)),
    }
    inputs = [brave, spotify, desktop, game, mic, discord]

    split = {item["name"]: item for item in ar.plan(inputs, keep_on_mix=False)}
    check("brave is muted onto the music track only",
          tracks_on(split["Brave"]) == {4} and split["Brave"]["muted"] is True)
    check("spotify is opened onto the music track only",
          tracks_on(split["Spotify"]) == {4} and split["Spotify"]["muted"] is False)
    check("desktop is on no track and not muted",
          tracks_on(split["Desktop Audio"]) == set() and "muted" not in split["Desktop Audio"])
    desktop_red = dict(desktop, muted=True, tracks=ar.track_map(()))
    opened = ar.plan([desktop_red], False)
    check("a red desktop fader is opened",
          opened and opened[0].get("muted") is False and "tracks" not in opened[0])
    check("game stays on track 1 only", tracks_on(split["Game Capture (Auto)"]) == {1})
    check("the split does not touch the mic mute", "muted" not in split["mini mic"])
    check("mic is alone on track 2", tracks_on(split["mini mic"]) == {2})
    check("discord is alone on track 3", tracks_on(split["discord"]) == {3})
    rustcord = {
        "name": "Rustcord", "kind": "wasapi_process_output_capture",
        "window": "RustCord:Window Class:rustcord.exe", "muted": False,
        "tracks": ar.track_map(range(1, 7)),
    }
    check("rustcord is discord audio", ar.classify(rustcord) == "discord")
    rustcord_action = ar.plan([rustcord], False)[0]
    check("rustcord is alone on track 3", tracks_on(rustcord_action) == {3})

    held = {item["name"]: item for item in ar.plan(inputs, keep_on_mix=True)}
    check("an open single-track file keeps discord on track 1",
          tracks_on(held["discord"]) == {1, 3})
    check("an open single-track file keeps the mic on track 1",
          tracks_on(held["mini mic"]) == {1, 2})
    check("music stays off track 1 even during that file",
          1 not in tracks_on(held["Spotify"]))

    check("already-correct game is left alone",
          ar.plan([{**game, "tracks": ar.track_map((1,))}], False) == [])

    chrome = {
        "name": "Chrome", "kind": "wasapi_process_output_capture",
        "window": "YouTube:Chrome_WidgetWin_1:chrome.exe", "muted": False,
        "tracks": ar.track_map(range(1, 7)),
    }
    chrome_action = ar.plan([chrome], False)[0]
    check("chrome is on the music track and not muted",
          tracks_on(chrome_action) == {4} and "muted" not in chrome_action)
    notion = {
        "name": "Edge Case", "kind": "wasapi_process_output_capture",
        "window": "Edge Case:Chrome_WidgetWin_1:Notion.exe", "muted": False,
        "tracks": ar.track_map((4,)),
    }
    check("a name containing edge is not treated as the browser",
          ar.classify(notion) == "music")
    game_audio = {
        "name": "Cs2", "kind": "wasapi_process_output_capture",
        "window": "Counter-Strike 2:SDL_app:cs2.exe", "muted": True,
        "tracks": ar.track_map((4,)),
    }
    game_action = ar.plan([game_audio], False, game_exes={"cs2.exe"})[0]
    check("a game's own audio is on the game track and opened",
          tracks_on(game_action) == {1} and game_action.get("muted") is False)
    required = ar.captures_to_add([game], [], game_exes=set(), required=("cs2.exe",))
    check("the recorded game is added even when it is silent",
          [item["exe"] for item in required] == ["cs2.exe"])
    check("a silent video source is not an audio route",
          ar.classify({
              "name": "Brave window", "kind": "window_capture",
              "window": window, "capture_audio": None,
          }) is None)
    check("a game capture with audio off is left alone",
          ar.classify({**game, "capture_audio": False}) is None)
    check("only an active mixer session counts as playing",
          ar.session_is_playing(1) and not ar.session_is_playing(0))

    added = ar.captures_to_add(
        [discord, game],
        ["brave.exe", "zenlesszonezero.exe", "spotify.exe"],
        game_exes={"zenlesszonezero.exe"},
    )
    names = {item["name"] for item in added}
    check("a playing browser and spotify are added", names == {"Brave", "Spotify"})
    check("the game session is not given a second capture",
          all(item["exe"] != "zenlesszonezero.exe" for item in added))
    check("an existing discord capture is not duplicated",
          all(item["exe"] != "discord.exe" for item in added))
    check("a silent app is not added",
          ar.captures_to_add([discord, game], []) == [])

    ar._reset_for_tests()
    check("first look at a one-track recording keeps the mix",
          ar._note_recording(True, 1) is True)
    check("the latch survives the profile being widened",
          ar._note_recording(True, 15) is True)
    check("a stopped recording clears the latch",
          ar._note_recording(False, 15) is False)
    check("the next file, started with four tracks, is exclusive",
          ar._note_recording(True, 15) is False)
    ar._note_recording(False, 1)
    check("the next one-track file keeps the mic and discord on track 1",
          ar._note_recording(True, 1) is True)

    folder = tempfile.mkdtemp()
    ar._latch_file = os.path.join(folder, "audio_route_latch.json")
    ar._open_file_is_single_track = None
    with open(ar._latch_file, "w", encoding="utf-8") as handle:
        handle.write('{"single_track": true}')
    check("a saved latch keeps this file on track 1 after the profile widens",
          ar._note_recording(True, 15) is True)


if __name__ == "__main__":
    run()
    failed = 0
    for name, passed, detail in results:
        print("%s  %s%s" % ("ok  " if passed else "FAIL", name,
                            (" — " + detail) if detail and not passed else ""))
        failed += 0 if passed else 1
    print("%d/%d" % (len(results) - failed, len(results)))
    raise SystemExit(1 if failed else 0)
