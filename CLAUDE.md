# Nebula

Windows tray app that watches for the active game, drives **OBS** recording over the
obs-websocket v5 API, and files recordings into per-game folders. The shipping UI is **v4**:
HTML/CSS/JS in a WebView2 window (`spike/`). Everything that isn't UI is in `obsauto/`.
`main.py` is the entry point. Release version lives in `obsauto/version.py`.

`README.md` is the user-facing manual. This file is for agents: where things are, and the
rules that have already cost real bugs.

## Every change goes to GitHub (Alien-PC and Strix laptop)

Anthony runs Nebula from a source checkout on both PCs. The other PC picks up
a change only through **Check for updates → Update now**, so a change that is
not on `origin/main` does not exist for him.

- Finish every Nebula change as a commit on **`main`**, and push it. Don't
  leave a change uncommitted, stashed, or only on a worktree/feature branch.
  If you worked on a branch, merge it into `main` and push when it's done.
- `.githooks/post-commit` and `post-merge` push `main` by themselves. Nebula
  turns them on at launch (`core.hooksPath .githooks`). Still check that
  `git status -sb` shows `main...origin/main` with nothing ahead before you
  say you're done. If the push was rejected, run `python -m obsauto.updater save`.
- **The commit subject is the update log.** Update now shows it in the
  Settings list and writes it to `logs/updates.log`. Write one plain sentence
  saying what changed for him, like
  `claude: a game switch waits for OBS to close the file`. Never write
  `wip`, `fix` or `update`. One change per commit.
- Don't commit work that doesn't run. Half-done work stays uncommitted until
  it runs: the other PC would install it.
- The updater's own commits set `NEBULA_NO_AUTOPUSH=1` and push on their own
  terms. Leave that alone.

## Run (development)
```
pip install -r requirements.txt
python main.py               # same as: python spike/app.py (starts hidden in the tray)
python spike/app.py --show   # window visible
pythonw main.py              # silent, no console - how it runs day to day
```
Only one instance runs: `spike/host.py` `claim_single_instance()` holds the
`Nebula.SingleInstance` mutex and a second launch exits. `main.py` checks
`admin_launch.maybe_relaunch_elevated()` first when `run_as_administrator` is set.

⚠️ **Launching Nebula records for real.** It connects to OBS, applies its OBS layout and
starts recording the foreground game. Don't start it, or OBS, to "check something" without
the user asking. Killing it can leave OBS recording.

## Build (packaging)
```
pyinstaller nebula-v4.spec   # -> dist/Nebula-v4.exe (one file, windowed)
```
Releases attach it as `Nebula.exe`; the updater picks any `.exe` asset with "nebula" in the
name. `nebula.spec` (the Tk build) is retired and exits on purpose. The pre-v4 script
`obs_auto_game_folder.py` is dead - nothing imports it; don't revive it.

### Cutting a packaged release

1. Bump `obsauto/version.py` (`__version__`) **and** the README current source version in the
   same commit.
2. Commit on `main`, push, tag that exact commit `vX.Y.Z`, push the tag.
3. `.github/workflows/release.yml` builds it and attaches the exe as `Nebula.exe` to the GitHub
   Release for that tag (it fails if the tag ≠ `__version__`). Never leave a tag without a
   Release + exe; never launch the built exe on this PC. Full rule: `.cursor/rules/nebula-release.mdc`.

⚠️ **Gotcha:** don't reintroduce `os.path.dirname(__file__)` for user data paths
(`config.json`, `games.json`, `steam_appid_cache.json`, `logs/`). Under a frozen onefile
build, module `__file__` resolves inside PyInstaller's temp extraction dir
(`sys._MEIPASS`), which is deleted on exit - anything written there vanishes every run.
Use `obsauto/paths.py`'s `APP_DIR` (next to `sys.executable` when frozen) for user data,
and `RESOURCE_DIR` (`sys._MEIPASS` when frozen) only for bundled read-only assets.

⚠️ **Frozen and dev runs do not share data.** The exe uses `dist/config.json`,
`dist/games.json`, `dist/logs/`; a source run uses the repo root. A setting changed in one is
invisible to the other. When checking whether a build works, read `dist/logs/obsauto.log`.

