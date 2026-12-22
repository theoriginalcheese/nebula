"""Game art - find and cache a wide picture for each game.

    "Every game in the library gets a hero image: custom art first, then
     Steam's local cache, then the HoYoVerse API banners (online only),
     then the Steam store over the network, and finally whatever poster
     the clip already has."

The result is one small WebP plus a JSON sidecar per game under
``<app_dir>/game_art``, so the pane never re-searches for the same picture
twice. Pillow is an **optional** dependency: without it every source quietly
returns None and the UI keeps its default gradient art.

Sources are tried in order (see CONTRACT): custom, Steam local, HoYoVerse
API online, Steam store online, clip poster. Nothing raises out of find();
a failure writes a json with "file": "" and a timestamp so needs_retry()
can decide when to try again - unless a good picture is already cached,
which a failed find() never replaces.
"""

import base64
import colorsys
import hashlib
import io
import json
import os
import queue
import threading
import time
import re
import unicodedata
import urllib.error
import urllib.request

ART_DIRNAME = "game_art"
CUSTOM_DIRNAME = "custom"
MAX_WIDTH = 1600          # downscale wide pictures to this before caching
WEBP_QUALITY = 80
NET_TIMEOUT = 8           # seconds per network fetch
NET_MAX_BYTES = 8 * 1024 * 1024
LOCAL_MAX_BYTES = 64 * 1024 * 1024   # the user's own picture can be a big PNG
USER_AGENT = "Nebula"
RETRY_DAYS = 7            # a plain failure is re-tried after a week
RETRY_NET_SECONDS = 3600  # a network error is re-tried after an hour
SOURCES = 3               # raise when a source is added: games without real art look again
HOYO_RETRY_DAYS = 30      # hoyoverse banners change with each game version
BUSY_POLL = 5.0           # ArtWorker checks is_busy() every this many seconds

try:
    from PIL import Image
except ImportError:      # no Pillow -> no art, but nothing breaks
    Image = None


# ---- paths and names ----------------------------------------------------

def art_dir(app_dir):
    """Where all game art lives for this app directory."""
    return os.path.join(app_dir, ART_DIRNAME)


def slug(name):
    """Safe filename stem: lowercase ascii letters/digits/hyphen + sha1 tail.

    The hash keeps two games that normalise to the same text apart, and the
    ascii filter means any name can become a filename without escaping.
    """
    safe = []
    for ch in (name or "").lower():
        if "a" <= ch <= "z" or "0" <= ch <= "9":
            safe.append(ch)
        elif ch == "-" or ch in " _":
            safe.append("-")
    stem = "".join(safe).strip("-")[:40] or "game"
    digest = hashlib.sha1((name or "").encode("utf-8")).hexdigest()[:8]
    return "%s-%s" % (stem, digest)


def _meta_path(app_dir, name):
    return os.path.join(art_dir(app_dir), slug(name) + ".json")


def cached(app_dir, name):
    """The stored meta dict for a game, or None when absent or corrupt."""
    path = _meta_path(app_dir, name)
    try:
        with open(path, encoding="utf-8") as handle:
            meta = json.load(handle)
    except (OSError, ValueError):
        return None
    if not isinstance(meta, dict):
        return None
    return meta


def _write_atomic(app_dir, name, meta):
    """Write <slug>.webp and <slug>.json via temp + os.replace."""
    folder = art_dir(app_dir)
    try:
        os.makedirs(folder, exist_ok=True)
    except OSError:
        return
    stem = slug(name)
    webp = os.path.join(folder, stem + ".webp")
    meta_path = os.path.join(folder, stem + ".json")
    # The image is written first; the json is the commit marker.
    body = {k: v for k, v in meta.items() if k != "_webp_bytes"}
    files = [(meta_path, json.dumps(body).encode("utf-8"))]
    if meta.get("_webp_bytes"):      # no new image: the cached one is left alone
        files.insert(0, (webp, meta["_webp_bytes"]))
    try:
        for target, payload in files:
            with open(target + ".tmp", "wb") as handle:
                handle.write(payload)
            os.replace(target + ".tmp", target)
    except OSError:
        return


