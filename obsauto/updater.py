"""Nebula updates: GitHub Releases (frozen) + source sync (git checkout).

Dev / source clones use Settings → Updates → Check for updates / Update now (Save this machine pushes local work).
This module is also for the packaged ``Nebula.exe`` next to the user's config.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

from . import __version__
from .paths import APP_DIR

DEFAULT_REPO = "theoriginalcheese/nebula"
# Laptop/desktop Save/Load always uses this branch. No wip shuttle — Anthony
# tracks one place, and leftover cursor/* branches were the whole problem.
SYNC_BRANCH = "main"
# How often a running source checkout fetches origin/main and, when the
# tree is clean, rebases its own commits on top. Once-at-boot left the two
# PCs diverged for as long as they stayed open.
SOURCE_SYNC_INTERVAL_S = 15 * 60
USER_AGENT = f"Nebula/{__version__} (+https://github.com/{DEFAULT_REPO})"


def _ssh_auth_failed_text(err):
    err = err or ""
    needles = (
        "Permission denied",
        "Could not read from remote",
        "Host key verification failed",
        "Authentication failed",
        "publickey",
        "Could not resolve hostname",
        "Repository not found",
        "ERROR: Repository not found",
    )
    return any(n in err for n in needles)


def parse_version(text):
    """Turn 'v1.2.3' / '1.2.3-beta' into a comparable tuple of ints."""
    if not text:
        return ()
    cleaned = text.strip().lstrip("vV")
    nums = re.findall(r"\d+", cleaned.split("-", 1)[0])
    return tuple(int(n) for n in nums)


def is_newer(remote, local=__version__):
    a, b = parse_version(remote), parse_version(local)
    if not a:
        return False
    # Pad so 1.2 vs 1.2.0 compares cleanly.
    n = max(len(a), len(b))
    a = a + (0,) * (n - len(a))
    b = b + (0,) * (n - len(b))
    return a > b


def _api_headers(token=None):
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": USER_AGENT,
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _fetch_latest_release_info(repo=DEFAULT_REPO, token=None, timeout=15):
    """Fetch /releases/latest, return (tag, release_dict) or (None, None) on 404."""
    url = f"https://api.github.com/repos/{repo}/releases/latest"

    def once(tok):
        req = urllib.request.Request(url, headers=_api_headers(tok))
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return data.get("tag_name") or "", data

    try:
        return once(token)
    except urllib.error.HTTPError as e:
        # Bad/expired local token must not break public Checks — retry anonymous.
        if e.code in (401, 403) and token:
            try:
                return once(None)
            except Exception:
                pass
        if e.code == 404:
            return None, None
        body = e.read().decode("utf-8", errors="replace")[:200]
        raise RuntimeError(f"GitHub HTTP {e.code}: {body}") from e
    except urllib.error.URLError as e:
        raise RuntimeError(f"Could not reach GitHub: {e.reason}") from e


def _fetch_latest_tag(repo=DEFAULT_REPO, token=None, timeout=15):
    """Highest semver tag from git/refs/tags, or None if unavailable.

    Soft-fails on network/404 so a tags blip does not break Checks when
    /releases/latest already succeeded. 401/403 with a token retries anonymous.
    """
    url = f"https://api.github.com/repos/{repo}/git/refs/tags"

    def once(tok):
        req = urllib.request.Request(url, headers=_api_headers(tok))
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    try:
        refs = once(token)
    except urllib.error.HTTPError as e:
        if e.code in (401, 403) and token:
            try:
                refs = once(None)
            except Exception:
                return None
        else:
            return None
    except (urllib.error.URLError, ValueError, TypeError):
        return None
    # Single-tag repos return one object; multi-tag return a list.
    if isinstance(refs, dict):
        refs = [refs]
    if not isinstance(refs, list):
        return None
    versions = []
    for ref in refs:
        ref_name = (ref or {}).get("ref", "")
        if not ref_name.startswith("refs/tags/"):
            continue
        tag = ref_name[len("refs/tags/"):]
        ver = parse_version(tag)
        if ver:
            versions.append((tag, ver))
    if not versions:
        return None
    versions.sort(key=lambda x: x[1], reverse=True)
    return versions[0][0]


def fetch_latest_release(repo=DEFAULT_REPO, token=None, timeout=15):
    """Return a dict for the newest GitHub release *or* semver tag.

    Prefer /releases/latest (has notes + assets). If a higher semver **tag**
    exists without a published Release yet (e.g. ``v4.0.1`` tag, only
    ``v4.0.0`` Release), surface that tag so the UI does not lie "latest".
    """
    release_tag, release_data = _fetch_latest_release_info(
        repo=repo, token=token, timeout=timeout)
    latest_tag = _fetch_latest_tag(repo=repo, token=token, timeout=timeout)

    if not release_tag and not latest_tag:
        raise RuntimeError("No releases or tags found on GitHub")

    data = release_data or {"tag_name": "", "assets": []}
    tag_only = False
    if latest_tag and parse_version(latest_tag) > parse_version(release_tag or ""):
        tag_only = True
        data = {
            "tag_name": latest_tag,
            "name": latest_tag,
            "body": "",
            "html_url": f"https://github.com/{repo}/releases/tag/{latest_tag}",
            "assets": [],
            "published_at": "",
        }

    tag = data.get("tag_name") or release_tag or latest_tag or ""
    assets = data.get("assets") or []
    exe = None
    for asset in assets:
        name = (asset.get("name") or "").lower()
        if name.endswith(".exe") and "nebula" in name:
            exe = asset
            break
    if exe is None:
        for asset in assets:
            if (asset.get("name") or "").lower().endswith(".exe"):
                exe = asset
                break

    html_url = data.get("html_url") or ""
    if not html_url and tag:
        html_url = (
            f"https://github.com/{repo}/releases/tag/{tag}"
            if tag_only or not release_data
            else f"https://github.com/{repo}/releases/latest"
        )

    return {
        "tag": tag,
        "version": tag.lstrip("vV"),
        "name": data.get("name") or tag,
        "notes": data.get("body") or "",
        "html_url": html_url,
        "asset_name": (exe or {}).get("name"),
        "asset_url": (exe or {}).get("browser_download_url"),
        "asset_size": (exe or {}).get("size") or None,
        "asset_sha256": _sha256_from_digest((exe or {}).get("digest")),
        "published_at": data.get("published_at") or "",
        "tag_only": tag_only,
    }


def offer_from_check(result, dismissed_tag=""):
    """The corner prompt, or None when there is nothing worth showing.

    A source checkout is offered even with local edits: Update now backs
    them up to a branch instead of refusing. The tag is origin/main, so
    dismissing this one still shows the next commit GitHub gets.
    """
    if not isinstance(result, dict) or result.get("status") != "update":
        return None
    kind = result.get("kind") or "release"
    if kind == "source":
        tag = "source:" + (result.get("remote_head") or "")
        detail = result.get("message") or "A newer Nebula is on GitHub."
        subjects = [c.get("subject", "") for c in result.get("changes") or []]
        if subjects:
            detail = "New: " + subjects[0] + (
                " (+%d more)" % (len(subjects) - 1) if len(subjects) > 1 else "")
    else:
        release = result.get("release") or {}
        tag = (release.get("tag") or "").strip()
        detail = result.get("message") or "A newer build is on GitHub."
    if not tag or tag == (dismissed_tag or ""):
        return None
    return {
        "tag": tag,
        "kind": kind,
        "title": "Update available",
        "detail": detail,
    }


def check_for_update(repo=DEFAULT_REPO, token=None, local_version=__version__):
    """Compare this install to GitHub.

    Source checkouts compare ``HEAD`` to ``origin/main``. Packaged builds
    still compare Releases.
    """
    if not is_frozen() and source_checkout_root():
        return check_source_sync()
    release = fetch_latest_release(repo=repo, token=token)
    remote = release.get("version") or release.get("tag") or ""
    if not is_newer(remote, local_version):
        return {"status": "current", "release": release, "local": local_version,
                "kind": "release",
                "message": "You're on the latest (%s)." % local_version}
    if not release.get("asset_url"):
        return {"status": "no_asset", "release": release, "local": local_version,
                "kind": "release",
                "message": "%s is on GitHub but has no .exe asset yet." % (
                    release.get("tag") or remote or "?")}
    return {"status": "update", "release": release, "local": local_version,
            "kind": "release",
            "message": "%s is available (you have %s)." % (
                release.get("tag") or remote, local_version)}


def _sha256_from_digest(digest):
    """GitHub asset ``digest`` is ``sha256:<hex>``. Anything else is ignored."""
    if not isinstance(digest, str) or not digest.startswith("sha256:"):
        return None
    hexdigest = digest.split(":", 1)[1].strip().lower()
    if len(hexdigest) != 64:
        return None
    return hexdigest


def download_update(asset_url, dest_path, token=None, timeout=120,
                    expected_size=None, expected_sha256=None):
    """Download a release asset to ``dest_path`` (atomic via .partial).

    A dropped connection makes ``read`` return ``b""`` instead of raising, so
    the byte count has to be checked against Content-Length or the size
    GitHub published. A short file is deleted, not renamed into place.
    """
    req = urllib.request.Request(asset_url, headers=_api_headers(token))
    partial = dest_path + ".partial"
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp, open(partial, "wb") as out:
            expected = int(expected_size) if expected_size else 0
            if not expected:
                header = resp.headers.get("Content-Length") if resp.headers else None
                if header and str(header).isdigit():
                    expected = int(header)
            got = 0
            while True:
                chunk = resp.read(1024 * 256)
                if not chunk:
                    break
                out.write(chunk)
                got += len(chunk)
        if expected and got != expected:
            raise RuntimeError(
                "Download stopped early (%s of %s bytes)." % (got, expected))
        os.replace(partial, dest_path)
        digest = (expected_sha256 or "").strip().lower()
        if digest:
            import hashlib
            check = hashlib.sha256()
            with open(dest_path, "rb") as fh:
                for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                    check.update(chunk)
            if check.hexdigest().lower() != digest:
                try:
                    os.remove(dest_path)
                except OSError:
                    pass
                raise RuntimeError(
                    "Download didn't match the published hash.")
    finally:
        if os.path.exists(partial):
            try:
                os.remove(partial)
            except OSError:
                pass
    return dest_path


def default_download_path(asset_name=None):
    name = asset_name or "Nebula.exe"
    # Don't overwrite the running exe in place — write beside it.
    base, ext = os.path.splitext(name)
    return os.path.join(APP_DIR, f"{base}-update{ext or '.exe'}")


def is_frozen():
    return bool(getattr(sys, "frozen", False))


def source_checkout_root():
    """Repo root when running from a git clone; else None."""
    if is_frozen():
        return None
    # APP_DIR in dev is the package parent (repo root). Worktrees use a
    # ``.git`` *file* pointing at the common dir — still a checkout.
    git_meta = os.path.join(APP_DIR, ".git")
    if os.path.isdir(git_meta) or os.path.isfile(git_meta):
        return APP_DIR
    return None


def _run_git(root, args, timeout=90, rewrite=None):
    import subprocess
    from .silent_proc import resolve_git, run_kwargs

    cmd = list(args)
    if cmd and cmd[0] == "git":
        cmd = [resolve_git()] + list(rewrite or []) + cmd[1:]
    kwargs = {
        "cwd": root,
        "capture_output": True,
        "text": True,
        "timeout": timeout,
        "env": _git_env(),
    }
    kwargs.update(run_kwargs())
    return subprocess.run(cmd, **kwargs)


def _git_env():
    """The updater pushes on its own terms, so the auto-push hook stands down."""
    env = dict(os.environ)
    env["NEBULA_NO_AUTOPUSH"] = "1"
    return env


def _ssh_auth_failed(proc):
    err = (proc.stderr or proc.stdout or "")
    return (
        "Permission denied" in err
        or "Could not read from remote" in err
        or "Host key verification failed" in err
    )


def _https_rewrite(root, timeout=15):
    origin = _run_git(root, ["git", "remote", "get-url", "origin"], timeout)
    url = (origin.stdout or "").strip()
    if not url or url.startswith("https://") or url.startswith("http://"):
        return []
    path = ""
    if url.startswith("git@"):
        _, _, rest = url.partition(":")
        path = rest
    elif url.startswith("ssh://"):
        after = url.split("://", 1)[-1]
        path = after.split("/", 1)[-1] if "/" in after else ""
    path = path.removeprefix("/").removesuffix(".git")
    if "/" not in path:
        path = DEFAULT_REPO
    https = "https://github.com/%s.git" % path
    return ["-c", "url.%s.insteadOf=%s" % (https, url)]


def _fetch_origin(root, timeout=90):
    rewrite = []
    fetch = _run_git(root, ["git", "fetch", "origin"], timeout)
    if fetch.returncode != 0 and _ssh_auth_failed(fetch):
        rewrite = _https_rewrite(root)
        if rewrite:
            fetch = _run_git(
                root, ["git", "fetch", "origin"], timeout, rewrite=rewrite)
    return fetch, rewrite


def _head_oneline(root):
    proc = _run_git(root, ["git", "log", "-1", "--oneline"], 15)
    return (proc.stdout or "").strip()


def _porcelain(root):
    proc = _run_git(root, ["git", "status", "--porcelain"], 15)
    return (proc.stdout or "").strip()


def _rev_parse(root, ref):
    proc = _run_git(
        root, ["git", "rev-parse", "--verify", "--quiet", ref], 15)
    if proc.returncode != 0:
        return ""
    return (proc.stdout or "").strip()


def _ahead_count(root, a, b):
    proc = _run_git(root, ["git", "rev-list", "--count", "%s..%s" % (a, b)], 15)
    if proc.returncode != 0:
        return 0
    try:
        return int((proc.stdout or "0").strip() or "0")
    except ValueError:
        return 0


def _push_rejected(err):
    err = err or ""
    return (
        "non-fast-forward" in err
        or "Updates were rejected" in err
        or "failed to push some refs" in err
    )


def _rebase_onto_origin(root, branch, timeout):
    """Replay local commits onto ``origin/<branch>`` when it has moved.

    A clean fast-forward is a rebase too. A conflict aborts, so neither
    side is replaced: the other PC's commits stay on origin, and this
    PC's commits stay where they were. Never force-pushes.
    """
    remote = "origin/%s" % branch
    if not _rev_parse(root, remote):
        return {"ok": True, "rebased": False, "message": ""}
    if _ahead_count(root, "HEAD", remote) <= 0:
        return {"ok": True, "rebased": False, "message": ""}
    rebase = _run_git(root, ["git", "rebase", remote], timeout)
    if rebase.returncode != 0:
        _run_git(root, ["git", "rebase", "--abort"], 30)
        detail = (rebase.stderr or rebase.stdout or "rebase failed").strip()
        tip = detail.splitlines()[-1] if detail else "conflict"
        return {
            "ok": False,
            "rebased": False,
            "message": (
                "This PC and origin/%s each have commits that do not "
                "combine (%s). Neither side was overwritten."
                % (branch, tip)
            ),
        }
    return {
        "ok": True,
        "rebased": True,
        "message": "Combined this PC's commits onto origin/%s." % branch,
    }


def _refresh_version():
    try:
        from . import version as version_mod
        version_mod.git_describe(force=True)
    except Exception:
        pass


def _git_exc_result(exc, head=""):
    import subprocess
    if isinstance(exc, FileNotFoundError):
        return {"ok": False, "message": "git is not on PATH.", "head": head}
    if isinstance(exc, subprocess.TimeoutExpired):
        return {"ok": False, "message": "git timed out.", "head": head}
    return {"ok": False, "message": str(exc), "head": head}


_STARTED_HEAD = {}


def remember_started_head(root=None):
    """Note which commit this process loaded, once, at startup.

    Auto-sync can fast-forward the checkout while Nebula runs; the files
    are new but the running code is not. Comparing against this tells the
    check to offer a restart instead of claiming it is current.
    """
    root = root or source_checkout_root()
    if not root or root in _STARTED_HEAD:
        return _STARTED_HEAD.get(root, "")
    try:
        _STARTED_HEAD[root] = _rev_parse(root, "HEAD")
    except Exception:
        _STARTED_HEAD[root] = ""
    return _STARTED_HEAD[root]


def check_source_sync(root=None, timeout=90):
    from .version import display_version

    root = root or source_checkout_root()
    if not root:
        raise RuntimeError("Not a git checkout.")
    fetch, _rewrite = _fetch_origin(root, timeout)
    if fetch.returncode != 0:
        err = (fetch.stderr or fetch.stdout or "fetch failed").strip()
        raise RuntimeError(err)
    remote = "origin/%s" % SYNC_BRANCH
    remote_head = _rev_parse(root, remote)
    ahead = _ahead_count(root, "HEAD", remote) if remote_head else 0
    local_ahead = _ahead_count(root, remote, "HEAD") if remote_head else 0
    dirty = bool(_porcelain(root))
    local_label = display_version()
    changes = []
    if ahead > 0:
        changes = change_list(root, "HEAD", remote)
        status = "update"
        message = "A newer Nebula is on GitHub (%d commit%s). Click Update now." % (
            ahead, "" if ahead == 1 else "s")
        if dirty or local_ahead > 0:
            message += (" Edits made on this PC are kept on a backup "
                        "branch, not lost.")
    elif (_STARTED_HEAD.get(root)
          and _STARTED_HEAD[root] != _rev_parse(root, "HEAD")):
        changes = change_list(
            root, _STARTED_HEAD[root], _rev_parse(root, "HEAD"))
        status = "update"
        message = ("A newer Nebula is downloaded but this window is still "
                   "running the old one. Click Update now to restart.")
    else:
        status = "current"
        message = "You're on the latest (%s)." % local_label
    return {
        "status": status,
        "release": {},
        "local": local_label,
        "message": message,
        "kind": "source",
        "ahead": ahead,
        "local_ahead": local_ahead,
        "head": _rev_parse(root, "HEAD"),
        "remote_head": remote_head,
        "dirty": dirty,
        "changes": changes,
    }


def save_source_snapshot(root=None, timeout=90, now=None, host=None):
    """Commit the working tree onto ``main`` and push it.

    If the other PC pushed in the meantime, local commits are replayed on
    top of theirs. A conflict is reported and origin is left alone.
    """
    root = root or source_checkout_root()
    if not root:
        return {"ok": False, "message": "Not a git checkout.", "head": ""}
    try:
        current = _run_git(
            root, ["git", "rev-parse", "--abbrev-ref", "HEAD"], 15)
        name = (current.stdout or "").strip() or "HEAD"
        if name != SYNC_BRANCH:
            co = _run_git(root, ["git", "checkout", "-B", SYNC_BRANCH], 30)
            if co.returncode != 0:
                err = (co.stderr or co.stdout or "checkout failed").strip()
                return {
                    "ok": False,
                    "message": "Could not switch to main: %s" % err,
                    "head": _head_oneline(root),
                }

        add = _run_git(root, ["git", "add", "-A"], timeout)
        if add.returncode != 0:
            err = (add.stderr or add.stdout or "git add failed").strip()
            return {"ok": False, "message": err, "head": _head_oneline(root)}
        _run_git(
            root,
            ["git", "rm", "--cached", "-f", "--ignore-unmatch",
             "--", "offload_queue.json"],
            15,
        )

        committed = False
        if _porcelain(root):
            host = host or (
                os.environ.get("COMPUTERNAME")
                or os.environ.get("HOSTNAME")
                or "machine")
            if now is None:
                stamp = time.strftime("%Y-%m-%d %H:%M")
            elif hasattr(now, "strftime"):
                stamp = now.strftime("%Y-%m-%d %H:%M")
            else:
                stamp = str(now)
            staged = _run_git(
                root, ["git", "diff", "--cached", "--name-only"], 15)
            names = [n for n in (staged.stdout or "").splitlines() if n]
            what = ", ".join(names[:4]) + (
                " +%d more" % (len(names) - 4) if len(names) > 4 else "")
            msg = "nebula: save %s %s%s" % (
                host, stamp, (" (%s)" % what) if what else "")
            commit = _run_git(root, [
                "git",
                "-c", "user.name=Nebula",
                "-c", "user.email=nebula@local",
                "commit", "-m", msg,
            ], timeout)
            if commit.returncode != 0:
                err = (commit.stderr or commit.stdout or "commit failed").strip()
                if "nothing to commit" in err.lower():
                    committed = False
                else:
                    return {"ok": False, "message": err,
                            "head": _head_oneline(root)}
            else:
                committed = True

        fetch, rewrite = _fetch_origin(root, timeout)
        integrated = False
        if fetch.returncode != 0:
            err = (fetch.stderr or fetch.stdout or "fetch failed").strip()
            return {
                "ok": False,
                "message": "%s — origin was not replaced." % err,
                "head": _head_oneline(root),
            }
        last_err = "push failed"
        pushed = False
        for _attempt in range(3):
            rebase = _rebase_onto_origin(root, SYNC_BRANCH, timeout)
            if not rebase.get("ok"):
                return {
                    "ok": False,
                    "message": rebase.get("message") or "rebase failed",
                    "head": _head_oneline(root),
                    "replaced": False,
                    "committed": committed,
                }
            integrated = integrated or bool(rebase.get("rebased"))
            push = _run_git(
                root, ["git", "push", "-u", "origin", SYNC_BRANCH],
                timeout, rewrite=rewrite)
            if push.returncode == 0:
                pushed = True
                break
            err = (push.stderr or push.stdout or "push failed").strip()
            last_err = err
            if not _push_rejected(err):
                return {
                    "ok": False, "message": err,
                    "head": _head_oneline(root),
                    "replaced": False, "committed": committed,
                }
            fetch, rewrite = _fetch_origin(root, timeout)
            if fetch.returncode != 0:
                err = (fetch.stderr or fetch.stdout or last_err).strip()
                return {
                    "ok": False,
                    "message": "%s — origin was not replaced." % err,
                    "head": _head_oneline(root),
                    "replaced": False, "committed": committed,
                }
        if not pushed:
            return {
                "ok": False,
                "message": "%s — origin was not replaced." % last_err,
                "head": _head_oneline(root),
                "replaced": False, "committed": committed,
            }

        _refresh_version()
        head = _head_oneline(root)
        if integrated and committed:
            out_msg = (
                "Saved this machine on top of the other PC's commits (%s)."
                % head)
        elif integrated:
            out_msg = "Brought in the other PC's commits (%s)." % head
        elif committed:
            out_msg = "Saved this machine to GitHub (%s)." % head
        else:
            out_msg = "Already saved (%s)." % head
        return {
            "ok": True, "message": out_msg, "head": head,
            "replaced": False, "committed": committed,
            "integrated": integrated,
        }
    except Exception as exc:
        return _git_exc_result(exc, _head_oneline(root) if root else "")


def load_source_snapshot(root=None, timeout=90):
    """Make this checkout match origin/main."""
    root = root or source_checkout_root()
    if not root:
        return {"ok": False, "message": "Not a git checkout.", "head": ""}
    try:
        if _porcelain(root):
            return {
                "ok": False,
                "message": (
                    "Save this machine first or you will lose uncommitted "
                    "work."),
                "head": _head_oneline(root),
            }
        fetch, _rewrite = _fetch_origin(root, timeout)
        if fetch.returncode != 0:
            err = (fetch.stderr or fetch.stdout or "fetch failed").strip()
            return {"ok": False, "message": err, "head": ""}

        remote = "origin/%s" % SYNC_BRANCH
        if not _rev_parse(root, remote):
            return {"ok": False, "message": "No origin/main to load.",
                    "head": ""}
        local_ahead = _ahead_count(root, remote, "HEAD")
        if local_ahead > 0:
            return {
                "ok": False,
                "message": (
                    "This PC has %d unpushed commit%s — Save this machine "
                    "first or you will lose them." % (
                        local_ahead, "" if local_ahead == 1 else "s")),
                "head": _head_oneline(root),
            }
        co = _run_git(
            root, ["git", "checkout", "-B", SYNC_BRANCH, remote], 30)
        if co.returncode != 0:
            err = (co.stderr or co.stdout or "checkout failed").strip()
            return {"ok": False, "message": err, "head": ""}
        _refresh_version()
        head = _head_oneline(root)
        return {
            "ok": True,
            "message": (
                "Loaded latest snapshot (%s). Restart Nebula to load it."
                % head),
            "head": head,
        }
    except Exception as exc:
        return _git_exc_result(exc)


BACKUP_PREFIX = "nebula-backup/"
HOOKS_DIR = ".githooks"
CHANGE_PREFIX = re.compile(r"^(claude|cursor|hermes|codex|nebula):\s*", re.I)


def ensure_autopush_hook(root=None):
    """Point git at the repo's ``.githooks`` so every commit on main is pushed.

    The hook lives in the repo, so both PCs get it with the next update and
    this call turns it on. A hooksPath someone set to something else is left
    alone. Returns True when the hook is active.
    """
    root = root or source_checkout_root()
    if not root or not os.path.isfile(
            os.path.join(root, HOOKS_DIR, "post-commit")):
        return False
    cur = _run_git(root, ["git", "config", "--get", "core.hooksPath"], 15)
    value = (cur.stdout or "").strip()
    if value == HOOKS_DIR:
        return True
    if value:
        return False
    done = _run_git(
        root, ["git", "config", "core.hooksPath", HOOKS_DIR], 15)
    return done.returncode == 0


def change_list(root, old, new, limit=30):
    """Commits in ``old..new`` as ``[{"hash", "subject"}]``, newest first.

    The agent prefix (``claude:``) is dropped; a bare Save commit has no
    description, so it lists the files it touched instead.
    """
    if not root or not old or not new or old == new:
        return []
    proc = _run_git(root, [
        "git", "log", "--no-merges", "--format=%h%x1f%s",
        "-n", str(int(limit) + 1), "%s..%s" % (old, new)], 30)
    out = []
    for line in (proc.stdout or "").splitlines():
        if "\x1f" not in line:
            continue
        sha, subject = line.split("\x1f", 1)
        subject = CHANGE_PREFIX.sub("", subject.strip())
        if subject.lower().startswith("save ") or not subject:
            files = _run_git(root, [
                "git", "show", "--name-only", "--format=", sha], 15)
            names = [f for f in (files.stdout or "").splitlines() if f][:4]
            if names:
                subject = "%s: %s" % (subject or "save", ", ".join(names))
        if subject:
            subject = subject[0].upper() + subject[1:]
        out.append({"hash": sha, "subject": subject})
    if len(out) > limit:
        out = out[:limit] + [{"hash": "", "subject": "…and more"}]
    return out


def write_update_log(root, old, new, changes, now=None):
    """Append one update to ``logs/updates.log``: when, from, to, what."""
    try:
        folder = os.path.join(root or APP_DIR, "logs")
        os.makedirs(folder, exist_ok=True)
        stamp = now or time.strftime("%Y-%m-%d %H:%M:%S")
        lines = ["%s updated %s -> %s" % (
            stamp, (old or "?")[:7], (new or "?")[:7])]
        lines += ["  - %s" % c["subject"] for c in changes or []]
        with open(os.path.join(folder, "updates.log"), "a",
                  encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")
    except OSError:
        pass


def _tracked_changes(root):
    """Edits to tracked files. Untracked files never block an update."""
    proc = _run_git(
        root, ["git", "status", "--porcelain", "--untracked-files=no"], 15)
    return (proc.stdout or "").strip()


def _abort_stuck_git(root):
    """A rebase or merge left half-done makes every later step fail."""
    gitdir = _run_git(root, ["git", "rev-parse", "--git-dir"], 15)
    path = (gitdir.stdout or "").strip()
    if not path:
        return
    if not os.path.isabs(path):
        path = os.path.join(root, path)
    if (os.path.isdir(os.path.join(path, "rebase-merge"))
            or os.path.isdir(os.path.join(path, "rebase-apply"))):
        _run_git(root, ["git", "rebase", "--abort"], 30)
    if os.path.isfile(os.path.join(path, "MERGE_HEAD")):
        _run_git(root, ["git", "merge", "--abort"], 30)


def update_source_now(root=None, timeout=90, now=None, host=None):
    """One-click update for a source checkout: match ``origin/main``.

    Never refuses because of local work and never throws it away. Edited
    tracked files and commits GitHub doesn't have are committed onto a
    local ``nebula-backup/<host>-<stamp>`` branch first, then this checkout
    moves to exactly what the other PC pushed. Untracked files are left
    where they are. Nothing is pushed.

    Returns ``{"ok", "updated", "message", "head", "backup"}``.
    """
    root = root or source_checkout_root()
    if not root:
        return {"ok": False, "updated": False,
                "message": "Not a git checkout.", "head": "", "backup": ""}
    try:
        _abort_stuck_git(root)
        fetch, _rewrite = _fetch_origin(root, timeout)
        if fetch.returncode != 0:
            err = (fetch.stderr or fetch.stdout or "fetch failed").strip()
            return {"ok": False, "updated": False,
                    "message": "Couldn't reach GitHub: %s" % err,
                    "head": _head_oneline(root), "backup": ""}
        remote = "origin/%s" % SYNC_BRANCH
        remote_head = _rev_parse(root, remote)
        if not remote_head:
            return {"ok": False, "updated": False,
                    "message": "No origin/main on GitHub to update from.",
                    "head": _head_oneline(root), "backup": ""}
        running = _STARTED_HEAD.get(root) or _rev_parse(root, "HEAD")
        if _rev_parse(root, "HEAD") == remote_head:
            started = _STARTED_HEAD.get(root)
            if started and started != remote_head:
                changes = change_list(root, started, remote_head)
                write_update_log(root, started, remote_head, changes)
                return {"ok": True, "updated": True,
                        "message": "Updated to %s." % _head_oneline(root),
                        "head": _head_oneline(root), "backup": "",
                        "changes": changes}
            return {"ok": True, "updated": False,
                    "message": "Already on the latest (%s)." % _head_oneline(root),
                    "head": _head_oneline(root), "backup": ""}

        edits = bool(_tracked_changes(root))
        local_ahead = _ahead_count(root, remote, "HEAD")
        branch = (_run_git(
            root, ["git", "rev-parse", "--abbrev-ref", "HEAD"], 15
        ).stdout or "").strip()
        backup = ""
        if edits or local_ahead > 0 or branch != SYNC_BRANCH:
            host = host or (
                os.environ.get("COMPUTERNAME")
                or os.environ.get("HOSTNAME")
                or "machine")
            if now is None:
                stamp = time.strftime("%Y%m%d-%H%M%S")
            elif hasattr(now, "strftime"):
                stamp = now.strftime("%Y%m%d-%H%M%S")
            else:
                stamp = re.sub(r"[^0-9A-Za-z-]", "-", str(now))
            backup = "%s%s-%s" % (
                BACKUP_PREFIX, re.sub(r"[^0-9A-Za-z-]", "-", host).lower(),
                stamp)
            if edits:
                add = _run_git(root, ["git", "add", "-u"], timeout)
                if add.returncode != 0:
                    err = (add.stderr or add.stdout or "git add failed").strip()
                    return {"ok": False, "updated": False, "message": err,
                            "head": _head_oneline(root), "backup": ""}
                commit = _run_git(root, [
                    "git",
                    "-c", "user.name=Nebula",
                    "-c", "user.email=nebula@local",
                    "commit", "--no-verify", "-m",
                    "nebula: local edits kept before update (%s)" % host,
                ], timeout)
                if commit.returncode != 0:
                    err = (commit.stderr or commit.stdout
                           or "commit failed").strip()
                    return {"ok": False, "updated": False,
                            "message": "Couldn't keep local edits: %s" % err,
                            "head": _head_oneline(root), "backup": ""}
            br = _run_git(root, ["git", "branch", "-f", backup, "HEAD"], 15)
            if br.returncode != 0:
                err = (br.stderr or br.stdout or "branch failed").strip()
                return {"ok": False, "updated": False,
                        "message": "Couldn't back up local work: %s" % err,
                        "head": _head_oneline(root), "backup": ""}

        co = _run_git(
            root, ["git", "checkout", "-B", SYNC_BRANCH, remote], 60)
        if co.returncode != 0:
            err = (co.stderr or co.stdout or "checkout failed").strip()
            tip = err.splitlines()[-1] if err else "checkout failed"
            msg = "Couldn't switch to the latest: %s" % tip
            if backup:
                msg += " Local work is safe on %s." % backup
            return {"ok": False, "updated": False, "message": msg,
                    "head": _head_oneline(root), "backup": backup}
        _run_git(root, ["git", "branch", "--set-upstream-to", remote,
                        SYNC_BRANCH], 15)
        _refresh_version()
        head = _head_oneline(root)
        base = _run_git(root, ["git", "merge-base", running, remote_head], 15)
        base = (base.stdout or "").strip() or running
        changes = change_list(root, base, remote_head)
        write_update_log(root, running, remote_head, changes)
        msg = "Updated to %s." % head
        if backup:
            msg += " Your local edits are kept on %s." % backup
        return {"ok": True, "updated": True, "message": msg,
                "head": head, "backup": backup, "changes": changes}
    except Exception as exc:
        out = _git_exc_result(exc, _head_oneline(root) if root else "")
        out.update({"updated": False, "backup": ""})
        return out


def pull_source_update(root=None, timeout=90, branch=None):
    """Load origin/main. ``branch`` is ignored."""
    return load_source_snapshot(root=root, timeout=timeout)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    action = (argv[0] if argv else "load").strip().lower()
    if action in ("save", "push"):
        result = save_source_snapshot()
    elif action in ("load", "pull"):
        result = load_source_snapshot()
    elif action in ("update", "update-now"):
        result = update_source_now()
    elif action == "check":
        result = check_for_update()
        print(result.get("message") or "")
        return 0 if result.get("status") == "current" else 1
    else:
        print("usage: python -m obsauto.updater update|save|load|check")
        return 2
    print(result.get("message") or "")
    return 0 if result.get("ok") else 1


def sync_source_checkout(root=None, timeout=90, branch=None, do_push=True):
    """Two-way sync with ``origin``/``SYNC_BRANCH`` when the tree is clean.

    1. Fetch
    2. Refuse if local edits (porcelain non-empty) — never clobber WIP
    3. If both sides committed, rebase ours onto origin. A conflict aborts
       and leaves both histories intact — never a force push
    4. Fast-forward pull if still behind
    5. Push if ahead (and ``do_push``)

    Returns ``{"ok", "message", "head", "pulled", "pushed", "skipped"}``.
    """
    import subprocess

    root = root or source_checkout_root()
    empty = {
        "ok": False, "message": "Not a git checkout.", "head": "",
        "pulled": False, "pushed": False, "skipped": False,
    }
    if not root:
        return empty
    sync = (branch or SYNC_BRANCH or "main").strip() or "main"

    def run(args, t=timeout):
        from .silent_proc import resolve_git, run_kwargs
        if args and args[0] == "git":
            args = [resolve_git()] + list(args[1:])
        kwargs = {
            "cwd": root,
            "capture_output": True,
            "text": True,
            "timeout": t,
            "env": _git_env(),
        }
        kwargs.update(run_kwargs())
        return subprocess.run(args, **kwargs)

    def ssh_auth_failed(proc):
        return _ssh_auth_failed_text(proc.stderr or proc.stdout or "")

    def https_rewrite_args():
        origin = run(["git", "remote", "get-url", "origin"], t=15)
        url = (origin.stdout or "").strip()
        if not url or url.startswith("https://") or url.startswith("http://"):
            return []
        path = ""
        if url.startswith("git@"):
            _, _, rest = url.partition(":")
            path = rest
        elif url.startswith("ssh://"):
            after = url.split("://", 1)[-1]
            path = after.split("/", 1)[-1] if "/" in after else ""
        path = path.removeprefix("/").removesuffix(".git")
        if "/" not in path:
            return []
        https = "https://github.com/%s.git" % path
        return ["-c", "url.%s.insteadOf=%s" % (https, url)]

    try:
        rewrite = []
        fetch = run(["git", "fetch", "origin"])
        if fetch.returncode != 0 and ssh_auth_failed(fetch):
            rewrite = https_rewrite_args()
            if rewrite:
                fetch = run(["git"] + rewrite + ["fetch", "origin"])
        if fetch.returncode != 0:
            err = (fetch.stderr or fetch.stdout or "fetch failed").strip()
            return {
                "ok": False, "message": err, "head": "",
                "pulled": False, "pushed": False, "skipped": False,
            }

        dirty = run(["git", "status", "--porcelain"], t=15)
        if (dirty.stdout or "").strip():
            head = run(["git", "log", "-1", "--oneline"], t=15)
            # Committed work still goes up while other files are mid-edit:
            # a plain push needs no rebase, so it cannot touch the edits.
            on = (run(["git", "rev-parse", "--abbrev-ref", "HEAD"], t=15)
                  .stdout or "").strip()
            remote_ref = "origin/%s" % sync
            if do_push and on == sync and _rev_parse(root, remote_ref):
                behind_n = _ahead_count(root, "HEAD", remote_ref)
                ahead_n = _ahead_count(root, remote_ref, "HEAD")
                if ahead_n > 0 and behind_n == 0:
                    push = run(["git", "push", "origin", sync])
                    if push.returncode == 0:
                        return {
                            "ok": True,
                            "message": "Pushed %d commit%s to GitHub." % (
                                ahead_n, "" if ahead_n == 1 else "s"),
                            "head": (head.stdout or "").strip(),
                            "pulled": False, "pushed": True,
                            "skipped": False,
                        }
            return {
                "ok": False,
                "message": (
                    "Local edits present — sync skipped so nothing is "
                    "overwritten. Commit/push (or stash), then Sync again."
                ),
                "head": (head.stdout or "").strip(),
                "pulled": False,
                "pushed": False,
                "skipped": True,
            }

        current = run(["git", "rev-parse", "--abbrev-ref", "HEAD"], t=15)
        current_name = (current.stdout or "").strip() or "HEAD"
        if current_name != sync:
            co = run(["git", "checkout", sync], t=30)
            if co.returncode != 0:
                err = (co.stderr or co.stdout or "checkout failed").strip()
                return {
                    "ok": False,
                    "message": "Need branch %s: %s" % (sync, err),
                    "head": "",
                    "pulled": False,
                    "pushed": False,
                    "skipped": False,
                }

        remote_ref = "origin/%s" % sync
        counts = run([
            "git", "rev-list", "--left-right", "--count",
            "HEAD...%s" % remote_ref,
        ], t=15)
        if counts.returncode != 0:
            # No upstream yet — fall back to pull helper.
            pulled = pull_source_update(root=root, timeout=timeout, branch=sync)
            return {
                "ok": bool(pulled.get("ok")),
                "message": pulled.get("message") or "",
                "head": pulled.get("head") or "",
                "pulled": bool(pulled.get("ok")),
                "pushed": False,
                "skipped": False,
            }
        parts = (counts.stdout or "0\t0").strip().split()
        ahead = int(parts[0]) if parts else 0
        behind = int(parts[1]) if len(parts) > 1 else 0
        pulled = False
        pushed = False
        bits = []

        if ahead and behind:
            # Both PCs committed. Replay ours onto theirs. A conflict stops
            # here with both histories intact — never a force push.
            integrated = _rebase_onto_origin(root, sync, timeout)
            if not integrated.get("ok"):
                head = run(["git", "log", "-1", "--oneline"], t=15)
                return {
                    "ok": False,
                    "message": integrated.get("message") or "rebase failed",
                    "head": (head.stdout or "").strip(),
                    "pulled": False,
                    "pushed": False,
                    "skipped": False,
                }
            ahead = _ahead_count(root, remote_ref, "HEAD")
            behind = 0
            pulled = True
            bits.append(
                integrated.get("message")
                or ("Combined this PC's commits onto origin/%s." % sync))

        if behind:
            pull = pull_source_update(root=root, timeout=timeout, branch=sync)
            if not pull.get("ok"):
                return {
                    "ok": False,
                    "message": pull.get("message") or "pull failed",
                    "head": pull.get("head") or "",
                    "pulled": False,
                    "pushed": False,
                    "skipped": False,
                }
            pulled = True
            bits.append(pull.get("message") or "pulled")

        if ahead and do_push:
            push_cmd = ["git"] + rewrite + ["push", "origin", sync]
            push = run(push_cmd)
            # HTTPS rewrite helps fetch on public repos; push usually needs
            # real credentials — try once without rewrite if rewrite failed.
            if push.returncode != 0 and rewrite:
                push = run(["git", "push", "origin", sync])
            if push.returncode != 0:
                err = (push.stderr or push.stdout or "push failed").strip()
                head = run(["git", "log", "-1", "--oneline"], t=15)
                head_line = (head.stdout or "").strip()
                tip = err.splitlines()[-1] if err else "auth"
                if pulled:
                    msg = (
                        "%s Push failed (%s). Fix git auth, then Sync again."
                        % (bits[0] if bits else "Pulled.", tip)
                    )
                else:
                    msg = "Push failed: %s" % tip
                return {
                    "ok": False,
                    "message": msg,
                    "head": head_line,
                    "pulled": pulled,
                    "pushed": False,
                    "skipped": False,
                }
            pushed = True
            bits.append("Pushed %d commit%s to origin/%s." % (
                ahead, "" if ahead == 1 else "s", sync))

        head = run(["git", "log", "-1", "--oneline"], t=15)
        head_line = (head.stdout or "").strip()
        if not bits:
            msg = "Already in sync with origin/%s (%s)." % (
                sync, head_line or sync)
        else:
            msg = " ".join(bits)
            if pulled and "Restart" not in msg:
                msg += " Restart Nebula to load pulled code."
        try:
            from . import version as version_mod
            version_mod.git_describe(force=True)
        except Exception:
            pass
        return {
            "ok": True,
            "message": msg,
            "head": head_line,
            "pulled": pulled,
            "pushed": pushed,
            "skipped": False,
        }
    except FileNotFoundError:
        return {
            "ok": False, "message": "git is not on PATH.", "head": "",
            "pulled": False, "pushed": False, "skipped": False,
        }
    except subprocess.TimeoutExpired:
        return {
            "ok": False, "message": "git timed out.", "head": "",
            "pulled": False, "pushed": False, "skipped": False,
        }
    except Exception as exc:
        return {
            "ok": False, "message": str(exc), "head": "",
            "pulled": False, "pushed": False, "skipped": False,
        }


def relaunch_source(root=None, pid=None):
    """Relaunch this source checkout after the current process exits.

    Companion to ``load_source_snapshot`` for source installs: Settings can
    pull new code, but a Python process never re-imports itself, so "Load
    latest" needs a clean restart before the new code runs.

    Starts ``pythonw spike/app.py --source-update``. That process draws the
    update window, waits until ``pid`` has actually exited, then either asks
    the copy that already holds the mutex to show itself or starts
    ``pythonw spike/app.py --show``. A silent helper in %TEMP% is what made
    Restart now look like nothing had happened.
    """
    import subprocess

    from .update_apply import SOURCE_FLAG, pythonw_for

    if is_frozen():
        return {"ok": False,
                "message": "Packaged builds use Install & relaunch."}
    root = root or source_checkout_root()
    if not root:
        return {"ok": False, "message": "Not a git checkout."}
    entry = os.path.join(root, "spike", "app.py")
    if not os.path.isfile(entry):
        return {"ok": False, "message": "spike/app.py missing."}

    pyw = pythonw_for()
    pid = int(pid or os.getpid())
    flags = 0
    if hasattr(subprocess, "DETACHED_PROCESS"):
        flags |= subprocess.DETACHED_PROCESS
    if hasattr(subprocess, "CREATE_NEW_PROCESS_GROUP"):
        flags |= subprocess.CREATE_NEW_PROCESS_GROUP
    if hasattr(subprocess, "CREATE_NO_WINDOW"):
        flags |= subprocess.CREATE_NO_WINDOW
    subprocess.Popen(
        [pyw, entry, SOURCE_FLAG, "--pid", str(pid)],
        cwd=root,
        close_fds=True,
        creationflags=flags,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return {"ok": True, "message": "Restarting with the latest source."}


def install_and_relaunch(update_path, target_path=None, pid=None,
                          size=None, sha256=None):
    """Show the update window, then replace this exe once it has quit.

    Copies the running image to ``_nebula_updater.exe`` and starts that with
    ``--apply-update``. The copy is what draws the window: a packaged
    ``Nebula.exe`` is not a Python interpreter, so handing it a ``.py`` helper
    never ran. The caller still has to quit so the file lock drops.

    A onefile build is two processes. ``os.getpid()`` is the inner one; the
    bootloader keeps the exe mapped after it. Both pids are passed so the
    swap waits for the lock to drop.
    """
    import shutil
    import subprocess

    from .update_apply import APPLY_FLAG, UPDATER_NAME

    if not is_frozen():
        raise RuntimeError("install_and_relaunch is for packaged builds only")
    update_path = os.path.abspath(update_path)
    if not os.path.isfile(update_path):
        raise RuntimeError("Update file missing: %s" % update_path)
    target_path = os.path.abspath(target_path or sys.executable)
    pid = int(pid or os.getpid())
    pids = [pid] if pid > 0 else []
    parent = _same_image_parent(target_path)
    if parent and parent not in pids:
        pids.append(parent)
    work = os.path.dirname(target_path)
    updater = os.path.join(work, UPDATER_NAME)
    try:
        os.remove(updater)
    except OSError:
        pass
    shutil.copyfile(sys.executable, updater)

    flags = 0
    if hasattr(subprocess, "DETACHED_PROCESS"):
        flags |= subprocess.DETACHED_PROCESS
    if hasattr(subprocess, "CREATE_NEW_PROCESS_GROUP"):
        flags |= subprocess.CREATE_NEW_PROCESS_GROUP
    # A onefile child inherits the parent's unpack directory. Resetting it
    # makes this copy extract on its own, so it survives the parent quitting.
    env = os.environ.copy()
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    cmd = [updater, APPLY_FLAG, "--target", target_path, "--source", update_path,
           "--pid", ",".join(str(item) for item in pids)]
    if size:
        cmd.extend(["--size", str(int(size))])
    if sha256:
        cmd.extend(["--sha256", str(sha256)])
    subprocess.Popen(
        cmd,
        cwd=work,
        close_fds=True,
        creationflags=flags,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return updater


def _same_image_parent(image_path):
    """The onefile bootloader pid, when it is a parent running this same exe.

    ``os.getppid()`` on its own is often Explorer or a terminal. Waiting for
    that pid would sit for a minute and then refuse to install.
    """
    try:
        parent = int(os.getppid())
    except (OSError, ValueError):
        return 0
    if parent <= 0 or parent == os.getpid():
        return 0
    try:
        import psutil
        parent_exe = os.path.abspath(psutil.Process(parent).exe())
    except Exception:
        return 0
    if parent_exe.lower() == os.path.abspath(image_path).lower():
        return parent
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
