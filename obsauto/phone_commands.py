"""How a recording command from the phone reaches the running Nebula.

The phone talks to the detached agent on 8770. That process must not press
OBS's buttons itself while Nebula is open: the monitor would see a stop it was
not told about, decide the game is still there, and start another recording.
So Nebula listens on loopback, the agent posts the verb there, and the verb
runs through `NebulaHost._transport`, the same path as the card's own buttons.

Loopback only, bearer token on every request, POST only, five verbs. The
tailnet surface in `phone_agent.py` stays read-only.
"""
import hmac
import json
import os
import secrets
import threading
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .app_log import log_to_file

PORT = 8771
ACTIONS = ("start", "pause", "resume", "stop", "replay")
TOKEN_FILE = "phone_token.txt"
MUTEX = "Nebula.SingleInstance"


class NotRunning(Exception):
    """Nothing is listening on the loopback port."""


def device_token(cfg, folder=None):
    """The token the phone pairs with. Never a value that is in the source.

    `phone_agent_token` from config.json when set, so one token serves both
    phone surfaces; otherwise a random one kept beside the other state files.
    """
    token = os.environ.get("NEBULA_MOBILE_TOKEN") or str(
        (cfg or {}).get("phone_agent_token") or "").strip()
    if token:
        return token
    if folder is None:
        from .paths import APP_DIR
        folder = APP_DIR
    path = os.path.join(folder, TOKEN_FILE)
    try:
        with open(path, encoding="utf-8") as fh:
            token = fh.read().strip()
    except OSError:
        token = ""
    if len(token) >= 16:
        return token
    token = secrets.token_urlsafe(24)
    try:
        # Nebula and the agent can both be first. Whoever creates it wins.
        with open(path, "x", encoding="utf-8") as fh:
            fh.write(token)
    except FileExistsError:
        with open(path, encoding="utf-8") as fh:
            token = fh.read().strip() or token
    return token


def bearer_ok(header, token):
    if not token or not isinstance(header, str) or not header.startswith("Bearer "):
        return False
    return hmac.compare_digest(header[7:].strip().encode("utf-8"), token.encode("utf-8"))


def nebula_running():
    """True when a Nebula holds the single-instance mutex, elevated or not."""
    if os.name != "nt":
        return False
    import ctypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenMutexW.restype = ctypes.c_void_p
    handle = kernel32.OpenMutexW(0x00100000, False, MUTEX)  # SYNCHRONIZE
    if handle:
        kernel32.CloseHandle(ctypes.c_void_p(handle))
        return True
    return ctypes.get_last_error() == 5  # exists, owned by an elevated Nebula


def send(action, token, port=PORT, timeout=9.0):
    """Ask the running Nebula to do `action`. Returns its result dict."""
    conn = HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        try:
            conn.connect()
        except OSError as exc:
            raise NotRunning(str(exc)) from exc
        conn.request("POST", "/command", body=json.dumps({"action": action}),
                     headers={"Authorization": "Bearer " + token,
                              "Content-Type": "application/json"})
        reply = conn.getresponse()
        body = json.loads(reply.read().decode("utf-8") or "{}")
        if reply.status != 200 and "problem" not in body:
            body["problem"] = "Nebula refused that (%d)." % reply.status
        return body
    finally:
        conn.close()


class CommandServer:
    """Nebula's end. `run(action)` returns {"ok", "outcome", "problem"}."""

    def __init__(self, run, token, port=PORT):
        self._run = run
        self._token = token
        self._port = port
        self._server = None

    def start(self):
        try:
            self._server = ThreadingHTTPServer(("127.0.0.1", self._port),
                                               _handler(self._run, self._token))
        except OSError as exc:
            log_to_file("[PHONE] command port %d: %s" % (self._port, exc))
            return None
        self._server.daemon_threads = True
        threading.Thread(target=self._server.serve_forever, name="phone-commands",
                         daemon=True).start()
        return self._server.server_address[1]

    def stop(self):
        server, self._server = self._server, None
        if server is not None:
            server.shutdown()
            server.server_close()


def _handler(run, token):
    class Handler(BaseHTTPRequestHandler):
        timeout = 10

        def log_message(self, *_args):
            pass

        def _send(self, code, payload):
            body = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):  # noqa: N802
            if not bearer_ok(self.headers.get("Authorization"), token):
                self._send(401, {"ok": False, "problem": "unauthorised"})
                return
            try:
                size = min(int(self.headers.get("Content-Length") or 0), 4096)
                action = json.loads(self.rfile.read(size) or b"{}").get("action")
            except (ValueError, AttributeError):
                action = None
            if self.path != "/command" or action not in ACTIONS:
                self._send(400, {"ok": False, "problem": "Unknown command."})
                return
            try:
                self._send(200, run(action))
            except Exception as exc:
                log_to_file("[PHONE] command %s failed: %s" % (action, exc))
                self._send(500, {"ok": False, "problem": "Nebula could not do that."})

    return Handler
