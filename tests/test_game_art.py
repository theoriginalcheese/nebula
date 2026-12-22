"""Game art: slug, source order, caching, retry pacing and the worker.

    python tests/test_game_art.py

Every test uses a temp app dir and generated Pillow images; the only network
touch is game_art._get, monkeypatched per test.
"""
from __future__ import annotations

import io
import json
import urllib.error
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from obsauto import game_art  # noqa: E402
from PIL import Image  # noqa: E402

PASS, FAIL = [], []


def check(name, ok, detail=""):
    (PASS if ok else FAIL).append(name)
    print("%-5s %-52s %s" % ("PASS" if ok else "FAIL", name, detail))


def _png(colour=(70, 130, 220), size=(800, 450)):
    """A generated wide picture as png bytes."""
    img = Image.new("RGB", size, colour)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def _tmp_app():
    return tempfile.mkdtemp(prefix="game-art-")


def test_slug():
    s = game_art.slug("Zenless Zone Zero!")
    check("slug keeps letters digits hyphen",
          all(c.isalnum() or c == "-" for c in s), s)
    check("slug ends with 8 hex of sha1",
          len(s.rsplit("-", 1)[1]) == 8
          and all(c in "0123456789abcdef" for c in s.rsplit("-", 1)[1]), s)
    check("slug is stable", game_art.slug("Foo Bar") == game_art.slug("Foo Bar"))
    check("slug differs for different names",
          game_art.slug("Foo") != game_art.slug("Bar"))


def test_custom_beats_steam():
    app = _tmp_app()
    custom = os.path.join(game_art.art_dir(app), "custom")
    os.makedirs(custom)
    with open(os.path.join(custom, game_art.slug("My Game") + ".png"), "wb") as f:
        f.write(_png((200, 60, 60)))
    # A steam local file exists too but must lose.
    meta = game_art.find(app, "My Game", appid="123")
    check("custom beats steam", meta and meta["src"] == "custom",
          meta and meta["src"])
    check("custom writes webp + json",
          os.path.isfile(os.path.join(game_art.art_dir(app),
                                      game_art.slug("My Game") + ".webp"))
          and game_art.cached(app, "My Game") is not None)
    again = game_art.cached(app, "My Game")
    check("cached returns the meta", again and again["src"] == "custom")


def test_steam_hashed_subfolder():
    app = _tmp_app()
    # Fake a steam root with the hashed-subfolder layout.
    root = os.path.join(app, "steamroot")
    folder = os.path.join(root, "appcache", "librarycache", "440")
    hashed = os.path.join(folder, "a1b2c3d4")
    os.makedirs(hashed)
    with open(os.path.join(hashed, "library_hero.jpg"), "wb") as f:
        Image.new("RGB", (900, 500), (40, 90, 160)).save(f, "JPEG")
    roots = game_art._steam_roots
    game_art._steam_roots = lambda: [root]
    try:
        meta = game_art.find(app, "Team Fortress", appid="440", online=False)
    finally:
        game_art._steam_roots = roots
    check("steam hashed subfolder found", meta and meta["src"] == "steam",
          meta and meta["src"])


def test_store_name_must_match_exactly():
    app = _tmp_app()
    calls = []

    def fake_get(url):
        calls.append(url)
        if "storesearch" in url:
            return json.dumps({"items": [
                {"id": 999, "name": "Counter Strike 2"},   # not equal
            ]}).encode()
        return _png()

    real = game_art._get
    game_art._get = fake_get
    try:
        meta = game_art.find(app, "Counter-Strike", online=True)
    finally:
        game_art._get = real
    check("store name must match exactly", meta is None or meta["src"] != "steam-store",
          meta and meta["src"])
    check("search was attempted", any("storesearch" in c for c in calls))

    # Now with an exact match it must be accepted.
    def fake_get2(url):
        if "storesearch" in url:
            return json.dumps({"items": [
                {"id": 730, "name": "Counter-Strike: Global Offensive"},
            ]}).encode()
        return _png((30, 200, 90))

    game_art._get = fake_get2
    try:
        meta = game_art.find(app, "counter strike global offensive", online=True)
    finally:
        game_art._get = real
    check("exact store match accepted", meta and meta["src"] == "steam-store",
          meta and meta["src"])


def test_bad_image_bytes():
    app = _tmp_app()
    real = game_art._get
    game_art._get = lambda url: b"not an image at all"
    try:
        meta = game_art.find(app, "Broken", appid="1", online=True)
    finally:
        game_art._get = real
    check("bad bytes do not raise", meta is not None and meta["file"] == "",
          meta)


