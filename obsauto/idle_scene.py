"""OBS idle scene: show the paper town while nothing is being recorded.

When no game is being recorded (or buffered) and no recording is open, OBS
switches to the idle scene at once, so the desktop underneath is not left on
show. The moment a game turns up,
or anything calls StartRecord, OBS goes back to the scene recordings use.

That scene is remembered (``idle_scene_record_scene`` in config), because OBS
restarts on whatever scene it last showed. While the idle scene is up,
``OBSClient.get_current_program_scene`` answers with the recording scene, so
Game Capture, audio captures and profiles keep working on the real scene.

The idle scene is created once if it is missing: one Browser source pointing
at ``obs/nebula-obs-idle.html`` next to Nebula. A scene that already exists is
never rebuilt, so you can restyle it in OBS. The town page is still copied
when it changes, and the Browser source is kept at 30 fps and unloaded when
hidden. The page draws the source size, so Windows scaling does not raster
extra pixels that OBS would throw away.

``GapTown`` covers the other empty picture: a Discord call keeps the file
open after the game closes, and the closed game's window records as black.
The town then shows as a layer inside the recording scene. OBS does not
switch scene for it, because the mic and Discord sources live in that scene.
"""
import hashlib
import os
import shutil
import sys
import threading
import time

from .paths import APP_DIR

SOURCE_NAME = "Nebula Idle Scene"
HTML_NAME = "nebula-obs-idle.html"
GAP_SOURCE_NAME = "Nebula Town (between games)"
GAP_HTML_NAME = "nebula-obs-gap.html"
# A game that relaunches itself is back within a second or two.
GAP_DELAY_S = 2.0
_CAPTION_DEFAULT = ":'Not recording'"
# OBS's Browser source defaults to 30 fps when fps_custom is off. Pin it so a
# later OBS default cannot lift the town back to the canvas refresh rate.
BROWSER_FPS = 30


def browser_settings(path):
    """Browser-source settings for the idle and gap towns.

    shutdown=True unloads the page when OBS is not showing it, so a hidden
    gap town (and the idle town during a recording) spends no CPU. The
    town stays 1920×1080 at 30 fps, with the original shadows and MSAA.
    """
    return {
        "is_local_file": True,
        "local_file": path.replace("\\", "/"),
        "width": 1920,
        "height": 1080,
        "fps": BROWSER_FPS,
        "fps_custom": True,
        "reroute_audio": False,
        "shutdown": True,
        "restart_when_active": False,
    }


def _tune_browser(obs, name, path, log=lambda msg: None):
    """Point an existing Browser source at the current page and pinned settings."""
    wanted = browser_settings(path)
    try:
        current = {}
        getter = getattr(obs, "get_input_settings", None)
        if getter:
            current = getter(name) or {}
        else:
            payload = obs.call("GetInputSettings", {"inputName": name}) or {}
            current = payload.get("inputSettings") or {}
    except Exception:
        current = {}
    changed = any(current.get(key) != wanted[key] for key in wanted)
    if not changed:
        return False
    try:
        setter = getattr(obs, "set_input_settings", None)
        if setter:
            setter(name, wanted, overlay=True)
        else:
            obs.call("SetInputSettings", {
                "inputName": name,
                "inputSettings": wanted,
                "overlay": True,
            })
        try:
            obs.call("PressInputPropertiesButton", {
                "inputName": name,
                "propertyName": "refreshnocache",
            })
        except Exception:
            pass
        log("[Idle scene] Browser source '%s' now unloads when hidden." % name)
        return True
    except Exception as exc:
        log("[Idle scene] Couldn't update '%s': %s" % (name, exc))
        return False


def bundled_html():
    """Where the page ships: spike/web in the checkout, or the frozen bundle."""
    base = getattr(sys, "_MEIPASS", None) or os.path.dirname(
        os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, "spike", "web", "obs-idle.html")


def installed_html():
    """A stable path for OBS. The frozen bundle unpacks somewhere new each run."""
    return os.path.join(APP_DIR, "obs", HTML_NAME)


def _digest(path):
    try:
        with open(path, "rb") as fh:
            return hashlib.sha256(fh.read()).hexdigest()
    except OSError:
        return None


def install_html(log=lambda msg: None):
    """Copy the page next to Nebula when it is missing or out of date."""
    src, dst = bundled_html(), installed_html()
    if not os.path.exists(src):
        log("[Idle scene] The idle page is missing from this build: %s" % src)
        return dst if os.path.exists(dst) else None
    if _digest(src) != _digest(dst):
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copyfile(src, dst)
    return dst


def gap_page(page):
    """The town without its "Not recording" caption: here a file is open."""
    return page.replace(_CAPTION_DEFAULT, ":''", 1)


