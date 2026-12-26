"""OBS idle scene switching (obsauto/idle_scene.py), against a fake OBS."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from obsauto import idle_scene
from obsauto.idle_scene import IdleScene
from obsauto.obs_client import OBSClient


class FakeOBS:
    """Just the requests the idle scene sends, plus the client's own mapping."""

    def __init__(self, scenes=("Game", "Chat"), current="Game"):
        self.scenes = list(scenes)
        self.current = current
        self.calls = []
        self.inputs = []
        self.input_settings = {}
        self.settings_updates = []
        self.idle_scene_name = None
        self.record_scene_name = None
        self.before_start_record = None
        self.started = []

    def call(self, request, data=None):
        self.calls.append((request, data))
        if request == "GetSceneList":
            return {"scenes": [{"sceneName": s} for s in self.scenes]}
        if request == "GetCurrentProgramScene":
            return {"currentProgramSceneName": self.current}
        if request == "SetCurrentProgramScene":
            self.current = data["sceneName"]
            return {}
        if request == "CreateScene":
            self.scenes.append(data["sceneName"])
            return {}
        if request == "CreateInput":
            self.inputs.append(data)
            self.input_settings[data["inputName"]] = dict(data.get("inputSettings") or {})
            return {}
        if request == "GetInputSettings":
            name = data["inputName"]
            return {"inputSettings": dict(self.input_settings.get(name) or {})}
        if request == "SetInputSettings":
            name = data["inputName"]
            current = dict(self.input_settings.get(name) or {})
            incoming = data.get("inputSettings") or {}
            if data.get("overlay", True):
                current.update(incoming)
            else:
                current = dict(incoming)
            self.input_settings[name] = current
            self.settings_updates.append(data)
            return {}
        if request == "PressInputPropertiesButton":
            return {}
        if request == "StartRecord":
            self.started.append(self.current)
            return {}
        raise AssertionError(request)

    get_program_scene_raw = OBSClient.get_program_scene_raw
    get_current_program_scene = OBSClient.get_current_program_scene
    start_record = OBSClient.start_record

    def log(self, msg):
        pass


def make(config=None, **kw):
    obs = FakeOBS(**kw)
    cfg = {"idle_scene_enabled": True, "idle_scene_name": "Nebula Idle"}
    cfg.update(config or {})
    saved = []
    sw = IdleScene(obs, cfg, save=lambda c: saved.append(dict(c)))
    return obs, cfg, sw, saved


def test_creates_scene_once_with_browser_source():
    real = idle_scene.install_html
    idle_scene.install_html = lambda log: "C:/somewhere/p.html"
    try:
        obs, cfg, sw, _ = make()
        sw.ensure()
    finally:
        idle_scene.install_html = real
    sw.ensure()
    assert obs.scenes.count("Nebula Idle") == 1
    assert len(obs.inputs) == 1
    src = obs.inputs[0]
    assert src["inputKind"] == "browser_source"
    assert src["inputSettings"]["local_file"].endswith("p.html")
    assert src["inputSettings"]["shutdown"] is True
    assert src["inputSettings"]["fps_custom"] is True
    assert src["inputSettings"]["fps"] == 30
    assert cfg["idle_scene_record_scene"] == "Game"


def test_existing_scene_is_left_alone():
    real = idle_scene.install_html
    idle_scene.install_html = lambda log: "C:/somewhere/p.html"
    try:
        obs, cfg, sw, _ = make(scenes=("Game", "Nebula Idle"))
        obs.input_settings["Nebula Idle Scene"] = {
            "local_file": "C:/somewhere/p.html",
            "shutdown": False,
            "fps_custom": False,
        }
        sw.ensure()
    finally:
        idle_scene.install_html = real
    assert not obs.inputs
    assert not any(c[0] == "CreateScene" for c in obs.calls)
    assert obs.input_settings["Nebula Idle Scene"]["shutdown"] is True
    assert obs.input_settings["Nebula Idle Scene"]["fps"] == 30


def test_goes_idle_when_nothing_records_and_back_for_a_game():
    obs, cfg, sw, _ = make(scenes=("Game", "Nebula Idle"))
    sw.tick(want_idle=True)
    assert obs.current == "Nebula Idle"
    # While idle, lookups answer with the recording scene.
    assert obs.get_current_program_scene() == "Game"
    sw.tick(want_idle=False)
    assert obs.current == "Game"


