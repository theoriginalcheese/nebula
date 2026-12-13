# Phone agent contract (v1)

The wire contract between desktop Nebula on the studio PC and the iOS
companion in `mobile/`. One endpoint, read-only, tailnet-only.

## Why it looks like this

`spike/app.py`'s `Api.snapshot()` already computes every section the phone
needs — `obs`, `hero`, `activity`, `ribbon`, `clips_panel`, `forecast`,
`games`, `remote` — and it is fault-isolated per section, so one hung
subsystem cannot blank the rest. The agent is therefore a **projection** of
that payload into the phone's own shape, not a second source of truth. Adding
a stat to the phone means projecting an existing field, not writing new
collection logic.

## Transport

| Property | Value |
|---|---|
| Protocol | HTTP/1.1, JSON, no TLS |
| Bind | The machine's **Tailscale IPv4 only** — never `0.0.0.0`, never the LAN address |
| Port | `8765` (override: `phone_agent_port`) |
| Auth | `Authorization: Bearer <token>` on every request, `phone_agent_token` in `config.json` |
| Enabled | Off unless `phone_agent_enabled` is true; the module is imported lazily so it stays off the startup import chain |

No TLS because the tailnet already provides encryption and device identity —
the same reasoning that gates the other admin UIs. Binding to the Tailscale
interface means the socket does not exist on the home LAN at all, so a guest
on the WiFi cannot reach it even with the token.

### Why polling, not push

BUILD-SPEC § Notifications constraint 2 calls for push, because the phone
cannot poll a sleeping PC. **Push needs a paid Apple developer account**, and
this project uses a free one — no APNs, no push-updated Live Activities, no
TestFlight, and 7-day build expiry. So v1 polls while the app is foregrounded
and shows honest "last seen" staleness otherwise, which is sufficient for the
product's stated job ("the two minutes away from the machine").

The contract is shaped so a relay can be added later without the phone
changing: an always-on tailnet peer (the NAS) can cache the last snapshot and
serve the same payload at the same path when the studio PC is asleep. The
phone would only learn a new base URL.

## Endpoints

### `GET /v1/health`

Cheap reachability probe. `{"ok": true, "v": 1, "host": "<hostname>"}`.

### `GET /v1/snapshot`

The whole phone payload. Mirrors `StudioState` in `mobile/state/studio.ts`
field-for-field, minus the two client-local fields (`savedToast`,
`decidedToday`).

```jsonc
{
  "v": 1,
  "at": 1787866182880,          // epoch MILLISECONDS (see Rules 6)
  "connection": "online",        // always "online" if you got a response
  "recording": {
    "status": "idle",            // idle | recording | paused | stopped
    "encoder": null,             // "1080p60 · NVENC"
    "gameTitle": null,
    "sceneName": null,
    "elapsedSec": null,
    "fileSizeLabel": null,       // pre-formatted; the desktop owns formatting
    "bitrateLabel": null,
    "diskLeftLabel": null,       // "4d left"
    "diskWarning": false         // true only when the forecast is genuinely low
  },
  "activity": [
    { "id": "…", "at": 1787866182880, "label": "…", "kind": "info" }
  ],
  "clips": [
    { "id": "…", "title": "…", "durationLabel": null, "sizeLabel": "3.10 GB",
      "state": "on-nas", "startedAt": 1787866182880, "game": "…" }
  ],
  "moonlight": "ready",          // ready | busy | live
  "moonlightPaired": null,       // null = not reported, never assumed true
  "peers": [
    { "id": "nas-vault", "name": "nas-vault", "online": true, "pingMs": 7 }
  ],
  "offload": null,               // or { done, total, sizeLabel, currentFile, throughputLabel }
  "detectedGames": [
    { "id": "…", "name": "…", "exe": "…", "recording": true }
  ],
  "notGamesCount": null,
  "classifyQueue": [ /* ClassifyItem, see mobile/state/studio.ts */ ]
}
```

## Field sources

Verified against what `spike/app.py` actually emits, not inferred — a guessed
key name silently nulls a field, which the phone then renders as an honest
em-dash rather than showing as a bug.

| Phone field | Desktop source |
|---|---|
| `recording.*` | `hero` (`state`, `title`, `scene`, `video`, `elapsed`, `size`, `bitrate`) |
| `activity[]` | **`session_log.read()`, not `snapshot()["activity"]`** — that pane is the app's debug log ("Taskbar hover — orbit", "Backfill: Indexed 0 NAS clips") and its `ts` is a formatted `"02:05:16"` clock string, so it could not carry a real timestamp even if the text were wanted |
| `recording.diskLeftLabel` | `forecast.label` |
| `recording.diskWarning` | derived from that label — `forecast` exposes no boolean; hours, or days inside `forecast.PROJECTION_DAYS` |
| `clips[]` | `clips_panel.clips[]` — `title`, `rel`, `game`, `size_label`, `length` (duration), `mtime`, `location` (`"remote"` = on NAS). `path`/`nas_path` are absolute and are never read |
| `offload` | `remote.offload` — only `{enabled, text}` exists. There is no done/total/throughput anywhere in `snapshot()`, so the phone gets the sentence and draws **no** progress bar rather than inventing a fill |
| `peers[]` | `remote.tailscale.peers[]` — no RTT in that payload, so `pingMs` is null |
| `detectedGames[]` | `games.games[]` — `name`, `exes[0]`. There is no per-title record switch: membership in this list *is* the recording decision, which is what the frame's "Recording · N" counts |
| `notGamesCount` | `len(games.non_games)` |
| `moonlight` | `remote.moonlight.state` |

### Limits

