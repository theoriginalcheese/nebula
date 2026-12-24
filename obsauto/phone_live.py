"""Live numbers for the phone, read from OBS and the GPU.

One OBS websocket, held open by the phone agent. It replaces a new connection
every five seconds, and it hears OBS's own events, so a start, a pause or a
stop reaches the phone when it happens rather than at the next poll.

Every value is measured. Anything not measured is None, and the phone draws an
em dash. This client only reads; `call` is used for commands solely when
Nebula itself is not running (`mobile_real.RealStudio._command`).
"""
import json
import math
import subprocess
import sys
import threading
import time
from collections import deque

_FAST_S = 1.0
_IDLE_S = 2.5
_RETRY_S = 4.0
_SLOW_FACTS_S = 30.0
_RATE_WINDOW_S = 5.0
_METERS = 1 << 16          # InputVolumeMeters, high-volume so off by default
_ALL_EVENTS = 2047
_WAKES = ("RecordStateChanged", "ReplayBufferStateChanged", "ReplayBufferSaved",
          "CurrentProgramSceneChanged", "CurrentProfileChanged")


class LiveObs:
    def __init__(self, cfg, on_change=None, client=None, clock=time.time, gpu=None):
        self._cfg = cfg
        self._on_change = on_change or (lambda: None)
        self._make = client or _client
        self._clock = clock
        self._gpu = gpu or read_gpu
        self._lock = threading.Lock()
        self._kick = threading.Event()
        self._sampling = threading.Lock()
        self._ready = threading.Event()
        self._stopped = False
        self._watchers = 0
        self._metering = False
        self._obs = None
        self._status = None
        self._facts = {"scene": "", "output": None}
        self._facts_at = 0.0
        self._rates = deque()
        self._stats = {}
        self._drop_base = None
        self._levels = {}
        self._roles = {}

    # -------------------------------------------------------------- reading

    @property
    def connected(self):
        obs = self._obs
        return bool(obs and obs.connected)

    def status(self):
        """{"active","paused","bytes","duration","replay"}, or None."""
        with self._lock:
            return dict(self._status) if self._status and self.connected else None

    def scene(self):
        with self._lock:
            return self._facts["scene"] if self.connected else ""

    def output(self):
        with self._lock:
            return dict(self._facts["output"]) if self.connected and self._facts["output"] else None

    def stats(self):
        with self._lock:
            row = dict(self._stats)
            now = self._clock()
            fresh = {k: v for k, (v, at) in self._levels.items() if now - at < 2.0}
        row["audio"] = fresh or None
        return row

    def watch(self, on):
        """A phone opened or closed the live tiles."""
        with self._lock:
            self._watchers = max(0, self._watchers + (1 if on else -1))
        self._kick.set()

    def call(self, request, data=None):
        obs = self._obs
        if not obs or not obs.connected:
            raise RuntimeError("OBS is not connected.")
        return obs.call(request, data)

    # -------------------------------------------------------------- running

    def start(self, wait=0.0):
        threading.Thread(target=self._loop, name="phone-live", daemon=True).start()
        if wait:
            self._ready.wait(wait)

    def stop(self):
        self._stopped = True
        self._kick.set()

    def _loop(self):
        while not self._stopped:
            if not self.connected:
                self._drop()
                if not self._connect():
                    self._ready.set()
                    self._kick.wait(_RETRY_S)
                    self._kick.clear()
                    continue
            self.sample()
            self._ready.set()
            with self._lock:
                busy = self._watchers > 0 or bool((self._status or {}).get("active"))
            self._kick.wait(_FAST_S if busy else _IDLE_S)
            self._kick.clear()
        self._drop()

    def _connect(self):
        try:
            obs = self._make(self._cfg())
            obs.on_event = self._event
            obs.connect(timeout=2)
            self._obs = obs
            self._facts_at = 0.0
            self._metering = False
            self._on_change()
            return True
        except Exception:
            return False   # OBS closed is ordinary, not worth a log line every 4 s

    def _drop(self):
        obs, self._obs = self._obs, None
        had = False
        with self._lock:
            had = self._status is not None
            self._status = None
            self._stats = {}
            self._rates.clear()
            self._levels.clear()
            self._drop_base = None
        if obs is not None:
            try:
                obs.disconnect()
            except Exception:
                pass
        if had:
            self._on_change()

    def _event(self, kind, data):
        """OBS's receive thread. Must not call OBS from here."""
        if kind == "InputVolumeMeters":
            self._meter(data)
        elif kind in _WAKES:
            self._facts_at = 0.0
            self._kick.set()

    def sample(self):
        """One reading. Also called straight after a command."""
        with self._sampling:
            obs = self._obs
            if obs is None:
                return
            try:
                raw = obs.get_record_status() or {}
            except Exception:
                try:
                    obs.disconnect()
                except Exception:
                    pass
                return
            now = self._clock()
            length = raw.get("outputDuration")
            row = {
                "active": bool(raw.get("outputActive")),
                "paused": bool(raw.get("outputPaused")),
                "bytes": int(raw.get("outputBytes") or 0),
                "duration": max(0.0, float(length) / 1000.0)
                if isinstance(length, (int, float)) and not isinstance(length, bool) else None,
                "replay": _quiet(lambda: bool(obs.get_replay_buffer_status())),
            }
            if now - self._facts_at >= _SLOW_FACTS_S:
                self._facts_at = now
                self._read_facts(obs)
            with self._lock:
                before = self._status or {}
                watched = self._watchers > 0
                self._status = row
            changed = any(before.get(k) != row[k] for k in ("active", "paused", "replay"))
            self._measure(obs, row, now, watched)
            self._set_meters(obs, watched)
            if changed:
                self._on_change()

    def _read_facts(self, obs):
        scene = _quiet(lambda: obs.call("GetCurrentProgramScene")) or {}
        video = _quiet(lambda: obs.call("GetVideoSettings")) or {}
        name = str(scene.get("sceneName") or scene.get("currentProgramSceneName") or "")
        output = None
        if video.get("outputWidth") and video.get("outputHeight"):
            fps = float(video.get("fpsNumerator") or 0) / float(video.get("fpsDenominator") or 1)
            output = {"resolution": "%dx%d" % (video["outputWidth"], video["outputHeight"]),
                      "fps": int(round(fps)), "encoder": _encoder(obs)}
        roles = {}
        inputs = (_quiet(lambda: obs.call("GetInputList")) or {}).get("inputs")
        for item in inputs or []:
            role = audio_role(item)
            if role:
                roles[item.get("inputName")] = role
        with self._lock:
            self._facts = {"scene": name, "output": output}
            self._roles = roles

    def _measure(self, obs, row, now, watched):
        with self._lock:
            if not row["active"]:
                self._rates.clear()
                self._drop_base = None
            elif not row["paused"]:
                if self._rates and row["bytes"] < self._rates[-1][1]:
                    self._rates.clear()     # a new file
                    self._drop_base = None
                self._rates.append((now, row["bytes"]))
                while len(self._rates) > 2 and now - self._rates[0][0] > _RATE_WINDOW_S:
                    self._rates.popleft()
            else:
                self._rates.clear()
            rate = None
            if len(self._rates) >= 2:
                (t0, b0), (t1, b1) = self._rates[0], self._rates[-1]
                if t1 - t0 >= 0.8:
                    rate = round((b1 - b0) * 8 / (t1 - t0) / 1e6, 1)
        raw = _quiet(lambda: obs.call("GetStats")) or {} if watched or row["active"] else {}
        skipped = raw.get("outputSkippedFrames")
        if row["active"] and isinstance(skipped, (int, float)):
            if self._drop_base is None or skipped < self._drop_base:
                self._drop_base = skipped
            dropped = int(skipped - self._drop_base)
        else:
            dropped = None
        fps = raw.get("activeFps")
        gpu = self._gpu() if watched else {}
        with self._lock:
            self._stats = {
                "bitrateMbps": rate,
                "droppedFrames": dropped,
                "captureFps": round(fps) if isinstance(fps, (int, float)) and fps > 0 else None,
                "gpuTempC": gpu.get("temp"),
                "gpuLoad": gpu.get("load"),
                "encoderLoad": gpu.get("encoder"),
                "bytesWritten": row["bytes"] if row["active"] else None,
            }

    # ---------------------------------------------------------------- audio

    def _set_meters(self, obs, on):
        if on == self._metering:
            return
        try:
            obs._ws.send(json.dumps({"op": 3, "d": {
                "eventSubscriptions": _ALL_EVENTS | (_METERS if on else 0)}}))
            self._metering = on
        except Exception:
            pass

    def _meter(self, data):
        now = self._clock()
        best = {}
        for item in data.get("inputs") or []:
            role = self._roles.get(item.get("inputName"))
            if not role:
                continue
            peak = max((ch[1] for ch in item.get("inputLevelsMul") or []
                        if isinstance(ch, list) and len(ch) > 1), default=0.0)
            best[role] = max(best.get(role, 0.0), level(peak))
        with self._lock:
            for role, value in best.items():
                self._levels[role] = (value, now)


