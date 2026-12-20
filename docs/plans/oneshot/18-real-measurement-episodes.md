# Step 18 — Real measurement in episodes and a visible owner round

The overall design is in the [overview](0-overview.md). The measurement
itself is [step 13](13-measure-the-product.md); this step sets how much of
the real input it covers, how a failure is repaired, and where the program
appears.

Goal. The build's only measurement is the real one: the whole real input,
the real program and a visible owner round. When part of it fails, the build
fixes that part and the server measures again from there, until it passes
end to end.

## Why this step exists

| What happened | What it showed |
| --- | --- |
| `vtuber-ko-dub`, 2026-12-01 01:00–07:10: trials 5 to 9 of 15b's trial measurement failed one after another and the run stopped only when the owner stopped it | A trial had no cap of its own, and the run never reached the real measurement |
| The contract measured the first 60 s or 3 minutes of the linked video and capped the script at 900 s | A sample is not the product the owner asked for. A 30-minute conversion could never finish inside the cap, so the loop could not end |
| The server's own launches ran on a hidden desktop and the owner saw them only through [보기] | The owner wants the real `.exe` on their screen. A separate process takes neither their mouse nor their keyboard |

## Decided with the owner (2026-12-01)

| Question | Decision |
| --- | --- |
| Trial measurements | None. Only the real measurement runs |
| How much it measures | The whole video the input links to, and 10 minutes of a live broadcast. No sample of the first minutes, no invented time bound |
| A time limit | None on the work. An episode's `minutes` only catch a hang: that long with no output, up to 240 |
| A failed part | The build fixes it, and the next measurement starts from the episode that failed. Once a run from there passes to the end, the server measures once more from the first episode |
| Where the program appears | Originally always on the owner's desktop. Revised on 2026-12-20 below |
| Sound | A setting, on by default. While it is off, the server's own launches are muted; the owner's round is always heard |
| [보기] | Removed: the window is on the owner's screen |
| How it ships | One pull request |

## Design

### Episodes

The plan (`.wiki/measure.json`) gains `episodes`, an ordered list. Each has
an `id`, `what` it covers, the `metrics` it reports and `minutes`, a hang
guard between 1 and 240: the command cut after that long with no output at
all. No clock bounds how long an episode works. Every metric belongs to exactly one episode
(`oneshot_measure_plan.episodes_of`). `measure` keeps only its `command`,
which holds `{out}`.

The server starts the program once and runs the command once per episode,
in order, with `ONESHOT_EPISODE` naming it (`oneshot_measure_episodes`).
Each episode writes its own `report.json`; the server folds its metrics into
one report. It stops at the first episode that does not pass: a failed
metric, a nonzero exit, a hang, a stop, or an input error. The record keeps
`from` (where it started), `episodes` (each one run and whether it passed)
and `episode` (where it stopped).

### Resuming from the failure

A failed episode goes to the build as any failed measurement does, with the
episodes run and the one it stopped at. The run saves `episode_from`, so the
next measurement by the server starts at that episode while the plan still
has it. A run from a later episode that passes to the end gets the status
`episodes`, clears `episode_from` and starts the whole pass at once
(`oneshot_measure.whole`). Only a whole pass reaches `passed` and the
owner's round, which always runs every episode. The round cap counts every
failed measurement, as before.

### Which desktop runs the measurement (2026-12-20)

The server selects the desktop from the round's purpose before launch.
Automated checks took focus during games and video playback. Duration
cannot tell whether an episode needs someone at the keyboard.

- On Windows, `oneshot_measure.episode_desktop` opens the product on the
  owner's screen for real episodes, including automatic retries (#448, #472).
  The script shares that desktop to drive the app. Console helpers stay hidden.
