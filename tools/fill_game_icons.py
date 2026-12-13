"""Give every game in the list a real icon instead of a monogram tile.

    python tools/fill_game_icons.py            # report only
    python tools/fill_game_icons.py --write    # write icons/<exe>.png

Nebula normally learns an exe's icon the first time the game runs while it
is watching (obsauto/app_icons.py). This fills the rest up front, from
sources already on this PC:

1. Steam's own icon for the game, from Steam\\appcache\\librarycache\\<appid>,
   which Steam keeps for every owned game, installed or not. The appid comes
   from the install manifests, Nebula's Steam cache, or an exact-name match
   on the public Steam store search. It goes first because an exe in a game
   folder often carries an engine or launcher logo (Unreal, Epic, Steam,
   anti-cheat) rather than the game's art.
2. the exe itself, found in a Steam library or one level under Program
   Files, for games Steam doesn't know (HoYoverse, Roblox, Battle.net...).

Existing icons are kept. icons/ is machine-local and
gitignored; restart Nebula afterwards (tools/restart_nebula.py) so it drops
the monograms it has in memory.
"""
from __future__ import annotations

import argparse
import io
import json
import os
import re
import sys
import unicodedata
import urllib.parse
import urllib.request

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

from PIL import Image  # noqa: E402

from obsauto import app_icons, steam_scanner  # noqa: E402
from tools.nebula_on_game import games_json_path  # noqa: E402


def norm(text):
    text = unicodedata.normalize("NFKD", text or "")
    text = text.encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]", "", text.lower())


def store_appid(name):
    url = ("https://store.steampowered.com/api/storesearch/?cc=gb&l=english&term="
           + urllib.parse.quote(name))
    try:
        with urllib.request.urlopen(url, timeout=10) as resp:
            items = json.load(resp).get("items", [])
    except Exception:
        return None
    for item in items[:3]:
        if norm(item.get("name")) == norm(name):
            return str(item["id"])
    return None


def find_exes(manifests):
    found = {}
    for info in manifests.values():
        root = info.get("path")
        if root and os.path.isdir(root):
            for dirpath, _dirs, files in os.walk(root):
                for fname in files:
                    if fname.lower().endswith(".exe"):
                        found.setdefault(fname.lower(), os.path.join(dirpath, fname))
    for pf in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)")):
        if not pf or not os.path.isdir(pf):
            continue
        for entry in os.listdir(pf):
            folder = os.path.join(pf, entry)
            try:
                for fname in os.listdir(folder):
                    if fname.lower().endswith(".exe"):
                        found.setdefault(fname.lower(), os.path.join(folder, fname))
            except OSError:
                pass
    for basename, path in app_icons._load_paths().items():
        found[basename] = path
    return found


def steam_icon(cache_dir, appid):
    folder = os.path.join(cache_dir, str(appid))
    if not appid or not os.path.isdir(folder):
        return None
    for fname in os.listdir(folder):
        if re.fullmatch(r"[0-9a-f]{40}\.jpg", fname):
            img = Image.open(os.path.join(folder, fname)).convert("RGBA")
            return img.resize((app_icons.SIZE, app_icons.SIZE), Image.LANCZOS)
    return None


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--write", action="store_true", help="write the icons")
    args = ap.parse_args(argv)

    with open(games_json_path(REPO), encoding="utf-8") as fh:
        games = json.load(fh).get("games", {})
    icon_dir = app_icons.ICON_DIR
    have = ({f[:-4].lower() for f in os.listdir(icon_dir) if f.endswith(".png")}
            if os.path.isdir(icon_dir) else set())
    missing = {b: (e.get("display_name") or b) for b, e in games.items() if b not in have}
    print("%d games, %d exes without an icon." % (len(games), len(missing)))
    if not missing:
        return 0

    manifests = steam_scanner.scan_app_manifests()
    appids = {}
    for info in manifests.values():
        appids.setdefault(norm(info["name"]), info["appid"])
    for appid, info in steam_scanner._load_cache().items():
        if isinstance(info, dict) and info.get("name"):
            appids.setdefault(norm(info["name"]), appid)
    exes = find_exes(manifests)
    cache_dir = os.path.join(steam_scanner._read_steam_install_path() or "",
                             "appcache", "librarycache")

    chosen, counts, left = {}, {"exe": 0, "steam": 0}, []
    for basename, name in sorted(missing.items()):
        key = norm(name)
        if key not in appids:
            appids[key] = store_appid(name)
        img = steam_icon(cache_dir, appids[key])
        if img is not None:
            chosen[basename] = img
            counts["steam"] += 1
            continue
        img = app_icons.extract(exes.get(basename)) if exes.get(basename) else None
        if img is not None:
            chosen[basename] = img
            counts["exe"] += 1
        else:
            left.append(name)

    print("From the exe: %d. From Steam: %d. Still none: %d." % (
        counts["exe"], counts["steam"], len(left)))
    if left:
        print("No icon found for: " + ", ".join(sorted(set(left))))
    if not args.write:
        print("Report only. Run with --write to save them.")
        return 0
    os.makedirs(icon_dir, exist_ok=True)
    for basename, img in chosen.items():
        img.save(os.path.join(icon_dir, basename + ".png"), format="PNG")
    print("Wrote %d icon(s) to %s. Restart Nebula to see them." % (len(chosen), icon_dir))
    return 0


if __name__ == "__main__":
    sys.exit(main())
