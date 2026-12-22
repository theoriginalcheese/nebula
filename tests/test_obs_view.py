"""The OBS view follows OBS when it changes scene by itself (idle to recording)."""
import os
import sys
import threading

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "spike")]

import host as host_mod  # noqa: E402


class FakeOBS:
    connected = True
    scene = "Nebula Idle"

    def get_current_program_scene(self):
        return self.scene

    def get_source_screenshot(self, name, **_kw):
        return "data:image/jpg;" + name


def main():
    h = host_mod.NebulaHost.__new__(host_mod.NebulaHost)
    h.obs, h._state_lock = FakeOBS(), threading.RLock()
    h._preview_live = h._visible = True
    h._quiet = False
    h._scene_name = h._preview_uri = ""
    h._preview_still_seq, h._preview_last_fetch = 0, 0.0
    h._refresh_preview_still()
    first = h._preview_uri
    h.obs.scene, h._preview_last_fetch = "Scene", 0.0
    h._refresh_preview_still()
    ok = first.endswith("Nebula Idle") and h._preview_uri.endswith(";Scene")
    print("%s  the picture follows OBS's scene" % ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
