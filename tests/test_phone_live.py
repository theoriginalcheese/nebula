"""Live numbers, commands and sign-in for the phone, against fakes.

Never touches the machine's real OBS, Nebula or tailnet.
"""
import http.client
import json
import os
import socket
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from obsauto import mobile_agent, phone_commands, phone_live
from obsauto.mobile_agent import Link, serve_mock
from obsauto.mobile_real import RealStudio
from obsauto.phone_state import DiskSnapshot

results = []
TOKEN = "test-token-0123456789"


def check(name, passed, detail=""):
    results.append((name, bool(passed), detail))


class FakeObs:
    def __init__(self):
        self.connected = False
        self.on_event = None
        self.row = {"outputActive": True, "outputPaused": False, "outputBytes": 0,
                    "outputDuration": 0}
        self.replay = True
        self.skipped = 7
        self.calls = []
        self.sent = []
        self._ws = self

    def send(self, text):
        self.sent.append(json.loads(text))

    def connect(self, timeout=None):
        self.connected = True

    def disconnect(self):
        self.connected = False

    def get_record_status(self):
        return dict(self.row)

    def get_replay_buffer_status(self):
        return self.replay

    def call(self, request, data=None):
        self.calls.append(request)
        if request == "GetStats":
            return {"activeFps": 59.94, "outputSkippedFrames": self.skipped}
        if request == "GetVideoSettings":
            return {"outputWidth": 2560, "outputHeight": 1440,
                    "fpsNumerator": 60000, "fpsDenominator": 1001}
        if request == "GetCurrentProgramScene":
            return {"sceneName": "Game"}
        if request == "GetInputList":
            return {"inputs": [
                {"inputName": "Mic/Aux", "inputKind": "wasapi_input_capture"},
                {"inputName": "Game Capture", "inputKind": "game_capture"},
                {"inputName": "discord", "inputKind": "wasapi_process_output_capture"},
                {"inputName": "Brave", "inputKind": "wasapi_process_output_capture"}]}
        if request == "GetProfileParameter":
            return {"parameterValue": {"Mode": "Simple"}.get(
                data["parameterName"], "nvenc_hevc")}
        if request == "PauseRecord":
            self.row["outputPaused"] = True
        elif request == "ResumeRecord":
            self.row["outputPaused"] = False
        elif request == "StopRecord":
            self.row.update(outputActive=False, outputPaused=False)
        return {}


# ====================================================================== live numbers
now = [1000.0]
obs = FakeObs()
changes = []
live = phone_live.LiveObs(lambda: {}, on_change=lambda: changes.append(1), client=lambda _c: obs,
                          clock=lambda: now[0],
                          gpu=lambda: {"temp": 61, "load": 80, "encoder": 12})
check("nothing is reported before OBS answers",
      live.status() is None and live.stats() == {"audio": None})
live._connect()
live.watch(True)
live.sample()
check("one sample is not a bitrate", live.stats()["bitrateMbps"] is None)
for _ in range(3):
    now[0] += 1
    obs.row["outputBytes"] += 5_000_000
    obs.row["outputDuration"] += 1000
    obs.skipped += 1
    live.sample()
row = live.stats()
check("bitrate is measured from the file's growth", row["bitrateMbps"] == 40.0, row)
check("dropped frames count from when we started looking", row["droppedFrames"] == 3, row)
check("capture fps and GPU are measured",
      (row["captureFps"], row["gpuTempC"], row["gpuLoad"], row["encoderLoad"]) == (60, 61, 80, 12), row)
check("scene and output come from OBS",
      live.scene() == "Game" and live.output() == {
          "resolution": "2560x1440", "fps": 60, "encoder": "NVENC HEVC"}, live.output())
check("volume meters are asked for only while watched",
      obs.sent and obs.sent[-1]["d"]["eventSubscriptions"] & (1 << 16))
live._event("InputVolumeMeters", {"inputs": [
    {"inputName": "Mic/Aux", "inputLevelsMul": [[0.05, 0.1, 0.1]]},
    {"inputName": "Game Capture", "inputLevelsMul": [[0.5, 1.0, 1.0], [0.1, 0.2, 0.2]]},
    {"inputName": "Brave", "inputLevelsMul": [[1.0, 1.0, 1.0]]}]})
check("levels are dB scaled and only for routed inputs",
      live.stats()["audio"] == {"mic": 0.667, "game": 1.0}, live.stats()["audio"])