def test_town_shows_at_once_even_with_an_old_delay_saved():
    # config.json files written before the delay was dropped still say 8.
    obs, cfg, sw, _ = make({"idle_scene_delay_seconds": 8},
                           scenes=("Game", "Nebula Idle"))
    sw.tick(True)
    assert obs.current == "Nebula Idle"


def test_start_record_leaves_idle_first():
    obs, cfg, sw, _ = make(scenes=("Game", "Nebula Idle"))
    sw.tick(True)
    assert obs.current == "Nebula Idle"
    obs.start_record()
    assert obs.started == ["Game"]


def test_remembers_the_scene_you_were_on():
    obs, cfg, sw, saved = make(scenes=("Game", "Chat", "Nebula Idle"), current="Chat")
    sw.tick(True)
    assert cfg["idle_scene_record_scene"] == "Chat"
    sw.tick(False)
    assert obs.current == "Chat"
    assert saved


def test_obs_restarted_on_idle_goes_back_to_saved_scene():
    obs, cfg, sw, _ = make({"idle_scene_record_scene": "Chat"},
                           scenes=("Game", "Chat", "Nebula Idle"),
                           current="Nebula Idle")
    sw.tick(False)
    assert obs.current == "Chat"


def test_switched_off_returns_to_recording_scene():
    obs, cfg, sw, _ = make(scenes=("Game", "Nebula Idle"))
    sw.tick(True)
    cfg["idle_scene_enabled"] = False
    sw.tick(True)
    assert obs.current == "Game"
    sw.tick(True)
    assert obs.current == "Game"
    assert obs.get_current_program_scene() == "Game"


def test_no_idle_scene_in_obs_does_nothing_when_disabled():
    obs, cfg, sw, _ = make({"idle_scene_enabled": False})
    sw.tick(True)
    assert obs.current == "Game"
    assert not any(c[0] in ("CreateScene", "SetCurrentProgramScene") for c in obs.calls)


def test_off_since_a_run_that_quit_on_idle_still_leaves_it():
    obs, cfg, sw, _ = make({"idle_scene_enabled": False,
                            "idle_scene_record_scene": "Game"},
                           scenes=("Game", "Nebula Idle"), current="Nebula Idle")
    sw.tick(True)
    assert obs.current == "Game"


def test_renamed_while_showing_is_not_remembered_as_recording_scene():
    obs, cfg, sw, _ = make(scenes=("Game", "Nebula Idle", "Paper"))
    sw.tick(True)
    assert obs.current == "Nebula Idle"
    cfg["idle_scene_name"] = "Paper"
    sw.tick(False)
    assert obs.current == "Game"
    assert cfg["idle_scene_record_scene"] == "Game"


def test_default_save_is_looked_up_late():
    from obsauto import config as config_module
    real = config_module.save_config
    seen = []
    config_module.save_config = lambda c: seen.append(c)
    try:
        obs = FakeOBS(scenes=("Game", "Nebula Idle"), current="Game")
        sw = IdleScene(obs, {})
        sw.tick(True)
    finally:
        config_module.save_config = real
    assert seen and seen[-1]["idle_scene_record_scene"] == "Game"


