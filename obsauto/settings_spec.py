"""What the Settings view can edit, described once.

Kept out of gui.py deliberately. Two reasons:

- Parsing and validation are pure functions here, so they can be tested without
  a desktop session (gui.py needs a real Tk window for anything at all).
- Adding a setting should be one entry in FIELDS, not another hand-positioned
  row of canvas coordinates. The view walks this list and renders whatever it
  finds, so the two can't drift out of step.

This covers `config.DEFAULTS` exactly - every key there has a field, and every
field names a real key (a test asserts both). `dashboard_grid` is the one config
key not represented, and it isn't in DEFAULTS either: it's written by the
dashboard's own Customise mode, which owns it.
"""

import os

from . import design_v3

# ---- field kinds ----------------------------------------------------------
# text          free string
# path          free string that names a file/folder; a missing one is a
#               warning, never an error (a NAS or removable drive is allowed to
#               be absent right now and appear later)
# secret        free string, masked in the UI (tokens/passwords)
# int           whole number, optionally range-bounded
# optional_int  whole number or blank (blank means None, i.e. "unset")
# list          comma-separated strings -> list[str]
# choice        one of `choices`


class Field:
    __slots__ = ("key", "label", "kind", "group", "hint", "minimum", "maximum",
                 "choices", "restart")

    def __init__(self, key, label, kind="text", group="", hint="",
                 minimum=None, maximum=None, choices=(), restart=False):
        # `restart` is either False (applies live) or the reason it can't, so
        # the view can say *why* rather than just refusing to be helpful.
        self.key = key
        self.label = label
        self.kind = kind
        self.group = group
        self.hint = hint
        self.minimum = minimum
        self.maximum = maximum
        self.choices = tuple(choices)
        self.restart = restart

    def __repr__(self):  # pragma: no cover - debugging aid
        return f"<Field {self.key} ({self.kind})>"


# ---- groups, in the order the view stacks them ---------------------------
GROUPS = (
    ("obs", "OBS connection",
     "The port and password come from OBS's own Tools \u2192 WebSocket "
     "Server Settings. Needs obs-websocket v5."),
    ("recording", "Recording",
     "Where clips land, and how eagerly Nebula starts and pauses them."),
    ("replay", "Instant replay",
     "OBS keeps the last few seconds in RAM. One key writes them to disk, with "
     "no session recording running. Replays never get auto-culled."),
    ("hotkey", "Hotkey",
     "One global key toggles monitoring from anywhere, even mid-game. "
     "Run as administrator is what lets the dial hear the knob while "
     "HoYoPlay, or another admin window, is in front."),
    ("gamesync", "Game list sync",
     "Every install pulls the same games and non-games list from GitHub on "
     "launch. Upload sends this PC's list there (names only, no clips). A "
     "private repo and a NAS are optional extras."),
    ("offload", "NAS offload",
     "Finished clips are copied to the NAS and byte-verified before anything "
     "local is touched. A daily scan (when the NAS is online) and Sync now "
     "catch anything that finished while you were offline."),
    ("remote", "Remote streaming",
     "Launch Moonlight from Nebula. Set the Sunshine host (Tailscale IP or "
     "name) and the app to stream — usually Desktop. Nebula does not embed "
     "the video; Moonlight opens as its own window."),
    ("storage", "Storage",
     "How long the disk lasts at your current rate, and the two things that "
     "change it. Culling moves files to the Recycle Bin - never a hard delete."),
    ("appearance", "Appearance",
     "What runs behind the window, where the page buttons sit, and how tight, "
     "how round and how lively it is. Changes show straight away."),
    ("updates", "Updates",
     "Nebula checks GitHub on its own. When something newer is there, "
     "Update now installs it and restarts."),
    ("legacy", "Legacy",
     "Superseded, kept so an older config still resolves."),
)

