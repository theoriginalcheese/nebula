"""The suite runner refuses to run beside a live Nebula.

    python tests/test_run_tests_guard.py

2026-12-06: a full run on Alien-PC kept ending the live Nebula, the game
watcher relaunched it six times, and each relaunch restarted the recording.
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

import run_tests

PASS = []
FAIL = []


def check(name, passed, detail=""):
    (PASS if passed else FAIL).append(name)
    if not passed:
        print("  FAIL %s %s" % (name, detail))


def test_live_nebula_blocks_the_run():
    reason = run_tests.live_nebula_reason(mutex_check=lambda: True)
    check("a held mutex blocks the run", bool(reason))
    check("the reason names the override", "--allow-live" in (reason or ""))


def test_no_nebula_lets_the_run_go():
    check("no mutex means no block",
          run_tests.live_nebula_reason(mutex_check=lambda: False) is None)


def test_main_refuses_without_running_anything():
    ran = []
    old_reason, old_run = run_tests.live_nebula_reason, run_tests.run_one
    run_tests.live_nebula_reason = lambda: "live"
    run_tests.run_one = lambda path, timeout: ran.append(path)
    try:
        code = run_tests.main(["-k", "test_run_tests_guard"])
    finally:
        run_tests.live_nebula_reason, run_tests.run_one = old_reason, old_run
    check("main exits 2", code == 2, code)
    check("no test file was started", ran == [], ran)


def main():
    for fn in (test_live_nebula_blocks_the_run, test_no_nebula_lets_the_run_go,
               test_main_refuses_without_running_anything):
        try:
            fn()
        except Exception:
            check(fn.__name__, False, "raised")
            import traceback
            traceback.print_exc()
    print("%s (%d checks)" % ("ALL PASS" if not FAIL else "FAILED",
                               len(PASS) + len(FAIL)))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