def main():
    tests = [(n, f) for n, f in sorted(globals().items())
             if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print("PASS  %s" % name)
        except Exception as exc:
            failed += 1
            print("FAIL  %s  %r" % (name, exc))
    print("\n%d passed, %d failed" % (len(tests) - failed, failed))
    return 1 if failed else 0


class GapOBS(FakeOBS):
    """The recording scene's items, for the town layer."""

    def __init__(self, items=()):
        super().__init__(scenes=("Game", "Nebula Idle"))
        self.items = [dict(i) for i in items]
        self.toggles = []
        self.fail = False

    def call(self, request, data=None):
        got = super().call(request, data)
        if request == "CreateInput":
            self.items.append({"sourceName": data["inputName"], "sceneItemId": 77,
                               "sceneItemEnabled": data["sceneItemEnabled"]})
            return {"sceneItemId": 77}
        return got

    def get_scene_item_list(self, scene):
        assert scene == "Game"
        return [dict(i) for i in self.items]

    def set_scene_item_enabled(self, scene, item_id, enabled):
        if self.fail:
            raise RuntimeError("OBS said no")
        self.toggles.append((scene, item_id, enabled))
        for item in self.items:
            if item["sceneItemId"] == item_id:
                item["sceneItemEnabled"] = enabled


def make_gap(items=(), enabled=True):
    obs = GapOBS(items)
    clock = [100.0]
    logs = []
    gap = idle_scene.GapTown(obs, {"idle_scene_enabled": enabled},
                             log=logs.append, clock=lambda: clock[0],
                             install=lambda log: "C:/somewhere/gap.html")
    return obs, gap, clock, logs


LAYER = {"sourceName": "Nebula Town (between games)", "sceneItemId": 5,
         "sceneItemEnabled": False}


def test_gap_layer_is_added_hidden_to_the_recording_scene():
    obs, gap, clock, _ = make_gap()
    gap.tick(recording=True, game_gone=False, in_call=True)
    gap.tick(recording=True, game_gone=False, in_call=True)
    assert len(obs.inputs) == 1
    assert obs.inputs[0]["sceneName"] == "Game"
    assert obs.inputs[0]["sceneItemEnabled"] is False
    assert obs.inputs[0]["inputSettings"]["shutdown"] is True
    assert obs.inputs[0]["inputSettings"]["fps"] == 30
    assert obs.toggles == []


def test_gap_shows_town_mid_call_without_switching_scene():
    obs, gap, clock, _ = make_gap([LAYER])
    gap.tick(recording=True, game_gone=True, in_call=True)
    assert obs.toggles == []          # a relaunching game is not a gap yet
    clock[0] += idle_scene.GAP_DELAY_S
    gap.tick(recording=True, game_gone=True, in_call=True)
    gap.tick(recording=True, game_gone=True, in_call=True)
    assert obs.toggles == [("Game", 5, True)]
    assert obs.current == "Game"      # the mic and Discord live in this scene
    assert not obs.inputs


def test_gap_hides_for_the_next_game():
    obs, gap, clock, _ = make_gap([LAYER])
    gap.tick(recording=True, game_gone=True, in_call=True)
    clock[0] += idle_scene.GAP_DELAY_S
    gap.tick(recording=True, game_gone=True, in_call=True)
    gap.tick(recording=True, game_gone=False, in_call=True)
    assert obs.toggles[-1] == ("Game", 5, False)


def test_gap_stays_until_the_file_closes_after_the_call():
    obs, gap, clock, _ = make_gap([LAYER])
    gap.tick(recording=True, game_gone=True, in_call=True)
    clock[0] += idle_scene.GAP_DELAY_S
    gap.tick(recording=True, game_gone=True, in_call=True)
    gap.tick(recording=True, game_gone=True, in_call=False)
    assert len(obs.toggles) == 1      # no flash of black before the stop
    gap.tick(recording=False, game_gone=True, in_call=False)
    assert obs.toggles[-1] == ("Game", 5, False)


def test_gap_does_nothing_outside_a_call_or_recording():
    for kw in ({"recording": True, "in_call": False},
               {"recording": False, "in_call": True}):
        obs, gap, clock, _ = make_gap([LAYER])
        for _ in range(3):
            gap.tick(game_gone=True, **kw)
            clock[0] += 60
        assert obs.toggles == []


def test_gap_left_on_by_a_crash_is_hidden_again():
    obs, gap, clock, _ = make_gap([dict(LAYER, sceneItemEnabled=True)])
    gap.tick(recording=True, game_gone=False, in_call=True)
    assert obs.toggles == [("Game", 5, False)]


def test_gap_switched_off_adds_nothing_and_hides():
    obs, gap, clock, _ = make_gap(enabled=False)
    gap.tick(recording=True, game_gone=True, in_call=True)
    assert not obs.inputs and not obs.toggles


def test_gap_left_on_is_hidden_even_when_switched_off():
    obs, gap, clock, _ = make_gap([dict(LAYER, sceneItemEnabled=True)], enabled=False)
    gap.tick(recording=True, game_gone=False, in_call=True)
    assert obs.toggles == [("Game", 5, False)]
    assert not obs.inputs


def test_gap_layer_deleted_in_obs_is_made_again():
    obs, gap, clock, _ = make_gap([LAYER])
    gap.tick(recording=True, game_gone=True, in_call=True)
    clock[0] += idle_scene.GAP_DELAY_S
    obs.items, obs.fail = [], True
    gap.tick(recording=True, game_gone=True, in_call=True)
    obs.fail = False
    gap.tick(recording=True, game_gone=True, in_call=True)
    assert obs.toggles == [("Game", 77, True)]


def test_gap_page_is_refreshed_for_an_existing_layer():
    obs, gap, clock, _ = make_gap([LAYER])
    written = []
    gap._install = lambda log: written.append(1) or "C:/somewhere/gap.html"
    gap.tick(recording=False, game_gone=True, in_call=False)
    gap.tick(recording=False, game_gone=True, in_call=False)
    assert written == [1] and not obs.inputs


def test_monitor_wires_the_gap_town():
    from obsauto import monitor
    m = monitor.Monitor.__new__(monitor.Monitor)
    hidden = []
    m._gap_town = type("G", (), {"hide": lambda self: hidden.append(1)})()
    m._recording_target = (1, "old.exe", "Old", "C:/x")
    m._file_games = []
    m._capture_mode = lambda exe: "record"
    m._retarget_game_capture = lambda path: None
    m.obs = type("O", (), {"set_record_directory": lambda self, f: None})()
    m.on_state = lambda **k: None
    m.on_log = lambda msg: None
    m.on_notify = lambda *a, **k: None
    real = monitor.os.makedirs, monitor._process_info
    monitor.os.makedirs = lambda *a, **k: None
    monitor._process_info = lambda pid: ("C:/x/new.exe", "new.exe")
    m.classifier, m.config = None, {}
    try:
        m._retarget_live((2, "new.exe", "New", "C:/x"))
    finally:
        monitor.os.makedirs, monitor._process_info = real
    assert hidden == [1]


def test_gap_retries_after_obs_refuses():
    obs, gap, clock, logs = make_gap([LAYER])
    gap.tick(recording=True, game_gone=True, in_call=True)
    clock[0] += idle_scene.GAP_DELAY_S
    obs.fail = True
    gap.tick(recording=True, game_gone=True, in_call=True)
    gap.tick(recording=True, game_gone=True, in_call=True)
    fails = [m for m in logs if "Between-games town failed" in m]
    assert len(fails) == 1            # one line, not one per second
    obs.fail = False
    gap.tick(recording=True, game_gone=True, in_call=True)
    assert obs.toggles == [("Game", 5, True)]


def test_gap_page_is_the_town_without_the_not_recording_caption():
    with open(idle_scene.bundled_html(), encoding="utf-8") as fh:
        page = fh.read()
    gap = idle_scene.gap_page(page)
    assert "Not recording" in page and "Not recording" not in gap
    assert len(page) - len(gap) == len("Not recording")


def test_hidden_gap_source_is_told_to_unload():
    obs, gap, clock, _ = make_gap([LAYER])
    obs.input_settings["Nebula Town (between games)"] = {
        "local_file": "C:/somewhere/gap.html",
        "shutdown": False,
        "fps_custom": False,
    }
    gap.tick(recording=False, game_gone=True, in_call=False)
    assert obs.input_settings["Nebula Town (between games)"]["shutdown"] is True
    assert obs.input_settings["Nebula Town (between games)"]["fps"] == 30
    assert not obs.inputs


def test_idle_page_draws_at_source_size_and_sleeps_when_hidden():
    with open(idle_scene.bundled_html(), encoding="utf-8") as fh:
        page = fh.read()
    assert "const scale=1,w=Math.round(W*scale)" in page
    assert "obsSourceVisibleChanged" in page
    assert "devicePixelRatio" in page  # still read, no longer used to oversample
    assert "fps:30" in page
    assert "powerPreference:'low-power'" in page
    assert "shadowMap.enabled=true" in page
    assert "samples:Math.min(4,gl.getParameter(gl.MAX_SAMPLES))" in page
    assert "for(int i=0;i<24;i++)" in page
    assert "Math.min(dt,0.25)" in page
    assert "exp(-s*.18)" in page
    assert "T.HalfFloatType:T.UnsignedByteType" in page
    assert "Math.round(w*.6)" in page
    assert "softKey(shader);focusMask(shader)" in page
    assert "key.castShadow=true" in page
    assert "key.shadow.mapSize.set(2048,2048)" in page
    assert "requestAnimationFrame" not in page.split("OBS idle scene")[-1]


if __name__ == "__main__":
    raise SystemExit(main())