def data_url(app_dir, meta):
    """"data:image/webp;base64,..." for a cached picture, or ""."""
    if not meta or not meta.get("file"):
        return ""
    path = meta["file"]
    try:
        with open(os.path.join(art_dir(app_dir), os.path.basename(path)), "rb") as handle:
            raw = handle.read()
    except OSError:
        return ""
    return "data:image/webp;base64," + base64.b64encode(raw).decode("ascii")


# ---- image processing ----------------------------------------------------

def _open_image(raw):
    """PIL image from bytes, or None when it is not an image."""
    if Image is None or not raw:
        return None
    try:
        img = Image.open(io.BytesIO(raw))
        img.load()          # a damaged file fails here, not halfway through find()
        return img
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        return None


def _process(img):
    """RGB, max width 1600, WebP quality 80. Returns (bytes, w, h)."""
    img = img.convert("RGB")
    if img.width > MAX_WIDTH:
        ratio = MAX_WIDTH / float(img.width)
        img = img.resize((MAX_WIDTH, max(1, int(img.height * ratio))),
                         Image.LANCZOS)  # type: ignore[union-attr]
    buf = io.BytesIO()
    img.save(buf, "WEBP", quality=WEBP_QUALITY)
    return buf.getvalue(), img.width, img.height


def _centre_of_interest(img):
    """fx, fy: weighted centroid of local contrast * (0.4 + saturation).

    Shrunk to 48 px wide first so the centroid is cheap and coarse - it only
    needs to say "the action sits here", not pixel-precise. Clamped to
    0.15..0.85 so the crop never lands on a hard edge.
    """
    small = img.convert("RGB").resize((48, max(1, int(img.height * 48 / img.width))))
    px = list(small.getdata())
    w, h = small.size
    # Local contrast: |centre - neighbour average| per pixel.
    weights = []
    for y in range(h):
        row = px[y * w:(y + 1) * w]
        for x in range(w):
            r, g, b = row[x]
            # contrast against horizontal neighbours only: cheap and good enough
            nr = (row[max(0, x - 1)][0] + row[min(w - 1, x + 1)][0]) / 2.0
            ng = (row[max(0, x - 1)][1] + row[min(w - 1, x + 1)][1]) / 2.0
            nb = (row[max(0, x - 1)][2] + row[min(w - 1, x + 1)][2]) / 2.0
            contrast = (abs(r - nr) + abs(g - ng) + abs(b - nb)) / 3.0 / 255.0
            hh, ss, vv = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
            weights.append((x, y, contrast * (0.4 + ss)))
    total = sum(wt for _, _, wt in weights)
    if total <= 0:
        return 0.5, 0.4
    cx = sum(x * wt for x, _, wt in weights) / total
    cy = sum(y * wt for _, y, wt in weights) / total
    fx = min(0.85, max(0.15, cx / float(w)))
    fy = min(0.85, max(0.15, cy / float(h)))
    return round(fx, 3), round(fy, 3)


def _dominant_colour(img):
    """Strongest saturated colour: hue histogram weighted by saturation*value.

    The winning bin is averaged back to RGB, then lifted so the max channel
    is >= 200 and saturation stays >= 0.45 - store art is often dark, and a
    near-black accent is useless behind white text. A near-grey picture gets
    a fixed pink-violet instead of a muddy grey.
    """
    small = img.convert("RGB").resize((64, max(1, int(img.height * 64 / img.width))))
    bins = [0.0] * 16
    acc = [[0.0, 0.0, 0.0] for _ in range(16)]
    for r, g, b in small.getdata():
        hh, ss, vv = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
        weight = ss * vv
        if weight <= 0.02:
            continue
        idx = min(15, int(hh * 16))
        bins[idx] += weight
        acc[idx][0] += r * weight
        acc[idx][1] += g * weight
        acc[idx][2] += b * weight
    best = max(range(16), key=lambda i: bins[i])
    if bins[best] <= 0:
        return [184, 120, 170]
    count = bins[best]
    col = [int(acc[best][i] / count) for i in range(3)]
    # Near-grey check before lifting: if the whole picture is desaturated,
    # the histogram winner is noise.
    sat_sum = 0.0
    n = 0
    for r, g, b in small.getdata():
        _, ss, _ = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
        sat_sum += ss
        n += 1
    if n and sat_sum / n < 0.12:
        return [184, 120, 170]
    # Lift: max channel >= 200, saturation >= 0.45.
    hh, ss, vv = colorsys.rgb_to_hsv(col[0] / 255.0, col[1] / 255.0, col[2] / 255.0)
    if vv < 0.78 or ss < 0.45:
        hh2 = (best + 0.5) / 16.0
        r2, g2, b2 = colorsys.hsv_to_rgb(hh2, max(0.45, ss), 0.78)
        col = [int(r2 * 255), int(g2 * 255), int(b2 * 255)]
    return col


