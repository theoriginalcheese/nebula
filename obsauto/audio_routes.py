"""Put each app on its own OBS audio track.

Track 1 is the game. Track 2 is the microphone. Track 3 is Discord.
Track 4 is music and the browser, which is the one to drop in an edit.
Brave stays muted so a tab cannot leak in. Desktop Audio is muted and
taken off every track, because it is the whole system mix and would
copy the game onto the other tracks.

The open recording is left running. A file OBS started with only track 1
still receives the mic and Discord on that track, so the rest of the
file does not lose them. The next file is the split one.

A new capture is created only while that process has an active audio
session (the same list as the volume mixer). An app that is open but
silent is not inspected.
"""

from __future__ import annotations

import json
import os

TRACK_COUNT = 6
GAME_TRACK = 1
MIC_TRACK = 2
DISCORD_TRACK = 3
MUSIC_TRACK = 4
# Bits 0-3: tracks 1 to 4. OBS stores this in RecTracks.
REC_TRACKS = "15"

OWN_TRACK = {
    "game": GAME_TRACK,
    "mic": MIC_TRACK,
    "discord": DISCORD_TRACK,
    "music": MUSIC_TRACK,
    "browser": MUSIC_TRACK,
}

BROWSERS = ("brave.exe", "chrome.exe", "msedge.exe", "firefox.exe", "opera.exe")
MUSIC_EXES = ("spotify.exe",)
# A capture of these would loop OBS, copy the system mixer, or double
# the game. They are not apps we file onto a track.
SKIP_EXES = (
    "audiodg.exe", "system", "svchost.exe", "dwm.exe",
    "obs.exe", "obs64.exe", "obs-browser.exe",
)
SOURCE_NAMES = {
    "brave.exe": "Brave",
    "chrome.exe": "Chrome",
    "msedge.exe": "Edge",
    "firefox.exe": "Firefox",
    "opera.exe": "Opera",
    "spotify.exe": "Spotify",
    "discord.exe": "discord",
    "rustcord.exe": "discord",
}
# WASAPI AudioSessionState.Active. Inactive and expired sessions are
# apps that are open but not playing, and they are left alone.
SESSION_ACTIVE = 1

# Match the executable, so a changing window title does not drop the capture.
MATCH_EXE = 2

_open_file_is_single_track = None
# None reads APP_DIR. "" turns persistence off (tests).
_latch_file = None


def _reset_for_tests():
    global _open_file_is_single_track, _latch_file
    _open_file_is_single_track = None
    _latch_file = ""


def _latch_path():
    if _latch_file == "":
        return ""
    if _latch_file:
        return _latch_file
    from .paths import APP_DIR
    return os.path.join(APP_DIR, "audio_route_latch.json")


def _read_saved_latch():
    path = _latch_path()
    if not path or not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return None
    if isinstance(data, dict) and "single_track" in data:
        return bool(data["single_track"])
    return None


def _write_saved_latch(value):
    path = _latch_path()
    if not path:
        return
    try:
        folder = os.path.dirname(path)
        if folder:
            os.makedirs(folder, exist_ok=True)
        temporary = path + ".tmp"
        with open(temporary, "w", encoding="utf-8") as handle:
            json.dump({"single_track": bool(value)}, handle)
        os.replace(temporary, path)
    except OSError:
        return


def exe_of(window):
    """The executable from an OBS ``Title:Class:Exe`` window id."""
    if not window:
        return ""
    parts = []
    buf = []
    i = 0
    while i < len(window):
        if window.startswith("#3A", i):
            buf.append(":")
            i += 3
        elif window.startswith("#23", i):
            buf.append("#")
            i += 3
        elif window[i] == ":":
            parts.append("".join(buf))
            buf = []
            i += 1
        else:
            buf.append(window[i])
            i += 1
    parts.append("".join(buf))
    if len(parts) >= 3:
        return parts[-1]
    return ""


def session_is_playing(state):
    """True only for an active mixer session. Silent and expired are not."""
    try:
        return int(state) == SESSION_ACTIVE
    except (TypeError, ValueError):
        return False


def _is_brave(item):
    exe = exe_of(item.get("window") or "").casefold()
    name = (item.get("name") or "").casefold()
    return exe == "brave.exe" or name == "brave"


