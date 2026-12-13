"""Several games open: rank them, let HoYoverse win, let a pick stick.

No window, no OBS, no footage. The Monitor is real; windows are faked.

    python tests/test_game_choice.py
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from obsauto import monitor as mon
from obsauto import design_v3 as dv
from spike import windows as win

PASS, FAIL = [], []


def check(name, ok, detail=""):
    (PASS if ok else FAIL).append(name)
    print("%-5s %s %s" % ("PASS" if ok else "FAIL", name, detail))


GAMES = {
    "zenlesszonezero.exe": "Zenless Zone Zero",
    "adventure-capitalist.exe": "AdVenture Capitalist",
    "eldenring.exe": "Elden Ring",
}

ZZZ = (10, r"D:\HoYoPlay\games\ZenlessZoneZero Game\ZenlessZoneZero.exe",
       "ZenlessZoneZero.exe", "ZenlessZoneZero", "UnityWndClass")
ADCAP = (20, r"D:\Steam\steamapps\common\AdVenture Capitalist\adventure-capitalist.exe",
         "adventure-capitalist.exe", "AdVenture Capitalist", "UnityWndClass")
ELDEN = (30, r"D:\Steam\steamapps\common\ELDEN RING\eldenring.exe",
         "eldenring.exe", "ELDEN RING", "ELDEN RING")
DISCORD = (40, r"C:\Apps\Discord.exe", "Discord.exe", "Discord", "Chrome")


class Classifier:
    def classify(self, path, name):
        base = os.path.basename(path or "").lower()
        if base in GAMES:
            return "game", GAMES[base]
        return "non_game", None

    peek = classify

    def queue_for_manual_review(self, basename):
        return False

    def snapshot(self):
        return {"games": {}}


class World:
    """Fake desktop: which windows exist and which one is in front."""

    def __init__(self):
        self.fg = None
        self.visible = []

    def install(self):
        self._orig = (mon.get_foreground_window_info, mon.list_visible_windows,
                      mon._process_info, mon.app_icons.remember)
        mon.get_foreground_window_info = lambda: self.fg
        mon.list_visible_windows = lambda: list(self.visible)
        mon._process_info = self.process_info
        mon.app_icons.remember = lambda *a, **k: None

    def restore(self):
        (mon.get_foreground_window_info, mon.list_visible_windows,
         mon._process_info, mon.app_icons.remember) = self._orig

    def process_info(self, pid):
        for w in self.visible:
            if w[0] == pid:
                return w[1], w[2]
        return None, None


def make_monitor(choices=None):
    root = tempfile.mkdtemp(prefix="nebula-choice-")
    m = mon.Monitor(object(), Classifier(), {"recording_root": root},
                    on_game_choice=(lambda c, b: choices.append(
                        ([t[1] for t in c], b))) if choices is not None else None)
    m._recording_gate_open = lambda basename: True
    m._scene_display_hint = lambda: None
    return m


def test_hoyo_detection():
    check("ZZZ exe is hoyo", mon.is_hoyo_game("zenlesszonezero.exe"))
    check("Star Rail exe is hoyo", mon.is_hoyo_game("StarRail.exe"))
    check("unknown exe under a HoYoverse folder is hoyo",
          mon.is_hoyo_game("newgame.exe", r"D:\HoYoverse\New Game\newgame.exe"))
    check("hoyo by display name",
          mon.is_hoyo_game("x.exe", None, "Honkai Impact 3rd"))
    check("the HoYoPlay launcher is not a game",
          not mon.is_hoyo_game("hyp.exe", r"D:\HoYoPlay\launcher\hyp.exe"))
    check("AdCap is not hoyo",
          not mon.is_hoyo_game("adventure-capitalist.exe", ADCAP[1],
                               "AdVenture Capitalist"))


def test_ranking(world):
    m = make_monitor()
    world.fg = ADCAP
    world.visible = [ADCAP, DISCORD, ZZZ]
    ranked = m._game_candidates()
    check("hoyo beats the foreground game",
          [t[1] for t in ranked] == ["zenlesszonezero.exe",
                                     "adventure-capitalist.exe"],
          [t[1] for t in ranked])
    check("best target is ZZZ",
          m._find_new_game_target()[1] == "zenlesszonezero.exe")

    world.fg = ELDEN
    world.visible = [ADCAP, ELDEN]
    ranked = m._game_candidates()
    check("without hoyo the foreground game wins",
          ranked[0][1] == "eldenring.exe", [t[1] for t in ranked])

    m._user_pick = "adventure-capitalist.exe"
    world.visible = [ADCAP, ELDEN, ZZZ]
    ranked = m._game_candidates()
    check("a picked game beats hoyo",
          ranked[0][1] == "adventure-capitalist.exe", [t[1] for t in ranked])

    world.visible = [ELDEN, ZZZ]
    world.fg = ELDEN
    ranked = m._game_candidates()
    check("a pick is forgotten once that game closes",
          m._user_pick is None and ranked[0][1] == "zenlesszonezero.exe")

    world.fg = ADCAP
    world.visible = [ADCAP, ADCAP, ZZZ]
    ranked = m._game_candidates()
    check("one entry per game", len(ranked) == 2, [t[1] for t in ranked])


def test_hoyo_takes_over(world):
    m = make_monitor()
    world.fg = ADCAP
    world.visible = [ADCAP]
    m._recording_target = m._find_new_game_target()
    check("alone, AdCap records", m._recording_target[1] == "adventure-capitalist.exe")
    target, hold = m._next_target(in_discord_call=False,
                                  game_still_running=True, is_idle=False)
    check("nothing better: keep AdCap", target == m._recording_target)

    world.visible = [ADCAP, ZZZ]
    m._preempt_checked_at = 0.0
    target, hold = m._next_target(in_discord_call=False,
                                  game_still_running=True, is_idle=False)
    check("ZZZ opening takes over", target and target[1] == "zenlesszonezero.exe")
    again, _ = m._next_target(in_discord_call=False,
                              game_still_running=True, is_idle=False)
    check("takeover is held between scans (debounce sees it)", again == target)

    m._user_pick = "adventure-capitalist.exe"
    target, _ = m._next_target(in_discord_call=False,
                               game_still_running=True, is_idle=False)
    check("a picked AdCap is not taken over",
          target == m._recording_target)


def test_call_does_not_follow_alt_tab(world):
    m = make_monitor()
    world.fg = ZZZ
    world.visible = [ZZZ, ADCAP]
    m._recording_target = m._find_new_game_target()
    world.fg = ADCAP
    m._preempt_checked_at = 0.0
    target, hold = m._next_target(in_discord_call=True,
                                  game_still_running=True, is_idle=False)
    check("in a call, alt-tab to AdCap keeps recording ZZZ",
          hold and target[1] == "zenlesszonezero.exe", target)


def test_chooser_offered_once(world):
    choices = []
    m = make_monitor(choices)
    world.fg = ADCAP
    world.visible = [ADCAP, ZZZ]
    best = m._find_new_game_target()
    m._recording_target = best
    m._maybe_offer_choice(best)
    check("two games open offers the chooser once",
          choices == [(["zenlesszonezero.exe", "adventure-capitalist.exe"],
                       "zenlesszonezero.exe")], choices)
    m._maybe_offer_choice(best)
    check("same set is not offered again", len(choices) == 1)

    world.visible = [ZZZ]
    m._maybe_offer_choice(best)
    check("one game open: no chooser", len(choices) == 1)


def test_chooser_follows_open_games(world):
    choices = []
    m = make_monitor(choices)
    world.fg = ZZZ
    world.visible = [ZZZ, ADCAP]
    best = m._find_new_game_target()
    m._recording_target = best
    m._maybe_offer_choice(best)
    world.visible = [ZZZ, ADCAP, ELDEN]
    m._refresh_choice()
    check("a game opening while the chooser is up adds a tile",
          len(choices) == 2 and len(choices[-1][0]) == 3, choices)
    m._refresh_choice()
    check("no change, no re-offer", len(choices) == 2)
    world.visible = [ZZZ]
    m._refresh_choice()
    check("down to one game: no chooser re-offered", len(choices) == 2)
    m._choice_offered_at -= 60
    world.visible = [ZZZ, ADCAP]
    m._refresh_choice()
    check("an expired chooser is left alone", len(choices) == 2)
    check("exe path kept for the real icon",
          m.exe_path_for("ZenlessZoneZero.exe") == ZZZ[1])


def test_pick_switches(world):
    m = make_monitor()
    world.fg = ADCAP
    world.visible = [ADCAP, ZZZ]
    m._recording_target = m._find_new_game_target()
    applied = []
    m._apply_target = lambda t, **k: (applied.append(t[1]),
                                      setattr(m, "_recording_target", t))
    m._output_active = lambda: True
    m._basename_running = lambda b: any(
        w[2].lower() == b for w in world.visible)
    refuse = m._apply_target
    m._apply_target = lambda t, **k: None
    ok = m.choose_game("adventure-capitalist.exe")
    check("a failed switch does not stick as a pick",
          ok is False and m._user_pick is None, m._user_pick)
    m._apply_target = refuse
    ok = m.choose_game("adventure-capitalist.exe")
    check("picking AdCap switches to it",
          ok and applied == ["adventure-capitalist.exe"], applied)
    check("the pick sticks", m._user_pick == "adventure-capitalist.exe")
    applied.clear()
    ok = m.choose_game("adventure-capitalist.exe")
    check("picking the game already recording changes nothing",
          ok and applied == [])
    world.fg = ZZZ
    world.visible = [ZZZ]
    m._forget_stale_choice()
    check("a pick is dropped on the tick its game exits",
          m._user_pick is None)
    check("picking a closed game fails",
          m.choose_game("adventure-capitalist.exe") is False)


def test_record_now(world):
    m = make_monitor()
    applied = []
    m._apply_target = lambda t, **k: (applied.append(t[1]),
                                      setattr(m, "_recording_target", t))
    m._hold_off = True
    world.fg = ADCAP
    world.visible = [ADCAP, ZZZ]
    m._output_active = lambda: False
    target, cands = m.record_now()
    check("manual record starts ZZZ", target and target[1] == "zenlesszonezero.exe")
    applied.clear()
    m._output_active = lambda: True
    again, _ = m.record_now()
    check("manual record never restarts a game already recording",
          applied == [] and again and again[1] == "zenlesszonezero.exe", applied)
    m._output_active = lambda: False
    check("manual record clears the hold-off", m._hold_off is False)
    check("manual record reports both games", len(cands) == 2)

    m._recording_target = None
    applied.clear()
    mystery = (50, r"D:\Games\mystery\mystery.exe", "mystery.exe",
               "Mystery Game", "UnityWndClass")
    world.fg = mystery
    world.visible = [mystery]
    target, cands = m.record_now()
    check("unknown game in front is recorded by hand",
          target and target[1] == "mystery.exe" and applied == ["mystery.exe"],
          target)
    check("it is labelled from the window title",
          target and target[2] == "Mystery Game", target)

    m._recording_target = None
    world.fg = (60, r"C:\Windows\explorer.exe", "explorer.exe", "", "Shell")
    world.visible = []
    target, cands = m.record_now()
    check("the desktop is never recorded", target is None)


def test_toast_sizes():
    check("two tiles fit the chooser",
          dv.toast_pick_width(2) == dv.TOAST_PICK_BASE_W + 2 * dv.TOAST_PICK_TILE_W)
    check("chooser caps at three tiles",
          dv.toast_pick_width(9) == dv.toast_pick_width(dv.TOAST_PICK_MAX))
    content = win._toast_content("pick", "", {"title": "Which game?"})
    check("chooser keeps the 60px row height", dv.TOAST_PROMPT_H == dv.TOAST_H)
    check("chooser is an accent toast", content["tint"] == "accent")
    check("chooser title", content["title"] == "Which game?")


def test_toast_hands_the_knob_over():
    calls = []

    class Host:
        def dial_choice_open(self, count, best):
            calls.append(("open", count, best))

        def dial_choice_closed(self):
            calls.append(("closed",))

    ctl = win.ToastController(Host())
    ctl._note_choosing([{"label": "A"}, {"label": "B", "best": True}])
    check("chooser on screen hands the knob over, on the best tile",
          calls == [("open", 2, 1)], calls)
    ctl._note_choosing(None)
    check("chooser gone gives it back", calls[-1] == ("closed",), calls)
    ctl._note_choosing(None)
    check("a plain toast after a plain toast says nothing", len(calls) == 2, calls)
    picked = []
    ctl._note_choosing([{"label": "A", "best": True}, {"label": "B"}])
    ctl._action_callbacks = [lambda: picked.append("A"), lambda: picked.append("B")]
    ctl._generation = 7
    ctl._on_action(1, gen=6)
    check("a pick meant for an older chooser is dropped", picked == [], picked)
    ctl.choice("pick", 1)
    check("no page yet: the knob press still records that game",
          picked == ["B"] and calls[-1] == ("closed",), (picked, calls))
    ctl._on_action(1)
    check("a second pick finds nothing left to run", picked == ["B"], picked)
    check("pick settles before the capsule fades",
          0 < dv.TOAST_PICK_SETTLE_MS < dv.TOAST_PICK_LIFE_MS)


if __name__ == "__main__":
    test_hoyo_detection()
    world = World()
    world.install()
    try:
        test_ranking(world)
        test_hoyo_takes_over(world)
        test_call_does_not_follow_alt_tab(world)
        test_chooser_offered_once(world)
        test_chooser_follows_open_games(world)
        test_pick_switches(world)
        test_record_now(world)
    finally:
        world.restore()
    test_toast_sizes()
    test_toast_hands_the_knob_over()
    print("\n%d passed, %d failed" % (len(PASS), len(FAIL)))
    if FAIL:
        print("FAILED:", ", ".join(FAIL))
        sys.exit(1)
