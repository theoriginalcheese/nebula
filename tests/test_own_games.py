"""Each person sees their own games, though everybody pulls the same shared list."""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "spike")]

import app as app_mod  # noqa: E402
from obsauto import config, game_art, session_log, steam_scanner  # noqa: E402

fails = 0


def check(name, ok):
    global fails
    fails += not ok
    print("%s  %s" % ("PASS" if ok else "FAIL", name))


class FakeClassifier:
    import threading
    _lock = threading.RLock()
    _pending_manual = {}

    def snapshot(self):
        def game(name, source="shared"):
            return {"display_name": name, "source": source}
        return {"games": {"cs2.exe": game("Counter-Strike 2"), "boneworks.exe": game("BONEWORKS"),
                          "osu!.exe": game("osu!"), "mine.exe": game("My Game", "manual")},
                "non_games": {}}


def own_games():
    api = app_mod.Api.__new__(app_mod.Api)
    api.cfg, api._classifier, api._gamesync = {}, FakeClassifier(), None
    api._clips_cache, api._clips_root = [], ""
    api._icon_url = lambda *a: ""
    steam_scanner.scan_app_manifests = lambda: {
        "csgo": {"appid": "730", "name": "Counter-Strike 2", "last_played": 500}}
    session_log.read = lambda *a, **k: [{"type": "rec_start", "game": "osu!", "ts": 900.5}]
    return api


def main():
    api = own_games()
    games = {g["name"]: g for g in api._build_games()["games"]}
    check("a game installed through Steam is theirs", games["Counter-Strike 2"]["mine"])
    check("a game played here is theirs", games["osu!"]["mine"])
    check("a game they added is theirs", games["My Game"]["mine"])
    check("a game only on the shared list isn't", not games["BONEWORKS"]["mine"])
    check("last played comes through", games["osu!"]["played"] == 900)
    with tempfile.TemporaryDirectory() as d:
        wanted = [row[0] for row in api._art_wanted(d)]
    check("no picture is fetched for it either", sorted(wanted) == ["Counter-Strike 2", "My Game", "osu!"])

    # Everything the pages load has to be packed into Nebula.exe.
    import re
    web = os.path.join(ROOT, "spike", "web")
    spec = open(os.path.join(ROOT, "nebula-v4.spec"), encoding="utf-8").read()
    missing = set()
    for page in ("index", "toast", "overlay", "update", "dial"):
        text = open(os.path.join(web, page + ".html"), encoding="utf-8").read()
        for name in [page + ".html"] + re.findall(r'(?:src|href)="([\w.-]+\.(?:js|css|png|webp|gif))"', text):
            if '"%s"' % name not in spec:
                missing.add(name)
    check("every page is in the exe %s" % (sorted(missing) or ""), not missing)

    known = game_art._known
    check("CS2 is found by its program name", known(game_art._STEAM_IDS, ("x", "cs2.exe")) == "730")
    check("osu! has its own picture", bool(known(game_art._OWN_SITES, ("osu!",))))

    with tempfile.TemporaryDirectory() as d:
        config.CONFIG_FILE = os.path.join(d, "config.json")
        check("Remote is off for a new user", config.load_config()["remote_page"] is False)
        for host, shown in (("", False), ("my-pc", True)):
            config.save_config({"moonlight_host": host})
            check("an old config with host %r shows Remote: %s" % (host, shown),
                  config.load_config()["remote_page"] is shown)
        config.save_config({"moonlight_host": "my-pc", "remote_page": False})
        check("turning it off sticks", config.load_config()["remote_page"] is False)
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(main())
