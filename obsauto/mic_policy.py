"""Mic rules for Anthony's OBS scenes.

Two rules, applied by the monitor without touching the recording:

* Never open the AirPod microphone. On these machines it is named
  "Not fake pods". Opening it drops the headset into the hands-free
  profile and the audio quality collapses. Muting is not enough — a
  muted source still holds the device — so the source is pointed at
  another mic instead.
* While ZZZ is the locked game, every mic stays muted unless Discord
  has an active call. One source carries that call. A second source on
  the same device stays muted so the voice is not doubled.
"""

from __future__ import annotations

import time

BANNED_MIC_MARKERS = ("airpod", "airpods", "not fake pods")

_UNSET = object()


def is_banned_mic_name(name):
    text = (name or "").casefold()
    return any(marker in text for marker in BANNED_MIC_MARKERS)


def choose_device(devices):
    """The best concrete mic id, or None.

    ``default`` is never chosen. On the laptop that label is the AirPod
    mic, and the friendly name of the default endpoint is a separate
    check. Banned names and disabled entries are skipped.
    """
    ranked = []
    for device in devices or []:
        if device.get("enabled") is False:
            continue
        name = device.get("name") or ""
        value = (device.get("value") or "").strip()
        if not value or value.casefold() == "default":
            continue
        if is_banned_mic_name(name):
            continue
        ranked.append(((_rank(name), name.casefold()), value))
    if not ranked:
        return None
    ranked.sort(key=lambda item: item[0])
    return ranked[0][1]


def _rank(name):
    text = (name or "").casefold()
    if "microphone array" in text and "realtek" in text:
        return 0
    if "realtek" in text:
        return 1
    if "microphone" in text:
        return 2
    return 3


def zzz_mic_muted(basename, display_name, in_discord_call):
    """True when ZZZ mics must be muted, False when a call opens them.

    None for every other game — the fader is left as it is.
    """
    base = (basename or "").casefold()
    shown = (display_name or "").casefold()
    if base != "zenlesszonezero.exe" and shown != "zzz":
        return None
    return not bool(in_discord_call)


def _device_name(devices, value):
    for device in devices or []:
        if device.get("value") == value:
            return device.get("name") or value
    return value


def _current_is_banned(device_id, devices, default_name):
    current = (device_id or "").strip()
    if not current:
        return True
    if current.casefold() == "default":
        return is_banned_mic_name(default_name)
    match = next((d for d in devices or [] if d.get("value") == current), None)
    if match is None:
        # A guid that is not in the live device list is a dead endpoint.
        return True
    return is_banned_mic_name(match.get("name"))


def plan(mics, devices_by_input, basename, display_name, in_discord_call,
         default_name=""):
    """Changes to apply. Each item is name, optional device_id, optional muted.

    ``mics`` entries are ``{name, device_id, muted}``. Device lists are
    ``{name, value, enabled}``.
    """
    forced = zzz_mic_muted(basename, display_name, in_discord_call)
    resolved = []
    for mic in mics or []:
        name = mic.get("name") or ""
        devices = devices_by_input.get(name) or []
        current = mic.get("device_id") or ""
        target = current
        if _current_is_banned(current, devices, default_name):
            chosen = choose_device(devices)
            if chosen:
                target = chosen
        resolved.append({
            "name": name,
            "muted": bool(mic.get("muted")),
            "current": current,
            "target": target,
        })

    live_name = ""
    for mic in resolved:
        if mic["name"].casefold() == "mini mic":
            live_name = mic["name"]
            break
    if not live_name and resolved:
        live_name = resolved[0]["name"]
    live = next((m for m in resolved if m["name"] == live_name), None)

    actions = []
    for mic in resolved:
        desired = None
        reason = ""
        if forced is True:
            desired = True
            reason = "zzz"
        elif forced is False:
            shares = (live and mic["name"] != live["name"]
                      and mic["target"] and mic["target"] == live["target"])
            desired = True if shares else False
            reason = "duplicate" if shares else "call"
        elif live and mic["name"] != live["name"] and mic["target"] and mic["target"] == live["target"]:
            desired = True
            reason = "duplicate"

        action = {"name": mic["name"]}
        if mic["target"] and mic["target"] != mic["current"]:
            action["device_id"] = mic["target"]
            action["device_name"] = _device_name(
                devices_by_input.get(mic["name"]), mic["target"])
        if desired is not None and desired != mic["muted"]:
            action["muted"] = desired
            action["reason"] = reason
        if len(action) > 1:
            actions.append(action)
    return actions


