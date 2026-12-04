"""Offload finished recordings from the local drive to the NAS.

Governed by one rule above all others (see the vault's "OBS footage is sacred"):
**never remove a local file until a byte-verified copy exists on the NAS.** So
every transfer is copy -> checksum both ends -> only then delete the source.
If anything is off - NAS unreachable, hash mismatch, short write - the local
file stays exactly where it is and the item is retried later.

Mechanics:
- Runs on a single background worker; recording finishes just drop a path on the
  queue and return, so nothing here ever touches the OBS/monitor timing.
- The queue is **persisted** to APP_DIR/offload_queue.json, so a clip waiting on
  an offline NAS survives an app restart and isn't silently forgotten.
- A daily (configurable) scan of ``recording_root`` enqueues anything not yet
  on the NAS once the path is reachable — plus an explicit Sync now.
- Copies to a `.part` sidecar and renames on success, so a half-copied file is
  never mistaken for a complete one.
- Verifies with SHA-256 over the whole file (source hash computed during the
  copy's single read pass; destination read back and hashed). Slower than a size
  check, but this is idle-time background work and the data is irreplaceable.

Config keys (absent/blank root = feature off, a pure no-op):
  nas_offload_root             destination base dir
  nas_offload_mode             "move" or "copy"
  nas_offload_interval_hours   auto backlog scan cadence (0 = manual only)
  nas_offload_use_teracopy     prefer TeraCopy when installed (default True)
  nas_offload_ssh_host         optional SSH host for dest SHA (BatchMode)
  nas_offload_unix_root        Linux path mirroring nas_offload_root
  teracopy_path                optional absolute TeraCopy.exe
"""
from __future__ import annotations

import hashlib
import os
import shlex
import shutil
import subprocess
import threading
import time

from . import tailscale as ts
from . import teracopy as tc
from .atomic_json import read_json, write_json_atomic
from .fsprobe import forget as _fsprobe_forget
from .fsprobe import isdir_within
from .silent_proc import run_kwargs

_CHUNK = 4 * 1024 * 1024  # 4 MiB
_RETRY_BACKOFF = 10       # seconds to wait before retrying a failed item
_IDLE_PROBE_S = 10.0
_FRESH_CLIP_S = 60.0      # skip files still being written (mtime too new)
_VIDEO_EXTS = (".mkv", ".mp4", ".mov", ".flv", ".ts", ".m4v")
_DEFAULT_INTERVAL_H = 24
_SSH_HASH_TIMEOUT = 600   # large clips hashed on-NAS; generous wall clock
_MAX_DEST_ALIASES = 50    # "name (2).mkv" ... before giving up on a folder
_PATH_PROBE_TTL = 30.0    # how long a LAN/remote choice sticks


def _month_for(path):
    """``YYYY-MM`` from the source file's mtime, or "" when unknown.

    The source's own month, never "now": a backlog scan of June clips must
    file them under June even when it runs in August, and the same clip must
    compute the same destination every day or dedup would re-queue it.
    """
    try:
        return time.strftime("%Y-%m", time.localtime(os.path.getmtime(path)))
    except OSError:
        return ""


def _sanitize(name):
    """Match ``monitor.sanitize_folder_name`` so NAS folders mirror local ones."""
    from .monitor import sanitize_folder_name
    return sanitize_folder_name(name or "") or "Unknown"


def _game_folder_for(path, game, recording_root=""):
    """NAS subfolder = the local game folder name under ``recording_root``.

    That is the ground truth (``D:/OBS/Zenless Zone Zero/clip.mkv`` →
    ``Zenless Zone Zero``). Falling back to sanitising the display name only
    when the path is not under the recording root.
    """
    root = (recording_root or "").strip()
    if root and path:
        try:
            path_abs = os.path.abspath(path)
            root_abs = os.path.abspath(root)
            prefix = root_abs.rstrip("\\/") + os.sep
            if path_abs.lower().startswith(prefix.lower()):
                rel = path_abs[len(prefix):]
                folder = rel.split(os.sep, 1)[0].strip()
                if folder and folder not in (".", ".."):
                    return folder
        except (OSError, ValueError):
            pass
    return _sanitize(game or "Unknown")


def _ago(seconds):
    """Short human age for Settings — never invents a time that did not happen."""
    if seconds is None or seconds < 0:
        return ""
    seconds = int(seconds)
    if seconds < 60:
        return "just now"
    if seconds < 3600:
        m = seconds // 60
        return "%dm ago" % m
    if seconds < 86400:
        h = seconds // 3600
        return "%dh ago" % h
    d = seconds // 86400
    return "%dd ago" % d

