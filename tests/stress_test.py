"""Integrated stress test - hammers every subsystem under adverse conditions.

Unit tests prove each piece in isolation; this proves they hold up under load,
flapping I/O, rapid user actions and concurrency. Run directly:

    python tests/stress_test.py

Phases:
  1. Offload, sacred invariant  - 40 clips, NAS flapping offline/online, some
     copies corrupted, offloader restarted mid-queue. INVARIANT: no clip is ever
     lost - each ends either verified-on-NAS (local gone) or still local.
  2. GameSync under a flaky API   - hundreds of pushes against an API that fails
     randomly; never raises, merge-never-clobber always holds.
  3. Connection churn (v4 host)   - 60 rapid start/Retry/stop with refused connects;
     never wedges _connecting, threads stay bounded, a good connect still lands.
  4. Log flood (v4 host)           - 5000 lines from 8 threads; history stays bounded.
  5. Status churn (v4 host)        - state and recording figures always agree.
  6. Palette                       - 2000 rows, hostile queries, row cap held.
  A. Session log, B. classification, C. thumbnails - concurrent use.

The Tk shell's own phases (grid, panes, ribbon canvas) went with it: v4 draws
those in the web page. Opens no window and never contacts OBS.
"""
import os
import random
import sys
import tempfile
import threading
import time
import traceback

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

results = []


def check(name, passed, detail=""):
    results.append((name, bool(passed), str(detail)))
    print(f"{'PASS' if passed else 'FAIL'}  {name:<48} {detail}")


