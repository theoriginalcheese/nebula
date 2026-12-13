"""Restart Nebula without stopping or splitting the OBS recording.

    python tools/restart_nebula.py            # restart the code on disk
    python tools/restart_nebula.py --update   # pull GitHub main first
    python tools/restart_nebula.py --dry-run  # say what it would do

Why it works the way it does:

* Nebula's own Quit calls Monitor.stop(), which stops OBS. So the old
  process is ended outright (TerminateProcess), which leaves OBS recording.
* A new Nebula picks up the file OBS is already writing for the first game
  it sees (Monitor._adopt_running_recording). Without that, the first tick
  would stop the file and start a new one. If the code on disk can't do
  that and OBS is recording, this script refuses unless --force.
* --update pulls with --autostash so uncommitted work in the checkout is
  kept. Any conflict stops the script before Nebula is touched.
* After the relaunch it watches OBS: the same file must still be running
  and its duration must keep counting up. A reset to zero means it split.

Relaunching goes through the Start Menu shortcut, so with
run_as_administrator on and no NebulaRunElevated task, Windows asks for
admin approval (UAC) once.
"""
from __future__ import annotations

import argparse
import ctypes
import os
import subprocess
import sys
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import psutil  # noqa: E402

from obsauto.config import load_config  # noqa: E402
from obsauto.obs_client import OBSClient  # noqa: E402

SHORTCUT = os.path.join(os.environ.get("APPDATA", ""), "Microsoft", "Windows",
                        "Start Menu", "Programs", "Nebula.lnk")
MUTEX_NAME = "Nebula.SingleInstance"
LOG_FILE = os.path.join(REPO, "logs", "obsauto.log")
ENTRY_SCRIPTS = ("main.py", os.path.join("spike", "app.py"))
WAIT_FOR_NEW_S = 120     # includes time to answer a UAC prompt
PICKUP_WAIT_S = 150     # Nebula gives up looking after 120s
MIN_WATCH_S = 12        # keep watching a few ticks after the pick-up


def say(msg):
    print(msg, flush=True)


# ---- OBS -------------------------------------------------------------------

def obs_status():
    """(status dict, record dir) or (None, reason)."""
    cfg = load_config()
    client = OBSClient(cfg.get("obs_host") or "localhost",
                       int(cfg.get("obs_port") or 4455),
                       cfg.get("obs_password") or "")
    try:
        client.connect(timeout=4)
        status = client.get_record_status() or {}
        folder = client.get_record_directory()
        return status, folder
    except Exception as exc:  # OBS closed or still booting
        return None, str(exc)
    finally:
        try:
            client.disconnect()
        except Exception:
            pass


# ---- git -------------------------------------------------------------------

def git(*args, check=True):
    res = subprocess.run(["git", "-C", REPO, *args], capture_output=True,
                         text=True)
    if check and res.returncode != 0:
        raise RuntimeError("git %s failed: %s" % (" ".join(args),
                                                  (res.stderr or res.stdout).strip()))
    return res.stdout.strip()


def update_checkout(dry_run):
    branch = git("rev-parse", "--abbrev-ref", "HEAD")
    if branch != "main":
        raise RuntimeError("checkout is on %r, not main; not updating" % branch)
    git("fetch", "-q", "origin")
    behind = int(git("rev-list", "--count", "HEAD..origin/main") or 0)
    ahead = int(git("rev-list", "--count", "origin/main..HEAD") or 0)
    if not behind:
        say("Checkout is up to date with GitHub main.")
        return
    dirty = bool(git("status", "--porcelain", "--untracked-files=no"))
    say("Checkout is %d commit(s) behind%s%s." % (
        behind, ", %d ahead" % ahead if ahead else "",
        "; uncommitted work will be kept" if dirty else ""))
    if dry_run:
        return
    stashes_before = len(git("stash", "list").splitlines())
    res = subprocess.run(["git", "-C", REPO, "pull", "--rebase", "--autostash",
                          "-q", "origin", "main"], capture_output=True, text=True)
    unmerged = git("diff", "--name-only", "--diff-filter=U", check=False)
    stashes_after = len(git("stash", "list").splitlines())
    if res.returncode != 0 or unmerged or stashes_after > stashes_before:
        raise RuntimeError(
            "update did not apply cleanly; Nebula was not touched.\n%s%s" % (
                (res.stderr or res.stdout).strip(),
                "\nConflicted: " + unmerged if unmerged else ""))
    say("Updated to %s." % git("log", "--oneline", "-1"))


def can_pick_up_recording():
    with open(os.path.join(REPO, "obsauto", "monitor.py"), encoding="utf-8") as fh:
        return "_adopt_running_recording" in fh.read()


# ---- processes -------------------------------------------------------------

def nebula_processes():
    """Running Nebula app processes for this checkout (not the game watcher)."""
    found = []
    entries = {os.path.normcase(os.path.join(REPO, e)) for e in ENTRY_SCRIPTS}
    for proc in psutil.process_iter(["pid", "name"]):
        if (proc.info["name"] or "").lower() not in ("python.exe", "pythonw.exe"):
            continue
        try:
            cmd = proc.cmdline()
        except (psutil.AccessDenied, psutil.NoSuchProcess):
            continue
        args = [os.path.normcase(os.path.abspath(os.path.join(REPO, a)))
                for a in cmd[1:2]]
        if args and args[0] in entries and "--dev" not in cmd:
            found.append(proc)
    return found


