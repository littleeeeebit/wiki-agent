# Step 22 — A stage smoke before the measurement

The overall design is in the [overview](0-overview.md). The measurement is
[step 13](13-measure-the-product.md), run in episodes by
[step 18](18-real-measurement-episodes.md). This step adds one check to the
build's check, between the contract tests and the measurement.

The initial smoke catches faults that a short run can expose. A repair made
at the measurement returns to the real episode after the gate and health
check. On December 20 the repair of `vtuber-ko-dub` measurement 48 spent
about 19 minutes in the short dub and failed its progress check before
the repaired program could process the full video.

## Why this step exists

`vtuber-ko-dub`, 2026-12-02 12:00–18:30. The owner's design change of 12-01
23:24 (`7f83f34`) moved the video's stages into five runner processes.
Measurements m30 to m36 then failed, each on a different fault. Every fix
worked, and the next measurement reached further than the one before. Even
so, the program never played.

| Measurement | Where it failed | Fault |
| --- | --- | --- |
| m30 | separating | progress was told only after each 120 s block, and the watch fired after 2 minutes |
| m32 | separating | the stage process's progress was sent, but no reader of it was started |
| m33 | converting | IndexTTS2 looked in an empty Hugging Face cache |
| m34 | separating | ffmpeg failed to start with about 7 GB of the 40-minute audio held in memory |
| m35 | converting | a stage process's 80 s model load was not counted as news |
| m36 | converting | the runners write 32-bit float WAV, and the core read only 16-bit PCM |

What the records show:

| What happened | What it showed |
| --- | --- |
| The build check before a measurement is the contract tests plus the health check (`oneshot_build.built`) | The contract tests use a fake worker. m36's fix says it outright: "the contract tests' worker writes 16-bit takes, so no test reached a runner's file" |
| Six of the seven faults show on a short clip through the real runners | m33's fix (`b417bb6`) loaded the stage locally and found two more faults there in minutes |
| A converting fault is seen only after receiving (about 500 s), separating (about 400 s) and diarizing (about 150 s) | Each converting fault cost about 10 minutes of measurement before its message, plus the repair and the rebuild |
| The repair turn's text asks for a fix and a commit, then the measurement | Nothing asks for the fault to be reproduced, or the fix shown, on the real program before the next measurement |

## Decided with the owner (2026-12-02)

| Question | Decision |
| --- | --- |
| A check before the measurement | Yes: a smoke of the real stages, the program's own watch included, on a short fixed input |
| What reruns | Content hash, automatic. A stage's key is its owned files and the key of the stage before it; the smoke starts at the first stage whose key changed. A change to a file no stage owns reruns every stage |
| The smoke's input | A short cut of the measurement's own real input, made once and kept. For `vtuber-ko-dub`, the first 60–120 s of the measured video |
| The measurement | Unchanged: it runs every stage from the start, on the whole input |
| A run already under way | No design change: the server refuses a plan without `smoke`, so `vtuber-ko-dub`'s build declares its stages at its next build check, as a new run's build does |
| A brake on the measure loop | None. A new failure reason is progress (`oneshot_escalate.counted`), by design |

The smoke is not one of step 18's trial measurements. It takes no metrics,
nothing appears on the owner's screen, and the owner never judges it. It is
part of the build's check, as the contract tests are.

## Design

### The declaration

The plan (`.wiki/measure.json`) gains `smoke`:

```json
"smoke": {
  "input": {"command": "... {out}"},
  "stages": [
    {"id": "receive", "owns": ["worker/src/vtuber_worker/ingest.py"], "command": "... {in} {out} {data}", "minutes": 10},
    {"id": "separate", "owns": ["worker/runners/dbs/**"], "command": "... {in} {out} {data}", "minutes": 15}
  ]
}
```

- `input.command` writes the fixed input into `{out}` once. When it reads
  tracked generators or samples, list their path patterns in `input.owns`.
  A changed command or matching file regenerates the input and its consumers.
  Plans without `input.owns` keep the original command-only input cache.
- Each stage runs the program's own code for that stage, its watch included,
  never a test double. It reads the stage before it in `{in}` (the input
  for the first), writes into `{out}`, and finds the program's prepared
  runtime in `{data}`.
- `owns` are Git path patterns. A file may belong to one stage only, including the input.
- `minutes` is a hang guard (1–60), as an episode's is: the stage is cut
  after that long with no output.
- `checked` refuses a smoke with no stages, a duplicate id, a file owned by
  two stages, a command missing its placeholders, or an input that does not
  name `{out}`.

A plan without `smoke` is refused wherever the plan is checked, a run
already under way included. Its next build check sends the build back to
declare its stages, so `vtuber-ko-dub` gains its `smoke` that way.

### Keys and reuse

Each key is computed at the built HEAD from the tree's Git blob ids, with no
file read:

- The input key covers the command and the paths and blob ids selected by `input.owns`.
- `base` = SHA-256 of the same input dependencies and every tracked file no stage
  owns, except `docs/` and the contract files (`oneshot.contract`).
- A stage's key = SHA-256 of the key before it (`base` for the first), the
  stage's command, and the blob ids of the files it owns.

A stage's output is kept at `<store>/smoke/<id>/<key>/`. Each stage keeps its
newest key only; a run removes the older ones after it passes. The smoke
walks the stages in order. A stage whose key has a kept output is reused and
logged as reused, and the first stage without one runs, with every stage
after it.

Ceiling: a stage that reads a file it does not own and no other stage owns
either is covered by `base`. One that reads another stage's owned file
without declaring it is not; the measurement still catches what that hides.

### Where it runs

When both `stage` and `fix` are `measure`, `oneshot_smoke.smoked` leaves the
smoke cache untouched and preserves the episode retry point. The plan,
contract tests and app health check still have to pass. Other builds run
the smoke after those checks and before publication. It runs:

- in the built worktree, with the gate's environment (`run_as`);
- under the GPU queue (`gpu_queue.launched("smoke", ...)`), as the health
  check and the measurement are;
- with `{data}` set to the measurement app's kept data folder
  (`oneshot_measure_app.folder(spec) / "data"`). The health check before
  it has already run the program's first-run setup there to its end, so the
  folder is never set up afresh here.

A stage that fails ends the check with `스모크 실패 — <stage>: <reason>`,
its log's tail included. The build turn gets it as it gets a gate failure,
and no measurement starts. The check's refusal counts toward the check's own
cap (`oneshot_escalate.counted`), as a gate failure does.

### What the turns are told

- The build turn writes `smoke` beside `episodes`, as part 7 of
  `tool/prompts/oneshot-measure-contract.md`, and runs the stages its change
  reaches before it finishes.
- A measurement repair fixes the reported cause and commits the change.
  The server runs the real episodes again before review.

## Done when

- On a regular build that changes only the converting stage, the
  smoke log shows receive, separate and diarize reused and converting run.
- A measurement repair reaches the real episode without running a smoke.
- A fault of m36's kind (a runner's file the core cannot read) fails the
  smoke and never reaches a measurement.
- A plan with an invalid `smoke` is refused with the reason, in Korean.
- The measurement still runs every stage from the start.

## Steps

| Step | What | Status |
| --- | --- | --- |
| 22a | `smoke` in the plan, its keys and reuse, the check in `built`, the turns' text, tests; one pull request | Done (#490) |
| 22b | `vtuber-ko-dub` declares its `smoke`: its first build check after 22a is live refuses the plan until it does | Done — seen live on 2026-12-03: input, receive and dub passed their smoke before the measurement |