FIELDS = (
    # ---- OBS ----
    Field("obs_host", "Host", "text", "obs",
          hint="Machine running obs-websocket. Normally localhost."),
    Field("obs_port", "Port", "int", "obs", minimum=1, maximum=65535,
          hint="OBS's WebSocket server port (4455 unless you changed it)."),
    Field("obs_password", "Password", "secret", "obs",
          hint="Blank unless you ticked authentication in OBS."),
    Field("obs_path", "OBS executable", "path", "obs",
          hint="Used to launch OBS when it isn't already running. Skipped "
               "silently if this path doesn't exist here."),
    Field("reconnect_interval_seconds", "Reconnect every", "int", "obs",
          minimum=1, maximum=3600,
          hint="Seconds between retries while OBS is unreachable."),

    # ---- Recording ----
    Field("recording_root", "Recording root", "path", "recording",
          hint="Per-game folders are created in here."),
    Field("default_capture_mode", "When a game launches", "choice", "recording",
          choices=("record", "buffer", "both"),
          hint="The default for games you haven't set individually. "
               "Record starts a clip. Buffer only arms the replay buffer "
               "(save it with the replay key). Both does both. "
               "Change one game from its row in Games."),
    Field("idle_timeout_seconds", "Idle timeout", "int", "recording",
          minimum=1, maximum=3600,
          hint="Recording pauses itself after this long with no input."),
    Field("min_clip_seconds", "Minimum clip", "int", "recording",
          minimum=0, maximum=3600,
          hint="Shorter clips go to the Recycle Bin when they finish. "
               "It catches a game window that only flickered. "
               "Measured as what OBS actually wrote, so sitting paused does "
               "not save a short clip. 0 keeps everything."),
    Field("poll_interval_seconds", "Poll interval", "int", "recording",
          minimum=1, maximum=60,
          hint="Seconds between foreground-window checks."),
    Field("idle_scene_enabled", "Paper town while idle", "bool", "recording",
          hint="OBS shows the paper town while nothing is recording, and "
               "switches back before a recording starts."),

    # ---- Instant replay (7a) ----
    Field("replay_enabled", "Instant replay", "bool", "replay",
          hint="Arm OBS's replay buffer so the last few seconds can be saved "
               "on a key press."),
    Field("replay_seconds", "Buffer length", "int", "replay",
          minimum=10, maximum=300,
          hint="Seconds held in RAM. Roughly (bitrate ÷ 8) × seconds "
               "× 1.1 megabytes — shown live on the dashboard module."),
    Field("replay_hotkey", "Save key", "text", "replay",
          hint="Pressed anywhere, including inside a game. Bound by scan code, "
               "so it works whatever the keyboard layout."),
    Field("replay_hotkey_scancode", "Save key scan code", "optional_int", "replay",
          minimum=0, maximum=65535,
          hint="Optional. Binds this exact physical key rather than resolving "
               "the name (67 is F9). Blank = bind by name."),
    Field("replay_subfolder", "Replay folder", "text", "replay",
          hint="Created inside each game's folder. Replays land here rather "
               "than beside full recordings."),
    Field("replay_arm_with_monitoring", "Arm with monitoring", "bool", "replay",
          hint="Arm the buffer whenever monitoring is on, rather than waiting "
               "for a game to be detected."),
    Field("replay_udp_port", "UDP trigger port", "int", "replay",
          minimum=0, maximum=65535,
          hint="Optional. Any packet to 127.0.0.1:<port> saves the buffer - "
               "for Stream Deck buttons, home automation or a macro pad. "
               "Loopback only; 0 turns it off."),
    Field("replay_only_for_games", "Games only", "bool", "replay",
          hint="Keep the buffer disarmed while the foreground app isn't a "
               "game, so it isn't holding your desktop in RAM."),
    Field("keep_alive_audio_processes", "Audio keep-alive", "list", "recording",
          hint="Comma-separated executables. While one of them is producing "
               "sound (friends talking in Discord), recording won't auto-pause "
               "on idle. Empty disables the keep-alive."),

    # ---- Storage (7c) ----
    Field("cull_after_days", "Cull clips older than", "int", "storage",
          minimum=0, maximum=3650,
          hint="Days. Clips older than this can be culled to the Recycle Bin "
               "from the Storage card. 0 turns culling off entirely."),
    Field("cull_keep_marked", "Keep marked clips", "bool", "storage",
          hint="A marked clip is never culled. Replays are never culled "
               "either, whatever this says."),
    Field("cull_auto", "Cull without asking", "bool", "storage",
          hint="Off by default and worth leaving off — with it on, the cull "
               "runs on its own instead of showing you the count first."),
    Field("disk_warn_days", "Warn when days left below", "int", "storage",
          minimum=0, maximum=365,
          hint="One toast at this threshold, at most once a day. 0 = silent."),
    Field("disk_block_below_gb", "Refuse to record below", "int", "storage",
          minimum=0, maximum=10000,
          hint="Gigabytes free. Below this the hero card won't start a "
               "recording — better than one that dies mid-session."),
    Field("clip_cache_max_gb", "Clip cache cap", "int", "storage",
          minimum=0, maximum=2000,
          hint="Gigabytes of C: the NAS clip cache may fill before the "
               "oldest cached copies are removed (NAS originals are never "
               "touched). 0 = no cap."),

    # ---- Hotkey ----
    Field("toggle_hotkey", "Toggle key", "text", "hotkey",
          hint="A keyboard-package binding such as f12 or ctrl+alt+r. Also "
               "what's drawn on the keycap in the nav rail. Blank = no hotkey."),
    Field("palette_hotkey", "Command palette", "text", "hotkey",
          hint="Opens the palette from anywhere, including over a game. "
               "Blank = no global key."),
    Field("toggle_hotkey_scancode", "Scan code", "optional_int", "hotkey",
          minimum=0, maximum=65535,
          hint="Optional. Binds this exact physical key instead of resolving "
               "the name \u2014 needed when one character maps to several scan "
               "codes (41 is the backtick key). Blank = bind by name."),
    Field("run_as_administrator", "Run as administrator", "bool", "hotkey",
          hint="The dial hears the knob while HoYoPlay or another admin "
               "window is in front only when Nebula is administrator too. "
               "Turning this on asks Windows and restarts Nebula. Leave it "
               "off if you do not want that. A recording in progress waits "
               "until the next start."),
    Field("dial_from_dualsense", "Dial from the PS5 touchpad", "bool", "hotkey",
          hint="Click the DualSense touchpad to open the dial, swipe up or "
               "down to move, click again to run the row, swipe left to "
               "close. The game still sees the click. Turn this off if a "
               "game needs the pad to itself."),

    # ---- game-list sync (NAS hub + optional GitHub) ----
    Field("games_sync_nas", "Sync via NAS", "bool", "gamesync",
          hint="Keeps games.json on the NAS at {NAS root}/.nebula/games.json "
               "so every PC shares the same list over Tailscale. Needs NAS "
               "root set under Offload. On by default."),
    Field("github_gamedata_repo", "GitHub repo (optional)", "text", "gamesync",
          hint="owner/name of a private repo holding games.json. Optional if "
               "NAS sync is on."),
    Field("github_gamedata_path", "Path in repo", "text", "gamesync",
          hint="File path within that repo."),
    Field("github_token", "GitHub token", "secret", "gamesync",
          hint="Needs repo scope. Stays in this machine's config.json \u2014 "
               "never committed, never carried in the synced games.json. "
               "Required only for Upload."),
    Field("shared_games_url", "Shared list", "text", "gamesync",
          hint="Where installs pull the shared games and non-games from. "
               "The default is a file on GitHub, not this PC. Blank turns "
               "the pull off."),

    # ---- NAS offload ----
    Field("nas_offload_root", "NAS root", "path", "offload",
          hint="Destination for finished clips, e.g. Z:/OBS Recordings or a "
               "UNC path over Tailscale (\\\\nas\\share\\OBS). Blank turns "
               "offload off. Safe to set before the NAS is reachable — clips "
               "queue and retry; Tailscale status is shown when the CLI is "
               "available."),
    Field("nas_offload_mode", "Mode", "choice", "offload",
          choices=("copy", "move"),
          hint="Copy keeps both copies. Move frees local space, but only ever "
               "deletes the original after the NAS copy is SHA-256 verified."),
    Field("nas_offload_date_folders", "Month folders on NAS", "bool", "offload",
          hint="Sorts each game's clips by month, e.g. Elden Ring/2026-08/. "
               "Off puts them straight in the game's folder. Only affects new "
               "copies; nothing already on the NAS moves."),
    Field("nas_offload_interval_hours", "Auto sync every", "int", "offload",
          minimum=0, maximum=168,
          hint="Hours between backlog scans when the NAS is reachable. "
               "24 ≈ daily. 0 turns auto scan off — use Sync now. Clips "
               "still queue the moment a recording finishes either way."),
    Field("nas_offload_use_teracopy", "Use TeraCopy", "bool", "offload",
          hint="On when TeraCopy helps (fast wired NAS). Off uses Nebula's "
               "built-in copier — often faster over WiFi/Tailscale. SHA-256 "
               "verify still always runs before any local delete."),
    Field("nas_offload_ssh_host", "SSH verify host", "text", "offload",
          hint="Optional. SSH alias/host for cheese@NAS (e.g. nas). When set "
               "with Unix root, dest SHA runs on the NAS — no SMB re-read. "
               "Blank keeps the old verify-over-SMB path. Direct to NAS only."),
    Field("nas_offload_unix_root", "SSH Unix root", "text", "offload",
          hint="Linux path that mirrors NAS root, e.g. "
               "/srv/.../50tb/OBS. Required with SSH verify host."),
    Field("teracopy_path", "TeraCopy.exe", "path", "offload",
          hint="Optional. Blank auto-finds TeraCopy when Use TeraCopy is on."),
    Field("nas_offload_auto_lan", "Auto LAN / remote path", "bool", "offload",
          hint="On: switch between the LAN root (same network as the NAS) and "
               "the remote Tailscale root, using Tailscale's live endpoint. "
               "Off: use NAS root only. Leave off when a mapped drive is the "
               "path you want."),
    Field("nas_offload_root_lan", "LAN root (home)", "path", "offload",
          hint="Fast path when this PC is on the same network as the NAS, "
               "e.g. \\\\nas\\share\\OBS. Used only when Auto is on. "
               "Leave blank if you don't have a NAS."),
    Field("nas_offload_root_remote", "Remote root (Tailscale)", "path", "offload",
          hint="Path when you're away, e.g. a Tailscale UNC. Used only when "
               "Auto is on. Leave blank if you don't have a NAS."),

    # ---- Remote streaming (Moonlight client) ----
    Field("remote_page", "Show the Remote page", "bool", "remote",
          hint="Adds a page for streaming from another PC."),
    Field("remote_app_path", "Your own streaming app", "path", "remote",
          hint="Another app to open from the Remote page, such as Parsec. "
               "Blank uses Moonlight."),
    Field("moonlight_path", "Moonlight.exe", "path", "remote",
          hint="Path to Moonlight. Leave the default if you installed to "
               "Program Files; blank falls back to PATH and known locations."),
    Field("moonlight_host", "Host", "text", "remote",
          hint="Sunshine PC — a Tailscale IP or MagicDNS name. Must already "
               "be paired in Moonlight. Blank leaves remote play off."),
    Field("moonlight_app", "App", "text", "remote",
          hint="Sunshine app to launch. Desktop is the full session; other "
               "names must match Sunshine's app list exactly."),
    Field("moonlight_display_mode", "Display mode", "choice", "remote",
          choices=("borderless", "windowed", "fullscreen"),
          hint="How Moonlight draws the stream on this machine."),

    # ---- Appearance ----
    # Choice, never text: the menu IS the constraint. A free hex field would
    # let the accent land somewhere it cannot be read against the ground, and
    # then the ground is a support question rather than a design decision.
    Field("appearance_scene", "Background", "choice", "appearance",
          choices=tuple(design_v3.SCENES),
          hint="A dithered black hole, or a galaxy drawn in characters. Both "
               "warm up while you record."),
    Field("appearance_layout", "Style", "choice", "appearance",
          choices=design_v3.LAYOUTS,
          hint="Picture fills the window with the game's art. Stones stands "
               "everything on one floor. Orbit puts things round the hole."),
    Field("appearance_density", "Density", "choice", "appearance",
          choices=tuple(design_v3.DENSITIES),
          hint="How much space sits between things. Text stays the same size."),
    Field("appearance_radius", "Corners", "choice", "appearance",
          choices=tuple(design_v3.RADII),
          hint="How round buttons, fields and rows are."),
    Field("appearance_motion", "Background motion", "choice", "appearance",
          choices=tuple(design_v3.MOTION_MODES),
          hint="Subtle draws half as often. Off holds a still "
               "picture. It always stops when the window is hidden or a game "
               "has focus."),

    Field("holdoff_same_game_seconds", "Re-record prompt delay", "int", "recording",
          minimum=0, maximum=3600,
          hint="After you hit Stop, wait this many seconds before asking to "
               "record the same game again. A different game asks as soon as "
               "it is detected. 0 = ask immediately for the same game too."),

    Field("same_game_reopen_cooldown_seconds", "Same-game reopen quiet", "int",
          "recording", minimum=0, maximum=3600,
          hint="After a game closes and recording stops, wait this many seconds "
               "before auto-recording that same game again. A different game "
               "still records immediately. 0 = no quiet window."),

    Field("sync_folder", "Sync folder", "path", "legacy",
          restart="the classifier resolves its data path at launch",
          hint="Old folder-based sync for games.json, superseded by the GitHub "
               "sync above \u2014 leave blank. A relative path resolves against "
               "your home folder."),
)