def classify(item, game_exes=(), hooked_exes=()):
    """``game``, ``mic``, ``discord``, ``music``, ``browser``, ``desktop``,
    ``blocked``, or None.

    Only audio source kinds are classified. A window capture of a browser
    is video, and a name that merely contains "edge" is not a browser.
    ``game_exes`` are games and belong on the game track. ``hooked_exes``
    are already recorded by Game Capture, so a second process capture of
    the same exe is muted.
    """
    kind = item.get("kind") or ""
    name = (item.get("name") or "").casefold()
    exe = exe_of(item.get("window") or "").casefold()
    if "wasapi_output_capture" in kind or name == "desktop audio":
        return "desktop"
    if "wasapi_input_capture" in kind:
        return "mic"
    if "game_capture" in kind:
        if item.get("capture_audio") is True:
            return "game"
        return None
    if "wasapi_process_output_capture" not in kind:
        return None
    if exe in SKIP_EXES:
        return "blocked"
    if exe == "brave.exe" or name == "brave":
        return "browser"
    if exe in BROWSERS:
        return "browser"
    if exe in MUSIC_EXES or name == "spotify":
        return "music"
    if exe in ("discord.exe", "rustcord.exe") or name in ("discord", "rustcord"):
        return "discord"
    if exe in hooked_exes:
        return "blocked"
    if exe in game_exes:
        return "game"
    if exe:
        return "music"
    return None


def track_map(numbers):
    chosen = set(numbers)
    return {str(index): index in chosen for index in range(1, TRACK_COUNT + 1)}


def _wanted_tracks(category, keep_on_mix):
    if category in ("desktop", "blocked"):
        return track_map(())
    track = OWN_TRACK.get(category)
    if track is None:
        return None
    numbers = {track}
    # This file can only store track 1. Keep the mic and Discord there
    # until it ends, and nowhere else.
    if keep_on_mix and category in ("mic", "discord"):
        numbers.add(GAME_TRACK)
    return track_map(numbers)


def _same_tracks(current, wanted):
    if not isinstance(current, dict):
        return False
    for index in range(1, TRACK_COUNT + 1):
        key = str(index)
        if bool(current.get(key)) != bool(wanted.get(key)):
            return False
    return True


def plan(inputs, keep_on_mix=False, game_exes=(), hooked_exes=()):
    """Changes for sources that already exist. Mute is only set when this
    module owns it: browsers and Desktop Audio stay muted, music stays open.
    Microphone mute belongs to ``mic_policy``.
    """
    actions = []
    for item in inputs or []:
        category = classify(item, game_exes, hooked_exes)
        if category is None:
            continue
        action = {"name": item.get("name") or "", "category": category}
        wanted = _wanted_tracks(category, keep_on_mix)
        if wanted is not None and not _same_tracks(item.get("tracks"), wanted):
            action["tracks"] = wanted
        muted = item.get("muted")
        if category == "blocked" or _is_brave(item):
            if muted is not True:
                action["muted"] = True
        elif category == "desktop" and muted is True:
            # Kept out of the file by having no track. The red mute
            # button made the whole mixer look shut.
            action["muted"] = False
        elif category == "music" and muted is True:
            action["muted"] = False
        elif category == "game" and muted is True:
            action["muted"] = False
        if len(action) > 2:
            actions.append(action)
    return actions


def _source_name(exe):
    known = SOURCE_NAMES.get(exe)
    if known:
        return known
    stem = exe[:-4] if exe.endswith(".exe") else exe
    if not stem:
        return ""
    return stem[:1].upper() + stem[1:]


def _window_class(exe):
    if exe == "firefox.exe":
        return "MozillaWindowClass"
    if exe == "rustcord.exe":
        return "Window Class"
    return "Chrome_WidgetWin_1"