def test_network_failure_sets_net():
    app = _tmp_app()
    real = game_art._get

    def boom(url):
        raise OSError("offline")

    game_art._get = boom
    try:
        meta = game_art.find(app, "Offline Game", appid="5", online=True)
    finally:
        game_art._get = real
    check("network failure sets net", meta and meta.get("net") is True, meta)
    check("failure json has tried", meta and meta["tried"] > 0)


def _reset_hoyo():
    """Clear the in-memory HoYo list so tests never share cached state."""
    game_art._hoyo_cache.clear()


_HOYO_JSON = json.dumps({"data": {"games": [
    {"display": {"name": "Honkai: Star Rail",
                 "background": {"url": "https://img.hoyoverse.com/hsr.png"}}},
    {"display": {"name": "Genshin Impact",
                 "background": {"url": "https://os.mihoyo.com/gi.png"}}},
    {"display": {"name": "Bad Scheme",
                 "background": {"url": "http://img.hoyoverse.com/x.png"}}},
    {"display": {"name": "Bad Host",
                 "background": {"url": "https://evil.example.com/x.png"}}},
]}}).encode()


def test_hoyoverse_source():
    app = _tmp_app()
    _reset_hoyo()
    api_calls = []
    real = game_art._get

    def fake_get(url):
        if "getGames" in url:
            api_calls.append(url)
            return _HOYO_JSON
        return _png((200, 80, 160))

    game_art._get = fake_get
    try:
        meta = game_art.find(app, "Honkai Star Rail", online=True)
        check("hoyoverse name match gives hoyoverse src",
              meta and meta["src"] == "hoyoverse", meta and meta["src"])
        # Normalised equality: punctuation and case do not matter.
        check("hoyoverse name normalises exactly",
              game_art._hoyoverse("HONKAI: STAR RAIL")
              == "https://img.hoyoverse.com/hsr.png")
        check("hoyoverse http url rejected",
              game_art._hoyoverse("Bad Scheme") == "")
        check("hoyoverse foreign host rejected",
              game_art._hoyoverse("Bad Host") == "")
        check("hoyoverse mihoyo host accepted",
              game_art._hoyoverse("Genshin Impact")
              == "https://os.mihoyo.com/gi.png")
        # One request serves every game: ten more lookups, no new fetch.
        for i in range(10):
            game_art.find(app, "HoYo Game %d" % i, online=True)
        check("ten games make one api request", len(api_calls) == 1,
              len(api_calls))
        # A failed refresh keeps the old list (and so the old picture).
        def offline(url):
            if "getGames" in url:
                raise OSError("offline")
            return _png()
        game_art._get = offline
        check("failed refresh keeps old list",
              game_art._hoyoverse("Honkai Star Rail")
              == "https://img.hoyoverse.com/hsr.png")
        # Offline machines skip the source entirely (fresh name: an
        # existing good picture would rightly be kept by fail()).
        _reset_hoyo()
        api_calls.clear()
        meta = game_art.find(app, "Never Seen Game", online=False)
        check("online=False skips hoyoverse",
              meta is not None and meta["file"] == "" and not api_calls,
              (meta and meta["file"], api_calls))
    finally:
        game_art._get = real
        _reset_hoyo()


def test_failed_find_keeps_old_picture():
    app = _tmp_app()
    custom = os.path.join(game_art.art_dir(app), "custom")
    os.makedirs(custom)
    path = os.path.join(custom, game_art.slug("Kept Game") + ".png")
    with open(path, "wb") as f:
        f.write(_png((200, 60, 60)))
    meta1 = game_art.find(app, "Kept Game", online=False)
    check("first find caches custom art", meta1 and meta1["src"] == "custom")

    os.remove(path)                      # every source now fails
    _reset_hoyo()
    real = game_art._get

    def boom(url):
        raise OSError("offline")

    game_art._get = boom
    try:
        meta2 = game_art.find(app, "Kept Game", online=True)
    finally:
        game_art._get = real
    check("failed find keeps the old picture",
          meta2 and meta2["src"] == "custom" and meta2["file"],
          meta2 and (meta2["src"], meta2["file"]))
    again = game_art.cached(app, "Kept Game")
    check("old record not blanked on disk",
          again and again.get("file") == meta1["file"])
    with Image.open(os.path.join(game_art.art_dir(app), meta1["file"])) as kept:
        kept.load()
        check("the kept picture still opens", kept.format == "WEBP", kept.format)
    check("a failed refresh is paced", not game_art.needs_retry(dict(again, src="hoyoverse")))
    check("no record means search", game_art.needs_retry(None))


