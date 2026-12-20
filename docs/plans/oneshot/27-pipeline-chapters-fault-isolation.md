# Step 27 — Pipeline chapters and upstream-first fault isolation

See the [overview](0-overview.md), [measurement episodes](18-real-measurement-episodes.md)
and [stage smoke](22-stage-smoke-before-measurement.md).

## Two dimensions of verification

The owner works through evaluation tracks in sequence, for example recorded
video and then live input. Inside each track the checklist follows the
ordered pipeline chapters from the first transformation to the last.
An episode chooses which input to run. A chapter identifies where that
input first went wrong. Several chapters can share an episode. A track
can reuse the same stages with different input and metrics.

## Chapter contract

A product can add `chapters` to `.wiki/measure.json`. Each entry has a
unique lowercase slug `id` and a readable `title` of at most 80 characters.
Optional fields bind it to an existing `episode`, a `smoke_stage`, an array
of `metrics`, repository patterns in `owns` and earlier chapters in
`depends_on`. Dependencies determine execution order. Declaration order
breaks ties for display. Automatic attribution uses chapter ID to break
ties between ready stages. A cycle shows the path back to its start.

Without this declaration, two or more smoke stages form a chain in plan
order. Each inherits its source patterns. Match metrics by unambiguous
stage names in their IDs, descriptions or episode. Otherwise use one
chapter per episode, with its description and metrics. Runtime tasks from
the application's `oneshot-state.json` or the kept program logs add progress
for matching stage IDs. A missing observation leaves the chapter pending.

## Which chapter to repair

The script may write `{out}/chapters.json` with a `chapters` array of
`id`, `ok`, `summary`, `error` and `artifacts`. An explicit verdict takes
precedence over owned metrics, then task and episode evidence. Automatic
runs skip metrics that need a person. A run-specific owner pin overrides
the automatic choice.

| State | Meaning |
| --- | --- |
| `resolved` | The chapter passed and all dependencies resolved. |
| `root_cause` | The earliest failure in dependency order or the owner's pin for this run. |
| `cascaded` | Any other failure or an untrusted dependent. Its `blocked_by` identifies the selected repair priority, even on independent branches. |
| `running` | The current task or episode is executing. |
| `pending` | There is no trusted verdict yet. |

The repair note names the cause, its owned paths, failing metrics and error.
It defers downstream repairs until that cause is fixed. The full measurement
and existing approval gates still decide acceptance.

## Intermediate evidence and focused examples

Declare a single `artifact` on the chapter or name several in the script's
manifest. Each has a relative `path`, a `kind` (audio, video, image, text or
json) and an optional `summary`. Manifest entries can supply a display
`name`. Capture them before each episode's output is removed or reused.
Check ordinary files and directories at every level. Keep the first copy
per chapter and source, up to 12 files per run and 64 MiB per media file.
Skip unreadable or oversized files without losing verdicts. Keep masked text
previews up to 256 KiB and serve only named evidence in the selected run.
The owner can expand chapters together to compare their outputs.

The version 1 workbench at `raw/specs/<repo>/eval-workbench.json` stores
`focus_cases` and `pinned_causes`. Unsliced runs key pins by measurement
number. Each slice starts numbering at 1, so its pins use
`<oneshot run>:<slice id>:<measurement number>`. The chapter board and
repair prompt ignore unscoped pins while a slice is active. Saving a symptom,
time range, query or item list only updates this file. It leaves
`docs/design/*`, the design and contract, `design_head`, `tests_head` and
`retell_to` unchanged. It never requests a retell or calls
`oneshot_pins.hold()`. The episode command receives `ONESHOT_FOCUS_CASES`
only for active global or matching cases. Scripts may ignore it. A focused
rerun scheduler and changes to retry policy are outside this step.

## Verification

`tool/test_oneshot_chapters.py` checks plan compatibility, cycles, three
pipeline shapes, task progress, fault attribution, the repair prompt,
workbench isolation, file containment and masking. Run the measurement
and build suites alongside it, then build the web client and run
`web/tests/oneshot_browser.py`.
