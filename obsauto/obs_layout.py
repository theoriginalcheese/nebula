"""Apply Nebula's OBS layout onto whatever OBS is installed here.

Runs on connect, including after an update on another machine. Sources
Nebula does not own are switched off. Nothing is deleted: an old desktop
profile, scene collection, or capture source stays on disk and can be
turned back on by hand.
"""

from __future__ import annotations

import os

DISPLAY_CAPTURE = "Display Capture"
GAME_CAPTURE = "Game Capture (Auto)"
WINDOW_CAPTURE = "Window Capture (Auto)"
OWNED_CAPTURES = (DISPLAY_CAPTURE, GAME_CAPTURE, WINDOW_CAPTURE)

# Kinds that paint a picture. A leftover one of these covers Nebula's
# source or films a second monitor into the same scene.
CAPTURE_KINDS = frozenset({
    "game_capture",
    "window_capture",
    "monitor_capture",
})

# Stop Recording has no key. Nebula used to bind End here, and End was
# pressed by accident mid-game. Stopping is the dial menu's job now.
STOP_BINDING = '{"bindings":[]}'
STOP_KEY_LINE = 'OBSBasic.StopRecording=' + STOP_BINDING


def captures_to_deactivate(items):
    """Enabled capture items Nebula does not own.

    Returns ``(sceneItemId, sourceName)``. Callers disable those items.
    They do not remove them.
    """
    found = []
    for item in items or []:
        name = item.get("sourceName") or ""
        kind = item.get("inputKind") or ""
        if name in OWNED_CAPTURES or kind not in CAPTURE_KINDS:
            continue
        if not item.get("sceneItemEnabled", True):
            continue
        item_id = item.get("sceneItemId")
        if item_id is None:
            continue
        found.append((item_id, name))
    return found


def missing_owned_sources(inputs):
    """Owned source names that are not in the input list yet."""
    names = {item.get("inputName") for item in inputs or []}
    return [name for name in OWNED_CAPTURES if name not in names]


def without_stop_hotkey(text):
    """Take every key off Stop Recording. Every other hotkey line stays.

    The empty binding is written inside ``[Hotkeys]``, so the End key an
    older Nebula put there is gone. Running it twice changes nothing.
    """
    lines = (text or "").splitlines()
    out = []
    in_hotkeys = False
    replaced = False
    saw_hotkeys = False
    for line in lines:
        header = line.strip()
        if header.startswith("[") and header.endswith("]"):
            if in_hotkeys and not replaced:
                out.append(STOP_KEY_LINE)
                replaced = True
            in_hotkeys = header == "[Hotkeys]"
            saw_hotkeys = saw_hotkeys or in_hotkeys
            out.append(line)
            continue
        if in_hotkeys and line.startswith("OBSBasic.StopRecording="):
            out.append(STOP_KEY_LINE)
            replaced = True
            continue
        out.append(line)
    if in_hotkeys and not replaced:
        out.append(STOP_KEY_LINE)
    elif not saw_hotkeys:
        if out and out[-1] != "":
            out.append("")
        out.append("[Hotkeys]")
        out.append(STOP_KEY_LINE)
    body = "\n".join(out)
    if (text or "").endswith("\n") or not text:
        body += "\n"
    return body


def profile_ini_paths(config_dirs):
    """basic.ini for every profile under the given OBS config folders."""
    found = []
    for cfg in config_dirs or []:
        profiles = os.path.join(cfg, "basic", "profiles")
        if not os.path.isdir(profiles):
            continue
        for name in sorted(os.listdir(profiles)):
            ini = os.path.join(profiles, name, "basic.ini")
            if os.path.isfile(ini):
                found.append(ini)
    return found


def clear_stop_hotkey(config_dirs, log=lambda msg: None):
    """Clear the Stop Recording key in profile files. OBS must not be running.

    A running OBS saves its own hotkey list on exit and would overwrite
    a file written underneath it.
    """
    wrote = []
    for path in profile_ini_paths(config_dirs):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                original = fh.read()
        except OSError as exc:
            log("[OBS] Couldn't read %s: %s" % (path, exc))
            continue
        updated = without_stop_hotkey(original)
        if updated == original:
            continue
        try:
            with open(path, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(updated)
        except OSError as exc:
            log("[OBS] Couldn't clear the stop hotkey in %s: %s" % (path, exc))
            continue
        wrote.append(path)
    if wrote:
        log("[OBS] Stop recording has no hotkey now. Other hotkeys were left as they were.")
    return wrote


def _scene_names(obs):
    current = obs.get_current_program_scene()
    names = []
    try:
        payload = obs.call("GetSceneList") or {}
    except Exception:
        payload = {}
    for scene in payload.get("scenes") or []:
        name = scene.get("sceneName")
        if name:
            names.append(name)
    if current and current not in names:
        names.insert(0, current)
    return names


def game_capture_audio_fix(settings):
    """Settings to send so Game Capture records the game's sound.

    Only one game capture can hook a process. On 2026-12-06 Game Capture
    (Auto) won the ZZZ hook with audio off, and a user ``ZZZ`` source with
    audio on could not hook, so every track was silent. Returns None when
    audio is already on.
    """
    if (settings or {}).get("capture_audio") is True:
        return None
    return {"capture_audio": True}


def _ensure_game_capture_audio(obs, log):
    try:
        fix = game_capture_audio_fix(obs.get_input_settings(GAME_CAPTURE))
        if fix:
            obs.set_input_settings(GAME_CAPTURE, fix)
            log("[OBS] Game Capture now records game audio (track 1).")
    except Exception as exc:
        log("[OBS] Game Capture audio was not switched on: %s" % exc)


def _ensure_owned_sources(obs, scene, log):
    """Create any of the three sources this scene does not have yet.

    Game Capture is created parked on hotkey and switched off, so a new
    OBS does not start injecting. Window Capture is created off. Display
    Capture is the idle picture, so it is created on.
    """
    if not scene:
        return []
    present = {item.get("inputName") for item in obs.get_input_list() or []}
    made = []
    specs = (
        (GAME_CAPTURE, "game_capture",
         {"capture_mode": "hotkey", "capture_audio": True}, False),
        (WINDOW_CAPTURE, "window_capture", {"method": 2, "priority": 2}, False),
        (DISPLAY_CAPTURE, "monitor_capture", {}, True),
    )
    for name, kind, settings, enabled in specs:
        if name in present:
            continue
        obs.create_input(scene, name, kind, settings, scene_item_enabled=enabled)
        made.append(name)
    if made:
        log("[OBS] Added %s. Nothing already in the scene was removed."
            % ", ".join(made))
    return made


def apply_obs_layout(obs, log=lambda msg: None):
    """Disable foreign capture sources and make sure Nebula's three exist.

    Does not remove inputs, scenes, or profiles. Returns True when the
    pass finished.
    """
    scene = obs.get_current_program_scene()
    _ensure_owned_sources(obs, scene, log)
    _ensure_game_capture_audio(obs, log)
    switched = []
    for name in _scene_names(obs):
        items = obs.get_scene_item_list(name) or []
        for item_id, source in captures_to_deactivate(items):
            obs.set_scene_item_enabled(name, item_id, False)
            switched.append(source)
    if switched:
        log("[OBS] Switched off %s. They are still in the scene."
            % ", ".join(switched))
    try:
        obs.call("SetProfileParameter", {
            "parameterCategory": "Hotkeys",
            "parameterName": "OBSBasic.StopRecording",
            "parameterValue": STOP_BINDING,
        })
    except Exception as exc:
        log("[OBS] Stop hotkey was not cleared on the running profile: %s" % exc)
    return True
