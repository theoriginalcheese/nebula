"""The phone's studio, projected from this machine's real state.

`mobile_agent.seed_mock()` stays the test fixture. `python -m obsauto.mobile_agent`
serves what `build_real_agent()` returns instead:

- games / non-games: the classification files Nebula itself keeps
  (`games.json`, the sync-folder copy, the NAS hub copy), merged newest-wins.
- clips: video files that actually exist under `recording_root`, from
  `DiskSnapshot._scan_local()`. An absent or empty root is an empty list.
  Never a sample. A background probe may read a file with ffmpeg to learn
  its length and to write a jpeg into the app cache. That cache is the only
  thing served to the phone. Nothing is written into the footage folder.
- pending: only an unknown exe that is really in the foreground right now.
- peers: every tailnet peer by hostname, online or not, never an address.

Read-only with respect to footage. The one thing this module writes into
Nebula's data is the classification file, through `merge_classifications` +
an atomic replace, so a verdict survives a restart without clobbering
another machine's additions. Thumbnails and measured lengths live in the
app cache, never beside the recording. `clip.delete` and `clip.trim` are
refused. Start, pause, resume, stop, mark and save-replay are handed to
the running Nebula (`phone_commands`), so its monitor knows about them; the
phone is told what OBS reports afterwards, never what was asked for.
"""
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import threading
import time
from datetime import datetime, timezone

from . import classifier as classifier_mod
from . import config as config_mod
from . import forecast as forecast_mod
from . import session_log, settings_spec
from .app_log import log_to_file
from .atomic_json import write_json_atomic
from .fsprobe import isdir_within, isfile_within
from . import phone_commands
from .mobile_agent import ALLOWED_SETTINGS, MobileAgent, _ack, _error, _iso
from .phone_state import DiskSnapshot, peer_label, peer_rows
from .phone_video import Videos

#: Nebula's own windows and the OBS it drives are never "an unknown app".
SELF_PROCESSES = frozenset((
    "nebula.exe", "python.exe", "pythonw.exe", "python3",
    "obs64.exe", "obs32.exe", "obs.exe", "obs",
))

_REFRESH_EVERY_S = 2.0
_WRITING_WINDOW_S = 20.0
# A stub file in a test is a couple of kilobytes. A real recording is not.
# Skipping the small ones keeps a probe from ever touching a fixture.
_PROBE_MIN_BYTES = 100_000
_THUMB_NAME = re.compile(r"^clip-[0-9a-f]{12}\.jpg$")
_ART_NAME = re.compile(r"[a-z0-9-]{1,40}-[0-9a-f]{8}\.webp")
_CLIP_ID = re.compile(r"^clip-[0-9a-f]{12}$")
# How long a verdict on OBS's websocket port is reused, and how long one probe
# may hold a phone request. A TCP connect to a local port is near-instant;
# anything slower than this reads as "not reachable" on the phone.
_OBS_PROBE_TTL_S = 3.0
OBS_PROBE_TIMEOUT_S = 0.4
# sessions.jsonl is append-only and never rotated; only its tail is read.
_SESSION_TAIL_BYTES = 4 * 1024 * 1024
_PENDING_CONFIRMATIONS = 2
_PENDING_CAP = 5
_CLIP_CAP = 400


def _game_art(name):
    """Where the phone gets a game's own picture, the point in it to keep in
    view and the colour the scene wears. The window finds and caches these;
    the phone only shows what is already there."""
    from . import game_art
    from .paths import APP_DIR
    blank = {"coverURL": None, "coverFocus": None, "coverColour": None}
    meta = game_art.cached(APP_DIR, name)
    if not meta or not meta.get("file"):
        return blank
    # The file's own name, never the one written in the json beside it.
    stem = game_art.slug(name) + ".webp"
    try:
        stamp = int(os.path.getmtime(os.path.join(game_art.art_dir(APP_DIR), stem)))
    except OSError:
        return blank
    try:
        focus = [min(1.0, max(0.0, float(meta[key]))) for key in ("fx", "fy")]
    except (KeyError, TypeError, ValueError):
        focus = None
    try:
        colour = [min(255, max(0, int(part))) for part in meta["col"]]
    except (KeyError, TypeError, ValueError):
        colour = []
    return {"coverURL": "/art/%s?v=%d" % (stem, stamp), "coverFocus": focus,
            "coverColour": colour if len(colour) == 3 else None}


class StoreError(Exception):
    """The classification file could not be updated safely."""


def default_foreground():
    """The foreground window as `{exe, name, title, width, height, fullscreen}`.

    None when nothing usable is in front or this platform has no probe.
    """
    try:
        import win32api
        import win32gui

        from .monitor import get_foreground_window_info
    except Exception:
        return None
    try:
        info = get_foreground_window_info()
        if not info:
            return None
        _pid, exe_path, proc_name, title, _cls = info
        hwnd = win32gui.GetForegroundWindow()
        left, top, right, bottom = win32gui.GetWindowRect(hwnd)
        screen = win32api.GetMonitorInfo(win32api.MonitorFromWindow(hwnd, 2))["Monitor"]
        return {
            "exe": os.path.basename(exe_path or proc_name or ""),
            "path": exe_path or "",
            "name": proc_name or "",
            "title": title or "",
            "width": max(0, right - left),
            "height": max(0, bottom - top),
            "fullscreen": (left, top, right, bottom) == tuple(screen),
        }
    except Exception:
        return None


class ClassStore:
    """games.json, read from every place Nebula keeps it, written in one."""

    def __init__(self, disk):
        self._disk = disk
        self._lock = threading.Lock()

    def sources(self):
        return list(self._disk.games_sources())

    def target(self):
        """Where Nebula's own classifier writes: the sync folder when one is
        configured and present, else the local copy. Never the NAS hub."""
        cfg = self._disk.config()
        sync = (cfg.get("sync_folder") or "").strip()
        if sync:
            folder = sync if os.path.isabs(sync) else os.path.join(
                os.path.expanduser("~"), sync)
            if isdir_within(folder):
                return os.path.join(folder, "games.json")
        return self.sources()[0]

    def read(self):
        """Every readable copy, oldest first, folded with the real merge so
        the newest file's verdict wins and other copies' additions survive."""
        found = []
        for path in self.sources():
            if isfile_within(path) is not True:
                continue
            try:
                stamp = os.path.getmtime(path)
                with open(path, encoding="utf-8") as fh:
                    data = json.load(fh)
            except (OSError, ValueError):
                continue
            if isinstance(data, dict):
                found.append((stamp, data))
        found.sort(key=lambda row: row[0])
        merged = {"games": {}, "non_games": {}}
        for _stamp, data in found:
            merged = classifier_mod.merge_classifications(merged, {
                "games": data.get("games") or {},
                "non_games": data.get("non_games") or {},
            })
        return merged

    def write(self, games=None, non_games=None):
        """Merge a verdict into the target file and replace it atomically.

        The merge treats the verdict as the newer view: an exe lives in
        exactly one bucket afterwards, and whatever else is already on disk
        (another machine's additions) is kept. An unreadable target is
        refused, never overwritten.
        """
        path = self.target()
        with self._lock:
            base_file = {}
            if isfile_within(path) is True:
                try:
                    with open(path, encoding="utf-8") as fh:
                        base_file = json.load(fh)
                except (OSError, ValueError):
                    raise StoreError("games.json could not be read; not overwriting it.")
                if not isinstance(base_file, dict):
                    raise StoreError("games.json is not an object; not overwriting it.")
                base = {"games": base_file.get("games") or {},
                        "non_games": base_file.get("non_games") or {}}
            else:
                base = self.read()
            merged = classifier_mod.merge_classifications(base, {
                "games": dict(games or {}),
                "non_games": dict(non_games or {}),
            })
            payload = dict(base_file)
            payload.update(merged)
            write_json_atomic(path, payload, indent=2, sort_keys=True)
        return path