BY_KEY = {field.key: field for field in FIELDS}

# Set once or never. The view folds these under "Advanced" so a group opens on
# the few settings people actually change.
ADVANCED_KEYS = frozenset({
    "obs_path", "reconnect_interval_seconds",
    "poll_interval_seconds", "holdoff_same_game_seconds",
    "same_game_reopen_cooldown_seconds",
    "replay_hotkey_scancode", "replay_subfolder", "replay_udp_port",
    "replay_arm_with_monitoring",
    "toggle_hotkey_scancode",
    "github_gamedata_repo", "github_gamedata_path", "shared_games_url",
    "nas_offload_use_teracopy", "nas_offload_ssh_host", "nas_offload_unix_root",
    "teracopy_path", "nas_offload_auto_lan", "nas_offload_root_lan",
    "nas_offload_root_remote",
    "disk_block_below_gb", "clip_cache_max_gb",
    "moonlight_path", "moonlight_display_mode",
})


# The name a Settings field edits, and the scan code that actually binds.
# register() prefers the scan code, so a leftover pin keeps swallowing the
# old physical key after the name has changed. Tilde stayed on scan 41
# after the toggle name was edited to something else.
_HOTKEY_SCAN = {
    "toggle_hotkey": "toggle_hotkey_scancode",
    "replay_hotkey": "replay_hotkey_scancode",
}


