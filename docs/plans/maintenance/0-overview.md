# maintenance — a second app that maintains wiki-agent itself

What was decided with the owner is under "Decided with the owner"; the text
follows those decisions.

## Why

wiki-agent is changed in two ways today, and both cost the owner:

- From inside the running app. The work session edits the checkout the
  server itself runs from: `signed-public-releases-and-in-app-updates` has
  `worktree` set to the hub checkout. A restart, a rebuild of the running
  window or the updater's drift check lands in the middle of the task, and
  small bugs follow.
- From Orca. It works, but it is outside the app's own flow (spec, build,
  review loop, verification), so the owner carries that flow by hand.

## What a second copy has to get around

| Fact | Where | Consequence |
| --- | --- | --- |
| One server per data root | `raw/server.lock`, held by `tool/main/runtime.py` | A second server on the same checkout is refused |
| The running window locks its exe | `web/src-tauri/target/release/wiki-agent.exe` | The same checkout cannot rebuild the window while it runs |
| One WebView identity | `identifier` in `web/src-tauri/tauri.conf.json` | Two windows with the same identifier share a WebView data folder unless one is given its own |
| The hub must sit on `main` | The updater's drift check | A hub on another branch reads as drift and blocks updates |

## Decided with the owner

Decided on 2026-11-30. Automatic verification replaced the main trial on 2026-12-20.

| What | Decided |
| --- | --- |
| Separation | A separate clone with its own `raw/`, exe and lock, e.g. `PycharmProjects\wiki-agent-maint` |
| Launch | `tool/app.cmd` starts both windows; it skips the maintenance window when one is already running |
| Scope | The maintenance app works on wiki-agent only; its task worktrees come from its own clone, never from the main checkout |
| Telling them apart | Its own window title, colour band and WebView data folder (`raw/webview`), so WebView storage is separate |
| Two entrances | `[문제 고치기]` and `[기능 추가]`; different intake forms and spec kinds, the same spec, build, review and verify flow |
| Problem context | The intake reads the main app's `raw/` read-only: pick a repository, then a task, then a time window; the spec, recent events and the matching slices of `errors.jsonl` and `main.err.log` are attached. Works while the main app is stopped |
| Verification | Both entrances use independent review and the final gate in the task worktree or CI. Problem fixes need an automated regression check. The running main app stays on its checkout |
| Failed CI | The server supplies evidence from the failed attempt to the worker. A new commit goes through checks and review again |
| The maintenance app's own code | It moves to a newer `main` only after the main app has passed verification on it |
| The half-finished task | `signed-public-releases-and-in-app-updates` moves to the maintenance app with its spec and work log; main's copy is marked moved and kept |
| Delivery | Exactly five pull requests, one per step below; this plan rides in step 1's. No step is split into sub-steps or follow-up pull requests |
| Language | Progress, options and results in Korean (Orca) |

## Shape

```
 main app  (PycharmProjects\wiki-agent, on main)        maintenance app  (wiki-agent-maint)
 ─────────────────────────────────────────────          ─────────────────────────────────────
 everyday work on every repository                       [문제 고치기]   [기능 추가]
        │                                                      │  intake reads main raw/ (read-only)
        │  a bug shows up                                      ▼
        └──────────── owner reports it ─────────────▶  spec → build → review loop
                                                               │
                                                               ▼
                                                automatic verification → merge action
                                                       failure → repair → review
```

## Steps

| # | Step | Deliverable | Status |
| --- | --- | --- | --- |
| 1 | Clone and launch | A setup command that makes the maintenance clone at the current verified `main` commit with its own `raw/`; `tool/app.cmd` (ASCII only, `:halt` kept) starts both windows and skips one already running; the maintenance window's title, colour band and WebView data folder; its project list fixed to wiki-agent | Done: `tool/maintenance_app.py`, `tool/app.cmd`, `builder` in `web/src-tauri/src/main.rs`, `channels.projects`, and `specs.started`, which gives each maintenance task a linked worktree in `wiki-agent-maint\wiki-agent-worktrees` instead of switching the clone's own checkout. On 2026-11-30 the setup cloned the main checkout at `5628ce4d` (which has none of this step) to `PycharmProjects\wiki-agent-maint\wiki-agent`. The clone was then checked out at this step's `9cc2f84b`, and the window was built from that commit and ran beside the main one. Its title read `wiki-agent 유지보수` under the amber band, and its `/api/options` listed wiki-agent alone (main lists 12). Its own `raw/server.lock` and `raw/webview` were in place. The launcher's check found both windows running and started neither again. |
| 2 | Move the half-finished task | `signed-public-releases-and-in-app-updates` copied into the maintenance `raw/` (spec and `raw/work/` log), its worktree repointed to a linked worktree of the maintenance clone on the pushed branch; the main copy marked moved, not deleted | Done. `python tool/maintenance_app.py move signed-public-releases-and-in-app-updates` holds both servers' locks, opens the pushed branch in a linked worktree under `wiki-agent-maint/wiki-agent-worktrees/`, rewrites the work log's `path` to it, copies the action log, and sets the main spec aside in `dropped/` with `moved_to`. Run on 2026-11-30: the maintenance app lists the task at `640d4137` in `worktree` mode with its 14 conversation rows, and the main app no longer lists it |
| 3 | Automatic verification | Check the reviewed commit without touching the running app | Done. `tool/verify.py` reads failed jobs for the exact CI attempt. `tool/main/loop.py` returns the failures to the agent and requires fresh proof after a repair. Only recovery of an already detached legacy trial remains in `verify_main.py` |
| 4 | Two entrances | Problem intake attaches read-only records from main. Features and fixes share the verification path | Done. `tool/main/maintenance_intake.py` reads main's records. `Maintenance.tsx` and `specs.brief` require regression evidence for the symptom. The rail shows automatic verification and the merge action follows a pass |
| 5 | Follow verified main | The maintenance app's update offer lists only `main` commits that the main app has passed verification on | Done. Passing verification means the main app came up on that commit (owner, 2026-12-02): each start of the main app on `main`, with no fix being tried, writes the commit it loaded to `raw/main-ran.json` (`verify_main.record_ran`, from `lifespan`). In the maintenance app `update.check` offers origin/main only up to that commit (`update.followed`), and `apply` fast-forwards to it instead of pulling origin/main; with no record nothing is offered. The update card is back in the maintenance rail under the main status and names its target `메인 앱이 뜬 main`. A merge made in the maintenance app moves the clone's own checkout no further either (`update.capped`): `loop.forward` still returns it to `main` but fast-forwards only to that commit, the merged branch is pruned against `origin/main` rather than the clone's HEAD, and a survey's adapter handover waits until the main app came up on a commit holding the merge. `tool/test_update.py` covers the offer stopping at the recorded commit and the record skipped while a fix is tried. Live on 2026-12-02: the maintenance app at `0e54af6a` offered origin/main's `45902e0`, which the main app had never run; at `bb1d77d0`, with no `main-ran.json` yet in the main checkout (it ran `ce589bdb`, from before this step), the same check returned `current` |

## Not in this plan

- Other repositories in the maintenance app.
- Running the maintenance app from an installed release build.