def captures_to_add(inputs, playing, game_exes=(), required=()):
    """Captures for apps that are playing audio and do not already have one.

    ``playing`` is executable names from active mixer sessions. An app
    that is open but silent is not in that list, so it is not added.
    ``required`` is the game being recorded. It is added even when the
    mixer is empty, because a parked game hook has no other route for
    its sound.
    """
    have_exe = set()
    have_name = set()
    for item in inputs or []:
        kind = item.get("kind") or ""
        exe = exe_of(item.get("window") or "").casefold()
        # A Game Capture window is not that game's process-audio route.
        if exe and "wasapi_process_output_capture" in kind:
            have_exe.add(exe)
        have_name.add((item.get("name") or "").casefold())
    skip = {exe.casefold() for exe in game_exes} | set(SKIP_EXES)
    found = []
    for raw in playing or []:
        exe = (raw or "").casefold()
        if not exe or exe in skip or exe in have_exe:
            continue
        name = _source_name(exe)
        if not name or name.casefold() in have_name:
            continue
        found.append({
            "name": name,
            "exe": exe,
            "title": name,
            "cls": _window_class(exe),
        })
        have_exe.add(exe)
        have_name.add(name.casefold())
    for raw in required or ():
        exe = (raw or "").casefold()
        if not exe or exe in have_exe or exe in SKIP_EXES:
            continue
        name = _source_name(exe)
        if not name or name.casefold() in have_name:
            continue
        found.append({
            "name": name,
            "exe": exe,
            "title": name,
            "cls": _window_class(exe),
        })
        have_exe.add(exe)
        have_name.add(name.casefold())
    return found


def _note_recording(active, mask):
    """True when the file already open can only store track 1.

    The profile is widened while that file is still open, so a later
    process cannot tell from RecTracks alone. The latch file remembers.
    """
    global _open_file_is_single_track
    if _open_file_is_single_track is None:
        saved = _read_saved_latch() if active else None
        # Only a remembered "this file is single-track" wins. A false
        # latch just means the previous file ended.
        if saved is True:
            _open_file_is_single_track = True
        elif not active:
            _open_file_is_single_track = False
        else:
            try:
                value = int(mask)
            except (TypeError, ValueError):
                value = 1
            _open_file_is_single_track = value & 14 == 0
    elif not active:
        # The next file has to be judged from its own track count.
        _open_file_is_single_track = None
        _write_saved_latch(False)
        return False
    _write_saved_latch(bool(_open_file_is_single_track))
    return bool(_open_file_is_single_track)


def playing_exes():
    """Executables with an active mixer session. Silent apps are absent."""
    try:
        import comtypes
        from pycaw.pycaw import AudioUtilities
    except Exception:
        return []
    try:
        comtypes.CoInitialize()
    except Exception:
        pass
    try:
        sessions = AudioUtilities.GetAllSessions()
    except Exception:
        return []
    found = []
    seen = set()
    for session in sessions:
        proc = session.Process
        if not proc or not session_is_playing(getattr(session, "State", None)):
            continue
        try:
            exe = (proc.name() or "").casefold()
        except Exception:
            continue
        if not exe or exe in seen or exe in SKIP_EXES:
            continue
        seen.add(exe)
        found.append(exe)
    return found


def _read_inputs(obs):
    found = []
    for item in obs.get_input_list() or []:
        name = item.get("inputName") or ""
        kind = item.get("inputKind") or ""
        if not name or not _kind_has_audio(kind):
            continue
        try:
            settings = (obs.call("GetInputSettings", {"inputName": name}) or {})
            settings = settings.get("inputSettings") or {}
        except Exception:
            settings = {}
        try:
            mute = obs.call("GetInputMute", {"inputName": name}) or {}
            muted = bool(mute.get("inputMuted"))
        except Exception:
            muted = None
        try:
            tracks = obs.call("GetInputAudioTracks", {"inputName": name}) or {}
            tracks = tracks.get("inputAudioTracks")
        except Exception:
            tracks = None
        if tracks is None and muted is None:
            continue
        found.append({
            "name": name,
            "kind": item.get("inputKind") or "",
            "window": settings.get("window") or "",
            "capture_mode": settings.get("capture_mode") or "",
            "capture_audio": settings.get("capture_audio"),
            "muted": muted,
            "tracks": tracks,
        })
    return found


def _kind_has_audio(kind):
    return (
        "wasapi_" in kind
        or "game_capture" in kind
    )


def _added_category(exe):
    exe = (exe or "").casefold()
    if exe in BROWSERS:
        return "browser"
    if exe in MUSIC_EXES:
        return "music"
    if exe in ("discord.exe", "rustcord.exe"):
        return "discord"
    return exe


def _track_label(category):
    return {
        "game": "track 1 (game)",
        "mic": "track 2 (microphone)",
        "discord": "track 3 (discord)",
        "music": "track 4 (music)",
        "browser": "track 4 (music)",
        "desktop": "no track",
        "blocked": "no track",
    }.get(category, category)


def _game_exes(inputs):
    found = set()
    for item in inputs or []:
        if "game_capture" not in (item.get("kind") or ""):
            continue
        exe = exe_of(item.get("window") or "").casefold()
        if exe:
            found.add(exe)
    return found