## Tests
```
ruff check .
python tools/run_tests.py            # every tests/test_*.py, hard per-file watchdog
python tools/run_tests.py -k dial    # substring filter
python tests/test_<area>.py          # any file runs standalone
```
Tests need a desktop session and ffmpeg on PATH, never OBS. `run_tests.py` refuses to start
while a real Nebula holds `Nebula.SingleInstance` (exit 2; `--allow-live` overrides): on
2026-12-06 a full run beside a recording ended the live Nebula, the game watcher relaunched
it six times, and each relaunch restarted the OBS recording.

Doc gates (all run inside `run_tests.py` through their own tests):
`tools/module_map_check.py` (the map below vs the code), `tools/docs_drift_check.py`
(README's settings table vs `config.DEFAULTS`), `tools/test_inventory_check.py` (no test
path named here that doesn't exist).

## Architecture (module map)
> The shipping UI is **v4 WebView** (`spike/app.py` + `spike/web/*`, host in
> `spike/host.py`). `obsauto/gui.py` (the Aurora Tk shell) is retired: `python main.py`
> no longer opens it, and it stays only because older GUI tests import it.

| File | Key symbols | Role |
|------|-------------|------|
| `main.py` | `main()` | Thin shim → `spike.app.main` |
| `spike/app.py` | `Api` | WebView backend: snapshot(), settings, clips, updates, palette; fault-isolated per-section payloads |
| `spike/host.py` | `NebulaHost` | Window lifecycle, OBS connect/poll, transports, page GPU sleep (asleep/quiet), wake event, preview stills |
| `spike/windows.py` | `NebulaWindows`, `DialController` | Toast and the K762 dial menu (own JS APIs), orphan reclaim, sleep_aux. The mini overlay is retired (`OverlayController.show()` returns) |
| `spike/winsize.py` | `WindowSizer`, `opening_size()` | Sizes the frameless main window by moving its rectangle: edge drags, bigger/smaller steps, full screen. Never change its style bits, that blanks WebView2 |
| `spike/dial.py` | `DialKnob`, `status_word`, `pause_label`, `open_pose`, `close_pose` | Knob swallow rules and the one open/close pose. No WebView |
| `spike/taskbar_icon.py` | `start`, `_apply_icon` | Hover-only orbit animation for the taskbar button; static mark at rest |
| `spike/gen_tokens.py` | - | Dev tool: regenerates `spike/web/tokens.css` from `design_v3.py` — run after changing tokens, commit the output |
| `spike/webview_power.py` | `gpu_page_state`, `apply_webview_power` | TrySuspend + GPU-adapter preference from real window state |
| `spike/udp_trigger.py` | `UdpTrigger` | Loopback UDP listener that saves the replay buffer on any datagram (`replay_udp_port`, off by default) - Stream Deck / automation / macropad entry point |
| `obsauto/updater.py` | `check_for_update`, `update_source_now`, `save_source_snapshot`, `relaunch_source`, `sync_source_checkout` | Updates = two buttons: Check for updates / Update now. Source: local edits go to a local `nebula-backup/*` branch, checkout matches `origin/main`, restart. Packaged = Releases exe swap. No wip shuttle |
| `obsauto/monitor.py` | `Monitor` | Core loop: foreground/idle detection, ensure/launch OBS, start/stop + retarget recording, manual-stop hold-off (`Classifier.peek()` on UI paths - never network there) |
| `obsauto/emulators.py` | `is_emulator`, `game_from_title` | An emulator is one process whatever it plays, so the game comes from its window title (Lichii) and the bare library window never records |
| `obsauto/gamepad_activity.py` | `parse_state`, `is_active`, `mark_active`, `idle_seconds` | Reads a PlayStation pad's HID reports (shared, read-only) so pad play counts as activity; Windows' idle clock only sees keyboard and mouse |
| `obsauto/dualsense_dial.py` | `parse_touch`, `TouchGestures`, `PadDial` | DualSense touchpad as a second dial: click opens or runs, swipe walks, swipe left closes. Shared HID, nothing swallowed |
| `obsauto/hotkey.py` | `register`, `unregister`, `hook`, `unhook` | Global hotkey toggle via low-level keyboard hook; callers must pair register/unregister or hook/unhook or stale hooks pile up |
| `obsauto/admin_launch.py` | `should_elevate`, `maybe_relaunch_elevated` | Opt-in administrator relaunch so the dial hook can see keys aimed at an elevated window (HoYoPlay). Off unless `run_as_administrator` is set |
| `obsauto/fsprobe.py` | `isdir_within`, `filesize_within` | Bounded filesystem probes: `os.path.isdir` on a dead mapped/SMB drive blocks 20–60s, so probe with a worker + timeout; negative verdicts memoised ~10s |
| `obsauto/obs_client.py` | `OBSClient`, `OBSError` | Minimal obs-websocket **v5** client |
| `obsauto/classifier.py` | `Classifier`, `merge_classifications()` | Game vs non-game classification (Steam-aware hybrid); `peek()` = cache-only variant |
| `obsauto/steam_scanner.py` | `build_steam_game_index()` | Scan Steam libraries, parse VDF, classify AppIDs |
| `obsauto/game_art.py` | `find()`, `cached()`, `needs_retry()` | A picture for each game: own file, Steam, HoYoverse, official sites and stores, then a clip frame |
| `obsauto/clip_catalog.py` | `ClipCatalog`, `ClipCatalog.ensure_local()` | On-demand NAS clip index + re-evictable cache; `_prune_cache()` caps it (`clip_cache_max_gb`, default 50 GB) |
| `obsauto/gamesync.py` | `GameSync`, `NasGameSync`, `MultiGameSync` | Game-list sync - GitHub contents API and/or NAS hub; pull on start, push on change, merge-never-clobber, fails soft |
| `obsauto/offload.py` | `Offloader` | NAS recording offload - copy → SHA-256 verify → (move mode) delete local; persisted queue, retries |
| `obsauto/tailscale.py` | `available()`, `status()`, `peer_online()` | Soft Tailscale probe - explains NAS offload waits, wakes the offloader when the tailnet returns; never a delete authority |
| `obsauto/phone_agent.py` | `PhoneAgent`, `project()`, `looks_like_footage_path()` | Read-only tailnet HTTP surface for the iOS companion - projects `Api.snapshot()` into the phone contract (`docs/PHONE-AGENT.md`); opt-in, bearer-gated, Tailscale-bound, no write verbs |
| `obsauto/mobile_agent.py` | `MobileAgent`, `seed_mock()`, `serve_mock()` | Build-spec v1 phone contract (WebSocket, mock studio). In-memory only — never opens or deletes a recording. Default port 8770, because 47990 is Sunshine |
| `obsauto/phone_state.py` | `DiskSnapshot`, `SCAN_TTL_S` | Builds an `Api.snapshot()`-shaped payload from files so the phone works headless (no Nebula, no login); strictly read-only, never opens a recording |
| `obsauto/mobile_real.py` | `RealStudio`, `ClassStore`, `build_real_agent()` | What `python -m obsauto.mobile_agent` serves by default (`--mock` = `seed_mock()`): games from games.json, clips only from files under `recording_root`, peers by hostname (no IPs), pending only for a real unknown foreground exe; verdicts persist via `merge_classifications`. Refuses clip.delete/trim and session verbs - never opens or removes a recording |
| `obsauto/phone_commands.py` | `bearer_ok()` and the command door | How the phone's start / pause / resume / stop / save replay reach the running app: a loopback-only door the phone agent knocks on. The phone never talks to it directly |
| `obsauto/phone_live.py` | live numbers | Bitrate, dropped frames, capture fps, GPU and sound levels for the phone, read from OBS and the GPU. A reading that failed is `None`, never a guess |
| `obsauto/phone_video.py` | `Videos`, `playlist()` | iPhones can't open AV1 in Matroska, so clips are converted to H.264 as the player asks (HLS), or to one MP4 to save. Reads recordings only; writes and clears its own temp folder |
| `obsauto/qr.py` | `matrix()`, `terminal()` | Small QR writer for `tools/pair_phone.py`, so the pairing token never touches a website |
| `tools/serve_phone_app.py` | `Handler`, `main()` | Serves the exported phone app (`mobile/dist`) on the tailnet and proxies `/v1/*` to the agent, so the bundle carries no token; iOS installs it via Add to Home Screen |
| `tools/install_phone_app_task.ps1` | - | Registers the `NebulaPhoneApp` boot-time task (SYSTEM, at startup) that runs the phone-app server; `-Uninstall` removes it. Needs an elevated shell |
| `tools/nebula_on_game.py` | `nebula_running()`, `matching_game()`, `launch_nebula()` | Always-on lightweight watcher (`pythonw`, 2s process snapshot, no WebView/OBS): starts hidden Nebula when a `games.json` exe appears. Probes `Nebula.SingleInstance` open-only; access denied = elevated Nebula = running. Never creates the mutex, never quits Nebula, no `--show`; logs to `logs/nebula-on-game.log` |
| `tools/restart_nebula.py` | `main()`, `end_processes()`, `update_checkout()` | Restarts Nebula without stopping OBS: optional `--update` pull with autostash, ends the process (Quit would stop the recording), relaunches via the Start Menu shortcut and waits for the Monitor to pick up the running file |
| `tools/fill_game_icons.py` | `main()`, `steam_icon()`, `store_appid()` | Fills `icons/<exe>.png` for every game still on a monogram: Steam's librarycache icon first (engine/launcher logos in exes are not game art), then the exe's own icon. Report only unless `--write` |
| `tools/install_nebula_on_game_task.ps1` | - | Registers the user-logon task that runs the watcher (needs a desktop session); not run by agents |
| `obsauto/teracopy.py` | `find_exe()`, `copy_into()` | TeraCopy CLI helper for bulk NAS transfer (soft optional); Nebula still SHA-256 verifies both ends afterwards |
| `obsauto/audio_detect.py` | `AudioKeepAlive` | Detect whether a watched app (e.g. Discord) is producing audio |
| `obsauto/discord_detect.py` | `discord_voice_active()`, `discord_call_state()` | Detect an *active* Discord voice/video call (not merely Discord.exe open) - holds a recording across game switches. `discord_call_state` keeps "unknown" separate from "no" |
| `obsauto/mic_policy.py` | `enforce`, `choose_device`, `call_mic_muted` | Never open the AirPod mic; keep the fifine selected; unmute the live mic only during a Discord call |
| `obsauto/audio_routes.py` | `enforce`, `classify`, `plan` | Game, mic, Discord and music/browser on their own tracks; Brave stays muted |
| `obsauto/window_id.py` | `encode_obs_window_id` | OBS `Title:Class:Exe` escaping, shared so the audio router and the monitor do not import each other |
| `obsauto/obs_layout.py` | `apply_obs_layout`, `clear_stop_hotkey`, `captures_to_deactivate` | On connect, after every update: create Nebula's three capture sources if missing, switch foreign capture sources off without deleting them, and clear any key on Stop Recording (the dial stops it) |
| `obsauto/idle_scene.py` | `IdleScene`, `GapTown`, `install_html` | OBS idle scene: while nothing records, OBS shows the paper town (`spike/web/obs-idle.html`, copied to `obs/` next to Nebula); switches back to the remembered recording scene before any game or StartRecord. Creates the scene once if missing, never edits an existing one. `GapTown`: a game closed mid-call leaves the file open on a black window, so the town shows as a layer in the recording scene (no scene switch: the mic and Discord sources are in it) |
| `obsauto/linux_plat.py` | `RecycleError`, `send_to_trash`, `is_recyclable`, `idle_seconds`, `foreground` | Headless stand-ins for idle, the foreground window, and a Freedesktop trash. Windows keeps the real bin |
| `obsauto/update_apply.py` | `apply_downloaded_exe`, `run_apply_window`, `run_from_argv` | Visible updater: waits until Nebula has quit, swaps the exe, starts the new one |
| `obsauto/moonlight.py` | `start_stream()`, `wait_until_streaming()`, `end_session()` | Launch/control Moonlight via its CLI (soft optional): stream windows, chrome guard, hide/reveal, end session |
| `obsauto/session_detect.py` | `moonlight_session_active()` | Detect a live Moonlight streaming session |
| `obsauto/atomic_json.py` | `write_json_atomic()`, `read_json()` | Crash-safe JSON state: temp + fsync + `os.replace`; corrupt files are quarantined as `.corrupt` and logged, never silently read as empty (used by the offload queue/state and `games.json`) |
| `obsauto/config.py` | `load_config()`, `save_config()` | Config persistence |
| `obsauto/paths.py` | `APP_DIR`, `RESOURCE_DIR` | Dev vs. frozen-onefile path resolution |
| `obsauto/recycle.py` | `recyclable()`, `to_recycle_bin()`, `RecycleError` | The only place a recording is removed: Recycle Bin via pywin32's SHFileOperation, and a hard **no** on network paths, which have no bin - a "recycle" there would silently be a permanent delete |
| `obsauto/silent_proc.py` | `run_kwargs()`, `resolve_git()` | subprocess helpers so CLI probes never flash a console under `pythonw` |
| `obsauto/app_log.py` | `setup_logging()`, `log_to_file()` | File logging (works under silent `pythonw`) |
| `obsauto/version.py` | `__version__`, `display_version()`, `version_info()`, `is_frozen()` | One release number + an honest source label (`+N`, `+N*`) for the titlebar badge and Updates pane |
| `obsauto/design_v3.py` | `COLORS`, `CARD_LAYERS`, `CONFIG_MAP`, `over()` | UI **v3** design contract as code - see below |
| `obsauto/settings_spec.py` | `Field`, `fields_in()`, `parse_all()`, `restart_required()` | Settings fields declared once with bounds + restart reasons; the Settings pane walks this list so they can't drift |
| `obsauto/gui.py` | `AppWindow`, `ScaledCanvas` | Legacy Aurora Tk shell - superseded by the v4 WebView UI but still tested; see the section below |
| `obsauto/session_log.py` | `append()`, `spans()`, `today()` | Append-only `sessions.jsonl`: rec_start/rec_stop/idle_in/idle_out/mark. The stat tiles, ribbon and forecast all read it. Recorded tile counts kept **and** culled time; bytes are kept-only |
| `obsauto/replay.py` | `ReplayBuffer` | Instant replay (7a) - arms OBS's RAM buffer, files what it saves. Never holds video itself |
| `obsauto/thumbs.py` | `ThumbWorker`, `duration_of()` | Clip thumbnails + Length (7f). ffmpeg is an **optional** soft-dep |
| `obsauto/forecast.py` | `forecast()`, `cull_candidates()` | Storage forecast (7c) - GB/h → days left, and what a cull would take |
| `obsauto/palette.py` | `search()`, `subsequence()` | Command-palette matching + ranking (7e), no UI |
| `obsauto/profiles.py` | `sanitise()`, `plan()`, `apply()` | Per-game encoder profiles (7d), with the scope guard on read *and* write |
| `obsauto/tray_app.py`, `theme_art.py`, `icon_art.py` | - | Tray icon + generated icon/theme art |
| `obsauto/app_icons.py` | `data_url()`, `extract()`, `monogram()` | Games-pane icons: the real one where we can get it, an honest generated monogram where we can't |

Most-connected hubs (start here when orienting): `Api` (spike/app.py), `NebulaHost`,
`Monitor`, `OBSClient`, `Classifier`.

## v4 UI (`spike/`)

- **`Api` is the page's whole backend.** `spike/web/app.js` calls it through pywebview's
  JS bridge. `snapshot()` returns per-section payloads, each built in isolation, so one
  failing section shows as missing rather than taking the page down.
- **`NebulaHost` owns the window and the OBS side**: connect/poll, transport, the page's GPU
  sleep (`asleep`/`quiet`) and preview stills. `NebulaWindows` owns the toast and the K762
  dial menu, each its own WebView with its own JS API (the mini overlay is retired).
- **Tokens come from Python.** `spike/gen_tokens.py` regenerates `spike/web/tokens.css`
  from `obsauto/design_v3.py`. Change the token there, regenerate, commit both.
  `tools/lint_tokens.py` fails on raw colours in the CSS.
- **The UI contract** is `design/ui-v3/BUILD-SPEC.md`, then the frames in
  `design/ui-v3/FRAMES.md`, then everything else. Newer Claude Design work is under
  `design/` per surface (`toast-row/`, `k762-dial/`, `nebula-mobile/`, `v4/`);
  `python tools/pull_design.py` fetches a design file straight from the design server.

⚠️ **`evaluate_js` from the GUI thread deadlocks.** WebView2 events such as
`LocationChanged` arrive on the GUI thread; any script they need runs on a worker
(`NebulaHost._arm_move_quiet`). And after `TrySuspend` the next `evaluate_js` never
returns, so a window being shown is woken (`apply_webview_power(window, False)`) before
anything is evaluated in it (`spike/webview_power.py`).

⚠️ **Measure GPU, not just CPU.** v4 idled at 76% GPU until the `requestAnimationFrame` and
`will-change` fixes. A hidden or minimised window must sleep its page.

## Recording behaviour worth knowing before touching `monitor.py`

- **OBS layout is applied on every connect** (`obsauto/obs_layout.py`): three owned capture
  sources are created if missing, foreign captures are switched **off, never deleted**, and
  Stop Recording's hotkey is cleared (End used to stop recordings by accident). Keep it non-destructive - users point Nebula at an OBS
  they already use.
- **Audio tracks** (`obsauto/audio_routes.py`): 1 game, 2 mic, 3 Discord, 4 music/browser.
  Brave muted, Desktop Audio off every track. A capture is only created for an app with an
  active audio session. The split applies from the next file; an open recording is left
  running.
- **Mic policy** (`obsauto/mic_policy.py`): never open an AirPods mic ("Not fake pods" on
  these machines); keep the fifine selected when it is plugged in; unmute the live mic only
  when the Discord check is **sure** there is a call, and mute it when the check is sure
  there is no call. "unknown" leaves the fader alone.
- **Discord call hold**: an active call (`discord_detect.discord_call_state`, which keeps
  "unknown" distinct from "no") holds one recording across game switches.
- **Manual stop hold-off**: after the user presses Stop, the same game is not re-recorded
  for `holdoff_same_game_seconds`. UI paths use `Classifier.peek()` - never the network.

## Settings editing (`obsauto/settings_spec.py`)

Fields are declared **once** in `settings_spec.py` - pure, testable without a window,
covering every key in `DEFAULTS`, grouped by `GROUPS`, each with validation bounds and,
where a value can't apply live, the `restart` reason shown under the field. The Settings
pane renders that list, so the two can't drift.

`Api.set_setting()` writes on blur, merged over the live dict (unknown keys are never
dropped), then pushes the change into whatever holds OS-level state: hotkeys are
re-registered through `NebulaHost.start_hotkeys()` (a lingering `suppress=True` hook keeps
swallowing the old key system-wide, so the old handles must be released first), the
offloader is refreshed so a backed-off queue retries at once, and sync settings rebuild the
game sync. A field with no live path needs a `restart` reason instead of claiming
`restart=False`.

## Config (`config.json`)
Defaults are `obsauto/config.py` `DEFAULTS`; the live `config.json` may differ.
- OBS: `obs_host` localhost, `obs_port` 4455, `obs_password` empty (obs-websocket v5)
- `recording_root`: `Videos/Nebula` under the user folder (an existing install keeps its
  saved path) · `sync_folder` empty (local only)
- `idle_timeout_seconds` 90 · `min_clip_seconds` 15 · `poll_interval_seconds` 1
- Hotkeys: `toggle_hotkey` ctrl+alt+r · `replay_hotkey` f9 · `palette_hotkey` ctrl+k
- `shared_games_url` points at this repo's `shared-games` branch; every install pulls it on
  launch

## Sync & offload invariants (don't weaken)
- **A classification merge must express removals, not just additions.** The two
  buckets are mutually exclusive, so a *reclassification* is a removal plus an
  addition — and a plain union reads the removal straight back out of the base.
  This ran in three places (local save, sync absorb, GitHub push), so promoting
  an ignored app left it filed as both, and the next pull did it again;
  `starrail.exe` was double-filed in two of the three real game lists here.
  There is now one `classifier.merge_classifications()`: a key lives in exactly
  one bucket, the newer view wins, other machines' additions still survive.
  `Classifier._heal()` repairs existing damage on load.
- **`GameSync.push()` must never PUT against an unknown remote.** If `fetch()` fails it
  returns None (refuse) rather than treating the remote as empty — otherwise a failed read
  overwrites and clobbers other devices' classifications (the stress test caught 156/160 lost).
  It loops fetch-merge-PUT on 409. `spike/app.py` always pushes the **full** `classifier.snapshot()`
  and retries failures with backoff, so a dropped push is recovered by the next.
- **`Offloader` never deletes a local clip without a byte-verified NAS copy.** Copy → SHA-256
  both ends → only then (move mode) remove local. NAS unreachable / hash mismatch / short write
  → keep local, retry. Queue persists to `APP_DIR/offload_queue.json` (survives restart). This
  encodes [[obs-footage-sacred]] in code — don't relax it.
- **(Tk shell) Logging is coalesced and thread-safe.** Workers call `_log` from their own threads; it only
  appends to a buffer under a lock, and `_flush_log` (Tk thread, ~80ms) batches the textbox
  write, capped to LOG_HISTORY with top-trim. A per-line textbox write is a window composite
  each — a burst pegged the UI at 371ms before this. Don't write the textbox from `_log` directly.

## Conventions & gotchas
- **No fabricated data.** Build the source or omit the element - never a plausible
  placeholder, never a `0` meaning "not implemented". The phone payload follows the same
  rule (null, rendered as an em dash).
- **Silent runs:** it runs as `pythonw` (no console), so all diagnostics go through
  `app_log` to a file - `print()` goes nowhere. `tools/log_tags_check.py` keeps log tags
  consistent.
- **Footage is never removed except through `obsauto/recycle.py`** (Recycle Bin, and a hard
  no on network paths, which have no bin). Offload deletes only after a verified copy.
- **Cross-machine handoff is `origin/main`.** Settings → Updates → Save this machine / Load
  latest. Don't invent `wip` or `cursor/*` branches for that job.
- **Cross-machine game list:** `sync_folder` (if set) repoints `games.json` and
  `steam_appid_cache.json`; a *relative* path resolves against each machine's own `~`.

## Deferred-callback trap (bit us 2026-07-23 — check for it in review)
`except SomeError as e:` **unbinds `e` when the block exits** (Python deletes the except
target). So anything that captures `e` and runs *later* — a `lambda` handed to `root.after()`
or `_ui()` — dies with `NameError: cannot access free variable 'e'`. Bind it to a normal
local first (`error = exc`) before building the closure. This hit both the OBS connect
failure path and the Steam-rescan failure path.

Why it's dangerous here specifically: under `pythonw` (how the app really runs) Tk prints
callback tracebacks to a **stderr that doesn't exist**, so the crash is invisible. `AppWindow`
now installs `report_callback_exception` → `_on_callback_exception`, which writes them to the
app log instead. Don't remove that.

## Legacy: the Tk shell (`obsauto/gui.py`)

Retired with v4, still in-tree because older GUI tests import it. The design history of the
Tk build is in `design/ui-v3/V3-PASS-2.md` and `CURSOR-HANDOFF.md`; the v3→v4 plan is
`V4-GUIDE.md`. The lessons below are kept because code comments and tests point at them, and
most of them (resource leaks, rebinding, mainloop testing) apply to any UI.

### ⛔ The big one: never animate the canvas per-frame
On this window, **any** canvas change forces a full *window-level* composite costing ~100ms at
1770×1140. The cost is **flat** — it does not scale with how much changed. Measured: moving the
full-window nebula image, swapping the 690px glow, and recolouring a single 2px star all cost
the same, and halving the canvas contents (187→141 items) barely moved it. It scales with
**window size**, which is why the Aurora redesign (1.6× the old area) is what exposed it.

So a ~12fps decorative animation timer wasn't "a bit expensive", it was fatal: **p50 110ms
frames (~9fps), one core at 95%**. Removing all of it gives **p50 16ms at ~4%**.

The backdrop (nebula drift, glow breathing, star twinkle), the hero equaliser and the REC dot
pulse are therefore all **static by design**. What remains mutates the canvas at most once a
second, and only while recording. `tests/test_frame_pacing.py` fails if a per-frame timer comes
back.

The tray icon used to animate — a separate surface, so it was never part of this problem — but
v3 retired the spin anyway: frame 2j wants the icon to *mean* something (idle / recording /
disconnected), and a permanent 12fps rotation said nothing while redrawing forever. It is now
three static icons swapped on state change.

> Two earlier diagnoses of this were **wrong** and cost time: "it's the big image moves" (no —
> a 2px star costs the same) and "it's the extra views' widgets" (no — dashboard-only is barely
> cheaper). Measure with the window **actually mapped**; profiling a withdrawn window skips real
> painting and understates everything by ~100×. And note that setting a timer method to a NOOP
> silently kills its reschedule loop, which invalidated a whole attribution run.

### Performance gotchas (fixed 2026-07-23 — don't reintroduce)
- **Never connect to OBS on the Tk thread.** `obs.connect()` blocks for up to its 5s socket
  timeout, and at startup that's the *normal* case (we've just launched OBS, it's still
  booting). `autostart()` used to do this inline and froze the whole window for seconds on
  launch, then again on every 10s retry. It now runs on a worker and marshals back via
  `_ui()`; `_abort_connect` stops a in-flight attempt from restarting monitoring after a stop.
