"""Game vs. not-a-game classification.

Hybrid approach (per user's choice): Steam Store metadata is authoritative
and automatic for anything installed via Steam; anything else (Epic,
standalone .exe, emulators) falls back to a one-time manual prompt whose
answer is remembered forever. No local/paid AI involved.
"""

import json
import os
import threading

from . import steam_scanner
from .atomic_json import write_json_atomic
from .paths import APP_DIR

DATA_FILE = os.path.join(APP_DIR, "games.json")

# What happens when that game is detected. Absent on an entry means "use
# the config default" (recording, unless the user changed it).
CAPTURE_MODES = ("record", "buffer", "both")


def resolve_capture(override, default="record"):
    """Per-game choice, or the default when the game has none."""
    if default not in CAPTURE_MODES:
        default = "record"
    if override in CAPTURE_MODES:
        return override
    return default

# Common background/launcher/utility processes we never want to prompt about.
# Keeps the "ask me once" flow from firing on every browser tab or launcher.
DENYLIST = {
    "explorer.exe", "steam.exe", "steamwebhelper.exe", "steamservice.exe",
    "epicgameslauncher.exe", "epicwebhelper.exe", "eossoverlay.exe",
    "goggalaxy.exe", "goggalaxycommunication.exe",
    "battle.net.exe", "battlenethelper.exe",
    "discord.exe", "discordptb.exe", "discordcanary.exe", "rustcord.exe",
    "chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "opera.exe",
    "obs64.exe", "obs32.exe", "obs-studio.exe",
    "code.exe", "cursor.exe", "windowsterminal.exe", "cmd.exe", "powershell.exe",
    "pwsh.exe", "taskmgr.exe", "searchhost.exe", "textinputhost.exe",
    "shellexperiencehost.exe", "applicationframehost.exe", "systemsettings.exe",
    "nvidia share.exe", "nvcontainer.exe", "rtss.exe", "msiafterburner.exe",
    "python.exe", "pythonw.exe",
    "unitycrashhandler64.exe", "unitycrashhandler32.exe", "createdump.exe",
    "vc_redist.x64.exe", "vc_redist.x86.exe",
    "wallpaper32.exe", "wallpaper64.exe", "installer.exe", "install.exe",
    "msedgewebview2.exe", "widgets.exe", "widgetservice.exe",
    "armourycrate.exe", "armourycrateservice.exe", "aurasyncutility.exe",
    "blender.exe",
    # AMD Relive / overlay helpers that pop while Moonlighting — never games.
    "amdow.exe", "radeonsoftware.exe", "amddvr.exe",
    # Source engine SDK/map-compiler tools bundled with Source-engine games -
    # never the game itself.
    "vbsp.exe", "vrad.exe", "vvis.exe", "vconsole2.exe",
}

# Bundled installer/anticheat/crash-reporter helpers found *inside* legitimate
# game folders (e.g. Astroneer ships ue4prereqsetup_x64.exe, skate. ships
# EAAntiCheat.Installer.exe) - matched by substring rather than exact name
# since every publisher names these slightly differently. Without this,
# proactively registering "every .exe in a verified game's folder" wrongly
# tags these helpers as the game itself.
INSTALLER_HELPER_PATTERNS = (
    "redist", "prereq", "crashreport", "crashhandler", "crashpad", "anticheat",
    "dxsetup", "directx", "vcredist", "ndp4", "dotnetfx", "dotnet",
    "connectinstaller", "battleye", "easyanticheat", "_setup", "setup_",
    "uninst", "ggsetup", "gguninst",
)