def _known_game_exes():
    """Executable names Nebula already classifies as games."""
    try:
        from .paths import APP_DIR
        with open(os.path.join(APP_DIR, "games.json"), encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return set()
    return {(name or "").casefold() for name in (data.get("games") or {})}


def _hooked_exes(inputs):
    """Games whose Game Capture hook is actually taking their audio."""
    found = set()
    for item in inputs or []:
        if "game_capture" not in (item.get("kind") or ""):
            continue
        if (item.get("capture_mode") or "") == "hotkey":
            continue
        if item.get("capture_audio") is not True:
            continue
        exe = exe_of(item.get("window") or "").casefold()
        if exe:
            found.add(exe)
    return found


def enforce(obs, playing=None, required_exes=(), record_status=None):
    """Create missing captures and apply `plan`. Does not stop the recording.

    ``playing`` overrides the mixer list. None reads the live sessions.
    ``required_exes`` is the game currently being recorded. It gets a
    process capture on the game track even when Game Capture is parked.
    """
    status = record_status if isinstance(record_status, dict) else obs.get_record_status() or {}
    mask = _recorded_mask(obs)
    keep_on_mix = _note_recording(bool(status.get("outputActive")), mask)
    notes = []
    if int(mask) & 15 != 15:
        _enable_four_tracks(obs)
        notes.append("Next recording writes game, mic, Discord and music as four tracks.")

    if playing is None:
        playing = playing_exes()
    scene = _program_scene(obs)
    inputs = _read_inputs(obs)
    hooked = _hooked_exes(inputs)
    games = _known_game_exes() | {(exe or "").casefold() for exe in required_exes}
    added = False
    for spec in captures_to_add(
            inputs, playing, _game_exes(inputs), required_exes):
        if not scene:
            break
        from .window_id import encode_obs_window_id
        window = encode_obs_window_id(spec["title"], spec["cls"], spec["exe"])
        try:
            obs.create_input(scene, spec["name"], "wasapi_process_output_capture", {
                "window": window,
                "priority": MATCH_EXE,
            })
        except Exception:
            continue
        added = True
        notes.append("Added %s — %s." % (
            spec["name"], _track_label(_added_category(spec["exe"]))))
    if added:
        inputs = _read_inputs(obs)

    for action in plan(inputs, keep_on_mix, games - hooked, hooked):
        name = action["name"]
        if action.get("tracks") is not None:
            obs.call("SetInputAudioTracks", {
                "inputName": name,
                "inputAudioTracks": action["tracks"],
            })
            notes.append("Pointed %s at %s." % (name, _track_label(action["category"])))
        if "muted" in action:
            obs.call("SetInputMute", {
                "inputName": name,
                "inputMuted": bool(action["muted"]),
            })
            if action["muted"] and action["category"] == "browser":
                notes.append("Muted %s — browser stays off the recording." % name)
            elif action["muted"] and action["category"] == "blocked":
                notes.append("Muted %s — the game capture already records it." % name)
            elif action["muted"]:
                notes.append("Muted %s — it was mixing every app together." % name)
            elif action["category"] == "desktop":
                notes.append("Opened %s — it is not on a recorded track." % name)
            else:
                notes.append("Opened %s on the music track." % name)
    return notes


def _program_scene(obs):
    # The recording scene, not the idle picture (see obsauto/idle_scene.py).
    getter = getattr(obs, "get_current_program_scene", None)
    if callable(getter):
        try:
            return getter() or ""
        except Exception:
            return ""
    try:
        got = obs.call("GetCurrentProgramScene") or {}
    except Exception:
        return ""
    return got.get("sceneName") or got.get("currentProgramSceneName") or ""


def _recorded_mask(obs):
    try:
        got = obs.call("GetProfileParameter", {
            "parameterCategory": "SimpleOutput",
            "parameterName": "RecTracks",
        }) or {}
    except Exception:
        return 1
    raw = got.get("parameterValue")
    if raw in (None, ""):
        raw = got.get("defaultParameterValue") or "1"
    try:
        return int(raw)
    except (TypeError, ValueError):
        return 1


def _enable_four_tracks(obs):
    for category in ("SimpleOutput", "AdvOut"):
        obs.call("SetProfileParameter", {
            "parameterCategory": category,
            "parameterName": "RecTracks",
            "parameterValue": REC_TRACKS,
        })