- **`_regen_glass()` results are cached** (`_glass_cache`). Regenerating the hero panel costs
  ~35ms and it's re-rendered on every state change plus 5× per flash — uncached, a game
  switch stalled the UI ~200ms *and* leaked a PhotoImage per frame.
- **`generate_nebula` blurs downscaled** (`_blur_downscaled` in `theme_art.py`). Visually
  identical (max 2/255 per-pixel difference), meaningfully cheaper.
- **The Today-clips scan prunes by directory mtime** and polls every 5 min, so a terabyte-scale
  `recording_root` isn't crawled in full on a timer.

### Resource & rebind bugs (found 2026-07-27 by hunting, not by a failing test)

Eight defects were live in shipped code without failing a single test, because
each was about a *resource* or a *rebind* rather than a visible behaviour — the
kind that only appears after hours of use, and which under `pythonw` logs to a
stderr that doesn't exist. `tests/test_regressions.py` has one check per bug.
The recurring shapes, worth checking in review:

- **Register without unregister.** `_register_hotkey` discarded every handle, so
  each rebind *added* three hooks: editing the toggle key four times left
  fifteen live, the stale `suppress=True` ones still swallowing the old key
  system-wide. `hotkey.unregister()` existed for exactly this and was never
  called. Handles are kept in `_hotkey_handles` now.