Measured on a live Alien-PC snapshot: the uncapped payload was 80 KB, which at
a 5s foreground poll is roughly 1 MB/minute of cellular data. Capped it is
31 KB.

| Field | Cap | Why |
|---|---|---|
| `clips` | 120, newest first | The desktop caps its own list at 400; the phone shows the recent day or two |
| `detectedGames` | 60 | The classifier knows ~100 titles, some with 30+ executables; only the first exe travels |
| `activity` | 20 | The Now screen shows a short feed |

Clip ids are a truncated SHA-1 of the catalogue key rather than the key itself:
stable across polls, and folder structure never rides along.

## Running it after a reboot

Two processes, deliberately with different lifetimes:

| Piece | Where it runs | Starts |
|---|---|---|
| The agent (`/v1`) | Inside desktop Nebula | With Nebula, from the Startup folder at logon |
| The app server (static + `/v1`) | `tools/serve_phone_app.py` | `NebulaPhoneApp` scheduled task, at startup |

### Headless: two sources, one endpoint

`/v1` is answered by whichever source is available:

1. **The agent inside Nebula**, when it is up. Richer, because it has an OBS
   connection and therefore knows the scene and the live bitrate.
2. **`obsauto/phone_state.py`**, when it is not. Builds the same
   `Api.snapshot()` shape from files, so `project()` consumes it unchanged, and
   the response carries `"source": "disk"`.

The fallback is what makes the phone work after a reboot with nobody logged in.
Measured against a live Api on the same machine it reaches parity on
everything except the two OBS-only fields: recording state (a `session_log`
span with no rec_stop is live), elapsed, clips, activity, games, non-games
count, tailnet peers and the disk forecast all match. Scene and bitrate stay
null and render as an em-dash.

An HTTP error from the agent is passed through rather than falling back — a
401 means the token is wrong, and quietly serving disk data would hide it.

Running a second `Api()` would have been the obvious alternative and is worse:
two instances both write `clip_index.json` and the icon caches, and the
per-user config paths do not resolve under a service account.

`phone_state.py` is strictly read-only and never opens a recording — clip
discovery is `scandir` plus `stat`, directory metadata only.

The task is at-startup rather than at-logon, unlike the machine's other
Nebula-adjacent tasks (`IdleSleep`, `LlamaSwap`, `NebulaLaunchOBS`) — those
need a desktop session for CUDA and input detection, a file server does not,
and an at-logon task would stay dead after a reboot until someone logged in.
It waits up to five minutes for a Tailscale address, because the task fires
before tailscaled has one.

It runs as the interactive user via S4U (no login, no stored password) rather
than as SYSTEM, because the games list lives in the sync folder under the
user's home and would not resolve for a service account.

Install (elevated PowerShell):

    powershell -ExecutionPolicy Bypass -File tools\install_phone_app_task.ps1

Remove it with `-Uninstall`. SYSTEM tasks are invisible to unelevated
`Get-ScheduledTask`, so query them elevated too — "not found" from a normal
shell means permissions, not absence.

## Verified live

Run against a real `Api.snapshot()` on Alien-PC, 2026-08-29:

- `GET /v1/health` → 200; `/v1/snapshot` → 200, 31 KB, 0.31s.
- No token and wrong token → 401. `POST` → 501.
- `netstat` showed the listener on the PC's Tailscale address (`100.x.y.z:8765`)
  only. The LAN address and loopback both refused — the socket genuinely does
  not exist off the tailnet.
- Payload contained no absolute path.

## Rules

1. **Null, never invented.** Every scalar is nullable and the phone renders
   `—` for null. The agent must never substitute a plausible value for a
   missing one — that is the same rule the desktop's `_remote` already
   follows ("honest status only, nothing fabricated").
2. **Formatting belongs to the desktop.** `fileSizeLabel`, `diskLeftLabel`,
   `bitrateLabel` and `durationLabel` arrive pre-formatted so the two clients
   cannot drift into rendering the same number differently. Raw numbers are
   sent only where the phone does arithmetic (`elapsedSec`, `pingMs`,
   `offload.done`/`total`).
3. **Read-only.** v1 exposes no mutating endpoint. A stale phone view issuing
   Stop would end a live recording, which is precisely what the sacred-footage
   rule exists to prevent. Commands arrive in v2, reversible ones first
   (pause/resume, per-game record toggles, classify verdicts); Stop last, if
   at all.
4. **No footage paths.** The agent reads catalogue metadata only. It never
   opens, moves, or deletes a recording, and never returns an absolute path
   into `Z:\OBS`, `D:\OBS TEMP`, or any other footage location.
5. **Every timestamp is epoch milliseconds.** Python speaks seconds
   (`time.time()`, `st_mtime`) and JavaScript's `Date` takes milliseconds.
   Sending seconds put every timestamp in January 1970 *while still rendering
   as a plausible "17:40"*, so it passed inspection — the clips list silently
   collapsed into one day group labelled "21 JAN". The agent multiplies on the
   way out so the consumer never has to know which unit it got.
6. **Never fatal to the app.** The server runs on a daemon thread and every
   handler is wrapped. A failure in the agent must degrade to a 500 for the
   phone, never take down desktop Nebula.

## Versioning

`v` is the payload version. The phone refuses a payload whose `v` it does not
know rather than rendering a half-understood shape. Additive fields do not
bump `v`; removing or retyping a field does.

## Setup

In `config.json` on the studio PC:

```json
{
  "phone_agent_enabled": true,
  "phone_agent_token": "<a long random string>",
  "phone_agent_port": 8765
}
```

Point the phone at `http://<tailscale-ip-of-studio-pc>:8765` with the same
token. `tailscale ip -4` prints the address.