- Both startup checks use `oneshot_serve_check.private_desktop` to prevent
  brief windows taking focus (#630). Both paths can set `ONESHOT_MEASURE=auto`,
  so the shared process manager requires the caller to supply the desktop.
- Automated web screenshots use full Chromium in headless mode. Native PC
  previews and screen checks open real windows on a private desktop and
  still require window and image evidence. The owned Android emulator
  runs with `-no-window` and supplies screenshots through ADB.
- The `owner` round and approved checks of the actual display use the
  interactive desktop. A check that needs the composited screen, such as
  an overlay over another app, belongs there. A failed screen read on a
  private desktop supplies no evidence. Set `WIKI_DESKTOP_CAPTURE=1` for
  the Windows fixture test of an actual screen blit. The default test
  verifies that the private desktop yields no such pixels.

The settings window's 실측 part has one
switch, 「실측 프로그램 소리 끄기」, stored in
`%LOCALAPPDATA%\wiki-agent-data\measure\settings.json` and served at
`/api/measure/settings` to this machine only. While it is on, the server's
own launches are muted as 15b mutes them (`look_watch.Watch`); a mute that
fails ends the launch. The owner's round is never muted.

### Every end keeps what ran

Decided with the owner on 2026-12-02. A defect report cut a measurement at
10:03, and its script kept running until 10:19. Nothing left behind showed
what it did in between. The script's output had been held only in memory.
The cut measurement was never recorded. The next run with the same number
replaced its folder. A cause that cannot be read is a defect.

- The output of each episode's script goes to `oneshot-script-<episode>.log`
  as it runs. Beside it, `<log>.times` gets the time each second the output
  grew, and the time the episode ended or was cut. The measurement folder
  keeps both, masked.
- A measurement that ends without a verdict is kept in `cut_measures`. That
  covers a defect report, the owner's stop, the server going down, an
  unforeseen error, and a report that could not be read. Each entry has why
  it ended, when, the end of the script's output, the report's notes and
  error, and the program's logs. Its folder is renamed `-cut<k>`, so the next
  run of that number never replaces it. It is not one of `measures`: it
  judged nothing.
- A script folder left by a server that died mid-run is kept by the next
  run, masked, under `-left-<time>`. An earlier folder of the same name is
  moved aside, never removed.
- The program's logs stay in the measurement folder (`program-logs`). The
  build's copy in `%TEMP%` is still removed after its turn.
- The repair of a reported defect reads the cut measurement's account
  (`cut_text`).

### What the program does is enforced, not asked

Decided with the owner on 2026-12-02. At 10:53 first-run setup failed three
times. The program kept saying `running` and sat still. The script waited
on it with no bound for half an hour. Rules the build was only told did not
hold, so the server checks for itself (`oneshot_state`).

- The PC program keeps `{data}/oneshot-state.json`: `ready`, and each step
  with its `state`, `attempt`, `pid`, `progress` and, when it gave up, the
  original `error`. A launch whose program answers `health` with no valid
  file fails the build check and the measurement.
- The build check waits until `ready`, with no time limit, on the data
  folder already set up. A repair is proven by that run, not by the
  build's report. On a folder already set up it returns at once.
- The build check then starts the program a second time on that folder.
  Nothing changed, so that start must set nothing up again. A start that
  makes or changes 100 MB or 1,000 files and folders under `{data}` fails
  the check, naming where (`oneshot_state.redone`). On 2026-12-02 each
  setup run removed and installed six Python environments again, fifty
  minutes each time.
- `Watch` reads the file every 30 seconds while the program runs. It ends
  the run at once on a `failed` step, on a running step whose process is
  gone, or on a file unreadable twice in a row. It also ends the run when a
  running step's `progress` and its own processes stand still for 5
  minutes, however busy the rest of the program is. In the server's own
  measurement it ends the run when the program and the script together do
  nothing for 5 minutes. Slow work is never cut: any work in a sample
  starts the count again.
- These stops and the second start are the ones a run showed. No other
  check is added.

### A repair that keeps failing is corrected, not parked

A refused build check and a failed measurement go back to the build with
their reason, as before (`oneshot_escalate`).

- A reason not seen since the count started is progress. The count starts
  again at 1, so a repair that keeps getting further is never stopped.
  Digits are ignored when reasons are compared. Past ten distinct reasons
  nothing new counts as progress, so two reasons taking turns still end.
- At the cap, the first time a reason holds the run, a deep search of its
  cause runs by itself (step 19, marked `auto`). When it ends, the build is
  sent on with its answer and the count starts again.
- The same reason at the cap after its deep search is the only stop. It
  goes to the owner with the reason as evidence.

### Contract tests that read episode evidence

An approved test may declare `after_measure` with its episode ID, exact JUnit classname and file. The ordinary runner reports that case as skipped. Every other pinned case still runs in the workspace. After the episode produces its evidence and passes its metrics, the server invokes the pinned runner again with a fresh JUnit report path.

The runner reads `ONESHOT_EPISODE`, `ONESHOT_EVIDENCE_HEAD` and `ONESHOT_EVIDENCE_DIR` to select its assertions and this run's raw evidence. Projects with a separate evidence-checking command dispatch it from their pinned runner. The runner checks the candidate and input identity against the evidence and reports each designated case exactly once. A missing case, a skip or a failing exit sends the episode to repair. The measurement record keeps the episode and the cases that passed for the measured HEAD.

Frontend and final gates compare the candidate with the approved measurement's commit. A change to tracked product files, tests, configuration or inputs returns the run to the backend build and measurement before another approval. Only generated design documents and the adapter metadata may differ without another measurement.

The run keeps the stage and candidate that requested this evidence refresh. After measurement, owner approval and backend review, it resumes that stage with the completed frontend baseline and owner decisions. A final README can therefore pass validation without a second required rewrite. If repairs change the candidate during the detour, frontend validation runs again. Repeated device checks retain their IDs and must have passing evidence for the current frontend build. New or unproven device checks join the existing obligations and return to frontend validation. A changed design follows the usual design and frontend stages. The entry and return transitions both record their pending work before dispatch so a server restart leaves them resumable.

### What goes away

The trial measurement (`oneshot_trial`, `measure-request`, its state and
card), [보기] and its frames, and
`measure.minutes`. The build's own call of the measurement stays refused
(15b).

## Done when

Tests show:

- a plan's episodes checked: none, an empty one, `minutes` past 240, a
  metric in two episodes or in none, an unknown metric and a blank `what`
  refused;
- a measurement stopping at the failed episode with `from`, `episodes` and
  `episode` recorded, the next starting from it, a pass from there starting
  the whole pass, and the whole pass reaching the owner;
- the server's visible episode and private build check, heard by default, muted
  with the setting on, ending when the mute fails, and the owner's round
  heard either way;
- the measurement screen with no viewer and the running episode shown.

The full gate passes once after the reviewer allows the merge.

## Steps

| # | Step | Status |
| --- | --- | --- |
| 18 | Trials removed, episodes resumed from the failure, private build checks, visible automatic and owner episodes, [보기] removed | In progress |