- **A setting that claims `restart=False` but has no live path.** Changing
  `replay_hotkey` / `palette_hotkey` did nothing at all. If a field isn't in
  `_settings_apply_live`, it needs a `restart` reason instead.
- **A periodic timer writing to a widget the layout destroyed.** 6.8's catalogue
  lets any module be removed; `_flush_log` (console) and `_set_hero_state`
  (hero buttons) then wrote to dead widgets forever. Both are guarded
  (`_hero_present()`, a `winfo_exists` check). Note canvas *items* are safe —
  Tk ignores `itemconfigure` on a deleted id — so only widget-backed writers
  are at risk.
- **A pane's widget in another pane's teardown list.** `_build_clips` put its
  search box in `_dashboard_widgets`, which `_relayout_grid` destroys wholesale
  — so rearranging the dashboard killed the Clips search until restart.
- **Unbounded caches of images.** `self._images` was append-only while the
  dashboard and ribbon rebuild themselves; the stress test reached "Fail to
  allocate bitmap" (Windows out of GDI handles). Anything that redraws itself
  now opens an `_image_scope()`. The clip thumbnail cache is capped too.
- **Unbounded work per view visit.** Every visit to Clips spawned a thread
  launching an ffprobe per clip; `_queue_thumb_work` is single-flight now.
- **A binding invoked with no event.** tkinter's `_substitute` passes arguments
  through raw when their count doesn't match its format, so a binding Tk calls
  without substitutions reaches the handler bare. Customise-mode handlers take
  their event optionally.

⚠️ The thumbnail scan **blocks** inside `root.after` under `update()`-pumping
rather than merely being refused — a stronger form of the mainloop trap below.
Test anything that touches it under a real `mainloop()`.

### Testing Tk code
⚠️ Anything async **must** be tested under a real `mainloop()`. Tk refuses a cross-thread
`root.after()` when driven by `update()`-pumping, and `_ui()` swallows that - so an
`update()`-pumped test sees worker results never arrive. That has hidden real behaviour twice.
Two known environmental flakes: `tests/test_toast.py` asserts against the *active* monitor's
work area, and `tests/test_settings_typing.py` measures event-loop beats; both pass run alone.

## Codebase knowledge graph (token-saving)
A graphify graph of this project lives in `graphify-out/` (232 nodes, 441 edges). To answer
"where/how" questions cheaply, prefer:
```
graphify query "your question"
```
over reading files. Refresh after edits with `graphify update .` (local, no API key).
`.graphifyignore` keeps the graph code-only.
```