# ---- sources -------------------------------------------------------------

def _get(url):
    """Fetch bytes over https only. One function so tests can monkeypatch."""
    if not url.startswith("https://"):
        raise ValueError("https only: %s" % url)
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=NET_TIMEOUT) as response:
        data = response.read(NET_MAX_BYTES + 1)
    if len(data) > NET_MAX_BYTES:
        raise ValueError("too large: %s" % url)
    return data


def _norm_name(name):
    """Casefold, no accents, letters and digits only - the store-match comparison."""
    plain = unicodedata.normalize("NFKD", (name or "").replace("\u2122", ""))
    return "".join(ch for ch in plain.casefold() if ch.isalnum())


# "Sea of Thieves: 2026 Edition" is still Sea of Thieves.
_EDITION = re.compile(r"\s*[:\-\u2013]\s*(\d{4}|standard|definitive|complete) edition$", re.I)


def _store_search_appid(name):
    """Steam storesearch appid when the result name matches exactly.

    Returns (appid, net_error): an empty appid with net_error False means
    "searched and nothing matched"; net_error True means the search itself
    failed and is worth retrying after an hour.
    """
    import urllib.parse
    url = ("https://store.steampowered.com/api/storesearch/"
           "?term=%s&cc=GB&l=en" % urllib.parse.quote(name or ""))
    want = _norm_name(name)
    try:
        data = _get(url)
        items = json.loads(data.decode("utf-8", "replace")).get("items") or []
    except OSError:
        return "", True     # offline or unreachable
    except (ValueError, KeyError):
        return "", False    # bad json or shape: a real failure, not network
    names = [(item.get("name") or "", str(item.get("id") or "")) for item in items]
    for title, found in names + [(_EDITION.sub("", t), i) for t, i in names]:
        if _norm_name(title) == want:
            return found, False
    return "", False


def _steam_roots():
    """Every Steam root: registry HKCU first, then the default folder."""
    roots = []
    if os.name == "nt":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                r"Software\Valve\Steam") as key:
                path, _ = winreg.QueryValueEx(key, "SteamPath")
            if path and os.path.isdir(path):
                roots.append(path)
        except OSError:
            pass
    default = r"C:\Program Files (x86)\Steam"
    if os.path.isdir(default) and default not in roots:
        roots.append(default)
    return roots


def _steam_local(appid, name):
    """appcache/librarycache/<appid>/: library_hero.jpg preferred."""
    if not appid:
        return ""
    for root in _steam_roots():
        folder = os.path.join(root, "appcache", "librarycache", str(appid))
        if not os.path.isdir(folder):
            continue
        candidates = []
        # Directly, or one hashed subfolder deep.
        for entry in sorted(os.listdir(folder)):
            full = os.path.join(folder, entry)
            if os.path.isfile(full):
                candidates.append(full)
            elif os.path.isdir(full):
                for sub in sorted(os.listdir(full)):
                    subfull = os.path.join(full, sub)
                    if os.path.isfile(subfull):
                        candidates.append(subfull)
        heroes = [p for p in candidates
                  if os.path.basename(p) == "library_hero.jpg"]
        others = [p for p in candidates
                  if os.path.basename(p) in ("header.jpg", "library_header.jpg")]
        # Prefer library_hero, skip anything with "blur" in the name.
        ordered = ([p for p in heroes if "blur" not in os.path.basename(p).lower()]
                   + [p for p in others if "blur" not in os.path.basename(p).lower()])
        if ordered:
            return ordered[0]
    return ""


