import json
import os
import threading

from . import design_v3
from .app_log import log_to_file
from .paths import APP_DIR

CONFIG_FILE = os.path.join(APP_DIR, "config.json")


def default_recording_root():
    """Clips folder for a machine that has never been configured.

    An existing config.json keeps whatever path it already has. This only
    fills the gap on first run, and it does not assume a second drive.
    """
    return os.path.join(os.path.expanduser("~"), "Videos", "Nebula")


DEFAULTS = {
    "obs_host": "localhost",
    "obs_port": 4455,
    "obs_password": "",
    "recording_root": default_recording_root(),
    # What a game does on launch when that game has no choice of its own.
    # record = a full clip (today's behaviour). buffer = replay buffer only.
    # both = a full clip and the buffer.
    "default_capture_mode": "record",
    "idle_timeout_seconds": 90,
    # OBS idle scene (obsauto/idle_scene.py): while nothing is recorded OBS
    # shows the paper town; it switches back before any recording starts.
    "idle_scene_enabled": True,
    "idle_scene_name": "Nebula Idle",
    "poll_interval_seconds": 1,
    # Clips shorter than this get auto-deleted right after they finish -
    # catches junk from a game window that briefly flickered rather than an
    # actual play session.
    "min_clip_seconds": 15,
    # ---- instant replay (spec 7a) ----
    # OBS's own rolling RAM buffer. Nebula arms it, asks for the save, and
    # files the result into <recording_root>/<game>/<replay_subfolder>/.
    # Replays deliberately ignore min_clip_seconds - they're intentional.
    "replay_enabled": True,
    "replay_seconds": 30,               # 10-300
    "replay_hotkey": "f9",
    "replay_hotkey_scancode": 67,       # bound by scan code, like the toggle
    "replay_subfolder": "Replays",
    "replay_arm_with_monitoring": True,
    # Local UDP port that saves the buffer on any datagram (Stream Deck,
    # home automation, future macropad). 0 = off. Loopback bind only.
    "replay_udp_port": 0,
    "replay_only_for_games": True,
    # 7f's one-time "ffmpeg isn't installed" row in Settings. Not a Field -
    # it's a dismissal record, not something to edit.
    "ffmpeg_notice_dismissed": False,
    # Remote-clip fetch cache cap (GB). Oldest-mtime-first pruning under this
    # ceiling; 0 disables. Reader falls back to the same default if absent,
    # but Settings renders from DEFAULTS, so it belongs here too.
    "clip_cache_max_gb": 50,
    # ---- storage forecast + cull (spec 7c) ----
    # The forecast states a date rather than a percentage. Culling moves files
    # to the Recycle Bin, never unlinks, always excludes replays and marked
    # clips, and never runs while recording.
    "cull_after_days": 30,            # 0 = off
    "cull_keep_marked": True,
    "cull_auto": False,               # ask first, always
    "disk_warn_days": 3,              # one toast at this threshold, once a day
    "disk_block_below_gb": 20,        # below this the hero refuses to start
    # ---- appearance (the other half of customise) ----
    # Customise mode makes the layout yours; these make the surface it sits on
    # yours. Each is a CSS-variable override on :root over tokens that already
    # exist - see design_v3.ACCENTS / DENSITIES / RADII / MOTION_MODES and
    # SCENES / LAYOUTS for the menus and why they are menus rather than free
    # fields. The ground colours are deliberately not in here: six accents over
    # one ground is a design system, a colour picker is a support burden.
    "appearance_accent": design_v3.ACCENT_DEFAULT,
    "appearance_density": design_v3.DENSITY_DEFAULT,
    "appearance_radius": design_v3.RADIUS_DEFAULT,
    "appearance_motion": design_v3.MOTION_DEFAULT,
    "appearance_scene": design_v3.SCENE_DEFAULT,
    "appearance_layout": design_v3.LAYOUT_DEFAULT,
    # ---- command palette (spec 7e) ----
    "palette_hotkey": "ctrl+k",       # blank = no global palette key
    # Off for a new install. HoYoPlay runs elevated, and the dial hook
    # cannot see keys aimed at an admin window unless Nebula is admin too.
    # Turning it on asks Windows and restarts. See obsauto/admin_launch.py.
    "run_as_administrator": False,
    # DualSense touchpad as a second dial: click to open, swipe to move,
    # click to run, swipe left to close. The pad is read beside the game,
    # so a title that uses the touchpad still sees the click.
    "dial_from_dualsense": True,
    # Legacy folder-based sync for games.json / steam_appid_cache.json (was
    # OneDrive). Superseded by the GitHub sync below, which is instant and
    # reliable; leave blank. Kept so an old config still resolves.
    "sync_folder": "",
    # ---- game-list sync via GitHub (instant cross-device) ----
    # A private repo Nebula pulls on startup and pushes to after each
    # classification change. All three blank = feature off (local only).
    # github_token is kept in this local, gitignored config and never synced.
    "github_token": "",
    "github_gamedata_repo": "",   # "owner/name", e.g. "you/nebula-gamedata"
    "github_gamedata_path": "games.json",
    # Public classification list every install pulls on launch. Hosted on
    # GitHub, not on this PC. Blank turns the pull off. Upload is a separate
    # button and needs github_token.
    "shared_games_url": (
        "https://raw.githubusercontent.com/theoriginalcheese/nebula/"
        "shared-games/data/classifications.json"
    ),
    # When nas_offload_root is set, also keep games.json on the NAS
    # ({root}/.nebula/games.json) so Alien + Strix share classifications
    # without a GitHub token. GitHub sync above remains optional.
    "games_sync_nas": True,
    # ---- recording offload to the NAS ----
    # After a clip is finalized it's copied to nas_offload_root/<game>/ and
    # byte-verified (SHA-256) before, in "move" mode, the local original is
    # removed. Blank root = feature off. The NAS path must be reachable as a
    # normal filesystem path (a mapped drive like "Z:/OBS Recordings" or a UNC
    # path); set it per-machine. "copy" keeps both copies, "move" frees local.
    "nas_offload_root": "",
    "nas_offload_mode": "copy",
    # YYYY-MM tier under each game folder on the NAS (from the clip's own
    # mtime, so a backlog files into its month). Off by default: existing
    # layouts don't move until asked.
    "nas_offload_date_folders": False,
    # Hours between automatic backlog scans when the NAS path is reachable
    # (Tailscale online / mapped drive up). 0 = manual Sync now only; the
    # per-clip queue from finished recordings still drains either way.
    "nas_offload_interval_hours": 24,
    # Prefer TeraCopy for the bulk write when installed. On WiFi/Tailscale the
    # built-in streamer is often faster; set false on those machines. Empty /
    # missing teracopy_path still auto-discovers when this is true.
    "nas_offload_use_teracopy": True,
    # Optional: after the copy, SHA-256 the destination on the NAS itself via
    # SSH (BatchMode) instead of reading the file back over SMB. Same safety,
    # roughly half the network cost. Both blank = SMB re-read (old behaviour).
    # unix_root is the absolute Linux path that mirrors nas_offload_root.
    "nas_offload_ssh_host": "",
    "nas_offload_unix_root": "",
    # Optional absolute path to TeraCopy.exe; blank = auto-discover.
    "teracopy_path": "",
    # When true, pick between nas_offload_root_lan (same site as the NAS)
    # and nas_offload_root_remote (Tailscale UNC) using Tailscale CurAddr /
    # ping RTT — not a shared home subnet alone. Default false so a machine
    # with a fixed mapped drive keeps nas_offload_root.
    "nas_offload_auto_lan": False,
    "nas_offload_root_lan": "",
    "nas_offload_root_remote": "",
    # ---- Moonlight remote play (client) ----
    # Nebula launches Moonlight's CLI; it does not embed the stream. Blank
    # host disables Connect. App is usually "Desktop" for a full session.
    # The Remote page is off until someone wants it. remote_app_path swaps
    # Moonlight for another streaming app (Parsec, Steam Link and so on).
    "remote_page": False,
    "remote_app_path": "",
    "moonlight_path": "C:/Program Files/Moonlight Game Streaming/Moonlight.exe",
    "moonlight_host": "",
    "moonlight_app": "Desktop",
    "moonlight_display_mode": "borderless",
    # Used to auto-launch OBS if it isn't already running (at startup, and
    # again if it crashes/closes mid-session). Skipped silently if this path
    # doesn't exist on this machine - just set it per-machine if different.
    "obs_path": "C:/Program Files/obs-studio/bin/64bit/obs64.exe",
    # How often (seconds) to retry launching+connecting to OBS while
    # disconnected, either at startup or after an unexpected drop.
    "reconnect_interval_seconds": 10,
    # While any of these apps is producing audio (e.g. friends talking in a
    # Discord voice call), recording won't auto-pause even if you're locally
    # idle. Empty list disables the keep-alive.
    "keep_alive_audio_processes": ["discord.exe", "rustcord.exe"],
    # Global hotkey that toggles monitoring on/off from anywhere (even mid-
    # game). A `keyboard`-package binding string, e.g. "f12" or "ctrl+alt+r".
    # This is also the label drawn on the keycap hint in the title bar.
    # Empty = no hotkey, the default: a stray press used to cut recordings
    # mid-game. Pause monitoring is still on the window and the tray.
    "toggle_hotkey": "",
    # Optional: bind this exact *physical* key (scan code) instead of resolving
    # `toggle_hotkey` as text. Needed when a character maps to more than one
    # scan code - "`" resolves to both 41 (the real backtick key) and 40, and 40
    # is also the apostrophe key, so binding by name would suppress apostrophes
    # system-wide. 41 = the backtick/grave key left of "1". None = bind by name.
    "toggle_hotkey_scancode": None,
    # After a manual Stop, wait this many seconds before offering "Record
    # again?" for the same still-running game. A different game prompts as
    # soon as it is detected. 0 = prompt for the same game immediately too.
    "holdoff_same_game_seconds": 60,
    # After a game process exits and recording stops, wait this many seconds
    # before auto-starting the *same* game again. Other games still auto-
    # record immediately. 0 = no reopen quiet window.
    "same_game_reopen_cooldown_seconds": 30,
}


_save_lock = threading.Lock()


def load_config():
    config = dict(DEFAULTS)
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                saved = json.load(f)
            config.update(saved)
            # Someone who already streams keeps the page they were using.
            if "remote_page" not in saved:
                config["remote_page"] = bool(str(saved.get("moonlight_host") or "").strip())
        except (OSError, json.JSONDecodeError) as exc:
            # Corrupt or unreadable: defaults win, but never silently. A
            # bare `pass` here meant every setting could vanish without a
            # trace. Quarantine the broken file so the next save starts
            # clean instead of re-failing every load.
            log_to_file("[Config] %s unreadable (%s) - using defaults."
                        % (CONFIG_FILE, exc))
            try:
                os.replace(CONFIG_FILE, CONFIG_FILE + ".corrupt")
            except OSError:
                pass
    else:
        save_config(config)
    return config


def save_config(config):
    # Write-then-replace: a crash mid-save must not truncate config.json
    # (which load_config would then treat as corrupt -> all settings reset).
    # One at a time: every caller's thread shares the same temporary file.
    with _save_lock:
        tmp = CONFIG_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(config, f, indent=2, sort_keys=True)
        os.replace(tmp, CONFIG_FILE)