# Well-known game executables. A local "not a game" decision still wins,
# because classify() checks the saved list before this table. Filled only
# with names that were checked, not guessed.
# Basenames confirmed against installed Steam files on this machine.
# Shared engine binaries (hl2.exe) and launcher/tool exes are left out.
KNOWN_GAMES = {
    "7 billion humans.exe": "7 Billion Humans",
    "aces.exe": "War Thunder",
    "adventure pals.exe": "The Adventure Pals",
    "adventure-capitalist.exe": "AdVenture Capitalist",
    "aimbeast-win64-shipping.exe": "Aimbeast",
    "among us.exe": "Among Us",
    "astro-win64-shipping.exe": "ASTRONEER",
    "beamng.drive.x64.exe": "BeamNG.drive",
    "beat stickman.exe": "Beat Stickman: Infinity Clones",
    "besiege.exe": "Besiege",
    "bitburner.exe": "Bitburner",
    "bladeandsorcery.exe": "Blade & Sorcery",
    "bloonstd6.exe": "Bloons TD 6",
    "boneworks.exe": "BONEWORKS",
    "boringmangame.exe": "Boring Man - Online Tactical Stickman Combat",
    "budget cuts 2.exe": "Budget Cuts 2: Mission Insolvency",
    "budget cuts.exe": "Budget Cuts",
    "cheeserolling.exe": "Cheese Rolling",
    "clone drone in the danger zone.exe": "Clone Drone in the Danger Zone",
    "clustertruck.exe": "Clustertruck",
    "contractors_ue4_22_steam-win64-shipping.exe": "Contractors VR",
    "cs2.exe": "Counter-Strike 2",
    "doometernalx64vk.exe": "DOOM Eternal",
    "drop-win64-shipping.exe": "Gravitas",
    "factorygamesteam-win64-shipping.exe": "Satisfactory",
    "farmingsimulator2019game.exe": "Farming Simulator 19",
    "fpschess-win64-shipping.exe": "FPS Chess",
    "happy room.exe": "Happy Room",
    "hlvr.exe": "Half-Life: Alyx",
    "holy shit.exe": "Holy Shit",
    "knightfall.exe": "Knightfall: A Daring Journey",
    "learn to fly 3.exe": "Learn to Fly 3",
    "left4dead2.exe": "Left 4 Dead 2",
    "littlenightmares.exe": "Little Nightmares",
    "mise.exe": "The Secret of Monkey Island: Special Edition",
    "my friend pedro - blood bullets bananas.exe": "My Friend Pedro",
    "oldsins.exe": "The Room 4: Old Sins",
    "overcooked2.exe": "Overcooked! 2",
    "passpartout.exe": "Passpartout: The Starving Artist",
    "pavlov-win64-shipping.exe": "Pavlov VR",
    "payday2.exe": "PAYDAY 2",
    "pcbs.exe": "PC Building Simulator",
    "peak.exe": "PEAK",
    "phasmophobia.exe": "Phasmophobia",
    "placid plastic duck simulator.exe": "Placid Plastic Duck Simulator",
    "plagueincsc.exe": "Plague Inc: Evolved",
    "populationone.exe": "POPULATION: ONE",
    "portal2.exe": "Portal 2",
    "prisonbossvr64.exe": "Prison Boss VR",
    "raft.exe": "Raft",
    "rdr2.exe": "Red Dead Redemption 2",
    "scpsl.exe": "SCP: Secret Laboratory",
    "skate.exe": "skate.",
    "skyrimse.exe": "The Elder Scrolls V: Skyrim Special Edition",
    "slimerancher.exe": "Slime Rancher",
    "slimerancher2.exe": "Slime Rancher 2",
    "stardew valley.exe": "Stardew Valley",
    "stray-win64-shipping.exe": "Stray",
    "subnautica2-win64-shipping.exe": "Subnautica 2",
    "subnauticazero.exe": "Subnautica: Below Zero",
    "superliminalsteam.exe": "Superliminal",
    "terraria.exe": "Terraria",
    "the jackbox party pack 3.exe": "The Jackbox Party Pack 3",
    "theforest.exe": "The Forest",
    "tmforever.exe": "TrackMania Nations Forever",
    "tmodloader.exe": "tModLoader",
    "trackmania.exe": "Trackmania",
    "turmoil.exe": "Turmoil",
    "vrchat.exe": "VRChat",
    "youtuberslife.exe": "YoutubersLife",
}


def _looks_like_installer_helper(basename):
    b = basename.lower()
    return any(pattern in b for pattern in INSTALLER_HELPER_PATTERNS)


