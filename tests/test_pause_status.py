"""A deliberate pause must never read as a fault, and an idle pause waits
for the game to come back before it resumes.

Two things are pinned here:

1. "Pause monitoring" used to go through `NebulaHost._stop()`, which drops
   the OBS websocket. The hero card then showed frame 2h - the ember
   `Can't reach OBS` / `Retry now` - for a connection that was never lost,
   with no way back to monitoring. It now keeps the socket and reports its
   own `monitoring_paused` state.
2. Alt-tab is not a pause. The file keeps rolling, locked on the same
   game. Idle pauses, a manual pause pauses, and a Moonlight session
   pauses when its stream drops. A live Discord call holds through idle.

    python tests/test_pause_status.py
"""
from __future__ import annotations

import os
import sys
import traceback

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from spike import host as host_mod
from spike.host import NebulaHost
from spike.app import Api
from obsauto import monitor as mon

# Never launch or probe real OBS from tests.
host_mod.ensure_obs_running = lambda *a, **k: None
host_mod.is_obs_running = lambda: False

PASS, FAIL = [], []


def check(name, ok, detail=""):
    (PASS if ok else FAIL).append(name)
    print("%-5s %-52s %s" % ("PASS" if ok else "FAIL", name, detail))


CFG = {"obs_host": "localhost", "obs_port": 4455,
       "recording_root": "D:/OBS Recordings",
       "toggle_hotkey": "`", "toggle_hotkey_scancode": 41,
       "replay_hotkey": "f9", "palette_hotkey": "ctrl+k",
       "obs_path": "", "obs_password": "",
       "idle_timeout_seconds": 4, "reconnect_interval_seconds": 10}


class FakeOBS:
    def __init__(self):
        self.connected = True
        self.recording = False
        self.paused = False
        self.last_handshake_ms = 12

    def connect(self):
        self.connected = True

    def disconnect(self):
        self.connected = False

    def get_record_status(self):
        return {"outputActive": self.recording, "outputPaused": self.paused,
                "outputDuration": 5000, "outputBytes": 1024}


class FakeMonitor:
    def __init__(self):
        self._running = True
        self._recording_target = None

    def start(self):
        self._running = True

    def stop(self, keep_recording=False):
        self._running = False
        self.kept_recording = keep_recording


def make_host():
    host = NebulaHost(dict(CFG))
    host.obs = FakeOBS()
    host.monitor = FakeMonitor()
    host._obs_connected = True
    return host


def stub_api(host):
    api = Api.__new__(Api)
    api.cfg = dict(CFG)
    api._host = host
    return api


# --- 1. pausing the watcher is not a disconnection --------------------------

def test_pause_monitoring_keeps_obs():
    host = make_host()
    host.pause_monitoring()
    check("the websocket is still up", host.obs.connected is True)
    check("the watcher is stopped", host.monitor._running is False)
    check("state says so", host.hero_state() == "monitoring_paused",
          host.hero_state())
    status = host.tray_status()
    check("tray heading is not a fault", status["heading"] == "Monitoring paused",
          status["heading"])
    check("tray detail explains the consequence",
          status["detail"] == "Nothing will record until you resume",
          status["detail"])
    host.quit()


def test_resume_monitoring_needs_no_reconnect():
    host = make_host()
    host.pause_monitoring()
    host.obs.connect = lambda: check("resume did not reconnect", False,
                                     "OBS was never disconnected")
    host.resume_monitoring()
    check("the watcher is back", host.monitor._running is True)
    check("state is idle again", host.hero_state() == "idle", host.hero_state())
    host.quit()


def test_a_live_recording_still_wins():
    host = make_host()
    host.obs.recording = True   # the poll inside pause_monitoring re-reads OBS
    host.pause_monitoring()
    check("recording is reported over the pause",
          host.hero_state() == "recording", host.hero_state())
    check("pausing the watcher leaves the file rolling",
          host.monitor.kept_recording is True)
    host.quit()


def test_hero_card_offers_a_way_back():
    host = make_host()
    host.pause_monitoring()
    hero = stub_api(host)._hero()
    check("no ember tint", not hero["tint"], hero["tint"])
    check("eyebrow names the pause", hero["eyebrow"] == "Monitoring paused",
          hero["eyebrow"])
    check("title is not the disconnect copy",
          hero["title"] == "Monitoring paused", hero["title"])
    check("hint says OBS is still connected",
          "still connected" in hero["hint"], hero["hint"])
    check("resume is offered", "Resume monitoring" in hero["actions"],
          str(hero["actions"]))
    check("resume is clickable", "Resume monitoring" in hero["actions_enabled"])
    check("no frozen readouts", hero["show_readouts"] is False)
    host.quit()


