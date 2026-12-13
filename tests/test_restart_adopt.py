"""A restarted Nebula carries on with the file OBS is already writing.

Before this, a fresh Monitor tracked nothing, so the first game it saw went
through _stop_current_recording: a restart mid-session split the recording
in two. tools/restart_nebula.py relies on this.

    python tests/test_restart_adopt.py
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from obsauto.monitor import Monitor
from obsauto.obs_client import OBSError

results = []


def check(name, passed, detail=""):
    results.append((name, bool(passed), str(detail)))


class FakeOBS:
    def __init__(self):
        self.connected = True
        self.recording = False
        self.paused = False
        self.directory = None
        self.duration_ms = 3_300_000
        self.fail_status = 0
        self.starts = 0
        self.stops = 0

    def is_recording(self):
        return self.recording

    def get_version(self):
        return "30.2.3"

    def get_record_status(self):
        if self.fail_status:
            self.fail_status -= 1
            raise OBSError("websocket still booting")
        return {"outputActive": self.recording, "outputPaused": self.paused,
                "outputDuration": self.duration_ms if self.recording else 0,
                "outputTimecode": "00:55:00.000", "outputBytes": 1}

    def get_record_directory(self):
        return self.directory

    def stop_record(self):
        self.stops += 1
        self.recording = False
        return {"outputPath": None}

    def start_record(self):
        self.starts += 1
        self.recording = True

    def set_record_directory(self, path):
        self.directory = path


class FakeClassifier:
    def is_game(self, *a, **k):
        return True


ROOT = os.environ.get("TEMP", ".")
config = {
    "poll_interval_seconds": 1,
    "idle_timeout_seconds": 9999,
    "min_clip_seconds": 0,
    "reconnect_interval_seconds": 10,
    "holdoff_same_game_seconds": 60,
    "keep_alive_audio_processes": [],
    "recording_root": ROOT,
    "obs_path": "",
}
ZZZ = (111, "ZenlessZoneZero.exe", "ZZZ", os.path.join(ROOT, "ZZZ"))
ADV = (222, "adventure-capitalist.exe", "AdVenture Capitalist",
       os.path.join(ROOT, "AdVenture Capitalist"))


def fresh(obs, open_window=True):
    logs = []
    mon = Monitor(obs, FakeClassifier(), config, on_log=logs.append)
    mon._retarget_game_capture = lambda *a, **k: None
    mon._output_active = lambda: obs.recording
    if open_window:
        mon._adopt_until = time.monotonic() + mon.ADOPT_WINDOW_S
    return mon, logs


def obs_writing(folder, paused=False):
    obs = FakeOBS()
    obs.recording = True
    obs.paused = paused
    # OBS reports forward slashes with a backslash before the game folder.
    obs.directory = folder.replace("\\", "/").rsplit("/", 1)[0] + "\\" + \
        os.path.basename(folder)
    return obs


# ---- 1. restart onto a live ZZZ file: picked up, never stopped ----
obs = obs_writing(ZZZ[3])
mon, logs = fresh(obs)
t0 = time.time()
mon._apply_target(ZZZ)
check("restart: live file is not stopped", obs.stops == 0, obs.stops)
check("restart: no second file started", obs.starts == 0, obs.starts)
check("restart: OBS still recording", obs.recording)
check("restart: ZZZ is the tracked target", mon._recording_target == ZZZ,
      mon._recording_target)
started = mon._recording_started_at or 0
check("restart: start time counts OBS's own duration",
      abs((t0 - started) - 3300) < 5, t0 - started)
check("restart: says it picked the file up",
      any("Picked up the running recording: ZZZ" in m for m in logs), logs)
check("restart: window closes after use", mon._adopt_until is None)

# ---- 2. the window is one-shot: a later game switch splits as before ----
mon._apply_target(ADV)
check("after pick-up: a switch stops the old file", obs.stops == 1, obs.stops)
check("after pick-up: and starts the new one", obs.starts == 1, obs.starts)
check("after pick-up: new target tracked", mon._recording_target == ADV)

# ---- 3. OBS writing some other game's folder: normal stop and start ----
obs = obs_writing(ADV[3])
mon, logs = fresh(obs)
mon._apply_target(ZZZ)
check("other folder: not picked up", obs.stops == 1 and obs.starts == 1,
      (obs.stops, obs.starts))
check("other folder: window closed", mon._adopt_until is None)

# ---- 4. nothing recording: a normal start, and the window closes ----
obs = FakeOBS()
mon, logs = fresh(obs)
mon._apply_target(ZZZ)
check("idle OBS: starts a recording", obs.starts == 1 and obs.stops == 0,
      (obs.starts, obs.stops))
check("idle OBS: window closed", mon._adopt_until is None)

# ---- 5. window expired: behaves exactly as before ----
obs = obs_writing(ZZZ[3])
mon, logs = fresh(obs)
mon._adopt_until = time.monotonic() - 1
mon._apply_target(ZZZ)
check("expired window: old behaviour (stop then start)",
      obs.stops == 1 and obs.starts == 1, (obs.stops, obs.starts))

# ---- 6. never started (tests, tools): no pick-up at all ----
obs = obs_writing(ZZZ[3])
mon, logs = fresh(obs, open_window=False)
mon._apply_target(ZZZ)
check("no start(): no pick-up", obs.stops == 1, obs.stops)

# ---- 7. OBS can't answer yet: wait, don't stop, then pick up ----
obs = obs_writing(ZZZ[3])
mon, logs = fresh(obs)
obs.fail_status = 1
mon._apply_target(ZZZ)
check("OBS booting: nothing stopped", obs.stops == 0, obs.stops)
check("OBS booting: nothing tracked yet", mon._recording_target is None)
check("OBS booting: window still open", mon._adopt_until is not None)
mon._apply_target(ZZZ)
check("OBS booting: picked up on the next tick",
      mon._recording_target == ZZZ and obs.stops == 0 and obs.starts == 0,
      (mon._recording_target, obs.stops, obs.starts))

# ---- 8. a paused file is picked up paused, and resumes on activity ----
obs = obs_writing(ZZZ[3], paused=True)
mon, logs = fresh(obs)
mon._apply_target(ZZZ)
check("paused file: picked up", mon._recording_target == ZZZ and obs.stops == 0)
check("paused file: marked as an idle pause", mon._auto_paused is True
      and mon._auto_pause_reason == "idle",
      (mon._auto_paused, mon._auto_pause_reason))

# ---- 9. buffer-only game: never adopts a session file ----
obs = obs_writing(ZZZ[3])
mon, logs = fresh(obs)
mon._capture_mode = lambda basename: "buffer"
mon._apply_target(ZZZ)
check("buffer game: not picked up", obs.stops == 1, obs.stops)

# ---- 10. start() opens the window ----
obs = FakeOBS()
mon, logs = fresh(obs, open_window=False)
mon._loop = lambda: None
mon.start()
check("start() opens the pick-up window",
      mon._adopt_until is not None and mon._adopt_window_open())
mon._running = False

failed = 0
for name, passed, detail in results:
    mark = "PASS" if passed else "FAIL"
    print(f"[{mark}] {name}" + (f" — {detail}" if detail and not passed else ""))
    if not passed:
        failed += 1
print(f"\n{len(results) - failed}/{len(results)} passed")
sys.exit(1 if failed else 0)
