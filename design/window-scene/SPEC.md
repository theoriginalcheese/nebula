# Window over a live scene

Built from Anthony's Layout Gallery 3 votes (2026-12-22). This page says what
was chosen and why, so nobody puts a rejected idea back.

## What the votes said

| Vote | What it became |
|---|---|
| L18 like: "blackhole a tiny bit bigger and more central of the top right" | The default layout. Hole at 75% across, 30% down, about a fifth bigger. |
| L20 like, but K2 "just repeating buttons" and L19 nope | An optional layout. The top bar's pages leave when the orbit has them, so a page button never appears twice. |
| L25 like: "better in the clips section" | Tonight's recordings as a dithered line, on Clips. |
| V6 like: "keep this as a toggle and keep the blackhole" | OBS view is a title-bar toggle. The picture stands up in the lower right, the scene keeps moving. |
| V4 maybe | The entrance: big pixels sharpen into the picture. |
| "the video inside looks like ai slop" | Only real stills from OBS. No picture means a sentence, not a drawing. |
| B15 "basic but ok" | The eclipse Stop button, with a ring that closes on hover. |

Do not bring back: L16, L19, V2, V3, V5, K3, B11, left rails, the dashboard
card grid, one big button, Save replay or Marker in the window, the OBS view in
a side panel.

## Rules

- One canvas, WebGL2, in `spike/web/scene.js`. The CPU never draws the scene.
- It stops when the window is hidden, and freezes while it is dragged, when
  another app covers it, and for reduced motion.
- Colours come from `SCENES` in `obsauto/design_v3.py` through `tokens.css`.
- Motion is the voted base only: a 45 second disc turn, and a slow turn with a
  livelier core. Events wait for the Motion Gallery 5 vote.
- No made-up numbers. An empty value is left out or explained.