def install_gap_html(log=lambda msg: None):
    """Write the caption-free page next to the idle one. None if it can't."""
    dst = os.path.join(APP_DIR, "obs", GAP_HTML_NAME)
    try:
        with open(bundled_html(), encoding="utf-8", newline="") as fh:
            page = gap_page(fh.read())
        current = None
        if os.path.exists(dst):
            with open(dst, encoding="utf-8", newline="") as fh:
                current = fh.read()
        if current != page:
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            with open(dst, "w", encoding="utf-8", newline="") as fh:
                fh.write(page)
    except OSError as exc:
        log("[Idle scene] Couldn't write the between-games page: %s" % exc)
        return dst if os.path.exists(dst) else None
    return dst


class GapTown:
    """The town as a layer over a closed game while a call keeps the file open."""

    def __init__(self, obs, config, log=lambda msg: None,
                 clock=time.monotonic, install=install_gap_html):
        self.obs = obs
        self.config = config
        self.log = log
        self._clock = clock
        self._install = install
        self._item = None    # (scene, item id) once found or created
        self._shown = False
        self._gone_since = None
        self._last_error = None
        self._checked_off = False
        # The monitor loop and the host thread (Quit, Pause) both hide it.
        self._lock = threading.RLock()

    def reset(self):
        """After a reconnect: OBS may have restarted, so look again."""
        with self._lock:
            self._item = None
            self._shown = False
            self._gone_since = None
            self._checked_off = False

    def _find(self, scene):
        for item in self.obs.get_scene_item_list(scene) or []:
            if item.get("sourceName") == GAP_SOURCE_NAME:
                return item
        return None

    def _ensure(self, create=True):
        """Find the layer in the recording scene, or add it hidden, on top."""
        scene = self.obs.get_current_program_scene()
        if not scene:
            return False
        if self._item is not None and self._item[0] == scene:
            return True
        item = self._find(scene)
        if not create and item is None:
            return False
        # Written every run, so a newer town reaches a layer made earlier.
        path = self._install(self.log) if create else None
        if item is not None and path:
            _tune_browser(self.obs, GAP_SOURCE_NAME, path, self.log)
        if item is None:
            if not path:
                return False
            try:
                self.obs.call("CreateInput", {
                    "sceneName": scene,
                    "inputName": GAP_SOURCE_NAME,
                    "inputKind": "browser_source",
                    "inputSettings": browser_settings(path),
                    "sceneItemEnabled": False,
                })
            except Exception:
                # The source already exists, in another scene: reuse it.
                self.obs.call("CreateSceneItem", {
                    "sceneName": scene, "sourceName": GAP_SOURCE_NAME,
                    "sceneItemEnabled": False,
                })
            item = self._find(scene)
            if item is None:
                return False
            self.log("[Idle scene] Added '%s' to '%s', hidden."
                     % (GAP_SOURCE_NAME, scene))
        self._item = (scene, item.get("sceneItemId"))
        # Left on by a run that was killed: hide() has to know.
        self._shown = bool(item.get("sceneItemEnabled"))
        return True

    def _set(self, on):
        scene, item_id = self._item
        try:
            self.obs.set_scene_item_enabled(scene, item_id, on)
        except Exception:
            # Deleted or replaced in OBS: look it up again next time.
            self._item = None
            raise
        self._shown = on

    def hide(self):
        with self._lock:
            self._gone_since = None
            if self._shown and self._item is not None:
                self._set(False)

    def tick(self, recording, game_gone, in_call):
        """Run once per monitor loop.

        Shows only while a call holds an open file with no game. Once up it
        stays until a game is back or the file closes, so the seconds between
        hanging up and the stop are not black.
        """
        try:
            with self._lock:
                if not self.config.get("idle_scene_enabled", True):
                    # Look once for a layer a killed run left on.
                    if self._item is None and not self._checked_off:
                        self._ensure(create=False)
                    self._checked_off = True
                    self.hide()
                    return
                self._checked_off = False
                if self._item is None and not self._ensure():
                    return
                if not (recording and game_gone):
                    self.hide()
                    return
                if self._shown:
                    return
                if not in_call:
                    self._gone_since = None
                    return
                now = self._clock()
                if self._gone_since is None:
                    self._gone_since = now
                if now - self._gone_since < GAP_DELAY_S:
                    return
                if self._ensure() and not self._shown:
                    self._set(True)
                    self.log("[Idle scene] The game closed mid-call: the "
                             "recording shows the town.")
            self._last_error = None
        except Exception as exc:
            if str(exc) != self._last_error:
                self._last_error = str(exc)
                self.log("[Idle scene] Between-games town failed: %s" % exc)


def _save_config(config):
    # Looked up at call time, so tests that stub config.save_config also
    # stub it here and never write the real config.json.
    from . import config as config_module
    config_module.save_config(config)