def mutex_held():
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenMutexW.restype = ctypes.c_void_p
    handle = kernel32.OpenMutexW(0x00100000, False, MUTEX_NAME)  # SYNCHRONIZE
    if handle:
        kernel32.CloseHandle(ctypes.c_void_p(handle))
        return True
    return ctypes.get_last_error() == 5  # held by an admin copy


def end_processes(procs):
    for proc in procs:
        say("Ending Nebula (pid %d) without its Quit, so OBS keeps going."
            % proc.pid)
        try:
            proc.kill()
        except psutil.NoSuchProcess:
            pass
        except psutil.AccessDenied:
            raise RuntimeError("Windows refused to end pid %d. Run this from "
                               "an administrator terminal." % proc.pid)
    # Polled, not psutil.wait_procs: an admin Nebula can be ended from a
    # normal shell but not waited on (SYNCHRONIZE is denied).
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and (
            any(psutil.pid_exists(p.pid) for p in procs) or mutex_held()):
        time.sleep(0.2)


def launch():
    if os.path.exists(SHORTCUT):
        os.startfile(SHORTCUT)
        return
    pyw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    subprocess.Popen([pyw, os.path.join(REPO, "spike", "app.py"), "--show"],
                     cwd=REPO, creationflags=0x00000008 | 0x00000200)


def log_lines_since(offset):
    try:
        with open(LOG_FILE, encoding="utf-8", errors="replace") as fh:
            fh.seek(offset)
            return fh.read().splitlines()
    except OSError:
        return []


def log_size():
    try:
        return os.path.getsize(LOG_FILE)
    except OSError:
        return 0


# ---- main ------------------------------------------------------------------

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--update", action="store_true",
                    help="pull GitHub main first (keeps uncommitted work)")
    ap.add_argument("--dry-run", action="store_true",
                    help="report what would happen, change nothing")
    ap.add_argument("--force", action="store_true",
                    help="restart even if the recording would be split")
    args = ap.parse_args(argv)

    status, folder = obs_status()
    recording = bool(status and status.get("outputActive"))
    if status is None:
        say("OBS: not reachable (%s). Nothing to protect." % folder)
    elif recording:
        say("OBS: recording %s into %s%s." % (
            status.get("outputTimecode"), folder,
            " (paused)" if status.get("outputPaused") else ""))
    else:
        say("OBS: connected, not recording.")

    try:
        if args.update:
            update_checkout(args.dry_run)
    except RuntimeError as exc:
        say("STOPPED: %s" % exc)
        return 2

    if recording and not can_pick_up_recording() and not args.force:
        say("STOPPED: the Nebula code on disk can't pick up a running "
            "recording, so a restart would split it. Update first, stop the "
            "recording, or pass --force.")
        return 3

    procs = nebula_processes()
    say("Nebula: %s." % (", ".join("pid %d" % p.pid for p in procs)
                         or "not running"))
    if args.dry_run:
        say("Dry run: would end %d process(es) and relaunch." % len(procs))
        return 0

    before_ms = (status or {}).get("outputDuration") or 0
    offset = log_size()
    end_processes(procs)

    # The game watcher may beat us to the relaunch; that's fine.
    time.sleep(3)
    if not nebula_processes():
        say("Starting Nebula (approve the admin prompt if Windows asks)...")
        launch()
    # The first process may only hand off to an admin copy (UAC) and exit,
    # so "back" means the new Monitor logged that it started.
    deadline = time.monotonic() + WAIT_FOR_NEW_S
    while time.monotonic() < deadline and not any(
            "[Monitor] Started." in l for l in log_lines_since(offset)):
        time.sleep(1)
    new = nebula_processes()
    if not new or not any("[Monitor] Started." in l
                          for l in log_lines_since(offset)):
        say("FAILED: no Nebula came back within %ds. Start it from the Start "
            "Menu. OBS was not touched." % WAIT_FOR_NEW_S)
        return 4
    say("Nebula is back (pid %s)." % ", ".join(str(p.pid) for p in new))

    if not recording:
        return 0

    say("Watching the recording until Nebula picks it up (up to %ds)..."
        % PICKUP_WAIT_S)
    last_ms = before_ms
    now = None
    picked = []
    started = time.monotonic()
    while time.monotonic() - started < PICKUP_WAIT_S:
        time.sleep(3)
        current, _ = obs_status()
        if current is not None:
            now = current
            if not now.get("outputActive"):
                say("FAILED: OBS is no longer recording.")
                return 5
            ms = now.get("outputDuration") or 0
            if ms + 2000 < last_ms:
                say("FAILED: the recording restarted from %s (a new file)."
                    % now.get("outputTimecode"))
                return 5
            last_ms = max(last_ms, ms)
        picked = [l for l in log_lines_since(offset)
                  if "Picked up the running" in l
                  or "doesn't match an open game" in l]
        if picked and time.monotonic() - started >= MIN_WATCH_S:
            break
    if not picked:
        say("WARNING: OBS is still recording, but Nebula didn't log a pick-up "
            "in %ds. Check the dial shows the game." % PICKUP_WAIT_S)
        return 6
    say(picked[-1].split("] ", 1)[-1] if "] " in picked[-1] else picked[-1])
    if "Picked up" not in picked[-1]:
        say("WARNING: the recording is running but isn't of an open game.")
        return 6
    say("OK: same recording, now %s." % (now or {}).get("outputTimecode"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