class Offloader:
    def __init__(self, config, on_log=None):
        self._config = config
        self._log = on_log or (lambda msg: None)
        from .paths import APP_DIR
        self._queue_file = os.path.join(APP_DIR, "offload_queue.json")
        self._state_file = os.path.join(APP_DIR, "offload_state.json")
        self._queue = []            # list of {"path":..., "game":...}
        # False until a read of the queue file succeeds. Saves are refused
        # until then, so a lock at startup cannot be written back as [].
        self._queue_loaded = False
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._stop = False
        self._worker = None
        self._on_state = None       # optional callback(pending, reachability=None)
        self._last_unreachable_log = 0.0
        self._unreachable_logged = False  # one Activity line until NAS returns
        self._last_root_up = None   # None unknown; True/False last seen isdir
        self._reachability = None   # last diagnose() code, for the Settings line
        self._last_scan_at = 0.0
        self._last_success_at = 0.0
        self._last_message = ""
        self._scan_busy = False
        self._path_choice = ("", "", 0.0)  # (norm_root, reason, monotonic)
        self._load_state()

    # ---- config (re-read each item so a live config edit is picked up) ----
    @staticmethod
    def _normalize_root(raw):
        raw = (raw or "").strip()
        if not raw:
            return ""
        # Windows quirk: os.path.join("Z:", "Game") → "Z:Game" (cwd-relative on
        # that drive), not "Z:\Game". A bare drive letter must carry a slash.
        if len(raw) == 2 and raw[1] == ":":
            raw = raw + os.sep
        return os.path.normpath(raw)

    @property
    def root(self):
        return self._resolve_root()

    def cached_root(self):
        """Last chosen destination without probing SMB. Empty if never resolved."""
        root, _, _ = self._path_choice
        if root:
            return root
        if not self._auto_lan_enabled():
            return self._normalize_root(self._config.get("nas_offload_root"))
        return ""

    def _auto_lan_enabled(self):
        return bool(self._config.get("nas_offload_auto_lan"))

    def _resolve_root(self):
        """Active offload destination — manual root, or LAN/remote auto pick."""
        manual = self._normalize_root(self._config.get("nas_offload_root"))
        lan = self._normalize_root(self._config.get("nas_offload_root_lan"))
        remote = self._normalize_root(self._config.get("nas_offload_root_remote"))
        if not self._auto_lan_enabled() or not lan or not remote:
            return manual

        now = time.monotonic()
        cached_root, cached_reason, cached_at = self._path_choice
        if cached_root and (now - cached_at) < _PATH_PROBE_TTL:
            return cached_root

        # Public CurAddr ⇒ another site (don't trust a shared home subnet).
        # Never fall through to the LAN UNC in that case.
        cur = ts.peer_cur_addr("nas")
        away = bool(cur) and not ts._endpoint_looks_lan(cur)

        if ts.home_lan_preferred(lan):
            chosen, reason = lan, "lan"
        else:
            chosen, reason = remote, "remote"

        # Preferred side may not be mounted (SMB creds are per-host). Timed
        # probes — unbounded isdir on a dead Z: or Tailscale UNC blocks 20–60s.
        if chosen and not isdir_within(chosen):
            manual_ok = manual if (manual and isdir_within(manual)) else ""
            if away:
                # CurAddr said another site, but a dead Tailscale UNC must
                # not skip a LAN share that actually answers. isdir is the
                # proof; a miss costs one bounded probe.
                if remote and isdir_within(remote):
                    chosen, reason = remote, "remote"
                elif lan and isdir_within(lan):
                    chosen, reason = lan, "lan_fallback"
                elif manual_ok:
                    chosen, reason = manual_ok, "manual_fallback"
            elif reason == "remote":
                if lan and isdir_within(lan):
                    chosen, reason = lan, "lan_fallback"
                elif manual_ok:
                    chosen, reason = manual_ok, "manual_fallback"
            else:
                if remote and isdir_within(remote):
                    chosen, reason = remote, "remote_fallback"
                elif manual_ok:
                    chosen, reason = manual_ok, "manual_fallback"

        if not chosen:
            chosen, reason = manual, "manual"

        prev_root, prev_reason, _ = self._path_choice
        self._path_choice = (chosen, reason, now)
        if chosen and (chosen != prev_root or reason != prev_reason):
            self._log("[Offload] Path %s → %s" % (reason, chosen))
        return chosen

    def path_mode(self):
        """``lan`` / ``remote`` / ``manual`` / ``off`` — for Settings status."""
        if not self._auto_lan_enabled():
            return "manual" if self._normalize_root(
                self._config.get("nas_offload_root")) else "off"
        # Force a resolve so the cache matches what root would return.
        self._resolve_root()
        return self._path_choice[1] or "remote"

    @property
    def mode(self):
        return (self._config.get("nas_offload_mode") or "copy").strip().lower()

    @property
    def enabled(self):
        return bool(self.root)

    @property
    def interval_hours(self):
        try:
            return max(0, int(self._config.get("nas_offload_interval_hours")
                              if self._config.get("nas_offload_interval_hours")
                              is not None else _DEFAULT_INTERVAL_H))
        except (TypeError, ValueError):
            return _DEFAULT_INTERVAL_H

    @property
    def recording_root(self):
        return (self._config.get("recording_root") or "").strip()

    def _use_teracopy(self):
        flag = self._config.get("nas_offload_use_teracopy")
        if flag is None:
            flag = True
        if not flag:
            return False
        return tc.available(self._config.get("teracopy_path") or "")

    def _ssh_host(self):
        return (self._config.get("nas_offload_ssh_host") or "").strip()

    def _unix_root(self):
        return (self._config.get("nas_offload_unix_root") or "").strip().rstrip("/")

    def start(self, on_state=None):
        self._on_state = on_state
        self._load_queue()
        if self._worker is None:
            self._worker = threading.Thread(target=self._run, daemon=True)
            self._worker.start()
        if self._queue:
            self._log(f"[Offload] {len(self._queue)} clip(s) queued for the NAS.")
            self._wake.set()
        elif self.enabled:
            # Kick an overdue backlog scan once NAS is up (or on first run).
            self._wake.set()

    def stop(self):
        self._stop = True
        self._wake.set()

    def refresh(self):
        """Called after the offload settings are edited. `root`/`mode` are
        properties over the live config dict, so the new values are already in
        effect - what this adds is waking the worker, so a queue that had backed
        off against an unset/unreachable root retries immediately instead of
        sitting out the rest of its backoff."""
        self._path_choice = ("", "", 0.0)
        self._wake.set()
        self._notify()

    # ---- public: enqueue a finished clip ----
    def queue(self, path, game):
        if not self.enabled or not path:
            return
        if not self._queue_loaded:
            self._load_queue()
        if not self._queue_loaded:
            self._log("[Offload] Not queueing %s — the queue file couldn't "
                      "be read, so it was left as it is."
                      % os.path.basename(path))
            return
        # Persist the local game-folder name so NAS layout matches disk.
        folder = _game_folder_for(path, game, self.recording_root)
        with self._lock:
            if any(item["path"] == path for item in self._queue):
                return
            self._queue.append({"path": path, "game": folder})
            self._save_queue()
        self._log(f"[Offload] Queued {os.path.basename(path)} → {folder}/")
        self._notify()
        self._wake.set()

    def pending_paths(self):
        """Clips still waiting on a verified NAS copy.

        A clip in here has NOT been byte-verified at the far end yet, so the
        Clips pane refuses to delete it - that is the copy-verify-then-delete
        rule applied to a manual delete, not just to this worker's move mode.
        """
        with self._lock:
            return {item["path"] for item in self._queue}

    def reachability(self, probe=True):
        """Last diagnose() code, or a fresh one if we have never probed.

        ``probe=False`` is the UI-thread path: return the cache or None, never
        ``isdir()`` / ``tailscale diagnose``. A cache miss used to call
        ``ts.diagnose`` here, which hangs 20–60s on a dead mapped drive and
        freezes the v4 snapshot (checking… / reading sessions.jsonl…).
        The worker refreshes the cache on each unreachable attempt.
        """
        with self._lock:
            cached = self._reachability
        if cached is not None:
            return cached
        if not self.enabled:
            return "off"
        if not probe:
            return None
        return ts.diagnose(self.root)

    def _configured(self):
        """A destination is set. Does not touch the network."""
        if self._normalize_root(self._config.get("nas_offload_root")):
            return True
        if not self._auto_lan_enabled():
            return False
        return bool(
            self._normalize_root(self._config.get("nas_offload_root_lan"))
            or self._normalize_root(self._config.get("nas_offload_root_remote")))

    def status_snapshot(self):
        """Honest fields for Settings → Offload. No fabricated counters.

        Cache only. Probing SMB or the Tailscale CLI here used to stall the
        snapshot, so the Remote page and this footer never painted a status.
        The worker refreshes the cache.
        """
        with self._lock:
            pending = len(self._queue)
            reach = self._reachability
            last_scan = self._last_scan_at
            last_ok = self._last_success_at
            message = self._last_message
            busy = self._scan_busy
            chosen, reason, _at = self._path_choice
        configured = self._configured()
        root = chosen or self.cached_root() or self._normalize_root(
            self._config.get("nas_offload_root"))
        peer = ts.peer_for_path(root) if configured else None
        peer_online = None
        if peer:
            try:
                peer_online = ts.peer_online(peer)
            except Exception:
                peer_online = None
        interval = self.interval_hours
        now = time.time()
        next_in = None
        if configured and interval > 0 and last_scan > 0:
            next_in = max(0, int(last_scan + interval * 3600 - now))
        elif configured and interval > 0 and last_scan <= 0:
            next_in = 0
        if not configured:
            reach_out = "off"
            reach_label = ""
        elif not reach:
            reach_out = ""
            reach_label = "Checking connection"
        else:
            reach_out = reach
            reach_label = ts.diagnose_label(reach)
        if self._auto_lan_enabled() and configured:
            path_mode = reason or "resolving"
        elif configured:
            path_mode = "manual"
        else:
            path_mode = "off"
        return {
            "enabled": configured,
            "pending": pending,
            "reachability": reach_out,
            "reach_label": reach_label,
            "peer": peer or "",
            "peer_online": peer_online,
            "mode": self.mode if configured else "",
            "root": root,
            "interval_hours": interval,
            "last_scan_at": last_scan or None,
            "last_success_at": last_ok or None,
            "last_scan_ago": _ago(now - last_scan) if last_scan else "",
            "last_success_ago": _ago(now - last_ok) if last_ok else "",
            "next_scan_in_s": next_in,
            "message": message,
            "busy": busy,
            "can_sync": configured,
            "transfer": "TeraCopy" if self._use_teracopy() else "built-in",
            "path_mode": path_mode,
            "auto_lan": self._auto_lan_enabled(),
        }

    def sync_now(self, recording_root=None):
        """Scan local recordings and enqueue anything not yet on the NAS.

        Safe to call from a worker or API thread. Returns a result dict the
        Settings footer can show verbatim — never invents a success.
        """
        if not self.enabled:
            return {"ok": False, "message": "Set a NAS root first.",
                    "queued": 0, "found": 0, "already": 0, "skipped": 0}
        if self._scan_busy:
            return {"ok": False, "message": "A sync is already running.",
                    "queued": 0, "found": 0, "already": 0, "skipped": 0}

        root = self.root
        up = os.path.isdir(root)
        code = ts.diagnose(root)
        self._set_reachability(code)
        if not up:
            clause = ts.diagnose_label(code)
            msg = "NAS unreachable — nothing queued."
            if clause:
                msg = "%s (%s)" % (msg, clause)
            self._last_message = msg
            self._notify()
            return {"ok": False, "message": msg, "reachability": code,
                    "queued": 0, "found": 0, "already": 0, "skipped": 0}

        recording_root = (recording_root or self.recording_root or "").strip()
        if not recording_root or not os.path.isdir(recording_root):
            msg = "Recording folder missing — nothing to scan."
            self._last_message = msg
            self._notify()
            return {"ok": False, "message": msg,
                    "queued": 0, "found": 0, "already": 0, "skipped": 0}

        result = self.enqueue_missing(recording_root)
        self._mark_scan()
        queued = result["queued"]
        if queued:
            msg = "Queued %d clip%s for the NAS." % (
                queued, "" if queued == 1 else "s")
        elif result["already"]:
            msg = "Already up to date (%d on NAS)." % result["already"]
        elif result["found"] == 0:
            msg = "No recordings found to offload."
        else:
            msg = "Nothing new to offload."
        if result["skipped"]:
            msg = "%s · %d skipped (too new)." % (msg.rstrip("."), result["skipped"])
        self._last_message = msg
        self._log("[Offload] Sync now: %s" % msg)
        self._notify()
        self._wake.set()
        return {"ok": True, "message": msg, "reachability": code, **result}

    def enqueue_missing(self, recording_root):
        """Walk ``recording_root/<game>/*`` and queue clips not yet on the NAS.

        Size match at the destination counts as already synced for the scan
        (the worker still SHA-verifies anything it actually copies). Fresh
        mtimes are skipped so an in-progress recording is never half-copied.
        """
        self._scan_busy = True
        try:
            found = already = skipped = queued = 0
            pending = self.pending_paths()
            for path, game in self.iter_local_clips(recording_root):
                found += 1
                try:
                    age = time.time() - os.path.getmtime(path)
                except OSError:
                    skipped += 1
                    continue
                if age < _FRESH_CLIP_S:
                    skipped += 1
                    continue
                if path in pending:
                    already += 1
                    continue
                if self._dest_present(path, game):
                    already += 1
                    continue
                before = self.pending_count()
                self.queue(path, game)
                if self.pending_count() > before:
                    queued += 1
                else:
                    already += 1
            return {"found": found, "queued": queued,
                    "already": already, "skipped": skipped}
        finally:
            self._scan_busy = False

    def iter_local_clips(self, recording_root):
        """Yield ``(path, game)`` for video files under the recording root.

        Ordered by game folder then filename so Sync now drains in folder order.
        """
        root = (recording_root or "").strip()
        if not root or not os.path.isdir(root):
            return
        try:
            games = sorted(
                (g for g in os.listdir(root)
                 if os.path.isdir(os.path.join(root, g))),
                key=lambda s: s.lower())
        except OSError:
            return
        for game in games:
            folder = os.path.join(root, game)
            try:
                names = sorted(
                    (n for n in os.listdir(folder)
                     if n.lower().endswith(_VIDEO_EXTS)
                     and os.path.isfile(os.path.join(folder, n))),
                    key=lambda s: s.lower())
            except OSError:
                continue
            for name in names:
                yield os.path.join(folder, name), game

    def _dest_dir_for(self, path, game):
        """(NAS destination directory, game folder label) for a source clip.

        Single source of truth for the NAS layout - _dest_present must agree
        with what _process creates, or the scan would re-queue synced clips.
        With ``nas_offload_date_folders`` on, a YYYY-MM tier (from the
        source's mtime) sits between the game folder and the file.
        """
        game_folder = _game_folder_for(path, game, self.recording_root)
        parts = [self.root, game_folder]
        if self._config.get("nas_offload_date_folders"):
            month = _month_for(path)
            if month:
                parts.append(month)
        return os.path.join(*parts), game_folder

    def _dest_candidates(self, src, dest_dir):
        """The names ``src`` may sit under in ``dest_dir``, in the order the
        worker tries them: ``clip.mkv``, ``clip (2).mkv``, ``clip (3).mkv``...

        Aliases exist because two different recordings can share a basename
        (a recovered clip, a manual rename, OBS restarted within the same
        second). The worker never overwrites a same-named file whose bytes
        differ - see ``_pick_dest`` - so the scan has to look at the same
        alias list or it would re-queue every clip that landed under one.
        """
        base, ext = os.path.splitext(os.path.basename(src))
        for n in range(1, _MAX_DEST_ALIASES + 1):
            name = base + ext if n == 1 else "%s (%d)%s" % (base, n, ext)
            yield os.path.join(dest_dir, name)

    def _pick_dest(self, src, dest_dir):
        """Where ``src`` lands in ``dest_dir`` - never on top of other footage.

        Returns ``(dest, present)``. ``present`` is True when a byte-identical
        copy already sits at ``dest`` (nothing to copy, just finalise). A
        same-named file with *different* content is somebody else's
        recording, so the walk moves on to the next alias instead of
        replacing it. ``(None, False)`` when every alias is taken by a
        divergent file; the caller keeps the local copy and says so.
        """
        for dest in self._dest_candidates(src, dest_dir):
            if not os.path.exists(dest):
                return dest, False
            if self._same_file(src, dest):
                return dest, True
        return None, False

    def _dest_present(self, path, game):
        """True when a same-sized file already sits at a NAS destination alias.

        Size-only on purpose: this is the periodic scan deciding what to
        queue, not the worker deciding what to delete. The walk stops at the
        first alias that does not exist, because the worker fills them in
        order - a gap means nothing beyond it is ours.
        """
        dest_dir, _ = self._dest_dir_for(path, game)
        try:
            size = os.path.getsize(path)
        except OSError:
            return False
        for dest in self._dest_candidates(path, dest_dir):
            try:
                if not os.path.isfile(dest):
                    return False
                if os.path.getsize(dest) == size:
                    return True
            except OSError:
                return False
        return False

    # ---- persistence ----
    # The queue is the gate behind manual delete (pending_paths): a clip in
    # it has no verified second copy yet. So this file must never come back
    # empty because a save was interrupted - write-then-rename, and a corrupt
    # file is quarantined and logged rather than read as "nothing pending".
    def _load_queue(self):
        try:
            items = read_json(self._queue_file, [], log=self._log,
                              label="offload queue")
        except OSError:
            # Locked or unreadable. Leave both memory and disk alone.
            # _save_queue refuses to write until a later read succeeds.
            self._queue_loaded = False
            return
        if not isinstance(items, list):
            items = []
        try:
            with self._lock:
                # Drop entries whose source has since vanished (already handled).
                self._queue = [
                    i for i in items
                    if isinstance(i, dict) and i.get("path")
                    and os.path.exists(i["path"])]
                self._queue_loaded = True
                self._save_queue()
        except OSError:
            self._queue_loaded = False

    def _save_queue(self):
        if not self._queue_loaded:
            self._log("[Offload] Not saving the queue — the existing file "
                      "couldn't be read.")
            return
        try:
            write_json_atomic(self._queue_file, self._queue)
        except OSError as exc:
            self._log(f"[Offload] Couldn't save queue: {exc}")

    def _load_state(self):
        try:
            data = read_json(self._state_file, {}, log=self._log,
                             label="offload state")
        except OSError:
            return
        if not isinstance(data, dict):
            return
        try:
            self._last_scan_at = float(data.get("last_scan_at") or 0)
            self._last_success_at = float(data.get("last_success_at") or 0)
            self._last_message = str(data.get("last_message") or "")
        except (ValueError, TypeError):
            pass

    def _save_state(self):
        try:
            write_json_atomic(self._state_file, {
                "last_scan_at": self._last_scan_at,
                "last_success_at": self._last_success_at,
                "last_message": self._last_message,
            })
        except OSError:
            pass

    def _mark_scan(self):
        self._last_scan_at = time.time()
        self._save_state()

    def _mark_success(self):
        self._last_success_at = time.time()
        self._save_state()

    def _notify(self):
        if self._on_state:
            with self._lock:
                pending = len(self._queue)
                reach = self._reachability
            try:
                # Prefer the two-arg form; older callers that only take pending
                # still work via TypeError fallback.
                self._on_state(pending, reach)
            except TypeError:
                try:
                    self._on_state(pending)
                except Exception:
                    pass
            except Exception:
                pass

    def _set_reachability(self, code):
        with self._lock:
            changed = self._reachability != code
            self._reachability = code
        return changed

    def _note_root_state(self, up):
        """Track isdir flips so a Tailscale/NAS return wakes the backoff."""
        prev = self._last_root_up
        self._last_root_up = up
        if up:
            self._unreachable_logged = False
        return prev is False and up is True

    def _root_is_up(self):
        """Ground-truth root check for the worker loop, on the worker thread
        where a slow redirector is allowed to hold us.

        A bare isdir here is also the memo-buster: fsprobe's negative TTL
        exists to bound stuck threads elsewhere (UI snapshot), but once we
        KNOW the path is back, that 'still dead' verdict must not keep the
        retry loop blind - an outage shorter than the TTL otherwise leaves
        us unable to see recovery at all."""
        root = self.root
        if not root:
            return False
        # Drop the negative memo, then probe with a bound. A bare isdir on a
        # dead UNC holds this worker for the whole redirector timeout, so the
        # UI never hears that the share came back.
        _fsprobe_forget(root)
        return isdir_within(root, timeout=4.0)

    def _auto_scan_due(self):
        hours = self.interval_hours
        if hours <= 0:
            return False
        if self._last_scan_at <= 0:
            return True
        return (time.time() - self._last_scan_at) >= hours * 3600

    def _maybe_auto_scan(self, reason="schedule"):
        """When the NAS path is up and the cadence is due, enqueue the backlog."""
        if not self.enabled or self._scan_busy or not self._auto_scan_due():
            return
        if not os.path.isdir(self.root):
            return
        recording_root = self.recording_root
        if not recording_root or not os.path.isdir(recording_root):
            self._mark_scan()  # don't hammer every idle tick when misconfigured
            return
        self._log("[Offload] Auto sync (%s)…" % reason)
        result = self.enqueue_missing(recording_root)
        self._mark_scan()
        if result["queued"]:
            self._last_message = "Auto: queued %d clip%s." % (
                result["queued"], "" if result["queued"] == 1 else "s")
            self._log("[Offload] %s" % self._last_message)
        else:
            self._last_message = "Auto: nothing new to offload."
        self._save_state()
        self._notify()

    # ---- worker ----
    def _run(self):
        deferred = set()  # Paths already attempted in this retry round.
        while not self._stop:
            item = None
            with self._lock:
                if self._queue:
                    item = self._queue[0]
            if item is None:
                # Idle with an empty queue: still watch for a root coming back
                # so Settings can flip from unreachable -> up without an enqueue,
                # and run the daily backlog scan when Tailscale/NAS is online.
                if self.enabled:
                    up = self._root_is_up()
                    code = ts.diagnose(self.root) if self.root else "off"
                    recovered = self._note_root_state(up)
                    if self._set_reachability(code) or recovered:
                        self._notify()
                    if up:
                        self._maybe_auto_scan(
                            reason="nas-back" if recovered else "schedule")
                    self._wake.wait(timeout=_IDLE_PROBE_S)
                else:
                    self._wake.wait()
                self._wake.clear()
                continue
            retry_round_done = item["path"] in deferred
            ok = not retry_round_done and self._process(item)
            if ok:
                with self._lock:
                    if self._queue and self._queue[0] is item:
                        self._queue.pop(0)
                    self._save_queue()
                self._mark_success()
                self._notify()
            else:
                if not retry_round_done and self._last_root_up and self._root_is_up():
                    # The share still answers: defer this clip, not its peers.
                    with self._lock:
                        self._queue.append(self._queue.pop(0))
                        self._save_queue()
                    deferred.add(item["path"])
                    continue
                deferred.clear()
                # Back off for an unreachable share or an exhausted round;
                # the NAS is probably offline or full. Interruptible, so a fresh
                # enqueue (or stop) wakes us immediately rather than waiting out
                # the whole backoff - and short enough that a NAS coming back is
                # picked up promptly. While waiting, re-check reachability so a
                # Tailscale reconnect short-circuits the sleep.
                deadline = time.monotonic() + _RETRY_BACKOFF
                while not self._stop and time.monotonic() < deadline:
                    if self._wake.wait(timeout=1.0):
                        self._wake.clear()
                        break
                    if self.enabled and self._root_is_up():
                        # Path returned - retry now rather than finishing
                        # backoff. _root_is_up also drops fsprobe's negative
                        # memo, so a blip shorter than the TTL can't leave us
                        # blind to the recovery.
                        code = ts.diagnose(self.root)
                        self._set_reachability(code)
                        recovered = self._note_root_state(True)
                        self._notify()
                        if recovered:
                            self._maybe_auto_scan(reason="nas-back")
                        if recovered or not retry_round_done:
                            break

    def _log_unreachable(self, code):
        """One Activity line while the share is down; again only after recovery."""
        if self._unreachable_logged:
            return
        self._unreachable_logged = True
        self._last_unreachable_log = time.monotonic()
        clause = ts.diagnose_label(code)
        extra = f" ({clause})" if clause else ""
        self._log(f"[Offload] NAS unreachable at {self.root}{extra} - "
                  f"keeping local, will retry.")

    def _process(self, item):
        src = item["path"]
        if not os.path.exists(src):
            self._log(f"[Offload] Source gone, skipping: {src}")
            return True  # nothing to do; drop it
        root = self.root
        up = bool(root) and isdir_within(root)
        code = ts.diagnose(root) if root else "off"
        changed = self._set_reachability(code)
        recovered = self._note_root_state(up)
        if changed or recovered:
            self._notify()
        if not up:
            # NAS not mounted/reachable right now - keep the file, retry later.
            self._log_unreachable(code)
            return False
        dest_dir, game_folder = self._dest_dir_for(src, item.get("game"))
        try:
            os.makedirs(dest_dir, exist_ok=True)
        except OSError as exc:
            self._log(f"[Offload] Can't create {dest_dir}: {exc}")
            return False

        # A same-named file that is NOT this clip is footage we must not
        # replace - the old `os.replace(part, dest)` would have destroyed it
        # and then, in move mode, deleted the local original too. Pick a
        # free alias instead; a byte-identical copy from a previous run is
        # simply finalised.
        dest, present = self._pick_dest(src, dest_dir)
        if dest is None:
            self._log(f"[Offload] {os.path.basename(src)}: every name in "
                      f"{dest_dir} is taken by a different file - kept local, "
                      "will retry.")
            return False
        if present:
            self._log(f"[Offload] Already on NAS, verified: {os.path.basename(src)}")
            return self._finalize(src, dest, game=game_folder,
                                  sha256=self._hash(src))
        if os.path.basename(dest) != os.path.basename(src):
            self._log(f"[Offload] {os.path.basename(src)} already exists on "
                      f"the NAS with different content - keeping both, "
                      f"copying as {os.path.basename(dest)}")

        part = dest + ".part"
        self._cleanup(part)
        try:
            src_hash = self._transfer_to_part(src, part, dest_dir)
        except (OSError, RuntimeError) as exc:
            self._log(f"[Offload] Copy failed ({os.path.basename(src)}, hash not run): "
                      f"{type(exc).__name__}: {exc}")
            self._cleanup(part)
            return False

        if not src_hash:
            src_hash = self._hash(src)
        dest_hash, verify = self._hash_dest(part)
        if not src_hash or src_hash != dest_hash:
            self._log(f"[Offload] CHECKSUM MISMATCH ({verify}) for {os.path.basename(src)} - "
                      "kept local, will retry.")
            self._cleanup(part)
            return False
        try:
            # `dest` was free when picked; the rename is atomic, and anything
            # that appeared there since is (by construction) not our bytes -
            # so refuse rather than replace, and let the retry re-pick.
            if os.path.exists(dest):
                self._log(f"[Offload] {os.path.basename(dest)} appeared on the "
                          "NAS mid-copy - not overwriting, will retry.")
                self._cleanup(part)
                return False
            os.replace(part, dest)
        except OSError as exc:
            self._log(f"[Offload] Rename failed ({os.path.basename(src)}): {exc}")
            self._cleanup(part)
            return False
        engine = "TeraCopy" if self._use_teracopy() else "built-in"

        self._log(f"[Offload] Verified on NAS via {engine}/{verify}: "
                  f"{os.path.basename(src)} -> {dest_dir}")
        return self._finalize(src, dest, game=game_folder, sha256=src_hash)

    def _finalize(self, src, dest, game="", sha256=""):
        """Copy is verified present on the NAS. In move mode, and only now, the
        local original may be removed."""
        # Index first — so move-mode local delete cannot erase the listing.
        try:
            from .clip_catalog import ClipCatalog
            ClipCatalog(self._config, on_log=self._log).record_offload(
                src, dest, game=game, sha256=sha256 or "")
        except Exception as exc:
            # Index failure must never undo a verified NAS copy or block move.
            self._log("[Offload] Clip index update failed: %s" % exc)
        if self.mode == "move":
            try:
                os.remove(src)
                self._log(f"[Offload] Local copy removed (moved to NAS): "
                          f"{os.path.basename(src)}")
            except OSError as exc:
                # The NAS copy is good; just couldn't delete local. Not fatal.
                self._log(f"[Offload] NAS copy OK but couldn't remove local "
                          f"{os.path.basename(src)}: {exc}")
        return True

    # ---- io helpers ----
    def _transfer_to_part(self, src, part, dest_dir):
        """Bulk-copy ``src`` onto ``part``.

        Returns the source SHA-256 hex digest when the built-in streamer ran
        (hashed during the single local read), else ``None`` so the caller
        hashes separately. Prefer TeraCopy only when enabled in config.
        """
        if self._use_teracopy():
            configured = self._config.get("teracopy_path") or ""
            stage = os.path.join(
                dest_dir, ".nebula-tc-%s" % os.getpid())
            try:
                if os.path.isdir(stage):
                    shutil.rmtree(stage, ignore_errors=True)
                os.makedirs(stage, exist_ok=True)
                staged = tc.copy_into(
                    src, stage, configured=configured, log=self._log)
                os.replace(staged, part)
                return None
            except (OSError, RuntimeError) as exc:
                self._log("[Offload] TeraCopy unavailable for this file "
                          "(%s) — using built-in copy." % exc)
                self._cleanup(part)
                try:
                    shutil.rmtree(stage, ignore_errors=True)
                except Exception:
                    pass
            finally:
                try:
                    if os.path.isdir(stage) and not os.listdir(stage):
                        os.rmdir(stage)
                except OSError:
                    pass
        return self._copy_hashing(src, part)

    def _copy_hashing(self, src, dst):
        h = hashlib.sha256()
        with open(src, "rb") as fin, open(dst, "wb") as fout:
            while True:
                chunk = fin.read(_CHUNK)
                if not chunk:
                    break
                h.update(chunk)
                fout.write(chunk)
            fout.flush()
            os.fsync(fout.fileno())
        shutil.copystat(src, dst, follow_symlinks=False)
        return h.hexdigest()

    def _unix_path_for(self, windows_path):
        """Map a path under ``nas_offload_root`` to ``nas_offload_unix_root``.

        Returns ``None`` when SSH verify isn't configured or the file sits
        outside the offload root (never invent a remote path).
        """
        host = self._ssh_host()
        unix_root = self._unix_root()
        root = self.root
        if not host or not unix_root or not root or not windows_path:
            return None
        try:
            abs_file = os.path.abspath(windows_path)
            abs_root = os.path.abspath(root)
            prefix = abs_root.rstrip("\\/") + os.sep
            if not abs_file.lower().startswith(prefix.lower()):
                # .part lives next to dest under the same root — allow exact root
                if abs_file.lower().rstrip("\\/") != abs_root.lower().rstrip("\\/"):
                    return None
                rel = ""
            else:
                rel = abs_file[len(prefix):]
        except (OSError, ValueError):
            return None
        rel_unix = rel.replace("\\", "/").lstrip("/")
        if not rel_unix:
            return unix_root
        return unix_root + "/" + rel_unix

    def _hash_dest(self, path):
        """SHA-256 of the destination — prefer on-NAS SSH, else SMB re-read."""
        unix = self._unix_path_for(path)
        if unix:
            remote = self._ssh_sha256(unix)
            if remote:
                return remote, "SSH"
            self._log("[Offload] SSH verify unavailable — falling back to "
                      "hash over the mapped path.")
        return self._hash(path), "SMB fallback" if unix else "mapped path"

    def _ssh_sha256(self, unix_path):
        """Run ``sha256sum`` on the NAS. Direct SSH only (no jump host)."""
        host = self._ssh_host()
        if not host or not unix_path:
            return None
        # Refuse shell metacharacters in the remote path — game folders are
        # plain names, and we quote anyway via shlex.
        if any(ch in unix_path for ch in ("\n", "\r", "\x00")):
            return None
        remote = "sha256sum -b -- %s" % shlex.quote(unix_path)
        try:
            result = subprocess.run(
                ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
                 host, remote],
                capture_output=True, timeout=_SSH_HASH_TIMEOUT, check=False,
                **run_kwargs(),
            )
        except (OSError, subprocess.SubprocessError):
            return None
        if not result or result.returncode != 0 or not result.stdout:
            return None
        # sha256sum -b → "<hex> *path" or "<hex>  path"
        line = result.stdout.decode("utf-8", errors="replace").strip().splitlines()
        if not line:
            return None
        digest = line[0].split()[0].strip().lower()
        if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
            return None
        return digest

    def _hash(self, path):
        h = hashlib.sha256()
        try:
            with open(path, "rb") as f:
                for chunk in iter(lambda: f.read(_CHUNK), b""):
                    h.update(chunk)
        except OSError:
            return None
        return h.hexdigest()

    def _same_file(self, a, b):
        try:
            if os.path.getsize(a) != os.path.getsize(b):
                return False
        except OSError:
            return False
        # Prefer SSH for the destination side when configured.
        hb, _ = self._hash_dest(b)
        ha = self._hash(a)
        return bool(ha and hb and ha == hb)

    def _cleanup(self, path):
        try:
            if os.path.exists(path):
                os.remove(path)
        except OSError:
            pass

    def pending_count(self):
        with self._lock:
            return len(self._queue)

