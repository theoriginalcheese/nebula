# Nebula — agent brief

Windows tray app (Python + pywebview/WebView2). Watches for the active game,
drives **OBS** recording over obs-websocket v5, files recordings per game. UI is
`spike/` (v4), everything else is `obsauto/`; `main.py` is the entry point.
`README.md` is the user manual.

This file is an **index**, not a manual. It stays small on purpose — everything
below loads on demand, so you pay for depth only when you need it.

## Every change goes to GitHub

Both PCs run Nebula from source and update with **Check for updates → Update
now**. Finish every change as a commit on `main` and push it. Don't leave it
uncommitted or on a side branch. The commit subject is the changelog Anthony
reads, so write one plain sentence about what changed. Never write
`wip`/`fix`. The hook in `.githooks/` pushes for you. Check that `git status -sb`
is not ahead. Full rule: `CLAUDE.md` → "Every change goes to GitHub".
A version bump is not done until the GitHub Release for that tag has
`Nebula.exe` attached — see rule `nebula-release`.

## Automatic — you do not invoke these

| When | What happens |
|---|---|
| Session start | Live checkout identity + gate status are injected for you |
| Any shell command | Launching Nebula/OBS is **denied**; destructive commands denied or confirmed |
| You stop | ruff + token lint + skill-sync run in the background; verdict is recorded, the chat is **not** auto-continued |
| Session end | A usage row is appended to `.cursor/handoff/token-ledger.jsonl` (local, gitignored) |

So: don't announce "done" ahead of the gate, and don't plan a workflow around
starting the app. Kill switch: `touch .cursor/hooks/DISABLED`.

## Load on demand

Nothing here is in context until you ask for it. Reach for it by name.

| Need | Load |
|---|---|
| Hard work with more than one sensible approach — implementation, UI, refactor, architecture | skill **`best-of-n-specialists`** — three specialists in parallel worktrees, `delegate.py verify` picks the winner |
| Building/changing UI, or hunting a visual defect | skill **`nebula-ui`** — authority order, hard rules, screenshot loop |
| A pane looks right but feels cheap; adding transition/hover/focus/empty states | skill **`nebula-polish`** — the checklist a screenshot can't verify |
| "Is this the exe or the checkout?"; something looks stale after an edit | rule **`nebula-identity`** — full exe-vs-source contract |
| Working the handoff inbox / a `t0NN` task | rule **`handoff`** |
| Cutting a packaged version / friend download missing | rule **`nebula-release`** — tag, GitHub Release, `Nebula.exe` |
| Module map, invariants, v4 traps | **`CLAUDE.md`** (~29KB — read the section, not the file) |
| The UI contract itself | **`design/ui-v3/BUILD-SPEC.md`** — outranks the frames, which outrank everything else |
| A Claude Design file that is not in the repo | `python tools/pull_design.py` (update window) or `--file "Name.dc.html" --into design/<slug>`. Direct design-server read. Do not start a Claude chat and do not ask Anthony to export |

`nebula-ui-v3` loads itself automatically when you touch `obsauto/` UI files,
`design/ui-v3/**` or `spike/web/**`.

## Which model does the work

Anthony's Cursor plan is roughly 5x his Claude plan, so **Claude time is the
scarce resource and Cursor time is not**. Route accordingly:

| Work | Where |
|---|---|
| Bulk implementation, refactors, test fixing, anything well-specified | **Cursor** — `python tools/delegate.py chat --task <id> --say "..."` |
| Architecture calls, ambiguous design decisions, root-causing a hard bug | Claude |
| Verification | neither — the gate decides |

One line is enough to delegate; `chat` prepends the full project contract and
the Definition of done automatically. Prefer sending work to Cursor over doing
it inline, and say so rather than silently grinding through it.

## Delegate rather than doing it all inline

`nebula-gate` (Definition of done) · `nebula-ui-auditor` (toast/token/CSS claims) ·
`handoff-inbox` (`t0NN`) · `verifier` (after any "done") · `debugger` (races, hangs,
silent crashes) · `test-runner` · `pr-reviewer`. Don't rubber-stamp one — if the
gate fails, fix it and re-run.

## Traps — one line each, detail behind the links above

1. **Never `evaluate_js` from the WebView GUI thread** — it deadlocks. Run it on a
   worker, and wake a suspended page before evaluating anything in it.
2. **`except X as e` unbinds `e`** when the block exits — a `lambda` capturing it
   for `after()`/`_ui()` dies with `NameError`, **silently** under `pythonw`.
3. **Never call `obs.connect()` on the UI thread.** Blocks up to 5s; at startup
   that's the normal case. Always a worker.
4. **No fabricated data.** Build the source or omit the element — never a
   plausible placeholder, never a `0` meaning "not implemented".
5. **`print()` goes nowhere** — it runs as `pythonw`. Diagnostics via `app_log`.
6. **Laptop/desktop handoff is `origin/main`.** Settings → Updates → Save this
   machine / Load latest. Do not invent `wip` or `cursor/*` for that job.
7. **Launching Nebula records for real** (it drives OBS). Don't start Nebula or OBS
   unless asked; `run_tests.py` refuses to run beside a live one.

## Definition of done

The first two run automatically when you stop.

```bash
python -m ruff check .
python tools/lint_tokens.py    # if you touched spike/web CSS or JS
python tests/test_<relevant>.py # smallest relevant subset, not the full suite
python tools/run_tests.py       # every test file, hard per-file timeout
python tools/nebula_identity.py # which checkout am I
```

Never claim done on a previous session's evidence. Re-run the gate.

## The tooling, in one place

```bash
python tools/agent.py          # lists every tool and what it does
python tools/agent.py gate     # ruff + token lint + skill sync, ~0.2s
python tools/agent.py gate!    # full gate incl. the three test suites, ~4.4s
python tools/agent.py check    # gate + skill sync in one pass
python tools/agent.py budget   # what costs context every turn
```

Arguments pass straight through: `agent.py audit --task t013`. It is a lazy
dispatcher over the existing scripts, not a wrapper around them — the hooks still
call those scripts directly, so nothing on the hot path got slower.

**Operator's guide** (for Anthony, not for you — it is a private artifact and an
agent cannot fetch it): https://claude.ai/code/artifact/aae886ad-ad7f-4776-bed4-9bc6b5e8d7f5
Everything in it that an agent needs is already in this file. Don't try to read it.

Durable notes go to the Obsidian vault, never into this repo.