def merge_classifications(base, overlay):
    """Union two classification sets, with `overlay` winning.

    A plain union is not enough, and getting this wrong is what made
    "I can't change non games into games" true. The two buckets are mutually
    exclusive - an exe is a game or it isn't - so a *reclassification* is a
    removal from one bucket plus an addition to the other. A merge that only
    ever adds reads the removal straight back out of `base`, so promoting an
    ignored app landed it in `games` while leaving it in `non_games`, and the
    Games pane went on listing it under "Not games" as though nothing had
    happened. The same shape of merge runs in three places - the local save,
    the sync absorb and the GitHub push - so the app undid the promotion
    locally and then again on the next sync.

    `overlay` is always the more recent view (this machine's live state, or
    the local file weighed against a remote), so anything it has classified
    wins outright and is dropped from the opposite bucket. Additions made
    elsewhere still survive, which is the property the merge existed for.
    """
    # A key sitting in both buckets of the *same* side is damage from the old
    # union merge, not two opinions - and that damage can live in `base` just
    # as easily as in `overlay` (a remote/on-disk copy nobody has reclassified
    # since the old merge corrupted it). Heal each side on its own terms
    # before merging, or an unhealed `base` entry neither side has a fresh
    # opinion on would survive the union untouched and get written straight
    # back out - which is exactly how GameSync.push() kept re-uploading
    # stale double-filing to the shared store. Treating a same-side double
    # file as two opinions would also make the two strips below cancel: games
    # removes it from non_games, then non_games removes it from games, and
    # the exe vanishes from the list entirely. games wins, same rule as
    # Classifier._heal.
    base_games = dict(base.get("games") or {})
    base_non = dict(base.get("non_games") or {})
    for key in list(base_non):
        if key in base_games:
            base_non.pop(key, None)
    overlay_games = dict(overlay.get("games") or {})
    overlay_non = dict(overlay.get("non_games") or {})
    for key in list(overlay_non):
        if key in overlay_games:
            overlay_non.pop(key, None)
    games = {**base_games, **overlay_games}
    non_games = {**base_non, **overlay_non}
    for key in overlay_games:
        non_games.pop(key, None)
    for key in overlay_non:
        games.pop(key, None)
    return {"games": games, "non_games": non_games}


