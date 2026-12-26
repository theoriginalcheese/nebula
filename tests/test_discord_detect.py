"""Discord active-call detection — honest False when unknown.

    python tests/test_discord_detect.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from obsauto import discord_detect as dd

results = []


def check(name, passed, detail=""):
    results.append((name, bool(passed), str(detail)))


def run():
    dd._reset_cache_for_tests()

    check("rustcord is a Discord client", "rustcord.exe" in dd._DISCORD_EXES)
    check("rustcord window class is accepted", dd._RUSTCORD_CLASS == "Window Class")

    check("title Voice Connected matches",
          dd._title_says_call("Voice Connected - Discord"))
    check("title ordinary Discord does not match",
          not dd._title_says_call("@Orientate - Discord"))
    check("title empty does not match", not dd._title_says_call(""))

    check("name Voice Connected matches",
          dd._name_says_call("Voice Connected"))
    check("name Return to Call matches",
          dd._name_says_call("Return to Call"))
    check("name Mute alone does not match",
          not dd._name_says_call("Mute"))
    check("name Discord settings does not match",
          not dd._name_says_call("User Settings"))

    class _VoiceElement:
        """CurrentName is blank; the Name property still says the call."""

        CurrentName = ""

        def GetCurrentPropertyValue(self, prop_id):
            return "Voice Connected" if prop_id == dd._UIA_NAME_PROPERTY else ""

    check("blank CurrentName still reads Voice Connected",
          dd._name_says_call(dd._element_name(_VoiceElement())))

    class _OrdinaryElement:
        CurrentName = "User Settings"

        def GetCurrentPropertyValue(self, prop_id):
            return ""

    check("an open Discord window is not a call",
          not dd._name_says_call(dd._element_name(_OrdinaryElement())))
    check("a null element is not walked", dd._pointer_alive(None) is False)

    dd._reset_cache_for_tests()
    fresh = dd._begin_probe()
    check("a clean yes is stored", dd._remember("yes", fresh) == "yes")
    check("a failed look does not clear the call",
          dd._remember("unknown", fresh) == "yes")
    check("a finished look with no call label clears it",
          dd._remember("no", fresh) == "no")
    check("a failed look does not invent a call",
          dd._remember("unknown", fresh) == "no")
    stale = fresh
    newer = dd._begin_probe()
    check("a newer look replaces it", dd._remember("yes", newer) == "yes")
    check("a stale look cannot clear the call",
          dd._remember("no", stale) == "yes")
    dd._reset_cache_for_tests()

    # With Discord maybe running locally: never crash, and never invent True
    # from "process exists" alone. (If Anthony is mid-call this may be True —
    # that's fine; we only assert the probe returns a bool.)
    dd._reset_cache_for_tests()
    live = dd.discord_voice_active(force=True)
    check("discord_voice_active returns bool", isinstance(live, bool), live)

    # Cache returns the same value within TTL.
    again = dd.discord_voice_active(force=False)
    check("cache returns same bool", again is live or again == live, (live, again))

    # Force-clear + fake empty pids → False (honest unknown / absent).
    dd._reset_cache_for_tests()
    real_pids = dd._discord_pids
    dd._discord_pids = lambda: set()
    try:
        check("no Discord process -> False",
              dd.discord_voice_active(force=True) is False)
        dd._reset_cache_for_tests()
        check("no Discord process -> call state no",
              dd.discord_call_state(force=True) == "no")
    finally:
        dd._discord_pids = real_pids
        dd._reset_cache_for_tests()

    # A full-screen stream hides "Voice Connected", so the tree says "no"
    # in the middle of a call. Discord's open mic and voice output decide.
    real = (dd._discord_pids, dd._discord_hwnds, dd._uia_call_state,
            getattr(dd, "_active_audio_pids", None))
    dd._discord_pids = lambda: {10, 11}
    dd._discord_hwnds = lambda pids: [(1, "@Orientate - Discord")]
    try:
        for label, capture, render, tree, want in (
            ("full-screen stream is still a call", {10}, {10, 99}, "no", "yes"),
            ("no Discord audio and no label is no call", set(), {99}, "no", "no"),
            ("another app's mic is not a call", {99}, {99}, "no", "no"),
            ("Discord playing a video is not a call", set(), {10}, "no", "no"),
            ("a voice message is not a call", {10}, set(), "no", "no"),
            ("mic and sound in different processes is not a call",
             {10}, {11}, "no", "no"),
            ("the label alone is still a call", set(), set(), "yes", "yes"),
            ("unreadable audio is not proof of no call", None, None, "no", "unknown"),
            ("unreadable audio keeps the label", None, None, "yes", "yes"),
        ):
            dd._active_audio_pids = lambda flow, c=capture, r=render: (
                c if flow == dd._CAPTURE else r)
            dd._uia_call_state = lambda hwnds, t=tree: t
            got = dd._probe_call_state()
            check(label, got == want, got)
    finally:
        (dd._discord_pids, dd._discord_hwnds, dd._uia_call_state,
         dd._active_audio_pids) = real
        dd._reset_cache_for_tests()



run()
passed_all = all(p for _, p, _ in results)
for name, passed, detail in results:
    print(f"{'PASS' if passed else 'FAIL'}  {name:<48} {detail}")
print(f"\n{'ALL PASS' if passed_all else 'FAILURES PRESENT'} ({len(results)} checks)")
sys.exit(0 if passed_all else 1)