_HOYO_API = ("https://sg-hyp-api.hoyoverse.com/hyp/hyp-connect/"
             "api/getGames?launcher_id=VYTpXlbWo8&language=en-us")
_HOYO_CACHE_SECONDS = 6 * 3600   # one API request serves every game
_HOYO_HOSTS = (".hoyoverse.com", ".mihoyo.com")
_hoyo_cache = {}   # {"at": float, "games": [(name, url)]}, memory only


def _hoyo_url_ok(url):
    """https only, and a host we trust for banners."""
    import urllib.parse
    try:
        parts = urllib.parse.urlsplit(url or "")
    except ValueError:
        return False
    if parts.scheme != "https":
        return False
    host = (parts.hostname or "").lower()
    return any(host.endswith(suffix) for suffix in _HOYO_HOSTS)


def _hoyoverse_list():
    """[(display name, banner url)] from the HoYo connect API.

    One request covers every game: the parsed list is kept in memory for
    six hours. A failed refresh keeps the previous list untouched, so an
    offline machine simply misses this source instead of losing its art.
    """
    now = time.time()
    cached_list = _hoyo_cache.get("games")
    if cached_list is not None and now - _hoyo_cache.get("at", 0.0) < _HOYO_CACHE_SECONDS:
        return cached_list
    try:
        body = json.loads(_get(_HOYO_API).decode("utf-8", "replace"))
        games = (body.get("data") or {}).get("games") or []
    except Exception:
        return cached_list          # offline or bad json: keep what we had
    parsed = []
    for entry in games:
        if not isinstance(entry, dict):
            continue
        display = entry.get("display") or {}
        name = display.get("name") or ""
        url = (display.get("background") or {}).get("url") or ""
        if name and _hoyo_url_ok(url):
            parsed.append((name, url))
    _hoyo_cache["games"] = parsed
    _hoyo_cache["at"] = time.time()
    return parsed


def _hoyoverse(name):
    """Banner url for this game from the HoYo connect API, or "".

    The normalised name must match exactly ("Honkai: Star Rail" equals
    "Honkai Star Rail"); anything else is a miss. Only https urls on a
    .hoyoverse.com or .mihoyo.com host are ever fetched.
    """
    want = _norm_name(name)
    for gname, url in (_hoyoverse_list() or []):
        if _norm_name(gname) == want:
            return url
    return ""


# Games that Steam doesn't sell, by their Microsoft Store product.
_MS_PRODUCTS = {
    "roblox": "BQ1TN1T79V9K", "robloxplayerbeta": "BQ1TN1T79V9K",
    "minecraft": "9NXP44L49SHJ", "minecraftjavaedition": "9NXP44L49SHJ",
    "fortnite": "BT5P2X999VH2", "rocketleague": "C125W9BG2K0V",
    "recroom": "9PGPQK0XTHRZ", "valorant": "9N1NLJK9SKRN",
    "valorantwin64shipping": "9N1NLJK9SKRN",
}

# Games whose folder name isn't their Steam title, and games with their own site.
_STEAM_IDS = {"cs2": "730", "csgo": "730",
              "overwatch": "2357570", "overwatch2": "2357570"}
_OWN_SITES = {"osu": "https://assets.ppy.sh/logo-with-background.png"}


def _known(table, names):
    """The first of these names that the table has, or ""."""
    keys = (_norm_name(re.sub(r"\.exe$", "", n or "", flags=re.I)) for n in names)
    return next((table[k] for k in keys if k in table), "")


# Folders Nebula names itself: a game that shares the name is the wrong picture.
_OWN_NAMES = {"moonlight", "desktop", "nebula"}


