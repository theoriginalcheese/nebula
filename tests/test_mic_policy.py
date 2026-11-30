"""AirPod mic is never opened, and ZZZ mics stay muted off-call.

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

    check("zzz off-call mutes",
          mp.zzz_mic_muted("zenlesszonezero.exe", "ZZZ", False) is True)
    check("zzz on-call opens the mic",
          mp.zzz_mic_muted("ZenlessZoneZero.exe", "ZZZ", True) is False)
    check("display name ZZZ counts",
          mp.zzz_mic_muted("", "zzz", False) is True)
    check("another game is left alone",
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
    check("zzz mutes the global mic", by_name["Mic/Aux"].get("muted") is True)
    check("zzz mutes mini mic off-call", by_name["mini mic"].get("muted") is True)

    opened = mp.plan(
        [
            {"name": "Mic/Aux", "device_id": REALTEK, "muted": False},
            {"name": "mini mic", "device_id": REALTEK, "muted": True},
        ],
        lists, "zenlesszonezero.exe", "ZZZ", True, "Headset (Not fake pods 2)")
    by_open = {item["name"]: item for item in opened}
    check("call unmutes mini mic only",
          by_open.get("mini mic", {}).get("muted") is False)
    check("call mutes the duplicate realtek mic",
          by_open.get("Mic/Aux", {}).get("muted") is True)

    left = mp.plan(
        [{"name": "Mic/Aux", "device_id": "default", "muted": False}],
        {"Mic/Aux": DEVICES},
        "helldivers2.exe", "Helldivers 2", False,
        "Microphone Array (Realtek(R) Audio)")
    check("a good default is not moved on another game", left == [])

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
            {"name": "mini mic", "device_id": REALTEK, "muted": False},
        ],
        lists, "helldivers2.exe", "Helldivers 2", False, "",
        recording=True)
    check("duplicate realtek mic is muted while recording",
          any(item["name"] == "Mic/Aux" and item.get("muted") is True for item in dup))
    idle = mp.plan(
        [
            {"name": "Mic/Aux", "device_id": REALTEK, "muted": True},
            {"name": "mini mic", "device_id": REALTEK, "muted": False},
        ],
        lists, "helldivers2.exe", "Helldivers 2", False, "")
    check("an idle mixer opens the duplicate mic",
          any(item["name"] == "Mic/Aux" and item.get("muted") is False for item in idle))
    check("mini mic mute is not forced off ZZZ",
          all(item["name"] != "mini mic" for item in dup))

    FIFINE = "{fifine}"
    both_mics = DEVICES + [
        {"name": "Microphone (FIFINE K688)", "value": FIFINE, "enabled": True},
    ]
    check("a named mic beats realtek",
          mp.choose_device(both_mics) == FIFINE)

    anchored = mp.plan(
        [
            {"name": "Mic/Aux", "device_id": "default", "muted": False},
            {"name": "mini mic", "device_id": REALTEK, "muted": False},
        ],
        {"Mic/Aux": both_mics, "mini mic": both_mics},
        "zenlesszonezero.exe", "ZZZ", "no",
        "Headset (Not fake pods 2)")
    aux = next(item for item in anchored if item["name"] == "Mic/Aux")
    check("banned mic follows mini mic, not a different microphone",
          aux.get("device_id") == REALTEK)

    hold = {}
    unsure = mp.plan(
        [
            {"name": "mini mic", "device_id": REALTEK, "muted": False},
        ],
        {"mini mic": DEVICES},
        "zenlesszonezero.exe", "ZZZ", "unknown", "", hold)
    check("unknown call does not mute",
          all("muted" not in item for item in unsure))
    check("unknown call still remembers the fader",
          hold.get("saved", {}).get("mini mic") is False)

    muted_now = [
        {"name": "Mic/Aux", "device_id": REALTEK, "muted": True},
        {"name": "mini mic", "device_id": REALTEK, "muted": True},
    ]
    restored = mp.plan(
        muted_now, lists, "helldivers2.exe", "Helldivers 2", "no", "", hold)
    by_restore = {item["name"]: item for item in restored}
    check("leaving ZZZ restores mini mic",
          by_restore.get("mini mic", {}).get("muted") is False)
    check("leaving ZZZ clears the remembered faders", "saved" not in hold)
    check("leaving ZZZ does not open the duplicate",
          by_restore.get("Mic/Aux", {}).get("muted") is not False)


if __name__ == "__main__":
    run()
    failed = [item for item in results if not item[1]]
    for name, passed, detail in results:
        print(("ok  " if passed else "FAIL") + " " + name + ((" — " + detail) if detail else ""))
    print("%d/%d" % (len(results) - len(failed), len(results)))
    raise SystemExit(1 if failed else 0)