class RealStudio(MobileAgent):
    """A MobileAgent whose state is read from this machine, not seeded."""

    unlocked = ("session.start", "session.pause", "session.resume", "session.stop",
                "session.mark", "replay.save")

    def __init__(self, token, disk=None, foreground=None, tailscale_status=None,
                 clock=time.time, obs_probe=None, record_status=None,
                 live=None, send=None, nebula_running=None):
        super().__init__(token, [], [], [], [], None)
        self.disk = disk or DiskSnapshot()
        self.store = ClassStore(self.disk)
        self._probe = foreground or default_foreground
        self._status = tailscale_status or _tailscale_status
        self._obs_probe = obs_probe or probe_obs
        self._obs_checked = (0.0, False)
        # Production passes a LiveObs. The default reads nothing, so a unit
        # test never opens the machine's real websocket.
        self._live = live
        self._record = record_status or (live.status if live else lambda: None)
        self._send = send or phone_commands.send
        self._nebula_running = nebula_running or phone_commands.nebula_running
        self._command_lock = threading.Lock()
        self._paused_since = None
        self._started_epoch = None
        self.host_name = ""
        self._queued = frozenset()
        self._rows_sig = None
        self._session_rows = []
        self._time = clock
        self._refreshed = 0.0
        self._seen = {}            # exe -> (first_seen_epoch, probes)
        self._pending_names = {}   # pending id -> name to file it under
        self._fresh = set()        # exes the phone classified this run
        self._clip_cache = (0.0, [])
        self.videos = Videos()
        self._classes = {"games": {}, "non_games": {}}
        self._media = {}
        self.obs_connected = False
        self.settings = self._settings()
        self.refresh(force=True)
        threading.Thread(target=self._media_loop, name="nebula-clip-media",
                         daemon=True).start()

    # ------------------------------------------------------------- building

    def refresh(self, force=False):
        now = self._time()
        if not force and now - self._refreshed < _REFRESH_EVERY_S:
            return
        self._refreshed = now
        self.clock = datetime.fromtimestamp(now, timezone.utc)
        try:
            self._classes = self.store.read()
        except Exception as exc:
            log_to_file("[PHONE] real games read failed: %s" % exc)
        self.obs_connected = self._check_obs(now)
        self._queued = self._read_queue()
        self.clips = self._clips(now)
        self._build_games()
        self.pending = self._pending(now)
        status = self._safe_status()
        self.host_name = peer_label(status.get("self") or {}) or ""
        peers = [{"name": row["name"], "online": row["online"], "isHost": False}
                 for row in peer_rows(status)]
        if self.host_name:
            peers.insert(0, {"name": self.host_name, "online": bool(status.get("self_online")),
                             "isHost": True})
        self.peers = peers
        self.settings = self._settings()
        self.session = self._real_session()

    def _safe_status(self):
        try:
            return self._status() or {}
        except Exception as exc:
            log_to_file("[PHONE] tailscale status failed: %s" % exc)
            return {}

    def _check_obs(self, now):
        """Is something accepting connections on OBS's websocket host:port?

        A bare TCP probe, bounded and reused for a few seconds. It never
        authenticates, so the password is never read, sent or logged. Open is
        true and closed is false; whether OBS is *recording* is a separate
        fact this agent does not claim.
        """
        if self._live is not None and self._live.connected:
            return True
        stamp, last = self._obs_checked
        if stamp and now - stamp < _OBS_PROBE_TTL_S:
            return last
        cfg = self._cfg()
        try:
            alive = bool(self._obs_probe(cfg.get("obs_host"), cfg.get("obs_port")))
        except Exception:
            alive = False
        self._obs_checked = (now, alive)
        return alive

    def _cfg(self):
        """Config with every missing key filled from the desktop's DEFAULTS,
        so an unset value reads as the real default, never as 0."""
        merged = dict(config_mod.DEFAULTS)
        for key, value in self.disk.config().items():
            if value is not None:
                merged[key] = value
        return merged

    def _settings(self):
        cfg = self._cfg()
        # Not from the merged copy: the clip scan reads the raw value, and a
        # folder name for a root nothing is scanning would be a half-truth.
        root = (self.disk.config().get("recording_root") or "").replace("\\", "/").rstrip("/")
        try:
            interval = int(cfg.get("nas_offload_interval_hours") or 0)
        except (TypeError, ValueError):
            interval = 0
        offload_root = (cfg.get("nas_offload_root") or "").replace("\\", "/").rstrip("/")
        offload_name = offload_root.rsplit("/", 1)[-1] if offload_root else None
        try:
            from obsauto import moonlight
            moonlight_present = bool(moonlight.available(cfg.get("moonlight_path", "")))
        except Exception:
            moonlight_present = False
        try:
            from obsauto.version import display_version
            version = display_version()
        except Exception:
            version = ""
        return {
            "launchCapture": cfg.get("default_capture_mode") or "record",
            "replaySeconds": cfg["replay_seconds"],
            "idleTimeout": cfg["idle_timeout_seconds"],
            "discardUnder": cfg["min_clip_seconds"],
            "keepAliveApps": list(cfg.get("keep_alive_audio_processes") or []),
            # Last path component only: an absolute path is not for the phone.
            "recordingRoot": root.rsplit("/", 1)[-1] if root else "",
            "gameListSync": {"provider": "onedrive" if cfg.get("sync_folder") else "none",
                             "path": ""},
            # Auto = a NAS is set and the backlog scan is on (0 hours = manual).
            "offload": {"target": offload_name,
                        "auto": bool(offload_root) and interval > 0},
            "remote": {"tailscale": bool(self._safe_status().get("self_online")),
                       "moonlightInstalled": moonlight_present},
            "hotkey": cfg.get("toggle_hotkey") or "",
            "appVersion": version,
            "updateAvailable": None,
        }

    def _real_session(self):
        free = total = None
        root = (self.disk.config().get("recording_root") or "").strip()
        if root and isdir_within(root):
            try:
                usage = shutil.disk_usage(root)
                free, total = usage.free, usage.total
            except OSError:
                free = total = None
        remaining = self._estimated_remaining(free, total)
        session = dict(self.session)
        output = self._live.output() if self._live else None
        session.update(output=output or {"resolution": "", "fps": 0, "encoder": ""},
                       scene=self._live.scene() if self._live else "",
                       storageFreeBytes=free, storageTotalBytes=total,
                       estimatedRemaining=remaining)
        clips = getattr(self, "clips", None) or []
        try:
            obs = self._record() or None
        except Exception as exc:
            log_to_file("[PHONE] record status failed: %s" % type(exc).__name__)
            obs = None
        spans = self._spans()
        live = next((span for span in reversed(spans) if span.get("live")), None)
        finished = [span for span in spans if not span.get("live")]
        active = bool(obs and obs.get("active"))
        session["replayArmed"] = bool(obs and obs.get("replay"))
        session["highlights"] = self._marks(live) if active else []
        if active:
            name = (live or {}).get("game") or (clips[0]["game"]["name"] if clips else None)
            session["state"] = "paused" if obs.get("paused") else "recording"
            session["game"] = _game_ref(name)
            session["bytesWritten"] = int(obs.get("bytes") or 0)
            if obs.get("paused"):
                gaps = (live or {}).get("gaps") or []
                if gaps:
                    self._paused_since = gaps[-1][0]
                elif self._paused_since is None:
                    self._paused_since = self._time()
                session["pausedAt"] = _iso(datetime.fromtimestamp(
                    self._paused_since, timezone.utc))
            else:
                self._paused_since = None
                session["pausedAt"] = None
            if obs.get("duration") is not None:
                # OBS's own output time is the clock: it is the length of the
                # file. The log's start is wall clock, so it counted every
                # pause as footage. Rounding must not make the clock twitch.
                end = self._paused_since if obs.get("paused") and self._paused_since else self._time()
                began = end - float(obs["duration"])
                if self._started_epoch is None or abs(began - self._started_epoch) > 1.5:
                    self._started_epoch = began
                session["startedAt"] = _iso(datetime.fromtimestamp(
                    self._started_epoch, timezone.utc))
            elif live and live.get("start"):
                session["startedAt"] = _iso(datetime.fromtimestamp(live["start"], timezone.utc))
            else:
                # Unknown stays unset: an em dash, not 00:00:00.
                session["startedAt"] = None
        else:
            self._paused_since = None
            self._started_epoch = None
            # The replay buffer running with no file open is its own state.
            session["state"] = "bufferOnly" if session["replayArmed"] else "idle"
            session["game"] = None
            session["startedAt"] = None
            session["pausedAt"] = None
            session["bytesWritten"] = 0
        card_span = None
        if not active and live is not None and (not finished or live.get("start", 0) >= finished[-1].get("start", 0)):
            card_span = live
        elif finished:
            card_span = finished[-1]
        if card_span is not None:
            session["lastSession"] = self._session_card(card_span, clips)
        elif clips:
            newest = clips[0]
            session["lastSession"] = {
                "game": newest["game"],
                "endedAt": newest["createdAt"],
                "duration": newest.get("duration") or 0,
                "bytes": newest.get("bytes") or 0,
                "highlightCount": len(newest.get("highlights") or []),
                "offload": newest.get("offload") or "none",
            }
        else:
            session["lastSession"] = None
        return session

    def _session_card(self, span, clips):
        """One finished (or abandoned) recording for the idle card."""
        name = span.get("game") or ""
        match = next((clip for clip in clips
                      if clip["game"]["name"].lower() == str(name).lower()), None)
        if span.get("live"):
            ended = _epoch(match["createdAt"]) if match else (span.get("start") or self._time())
            duration = 0
        else:
            ended = span.get("end") or self._time()
            duration = session_log.span_recorded_seconds(span, now=self._time())
        size = span.get("size")
        if not size and match:
            size = match.get("bytes") or 0
        return {
            "game": _game_ref(name),
            "endedAt": _iso(datetime.fromtimestamp(ended, timezone.utc)),
            "duration": duration or 0,
            "bytes": int(size or 0),
            "highlightCount": len(span.get("marks") or []),
            "offload": (match or {}).get("offload") or "none",
        }

    def _estimated_remaining(self, free, total):
        """Seconds of recording the disk has left, or None.

        Only when forecast.py itself says it is ready (three days of logged
        activity and a measured GB/hour). Anything less is unknown, not 0.
        """
        if free is None or not total:
            return None
        try:
            found = forecast_mod.forecast(free, total, self._spans(), now=self._time())
        except Exception as exc:
            log_to_file("[PHONE] forecast failed: %s" % exc)
            return None
        if not found.get("ready") or found.get("days_left") is None:
            return None
        return float(found["days_left"]) * 86400.0

    def _spans(self):
        """Recording spans from this checkout's sessions.jsonl (tail only,
        reparsed only when the file changed). Empty when there is no log."""
        path = self.disk._path(session_log.LOG_NAME)
        try:
            stat = os.stat(path)
        except OSError:
            self._rows_sig, self._session_rows = None, []
            return []
        sig = (stat.st_mtime_ns, stat.st_size)
        if sig != self._rows_sig:
            rows = []
            try:
                with open(path, "rb") as fh:
                    start = max(0, stat.st_size - _SESSION_TAIL_BYTES)
                    fh.seek(start)
                    lines = fh.read().split(b"\n")
                if start:
                    lines = lines[1:]  # the first line is cut mid-way
                for raw in lines:
                    try:
                        row = json.loads(raw.decode("utf-8"))
                    except (ValueError, UnicodeDecodeError):
                        continue
                    if isinstance(row, dict) and "ts" in row:
                        rows.append(row)
            except OSError:
                rows = []
            self._rows_sig, self._session_rows = sig, rows
        return session_log.spans(rows=self._session_rows, now=self._time())

    def _read_queue(self):
        """Paths in the offload queue: copied to the NAS but not yet verified
        there. Read from the file, never from the NAS."""
        try:
            with open(self.disk._path("offload_queue.json"), encoding="utf-8") as fh:
                items = json.load(fh)
        except (OSError, ValueError):
            return frozenset()
        if not isinstance(items, list):
            return frozenset()
        return frozenset(
            os.path.normcase(os.path.abspath(item["path"]))
            for item in items
            if isinstance(item, dict) and isinstance(item.get("path"), str) and item["path"])

    def _clips(self, now):
        """Files under recording_root, newest first. The directory walk is
        cached for 30s; the `writing` flag is recomputed on every call."""
        stamp, rows = self._clip_cache
        root = (self.disk.config().get("recording_root") or "").strip()
        if not stamp or now - stamp >= 30.0:
            # Bounded probe first: a dead mapped drive must not hold the socket.
            rows = self.disk._scan_local() if root and isdir_within(root) else []
            rows.sort(key=lambda row: row.get("mtime") or 0, reverse=True)
            rows = rows[:_CLIP_CAP]
            self._clip_cache = (now, rows)
        return [self._clip_row(row, now, root) for row in rows]

    def _clip_row(self, row, now, root=""):
        folder = row.get("game") or ""
        name = folder or "Unsorted"
        mtime = row.get("mtime") or 0
        clip_id = _clip_id(row["rel"])
        meta = self._media.get(clip_id) or {}
        offload = "none"
        if root and self._queued:
            rel = (row.get("rel") or "").replace("/", os.sep)
            if os.path.normcase(os.path.abspath(os.path.join(root, rel))) in self._queued:
                offload = "queued"
        thumb = ("/thumbs/%s.jpg" % clip_id) if self._thumb_ready(clip_id) else None
        return {
            "id": clip_id,
            "game": {"id": _slug(name), "name": name},
            "file": row["name"],
            "folder": folder,
            "kind": "recording",
            "createdAt": _iso(datetime.fromtimestamp(mtime, timezone.utc)),
            "duration": meta.get("duration"),
            "bytes": row.get("size"),
            "resolution": meta.get("resolution") or "",
            "fps": meta.get("fps") or 0,
            "encoder": meta.get("encoder") or "",
            "highlights": [],
            "locations": ["pc"],
            "offload": offload,
            "thumbnailURL": thumb,
            "writing": (now - mtime) < _WRITING_WINDOW_S,
        }

    def _build_games(self):
        raw = self._classes.get("games") or {}
        groups = {}
        for exe, value in raw.items():
            info = value if isinstance(value, dict) else {}
            name = (info.get("display_name") or exe).strip() or exe
            groups.setdefault(name, []).append((exe, info))
        stats = {}
        for clip in self.clips:
            slot = stats.setdefault(clip["game"]["id"], {"n": 0, "bytes": 0, "last": 0})
            slot["n"] += 1
            slot["bytes"] += clip["bytes"] or 0
            slot["last"] = max(slot["last"], _epoch(clip["createdAt"]))
        weeks = self._weeks()
        rows = []
        for name in sorted(groups, key=str.lower):
            members = sorted(groups[name], key=lambda pair: pair[0])
            first = members[0][1]
            gid = _slug(name)
            slot = stats.get(gid) or {"n": 0, "bytes": 0, "last": 0}
            capture = first.get("capture")
            source = first.get("source") or "manual"
            if any(exe in self._fresh for exe, _ in members):
                source = "prompt"
            rows.append({
                "id": gid,
                "name": name,
                "source": "steam" if source == "steam" else (
                    "prompt" if source == "prompt" else "user"),
                "capture": capture if capture in classifier_mod.CAPTURE_MODES else "default",
                "clipCount": slot["n"],
                "bytes": slot["bytes"],
                **_game_art(name),
                "lastPlayed": _iso(datetime.fromtimestamp(slot["last"], timezone.utc))
                if slot["last"] else None,
                "weekPlaytime": weeks.get(name.lower(), []),
                "exes": [exe for exe, _ in members],
            })
        self._group_exes = {row["id"]: row.pop("exes") for row in rows}
        self.games = rows
        self.non_games = [{"exe": exe, "displayName": _display_name(exe)}
                          for exe in sorted(self._classes.get("non_games") or {},
                                            key=str.lower)]

    def _weeks(self):
        """Recorded seconds per game for the last seven days, from sessions.jsonl."""
        try:
            from . import session_log
            spans = session_log.spans(now=self._time()) or []
            today = session_log.day_start(self._time())
        except Exception:
            return {}
        out = {}
        for span in spans:
            key = str(span.get("game") or "").lower()
            if not key:
                continue
            days = out.setdefault(key, [0.0] * 7)
            for index in range(7):
                begin = today - (6 - index) * 86400
                days[index] += session_log.span_recorded_seconds(
                    span, now=self._time(), window=(begin, begin + 86400))
        return {key: [round(value, 1) for value in days] for key, days in out.items()}

    # -------------------------------------------------------------- pending

    def _pending(self, now):
        try:
            fg = self._probe()
        except Exception:
            fg = None
        exe = str((fg or {}).get("exe") or "").lower()
        if not exe or not self._is_unknown(exe, (fg or {}).get("path") or "",
                                           (fg or {}).get("name") or ""):
            self._seen = {}
            return []
        first, probes = self._seen.get(exe, (now, 0))
        self._seen = {exe: (first, probes + 1)}
        if probes + 1 < _PENDING_CONFIRMATIONS:
            return []
        pid = "pending-" + _slug(os.path.splitext(exe)[0])
        stem = os.path.splitext(fg.get("exe") or exe)[0]
        self._pending_names[pid] = stem
        return [{
            "id": pid,
            "exe": fg.get("exe") or exe,
            "window": {"fullscreen": bool(fg.get("fullscreen")),
                       "width": int(fg.get("width") or 0),
                       "height": int(fg.get("height") or 0)},
            "inSteam": False,
            "seenAt": _iso(datetime.fromtimestamp(first, timezone.utc)),
        }][:_PENDING_CAP]

    def _is_unknown(self, exe, path, proc_name):
        """True only when nothing already has a verdict on this exe.

        Games and non-games from the files, the built-in denylist and
        known-games table, installer helpers, Nebula/OBS themselves, and
        anything installed under steamapps (desktop Nebula files those
        from the Steam library itself) are never pending.
        """
        if exe in SELF_PROCESSES or (proc_name or "").lower() in SELF_PROCESSES:
            return False
        if exe in (self._classes.get("games") or {}):
            return False
        if exe in (self._classes.get("non_games") or {}):
            return False
        if exe in classifier_mod.DENYLIST or exe in classifier_mod.KNOWN_GAMES:
            return False
        if classifier_mod._looks_like_installer_helper(exe):
            return False
        if "steamapps" in (path or "").replace("\\", "/").lower():
            return False
        return True

    # ------------------------------------------------------------- the wire

    def _hello(self, mid, data, link):
        # The snapshot in this reply is what the link has been told, so anything
        # after it is news. Pending apps are asked again: they wait on an answer.
        link.announced = None
        self._news(link)
        link.announced["pending"] = {}
        return super()._hello(mid, data, link)

    def snapshot(self):
        self.refresh()
        view = super().snapshot()
        view["games"] = self.games
        view["host"] = {"name": self.host_name, "online": bool(
            self._safe_status().get("self_online"))}
        return view

    def _list_clips(self, mid, data):
        self.refresh()
        return super()._list_clips(mid, data)

    def _classify(self, mid, data):
        self.refresh(force=True)
        pending_id = data.get("pendingId")
        item = next((row for row in self.pending if row["id"] == pending_id), None)
        if item is None:
            return [_error(mid, "notFound", "That app is no longer waiting.")]
        is_game = data.get("isGame")
        if not isinstance(is_game, bool):
            return [_error(mid, "invalid", "isGame must be true or false.")]
        capture = data.get("capture") or "default"
        if is_game and capture not in ("default",) + tuple(classifier_mod.CAPTURE_MODES):
            return [_error(mid, "invalid", "Unknown capture mode.")]
        exe = item["exe"].lower()
        try:
            if is_game:
                entry = {"display_name": self._pending_names.get(pending_id)
                         or os.path.splitext(item["exe"])[0],
                         "source": "manual"}
                if capture != "default":
                    entry["capture"] = capture
                self.store.write(games={exe: entry})
                self._fresh.add(exe)
            else:
                self.store.write(non_games={exe: True})
        except (StoreError, OSError) as exc:
            log_to_file("[PHONE] classify not saved: %s" % exc)
            return [_error(mid, "unsaved", "Studio PC couldn't save that. Try again.")]
        self._seen = {}
        self.refresh(force=True)
        return [
            _ack(mid),
            self._event("app.resolved", {"id": pending_id, "isGame": is_game}),
            self._event("games", {"games": self.games, "nonGames": self.non_games}),
        ]

    def _reclassify(self, mid, data):
        exe = data.get("exe")
        is_game = data.get("isGame")
        if not isinstance(exe, str) or not isinstance(is_game, bool) or not exe.strip():
            return [_error(mid, "invalid", "exe and isGame are required.")]
        self.refresh(force=True)
        targets = self._resolve_exes(exe.strip())
        try:
            if is_game:
                games = {}
                for key in targets:
                    prior = (self._classes.get("games") or {}).get(key)
                    entry = dict(prior) if isinstance(prior, dict) else {}
                    entry.setdefault("display_name", os.path.splitext(key)[0])
                    entry.setdefault("source", "manual")
                    games[key] = entry
                self.store.write(games=games)
            else:
                self.store.write(non_games={key: True for key in targets})
        except (StoreError, OSError) as exc:
            log_to_file("[PHONE] reclassify not saved: %s" % exc)
            return [_error(mid, "unsaved", "Studio PC couldn't save that. Try again.")]
        self.refresh(force=True)
        return [
            _ack(mid),
            self._event("app.resolved", {"id": exe, "isGame": is_game}),
            self._event("games", {"games": self.games, "nonGames": self.non_games}),
        ]

    def _resolve_exes(self, token):
        """A typed exe, or a game's display name meaning all of its exes."""
        lowered = token.lower()
        games = self._classes.get("games") or {}
        if lowered in games or lowered in (self._classes.get("non_games") or {}):
            return [lowered]
        by_name = [key for key, value in games.items()
                   if str((value or {}).get("display_name") or "").lower() == lowered]
        if by_name:
            return sorted(by_name)
        return [lowered]

    def _set_capture(self, mid, data):
        capture = data.get("capture")
        if capture not in ("default",) + tuple(classifier_mod.CAPTURE_MODES):
            return [_error(mid, "invalid", "Unknown capture mode.")]
        self.refresh(force=True)
        exes = self._group_exes.get(data.get("gameId"))
        if not exes:
            return [_error(mid, "notFound", "No game with that id.")]
        games = {}
        for key in exes:
            prior = (self._classes.get("games") or {}).get(key)
            entry = dict(prior) if isinstance(prior, dict) else {}
            if capture == "default":
                entry.pop("capture", None)
            else:
                entry["capture"] = capture
            games[key] = entry
        try:
            self.store.write(games=games)
        except (StoreError, OSError) as exc:
            log_to_file("[PHONE] capture not saved: %s" % exc)
            return [_error(mid, "unsaved", "Studio PC couldn't save that. Try again.")]
        self.refresh(force=True)
        return [_ack(mid), self._event("games", {"games": self.games,
                                                 "nonGames": self.non_games})]

    # Nothing below may touch a recording, and nothing may pretend to.

    def _delete_clip(self, mid, _data):
        return [_error(mid, "readOnly", "Clips are never deleted from the phone.")]

    def _trim_clip(self, mid, _data):
        return [_error(mid, "readOnly", "Trimming isn't available from the phone yet.")]

    def _set_setting(self, mid, data):
        """Persist one of the seven phone-writable settings into this
        machine's config.json, merged into what is already there. Bounds are
        the desktop's own (`settings_spec`). Everything else is read-only."""
        key = data.get("key")
        if key not in ALLOWED_SETTINGS:
            return [_error(mid, "readOnly", "That setting is not writable from the phone.")]
        updates, problem = self._plan_setting(key, data.get("value"))
        if problem:
            return [_error(mid, "invalid", problem)]
        try:
            self._write_config(updates)
        except (StoreError, OSError) as exc:
            log_to_file("[PHONE] setting %s not saved: %s" % (key, type(exc).__name__))
            return [_error(mid, "unsaved", "Studio PC couldn't save that. Try again.")]
        self.settings = self._settings()
        return [_ack(mid), self._event("settings", self.settings)]

    def _plan_setting(self, key, value):
        """(config updates, None) or (None, why not). Pure apart from reading
        the current config."""
        def number(config_key):
            field = settings_spec.BY_KEY[config_key]
            if isinstance(value, float) and value.is_integer():
                whole = int(value)
            elif isinstance(value, int) and not isinstance(value, bool):
                whole = value
            else:
                return None, "%s needs a whole number." % key
            if whole < field.minimum or whole > field.maximum:
                return None, "%s must be from %d to %d." % (key, field.minimum, field.maximum)
            return {config_key: whole}, None

        if key == "launchCapture":
            choices = settings_spec.BY_KEY["default_capture_mode"].choices
            if value not in choices:
                return None, "launchCapture must be %s." % ", ".join(choices)
            return {"default_capture_mode": value}, None
        if key == "replaySeconds":
            return number("replay_seconds")
        if key == "idleTimeout":
            return number("idle_timeout_seconds")
        if key == "discardUnder":
            return number("min_clip_seconds")
        if key == "keepAliveApps":
            if not isinstance(value, list) or len(value) > 50 or not all(
                    isinstance(item, str) for item in value):
                return None, "keepAliveApps must be a list of exe names."
            apps = []
            for item in value:
                name = item.strip()
                if not name:
                    continue
                if len(name) > 128 or "/" in name or "\\" in name:
                    return None, "keepAliveApps takes exe names, not paths."
                if name.lower() not in [app.lower() for app in apps]:
                    apps.append(name)
            return {"keep_alive_audio_processes": apps}, None
        if key == "offload.auto":
            if not isinstance(value, bool):
                return None, "offload.auto must be true or false."
            if not value:
                # 0 hours is the desktop's "manual Sync now only".
                return {"nas_offload_interval_hours": 0}, None
            cfg = self._cfg()
            if not (cfg.get("nas_offload_root") or "").strip():
                return None, "No NAS root is set on Studio PC."
            try:
                hours = int(cfg.get("nas_offload_interval_hours") or 0)
            except (TypeError, ValueError):
                hours = 0
            if hours > 0:
                return {"nas_offload_interval_hours": hours}, None
            return {"nas_offload_interval_hours":
                    config_mod.DEFAULTS["nas_offload_interval_hours"]}, None
        if key == "gameListSync.provider":
            if value == "none":
                return {"sync_folder": ""}, None
            if value != "onedrive":
                return None, "provider must be onedrive or none."
            current = (self._cfg().get("sync_folder") or "").strip()
            if current:
                return {"sync_folder": current}, None
            # The folder this app's own docs name for OneDrive sync. Only
            # offered when it is really there; never made up.
            guess = "OneDrive/ObsAutoFolder"
            if isdir_within(os.path.join(os.path.expanduser("~"), guess)):
                return {"sync_folder": guess}, None
            return None, "No OneDrive game-list folder was found on Studio PC."
        return None, "Unknown setting."

    def _write_config(self, updates):
        """Merge `updates` into this checkout's config.json and replace it
        atomically. Other keys are left exactly as they were; an unreadable
        file is refused rather than overwritten."""
        path = self.disk._path("config.json")
        raw = {}
        if os.path.exists(path):
            try:
                with open(path, encoding="utf-8") as fh:
                    raw = json.load(fh)
            except (OSError, ValueError):
                raise StoreError("config.json could not be read; not overwriting it.")
            if not isinstance(raw, dict):
                raise StoreError("config.json is not an object; not overwriting it.")
        raw.update(updates)
        if os.path.normcase(os.path.abspath(path)) == os.path.normcase(
                os.path.abspath(config_mod.CONFIG_FILE)):
            config_mod.save_config(raw)
        else:
            write_json_atomic(path, raw, indent=2, sort_keys=True)
        self.disk.config().update(updates)

    # ------------------------------------------------------------- commands

    def _start(self, mid, _data):
        return self._command(mid, "start")

    def _pause(self, mid, _data):
        return self._command(mid, "pause")

    def _resume(self, mid, _data):
        return self._command(mid, "resume")

    def _stop(self, mid, data):
        """The phone says which recording it is looking at. A view left open
        since yesterday must not end the one running now."""
        seen = data.get("startedAt")
        with self._lock:
            now = self.session.get("startedAt")
        if isinstance(seen, str) and seen and now and abs(_epoch(seen) - _epoch(now)) > 5:
            return [_error(mid, "stale", "That recording has already ended. Nothing was stopped.")]
        return self._command(mid, "stop")

    def _replay_save(self, mid, _data):
        return self._command(mid, "replay")

    def _command(self, mid, action):
        with self._command_lock:
            if self._live is None or not self._live.connected:
                return [_error(mid, "obsUnavailable", "OBS isn't open on the PC.")]
            try:
                result = self._send(action, self.token)
            except phone_commands.NotRunning:
                result = self._without_nebula(action)
            except Exception as exc:
                log_to_file("[PHONE] %s: %s" % (action, type(exc).__name__))
                result = {"problem": "Nebula didn't answer. Check the PC."}
            self._live.sample()
        log_to_file("[PHONE] %s: %s" % (action, result.get("problem") or result.get("outcome")))
        with self._lock:
            self.session = self._real_session()
            view = self.session_view()
        self.wake_links()
        if result.get("problem"):
            return [_error(mid, "refused", result["problem"]), self._event("session", view)]
        return [_ack(mid, {"outcome": result.get("outcome")}), self._event("session", view)]

    def _without_nebula(self, action):
        """Straight to OBS, only when there is no Nebula to be surprised by it."""
        if self._nebula_running():
            return {"problem": "Restart Nebula on the PC to control it from here."}
        if action == "start":
            return {"problem": "Nebula isn't open on the PC, so nothing can start."}
        row = self._live.status() or {}
        if action == "replay":
            if not row.get("replay"):
                return {"problem": "The replay buffer isn't running."}
            verb, outcome = "SaveReplayBuffer", "Replay saved."
        elif not row.get("active"):
            return {"problem": "Nothing is recording."}
        elif action == "pause":
            if row.get("paused"):
                return {"outcome": "Already paused."}
            verb, outcome = "PauseRecord", "Recording paused."
        elif action == "resume":
            if not row.get("paused"):
                return {"outcome": "Already recording."}
            verb, outcome = "ResumeRecord", "Recording resumed."
        else:
            verb, outcome = "StopRecord", "Recording stopped."
        try:
            self._live.call(verb)
        except Exception as exc:
            return {"problem": str(exc) or "OBS refused that."}
        return {"outcome": outcome}

    def _mark(self, mid, _data):
        """A mark on the running recording: the same line in sessions.jsonl the
        desktop writes, plus a real chapter where OBS and the container allow."""
        with self._lock:
            session = self.session
            if session["state"] not in ("recording", "paused"):
                return [_error(mid, "invalid", "Nothing is recording.")]
            row = {"ts": self._time(), "type": "mark"}
            if session.get("game"):
                row["game"] = session["game"]["name"]
            try:
                with open(self.disk._path(session_log.LOG_NAME), "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(row, separators=(",", ":")) + "\n")
            except OSError:
                return [_error(mid, "refused", "The PC could not write that mark.")]
        if self._live is not None:
            try:
                self._live.call("CreateRecordChapter",
                                {"chapterName": time.strftime("%H:%M:%S")})
            except Exception:
                pass   # older OBS or a plain mp4; the mark itself is kept
        with self._lock:
            self.session = self._real_session()
            view = self.session_view()
        self.wake_links()
        return [_ack(mid), self._event("session", view)]

    def _marks(self, span):
        """Marks on the open recording, at their place in the file."""
        if not span:
            return []
        return [{"at": round(session_log.span_recorded_seconds(
                    span, now=ts, window=(span.get("start") or 0, ts)), 1),
                 "label": None, "kind": "manual"}
                for ts in span.get("marks") or []]

    # ---------------------------------------------------------------- live

    def watch_stats(self, on):
        if self._live is not None:
            self._live.watch(on)

    def stats_tick(self, link=None):
        if self._live is None or not (link or self._own_link).stats_on:
            return None
        return self._event("stats", self._live.stats())

    def widget_view(self):
        with self._lock:
            self.refresh()
        return super().widget_view()

    def _stream(self, mid, _data):
        return [_ack(mid)]

    # ---------------------------------------------------------------- push

    def poll_events(self, link=None):
        """What this link has not been told yet: a new pending app, one that
        went away, peers that changed, clips that appeared or vanished."""
        with self._lock:
            return self._news(link or self._own_link)

    def _news(self, link):
        """The events for `link`. The caller holds the lock."""
        self.refresh(force=True)
        events = []
        if link.announced is None:
            link.announced = {"pending": {}, "peers": None, "clips": None,
                              "games": None, "clip_meta": None, "session": None}
        last = link.announced
        now_pending = {row["id"]: row for row in self.pending}
        for pid, row in now_pending.items():
            if pid not in last["pending"]:
                events.append(self._event("app.pending", row))
        for pid in last["pending"]:
            if pid not in now_pending:
                events.append(self._event("app.resolved", {"id": pid}))
        last["pending"] = now_pending
        if last["peers"] is not None and last["peers"] != self.peers:
            events.append(self._event("peers", {"peers": self.peers}))
        last["peers"] = list(self.peers)
        ids = [row["id"] for row in self.clips]
        if last["clips"] is not None:
            before = set(last["clips"])
            for row in self.clips:
                if row["id"] not in before:
                    events.append(self._event("clip.added", row))
            after = set(ids)
            for cid in last["clips"]:
                if cid not in after:
                    events.append(self._event("clip.removed", {"id": cid}))
        last["clips"] = ids
        marker = json.dumps([self.games, self.non_games], sort_keys=True)
        if last["games"] is not None and last["games"] != marker:
            events.append(self._event("games", {"games": self.games,
                                                "nonGames": self.non_games}))
        last["games"] = marker
        meta = {row["id"]: (row.get("duration"), row.get("thumbnailURL"),
                            row.get("resolution"), row.get("fps"),
                            row.get("encoder"), row.get("offload"))
                for row in self.clips}
        if last.get("clip_meta") is not None:
            prev = last["clip_meta"]
            for row in self.clips:
                if row["id"] in prev and prev[row["id"]] != meta.get(row["id"]):
                    events.append(self._event("clip.updated", row))
        last["clip_meta"] = meta
        session_sig = json.dumps({
            "state": self.session.get("state"),
            "game": (self.session.get("game") or {}).get("name"),
            "startedAt": self.session.get("startedAt"),
            "pausedAt": self.session.get("pausedAt"),
            "bytes": self.session.get("bytesWritten"),
            "last": self.session.get("lastSession"),
            "marks": len(self.session.get("highlights") or []),
            "replay": self.session.get("replayArmed"),
            "scene": self.session.get("scene"),
            "output": self.session.get("output"),
            "obs": self.obs_connected,
        }, sort_keys=True)
        if last.get("session") is not None and last["session"] != session_sig:
            events.append(self._event("session", self.session))
            events.append(self._event("obs", {"connected": self.obs_connected}))
        last["session"] = session_sig
        return events

    # --------------------------------------------------------------- media

    def _cache_dir(self):
        from .paths import APP_DIR
        path = os.path.join(APP_DIR, "phone_clip_cache")
        try:
            os.makedirs(path, exist_ok=True)
        except OSError:
            pass
        return path

    def thumb_bytes(self, name):
        """A cached jpeg, or None. The name is a fixed pattern, so a request
        cannot point at a recording."""
        if not isinstance(name, str) or not _THUMB_NAME.match(name):
            return None
        path = os.path.join(self._cache_dir(), name)
        try:
            with open(path, "rb") as fh:
                data = fh.read(2_000_000)
        except OSError:
            return None
        if not data.startswith(b"\xff\xd8"):
            return None
        return data

    def art_bytes(self, name):
        """A game's cached picture, or None. Same rule as the stills: the name
        is a fixed pattern, so a request cannot choose a path."""
        if not isinstance(name, str) or not _ART_NAME.fullmatch(name):
            return None
        from . import game_art
        from .paths import APP_DIR
        try:
            with open(os.path.join(game_art.art_dir(APP_DIR), name), "rb") as fh:
                data = fh.read(4_000_001)
        except OSError:
            return None
        if len(data) > 4_000_000 or data[:4] != b"RIFF" or data[8:12] != b"WEBP":
            return None
        return data

    def clip_file(self, clip_id):
        """The recording a clip id names, for read-only playback, or None.

        The id must be one already handed to the phone (clip- plus 12 hex of
        the relative path) and must resolve to a file inside recording_root.
        Nothing the request says is ever joined onto a path, so a crafted id
        cannot reach anything else. The caller only opens it for reading.
        """
        if not isinstance(clip_id, str) or not _CLIP_ID.match(clip_id):
            return None
        root = (self.disk.config().get("recording_root") or "").strip()
        if not root:
            return None
        _, rows = self._clip_cache
        for row in rows:
            if _clip_id(row["rel"]) != clip_id:
                continue
            full = _inside(root, row.get("rel") or "")
            if full is None or isfile_within(full) is not True:
                return None
            return full
        return None

    def clip_duration(self, clip_id, path):
        """Seconds of a finished recording. One still being written has no
        end yet, so it cannot be played or saved."""
        from .phone_video import Refused
        with self._lock:
            row = next((clip for clip in self.clips if clip["id"] == clip_id), {})
        if row.get("writing"):
            raise Refused("That one is still being written. Try again when it's finished.")
        return row.get("duration") or _ffprobe_duration(path)

    def _thumb_ready(self, clip_id):
        """True once a still is on disk, including from a previous run.
        The in-memory flag is empty after a restart, and the phone must
        not wait for every file to be read again."""
        if (self._media.get(clip_id) or {}).get("thumb"):
            return True
        path = os.path.join(self._cache_dir(), clip_id + ".jpg")
        try:
            with open(path, "rb") as fh:
                return fh.read(3).startswith(b"\xff\xd8")
        except OSError:
            return False

    def _media_loop(self):
        while True:
            with self._lock:
                job = self._next_media_job()
            if job is None:
                time.sleep(2.0)
                continue
            measured = _measure_clip(job["path"], job["dest"])
            measured["size"] = job.get("size")
            measured["mtime"] = job.get("mtime")
            measured["tried_at"] = job.get("tried_at") or time.time()
            with self._lock:
                self._media[job["id"]] = measured

    def _next_media_job(self):
        root = (self.disk.config().get("recording_root") or "").strip()
        if not root:
            return None
        _, rows = self._clip_cache
        now = self._time()
        for row in rows:
            clip_id = _clip_id(row["rel"])
            size = row.get("size") or 0
            mtime = row.get("mtime") or 0
            known = self._media.get(clip_id)
            if known and known.get("thumb"):
                continue
            # A file that was still tiny, or whose first ffmpeg pass failed,
            # used to be marked done forever. The phone then had no still
            # even after the recording grew. Retry when the file changes,
            # and not more than once every 30 seconds.
            if known:
                changed = size != known.get("size") or mtime != known.get("mtime")
                if not changed or now - (known.get("tried_at") or 0) < 30:
                    continue
            full = _inside(root, row.get("rel") or "")
            if full is None or size < _PROBE_MIN_BYTES:
                self._media[clip_id] = {
                    "duration": None, "thumb": False, "size": size,
                    "mtime": mtime, "tried_at": now,
                }
                continue
            return {"id": clip_id, "path": full, "size": size, "mtime": mtime,
                    "tried_at": now,
                    "dest": os.path.join(self._cache_dir(), clip_id + ".jpg")}
        return None


def _tailscale_status():
    from obsauto import tailscale
    return tailscale.status()


def _clip_id(rel):
    return "clip-" + hashlib.sha1(rel.encode("utf-8")).hexdigest()[:12]


def _inside(root, rel):
    """`rel` joined under `root` and fully resolved, or None when it lands
    anywhere else (a `..` hop, an absolute rel, a symlink out of the root)."""
    if not root or not rel:
        return None
    try:
        root_real = os.path.realpath(root)
        full = os.path.realpath(os.path.join(
            root, rel.replace("/", os.sep).replace("\\", os.sep)))
        inside = os.path.commonpath([root_real, full]) == root_real and full != root_real
    except (ValueError, OSError):
        return None
    return full if inside else None


def _display_name(exe):
    """An exe name without its `.exe`. No prettier name is invented."""
    text = str(exe)
    if len(text) > 4 and text.lower().endswith(".exe"):
        return text[:-4]
    return text


def _tcp_open(host, port, timeout):
    deadline = time.monotonic() + timeout
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        return False
    for family, kind, proto, _name, address in infos:
        left = deadline - time.monotonic()
        if left <= 0:
            return False
        sock = socket.socket(family, kind, proto)
        try:
            sock.settimeout(left)
            sock.connect(address)
            return True
        except OSError:
            continue
        finally:
            sock.close()
    return False


def probe_obs(host, port, timeout=OBS_PROBE_TIMEOUT_S):
    """True when something accepts a TCP connection at host:port.

    Bounded: the connect runs in a daemon thread and the caller waits at most
    `timeout` plus a little, so even a name that resolves slowly cannot hold a
    phone request. Nothing is sent over the connection and no credential is
    read.
    """
    host = str(host or "").strip() or "localhost"
    try:
        port = int(port)
    except (TypeError, ValueError):
        return False
    if not 1 <= port <= 65535:
        return False
    found = [False]

    def run():
        found[0] = _tcp_open(host, port, timeout)

    worker = threading.Thread(target=run, name="nebula-obs-probe", daemon=True)
    worker.start()
    worker.join(timeout + 0.25)
    return found[0] if not worker.is_alive() else False


def _slug(text):
    return re.sub(r"[^a-z0-9]+", "-", str(text).lower()).strip("-") or "unknown"


def _epoch(stamp):
    return datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(
        tzinfo=timezone.utc).timestamp()


def _measure_clip(path, dest):
    """Read-only. The jpeg is written to `dest` in the app cache, never next
    to the recording. A failure leaves the length unknown and no thumbnail."""
    info = _ffprobe(path)
    info["thumb"] = _ffmpeg_thumb(path, dest)
    return info


_CODEC_NAMES = {"h264": "H.264", "hevc": "HEVC", "av1": "AV1", "vp9": "VP9"}


def _ffprobe_duration(path):
    return _ffprobe(path)["duration"]


def _ffprobe(path):
    """What ffprobe reports for a file: length, resolution, fps and codec.

    Each one is filled only when ffprobe returned it. A missing value stays
    None / "" / 0. Nothing is assumed from the file name or a typical setup.
    """
    out = {"duration": None, "resolution": "", "fps": 0, "encoder": ""}
    tool = shutil.which("ffprobe")
    if not tool:
        return out
    from .silent_proc import run_kwargs
    try:
        done = subprocess.run(
            [tool, "-v", "error", "-select_streams", "v:0", "-show_entries",
             "format=duration:stream=codec_name,width,height,avg_frame_rate,r_frame_rate",
             "-of", "json", path],
            timeout=12, capture_output=True, **run_kwargs(),
        )
    except (OSError, subprocess.TimeoutExpired):
        return out
    if done.returncode != 0:
        return out
    try:
        data = json.loads((done.stdout or b"").decode("utf-8", "replace"))
    except ValueError:
        return out
    if not isinstance(data, dict):
        return out
    out["duration"] = _clean_duration((data.get("format") or {}).get("duration"))
    streams = data.get("streams")
    stream = streams[0] if isinstance(streams, list) and streams and isinstance(
        streams[0], dict) else {}
    width, height = _whole(stream.get("width")), _whole(stream.get("height"))
    if width > 0 and height > 0:
        out["resolution"] = "%dx%d" % (width, height)
    out["fps"] = _frame_rate(stream.get("avg_frame_rate")) or _frame_rate(
        stream.get("r_frame_rate"))
    codec = str(stream.get("codec_name") or "").strip().lower()
    if codec:
        out["encoder"] = _CODEC_NAMES.get(codec, codec.upper())
    return out


def _clean_duration(raw):
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    if value <= 0 or value > 60 * 60 * 48:
        return None
    return value


def _whole(raw):
    try:
        return int(raw)
    except (TypeError, ValueError):
        return 0


def _frame_rate(raw):
    """"60/1" or "60000/1001" as a whole fps; 0 for 0/0, junk or absurd."""
    try:
        top, _, bottom = str(raw).partition("/")
        value = float(top) / float(bottom or 1)
    except (TypeError, ValueError, ZeroDivisionError):
        return 0
    if not 1 <= value <= 1000:
        return 0
    return int(round(value))


def _ffmpeg_thumb(path, dest):
    if _jpeg_file(dest):
        return True
    tool = shutil.which("ffmpeg")
    if not tool:
        return False
    from .silent_proc import run_kwargs
    # ffmpeg picks the container from the suffix. ".jpg.part" is not a
    # format it knows, so the still was never written and the phone kept
    # the plain backdrop. The spare name has to end in .jpg.
    part = os.path.splitext(dest)[0] + ".part.jpg"
    for seek in ("3", "0"):
        try:
            subprocess.run(
                [tool, "-y", "-ss", seek, "-i", path, "-frames:v", "1",
                 "-vf", "scale=640:-2", "-q:v", "5", "-f", "image2", part],
                timeout=20, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                **run_kwargs(),
            )
        except (OSError, subprocess.TimeoutExpired):
            pass
        if _jpeg_file(part):
            try:
                os.replace(part, dest)
                return True
            except OSError:
                return False
        # A failed attempt is not a recording. Leave the part file; the next
        # seek overwrites it. Nothing in the footage tree is removed.
    return False


def _jpeg_file(path):
    try:
        with open(path, "rb") as fh:
            return fh.read(3).startswith(b"\xff\xd8") and os.path.getsize(path) > 32
    except OSError:
        return False


def _game_ref(name):
    text = str(name or "").strip()
    if not text:
        return None
    return {"id": _slug(text), "name": text}


def build_real_agent(root=None, token=None, **kwargs):
    """The studio `python -m obsauto.mobile_agent` serves by default."""
    from .phone_live import LiveObs
    disk = DiskSnapshot(root=root)
    token = token or phone_commands.device_token(disk.config(), root)
    studio = None

    def cfg():
        merged = dict(config_mod.DEFAULTS)
        merged.update((k, v) for k, v in disk.config().items() if v is not None)
        return merged

    if "live" not in kwargs:
        kwargs["live"] = LiveObs(cfg, on_change=lambda: studio and studio.wake_links())
        kwargs["live"].start(wait=2.5)
    studio = RealStudio(token, disk=disk, **kwargs)
    return studio