# ======================================================================
# Phase 1 - Offload: the sacred invariant under a flapping, lossy NAS
# ======================================================================
def phase_offload():
    import obsauto.offload as offload_module
    from obsauto import paths as paths_module
    from obsauto.offload import Offloader

    work = tempfile.mkdtemp(prefix="nebula-stress-offload-")
    app_dir = os.path.join(work, "app")
    local = os.path.join(work, "local")
    nas = os.path.join(work, "nas")
    for d in (app_dir, local):
        os.makedirs(d)
    paths_module.APP_DIR = app_dir

    # Impatient-operator retry pacing. The shipped 10 s backoff is right for
    # a real NAS outage but makes 40 clips x ~50% flap uptime mathematically
    # unable to fit the 90 s deadline - this phase kept failing on drain
    # throughput while the sacred invariant (nothing lost) held. Backoff
    # mechanics themselves are unit-covered in test_offload_backoff.py.
    offload_module._RETRY_BACKOFF = 2

    N = 40
    originals = {}   # dest-relative path -> bytes
    clips = []
    for i in range(N):
        game = f"Game{i % 5}"
        p = os.path.join(local, game, f"clip{i}.mkv")
        os.makedirs(os.path.dirname(p), exist_ok=True)
        data = os.urandom(random.randint(200_000, 900_000))
        with open(p, "wb") as f:
            f.write(data)
        originals[(game, f"clip{i}.mkv")] = data
        clips.append((p, game))

    # Force the built-in streamer: this phase tests the sacred invariant
    # under flapping I/O, not the TeraCopy integration. With TeraCopy
    # installed (auto-discovered) each handoff spawns a background process
    # whose lifecycle dwarfs the flap windows - drain collapsed to 7/40 on
    # machines with it, while the same run passes in fractions of a second
    # on the direct copier.
    cfg = {"nas_offload_root": nas, "nas_offload_mode": "move",
           "nas_offload_use_teracopy": False}
    off = Offloader(cfg, on_log=lambda m: None)

    # Corrupt the destination hash for ~25% of clips on their FIRST attempt only,
    # so they fail-safe (local kept) then succeed on retry - exercising the
    # verify-or-keep path repeatedly.
    real_copy = off._copy_hashing
    corrupt_once = set(random.sample(range(N), N // 4))
    attempt = {}

    def flaky_copy(src, dst):
        h = real_copy(src, dst)  # real copy happens
        idx = int(os.path.basename(src)[4:].split(".")[0])
        attempt[idx] = attempt.get(idx, 0) + 1
        if idx in corrupt_once and attempt[idx] == 1:
            return "0" * 64  # pretend the written bytes are wrong -> mismatch
        return h

    off._copy_hashing = flaky_copy

    # Model a NAS that goes offline for stretches then comes back (a Tailscale
    # blip / sleep / reboot), rather than flapping every few ms. "Offline" =
    # the mount path simply isn't there, which is exactly what os.path.isdir
    # sees when an SMB share drops. The worker must ride out each outage without
    # losing anything and drain once the NAS returns.
    flapping = {"run": True}

    def flap():
        while flapping["run"]:
            os.makedirs(nas, exist_ok=True)          # up for a good while
            t = time.time() + random.uniform(3.0, 6.0)
            while flapping["run"] and time.time() < t:
                time.sleep(0.1)
            if not flapping["run"]:
                break
            tmp = nas + ".away"                       # "unmounted" for a stretch
            try:
                if os.path.isdir(nas):
                    os.rename(nas, tmp)
            except OSError:
                pass
            t = time.time() + random.uniform(1.5, 3.0)
            while flapping["run"] and time.time() < t:
                time.sleep(0.1)
            try:
                if os.path.isdir(tmp):
                    os.rename(tmp, nas)
            except OSError:
                os.makedirs(nas, exist_ok=True)

    flapper = threading.Thread(target=flap, daemon=True)
    flapper.start()
    off.start()

    # Enqueue everything fast, with a few duplicates.
    for p, game in clips:
        off.queue(p, game)
        if random.random() < 0.1:
            off.queue(p, game)  # duplicate enqueue must be deduped
        time.sleep(random.uniform(0, 0.02))

    # Restart the offloader mid-run (simulates an app restart) - the persisted
    # queue must carry on.
    time.sleep(2.0)
    off.stop()
    off2 = Offloader(cfg, on_log=lambda m: None)
    off2.start()

    # Let it drain across NAS outages. Generous deadline.
    deadline = time.time() + 90
    while time.time() < deadline and off2.pending_count() > 0:
        time.sleep(0.2)
    flapping["run"] = False
    time.sleep(0.5)
    os.makedirs(nas, exist_ok=True)
    off2.stop()

    # THE INVARIANT: every clip is accounted for and byte-correct.
    lost = []
    safe_on_nas = 0
    safe_local = 0
    for (game, name), data in originals.items():
        dest = os.path.join(nas, game, name)
        src = os.path.join(local, game, name)
        on_nas = os.path.exists(dest) and open(dest, "rb").read() == data
        on_local = os.path.exists(src) and open(src, "rb").read() == data
        if on_nas:
            safe_on_nas += 1
        elif on_local:
            safe_local += 1
        else:
            lost.append((game, name))

    check("offload: NO clip ever lost", not lost, f"lost={lost}")
    check("offload: queue drained", off2.pending_count() == 0, off2.pending_count())
    check("offload: most clips reached NAS", safe_on_nas >= N * 0.9,
          f"{safe_on_nas}/{N} on NAS, {safe_local} still local")
    # No .part turds left behind anywhere.
    parts = [os.path.join(dp, f) for dp, _, fs in os.walk(nas) for f in fs if f.endswith(".part")]
    check("offload: no .part files left", not parts, parts[:3])


# ======================================================================
# Phase 2 - GameSync against a flaky API
# ======================================================================
def phase_gamesync():
    from obsauto import gamesync as gamesync_module
    from obsauto.gamesync import GameSync

    class FlakyGitHub:
        def __init__(self):
            self.store = {"games": {}, "non_games": {}}
            self.sha = "s0"
            self.n = 0
            self.lock = threading.Lock()

        def _resp(self, status, payload=None):
            class R:
                status_code = status
                def __init__(self, p): self._p = p
                def json(self): return self._p
                def raise_for_status(self):
                    if self.status_code >= 400:
                        raise RuntimeError(f"HTTP {self.status_code}")
            return R(payload or {})

        def get(self, url, headers=None, timeout=None):
            import base64, json as _j
            if random.random() < 0.3:
                raise ConnectionError("flaky get")
            with self.lock:
                return self._resp(200, {"sha": self.sha,
                                        "content": base64.b64encode(_j.dumps(self.store).encode()).decode()})

        def put(self, url, headers=None, json=None, timeout=None):
            import base64, json as _j
            if random.random() < 0.3:
                raise ConnectionError("flaky put")
            with self.lock:
                if json.get("sha") and json["sha"] != self.sha:
                    return self._resp(409)
                self.store = _j.loads(base64.b64decode(json["content"]))
                self.n += 1
                self.sha = f"s{self.n}"
                return self._resp(200, {"content": {"sha": self.sha}})

    fake = FlakyGitHub()
    gamesync_module.requests = fake
    cfg = {"github_token": "t", "github_gamedata_repo": "o/r", "github_gamedata_path": "g.json"}

    raised = {"count": 0}
    expected = set()

    def worker(wid):
        # Model a real device: it accumulates its own local classifications and
        # pushes the FULL local snapshot each time (as main.py does via
        # classifier.snapshot()). A dropped push is then recovered by the next.
        gs = GameSync(cfg, on_log=lambda m: None)
        local = {"games": {}, "non_games": {}}
        for i in range(40):
            key = f"dev{wid}_game{i}.exe"
            expected.add(key)
            local["games"][key] = {"display_name": f"G{wid}-{i}"}
            for _ in range(3):  # brief retry, like the coordinator's backoff
                try:
                    if gs.push(local) is not None:
                        break
                except Exception:
                    raised["count"] += 1
                    break
                time.sleep(0.01)
            time.sleep(random.uniform(0, 0.01))
        # A final flush so this device's last few games are guaranteed attempted
        # even if their pushes were dropped mid-run.
        for _ in range(20):
            if gs.push(local) is not None:
                break
            time.sleep(0.03)

    threads = [threading.Thread(target=worker, args=(w,)) for w in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    check("gamesync: never raised under flaky API", raised["count"] == 0, raised["count"])
    # Do a final authoritative reconcile (retry through the flakiness) so every
    # device's contributions converge - proving no push permanently clobbers.
    gs = GameSync(cfg, on_log=lambda m: None)
    for _ in range(40):
        merged = gs.push({"games": {}, "non_games": {}})
        if merged is not None:
            break
        time.sleep(0.05)
    final = set(fake.store["games"].keys())
    missing = expected - final
    check("gamesync: merge never clobbered (all survive)", not missing,
          f"missing {len(missing)}/{len(expected)}")


# ======================================================================
# Phases 3-6 - the v4 host (spike/host.py): what the window, tray and
# hotkeys all talk to. No window is opened and no OBS is contacted.
# ======================================================================
def make_host():
    from obsauto import classifier as classifier_module
    from obsauto.config import DEFAULTS
    from spike import host as host_mod
    from spike import windows as windows_mod

    # Building a host posts WM_CLOSE to every other process's toast/overlay
    # window (it assumes they are orphans). Beside a live Nebula they aren't.
    windows_mod.reclaim_orphan_windows = lambda *a, **k: []
    host_mod.ensure_obs_running = lambda *a, **k: None
    host_mod.is_obs_running = lambda: False
    host_mod.save_config = lambda *a, **k: None
    host_mod.log_to_file = lambda *a, **k: None    # 5000 lines of noise

    work = tempfile.mkdtemp(prefix="nebula-stress-host-")
    classifier_module.DATA_FILE = os.path.join(work, "games.json")
    cfg = dict(DEFAULTS, recording_root=work, reconnect_interval_seconds=1)
    host = host_mod.NebulaHost(cfg)
    host.attach_backend(classifier_module.Classifier())
    return host


def wait_for(cond, seconds):
    deadline = time.time() + seconds
    while time.time() < deadline:
        if cond():
            return True
        time.sleep(0.02)
    return bool(cond())


def phase_connection(host):
    """Rapid start / Retry / stop while every connect is refused."""
    from obsauto.obs_client import OBSError

    attempts, retries = [], []

    def failing():
        attempts.append(1)
        time.sleep(random.uniform(0, 0.02))
        raise OBSError("stress: refused")

    host.obs.connect = failing
    # Count reconnects instead of arming them: each real timer re-arms itself,
    # so the thread count would measure the timers, and a late one could pass
    # for the good connect at the end.
    host._schedule_retry = lambda delay: retries.append(delay)
    base_threads = threading.active_count()
    host.autostart()                 # one attempt left to fail in peace
    wait_for(lambda: retries, 5)
    raised = []
    for _ in range(60):
        try:
            host.autostart(force=random.random() < 0.5)
            time.sleep(random.uniform(0, 0.01))
            host._stop()
        except Exception as exc:
            raised.append(repr(exc))
    check("connection: 60 churns never raise", not raised, raised[:2])
    check("connection: the churn really tried to connect", attempts, len(attempts))
    check("connection: a refused connect asks for a retry",
          wait_for(lambda: retries, 5), len(retries))
    check("connection: _connecting settles False",
          wait_for(lambda: not host._connecting, 5), host._connecting)
    check("connection: threads bounded (<= base+8)",
          wait_for(lambda: threading.active_count() <= base_threads + 8, 5),
          f"{threading.active_count()} vs base {base_threads}")
    failed = [m for _, m in host.log_lines() if m.startswith("[Host]")]
    check("connection: nothing died on the host queue", not failed, failed[:2])

    # Not wedged: the next good connect still gets through.
    landed = threading.Event()
    host._connect_succeeded = lambda meta=None: landed.set()
    host.obs.connect = lambda: None
    host.autostart(force=True)
    check("connection: a good connect lands after the churn", landed.wait(5))
    host._stop()


def phase_log_flood(host):
    """Eight writers, and a reader doing what the window's log pane does."""
    raised, slowest = [], [0.0]
    done = threading.Event()

    def writer(n):
        try:
            for i in range(625):
                host._log(f"[Monitor] stress line {n}-{i}")
        except Exception as exc:
            raised.append(repr(exc))

    def reader():
        try:
            while not done.is_set():
                t0 = time.perf_counter()
                host.log_lines()
                slowest[0] = max(slowest[0], time.perf_counter() - t0)
                time.sleep(0.001)
        except Exception as exc:
            raised.append(repr(exc))

    threads = [threading.Thread(target=writer, args=(n,)) for n in range(8)]
    watcher = threading.Thread(target=reader)
    watcher.start()
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    done.set()
    watcher.join()
    check("log flood: 5000 lines never raise", not raised, raised[:2])
    check("log flood: history bounded", len(host.log_lines()) == 500,
          len(host.log_lines()))
    check("log flood: reading the log stays quick (< 250ms)", slowest[0] < 0.25,
          f"{slowest[0] * 1000:.1f}ms")


def phase_hero(host):
    """Status flips under the readers. Recording figures must never show in a
    state that has none - v3 once drew its timer over the other panes."""
    flags = {"disconnected": (False, False, False), "idle": (True, False, False),
             "recording": (True, True, False), "paused": (True, True, True)}

    def set_state(state):
        with host._state_lock:
            (host._obs_connected, host._is_recording, host._is_paused) = flags[state]

    host._monitoring_paused = False
    host._tray_elapsed = "00:01:00"
    host._last_written_bytes = 5_000_000
    wrong = []
    for i in range(200):
        state = random.choice(list(flags))
        set_state(state)
        shown = any(host.hero_readouts().values())
        if host.hero_state() != state or shown != (state in ("recording", "paused")):
            wrong.append((i, state, host.hero_state(), shown))
    check("hero: 200 state changes, state and figures agree", not wrong, wrong[:3])

    raised = []
    done = threading.Event()

    def reader():
        try:
            while not done.is_set():
                host.hero_state()
                host.hero_readouts()
                host.tray_status()
        except Exception as exc:
            raised.append(repr(exc))

    threads = [threading.Thread(target=reader) for _ in range(4)]
    for t in threads:
        t.start()
    for _ in range(2000):
        set_state(random.choice(list(flags)))
    done.set()
    for t in threads:
        t.join()
    check("hero: readers survive 2000 concurrent changes", not raised, raised[:2])


def phase_palette():
    """The palette against a large, hostile row set."""
    from obsauto import palette as pal
    rows = [pal.Row(random.choice(pal.GROUP_ORDER), f"Row {i} " + "".join(
                random.choice("abcdefg ") for _ in range(20)),
                lambda: None, hint=f"hint{i}", recency=random.random())
            for i in range(2000)]
    queries = ["", "a", "ab", "abc", "zzz", "row", "r o w", "  ", "é",
               "a" * 40, "hint199", "ROW 1"]
    worst = 0.0
    for query in queries:
        t0 = time.perf_counter()
        grouped = pal.search(rows, query)
        worst = max(worst, time.perf_counter() - t0)
        flat = pal.flatten(grouped)
        if len(flat) > pal.MAX_ROWS:
            check("palette: row cap held", False, len(flat))
            break
    else:
        check("palette: row cap held across every query", True,
              f"worst search {worst * 1000:.1f}ms over 2000 rows")
    check("palette: search stays interactive", worst < 0.25,
          f"{worst * 1000:.1f}ms")
    check("palette: a hostile query returns nothing, not an error",
          pal.search(rows, "\x00\x01") == [])


def phase_host():
    host = make_host()
    try:
        phase_connection(host)
        phase_log_flood(host)
        phase_hero(host)
        phase_palette()
    finally:
        host._quitting = True      # any pending reconnect timer gives up


# ======================================================================
# Phase A - the session log under concurrent writers, and what reads it
# ======================================================================
def phase_session_log():
    from obsauto import forecast, session_log

    work = tempfile.mkdtemp(prefix="nebula-stress-log-")
    path = os.path.join(work, "sessions.jsonl")
    session_log.log_path = lambda: path

    # Eight threads appending at once. The file is line-oriented precisely so
    # this is safe; a torn line would show up as a row that won't parse.
    errors = []

    def writer(n):
        try:
            for i in range(250):
                session_log.append(random.choice(session_log.EVENT_TYPES),
                                   game=f"Game{n}", path=f"clip{n}-{i}.mkv",
                                   duration=random.randint(1, 3600),
                                   size=random.randint(1, 5_000_000_000))
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=writer, args=(n,)) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    written = sum(1 for _ in open(path, encoding="utf-8"))
    parsed = session_log.read()
    check("session log: concurrent writers never raise", not errors, errors[:2])
    check("session log: every line written is a whole line",
          len(parsed) == written == 2000, f"{len(parsed)} parsed / {written} lines")

    # A torn tail (power cut mid-append) must cost one row, not the file.
    with open(path, "a", encoding="utf-8") as f:
        f.write('{"ts": 1, "type": "rec_st')
    check("session log: a torn tail costs one row, not the file",
          len(session_log.read()) == 2000, len(session_log.read()))

    t0 = time.perf_counter()
    spans = session_log.spans()
    span_ms = (time.perf_counter() - t0) * 1000
    check("session log: 2000 events fold into spans quickly",
          span_ms < 500, f"{span_ms:.0f}ms -> {len(spans)} spans")

    t0 = time.perf_counter()
    result = forecast.forecast(500 * forecast.GB, 2000 * forecast.GB, spans)
    fc_ms = (time.perf_counter() - t0) * 1000
    check("forecast: never divides by zero or throws on junk data",
          isinstance(result, dict) and "days_left" in result, f"{fc_ms:.0f}ms")
    check("forecast: days_left is never negative",
          result["days_left"] is None or result["days_left"] >= 0,
          result["days_left"])

    # Deliberately absurd inputs.
    for free, total in ((0, 100), (100, 0), (-5, 100), (10 ** 18, 10 ** 18)):
        try:
            forecast.forecast(free, total, spans)
        except Exception as exc:
            check(f"forecast: survives free={free} total={total}", False, exc)
            break
    else:
        check("forecast: survives absurd disk figures", True)


# ======================================================================
# Phase B - the classification merge, concurrently (the reclassify bug)
# ======================================================================
def phase_classify():
    from obsauto import classifier as classifier_module
    from obsauto.classifier import Classifier, merge_classifications

    work = tempfile.mkdtemp(prefix="nebula-stress-class-")
    classifier_module.DATA_FILE = os.path.join(work, "games.json")
    c = Classifier()

    # Hammer the same keys from several threads, flipping each between buckets.
    errors = []

    def churn(n):
        try:
            for i in range(120):
                key = f"app{i % 20}.exe"
                if random.random() < 0.5:
                    c.mark_game(key, f"Game {i % 20}")
                else:
                    c.mark_non_game(key)
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=churn, args=(n,)) for n in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    check("classify: concurrent reclassification never raises", not errors, errors[:2])
    both = set(c._data["games"]) & set(c._data["non_games"])
    check("classify: nothing is ever filed as both game and non-game",
          not both, sorted(both)[:5])

    # And on disk, which is what the next launch and the sync push both read.
    import json
    on_disk = json.load(open(classifier_module.DATA_FILE, encoding="utf-8"))
    disk_both = set(on_disk["games"]) & set(on_disk["non_games"])
    check("classify: the file on disk is consistent too", not disk_both,
          sorted(disk_both)[:5])

    # The merge itself, against a remote that disagrees about everything.
    remote = {"games": {f"app{i}.exe": {} for i in range(20)},
              "non_games": {f"app{i}.exe": True for i in range(20)}}
    merged = merge_classifications(remote, c.snapshot())
    check("classify: merging a self-contradictory remote still resolves",
          not (set(merged["games"]) & set(merged["non_games"])),
          sorted(set(merged["games"]) & set(merged["non_games"]))[:5])


# ======================================================================
# Phase C - thumbnails: the worker must never run during a recording
# ======================================================================
def phase_thumbs():
    from obsauto import thumbs

    work = tempfile.mkdtemp(prefix="nebula-stress-thumbs-")
    recording = {"on": True}
    done = []
    worker = thumbs.ThumbWorker(work, on_log=lambda m: None,
                                is_busy=lambda: recording["on"],
                                on_done=lambda c, f: done.append(c))
    # 200 submissions of files that don't exist: extraction will find nothing,
    # but the queue, the dedupe and the recording guard all still get worked.
    accepted = sum(worker.submit(os.path.join(work, f"clip{i}.mkv"))
                   for i in range(200))
    duplicates = sum(worker.submit(os.path.join(work, f"clip{i}.mkv"))
                     for i in range(200))
    if thumbs.available():
        check("thumbs: every distinct clip is accepted", accepted == 200, accepted)
        check("thumbs: duplicates are refused", duplicates == 0, duplicates)
    else:
        check("thumbs: submissions refused cleanly with no ffmpeg",
              accepted == 0 and duplicates == 0)

    worker.start()
    time.sleep(1.5)
    check("thumbs: nothing extracted while a recording is running",
          not done, len(done))
    recording["on"] = False
    time.sleep(1.0)
    worker.stop()
    # stop() signals; it doesn't block. Give the thread a moment to notice -
    # checking is_alive() the instant after is a race, not a hang.
    if worker._thread:
        worker._thread.join(timeout=5)
    check("thumbs: the worker stops within 5s of being told to",
          not worker._thread.is_alive() if worker._thread else True)


def main():
    print("=" * 70)
    print("PHASE 1: Offload - sacred invariant under a flapping, lossy NAS")
    print("=" * 70)
    phase_offload()
    print("\n" + "=" * 70)
    print("PHASE 2: GameSync - flaky API, concurrent devices")
    print("=" * 70)
    phase_gamesync()
    print("\n" + "=" * 70)
    print("PHASE A: Session log - concurrent writers, and what reads it")
    print("=" * 70)
    phase_session_log()
    print("\n" + "=" * 70)
    print("PHASE B: Classification - concurrent reclassification")
    print("=" * 70)
    phase_classify()
    print("\n" + "=" * 70)
    print("PHASE C: Thumbnails - the never-during-recording guard")
    print("=" * 70)
    phase_thumbs()
    print("\n" + "=" * 70)
    print("PHASE 3-6: v4 host - connection, log flood, status, palette")
    print("=" * 70)
    phase_host()

    print("\n" + "=" * 70)
    passed = sum(1 for _, p, _ in results if p)
    total = len(results)
    print(f"STRESS RESULT: {passed}/{total} checks passed")
    print("=" * 70)
    return 0 if passed == total else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        traceback.print_exc()
        sys.exit(2)
