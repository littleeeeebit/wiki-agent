# Step 18 — One real measurement, in episodes, on the owner's screen

The overall design is in the [overview](0-overview.md). The measurement
itself is [step 13](13-measure-the-product.md); this step sets how much of
the real input it covers, how a failure is repaired, and where the program
appears.

Goal. The build's only measurement is the real one: the whole real input,
the real program, on the owner's screen. When part of it fails, the build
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
| Where the program appears | Always on the owner's desktop, as its own process |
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

### On the owner's screen

Every launch, the server's measurement, `serve_check` and the owner's
round, runs on the owner's desktop. The settings window's 실측 part has one
switch, 「실측 프로그램 소리 끄기」, stored in
`%LOCALAPPDATA%\wiki-agent-data\measure\settings.json` and served at
`/api/measure/settings` to this machine only. While it is on, the server's
own launches are muted as 15b mutes them (`look_watch.Watch`); a mute that
fails ends the launch. The owner's round is never muted.

### What goes away

The trial measurement (`oneshot_trial`, `measure-request`, its state and
card), the hidden desktop for oneshot launches, [보기] and its frames, and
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
- the server's own launch on the owner's desktop, heard by default, muted
  with the setting on, ending when the mute fails, and the owner's round
  heard either way;
- the measurement screen with no viewer and the running episode shown.

The full gate passes once after the reviewer allows the merge.

## Steps

| # | Step | Status |
| --- | --- | --- |
| 18 | Trials removed, episodes resumed from the failure, every launch on the owner's screen with the sound setting, [보기] removed | In progress |
