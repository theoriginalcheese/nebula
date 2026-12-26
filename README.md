# Nebula

**Auto-record by game, auto-sorted by folder.**

Nebula is a Windows tray app that notices when you start a game, tells **OBS** to record it
over obs-websocket v5, and files the clip into a folder named after the game. You never have
to remember to press record. It pauses when you go idle and stops when you quit the game.

- Current source version: **4.3.0** (`obsauto/version.py`).
- Latest download: [releases/latest](https://github.com/theoriginalcheese/nebula/releases/latest).
- Windows 10 or 11. The window is HTML in a WebView2 control, which Windows 11 and any recent
  Edge already include.

---

## Install

**[Download the latest Nebula.exe →](https://github.com/theoriginalcheese/nebula/releases/latest)**

It is one file. There is no installer and nothing to uninstall.

1. Install [OBS Studio](https://obsproject.com/) 28 or newer. In OBS, open
   **Tools → WebSocket Server Settings** and tick **Enable WebSocket server**. Nebula
   cannot do this step for you.
2. Put `Nebula.exe` in a folder of its own, for example `C:\Nebula\`, and run it. The build
   is not code-signed, so Windows says the publisher is unknown: choose **More info → Run
   anyway**, or build it yourself from source (below).
3. The first launch runs a four-step setup:
   1. Welcome.
   2. Connect to OBS, with a **Test connection** button.
   3. Choose a recordings folder. The default is `Videos\Nebula`.
   4. Scan Steam for your games and confirm the toggle key (`ctrl+alt+r`).
4. Nebula goes to the tray and starts watching. Launch a game. If Nebula can't tell whether
   something is a game, it asks once (**It's a game** / **Not a game**) and remembers.

You don't need a NAS, Tailscale, Moonlight, a phone or a GitHub token. Each of those stays
off until you fill it in under Settings, and clips stay on this PC.

> **Where its files live.** `config.json`, `games.json`, `logs\` and the icon cache are
> written **next to the exe**, not in `%APPDATA%`. That is why it wants its own folder.
> Moving the folder moves your whole setup.

## What Nebula changes in OBS

Read this before pointing Nebula at an OBS you already use. Every time it connects to OBS,
including after an update, Nebula sets OBS up its own way. It switches things off rather
than deleting them, so you can switch any of them back on by hand.

- **Capture sources.** It creates `Display Capture`, `Game Capture (Auto)` and
  `Window Capture (Auto)` if they are missing. It switches off any other game, window or
  display capture in the scene, so an old source can't cover Nebula's or record a second
  monitor. It points the game or window capture at whatever game you are playing. Some games,
  such as CS2, are recorded through window capture so a failed game hook can't stutter the
  match.
- **No stop key.** OBS's Stop Recording has no hotkey (an old End binding is cleared), so a
  stray key press can't end a recording. Stop from the dial or the window.
- **Audio tracks.** Track 1 is the game, track 2 the microphone, track 3 Discord and track 4
  music and the browser. Desktop Audio is muted and taken off every track, because it would
  copy the game onto the others. Brave is kept muted. A new audio capture is only made for an
  app that is actually playing sound.
- **Microphones.** Nebula never opens an AirPods microphone, because that drops the headset
  into its low-quality call mode. The fifine stays selected when it is plugged in. The live
  mic is unmuted only while a Discord call is confirmed, and muted when there is no call.

The audio and mic rules are tuned for the author's setup. See `obsauto/audio_routes.py`
and `obsauto/mic_policy.py` if yours differs.

## What it does

**Recording**
- **Spots the game.** A classifier checks the foreground app against your Steam libraries
  and what you've told it before. A game blocked by anti-cheat is still recognised when your
  OBS scene is named after it.
- **Drives OBS.** It launches OBS if it isn't running, then starts, pauses and stops
  recording, and keeps the capture on the game you're playing.
- **One folder per game** under your recordings folder.
- **Pauses when you're idle**, after 90 seconds by default. It doesn't pause while a
  "keep-alive" app such as Discord is making sound, and an active Discord call keeps one
  recording going when you switch games.
- **Bins accidental clips.** A clip shorter than 15 seconds goes to the Recycle Bin when it
  finishes. Nebula only ever deletes through the Recycle Bin, and never on a network drive,
  which has no bin.
- **Storage forecast.** The nav panel shows how many days of recording your disk has
  left, based on how fast you've been recording.

**Instant replay**
- Keeps the last 30 seconds in OBS's replay buffer and saves them to `<Game>\Replays\` when
  you press **F9**, even in-game.
- Any UDP packet sent to a local port can save one too, for a Stream Deck button, a home
  automation scene or a macropad (`replay_udp_port`, off by default).

**Clips and storage**
- The **Clips** pane lists your recordings with thumbnails and lengths. ffmpeg and ffprobe
  are optional; without them you just lose those two.
- **NAS offload** (optional). Finished clips are copied to a NAS and checked with SHA-256
  at both ends before anything local is touched. In `move` mode the local copy is deleted
  only after that check passes. The queue survives restarts and the NAS going offline.
- **Clip cache.** Clips that live only on the NAS are copied back to a local cache when you
  open them. The cache is capped at 50 GB.
- **Cull old clips** to the Recycle Bin from the Storage card. It always shows you the count
  first unless you turn on **Cull without asking**. Marked clips and replays are never culled.

**Games**
- The **Games** pane shows what Nebula thinks is and isn't a game, and lets you move apps
  between the two lists.
- **Shared game list.** Every install pulls a shared list of games and non-games from this
  repo's `shared-games` branch on launch (`shared_games_url`; blank turns it off). You can
  also keep your own list in a private GitHub repo, on a NAS, or both. Merges are safe, so
  two PCs can't wipe each other's classifications.

**Getting around**
- The **command palette** (`ctrl+k`, even over a game) jumps to a pane, starts, stops or
  resumes things, opens your recordings folder or `config.json`, and finds a game. It never
  offers anything that deletes.
- **Remote streaming** (optional). Starts a Moonlight session to a Sunshine PC from the
  Remote pane.
- **Phone companion** (optional). A read-only view of the studio for your phone over
  Tailscale. See [docs/PHONE-AGENT.md](docs/PHONE-AGENT.md) and
  [docs/NATIVE-BUILD.md](docs/NATIVE-BUILD.md).
- **Dial** (optional). Turning a K762 knob opens a menu: open Nebula, pause or resume,
  stop, record a game (scans for open games and starts the best one, or offers to switch
  while recording), and delete this clip (which needs a second press). A DualSense
  touchpad does the same job: click the pad to open, swipe up or down to move, click
  again to run the row, swipe left to close. The game still sees the click.
- **Game chooser.** When two or three games are open, Nebula records the best one
  (HoYoverse first) and a toast shows each game with its icon. Click a tile, or turn and
  press the dial knob, to record another; leave it and the best one carries on.
- **Restart mid-recording.** `python tools/restart_nebula.py --update` pulls GitHub main
  (keeping uncommitted work), ends Nebula without its Quit (Quit stops OBS), starts it
  again and checks the same file is still recording. For two minutes after it starts,
  Nebula takes over a file OBS is already writing for an open game instead of splitting it.
- **Game icons.** Each game shows its real icon. `python tools/fill_game_icons.py --write`
  fills in games Nebula hasn't seen run yet, from Steam's own icon or the game's exe.

## The window

Page tabs sit along the top of the titlebar: **Session, Clips, Games and Settings**,
plus an optional **Remote** page. In the "In orbit" style they are a row of icons along the bottom instead,
so no page is ever offered twice.

The window has three styles, switched live under Settings: **Full picture**, **Standing
stones** and **In orbit**. All three show the same data. Each page links to a full page
(*Search and manage*, *All apps*, *All settings*, *Details*) for everything else.

Each game gets a picture by itself: your own file first, then Steam's files on this PC,
HoYoverse, osu!, the Steam store, the Microsoft and Nintendo stores, and last the best frame from its clips. Only the game's name or
Steam id is sent. You only see your own games: ones installed through Steam, ones you have
played or added, and ones with clips. `obsauto/game_art.py` keeps the results next to the config.

- **Session.** A status card reads *Idle — watching*, *Recording*, *Paused*, *Monitoring
  paused* or *OBS disconnected*. While recording or paused it shows elapsed time, file size
  and bitrate from OBS. The **OBS view** toggle in the titlebar asks OBS for a real still
  only while the view is open; no picture means a sentence, never a drawing. Tonight's
  timeline, stats and the storage forecast are on **Clips**. The activity log and Macropad open from Settings.
- **Toast.** Nebula's own small capsule that slides in for events, used instead of Windows
  notifications.
- **Tray icon.** It shows idle, recording or disconnected. **Quit is only in the tray menu**:
  the window's minimise and close buttons both just hide it.
- **Appearance.** The background scene (black hole or galaxy), density, corner radius and
  motion are under Settings → Appearance. `appearance_scene` picks the scene and
  `appearance_layout` picks picture, stones or orbit; they replace the old accent, glass, glow, stars,
  chrome and orbit keys.
- **Macropad** stays empty on purpose. There is no device layer yet, and Nebula doesn't draw
  a device that isn't there.

Nebula doesn't show made-up numbers. If it can't measure something, it shows nothing or a
dash rather than a guess.

## Settings

Everything is in **Settings**, grouped as OBS connection, Recording, Instant replay, Hotkey,
Game list sync, NAS offload, Remote streaming, Storage, Appearance and Updates. Each field has
its own hint, and the full list with bounds is
[`obsauto/settings_spec.py`](obsauto/settings_spec.py) (defaults in `obsauto/config.py`).
These are the ones people usually change:

| Key | Default | What it does |
|-----|---------|--------------|
| `obs_host` / `obs_port` | `localhost` / `4455` | Where obs-websocket is listening |
| `obs_password` | *(empty)* | obs-websocket password, if you set one in OBS |
| `obs_path` | `C:/Program Files/obs-studio/bin/64bit/obs64.exe` | Used to launch OBS if it isn't running |
| `recording_root` | `Videos/Nebula` in your user folder | Where the per-game folders go. An existing install keeps its saved path. |
| `default_capture_mode` | `record` | What a newly detected game does: `record`, `buffer` (replay buffer only) or `both` |
| `idle_timeout_seconds` | `90` | Seconds without input before recording pauses |
| `min_clip_seconds` | `15` | Shorter clips go to the Recycle Bin |
| `keep_alive_audio_processes` | `discord.exe`, `rustcord.exe` | While one of these is making sound, idle doesn't pause the recording |
| `toggle_hotkey` | `ctrl+alt+r` | Turns monitoring on and off from anywhere |
| `replay_hotkey` | `f9` | Saves the replay buffer |
| `replay_seconds` | `30` | Length of the replay buffer |
| `replay_udp_port` | `0` (off) | Loopback UDP port that saves a replay |
| `palette_hotkey` | `ctrl+k` | Opens the command palette |
| `run_as_administrator` | `false` | Lets the dial hear the knob while an admin window (e.g. HoYoPlay) is in front. Asks Windows once. |
| `dial_from_dualsense` | `true` | DualSense touchpad opens and walks the dial. Turn off if a game needs the pad. |
| `shared_games_url` | this repo's `shared-games` branch | Where the shared game list comes from. Blank turns the pull off. |
| `github_gamedata_repo` | *(empty)* | Optional private repo (`owner/name`) for your own `games.json` |
| `github_token` | *(empty)* | Token with `repo` scope, needed only to upload to that repo. **Stays in this PC's config.json.** |
| `nas_offload_root` | *(empty)* | NAS folder for finished clips, e.g. `Z:/OBS Recordings` or a UNC path. Blank turns offload off. |
| `nas_offload_mode` | `copy` | `copy` keeps both; `move` deletes the local clip only after the NAS copy is verified |
| `nas_offload_date_folders` | `false` | Put new NAS copies in `<Game>/YYYY-MM/` |
| `clip_cache_max_gb` | `50` | Cap on the local cache of NAS clips. `0` = no cap. |
| `cull_after_days` | `30` | Age at which clips can be culled. `0` turns culling off. |
| `moonlight_host` | *(empty)* | Sunshine PC to stream from. Blank leaves remote play off. |

## Optional extras

**OBS as administrator.** Some games, such as HoYoverse titles, can only be captured by an
elevated OBS. Nebula stays non-elevated and starts OBS through a scheduled task, so you
approve UAC once instead of on every launch:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\setup-obs-elevated-task.ps1
```

After that Nebula runs the `NebulaLaunchOBS` task, and falls back to `obs_path` if the task
is missing.

**Start Nebula when a game starts.** `tools/nebula_on_game.py` is a tiny watcher (no window,
no OBS) that starts Nebula hidden when an exe from `games.json` (or CS2) appears.
`tools/install_nebula_on_game_task.ps1` registers it to run at logon.

**Second PC.** Recording folder and NAS path are per machine, so they aren't synced; setup
asks for them. The game list is what you want shared, and the shared list does that on its
own. For your own list, fill in **Game list sync** on each PC with the same private repo or
NAS.

**NAS over Tailscale.** Set `nas_offload_root` to a path every machine can reach: a mapped
drive (`Z:/OBS Recordings`) or a UNC path (`\\<nas-host>\<share>\OBS Recordings`, mounted
once with saved credentials). If the path can't be reached, clips stay local and Nebula
retries, so it's safe to set before the share is mounted.

## Keeping up to date

- **Nebula.exe:** Settings → Updates → **Check for updates**. When there is one, **Install &
  relaunch** appears. It downloads the new exe from GitHub Releases and swaps it in after Nebula quits.
- **Running from source:** Settings → Updates → **Save this machine** before you leave a PC,
  then **Load latest** and **Restart now** on the other. Both work on `origin/main`. The same
  thing from a shell:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\save-to-github.ps1
powershell -ExecutionPolicy Bypass -File scripts\update-from-github.ps1
```

## Run from source

Python 3.12.

```bash
pip install -r requirements.txt
python main.py            # same as: python spike/app.py
python spike/app.py --show  # open with the window visible (development)
```

Day to day, run it with `pythonw main.py` so there is no console window. It starts in the
tray (or opens the window if first-run setup still needs doing) and connects to OBS on its
own. Only one Nebula runs at a time: a second launch brings the running one to the front and
exits.

## Build the exe

```bash
pyinstaller nebula-v4.spec   # -> dist/Nebula-v4.exe, one file, windowed
```

Releases attach that file as `Nebula.exe`. The old Tk build is retired: `nebula.spec` exits
straight away and points you at `nebula-v4.spec`.

⚠️ **A build and a source run keep separate data.** Data lives next to the executable, so
`dist/Nebula-v4.exe` reads `dist/config.json` and writes `dist/logs/`, while a source run
uses the repo root. When you check whether a build works, read `dist/logs/obsauto.log`.

## Tests

The same gate CI runs (`.github/workflows/ci.yml`):

```bash
ruff check .
python tools/run_tests.py              # every tests/test_*.py, 150s watchdog per file
python tools/run_tests.py -k offload   # only files matching a substring
python tests/test_offload.py           # any single file runs on its own
python tests/stress_test.py            # long stress run; nightly/manual in CI
```

Tests need a desktop session (some open hidden windows), ffmpeg on PATH and `pip install pytest` (one file uses it). None need OBS.
**`run_tests.py` refuses to start while a real Nebula is running** (exit code 2), because a
full run beside a live recording once restarted it six times. Close Nebula first, or pass
`--allow-live` if you're sure.

## Project layout

| Path | What's there |
|------|--------------|
| `main.py` | Entry point. Hands over to `spike/app.py`. |
| `spike/` | The v4 app: `app.py` is the API the page calls, `host.py` runs the window and OBS polling, `windows.py` the toast and dial menu, `web/` the HTML, CSS and JS |
| `obsauto/` | Everything that isn't UI: OBS client, monitor loop, classifier, offload, sync, replay, audio and mic rules, updater, settings |
| `obsauto/gui.py` | The retired Tk window. `python main.py` no longer opens it; it stays only because older tests import it. |
| `tools/` | Test runner, build and doc checks, the game watcher, phone-app server, screenshot tool |
| `scripts/` | One-off PowerShell setup scripts |
| `mobile/`, `ios/` | Phone companion apps (Expo web build and native iOS) |
| `design/` | Design specs and mockups. `design/ui-v3/BUILD-SPEC.md` is the UI contract. |
| `tests/` | One standalone script per area |

The full module-by-module map is in [CLAUDE.md](CLAUDE.md#architecture-module-map), and a
test fails if it drifts from the code.

## More docs

- [docs/PHONE-AGENT.md](docs/PHONE-AGENT.md): the read-only phone API and its rules
- [docs/NATIVE-BUILD.md](docs/NATIVE-BUILD.md): building the native iPhone app
- [docs/fixes-log.md](docs/fixes-log.md): what the October 2026 bug hunts found and fixed
- [CLAUDE.md](CLAUDE.md) and [AGENTS.md](AGENTS.md): notes for AI coding agents working on
  the repo
- [V4-GUIDE.md](V4-GUIDE.md): how the move from the Tk window to WebView2 was planned
  (history)

## Licence

There is no licence file yet, so all rights are reserved. Ask before reusing the code.