_default_name = ""
_default_name_until = 0.0


def windows_default_capture_name():
    """Friendly names of the Windows default microphones, joined.

    Console, multimedia and communications defaults are all included.
    OBS's ``default`` mic follows one of these, and on this laptop the
    communications default is the AirPod mic even when multimedia is
    the Realtek array. If any of them is banned, ``default`` is banned.
    """
    global _default_name, _default_name_until
    now = time.monotonic()
    if now < _default_name_until:
        return _default_name
    try:
        import comtypes
        from pycaw.api.mmdeviceapi import IMMDeviceEnumerator
        from pycaw.constants import (
            CLSID_MMDeviceEnumerator,
            EDataFlow,
            ERole,
        )
        from pycaw.pycaw import AudioUtilities
        comtypes.CoInitialize()
        enumerator = comtypes.CoCreateInstance(
            CLSID_MMDeviceEnumerator,
            IMMDeviceEnumerator,
            comtypes.CLSCTX_INPROC_SERVER,
        )
    except Exception:
        return ""
    names = []
    for role in (ERole.eConsole, ERole.eMultimedia, ERole.eCommunications):
        try:
            raw = enumerator.GetDefaultAudioEndpoint(
                EDataFlow.eCapture.value, role.value)
            device = AudioUtilities.CreateDevice(raw)
        except Exception:
            continue
        name = getattr(device, "FriendlyName", "") or ""
        if name and name not in names:
            names.append(name)
    _default_name = " | ".join(names)
    _default_name_until = now + 5.0
    return _default_name


def _mic_inputs(obs):
    found = []
    for item in obs.get_input_list() or []:
        kind = item.get("inputKind") or item.get("unversionedInputKind") or ""
        if "wasapi_input_capture" not in kind:
            continue
        name = item.get("inputName") or ""
        if name:
            found.append(name)
    return found


def _normalise_devices(items):
    out = []
    for item in items or []:
        out.append({
            "name": item.get("itemName") or item.get("name") or "",
            "value": item.get("itemValue") if item.get("itemValue") is not None else item.get("value") or "",
            "enabled": item.get("itemEnabled", item.get("enabled", True)),
        })
    return out


def enforce(obs, game_basename, game_name, in_discord_call,
            default_capture_name=_UNSET):
    """Read the mic sources and apply `plan`. Returns log lines for changes.

    Does not start, stop, or pause the recording.
    """
    if default_capture_name is _UNSET:
        default_capture_name = windows_default_capture_name()
    names = _mic_inputs(obs)
    mics = []
    devices_by_input = {}
    for name in names:
        settings = obs.call("GetInputSettings", {"inputName": name}) or {}
        raw = (settings.get("inputSettings") or {}).get("device_id") or ""
        mute = obs.call("GetInputMute", {"inputName": name}) or {}
        props = obs.call("GetInputPropertiesListPropertyItems", {
            "inputName": name,
            "propertyName": "device_id",
        }) or {}
        devices_by_input[name] = _normalise_devices(props.get("propertyItems"))
        mics.append({
            "name": name,
            "device_id": raw,
            "muted": bool(mute.get("inputMuted")),
        })
    actions = plan(
        mics, devices_by_input, game_basename, game_name,
        in_discord_call, default_capture_name or "",
    )
    notes = []
    for action in actions:
        name = action["name"]
        if action.get("device_id"):
            obs.call("SetInputSettings", {
                "inputName": name,
                "inputSettings": {"device_id": action["device_id"]},
                "overlay": True,
            })
            notes.append(
                "Pointed %s at %s — AirPod mic stays closed."
                % (name, action.get("device_name") or action["device_id"])
            )
        if "muted" in action:
            obs.call("SetInputMute", {
                "inputName": name,
                "inputMuted": bool(action["muted"]),
            })
            reason = action.get("reason")
            if action["muted"] and reason == "zzz":
                notes.append("Muted %s — ZZZ, no Discord call." % name)
            elif action["muted"]:
                notes.append("Muted %s — same mic, not doubled." % name)
            else:
                notes.append("Unmuted %s — Discord call." % name)
    return notes