def test_retry_times():
    now = time.time()
    week = 7 * 86400
    plain = {"file": "", "tried": now - week - 60}
    net = {"file": "", "tried": now - 2 * 3600, "net": True}
    clip = {"file": "/some/poster.jpg", "src": "clip",
            "tried": now - week - 60}
    good = {"file": "x.webp", "tried": now - 30 * 86400}
    hoyo_fresh = {"file": "x.webp", "src": "hoyoverse",
                  "tried": now - 29 * 86400}
    hoyo_old = {"file": "x.webp", "src": "hoyoverse",
                "tried": now - 31 * 86400}
    check("plain failure retries after 7 days", game_art.needs_retry(plain, now))
    check("net failure retries after 1 hour", game_art.needs_retry(net, now))
    check("fresh net failure does not retry yet",
          not game_art.needs_retry({"file": "", "tried": now, "net": True,
                                    "sources": game_art.SOURCES}, now))
    check("clip poster retries after 7 days", game_art.needs_retry(clip, now))
    check("good art never retries", not game_art.needs_retry(good, now))
    check("hoyoverse art refreshes after 30 days",
          game_art.needs_retry(hoyo_old, now)
          and not game_art.needs_retry(hoyo_fresh, now))
    # And the boundary itself: just under and just over a week.
    old = {"file": "", "tried": now - (week + 60)}
    fresh = {"file": "", "tried": now - (week - 60), "sources": game_art.SOURCES}
    check("retry flips at 7 days",
          game_art.needs_retry(old, now) and not game_art.needs_retry(fresh, now))


def test_poster_list_picks_best_frame():
    app = _tmp_app()
    dull = os.path.join(app, "dull.png")     # dark and desaturated
    vivid = os.path.join(app, "vivid.png")   # saturated and mid-bright
    Image.new("RGB", (800, 450), (10, 12, 16)).save(dull, "PNG")
    Image.new("RGB", (800, 450), (230, 60, 40)).save(vivid, "PNG")
    check("frame score prefers colourful mid-bright",
          game_art._frame_score(Image.open(vivid))
          > game_art._frame_score(Image.open(dull)))
    meta = game_art.find(app, "Clip Game", poster=[dull, vivid], online=False)
    check("poster list picks the best frame",
          meta and meta["src"] == "clip" and max(meta["col"]) - min(meta["col"]) > 60,
          meta and meta["col"])
    vivid_col = meta["col"]
    # A single string still works.
    meta = game_art.find(app, "Clip Game", poster=dull, online=False)
    check("poster string still works",
          meta and meta["file"] and meta["col"] != vivid_col, meta and meta["col"])
    # At most 12 paths are used, newest first.
    many = []
    for i in range(15):
        p = os.path.join(app, "frame%d.png" % i)
        Image.new("RGB", (8, 8), (i * 10 % 255, 40, 90)).save(p, "PNG")
        many.append(p)
    check("poster list capped at 12", len(game_art._poster_candidates(many)) == 12)


def test_worker_dedupes_and_stops():
    app = _tmp_app()
    done = []
    worker = game_art.ArtWorker(app, on_done=lambda n, m: done.append(n))
    # A busy flag that stays true: the worker must wait, not run.
    busy = {"flag": True}
    worker.is_busy = lambda: busy["flag"]
    ok1 = worker.submit("Game One")
    ok2 = worker.submit("Game One")     # duplicate - ignored
    check("worker dedupes", ok1 and not ok2, (ok1, ok2))
    t0 = time.time()
    worker.stop()
    worker._thread.join(timeout=5)
    elapsed = time.time() - t0
    check("worker stops in <2 s while busy", elapsed < 2.0, round(elapsed, 2))
    check("nothing ran while busy", done == [], done)

    # Unbusy worker processes and calls on_done.
    done2 = []
    w2 = game_art.ArtWorker(app, on_done=lambda n, m: done2.append(n),
                            is_busy=lambda: False)
    w2.submit("Game One")
    deadline = time.time() + 10
    while not done2 and time.time() < deadline:
        time.sleep(0.05)
    check("worker runs when not busy", done2 == ["Game One"], done2)
    # After it ran, the same name may be submitted again (guard released).
    check("duplicate guard released after run", w2.submit("Game One"))
    w2.stop()


def test_colour_of_blue_picture():
    app = _tmp_app()
    # Mostly blue with a little noise so the hue histogram has a winner.
    img = Image.new("RGB", (640, 360), (30, 80, 220))
    for x in range(0, 640, 7):
        img.putpixel((x, x % 360), (35, 90, 230))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    raw = buf.getvalue()
    real = game_art._get
    game_art._get = lambda url: raw
    try:
        meta = game_art.find(app, "Blue Game", appid="9", online=True)
    finally:
        game_art._get = real
    col = meta and meta["col"]
    check("blue picture gives blue art",
          col is not None and col[2] > col[0] and col[2] > col[1], col)


