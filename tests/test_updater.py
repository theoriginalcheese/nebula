"""Version compare helpers for the GitHub Releases updater.

    python tests/test_updater.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from obsauto.updater import is_newer, parse_version
from obsauto import updater as updater_mod

results = []


def check(name, passed, detail=""):
    results.append((name, bool(passed), str(detail)))


check("parse plain", parse_version("0.9.3") == (0, 9, 3))
check("parse v-prefix", parse_version("v1.2.0") == (1, 2, 0))
check("newer patch", is_newer("0.9.3", "0.9.2"))
check("not older", not is_newer("0.9.1", "0.9.2"))
check("equal not newer", not is_newer("0.9.2", "0.9.2"))
check("longer remote", is_newer("1.0.1", "1.0"))
check("empty remote", not is_newer("", "0.9.2"))
check("tag ahead of release", is_newer("4.0.1", "4.0.0"))
check("ssh auth detects publickey", updater_mod._ssh_auth_failed_text(
    "git@github.com: Permission denied (publickey)."))
check("ssh auth ignores unrelated", not updater_mod._ssh_auth_failed_text(
    "Already up to date."))

# Packaged update copies this exe aside and starts it with --apply-update
# (frozen path only — we exercise the launch shape without a real window).
import tempfile
from unittest import mock

# source_checkout_root accepts a .git file (worktree)
wt = tempfile.mkdtemp(prefix="nebula-wt-")
open(os.path.join(wt, ".git"), "w", encoding="utf-8").write("gitdir: /tmp/x\n")
with mock.patch.object(updater_mod, "is_frozen", return_value=False), \
     mock.patch.object(updater_mod, "APP_DIR", wt):
    check("worktree .git file is a checkout",
          updater_mod.source_checkout_root() == wt)

tmpdir = tempfile.mkdtemp(prefix="nebula-upd-")
src = os.path.join(tmpdir, "Nebula-update.exe")
dst = os.path.join(tmpdir, "Nebula.exe")
open(src, "wb").write(b"new")
open(dst, "wb").write(b"old")
helper_path = None
try:
    with mock.patch.object(updater_mod, "is_frozen", return_value=True), \
         mock.patch.object(updater_mod.sys, "executable", dst), \
         mock.patch("subprocess.Popen") as popen:
        helper_path = updater_mod.install_and_relaunch(src, target_path=dst, pid=1)
        check("updater copy written", os.path.isfile(helper_path), helper_path)
        check("updater copy is an exe", helper_path.endswith("_nebula_updater.exe"),
              helper_path)
        check("updater spawned", popen.called)
        spawned = popen.call_args[0][0]
        check("spawn is the updater exe", spawned[0] == helper_path, spawned)
        check("spawn asks for the update window",
              "--apply-update" in spawned and "--source" in spawned
              and src in spawned, spawned)
        check("spawn waits on the given pid",
              "--pid" in spawned and spawned[spawned.index("--pid") + 1] == "1",
              spawned)
        env = popen.call_args.kwargs.get("env") or {}
        check("updater resets the pyinstaller unpack dir",
              env.get("PYINSTALLER_RESET_ENVIRONMENT") == "1", env)
except Exception as exc:
    check("install_and_relaunch", False, str(exc))
finally:
    for path in (src, dst, helper_path):
        if path and os.path.exists(path):
            try:
                os.remove(path)
            except OSError:
                pass
    try:
        os.rmdir(tmpdir)
    except OSError:
        pass

# The swap itself, with no window: a dead pid, and a cancel while the app
# is still open.
import shutil
import subprocess

from obsauto.update_apply import apply_downloaded_exe

swap_dir = tempfile.mkdtemp(prefix="nebula-apply-")
try:
    new_exe = os.path.join(swap_dir, "Nebula-update.exe")
    old_exe = os.path.join(swap_dir, "Nebula.exe")
    with open(new_exe, "wb") as fh:
        fh.write(b"updated-bytes")
    with open(old_exe, "wb") as fh:
        fh.write(b"old-bytes")
    stages = []
    apply_downloaded_exe(
        old_exe, new_exe, pid=0, launch=False,
        on_status=lambda text, pct: stages.append((text, pct)))
    with open(old_exe, "rb") as fh:
        swapped = fh.read()
    check("swap writes the download", swapped == b"updated-bytes", swapped)
    check("swap removes the download", not os.path.exists(new_exe))
    check("swap reports the real steps",
          [text for text, _pct in stages][:4] == [
              "Waiting for Nebula to close…",
              "Replacing Nebula…",
              "Verifying the new file…",
              "Starting Nebula…",
          ], stages)
    check("swap leaves no staged copy", not os.path.exists(old_exe + ".new"))

    kept_bytes = open(old_exe, "rb").read()
    again = os.path.join(swap_dir, "again.exe")
    with open(again, "wb") as fh:
        fh.write(b"another-download")
    with mock.patch("obsauto.update_apply.os.replace", side_effect=OSError("denied")), \
         mock.patch("obsauto.update_apply._spawn") as spawn:
        replace_error = ""
        try:
            apply_downloaded_exe(old_exe, again, pid=0, launch=True)
        except RuntimeError as exc:
            replace_error = str(exc)
    with open(old_exe, "rb") as fh:
        after = fh.read()
    check("failed replace keeps the installed exe",
          after == kept_bytes and "not changed" in replace_error
          and "opening again" in replace_error, replace_error or after)
    check("failed replace opens Nebula again", spawn.called)
    check("failed replace removes the staged copy",
          not os.path.exists(old_exe + ".new"))

    kept = os.path.join(swap_dir, "kept.exe")
    fresh = os.path.join(swap_dir, "fresh.exe")
    with open(kept, "wb") as fh:
        fh.write(b"keep-me")
    with open(fresh, "wb") as fh:
        fh.write(b"do-not-copy")
    cancel = __import__("threading").Event()

    def _cancel_on_wait(text, _pct):
        if text.startswith("Waiting"):
            cancel.set()

    raised = ""
    try:
        apply_downloaded_exe(
            kept, fresh, pid=os.getpid(), launch=False,
            on_status=_cancel_on_wait, cancel=cancel)
    except RuntimeError as exc:
        raised = str(exc)
    with open(kept, "rb") as fh:
        still = fh.read()
    check("cancel leaves the exe alone", still == b"keep-me" and "cancelled" in raised,
          raised or still)
    check("cancel keeps the download", os.path.isfile(fresh))

    # A cancel while the old process is still alive must not start another
    # copy. That copy loses the mutex, focuses the one that's quitting, and
    # exits — so the user is left with nothing.
    live = os.path.join(swap_dir, "live.exe")
    pending = os.path.join(swap_dir, "pending.exe")
    with open(live, "wb") as fh:
        fh.write(b"still-running")
    with open(pending, "wb") as fh:
        fh.write(b"do-not-install")
    early = __import__("threading").Event()
    early.set()
    spawned_early = {"called": False}

    def _no_spawn(_target):
        spawned_early["called"] = True

    early_error = ""
    with mock.patch("obsauto.update_apply.pid_alive", return_value=True), \
         mock.patch("obsauto.update_apply.time.sleep"), \
         mock.patch("obsauto.update_apply._spawn", side_effect=_no_spawn):
        try:
            apply_downloaded_exe(
                live, pending, pid=4242, launch=True, cancel=early)
        except RuntimeError as exc:
            early_error = str(exc)
    with open(live, "rb") as fh:
        live_bytes = fh.read()
    check("cancel while running does not relaunch",
          live_bytes == b"still-running" and not spawned_early["called"]
          and "cancelled" in early_error and "opening again" not in early_error,
          early_error)

    short = os.path.join(swap_dir, "short.exe")
    installed = os.path.join(swap_dir, "installed.exe")
    with open(short, "wb") as fh:
        fh.write(b"tiny")
    with open(installed, "wb") as fh:
        fh.write(b"good-exe")
    size_error = ""
    try:
        apply_downloaded_exe(
            installed, short, pid=0, launch=False, expected_size=50)
    except RuntimeError as exc:
        size_error = str(exc)
    with open(installed, "rb") as fh:
        kept_install = fh.read()
    check("short download is not installed",
          kept_install == b"good-exe" and "wrong size" in size_error, size_error)

    # Both start attempts fail after the swap. The error has to stay
    # _ReplacedNotStarted so the dialog does not claim the exe was untouched.
    from obsauto.update_apply import _ReplacedNotStarted
    swapped_exe = os.path.join(swap_dir, "swapped.exe")
    new_body = os.path.join(swap_dir, "new-body.exe")
    with open(swapped_exe, "wb") as fh:
        fh.write(b"old-body")
    with open(new_body, "wb") as fh:
        fh.write(b"new-body")
    start_error = None
    with mock.patch("obsauto.update_apply._spawn", side_effect=OSError("blocked")):
        try:
            apply_downloaded_exe(swapped_exe, new_body, pid=0, launch=True)
        except _ReplacedNotStarted as exc:
            start_error = exc
        except Exception as exc:
            start_error = exc
    with open(swapped_exe, "rb") as fh:
        swapped_body = fh.read()
    check("failed start after replace stays honest",
          isinstance(start_error, _ReplacedNotStarted) and swapped_body == b"new-body",
          type(start_error).__name__ if start_error else swapped_body)
finally:
    shutil.rmtree(swap_dir, ignore_errors=True)

_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# The dialog shows the design's stages. Verifying stays on replacing:
# the bar has three segments, and the hash check is part of that step.
from obsauto.update_apply import stage_for_status

check("stage waiting",
      stage_for_status("Waiting for Nebula to close…") == "waiting")
check("stage replacing",
      stage_for_status("Replacing Nebula…") == "replacing")
check("stage verify is still replacing",
      stage_for_status("Verifying the new file…") == "replacing")
check("stage starting",
      stage_for_status("Starting Nebula…") == "starting")
check("stage cancelled",
      stage_for_status(
          "Update cancelled. Nebula was not changed.") == "cancelled")
check("stage failed",
      stage_for_status(
          "Couldn't replace Nebula.exe (denied). "
          "The installed copy was not changed.") == "failed")

_page = os.path.join(_root, "spike", "web", "update.html")
_html = open(_page, encoding="utf-8").read()
for _needle in (
        "Waiting for Nebula to close…",
        "Replacing Nebula.exe…",
        "Starting Nebula…",
        "Updated. Opening Nebula…",
        "Couldn\u2019t replace Nebula.exe.",
        "Update cancelled.",
        "The installed copy was not changed.",
        "Updating Nebula…",
        "@keyframes uw-drift-a",
        "@keyframes uw-drift-b",
        "@keyframes uw-drift-c",
        "@keyframes uw-wind",
        "@keyframes uw-twinkle",
        "@keyframes uw-band",
        "@keyframes uw-breathe",
        "@keyframes uw-orbit",
        "@keyframes uw-sweep",
        "@keyframes uw-dot",
        "@keyframes uw-in",
        "700ms cubic-bezier(.32, .72, 0, 1)",
        "600ms cubic-bezier(.32, .72, 0, 1)",
        "500ms cubic-bezier(.32, .72, 0, 1)",
        "420ms cubic-bezier(.32, .72, 0, 1)",
        "animation-play-state: paused !important",
        "#FF5C7A",
):
    check("update page has %s" % _needle[:32], _needle in _html, _needle)
_spec = open(os.path.join(_root, "nebula-v4.spec"), encoding="utf-8").read()
check("update page is in the v4 bundle", '"update.html"' in _spec)

# The window has to actually come up, swap, and close. A subprocess so a
# stuck message pump cannot hang this file.
try:
    _win = subprocess.run(
        [sys.executable, "-c", """
