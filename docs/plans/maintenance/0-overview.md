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

Decided on 2026-11-30.

| What | Decided |
| --- | --- |
| Separation | A separate clone with its own `raw/`, exe and lock, e.g. `PycharmProjects\wiki-agent-maint` |
| Launch | `tool/app.cmd` starts both windows; it skips the maintenance window when one is already running |
| Scope | The maintenance app works on wiki-agent only; its task worktrees come from its own clone, never from the main checkout |
| Telling them apart | Its own window title, colour band and WebView data folder (`raw/webview`), so WebView storage is separate |
| Two entrances | `[문제 고치기]` and `[기능 추가]`; different intake forms and spec kinds, the same spec, build, review and verify flow |
| Problem context | The intake reads the main app's `raw/` read-only: pick a repository, then a task, then a time window; the spec, recent events and the matching slices of `errors.jsonl` and `main.err.log` are attached. Works while the main app is stopped |
| Verifying on main | The main checkout switches to the fix's commit through the existing restart procedure, the owner judges `[해결됨]` or `[안 됨]`, and either verdict returns main to `main` |
| Required verification | A problem fix cannot reach merge-ready without a `[해결됨]` verdict; a feature may skip it |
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
        ┌──────────── [메인에서 확인] ◀─────────────────────────┘
        ▼
 restart on the fix's commit, banner "검증 중"
        │ [해결됨]                    │ [안 됨]
        ▼                            ▼
 back to main, fix is            back to main, the note goes
 merge-ready                     back to the maintenance task
```

## Steps

| # | Step | Deliverable | Status |
| --- | --- | --- | --- |
| 1 | Clone and launch | A setup command that makes the maintenance clone at the current verified `main` commit with its own `raw/`; `tool/app.cmd` (ASCII only, `:halt` kept) starts both windows and skips one already running; the maintenance window's title, colour band and WebView data folder; its project list fixed to wiki-agent | Done: `tool/maintenance_app.py`, `tool/app.cmd`, `builder` in `web/src-tauri/src/main.rs`, `channels.projects`, and `specs.started`, which gives each maintenance task a linked worktree in `wiki-agent-maint\wiki-agent-worktrees` instead of switching the clone's own checkout. On 2026-11-30 the setup cloned the main checkout at `5628ce4d` (which has none of this step) to `PycharmProjects\wiki-agent-maint\wiki-agent`. The clone was then checked out at this step's `9cc2f84b`, and the window was built from that commit and ran beside the main one. Its title read `wiki-agent 유지보수` under the amber band, and its `/api/options` listed wiki-agent alone (main lists 12). Its own `raw/server.lock` and `raw/webview` were in place. The launcher's check found both windows running and started neither again. |
| 2 | Move the half-finished task | `signed-public-releases-and-in-app-updates` copied into the maintenance `raw/` (spec and `raw/work/` log), its worktree repointed to a linked worktree of the maintenance clone on the pushed branch; the main copy marked moved, not deleted | Done. `python tool/maintenance_app.py move signed-public-releases-and-in-app-updates` holds both servers' locks, opens the pushed branch in a linked worktree under `wiki-agent-maint/wiki-agent-worktrees/`, rewrites the work log's `path` to it, copies the action log, and sets the main spec aside in `dropped/` with `moved_to`. Run on 2026-11-30: the maintenance app lists the task at `640d4137` in `worktree` mode with its 14 conversation rows, and the main app no longer lists it |
| 3 | Verify on main | The `[메인에서 확인]` action; the main server stops and resumes its loops as an update restart does, checks out the fix's commit detached and restarts; a persisted record keeps the `검증 중` banner across a crash and keeps the drift check from reporting drift; `[해결됨]` and `[안 됨]` both return to `main` and write the verdict to the maintenance task | Built: `tool/main/verify_main.py` and `web/src/components/VerifyMain.tsx`. The maintenance task leaves `raw/verify-request.json` in the main checkout. The main app's card fetches the task's branch from the clone, records `raw/verifying.json` before it checks the commit out detached, prepares it as `update.apply` does, and restarts through the update card's `restart`. While the record exists, `update.check` reports `verifying`. A verdict is appended to the clone's `raw/verify/<task>.jsonl` and `main` is checked out again. A commit without `verify_main.py` is refused, because the main app started on it could not come back. Live round trip on 2026-12-01: a request from the clone's `verify-trial` worktree at `50ab48a1`; at 14:49:39 `[확인 시작]` moved the main checkout from `main` (`070cd1ca`) to `50ab48a1` and restarted; at 14:50:27 `해결됨` was written to the clone's `raw/verify/verify-trial.jsonl`, the checkout went back to `main` and restarted, and the maintenance server's `/api/verify/task/verify-trial` returned the verdict |
| 4 | Two entrances | `[문제 고치기]` with the read-only attachment from main's `raw/`, and `[기능 추가]`; the problem kind requires step 3's verdict before merge-ready | Done: `tool/main/maintenance_intake.py` reads main's `raw/` (its repositories' recent tasks; one task's spec and last turns, `errors.jsonl` rows and the `main.err.log` tail inside a chosen window). `[문제 고치기]` puts that into the spec conversation as `kind: problem`, `[기능 추가]` as `kind: feature`; the written spec's `source` carries it. `verify_main.unverified` holds a problem's merge (409, and `main_unverified` in the spec view) until main gave `해결됨` on the head the review allowed. The maintenance window became task-first (rail with the entrances, stage groups and main status; stage stepper and next step over the task; the conversation, map, structure and suite in a `[참고]` drawer), and the main window's verify card floats over every screen and asks about running work before the checkout moves (DESIGN.md, Maintenance window). Live on 2026-12-01 in the maintenance app: the rail's status read `main · ce5096db`, and `[문제 고치기]` opened the drawer on 명세 작성 with the symptom and main's records filled in (not sent). That run showed the reader dropping `errors.jsonl`'s ISO stamps; after the fix (`d9947592`) the context endpoint returned three `errors.jsonl` rows for wiki-agent over one day, and a task's spec when one was picked |
| 5 | Follow verified main | The maintenance app's update offer lists only `main` commits that the main app has passed verification on | Done. Passing verification means the main app came up on that commit (owner, 2026-12-02): each start of the main app on `main`, with no fix being tried, writes the commit it loaded to `raw/main-ran.json` (`verify_main.record_ran`, from `lifespan`). In the maintenance app `update.check` offers origin/main only up to that commit (`update.followed`), and `apply` fast-forwards to it instead of pulling origin/main; with no record nothing is offered. The update card is back in the maintenance rail under the main status and names its target `메인 앱이 뜬 main`. A merge made in the maintenance app moves the clone's own checkout no further either (`update.capped`): `loop.forward` still returns it to `main` but fast-forwards only to that commit, the merged branch is pruned against `origin/main` rather than the clone's HEAD, and a survey's adapter handover waits until the main app came up on a commit holding the merge. `tool/test_update.py` covers the offer stopping at the recorded commit and the record skipped while a fix is tried. Live on 2026-12-02: the maintenance app at `0e54af6a` offered origin/main's `45902e0`, which the main app had never run; at `bb1d77d0`, with no `main-ran.json` yet in the main checkout (it ran `ce589bdb`, from before this step), the same check returned `current` |

## Not in this plan

- Other repositories in the maintenance app.
- Running the maintenance app from an installed release build.