def level(mul):
    """A linear peak as 0..1 across the 60 dB the OBS mixer shows."""
    if not mul or mul <= 0:
        return 0.0
    return round(min(1.0, max(0.0, (20 * math.log10(mul) + 60) / 60)), 3)


def audio_role(item):
    """game / mic / chat for the inputs Nebula routes; None for the rest."""
    kind = str(item.get("inputKind") or "")
    name = str(item.get("inputName") or "").lower()
    if "wasapi_input_capture" in kind:
        return "mic"
    if "game_capture" in kind:
        return "game"
    if "wasapi_process_output_capture" in kind:
        if "discord" in name:
            return "chat"
        if any(word in name for word in ("brave", "chrome", "edge", "firefox", "opera", "spotify")):
            return None
        return "game"
    return None


def _encoder(obs):
    def param(category, name):
        row = _quiet(lambda: obs.call("GetProfileParameter", {
            "parameterCategory": category, "parameterName": name})) or {}
        return row.get("parameterValue") or row.get("defaultParameterValue") or ""

    mode = param("Output", "Mode")
    return encoder_label(param("AdvOut" if mode == "Advanced" else "SimpleOutput", "RecEncoder"))


def encoder_label(raw):
    text = str(raw or "").lower()
    if not text or text == "none":
        return ""
    codec = ("AV1" if "av1" in text else "HEVC" if "hevc" in text or "h265" in text
             else "H.264" if "264" in text or text in ("nvenc", "amd", "qsv", "x264") else "")
    maker = ("NVENC" if "nvenc" in text else "AMF" if "amf" in text or "amd" in text
             else "QSV" if "qsv" in text else "x264" if "x264" in text else "")
    if maker == "x264":
        return "x264"
    return " ".join(part for part in (maker, codec) if part)


def read_gpu():
    """nvidia-smi, or {} where there is no NVIDIA driver."""
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=temperature.gpu,utilization.gpu,utilization.encoder",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=2,
            creationflags=0x08000000 if sys.platform == "win32" else 0).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    cells = (out.strip().splitlines() or [""])[0].split(",")
    values = []
    for cell in cells:
        try:
            values.append(int(round(float(cell))))
        except ValueError:
            values.append(None)
    return dict(zip(("temp", "load", "encoder"), values))


def _client(cfg):
    from .obs_client import OBSClient
    return OBSClient(cfg.get("obs_host") or "localhost", int(cfg.get("obs_port") or 4455),
                     cfg.get("obs_password") or "", on_log=lambda _m: None)


def _quiet(fn):
    try:
        return fn()
    except Exception:
        return None