now[0] += 5
check("a level nobody refreshed goes unknown", live.stats()["audio"] is None)
live.watch(False)
live.sample()
check("closing the tiles turns the meters off", obs.sent[-1]["d"]["eventSubscriptions"] == 2047)
before = len(changes)
obs.row["outputPaused"] = True
live.sample()
check("a pause made at the PC is announced", len(changes) == before + 1)
check("a paused recording has no bitrate", live.stats()["bitrateMbps"] is None)
obs.connected = False
check("a lost OBS reports nothing", live.status() is None and live.scene() == "" and live.output() is None)
check("no signal is level 0", phone_live.level(0) == 0.0 and phone_live.level(1) == 1.0)
check("encoder names", [phone_live.encoder_label(x) for x in (
    "obs_nvenc_av1_tex", "jim_hevc_nvenc", "x264", "obs_x264", "h264_texture_amf", "none")]
    == ["NVENC AV1", "NVENC HEVC", "x264", "x264", "AMF H.264", ""])

# ====================================================================== token
with tempfile.TemporaryDirectory() as root:
    saved = os.environ.pop("NEBULA_MOBILE_TOKEN", None)
    first = phone_commands.device_token({}, root)
    check("a random token is made once and kept",
          len(first) >= 24 and phone_commands.device_token({}, root) == first)
    check("the config token wins", phone_commands.device_token({"phone_agent_token": " abc "}, root) == "abc")
    if saved is not None:
        os.environ["NEBULA_MOBILE_TOKEN"] = saved
check("bearer check refuses near misses",
      phone_commands.bearer_ok("Bearer " + TOKEN, TOKEN)
      and not any(phone_commands.bearer_ok(h, TOKEN) for h in (
          None, "", TOKEN, "Bearer ", "Bearer x" + TOKEN, "Bearer \u00e9")))
check("an empty token authorises nobody", not phone_commands.bearer_ok("Bearer ", ""))

# ====================================================================== the loopback door
ran = []
server = phone_commands.CommandServer(
    lambda action: ran.append(action) or {"ok": True, "outcome": "done", "problem": None}, TOKEN, port=0)
port = server.start()
check("a verb reaches Nebula", phone_commands.send("pause", TOKEN, port=port).get("outcome") == "done"
      and ran == ["pause"])
check("a wrong token does not", phone_commands.send("pause", "nope", port=port)["problem"] == "unauthorised"
      and ran == ["pause"])
check("an unknown verb does not", "problem" in phone_commands.send("delete", TOKEN, port=port)
      and ran == ["pause"])
server.stop()
try:
    phone_commands.send("pause", TOKEN, port=port)
    check("a closed door says Nebula is not running", False)
except phone_commands.NotRunning:
    check("a closed door says Nebula is not running", True)


# ====================================================================== commands through the agent
def not_running(_action, _token):
    raise phone_commands.NotRunning("closed")


