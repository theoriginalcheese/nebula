"""Switching games: the old file is closed before the new folder is set, and a
successful start is logged, shown and toasted.

2026-12-14 00:29:58: Roblox closed after a 33-minute file, SetRecordDirectory
failed twice because OBS was still finishing it, and the start that did land
never told the UI - a block meant to run after the retry loop sat inside it,
below the break. No window, no OBS, no footage.

    python tests/test_start_after_stop.py
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from obsauto import monitor as mon
from obsauto.obs_client import OBSError

PASS, FAIL = [], []


def check(name, ok, detail=""):
    (PASS if ok else FAIL).append(name)
    print("%-5s %s %s" % ("PASS" if ok else "FAIL", name, detail))


class Obs:
    """OBS that, like the real one, keeps the output active for a while
    after StopRecord returns and refuses SetRecordDirectory until it is done."""
    connected = True

    def __init__(self, closing_polls):
        self.active = True
        self.closing = 0
        self.closing_polls = closing_polls
        self.calls = []

    def get_record_status(self):
        if self.closing:
            self.closing -= 1
            if not self.closing:
                self.active = False
        return {"outputActive": self.active, "outputDuration": 2000000}

    def stop_record(self):
        self.calls.append("stop")
        self.closing = self.closing_polls
        if not self.closing:
            self.active = False
        return {"outputPath": None}

    def set_record_directory(self, path):
        if self.active:
            self.calls.append("dir-refused")
            raise OBSError("SetRecordDirectory failed: unknown error")
        self.calls.append("dir")

    def start_record(self):
        self.calls.append("start")
        self.active = True

    def wait_until_ready(self, timeout=0):
        return True


saved = (mon.profiles.for_game, mon.session_log.append, mon.time.sleep,
         mon.app_icons.remember)
mon.profiles.for_game = lambda *a, **k: None
mon.session_log.append = lambda *a, **k: None
mon.time.sleep = lambda s: None
mon.app_icons.remember = lambda *a, **k: None
try:
    root = tempfile.mkdtemp(prefix="nebula-start-")
    states, notes, logs = [], [], []
    obs = Obs(closing_polls=5)
    m = mon.Monitor(obs, object(), {"recording_root": root},
                    on_log=logs.append,
                    on_state=lambda **k: states.append(k),
                    on_notify=lambda ev, name, details=None: notes.append((ev, name)))
    m._capture_mode = lambda exe: "record"
    m._retarget_game_capture = lambda *a, **k: None
    m._hide_display_capture = lambda: None
    m._restore_display_capture = lambda: None
    m._obs_requests_ready = lambda: True
    m._basename_running = lambda b: False
    m._arm_reopen_cooldown = lambda b: None
    m._adopt_until = None

    roblox = (1, r"C:\R\RobloxPlayerBeta.exe", "Roblox",
              os.path.join(root, "Roblox"))
    splat = (2, r"D:\Games\Lichii\lichii.exe", "Splatoon Raiders",
             os.path.join(root, "Splatoon Raiders"))
    m._recording_target = roblox
    m._applied_capture = "record"

    m._apply_target_locked(splat, m._stop_epoch)

    check("the folder is set only after OBS let go of the old file",
          "dir-refused" not in obs.calls, repr(obs.calls))
    check("the next game starts", obs.calls[-1:] == ["start"], repr(obs.calls))
    check("the monitor holds the new target", m._recording_target == splat)
    check("the UI is told which game is recording",
          any(s.get("game") == "Splatoon Raiders" for s in states), repr(states))
    check("the start toast fires", ("start", "Splatoon Raiders") in notes,
          repr(notes))
    check("the start is logged",
          any("Recording started: Splatoon Raiders" in l for l in logs),
          repr(logs[-3:]))
    check("elapsed starts counting", m._recording_started_at is not None)

    # A start that fails every time still says nothing started.
    states.clear(); notes.clear()
    obs2 = Obs(closing_polls=0)
    obs2.active = False
    obs2.set_record_directory = lambda p: (_ for _ in ()).throw(
        OBSError("SetRecordDirectory failed: unknown error"))
    m.obs = obs2
    m._recording_target = None
    m._applied_capture = None
    m._apply_target_locked(roblox, m._stop_epoch)
    check("a failed start leaves no target", m._recording_target is None)
    check("a failed start shows no game",
          not any(s.get("game") for s in states), repr(states))
    check("a failed start fires no toast", notes == [], repr(notes))

    # A file held across a switch (Discord call) moves to its main game.
    def held_file(games, name):
        """games: [(target, seconds on it)]. Returns (monitor, obs, path)."""
        first = games[0][0]
        os.makedirs(first[3], exist_ok=True)
        path = os.path.join(first[3], name)
        with open(path, "wb") as f:
            f.write(b"x" * 1234)
        o = Obs(closing_polls=0)
        o.stop_record = lambda: (setattr(o, "active", False)
                                 or {"outputPath": path})
        m.obs = o
        m._recording_target = games[-1][0]
        t, fg = 0.0, []
        for target, secs in games:
            fg.append((target, t))
            t += secs
        m._file_games = fg
        return o, path, t

    real_mono = mon.time.monotonic
    try:
        o, path, end = held_file([(splat, 180), (roblox, 1800)], "a.mkv")
        mon.time.monotonic = lambda: end
        m._stop_current_recording("Roblox")
        moved = os.path.join(roblox[3], "a.mkv")
        check("a mostly-Roblox file moves to Roblox",
              os.path.exists(moved) and not os.path.exists(path))
        check("the move keeps every byte",
              os.path.exists(moved) and os.path.getsize(moved) == 1234)
        check("the list is cleared after the stop", m._file_games == [])

        o, path, end = held_file([(roblox, 1800), (splat, 60)], "b.mkv")
        mon.time.monotonic = lambda: end
        m._stop_current_recording("Splatoon Raiders")
        check("a mostly-first-game file stays put", os.path.exists(path))

        o, path, end = held_file([(splat, 10), (roblox, 600)], "c.mkv")
        with open(os.path.join(roblox[3], "c.mkv"), "wb") as f:
            f.write(b"other")
        mon.time.monotonic = lambda: end
        m._stop_current_recording("Roblox")
        check("never overwrites a file of the same name",
              os.path.exists(path)
              and os.path.getsize(os.path.join(roblox[3], "c.mkv")) == 5)

        m._file_games = [(splat, 0.0)]
        o, path, end = held_file([(splat, 600)], "d.mkv")
        mon.time.monotonic = lambda: end
        m._stop_current_recording("Splatoon Raiders")
        check("a one-game file is never moved", os.path.exists(path))

        # Stale A->B list from a dial Stop; then a Desktop file is stopped.
        desk = os.path.join(root, "Desktop")
        os.makedirs(desk, exist_ok=True)
        dpath = os.path.join(desk, "e.mkv")
        with open(dpath, "wb") as f:
            f.write(b"d")
        m.obs = Obs(closing_polls=0)
        m.obs.stop_record = lambda: (setattr(m.obs, "active", False)
                                     or {"outputPath": dpath})
        m._file_games = [(splat, 0.0), (roblox, 10.0)]
        mon.time.monotonic = lambda: 5000.0
        m._stop_current_recording("unknown")
        check("a leftover list never moves a Desktop file", os.path.exists(dpath))
    finally:
        mon.time.monotonic = real_mono

    # Stale list from a dial Stop does not leak into a later held file.
    m._file_games = [(splat, -99999.0)]
    m._recording_target = roblox
    m.obs = Obs(closing_polls=0)
    saved_pi = mon._process_info
    mon._process_info = lambda pid: (None, None)
    m.on_state = lambda **k: None
    try:
        m._retarget_live(splat)
    finally:
        mon._process_info = saved_pi
    check("a stale game list is restarted on a live switch",
          [t for t, _ in m._file_games] == [roblox, splat], repr(m._file_games))
finally:
    (mon.profiles.for_game, mon.session_log.append, mon.time.sleep,
     mon.app_icons.remember) = saved

print("\n%d passed, %d failed" % (len(PASS), len(FAIL)))
sys.exit(1 if FAIL else 0)
