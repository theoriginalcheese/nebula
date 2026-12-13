# Claude Design prompt: Nebula game chooser toast + entrance animation

Paste the prompt below into Claude Design (in the Nebula project, next to the
toast-row work). Attach the three icons in this folder (`icon-*.png`). They
are the real icons pulled from the installed exes, not mock-ups.

After the design is approved, `tools/pull_design.py` brings it into the repo
and the code in `spike/web/toast.*` is restyled to match. The plumbing (which
games, ranking, icons, countdown, the pick) is already built on branch
`game-pick` and does not change.

---

## Prompt

Design a new variant of Nebula's capsule toast: the **game chooser**.

**When it appears.** Nebula auto-records games through OBS. When two or three
games are open at once (for example Zenless Zone Zero and AdVenture
Capitalist), Nebula has already started recording the best one (HoYoverse
games always win, then whichever game is in front). The chooser appears in
the bottom-right corner so the player can tap a different game. If they
ignore it, it drains away after 12 seconds and the recording carries on.
It also opens from the K762 dial's "Switch game" row while recording.

**Hard constraints (from the locked toast spec, do not change):**
- One row, 60px tall, full pill ends (radius = height / 2). Tall
  compositions were rejected as chunky; the 404×116 prompt is history.
- Two-layer glass over a nebula crop: a shell, then a darker core inset 3px.
- Left to right: icon chip, title ("Which game?" or "Switch game?"), then
  one tile per game.
- Width grows only with the tile count: 2 tiles ≈ 540px, 3 tiles ≈ 712px.
- A 2px tinted drain along the bottom is the countdown. Hover freezes it.
- Accent tint (#8B7CF6), text #F5F3FF, secondary #9A93C4, panel #12101F,
  ember #FF5C7A for the "recording" mark only.
- Dust constellation near the chip, "orbit" motion, kept off the tiles.

**Game tiles (the new part):**
- Each tile shows the game's **real app icon** (attached PNGs, drawn at
  24px with ~7px corner radius) and its name, ellipsised if long.
- The game being recorded is the highlighted tile: accent fill, a thin
  accent ring, and a small ember dot meaning "recording".
- The other tiles are quieter (ghost fill) and say "Record <game>" on hover.
- Names and icons are live data: design for 2 and 3 tiles, short names
  ("Genshin Impact") and long ones ("AdVenture Capitalist"), and a game whose
  icon could not be read (a monogram tile in an accent hue).

**New animation (please make this the hero of the design):**
- An entrance that feels distinct from the start/stop toasts: the capsule
  rises in at status width, then **unfurls sideways** to make room as the
  game tiles deal in one after another (staggered ~60ms), each icon popping
  from slightly small to full size with a soft overshoot.
- The recorded tile gets a slow **orbiting sheen / comet** that travels
  around its ring once per ~2.4s, synced loosely with the dust orbit, so the
  eye lands on "this is what's recording" without reading.
- On pick: the chosen tile pulses, the others fold away into it, and the
  capsule collapses back to status width as it turns into the normal
  "Recording started · <game>" toast (same slot, replace in place).
- On timeout: tiles fade back to the left, the drain empties, the toast
  dismisses as usual.
- Respect prefers-reduced-motion: no unfurl or comet, a plain cross-fade.
- Easing: cubic-bezier(.32, .72, 0, 1), the dial's curve. GPU-cheap only
  (transform/opacity), it sits over a running game.

**Deliver:** frames for 2 tiles and 3 tiles, idle + hover + picked states,
the reduced-motion state, and the animation as a timeline (ms per beat) so it
can be built in `spike/web/toast.css`/`toast.js`.
