"""Mic rules for Anthony's OBS scenes.

Two rules, applied by the monitor without touching the recording:

* Never open the AirPod microphone. On these machines it is named
  "Not fake pods". Opening it drops the headset into the hands-free
  profile and the audio quality collapses. Muting is not enough — a
  muted source still holds the device — so the source is pointed at
  another mic instead.
* While ZZZ is the locked game, every mic stays muted only when the
  Discord check is sure there is no call. An unfinished check does not
  move the fader. One source carries a confirmed call. A second source
  on the same device stays muted so the voice is not doubled. Leaving
  ZZZ puts each fader back to what it was before ZZZ took over.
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
    """Lower is better. A named microphone beats the laptop's Realtek array.

    Realtek is the fallback for this laptop, where it is the only mic that
    is not the AirPods. On the desktop the FIFINE should win when both
    are plugged in.
    """
    text = (name or "").casefold()
    if "realtek" in text:
        return 2
    if "microphone" in text:
        return 0
    return 1


def in_zzz(basename, display_name):
    base = (basename or "").casefold()
    shown = (display_name or "").casefold()
    return base == "zenlesszonezero.exe" or shown == "zzz"


def normalise_call_state(call_state):
    """"yes", "no", or "unknown". A bool is accepted from older callers."""
    if call_state is True:
        return "yes"
    if call_state is False:
        return "no"
    text = (call_state or "").casefold()
    if text in ("yes", "no", "unknown"):
        return text
    return "unknown"


def zzz_mic_muted(basename, display_name, call_state):
    """True when ZZZ mics must be muted, False when a known call opens them.

    None when this is not ZZZ, or when the call check could not finish.
    An unknown check must not be treated as "no call".
    """
    if not in_zzz(basename, display_name):
        return None
    state = normalise_call_state(call_state)
    if state == "yes":
        return False
    if state == "no":
        return True
    return None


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


def plan(mics, devices_by_input, basename, display_name, call_state,
         default_name="", hold=None, recording=False):
    """Changes to apply. Each item is name, optional device_id, optional muted.

    ``mics`` entries are ``{name, device_id, muted}``. Device lists are
    ``{name, value, enabled}``. ``hold`` remembers the mute each source had
    when ZZZ took over, so leaving ZZZ puts those faders back. Pass the
    same dict on every call. Unknown call state does not move a fader.
    """
    if hold is None:
        hold = {}
    playing = in_zzz(basename, display_name)
    forced = zzz_mic_muted(basename, display_name, call_state)
    draft = []
    for mic in mics or []:
        name = mic.get("name") or ""
        devices = devices_by_input.get(name) or []
        current = mic.get("device_id") or ""
        draft.append({
            "name": name,
            "muted": bool(mic.get("muted")),
            "current": current,
            "banned": _current_is_banned(current, devices, default_name),
            "devices": devices,
        })

    anchor = ""
    for mic in draft:
        if mic["name"].casefold() == "mini mic" and not mic["banned"] and mic["current"]:
            anchor = mic["current"]
            break
    if not anchor:
        for mic in draft:
            if not mic["banned"] and mic["current"]:
                anchor = mic["current"]
                break

    resolved = []
    for mic in draft:
        target = mic["current"]
        if mic["banned"]:
            if anchor:
                target = anchor
            else:
                chosen = choose_device(mic["devices"])
                if chosen:
                    target = chosen
        resolved.append({
            "name": mic["name"],
            "muted": mic["muted"],
            "current": mic["current"],
            "target": target,
        })

    if playing and "saved" not in hold:
        hold["saved"] = {mic["name"]: mic["muted"] for mic in resolved}
    saved = hold.get("saved") if playing else hold.pop("saved", None)
    leaving = not playing and saved is not None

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
        shares = (live and mic["name"] != live["name"]
                  and mic["target"] and mic["target"] == live["target"])
        if forced is True:
            desired = True
            reason = "zzz"
        elif forced is False:
            desired = True if shares else False
            reason = "duplicate" if shares else "call"
        elif leaving:
            # While a file is open the second fader stays shut so the mic
            # is not recorded twice. With nothing recording, put it back.
            if shares and recording:
                desired = True
                reason = "duplicate"
            else:
                desired = bool(saved.get(mic["name"], mic["muted"]))
                reason = "restore"
        elif shares and recording:
            desired = True
            reason = "duplicate"
        elif shares and not recording and mic["muted"]:
            desired = False
            reason = "idle"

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

_hold = {}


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


def enforce(obs, game_basename, game_name, call_state,
            default_capture_name=_UNSET, record_status=None):
    """Read the mic sources and apply `plan`. Returns log lines for changes.

    ``call_state`` is "yes", "no", or "unknown" (a bool is accepted).
    Does not start, stop, or pause the recording.
    """
    if default_capture_name is _UNSET:
        default_capture_name = windows_default_capture_name()
    names = _mic_inputs(obs)
    mics = []
    devices_by_input = {}
    cache = getattr(obs, "_mic_device_cache", None)
    if cache is None:
        cache = obs._mic_device_cache = {}
    now = time.monotonic()
    for name in names:
        settings = obs.call("GetInputSettings", {"inputName": name}) or {}
        raw = (settings.get("inputSettings") or {}).get("device_id") or ""
        mute = obs.call("GetInputMute", {"inputName": name}) or {}
        until, devices = cache.get(name, (0, []))
        if now >= until or not any(item["value"] == raw for item in devices):
            props = obs.call("GetInputPropertiesListPropertyItems", {
                "inputName": name, "propertyName": "device_id",
            }) or {}
            devices = _normalise_devices(props.get("propertyItems"))
            cache[name] = (now + 30, devices)
        devices_by_input[name] = devices
        mics.append({
            "name": name,
            "device_id": raw,
            "muted": bool(mute.get("inputMuted")),
        })
    recording = False
    try:
        status = record_status if isinstance(record_status, dict) else obs.get_record_status() or {}
        recording = bool(status.get("outputActive"))
    except Exception:
        recording = False
    actions = plan(
        mics, devices_by_input, game_basename, game_name,
        call_state, default_capture_name or "", _hold, recording,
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
            elif reason == "restore":
                notes.append("Restored %s — left ZZZ." % name)
            elif reason == "idle":
                notes.append("Opened %s — nothing is recording." % name)
            else:
                notes.append("Unmuted %s — Discord call." % name)
    return notes