def _official_url(url, host):
    """The url over https, or "" when it isn't on the host it should be."""
    url = "https:" + url if (url or "").startswith("//") else (url or "")
    return url if url.startswith("https://%s/" % host) else ""


def _microsoft(name):
    """Hero art urls from the Microsoft Store, for the games listed above."""
    product = _MS_PRODUCTS.get(_norm_name(re.sub(r"\.exe$", "", name or "", flags=re.I)))
    if not product:
        return []
    body = json.loads(_get("https://displaycatalog.mp.microsoft.com/v7.0/products/"
                           "%s?market=GB&languages=en-GB" % product).decode("utf-8", "replace"))
    images = body["Product"]["LocalizedProperties"][0]["Images"]
    art = {i.get("ImagePurpose"): i.get("Uri") for i in images}
    url = _official_url(art.get("SuperHeroArt") or art.get("TitledHeroArt"),
                        "store-images.s-microsoft.com")
    return [url + "?w=1920"] if url else []


def _nintendo(name):
    """Key art urls from Nintendo's own site when the title matches exactly."""
    import urllib.parse
    body = json.loads(_get("https://searching.nintendo-europe.com/en/select?" + urllib.parse.urlencode(
        {"q": name or "", "fq": "type:GAME", "rows": 6, "wt": "json"})).decode("utf-8", "replace"))
    for doc in body["response"]["docs"]:
        # Recorders write "Switch 2 Edition" for "Nintendo Switch 2 Edition".
        title = doc.get("title") or ""
        if _norm_name(name) not in (_norm_name(title), _norm_name(title.replace("Nintendo Switch", "Switch"))):
            continue
        url = _official_url(doc.get("image_url_h16x9_s") or doc.get("image_url_h2x1_s"),
                            "www.nintendo.com")
        if url:
            # The search gives a 500px copy; the original sits beside it.
            return [re.sub(r"_image\d+w(?=\.\w+$)", "", url), url]
    return []


def _read_bytes(path):
    try:
        with open(path, "rb") as handle:
            return handle.read(LOCAL_MAX_BYTES)
    except OSError:
        return b""


def _frame_score(img):
    """Most colourful, well lit frame wins.

    score = mean saturation * (1 - abs(mean brightness - 0.5)), measured
    on a 64 px wide copy. Brightness is the HSV value channel: a frame
    scores best when it is saturated AND mid-bright, not washed out or
    near-black.
    """
    small = img.convert("RGB").resize((64, max(1, int(img.height * 64 / img.width))))
    sat_sum = 0.0
    val_sum = 0.0
    n = 0
    for r, g, b in small.getdata():
        _, ss, vv = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
        sat_sum += ss
        val_sum += vv
        n += 1
    if not n:
        return 0.0
    mean_sat = sat_sum / n
    mean_bright = val_sum / n
    return mean_sat * (1.0 - abs(mean_bright - 0.5))


def _poster_candidates(poster):
    """Normalise the poster argument to at most 12 existing file paths.

    poster may be a single path or a list of paths, newest first; the
    best-scoring frame among them is chosen by find().
    """
    if isinstance(poster, (list, tuple)):
        paths = [p for p in poster if p]
    elif poster:
        paths = [poster]
    else:
        paths = []
    return [p for p in paths[:12] if os.path.isfile(p)]


def _custom_files(app_dir, name):
    stem = os.path.join(art_dir(app_dir), CUSTOM_DIRNAME, slug(name))
    return [p for p in (stem + ext for ext in (".png", ".jpg", ".jpeg", ".webp"))
            if os.path.isfile(p)]


def _custom_stamp(app_dir, name):
    """Changes when the user adds, replaces or removes their own picture."""
    return [[os.path.basename(p), os.path.getmtime(p)] for p in _custom_files(app_dir, name)]


def custom_changed(app_dir, name, meta):
    return bool(meta) and _custom_stamp(app_dir, name) != (meta.get("custom") or [])