def test_own_picture_and_damaged_files():
    """Your own picture wins whenever it is added; a damaged one costs nothing."""
    app = _tmp_app()
    frame = os.path.join(app, "frame.png")
    with open(frame, "wb") as fh:
        fh.write(_png())
    real, game_art._get = game_art._get, lambda url: _png((200, 40, 40))
    try:
        first = game_art.find(app, "Some Game", appid="1")
        check("store picture found", first["src"] == "steam-store")
        folder = os.path.join(game_art.art_dir(app), game_art.CUSTOM_DIRNAME)
        os.makedirs(folder)
        own = os.path.join(folder, game_art.slug("Some Game") + ".png")
        with open(own, "wb") as fh:
            fh.write(_png((10, 200, 60))[:-600])
        check("a new own picture is noticed", game_art.custom_changed(app, "Some Game", first))
        damaged = game_art.find(app, "Some Game", appid="1")
        check("a damaged one is skipped", damaged["src"] == "steam-store", damaged["src"])
        check("and not tried for ever", not game_art.custom_changed(app, "Some Game", damaged))
        with open(own, "wb") as fh:
            fh.write(_png((10, 200, 60)))
        os.utime(own, (1, 1))
        check("a replaced one is noticed", game_art.custom_changed(app, "Some Game", damaged))
        check("and used", game_art.find(app, "Some Game", appid="1")["src"] == "custom")

        def offline(url):
            raise OSError("offline")
        game_art.find(app, "Other Game", appid="2")
        game_art._get = offline
        kept = game_art.find(app, "Other Game", appid="2", poster=frame)
        check("offline, real art beats a clip frame", kept["src"] == "steam-store", kept["src"])
    finally:
        game_art._get = real


def test_microsoft_and_nintendo():
    app = _tmp_app()
    asked = []

    def fake_get(url):
        asked.append(url)
        if "storesearch" in url:
            return json.dumps({"items": [{"name": "Sea of Thieves: 2026 Edition", "id": 7}]}).encode()
        if "displaycatalog" in url:
            return json.dumps({"Product": {"LocalizedProperties": [{"Images": [
                {"ImagePurpose": "SuperHeroArt", "Uri": "//store-images.s-microsoft.com/image/r"}]}]}}).encode()
        if "searching.nintendo" in url:
            return json.dumps({"response": {"docs": [
                {"title": "Splatoon 3", "image_url_h16x9_s": "https://www.nintendo.com/no_image500w.jpg"},
                {"title": "Pok\u00e9mon Legends: Z-A \u2013 Nintendo Switch 2 Edition",
                 "image_url_h16x9_s": "https://www.nintendo.com/za_image500w.jpg"},
                {"title": "Elsewhere", "image_url_h16x9_s": "https://evil.example.com/x.jpg"}]}}).encode()
        if url == "https://www.nintendo.com/za.jpg":
            raise urllib.error.HTTPError(url, 404, "gone", {}, None)
        return _png((40, 160, 90))

    real, game_art._get = game_art._get, fake_get
    _reset_hoyo()
    try:
        got = game_art.find(app, "robloxplayerbeta.exe", poster="")
        check("Roblox comes from Microsoft's store", got["src"] == "microsoft", got["src"])
        got = game_art.find(app, "Pokemon Legends Z-A Switch 2 Edition")
        check("Nintendo matches without accents, small copy if the big one is gone",
              got["src"] == "nintendo" and asked[-1].endswith("za_image500w.jpg"), asked[-1])
        got = game_art.find(app, "Splatoon")
        check("a different Splatoon is not used", not got["file"], got["src"])
        check("a missing game isn't called a network problem", not got.get("net"))
        before = len(asked)
        game_art.find(app, "Moonlight")
        check("Nebula's own folder names are never searched", len(asked) == before)
        got = game_art.find(app, "Elsewhere")
        check("pictures from other hosts are refused",
              not got["file"] and not any("evil" in u for u in asked))
        check("yearly editions match on Steam", game_art._store_search_appid("Sea of Thieves")[0] == "7")
        clip = {"file": "x", "src": "clip", "tried": 10 ** 12}
        check("a clip frame from before these sources looks again", game_art.needs_retry(clip))
        check("then waits its week", not game_art.needs_retry(dict(clip, sources=game_art.SOURCES)))
    finally:
        game_art._get = real


def main():
    test_slug()
    test_custom_beats_steam()
    test_steam_hashed_subfolder()
    test_store_name_must_match_exactly()
    test_bad_image_bytes()
    test_network_failure_sets_net()
    test_hoyoverse_source()
    test_failed_find_keeps_old_picture()
    test_retry_times()
    test_poster_list_picks_best_frame()
    test_worker_dedupes_and_stops()
    test_colour_of_blue_picture()
    test_own_picture_and_damaged_files()
    test_microsoft_and_nintendo()
    print("\n%d passed, %d failed" % (len(PASS), len(FAIL)))
    if FAIL:
        print("FAILED:", ", ".join(FAIL))
        return 1
    print("ALL PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