def test_hero_action_routes_resume():
    host = make_host()
    host.pause_monitoring()
    api = stub_api(host)
    check("the button is a known action",
          api.hero_action("Resume monitoring")["ok"] is True)
    check("and pause is too", api.hero_action("Pause monitoring")["ok"] is True)
    host.quit()


# --- 2. an idle pause waits for the game ------------------------------------

class FakeClassifier:
    """Cache-only classify, the way the loop's gate is allowed to ask."""

    GAMES = {"game.exe": "Some Game", "other.exe": "Another Game"}

    def peek(self, exe_path, proc_name):
        name = self.GAMES.get(os.path.basename(exe_path or "").lower())
        return ("game", name) if name else ("non_game", None)


class GateMonitor(mon.Monitor):
    """Just the pause bookkeeping - no OBS, no loop."""

    def __init__(self):
        self.classifier = FakeClassifier()
        self._recording_target = (4242, "game.exe", "Some Game", "D:/x")
        self._auto_paused = True
        self._auto_pause_reason = "idle"
        self._hidden_display = []
        self.logged = []

    def log(self, msg):
        self.logged.append(msg)


def test_alt_tab_is_not_a_pause():
    m = GateMonitor()
    paused, reason = m._should_auto_pause(
        is_idle=False, is_gated=False, gate_open=True,
        audio_alive=False, in_discord_call=False)
    check("a game in the background keeps rolling", paused is False, reason)
    paused, reason = m._should_auto_pause(
        is_idle=True, is_gated=False, gate_open=True,
        audio_alive=False, in_discord_call=False)
    check("idle still pauses", paused is True and reason == "idle", reason)
    paused, _reason = m._should_auto_pause(
        is_idle=True, is_gated=False, gate_open=True,
        audio_alive=True, in_discord_call=False)
    check("audio keep-alive holds through idle", paused is False)
    paused, _reason = m._should_auto_pause(
        is_idle=True, is_gated=False, gate_open=True,
        audio_alive=False, in_discord_call=True)
    check("a discord call holds through idle", paused is False)
    paused, reason = m._should_auto_pause(
        is_idle=True, is_gated=True, gate_open=False,
        audio_alive=False, in_discord_call=False)
    check("a dropped stream pauses", paused is True and reason == "session", reason)
    paused, _reason = m._should_auto_pause(
        is_idle=True, is_gated=True, gate_open=True,
        audio_alive=False, in_discord_call=False)
    check("a live stream ignores idle", paused is False)


class SceneOBS:
    def __init__(self):
        self.enabled = {26: True, 40: True}
        self.calls = []

    def get_current_program_scene(self):
        return "Scene"

    def get_scene_item_list(self, _scene):
        return [
            {"sourceName": "Display Capture", "inputKind": "monitor_capture",
             "sceneItemEnabled": self.enabled[26], "sceneItemId": 26},
            {"sourceName": "Game Capture (Auto)", "inputKind": "game_capture",
             "sceneItemEnabled": self.enabled[40], "sceneItemId": 40},
        ]

    def set_scene_item_enabled(self, scene, item_id, enabled):
        self.enabled[item_id] = enabled
        self.calls.append((scene, item_id, enabled))


def test_display_capture_hides_for_the_recording():
    m = GateMonitor()
    m.obs = SceneOBS()
    m._hide_display_capture()
    check("display capture is hidden", m.obs.enabled[26] is False)
    check("game capture is untouched", m.obs.enabled[40] is True)
    m._hide_display_capture()
    check("hiding again does not bring it back",
          m.obs.calls.count(("Scene", 26, False)) == 1)
    m._restore_display_capture()
    check("display capture returns when the file closes",
          m.obs.enabled[26] is True)
    m.logged.clear()
    m.obs.enabled[26] = False
    m._hidden_display = []
    m._hide_display_capture()
    m._restore_display_capture()
    check("a display the user had off stays off", m.obs.enabled[26] is False)
    check("nothing was logged as restored",
          not any("restored" in line for line in m.logged))


def main():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in tests:
        print("\n--- %s" % fn.__name__.replace("test_", "").replace("_", " "))
        try:
            fn()
        except Exception:
            check(fn.__name__, False, "raised")
            traceback.print_exc()

    print("\n%s (%d checks)" % ("ALL PASS" if not FAIL else "FAILED",
                                len(PASS) + len(FAIL)))
    if FAIL:
        for name in FAIL:
            print("  FAIL %s" % name)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