def drop_pinned_scancode(cfg, key):
    """Clear the physical pin when its hotkey name is edited. Returns True
    when a pin was dropped."""
    scan_key = _HOTKEY_SCAN.get(key)
    if not scan_key or cfg.get(scan_key) is None:
        return False
    cfg[scan_key] = None
    return True


def fields_in(group):
    return [field for field in FIELDS if field.group == group]


def _unquote(text):
    """Drop one matching pair of surrounding quotes.

    Windows Explorer's "Copy as path" yields `"D:\\OBS Recordings"`, and a
    pasted path keeping its quotes would break every os.path call downstream
    in a way that's hard to spot in a text field."""
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        return text[1:-1].strip()
    return text


def parse(field, raw):
    """Turn one widget's text into a config value.

    Returns (value, error). `error` is a lower-case fragment meant to be read
    after the field's label ("Port: needs a whole number"), or None on success.
    """
    text = _unquote((raw or "").strip())

    if field.kind in ("text", "path", "secret"):
        return text, None

    if field.kind == "list":
        return [part.strip() for part in text.split(",") if part.strip()], None

    if field.kind == "choice":
        for choice in field.choices:
            if choice.lower() == text.lower():
                return choice, None
        return None, "must be " + " or ".join(field.choices)

    if field.kind == "optional_int" and not text:
        return None, None

    if field.kind == "bool":
        low = text.lower()
        if low in ("1", "true", "yes", "on"):
            return True, None
        if low in ("0", "false", "no", "off"):
            return False, None
        return None, "must be true or false"

    try:
        value = int(text, 10)
    except ValueError:
        return None, "needs a whole number"
    if field.minimum is not None and value < field.minimum:
        return None, f"can't be below {field.minimum}"
    if field.maximum is not None and value > field.maximum:
        return None, f"can't be above {field.maximum}"
    return value, None