import os, sys, tempfile, shutil
sys.path.insert(0, %r)
from obsauto.update_apply import run_apply_window
d = tempfile.mkdtemp(prefix="nebula-win-")
src = os.path.join(d, "Nebula-update.exe")
dst = os.path.join(d, "Nebula.exe")
open(src, "wb").write(b"NEW-BYTES")
open(dst, "wb").write(b"OLD")
try:
    run_apply_window(dst, src, pid=0, launch=False)
    got = open(dst, "rb").read()
    assert got == b"NEW-BYTES", got
    assert not os.path.exists(src)
    print("WINDOW_OK")
finally:
    shutil.rmtree(d, ignore_errors=True)
""" % _root],
        capture_output=True, text=True, timeout=20)
    check("update window swaps and closes",
          _win.returncode == 0 and "WINDOW_OK" in _win.stdout
          and "WINDOW_READY" in _win.stdout,
          (_win.stderr or _win.stdout or "")[-500:])
except subprocess.TimeoutExpired:
    check("update window swaps and closes", False, "timed out")

with mock.patch.object(sys, "argv", [sys.argv[0], "--apply-update"]):
    from spike.app import main as _spike_main
    check("apply-update exits before the app", _spike_main() == 0)

with mock.patch.object(sys, "argv", [sys.argv[0], "--source-update", "--pid", "1"]):
    with mock.patch("obsauto.update_apply.run_source_update", return_value=0) as _src:
        check("source-update exits before the app",
              _spike_main() == 0 and _src.called)


# --- Save / Load on a throwaway pair of clones --------------------------------
import shutil
import subprocess
import tempfile as _tempfile

from obsauto.updater import (
    SYNC_BRANCH, load_source_snapshot, save_source_snapshot,
)


def _git(cwd, *args, check=True):
    proc = subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True)
    if check and proc.returncode != 0:
        raise RuntimeError(
            (proc.stderr or proc.stdout or "git failed").strip()
            or "git %s" % " ".join(args))
    return proc


work = _tempfile.mkdtemp(prefix="nebula-sync-")
bare = os.path.join(work, "origin.git")
clone_a = os.path.join(work, "a")
clone_b = os.path.join(work, "b")
try:
    os.makedirs(bare)
    _git(bare, "init", "--bare", "-b", SYNC_BRANCH)
    seed = os.path.join(work, "seed")
    os.makedirs(seed)
    _git(seed, "init", "-b", SYNC_BRANCH)
    _git(seed, "config", "user.email", "nebula-test@local")
    _git(seed, "config", "user.name", "Nebula Test")
    with open(os.path.join(seed, "README.md"), "w", encoding="utf-8") as fh:
        fh.write("seed\n")
    _git(seed, "add", "README.md")
    _git(seed, "commit", "-m", "seed")
    _git(seed, "remote", "add", "origin", bare)
    _git(seed, "push", "-u", "origin", SYNC_BRANCH)

    subprocess.run(
        ["git", "clone", bare, clone_a], check=True,
        capture_output=True, text=True)
    subprocess.run(
        ["git", "clone", bare, clone_b], check=True,
        capture_output=True, text=True)
    for clone in (clone_a, clone_b):
        _git(clone, "config", "user.email", "nebula-test@local")
        _git(clone, "config", "user.name", "Nebula Test")

    marker = os.path.join(clone_a, "handoff.txt")
    with open(marker, "w", encoding="utf-8") as fh:
        fh.write("from A\n")
    queue = os.path.join(clone_a, "offload_queue.json")
    with open(queue, "w", encoding="utf-8") as fh:
        fh.write("{}\n")
    ignore = os.path.join(clone_a, ".gitignore")
    with open(ignore, "w", encoding="utf-8") as fh:
        fh.write("offload_queue.json\n")
    # Pretend the queue was tracked (the bug Save has to kill).
    _git(clone_a, "add", "-f", "offload_queue.json")
    _git(clone_a, "commit", "-m", "track queue by mistake")

    result = save_source_snapshot(root=clone_a, host="TEST-PC", now="2026-08-23 02:00")
    check("save ok", result.get("ok"), result.get("message"))
    check("save commits onto main",
          _git(clone_a, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
          == SYNC_BRANCH)
    check("save does not keep queue tracked",
          "offload_queue.json" not in _git(clone_a, "ls-files").stdout)
    check("save committed the handoff file",
          os.path.isfile(os.path.join(clone_a, "handoff.txt")))

    dirty = os.path.join(clone_b, "scratch.txt")
    with open(dirty, "w", encoding="utf-8") as fh:
        fh.write("nope\n")
    refused = load_source_snapshot(root=clone_b)
    check("load refuses dirty", not refused.get("ok"), refused.get("message"))
    check("load dirty names Save",
          "Save this machine" in (refused.get("message") or ""))
    os.remove(dirty)

    loaded = load_source_snapshot(root=clone_b)
    check("load ok on clean clone", loaded.get("ok"), loaded.get("message"))
    got = os.path.join(clone_b, "handoff.txt")
    check("second clone received the file",
          os.path.isfile(got) and open(got, encoding="utf-8").read() == "from A\n")
    check("second clone did not receive the queue",
          not os.path.isfile(os.path.join(clone_b, "offload_queue.json"))
          or "offload_queue.json" not in _git(clone_b, "ls-files").stdout)
except Exception as exc:
    check("save/load temp-repo", False, str(exc))
finally:
    shutil.rmtree(work, ignore_errors=True)


# --- Two PCs committing must combine, never replace each other ---------------
from obsauto.updater import sync_source_checkout

split = _tempfile.mkdtemp(prefix="nebula-split-")
split_bare = os.path.join(split, "origin.git")
pc_a = os.path.join(split, "a")
pc_b = os.path.join(split, "b")
try:
    os.makedirs(split_bare)
    _git(split_bare, "init", "--bare", "-b", SYNC_BRANCH)
    split_seed = os.path.join(split, "seed")
    os.makedirs(split_seed)
    _git(split_seed, "init", "-b", SYNC_BRANCH)
    _git(split_seed, "config", "user.email", "nebula-test@local")
    _git(split_seed, "config", "user.name", "Nebula Test")
    with open(os.path.join(split_seed, "README.md"), "w", encoding="utf-8") as fh:
        fh.write("seed\n")
    _git(split_seed, "add", "README.md")
    _git(split_seed, "commit", "-m", "seed")
    _git(split_seed, "remote", "add", "origin", split_bare)
    _git(split_seed, "push", "-u", "origin", SYNC_BRANCH)
    subprocess.run(
        ["git", "clone", split_bare, pc_a], check=True,
        capture_output=True, text=True)
    subprocess.run(
        ["git", "clone", split_bare, pc_b], check=True,
        capture_output=True, text=True)
    for clone in (pc_a, pc_b):
        _git(clone, "config", "user.email", "nebula-test@local")
        _git(clone, "config", "user.name", "Nebula Test")

    with open(os.path.join(pc_a, "from-a.txt"), "w", encoding="utf-8") as fh:
        fh.write("desktop\n")
    saved_a = save_source_snapshot(root=pc_a, host="ALIEN-PC", now="2026-10-15 12:00")
    check("first PC save still pushes", saved_a.get("ok"), saved_a.get("message"))

    with open(os.path.join(pc_b, "from-b.txt"), "w", encoding="utf-8") as fh:
        fh.write("laptop\n")
    saved_b = save_source_snapshot(root=pc_b, host="STRIX-LAPTOP", now="2026-10-15 12:05")
    check("second PC save combines instead of replacing",
          saved_b.get("ok") and not saved_b.get("replaced"),
          saved_b.get("message"))
    check("combined save kept both files",
          os.path.isfile(os.path.join(pc_b, "from-a.txt"))
          and os.path.isfile(os.path.join(pc_b, "from-b.txt")))
    caught_up = load_source_snapshot(root=pc_a)
    check("first PC load receives the other commit",
          caught_up.get("ok")
          and os.path.isfile(os.path.join(pc_a, "from-b.txt")),
          caught_up.get("message"))

    # Same file, two edits: refuse, and do not leave a rebase half-done.
    with open(os.path.join(pc_a, "README.md"), "w", encoding="utf-8") as fh:
        fh.write("desktop edit\n")
    clash_a = save_source_snapshot(root=pc_a, host="ALIEN-PC", now="2026-10-15 12:10")
    check("desktop clash commit pushed", clash_a.get("ok"), clash_a.get("message"))
    with open(os.path.join(pc_b, "README.md"), "w", encoding="utf-8") as fh:
        fh.write("laptop edit\n")
    clash_b = save_source_snapshot(root=pc_b, host="STRIX-LAPTOP", now="2026-10-15 12:11")
    check("clashing save does not overwrite origin",
          not clash_b.get("ok")
          and "Neither side was overwritten" in (clash_b.get("message") or ""),
          clash_b.get("message"))
    origin_readme = _git(split_bare, "show", "%s:README.md" % SYNC_BRANCH).stdout
    check("origin still has the first PC's edit",
          origin_readme == "desktop edit\n", repr(origin_readme))
    local_readme = open(os.path.join(pc_b, "README.md"), encoding="utf-8").read()
    check("second PC still has its own edit", local_readme == "laptop edit\n",
          repr(local_readme))
    rebase_head = _git(
        pc_b, "rev-parse", "--verify", "--quiet", "REBASE_HEAD", check=False)
    check("failed combine is not left mid-rebase",
          rebase_head.returncode != 0)

    # Auto-sync heals a clean divergence the same way, without Save.
    heal_b = os.path.join(split, "heal")
    subprocess.run(
        ["git", "clone", split_bare, heal_b], check=True,
        capture_output=True, text=True)
    _git(heal_b, "config", "user.email", "nebula-test@local")
    _git(heal_b, "config", "user.name", "Nebula Test")
    with open(os.path.join(pc_a, "later-a.txt"), "w", encoding="utf-8") as fh:
        fh.write("later\n")
    later = save_source_snapshot(root=pc_a, host="ALIEN-PC", now="2026-10-15 12:20")
    check("later desktop save pushed", later.get("ok"), later.get("message"))
    with open(os.path.join(heal_b, "later-b.txt"), "w", encoding="utf-8") as fh:
        fh.write("also\n")
    _git(heal_b, "add", "later-b.txt")
    _git(heal_b, "commit", "-m", "laptop only")
    healed = sync_source_checkout(root=heal_b)
    check("auto-sync rebases a clean split and pushes",
          healed.get("ok") and healed.get("pushed"), healed.get("message"))
    both = load_source_snapshot(root=pc_a)
    check("auto-sync kept both later files",
          both.get("ok")
          and os.path.isfile(os.path.join(pc_a, "later-b.txt"))
          and os.path.isfile(os.path.join(heal_b, "later-a.txt")),
          both.get("message"))
except Exception as exc:
    check("two-PC combine", False, str(exc))
finally:
    shutil.rmtree(split, ignore_errors=True)


# --- relaunch_source: the update window is the waiter ------------------------
import tempfile
import subprocess as _subprocess_mod


class _FakePopen:
    calls = []

    def __init__(self, *a, **k):
        _FakePopen.calls.append((a, k))


# relaunch_source does its own ``import subprocess``, which yields the same
# module object - patching the attribute here reaches it either way.
_real_popen = _subprocess_mod.Popen
_subprocess_mod.Popen = _FakePopen
try:
    _fake_root = tempfile.mkdtemp(prefix="nebula_relaunch_test_")

    # Frozen builds must refuse (is_frozen probes sys.frozen).
    _frozen_flag = getattr(sys, "frozen", None)
    sys.frozen = True
    try:
        r = updater_mod.relaunch_source(root=_fake_root)
    finally:
        if _frozen_flag is None:
            del sys.frozen
        else:
            sys.frozen = _frozen_flag
    check("relaunch refuses frozen builds", not r.get("ok"), r)

    r = updater_mod.relaunch_source(root=os.path.join(_fake_root, "nope"))
    check("relaunch refuses non-checkout", not r.get("ok"), r)

    # Happy path: entry exists, Popen gets the update window, not a silent helper.
    os.makedirs(os.path.join(_fake_root, "spike"), exist_ok=True)
    _entry = os.path.join(_fake_root, "spike", "app.py")
    with open(_entry, "w", encoding="utf-8") as fh:
        fh.write("# entry stub\n")
    _FakePopen.calls.clear()
    r = updater_mod.relaunch_source(root=_fake_root, pid=4321)
    check("relaunch happy path ok", bool(r.get("ok")), r)
    _argv = list(_FakePopen.calls[0][0][0]) if _FakePopen.calls else []
    _cwd = _FakePopen.calls[0][1].get("cwd") if _FakePopen.calls else ""
    check("update window spawned with --source-update and the pid",
          _argv[-4:] == [_entry, "--source-update", "--pid", "4321"]
          and _cwd == _fake_root, (_argv, _cwd))
    check("relaunch does not write a temp helper",
          not os.path.isfile(os.path.join(
              tempfile.gettempdir(), "_nebula_relaunch.py")))
finally:
    _subprocess_mod.Popen = _real_popen

# The window process waits, then either starts --show or wakes the mutex holder.
from obsauto import update_apply as _apply


def _restart_calls(held):
    with mock.patch.object(_apply, "pid_alive", return_value=False), \
            mock.patch.object(_apply, "mutex_held", return_value=held), \
            mock.patch.object(_apply, "pulse_wake", return_value=True) as wake, \
            mock.patch.object(_apply.subprocess, "Popen") as popen, \
            mock.patch.object(_apply.time, "sleep"):
        _apply.source_restart_after(4321, "pythonw", _entry, _fake_root)
    return popen, wake


try:
    _popen, _wake = _restart_calls(False)
    _show = list(_popen.call_args[0][0]) if _popen.call_args else []
    check("source restart starts --show when the mutex is free",
          _show == ["pythonw", _entry, "--show"]
          and _popen.call_args[1].get("cwd") == _fake_root
          and not _wake.called, _show)
    _popen, _wake = _restart_calls(True)
    check("source restart wakes the copy that already holds the mutex",
          _wake.called and not _popen.called)
except Exception as exc:
    check("source restart handoff", False, str(exc))
finally:
    shutil.rmtree(_fake_root, ignore_errors=True)

# A short body must not be renamed onto the download path.
import io
_short_dest = os.path.join(tempfile.gettempdir(), "nebula-short-download.exe")


class _ShortBody:
    headers = {"Content-Length": "8"}

    def __init__(self):
        self._buf = io.BytesIO(b"abcd")

    def read(self, _n):
        return self._buf.read(_n)

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False


try:
    if os.path.exists(_short_dest):
        os.remove(_short_dest)
    with mock.patch("urllib.request.urlopen", return_value=_ShortBody()):
        _short_error = ""
        try:
            updater_mod.download_update("http://example.invalid/Nebula.exe", _short_dest)
        except RuntimeError as exc:
            _short_error = str(exc)
    check("short download is refused",
          "stopped early" in _short_error and not os.path.exists(_short_dest),
          _short_error)
except Exception as exc:
    check("short download is refused", False, str(exc))

# --- Update now: the laptop has conflicting edits, the desktop pushed --------
from obsauto.updater import BACKUP_PREFIX, update_source_now

upd = _tempfile.mkdtemp(prefix="nebula-update-")
try:
    ubare = os.path.join(upd, "origin.git")
    os.makedirs(ubare)
    _git(ubare, "init", "--bare", "-b", SYNC_BRANCH)
    useed = os.path.join(upd, "seed")
    os.makedirs(useed)
    _git(useed, "init", "-b", SYNC_BRANCH)
    _git(useed, "config", "user.email", "nebula-test@local")
    _git(useed, "config", "user.name", "Nebula Test")
    with open(os.path.join(useed, "toast.js"), "w", encoding="utf-8") as fh:
        fh.write("one\n")
    _git(useed, "add", "toast.js")
    _git(useed, "commit", "-m", "seed")
    _git(useed, "remote", "add", "origin", ubare)
    _git(useed, "push", "-u", "origin", SYNC_BRANCH)
    desk = os.path.join(upd, "desk")
    lap = os.path.join(upd, "lap")
    for clone in (desk, lap):
        subprocess.run(["git", "clone", ubare, clone], check=True,
                       capture_output=True, text=True)
        _git(clone, "config", "user.email", "nebula-test@local")
        _git(clone, "config", "user.name", "Nebula Test")

    nothing = update_source_now(root=lap, host="LAP", now="t0")
    check("update now with nothing new is a no-op",
          nothing.get("ok") and not nothing.get("updated"),
          nothing.get("message"))

    with open(os.path.join(desk, "toast.js"), "w", encoding="utf-8") as fh:
        fh.write("desktop\n")
    _git(desk, "commit", "-am", "desktop change")
    _git(desk, "push", "origin", SYNC_BRANCH)
    with open(os.path.join(lap, "toast.js"), "w", encoding="utf-8") as fh:
        fh.write("laptop\n")
    with open(os.path.join(lap, "notes.md"), "w", encoding="utf-8") as fh:
        fh.write("untracked\n")

    res = update_source_now(root=lap, host="LAP", now="20261214-1400")
    check("update now succeeds over conflicting local edits",
          res.get("ok") and res.get("updated"), res.get("message"))
    check("laptop now runs the desktop's code",
          open(os.path.join(lap, "toast.js"), encoding="utf-8").read()
          == "desktop\n")
    check("laptop matches origin/main exactly",
          _git(lap, "rev-parse", "HEAD").stdout
          == _git(lap, "rev-parse", "origin/main").stdout)
    backup = res.get("backup") or ""
    check("local edits kept on a backup branch",
          backup.startswith(BACKUP_PREFIX)
          and _git(lap, "show", "%s:toast.js" % backup).stdout == "laptop\n",
          backup)
    check("untracked files are left alone",
          os.path.isfile(os.path.join(lap, "notes.md")))
    check("backup branch is not pushed",
          backup not in _git(ubare, "branch", "--list").stdout)
    check("update now leaves the tree on main",
          _git(lap, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
          == SYNC_BRANCH)
    subjects = [c["subject"] for c in res.get("changes") or []]
    check("update now lists what changed, prefix dropped",
          subjects == ["Desktop change"], subjects)
    ulog = os.path.join(lap, "logs", "updates.log")
    check("update is written to logs/updates.log",
          os.path.isfile(ulog)
          and "  - Desktop change" in open(ulog, encoding="utf-8").read())

    # The check carries the same list before anything is installed.
    with open(os.path.join(desk, "toast.js"), "w", encoding="utf-8") as fh:
        fh.write("desktop two\n")
    _git(desk, "commit", "-am", "claude: second desktop change")
    _git(desk, "push", "origin", SYNC_BRANCH)
    from obsauto.updater import check_source_sync, offer_from_check
    chk = check_source_sync(root=lap)
    check("check lists incoming changes",
          [c["subject"] for c in chk.get("changes") or []]
          == ["Second desktop change"], chk.get("changes"))
    off = offer_from_check(chk, "")
    check("corner prompt names the newest change",
          off and "Second desktop change" in off.get("detail", ""),
          off)

    # Auto-push hook: Nebula turns it on; the updater's own commits skip it.
    from obsauto.updater import HOOKS_DIR, ensure_autopush_hook
    os.makedirs(os.path.join(lap, HOOKS_DIR), exist_ok=True)
    shutil.copy(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), HOOKS_DIR, "post-commit"),
                os.path.join(lap, HOOKS_DIR, "post-commit"))
    check("hook is switched on", ensure_autopush_hook(lap))
    check("hooksPath points at .githooks",
          _git(lap, "config", "--get", "core.hooksPath").stdout.strip()
          == HOOKS_DIR)
    _git(lap, "config", "--unset", "core.hooksPath")
    _git(lap, "config", "core.hooksPath", "elsewhere")
    check("someone else's hooksPath is left alone",
          not ensure_autopush_hook(lap)
          and _git(lap, "config", "--get", "core.hooksPath").stdout.strip()
          == "elsewhere")
    _git(lap, "config", "--unset", "core.hooksPath")

    # Committed work goes up even while other files are being edited.
    from obsauto.updater import sync_source_checkout
    _git(lap, "pull", "-q", "origin", SYNC_BRANCH)
    with open(os.path.join(lap, "new.txt"), "w", encoding="utf-8") as fh:
        fh.write("laptop work\n")
    _git(lap, "add", "new.txt")
    _git(lap, "commit", "-m", "laptop work")
    with open(os.path.join(lap, "toast.js"), "a", encoding="utf-8") as fh:
        fh.write("half done\n")
    pushed = sync_source_checkout(root=lap)
    check("sync pushes commits while other files are dirty",
          pushed.get("pushed")
          and "laptop work" in _git(ubare, "log", "-1", "--format=%s").stdout,
          pushed.get("message"))
    check("dirty edits untouched by that push",
          open(os.path.join(lap, "toast.js"), encoding="utf-8").read()
          .endswith("half done\n"))
except Exception as exc:
    check("update now temp-repo", False, str(exc))
finally:
    shutil.rmtree(upd, ignore_errors=True)


failed = 0
for name, passed, detail in results:
    mark = "PASS" if passed else "FAIL"
    print(f"[{mark}] {name}" + (f" — {detail}" if detail and not passed else ""))
    if not passed:
        failed += 1
print(f"\n{len(results) - failed}/{len(results)} passed")
sys.exit(1 if failed else 0)