with tempfile.TemporaryDirectory() as root:
    os.makedirs(os.path.join(root, "recordings"))
    with open(os.path.join(root, "config.json"), "w", encoding="utf-8") as fh:
        json.dump({"recording_root": os.path.join(root, "recordings"), "sync_folder": ""}, fh)
    obs = FakeObs()
    obs.row.update(outputBytes=10, outputDuration=60_000)
    live = phone_live.LiveObs(lambda: {}, client=lambda _c: obs, gpu=lambda: {})
    live._connect()
    live.sample()
    alive = [False]
    agent = RealStudio(TOKEN, disk=DiskSnapshot(root=root), foreground=lambda: None,
                       tailscale_status=lambda: {}, live=live, send=not_running,
                       nebula_running=lambda: alive[0])

    def say(kind, data=None, link=None):
        return agent.handle({"type": kind, "id": "t", "data": data or {}}, link or phone)

    phone, other = Link(), Link()
    say("hello", {"deviceToken": TOKEN})
    check("one phone's hello does not sign in another socket",
          say("session.pause", link=other)[0]["type"] == "error" and not obs.row["outputPaused"])
    out = say("session.pause")
    check("with Nebula closed, pause goes to OBS and the reply is what OBS says",
          out[0]["type"] == "ack" and obs.row["outputPaused"]
          and out[1]["data"]["state"] == "paused", out)
    out = say("session.start")
    check("with Nebula closed, nothing can start", out[0]["type"] == "error", out)
    alive[0] = True
    out = say("session.resume")
    check("a Nebula too old to answer is never bypassed",
          out[0]["type"] == "error" and "Restart Nebula" in out[0]["data"]["message"]
          and obs.row["outputPaused"], out)
    alive[0] = False
    say("session.resume")
    out = say("session.stop", {"startedAt": "2020-01-01T00:00:00Z"})
    check("stop for another recording is refused",
          out[0]["data"].get("code") == "stale" and obs.row["outputActive"], out)
    out = say("session.mark")
    with open(os.path.join(root, "sessions.jsonl"), encoding="utf-8") as fh:
        lines = [json.loads(line) for line in fh]
    check("a mark is written to the session log and to OBS",
          out[0]["type"] == "ack" and lines[-1]["type"] == "mark"
          and "CreateRecordChapter" in obs.calls, out)

    heard = []
    agent._send = lambda action, token: heard.append((action, token)) or {"outcome": "ok"}
    say("session.pause")
    check("with Nebula open the verb is handed over, not sent to OBS",
          heard == [("pause", TOKEN)] and not obs.row["outputPaused"])

    say("hello", {"deviceToken": TOKEN}, other)
    say("stats.subscribe")
    check("live tiles belong to the socket that asked",
          agent.stats_tick(phone) and agent.stats_tick(other) is None)

    stop, port = serve_mock(agent)

    def http_call(method, path, token=TOKEN):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        conn.request(method, path, headers={"Authorization": "Bearer " + token} if token else {})
        reply = conn.getresponse()
        body = reply.read()
        conn.close()
        return reply.status, body

    for path in ("/v1/widget", "/thumbs/clip-000000000000.jpg", "/files/clip/clip-000000000000"):
        check("%s needs the token" % path,
              http_call("GET", path, None)[0] == 401 and http_call("GET", path, "wrong")[0] == 401)
    code, body = http_call("GET", "/v1/widget")
    view = json.loads(body)
    check("the widget view has the live session",
          code == 200 and view["obs"] is True and view["session"]["state"] == "recording"
          and len(view["week"]) == 7, view)
    check("the widget view names no file or address",
          root.replace("\\", "/") not in body.decode() and "100.64" not in body.decode())
    heard.clear()
    code, body = http_call("POST", "/v1/command/session.pause")
    check("a widget button reaches Nebula", code == 200 and heard == [("pause", TOKEN)], body)
    check("stop is not offered to widgets",
          http_call("POST", "/v1/command/session.stop")[0] == 404 and len(heard) == 1)
    check("nor is anything else",
          http_call("POST", "/v1/command/clip.trash")[0] == 404)
    check("a command cannot be a GET", http_call("GET", "/v1/command/session.pause")[0] == 404)
    agent._send = lambda *_a: {"problem": "Nothing is recording."}
    code, body = http_call("POST", "/v1/command/session.pause")
    check("a refusal reaches the widget in words",
          code == 409 and json.loads(body)["problem"] == "Nothing is recording.", body)

    from websocket import create_connection
    sock = create_connection("ws://127.0.0.1:%d/nebula" % port, timeout=8)
    sock.send(json.dumps({"type": "hello", "id": "1", "data": {"deviceToken": TOKEN}}))
    sock.recv(), sock.recv()
    time.sleep(1.2)
    obs.row["outputPaused"] = True
    agent._live.sample()
    agent.wake_links()
    began, state = time.monotonic(), None
    while time.monotonic() - began < 6 and state != "paused":
        message = json.loads(sock.recv())
        if message["type"] == "session":
            state = message["data"]["state"]
    check("a pause at the PC is pushed to the phone at once",
          state == "paused" and time.monotonic() - began < 1.5, time.monotonic() - began)
    sock.close()
    check("the running build is readable without the token",
          mobile_agent._running_build("127.0.0.1", port) == mobile_agent.build_stamp())
    stop.set()
with socket.socket() as probe:
    probe.bind(("127.0.0.1", 0))
    free = probe.getsockname()[1]
check("no listener reads as none", mobile_agent._running_build("127.0.0.1", free) is None)

# ====================================================================== the host's side
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "spike"))
import host as host_mod  # noqa: E402


class HostObs:
    connected = True

    def __init__(self):
        self.active, self.paused, self.calls = True, True, []

    def get_record_status(self):
        return {"outputActive": self.active, "outputPaused": self.paused}

    def __getattr__(self, name):
        def call(*_a, **_k):
            self.calls.append(name)
            return {}
        return call


host = host_mod.NebulaHost.__new__(host_mod.NebulaHost)
host.obs = HostObs()
host.replay = host.monitor = None
host._transport_busy = False
host._log = lambda *_a: None
host.call_soon = lambda fn: threading.Thread(target=fn, daemon=True).start()


def finished(_result):
    host._transport_busy = False


host._transport_done = finished
out = host.remote_command("pause")
check("pausing a paused recording does not resume it",
      out["problem"] == "The recording is already paused." and host.obs.calls == [], (out, host.obs.calls))
host.obs.active = False
host.obs.paused = False
time.sleep(0.1)
check("stopping nothing stops nothing",
      host.remote_command("stop")["problem"] == "Nothing is recording." and host.obs.calls == [])
host._transport_busy = True
check("a busy Nebula says so", "busy" in host.remote_command("stop")["problem"])
check("replay without a buffer says so", "isn't running" in host.remote_command("replay")["problem"])

passed_all = all(ok for _, ok, _ in results)
for name, ok, detail in results:
    print("%s  %-62s %s" % ("PASS" if ok else "FAIL", name, detail if not ok else ""))
print("\n%s (%d checks)" % ("ALL PASS" if passed_all else "FAILURES PRESENT", len(results)))
sys.exit(0 if passed_all else 1)