class Classifier:
    def __init__(self, on_log=None, on_saved=None):
        self.on_log = on_log or (lambda msg: None)
        # Fired (best-effort) right after the local games.json is written, so a
        # sync layer can push the change up to GitHub. Kept decoupled: the
        # classifier neither knows nor cares what's on the other end.
        self.on_saved = on_saved or (lambda data: None)
        self._lock = threading.Lock()
        self._data = self._load()
        self._steam_index = {}  # installdir_lower -> display name
        self._steam_index_loaded = False
        self._pending_manual = {}  # key -> (basenames, suggested_name) awaiting a GUI prompt
        self._in_review = set()  # keys currently being handled by the GUI

    def log(self, msg):
        self.on_log(msg)

    # ---- persistence ----
    def _load(self):
        if os.path.exists(DATA_FILE):
            try:
                with open(DATA_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    data.setdefault("games", {})
                    data.setdefault("non_games", {})
                    return self._heal(data)
            except (OSError, json.JSONDecodeError):
                self.log(f"[Classifier] {DATA_FILE} was corrupt, starting fresh.")
        return {"games": {}, "non_games": {}}

    def _heal(self, data):
        """Repair entries the old union merge left in both buckets.

        Until merge_classifications existed, a reclassification added to one
        bucket without ever removing from the other, so a promoted app ended up
        filed as both a game and a non-game - starrail.exe really was, in two
        of the three game lists on this machine. The Games pane then listed it
        on both sides, which is what "I can't change non games into games"
        looked like from the outside.

        `games` wins: its entry carries a display name and a source, so it is a
        deliberate decision, where a non_games entry is a bare True. Healing on
        load means every machine and the synced copy fix themselves without
        anyone editing JSON by hand.
        """
        both = set(data["games"]) & set(data["non_games"])
        for basename in both:
            data["non_games"].pop(basename, None)
        if both:
            self.log(f"[Classifier] Repaired {len(both)} app(s) filed as both "
                     f"game and non-game: {', '.join(sorted(both))}.")
        return data

    def _save(self):
        # Merge with what's currently on disk before writing, rather than
        # blindly overwriting - if this file lives in a synced folder
        # (OneDrive) shared with another machine, a plain overwrite would
        # silently discard whatever the other machine classified since this
        # process started.
        on_disk = {"games": {}, "non_games": {}}
        if os.path.exists(DATA_FILE):
            try:
                with open(DATA_FILE, "r", encoding="utf-8") as f:
                    on_disk = json.load(f)
            except (OSError, json.JSONDecodeError):
                pass
        # Heal the disk copy too, not just the one _load() read at startup.
        # merge_classifications only strips a key from the opposite bucket
        # when the *overlay* has an opinion on it, so a double-filed entry
        # this process never touched survived every save - and was only ever
        # repaired by a restart, until the next sync conflict put it back.
        on_disk.setdefault("games", {})
        on_disk.setdefault("non_games", {})
        on_disk = self._heal(on_disk)
        self._data = merge_classifications(on_disk, self._data)
        # Write-then-rename: a crash (or a OneDrive sync grabbing the file)
        # mid-write must never leave games.json truncated - the next load
        # would read that as "no classifications" and every game would need
        # re-teaching.
        write_json_atomic(DATA_FILE, self._data, indent=2, sort_keys=True)
        try:
            self.on_saved(self._data)
        except Exception as exc:
            self.log(f"[Sync] on_saved hook failed: {exc}")

    def snapshot(self):
        """A copy of the current classification data, safe to hand to the sync
        layer without it seeing mid-mutation state."""
        with self._lock:
            return {
                "games": dict(self._data.get("games", {})),
                "non_games": dict(self._data.get("non_games", {})),
            }

    def absorb(self, external):
        """Merge a classification set pulled from elsewhere (GitHub) into the
        local one. Local entries win on conflict - a decision made on this
        machine isn't second-guessed by the remote. Returns how many new
        entries were added, and persists if anything changed."""
        if not external:
            return 0
        with self._lock:
            known = set(self._data.get("games", {})) | set(self._data.get("non_games", {}))
            self._data = self._heal(merge_classifications(external, self._data))
            # Count keys this machine had never seen, not the change in total.
            # A remote reclassification moves an entry between buckets and
            # leaves the total identical, and a local one shrinks it - both
            # would otherwise report a nonsense "pulled N".
            merged = set(self._data["games"]) | set(self._data["non_games"])
            added = len(merged - known)
            # Save while the lock is held, same as mark_game. on_saved only
            # schedules a push; it must not call back into the classifier
            # synchronously or this would deadlock.
            if merged != known:
                self._save()
        return added

    # ---- Steam index (lazy, refreshed on demand) ----
    def refresh_steam_index(self):
        self.log("[Steam] Scanning installed Steam games...")
        self._steam_index = steam_scanner.build_steam_game_index(log=self.log)
        self._steam_index_loaded = True
        self.log(f"[Steam] Found {len(self._steam_index)} Steam game(s).")

    def register_all_steam_games(self, on_progress=None):
        """Proactively walk every installed Steam app - not just ones
        you've already run - and register real games up front, so their
        folder/classification exists before you ever launch them. Games
        Steam itself confirms (type "game") register automatically; the
        rest get queued for you to confirm instead of being silently marked
        non-game, since Steam's own tagging isn't always right for
        borderline creative/utility software.
        """
        on_progress = on_progress or (lambda name: None)
        manifests = steam_scanner.scan_app_manifests()
        registered = []
        for info in manifests.values():
            on_progress(info["name"])
            install_path = info.get("path")
            if not install_path or not os.path.isdir(install_path):
                continue

            is_game, store_name = steam_scanner.classify_appid(info["appid"], log=self.log)
            display_name = store_name or info["name"]

            exe_basenames = set()
            for _root, _dirs, files in os.walk(install_path):
                for fname in files:
                    if fname.lower().endswith(".exe"):
                        exe_basenames.add(fname.lower())

            unresolved = []
            for basename in exe_basenames:
                with self._lock:
                    already_known = (
                        basename in self._data["games"] or basename in self._data["non_games"]
                    )
                if already_known or basename in DENYLIST:
                    continue
                if _looks_like_installer_helper(basename):
                    self.mark_non_game(basename)
                    continue
                if is_game:
                    self.mark_game(basename, display_name, source="steam")
                    registered.append(basename)
                else:
                    unresolved.append(basename)

            # One review prompt per *app*, not per bundled executable - some
            # apps Steam doesn't tag as "game" (e.g. Wallpaper Engine) ship
            # 20+ helper .exe's, and asking about each individually would be
            # a wall of near-identical popups for a single decision.
            if unresolved and self.queue_app_for_manual_review(display_name, unresolved):
                self.log(f"[Steam] Not sure about {display_name} ({len(unresolved)} exe(s)) - added to review queue.")

        self._steam_index_loaded = True
        return registered

    def _steam_installdir_for_path(self, exe_path):
        """If exe_path lives under .../steamapps/common/<installdir>/..., return installdir."""
        norm = exe_path.replace("\\", "/").lower()
        marker = "/steamapps/common/"
        idx = norm.find(marker)
        if idx == -1:
            return None
        rest = norm[idx + len(marker):]
        return rest.split("/", 1)[0] if rest else None

    # ---- classification ----
    def display_lookup(self, name):
        """Basename whose display_name equals ``name`` (case-insensitive).

        The reverse of the usual direction: given a human label (an OBS
        scene name, say), find the game the user already classified under
        it. Exact match only - a generic scene like "Game" or "Just
        Chatting" can never match, because nothing was ever classified
        under that name. None when there is no such game.
        """
        needle = (name or "").strip().lower()
        if not needle:
            return None
        with self._lock:
            for basename, info in self._data["games"].items():
                if (info.get("display_name") or "").strip().lower() == needle:
                    return basename
        return None

    def peek(self, exe_path, proc_name):
        """Cached-only classify: never scans Steam or touches the network.

        For UI-thread callers that need an answer immediately (manual-stop
        hold-off labelling) a lazy refresh_steam_index() here would block
        the window on a synchronous Steam Store request. When only a fresh
        scan could decide, this returns ("unknown", None) and leaves the
        decision to the monitor loop, which classifies off-thread.
        """
        basename = os.path.basename(exe_path).lower() if exe_path else (proc_name or "").lower()
        if not basename:
            return "unknown", None
        with self._lock:
            if basename in self._data["games"]:
                return "game", self._data["games"][basename]["display_name"]
            if basename in self._data["non_games"]:
                return "non_game", None
        known = KNOWN_GAMES.get(basename)
        if known:
            return "game", known
        if not self._steam_index_loaded:
            return "unknown", None
        installdir = self._steam_installdir_for_path(exe_path)
        if installdir and installdir in self._steam_index:
            return "game", self._steam_index[installdir]
        return "unknown", None

    def classify(self, exe_path, proc_name):
        """Return ("game", display_name) / ("non_game", None) / ("unknown", None)."""
        basename = os.path.basename(exe_path).lower() if exe_path else proc_name.lower()

        with self._lock:
            if basename in self._data["games"]:
                return "game", self._data["games"][basename]["display_name"]
            if basename in self._data["non_games"]:
                return "non_game", None

        if basename in DENYLIST or _looks_like_installer_helper(basename):
            self.mark_non_game(basename)
            return "non_game", None

        known = KNOWN_GAMES.get(basename)
        if known:
            self.mark_game(basename, known, source="builtin")
            return "game", known

        if exe_path:
            if not self._steam_index_loaded:
                self.refresh_steam_index()
            installdir = self._steam_installdir_for_path(exe_path)
            if installdir and installdir in self._steam_index:
                display_name = self._steam_index[installdir]
                self.mark_game(basename, display_name, source="steam")
                return "game", display_name
            if installdir:
                # Installed via Steam but Steam says it's not a "game" (tool/dlc/server)
                self.mark_non_game(basename)
                return "non_game", None

        return "unknown", None

    def mark_game(self, basename, display_name, source="manual"):
        basename = basename.lower()
        with self._lock:
            prev = self._data["games"].get(basename)
            entry = dict(prev) if isinstance(prev, dict) else {}
            entry["display_name"] = display_name
            entry["source"] = source
            self._data["games"][basename] = entry
            self._data["non_games"].pop(basename, None)
            self._save()
        self.log(f"[Classifier] {basename} -> game ({display_name}) [{source}]")

    def set_display_name(self, basename, display_name):
        """Rename the folder/display name without dropping profile / appid."""
        basename = (basename or "").lower()
        display_name = (display_name or "").strip()
        if not basename or not display_name:
            return False
        with self._lock:
            prev = self._data["games"].get(basename)
            if not isinstance(prev, dict):
                return False
            entry = dict(prev)
            entry["display_name"] = display_name
            if entry.get("source") == "shared":
                entry["source"] = "manual"      # nobody renames a game they don't have
            self._data["games"][basename] = entry
            self._save()
        self.log(f"[Classifier] {basename} renamed -> {display_name}")
        return True

    def set_capture(self, basename, mode):
        """Remember record / buffer / both. None clears it back to the default."""
        basename = (basename or "").lower()
        if mode is not None and mode not in CAPTURE_MODES:
            return False
        with self._lock:
            prev = self._data["games"].get(basename)
            if not isinstance(prev, dict):
                return False
            entry = dict(prev)
            if mode:
                entry["capture"] = mode
            else:
                entry.pop("capture", None)
            self._data["games"][basename] = entry
            self._save()
        label = mode or "default"
        self.log(f"[Classifier] {basename} capture -> {label}")
        return True

    def mark_non_game(self, basename):
        basename = basename.lower()
        with self._lock:
            self._data["non_games"][basename] = True
            self._data["games"].pop(basename, None)
            self._save()

    # ---- manual-review queue, drained by the GUI/tray ----
    # Each pending item is keyed by either a single exe basename (the
    # reactive "unrecognized running app" case, where we don't have a real
    # name to suggest) or a Steam display name (the proactive rescan case,
    # where one app can bundle many .exe's - EAAntiCheat, Wallpaper Engine,
    # etc. - and should be asked about once, not once per bundled exe).
    def queue_for_manual_review(self, basename):
        return self._queue_review(basename, [basename], suggested_name=None)

    def queue_app_for_manual_review(self, display_name, basenames):
        return self._queue_review(display_name, basenames, suggested_name=display_name)

    def _queue_review(self, key, basenames, suggested_name):
        with self._lock:
            # Skip anything already queued *or* already being shown to the
            # user right now - otherwise the background monitor thread keeps
            # re-queuing the same app every poll tick for as long as the GUI
            # dialog(s) are open (e.g. while the user is typing a folder
            # name), since classify() still says "unknown" until the answer
            # is actually saved.
            if key in self._pending_manual or key in self._in_review:
                return False
            self._pending_manual[key] = (list(basenames), suggested_name)
            return True

    def peek_pending_reviews(self):
        """Read the manual-review queue WITHOUT draining it.

        The Games pane shows what's awaiting a decision; the dialog flow in
        _poll_manual_review is what actually resolves it. Displaying must not
        pop, or the pane would silently swallow the prompt the user is waiting
        for. Includes items currently on screen (`_in_review`) so a queue of one
        doesn't read as empty while its dialog is open.
        """
        with self._lock:
            names = [name or key for key, (_basenames, name) in self._pending_manual.items()]
            return names + sorted(self._in_review - set(self._pending_manual))

    def pop_pending_reviews(self):
        """Returns [(key, basenames, suggested_name), ...]."""
        with self._lock:
            pending = dict(self._pending_manual)
            self._pending_manual.clear()
            self._in_review.update(pending.keys())
            return [(key, basenames, name) for key, (basenames, name) in pending.items()]

    def pop_pending_item(self, key):
        """Remove one pending review and return (basenames, suggested_name).

        Public shape of the private reach-in spike/app.py's classify_pending
        was doing (`_classifier._lock` / `_pending_manual` directly). Returns
        None when nothing is pending under that key.
        """
        key = (key or "").strip()
        with self._lock:
            return self._pending_manual.pop(key, None)

    def finish_review(self, key):
        with self._lock:
            self._in_review.discard(key)

    def resolve_review(self, basenames, is_game, display_name=None):
        if is_game:
            for basename in basenames:
                self.mark_game(basename, display_name, source="manual")
        else:
            for basename in basenames:
                self.mark_non_game(basename)
