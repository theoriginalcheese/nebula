"""A demo studio on 127.0.0.1, only for the simulator screenshots in CI.

Same wire code as the real agent (`obsauto.mobile_agent.serve_mock`), with a
seeded library, so a picture of the app never needs a real PC or real footage.

    python ios/ci/demo_studio.py recording|paused|idle|asking
"""
import io
import os
import sys
import threading
import time
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))

from obsauto import mobile_agent as agent_mod  # noqa: E402

PORT = 8770
TOKEN = "demo-device"
GAMES = [("zenless-zone-zero", "Zenless Zone Zero", "both"),
         ("sifu", "Sifu", "record"), ("hades-ii", "Hades II", "default"),
         ("forza-horizon-5", "Forza Horizon 5", "buffer")]
TINTS = [((255, 96, 150), (34, 12, 48)), ((255, 128, 58), (30, 14, 22)),
         ((60, 200, 170), (16, 24, 60)), ((120, 150, 255), (30, 14, 50))]


def still(index):
    from PIL import Image, ImageDraw, ImageFilter
    hot, dark = TINTS[index % 4]
    img = Image.new("RGB", (640, 360), dark)
    draw = ImageDraw.Draw(img)
    cx = 120 + (index * 97) % 400
    draw.ellipse((cx - 120, 40, cx + 120, 280), fill=hot)
    draw.polygon([(0, 360), (0, 250), (200, 190), (420, 270), (640, 210), (640, 360)],
                 fill=tuple(int(c * 0.6) for c in dark))
    img = img.filter(ImageFilter.GaussianBlur(14))
    out = io.BytesIO()
    img.save(out, "JPEG", quality=85)
    return out.getvalue()


def cover(index):
    """Made-up scenery standing in for a game's art: a sun, ridges and a town.
    Real game pictures are never put in this public repo."""
    import random
    from PIL import Image, ImageDraw, ImageFilter
    hot, dark = TINTS[index % 4]
    rnd = random.Random(index + 5)
    wide, high = 1200, 675
    img = Image.new("RGB", (wide, high))
    draw = ImageDraw.Draw(img)
    for y in range(high):
        k = (y / high) ** 1.4
        draw.line((0, y, wide, y), fill=tuple(int(d + (h * 0.75 - d) * k) for h, d in zip(hot, dark)))
    glow = Image.new("RGB", (wide, high))
    ImageDraw.Draw(glow).ellipse((620, 120, 980, 480), fill=hot)
    glow = glow.filter(ImageFilter.GaussianBlur(50))
    from PIL import ImageChops
    img = ImageChops.screen(img, glow)
    draw = ImageDraw.Draw(img)
    draw.ellipse((690, 190, 910, 410), fill=tuple(int(c + (255 - c) * 0.7) for c in hot))
    for layer in range(4):
        shade = tuple(int((h * 0.5) * (1 - layer / 3.6) + d * 0.5) for h, d in zip(hot, dark))
        x, base = 0, 380 + layer * 70
        if index % 2 == 0:
            while x < wide:
                w = rnd.randint(40, 110)
                top = base - rnd.randint(0, 130)
                draw.rectangle((x, top, x + w, high), fill=shade)
                for wy in range(top + 12, high, 22):
                    for wx in range(x + 8, x + w - 8, 16):
                        if rnd.random() < 0.16:
                            draw.rectangle((wx, wy, wx + 5, wy + 8), fill=hot)
                x += w
        else:
            points = [(0, high), (0, base)]
            while x < wide:
                x += rnd.randint(60, 170)
                points.append((x, base - rnd.randint(-10, 130)))
            draw.polygon(points + [(wide, high)], fill=shade)
    out = io.BytesIO()
    img.save(out, "WEBP", quality=82)
    return out.getvalue()


def build(state):
    now = datetime.now(timezone.utc)
    demo = agent_mod.seed_mock(now)
    demo.token = TOKEN
    demo.games = []
    for i, (gid, name, capture) in enumerate(GAMES):
        row = agent_mod._game(gid, name, "steam" if i % 2 else "user", capture,
                              14 - i * 3, (92 - i * 21) * 10 ** 9,
                              now - timedelta(hours=5 * i + 1))
        # The last one has no picture, so that look is checked as well.
        if i < 3:
            row.update(coverURL="/art/%s-0000000%d.webp?v=1" % (gid, i),
                       coverFocus=[0.66, 0.45], coverColour=list(TINTS[i][0]))
        row["weekPlaytime"] = [(3600.0 * ((d * (i + 2) + i) % 4)) for d in range(7)]
        demo.games.append(row)
    # A new app asks at once and covers the page, so only one picture has it.
    demo.pending = demo.pending if state == "asking" else []
    stills = {}
    for i, clip in enumerate(demo.clips):
        gid, name, _ = GAMES[i % 4]
        cid = "clip-%012x" % (i + 1)
        when = now - timedelta(hours=i * 7 + 2)
        clip.update(id=cid, game={"id": gid, "name": name}, folder=name,
                    createdAt=agent_mod._iso(when), writing=False,
                    file=when.strftime("%Y-%m-%d %H-%M-%S.mkv"),
                    kind="replay" if i % 5 == 1 else "recording",
                    duration=30.0 if i % 5 == 1 else 900.0 + i * 211,
                    bytes=(34 if i % 5 == 1 else 900 + i * 260) * 10 ** 6,
                    thumbnailURL="/thumbs/%s.jpg" % cid)
        stills[cid + ".jpg"] = still(i)
    demo.thumb_bytes = stills.get
    covers = {"%s-0000000%d.webp" % (row[0], i): cover(i) for i, row in enumerate(GAMES[:3])}
    demo.art_bytes = covers.get
    demo.foreground = {"id": GAMES[0][0], "name": GAMES[0][1]}
    demo.peers = [{"name": "Studio-PC", "online": True, "isHost": True},
                  {"name": "nas", "online": True, "isHost": False},
                  {"name": "laptop", "online": False, "isHost": False}]
    if state not in ("idle", "asking"):
        demo._begin("record")
        demo.session["startedAt"] = agent_mod._iso(now - timedelta(minutes=42, seconds=17))
        demo.session["bytesWritten"] = 15_300_000_000
        demo.session["replayArmed"] = True
        if state == "paused":
            demo.session.update(state="paused", pausedAt=agent_mod._iso(now))
    else:
        clip = demo.clips[0]
        demo.session["lastSession"] = {
            "game": clip["game"], "endedAt": clip["createdAt"], "duration": 5130.0,
            "bytes": 31_000_000_000, "highlightCount": 6, "offload": "done"}

    def tick():
        while True:
            demo.clock = datetime.now(timezone.utc)
            time.sleep(0.5)

    threading.Thread(target=tick, daemon=True).start()
    return demo


if __name__ == "__main__":
    agent_mod.serve_mock(build(sys.argv[1] if len(sys.argv) > 1 else "idle"),
                         "127.0.0.1", PORT)
    while True:
        time.sleep(3600)
