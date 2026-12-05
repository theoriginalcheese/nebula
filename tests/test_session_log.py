"""session_log.today() — dashboard tiles, unique kept paths.

    python tests/test_session_log.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from obsauto import session_log

PASS, FAIL = [], []


def check(name, ok, detail=""):
    (PASS if ok else FAIL).append(name)
    print("%-5s %-52s %s" % ("PASS" if ok else "FAIL", name, detail))


def test_today_dedupes_duplicate_rec_stop():
    work = tempfile.mkdtemp(prefix="nebula-today-")
    path = os.path.join(work, "sessions.jsonl")
    session_log.log_path = lambda: path
    now = time.time()
    clip = os.path.join(work, "Roblox", "same.mkv")
    rows = [
        {"ts": now - 200, "type": "rec_start", "game": "Roblox"},
        {"ts": now - 100, "type": "rec_stop", "game": "Roblox",
         "path": clip, "size": 4784128},
        {"ts": now - 99.9, "type": "rec_stop", "game": "Roblox",
         "path": clip, "duration": 103.0, "size": 4784128},
        {"ts": now - 50, "type": "rec_stop", "game": "Other",
         "path": os.path.join(work, "Other", "b.mkv"), "duration": 10, "size": 1},
        {"ts": now - 40, "type": "rec_stop", "game": "Anon", "duration": 5},
        {"ts": now - 30, "type": "rec_stop", "game": "Anon2", "duration": 5},
    ]
    with open(path, "w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row) + "\n")
    stats = session_log.today()
    check("duplicate path counts as one clip", stats["clips"] == 4, stats)
    check("later stop supplies duration", stats["recorded_seconds"] == 123.0, stats)
    check("anonymous stops still count separately", stats["clips"] == 4, stats)


def test_read_skips_corrupt_lines():
    """The reader's documented contract: an append interrupted mid-write
    (power cut) leaves a partial last line, and junk must never take the
    reader down - losing one event beats losing every stat tile."""
    work = tempfile.mkdtemp(prefix="nebula-slog-corrupt-")
    path = os.path.join(work, "sessions.jsonl")
    session_log.log_path = lambda: path
    now = time.time()
    good = {"ts": now - 10, "type": "rec_start", "game": "Game"}
    with open(path, "w", encoding="utf-8") as f:
        f.write(json.dumps(good) + "\n")
        f.write('{"ts": broken\n')            # invalid JSON
        f.write('["not", "a", "dict"]\n')     # valid JSON, wrong shape
        f.write('{"type": "rec_stop"}\n')     # dict without ts
        f.write("\n")                         # blank
        f.write(json.dumps({"ts": now - 5,
                            "type": "rec_stop"}) + "\n")
    rows = session_log.read()
    check("corrupt lines skipped, goods kept",
          [r["type"] for r in rows] == ["rec_start", "rec_stop"], rows)
    check("reader survived everything", isinstance(rows, list) and len(rows) == 2)


def test_today_spans_midnight():
    """A session that started yesterday and is still running counts toward
    today: the tile answers "how long has the recording been going", and a
    3-hour stream that crosses midnight must not reset to zero at 00:00.
    Yesterday's FINISHED clips stay out."""
    work = tempfile.mkdtemp(prefix="nebula-slog-midnight-")
    path = os.path.join(work, "sessions.jsonl")
    session_log.log_path = lambda: path
    now = time.time()
    day_start = session_log.day_start(now)
    # Yesterday 23:40: a finished clip (stays out of today's tiles).
    yest_start = day_start - 20 * 60
    rows = [
        {"ts": yest_start, "type": "rec_start", "game": "Yesterday"},
        {"ts": yest_start + 600, "type": "rec_stop", "game": "Yesterday",
         "path": os.path.join(work, "y.mkv"), "duration": 600, "size": 1},
        # Today 00:05: a session still running now.
        {"ts": day_start + 5 * 60, "type": "rec_start", "game": "Overnight"},
    ]
    with open(path, "w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row) + "\n")
    stats = session_log.today()
    check("overnight session counts from its start",
          abs(stats["recorded_seconds"] - (now - (day_start + 300))) < 2.0,
          stats)
    check("yesterday's finished clip stays out",
          stats["clips"] == 0 and stats["bytes"] == 0, stats)


def test_timestamp_is_not_a_duration():
    from unittest.mock import patch

    stop = session_log.day_start() + 20 * 3600
    rows = [{"type": "rec_stop", "ts": stop, "duration": stop - 1}]
    with patch.object(session_log, "_rows", return_value=rows):
        check("orphan timestamp supplies no recorded seconds",
              session_log.today()["recorded_seconds"] == 0)
        rows[:0] = [{"type": "rec_start", "ts": stop - 30},
                    {"type": "idle_in", "ts": stop - 10}]
        check("timestamp with a start uses only unpaused seconds",
              session_log.today()["recorded_seconds"] == 20)


if __name__ == "__main__":
    test_timestamp_is_not_a_duration()
    test_today_dedupes_duplicate_rec_stop()
    test_read_skips_corrupt_lines()
    test_today_spans_midnight()
    print("\n%d passed, %d failed" % (len(PASS), len(FAIL)))
    if FAIL:
        print("FAILED:", ", ".join(FAIL))
        sys.exit(1)
    print("ALL PASS")
