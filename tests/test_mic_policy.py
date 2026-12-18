"""AirPod mic is never opened. The live mic follows the Discord call.

    python tests/test_mic_policy.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from obsauto import mic_policy as mp

results = []


def check(name, passed, detail=""):
    results.append((name, bool(passed), str(detail)))


REALTEK = "{realtek}"
AIRPOD = "{airpods}"
FIFINE = "{fifine}"
STEAM = "{steam}"
DEVICES = [
    {"name": "Default", "value": "default", "enabled": True},
    {"name": "Headset (Not fake pods 2)", "value": AIRPOD, "enabled": True},
    {"name": "Microphone Array (Realtek(R) Audio)", "value": REALTEK, "enabled": True},
]


def run():
    check("airpod name is banned", mp.is_banned_mic_name("Headset (Not fake pods 2)"))
    check("airpods spelling is banned", mp.is_banned_mic_name("AirPods"))
    check("realtek is not banned",
          not mp.is_banned_mic_name("Microphone Array (Realtek(R) Audio)"))

    check("choose skips default and airpods",
          mp.choose_device(DEVICES) == REALTEK)
    check("choose returns none when only airpods exist",
          mp.choose_device([
              {"name": "Default", "value": "default"},
              {"name": "AirPods", "value": AIRPOD},
          ]) is None)

    check("no call mutes", mp.call_mic_muted(False) is True)
    check("a confirmed call opens the mic", mp.call_mic_muted(True) is False)
    check("unknown call does not decide", mp.call_mic_muted("unknown") is None)
    check("zzz off-call mutes",
          mp.zzz_mic_muted("zenlesszonezero.exe", "ZZZ", False) is True)
    check("zzz on-call opens the mic",
          mp.zzz_mic_muted("ZenlessZoneZero.exe", "ZZZ", True) is False)
    check("another game is no longer left alone",
          mp.zzz_mic_muted("helldivers2.exe", "Helldivers 2", False) is None)

    both = [
        {"name": "Mic/Aux", "device_id": "default", "muted": False},
        {"name": "mini mic", "device_id": REALTEK, "muted": False},
    ]
    lists = {"Mic/Aux": DEVICES, "mini mic": DEVICES}
    moved = mp.plan(both, lists, "zenlesszonezero.exe", "ZZZ", False,
                    "Headset (Not fake pods 2)")
    by_name = {item["name"]: item for item in moved}
    check("default airpod mic is repointed",
          by_name["Mic/Aux"].get("device_id") == REALTEK)
    check("no call mutes the global mic", by_name["Mic/Aux"].get("muted") is True)
    check("no call mutes mini mic", by_name["mini mic"].get("muted") is True)

    opened = mp.plan(
        [
            {"name": "Mic/Aux", "device_id": REALTEK, "muted": True},
            {"name": "mini mic", "device_id": REALTEK, "muted": True},
        ],
        lists, "cs2.exe", "Counter-Strike 2", True, "Headset (Not fake pods 2)")
    by_open = {item["name"]: item for item in opened}
    check("call unmutes mini mic only",
          by_open.get("mini mic", {}).get("muted") is False)
    check("call keeps the duplicate realtek mic muted",
          by_open.get("Mic/Aux", {}).get("muted") is not False)

    left = mp.plan(
        [{"name": "Mic/Aux", "device_id": "default", "muted": False}],
        {"Mic/Aux": DEVICES},
        "helldivers2.exe", "Helldivers 2", False,
        "Microphone Array (Realtek(R) Audio)")
    by_left = {item["name"]: item for item in left}
    check("a good default is not moved on another game",
          "device_id" not in by_left.get("Mic/Aux", {}))
    check("no call still mutes that game",
          by_left.get("Mic/Aux", {}).get("muted") is True)

    mixed = mp.plan(
        [{"name": "Mic/Aux", "device_id": "default", "muted": True}],
        {"Mic/Aux": DEVICES},
        "helldivers2.exe", "Helldivers 2", False,
        "Microphone Array (Realtek(R) Audio) | Headset (Not fake pods 2)")
    check("default is moved when any default role is airpods",
          mixed and mixed[0].get("device_id") == REALTEK)

    stale = mp.plan(
        [{"name": "Mic/Aux", "device_id": "{gone}", "muted": True}],
        {"Mic/Aux": DEVICES},
        "helldivers2.exe", "Helldivers 2", False, "")
    check("a missing device id is replaced",
          stale and stale[0].get("device_id") == REALTEK)

    dup = mp.plan(
        [
            {"name": "Mic/Aux", "device_id": REALTEK, "muted": False},
            {"name": "mini mic", "device_id": REALTEK, "muted": True},
        ],
        lists, "helldivers2.exe", "Helldivers 2", True, "",
        recording=True)
    by_dup = {item["name"]: item for item in dup}
    check("call unmutes mini mic while recording",
          by_dup.get("mini mic", {}).get("muted") is False)
    check("duplicate realtek mic stays muted while recording",
          by_dup.get("Mic/Aux", {}).get("muted") is True)

    idle = mp.plan(
        [
            {"name": "Mic/Aux", "device_id": REALTEK, "muted": True},
            {"name": "mini mic", "device_id": REALTEK, "muted": False},
        ],
        lists, "helldivers2.exe", "Helldivers 2", True, "")
    check("an idle mixer keeps the duplicate mic muted",
          all(item.get("muted") is not False or item["name"] == "mini mic"
              for item in idle))

    both_mics = DEVICES + [
        {"name": "Microphone (FIFINE K688)", "value": FIFINE, "enabled": True},
        {"name": "Microphone (Steam Streaming Microphone)", "value": STEAM, "enabled": True},
    ]
    check("a named mic beats realtek",
          mp.choose_device(both_mics) == FIFINE)
    check("the fifine beats steam's virtual mic",
          mp.choose_device(both_mics) == FIFINE)

    steam_now = mp.plan(
        [{"name": "mini mic", "device_id": STEAM, "muted": True}],
        {"mini mic": both_mics},
        "cs2.exe", "Counter-Strike 2", True, "")
    check("steam streaming is moved onto the fifine",
          steam_now and steam_now[0].get("device_id") == FIFINE)
    check("a call unmutes the fifine",
          steam_now and steam_now[0].get("muted") is False)

    anchored = mp.plan(
        [
            {"name": "Mic/Aux", "device_id": "default", "muted": False},
            {"name": "mini mic", "device_id": REALTEK, "muted": False},
        ],
        {"Mic/Aux": both_mics, "mini mic": both_mics},
        "zenlesszonezero.exe", "ZZZ", "no",
        "Headset (Not fake pods 2)")
    aux = next(item for item in anchored if item["name"] == "Mic/Aux")
    mini = next(item for item in anchored if item["name"] == "mini mic")
    check("banned mic follows the fifine when it is plugged in",
          aux.get("device_id") == FIFINE)
    check("mini mic is moved onto the fifine",
          mini.get("device_id") == FIFINE)

    unsure = mp.plan(
        [
            {"name": "mini mic", "device_id": REALTEK, "muted": False},
        ],
        {"mini mic": DEVICES},
        "cs2.exe", "Counter-Strike 2", "unknown", "")
    check("unknown call does not mute",
          all("muted" not in item for item in unsure))
    check("unknown call does not unmute a muted mic",
          all("muted" not in item for item in mp.plan(
              [{"name": "mini mic", "device_id": REALTEK, "muted": True}],
              {"mini mic": DEVICES},
              "cs2.exe", "Counter-Strike 2", "unknown", "")))


if __name__ == "__main__":
    run()
    failed = [item for item in results if not item[1]]
    for name, passed, detail in results:
        print(("ok  " if passed else "FAIL") + " " + name + ((" — " + detail) if detail else ""))
    print("%d/%d" % (len(results) - len(failed), len(results)))
    raise SystemExit(1 if failed else 0)