def _logo_wide(img):
    """A square logo as a wide picture: whole, to the right, on its own colour."""
    from PIL import Image
    if img.width > img.height * 1.2:
        return img
    size = 900
    logo = img.convert("RGB").resize((size, size), Image.LANCZOS)
    wide = Image.new("RGB", (1760, 990), logo.getpixel((2, size // 2)))
    fade = Image.new("L", (size, 1), 255)
    for x in range(60):
        for at in (x, size - 1 - x):
            fade.putpixel((at, 0), 255 * x // 60)
    fade = fade.resize((size, size))
    wide.paste(logo, (800, 45), fade)
    return wide


def _fetch_image(url):
    """(image or None, was it a network problem?)"""
    try:
        return _open_image(_get(url)), False
    except urllib.error.HTTPError as exc:   # the site answered: no such picture
        return None, exc.code >= 500
    except OSError:             # offline or unreachable: worth another try soon
        return None, True
    except ValueError:          # not an image, or too big
        return None, False


# ---- find ----------------------------------------------------------------

def find(app_dir, name, appid="", poster="", online=True, user_art="", aliases=()):
    """Search every source for a picture of `name`; cache and return meta.

    Never raises. On total failure the meta has "file": "" and
    "tried": time.time() so needs_retry() can pace later attempts - but
    an existing good picture is never replaced by that empty record.
    """
    custom = _custom_stamp(app_dir, name)

    def fail(net=False, src=""):
        existing = cached(app_dir, name)
        if existing and existing.get("file"):
            existing.update(tried=time.time(), custom=custom, sources=SOURCES)   # keep the picture, pace the next try
            _write_atomic(app_dir, name, existing)
            return existing
        meta = {"name": name, "src": src, "ar": 1.78, "fx": 0.5, "fy": 0.4,
                "col": [184, 120, 170], "file": "", "mtime": time.time(),
                "tried": time.time(), "custom": custom, "sources": SOURCES}
        if net:
            meta["net"] = True
        _write_atomic(app_dir, name, meta)
        return meta

    if Image is None:
        return None

    def keep(img, src, **extra):
        raw, w, h = _process(img)
        fx, fy = _centre_of_interest(img)
        now = time.time()
        meta = dict({"name": name, "src": src, "ar": round(w / float(h), 3),
                     "fx": fx, "fy": fy, "col": _dominant_colour(img),
                     "file": slug(name) + ".webp", "mtime": now, "tried": now, "sources": SOURCES,
                     "custom": custom, "_webp_bytes": raw}, **extra)
        _write_atomic(app_dir, name, meta)
        return meta

    # 1. user art: an explicit path, or the conventional custom/ folder.
    mine = [user_art] if user_art and os.path.isfile(user_art) else _custom_files(app_dir, name)
    for path in mine:
        img = _open_image(_read_bytes(path))
        if img is not None:
            return keep(img, "custom")

    appid = appid or _known(_STEAM_IDS, (name, *aliases))

    # 2. Steam local cache.
    steam_path = _steam_local(appid, name)
    img = _open_image(_read_bytes(steam_path)) if steam_path else None
    if img is not None:
        return keep(img, "steam")

    # 3 to 6. HoYoverse's launcher banners, the Steam store, Microsoft's, Nintendo.
    net_error = False
    if online and _norm_name(name) not in _OWN_NAMES:
        banner = next(filter(None, map(_hoyoverse, (name, *aliases))), "")
        if banner:
            img, net_error = _fetch_image(banner)
            if img is not None:
                return keep(img, "hoyoverse")
        site = _known(_OWN_SITES, (name, *aliases))
        if site:
            img, offline = _fetch_image(site)
            net_error = net_error or offline
            if img is not None:
                return keep(_logo_wide(img), "official")
        try:
            found, offline = (appid, False) if appid else _store_search_appid(name)
        except Exception:   # any search trouble is a retryable failure
            found, offline = "", True
        net_error = net_error or offline
        for filename in ("library_hero.jpg", "header.jpg") if found else ():
            img, offline = _fetch_image(
                "https://shared.steamstatic.com/store_item_assets/steam/apps/%s/%s"
                % (found, filename))
            net_error = net_error or offline
            if img is not None:
                return keep(img, "steam-store")
        for source, look in (("microsoft", _microsoft), ("nintendo", _nintendo)):
            for wanted in dict.fromkeys((name, *aliases)):
                try:
                    urls = look(wanted)
                except (KeyError, IndexError, TypeError, ValueError):
                    urls = []           # the site changed shape: a plain miss
                except OSError:
                    urls, net_error = [], True
                for url in urls:
                    img, offline = _fetch_image(url)
                    net_error = net_error or offline
                    if img is not None:
                        return keep(img, source)

    # Real artwork found earlier beats a frame from a clip.
    held = cached(app_dir, name)
    if held and held.get("file") and held.get("src") != "clip":
        return fail(net=net_error)

    # 7. clip poster(s) - a string or a list of paths, newest first.
    # Read only: the poster folder belongs to the clips. From a list the
    # most colourful, well lit frame wins (see _frame_score).
    frames = filter(None, (_open_image(_read_bytes(p)) for p in _poster_candidates(poster)))
    best = max(frames, key=_frame_score, default=None)
    if best is not None:
        # Only offline: look again within the hour.
        return keep(best, "clip", **({"net": True} if net_error else {}))

    return fail(net=net_error)


def needs_retry(meta, now=None):
    """Should this game be searched again?

    No file at all: retry after 7 days - or after an hour when the last
    failure was a network error, because the machine was probably just
    offline. A clip poster counts as no art (it is a stopgap, not a picture
    of the game) and follows the same pacing. HoYoVerse banners change with
    each game version, so those refresh after 30 days even when they look
    fine. Anything else waits for the user to add custom art.
    """
    if not meta:
        return True
    if now is None:
        now = time.time()
    tried = meta.get("tried") or 0
    age = now - tried
    if meta.get("file"):
        if meta.get("src") == "hoyoverse":
            return age >= HOYO_RETRY_DAYS * 86400
        if meta.get("src") != "clip":
            return False
    if meta.get("sources") != SOURCES:
        return True
    if meta.get("net"):
        return age >= RETRY_NET_SECONDS
    return age >= RETRY_DAYS * 86400


# ---- worker --------------------------------------------------------------

class ArtWorker:
    """One background worker, one game at a time.

    Same shape as ThumbWorker: a queue without duplicates, and is_busy()
    checked before every game so art hunting never fights a recording. The
    busy wait polls every BUSY_POLL seconds but stop() ends it at once via
    the Event, which is what keeps shutdown under two seconds.
    """

    def __init__(self, app_dir, on_done=None, on_log=None, is_busy=None):
        self.app_dir = app_dir
        self.on_done = on_done or (lambda name, meta: None)
        self.log = on_log or (lambda msg: None)
        self.is_busy = is_busy or (lambda: False)
        self._queue = queue.Queue()
        self._thread = None
        self._stop = threading.Event()
        self._seen = set()

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        self._queue.put(None)

    def submit(self, name, appid="", poster="", aliases=()):
        """Queue one game. Silently ignores duplicates while it is queued."""
        if not name:
            return False
        key = name.casefold()
        if key in self._seen:
            return False
        self._seen.add(key)
        self._queue.put((name, appid, poster, aliases))
        self.start()
        return True

    def _run(self):
        while not self._stop.is_set():
            item = self._queue.get()
            if item is None:
                break
            name, appid, poster, aliases = item
            # Wait out a recording in small steps so stop() is prompt.
            while self.is_busy() and not self._stop.is_set():
                if self._stop.wait(BUSY_POLL):
                    return
            if self._stop.is_set():
                return
            try:
                meta = find(self.app_dir, name, appid=appid, poster=poster, aliases=aliases)
            except Exception as exc:   # find() should not raise; belt anyway
                self.log("[Art] %s: %s" % (name, exc))
                self._seen.discard(name.casefold())
                continue
            if meta is None:           # no Pillow: nothing to do, ever
                return
            # Done: release the duplicate guard so a later pass can retry.
            self._seen.discard(name.casefold())
            self.on_done(name, meta)