def render(field, value):
    """The text a widget should show for a stored config value."""
    if field.kind == "list":
        if isinstance(value, (list, tuple, set)):
            return ", ".join(str(v) for v in value)
        return "" if value is None else str(value)
    if value is None:
        return ""
    return str(value)


def log_value(field, value):
    """What a *log line* may say about a stored value.

    The activity feed is written to nebula.log on disk and shown in the UI,
    so a secret field (OBS password, GitHub token) must never reach it -
    ``%r`` of the value would put the plaintext in both. Secrets log only
    whether they are set; everything else logs its repr as before.
    """
    if field.kind == "secret":
        return "(set)" if value else "(blank)"
    return repr(value)


def parse_all(raw_values):
    """Parse a {key: text} mapping. Returns (values, errors), where `errors` is
    [(field, message)] and `values` holds only the keys that parsed cleanly, so
    a caller can report every problem at once instead of one per attempt."""
    values, errors = {}, []
    for field in FIELDS:
        if field.key not in raw_values:
            continue
        value, error = parse(field, raw_values[field.key])
        if error:
            errors.append((field, error))
        else:
            values[field.key] = value
    return values, errors


def missing_paths(values):
    """Path fields naming something that isn't there (yet).

    Advisory only, never an error: a NAS share, a mapped drive or an external
    recording disk is allowed to be absent at the moment you configure it, and
    refusing the setting would make Nebula impossible to set up ahead of
    mounting - which the offloader is explicitly built to tolerate."""
    missing = []
    for field in FIELDS:
        if field.kind != "path":
            continue
        value = values.get(field.key)
        if not value:
            continue
        path = value
        if not os.path.isabs(path):
            # A relative sync_folder resolves against the user's home dir, the
            # same way main.py._apply_sync_folder() resolves it.
            path = os.path.join(os.path.expanduser("~"), path)
        if not os.path.exists(path):
            missing.append(field)
    return missing


def restart_required(keys):
    """Which of `keys` only take effect after a restart."""
    return [BY_KEY[key] for key in keys if key in BY_KEY and BY_KEY[key].restart]


# Keys that live in config.json but are state rather than settings, so they
# deliberately have no field. Declared here (rather than just being absent) so
# the "every DEFAULTS key is editable" test still catches a setting that was
# added and then forgotten - the exemption has to be written down to apply.
INTERNAL_KEYS = frozenset({
    "ffmpeg_notice_dismissed",   # 7f: the one-time "install ffmpeg" row
    "dashboard_layout",          # 6.8: written by Customise, not by hand
    "dashboard_grid",            # the retired interim key
    # Not a field: idle_scene.py can't follow a rename while running, and the
    # recording scene's own name here would make games record the wrong scene.
    "idle_scene_name",
    "appearance_accent",         # retired in 4.3.0: the scene sets the colours
})