class IdleScene:
    def __init__(self, obs, config, log=lambda msg: None, save=_save_config):
        self.obs = obs
        self.config = config
        self.log = log
        self._save = save
        self._ensured = False
        self._warned = False
        self._checked_off = False
        # Every name the idle scene has had this run: a scene renamed in
        # Settings while it is showing is still the idle picture.
        self._idle_names = set()
        # The monitor loop and the host thread (manual Record) both switch.
        self._lock = threading.RLock()
        self.attach()

    # ---- settings ----
    @property
    def enabled(self):
        return bool(self.config.get("idle_scene_enabled", True))

    @property
    def name(self):
        return (self.config.get("idle_scene_name") or "Nebula Idle").strip()

    def attach(self):
        """Tell the client about the idle scene so lookups and starts use it."""
        self._idle_names.add(self.name)
        try:
            self.obs.idle_scene_name = self.name if self.enabled else None
            self.obs.record_scene_name = (
                self.config.get("idle_scene_record_scene") or None)
            self.obs.before_start_record = self.to_record
        except AttributeError:  # a stand-in client without attributes
            pass

    def _is_idle(self, scene):
        return bool(scene) and (scene == self.name or scene in self._idle_names)

    # ---- OBS helpers ----
    def _raw(self):
        getter = getattr(self.obs, "get_program_scene_raw", None)
        if getter is None:
            getter = self.obs.get_current_program_scene
        return getter() or ""

    def _scene_names(self):
        payload = self.obs.call("GetSceneList") or {}
        return [s.get("sceneName") for s in payload.get("scenes") or []
                if s.get("sceneName")]

    def _switch(self, scene):
        self.obs.call("SetCurrentProgramScene", {"sceneName": scene})

    def _remember(self, scene):
        if not scene or self._is_idle(scene):
            return
        self.obs.record_scene_name = scene
        if self.config.get("idle_scene_record_scene") != scene:
            self.config["idle_scene_record_scene"] = scene
            try:
                self._save(self.config)
            except Exception as exc:
                self.log("[Idle scene] Couldn't save the recording scene: %s" % exc)

    def reset(self):
        """Call after a reconnect: OBS may have restarted without the scene."""
        self._ensured = False
        self._checked_off = False

    def ensure(self):
        """Create the idle scene and its Browser source if the scene is missing."""
        if self._ensured or not self.enabled:
            return
        with self._lock:
            self._ensured = True
            name = self.name
            try:
                names = self._scene_names()
                others = [n for n in names if not self._is_idle(n)]
                if not self.obs.record_scene_name and others:
                    current = self._raw()
                    self._remember(current if current in others else others[0])
                path = install_html(self.log)
                if name in names:
                    # The scene stays as it is. The page and the pinned
                    # Browser-source flags still have to reach an old install.
                    if path:
                        _tune_browser(self.obs, SOURCE_NAME, path, self.log)
                    return
                if not path:
                    return
                self.obs.call("CreateScene", {"sceneName": name})
                self.obs.call("CreateInput", {
                    "sceneName": name,
                    "inputName": SOURCE_NAME,
                    "inputKind": "browser_source",
                    "inputSettings": browser_settings(path),
                    "sceneItemEnabled": True,
                })
                self.log("[Idle scene] Added the '%s' scene to OBS. Nothing else "
                         "was changed." % name)
            except Exception as exc:
                self.log("[Idle scene] Couldn't set up the idle scene: %s" % exc)

    # ---- switching ----
    def to_record(self):
        """Put the recording scene back if the idle scene is showing.

        Also safe with the feature off: OBS may still be on the idle scene
        from a run that quit while idle.
        """
        with self._lock:
            raw = self._raw()
            if not self._is_idle(raw):
                self._remember(raw)
                return False
            target = self.obs.record_scene_name
            if not target or self._is_idle(target):
                others = [n for n in self._scene_names() if not self._is_idle(n)]
                target = others[0] if others else None
            if not target:
                return False
            self._switch(target)
            self.log("[Idle scene] Back to '%s'." % target)
            return True

    def tick(self, want_idle):
        """Run once per monitor loop. ``want_idle``: nothing recording or found."""
        try:
            if not self.enabled:
                # Switched off in Settings, or off since a run that quit on
                # the idle scene: leave it once, then stay out of the way.
                if self.obs.idle_scene_name or not self._checked_off:
                    self.to_record()
                    self._checked_off = True
                    self.obs.idle_scene_name = None
                return
            self._checked_off = False
            if self.obs.idle_scene_name != self.name:
                self.attach()
            self.ensure()
            if not want_idle:
                self.to_record()
                return
            with self._lock:
                raw = self._raw()
                if raw == self.name:
                    return
                if self.name not in self._scene_names():
                    return
                self._remember(raw)
                self._switch(self.name)
            self.log("[Idle scene] Nothing is recording: OBS shows '%s'." % self.name)
        except Exception as exc:
            if not self._warned:
                self._warned = True
                self.log("[Idle scene] Switching failed: %s" % exc)
