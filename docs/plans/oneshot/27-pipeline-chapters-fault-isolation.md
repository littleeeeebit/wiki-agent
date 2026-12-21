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

The server generates a Korean OMM map in `raw/specs/<repo>/omm/<head>/pipeline/`
on the first open or successful build. The architecture model or the spec
model reads the source. Version 2 of `bindings.json` records the source DAG,
short Korean flow labels and optional `edge_flows` keyed by predecessor ID.
The first open replaces an older snapshot only after validation succeeds.
A rejected answer gets one correction with the validation error. Later
builds send changed paths and affected nodes from version 2 maps.
The README turn can copy the map into an absent `.omm/pipeline/`. Each episode
has a diagram and top-level stages can have detail diagrams. The dashboard
uses the same graph layout. Select a node to inspect it or double-click to
open its detail diagram.

The validated bindings use exact metric IDs, task ID globs in `task_patterns`
and ear/eye stage or kind keys in `ai_stages`. While a map is unavailable,
the server uses declared chapters, then observed episode tasks and their
subtasks, with an episode summary where no task was recorded. Historical
runs use their committed plan without applying later contract requirements.

## Which chapter to repair

The script may write `{out}/chapters.json` with a `chapters` array of
`id`, `ok`, `summary`, `error` and `artifacts`. A positive verdict cannot
cancel a failed metric, task or major finding. Unassigned failures, ambiguous
findings and contract failures reach the final verification node. Automatic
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
The inspector shows the selected chapter's previews and metric changes.

The version 1 workbench at `raw/specs/<repo>/eval-workbench.json` stores
`focus_cases` and `pinned_causes`. Unsliced runs key pins by measurement
number. Each slice starts numbering at 1, so its pins use
`<oneshot run>:<slice id>:<measurement number>`. The chapter board and
repair prompt ignore unscoped pins while a slice is active. Saving a symptom,
time range, query or item list only updates this file. It leaves
`docs/design/*`, the design and contract, `design_head`, `tests_head` and
`retell_to` unchanged. It never requests a retell or calls
`oneshot_pins.hold()`. The episode command receives `ONESHOT_FOCUS_CASES`
only for active global or matching cases.

## Isolated reruns

Only stages with a checked `stage_command` in the committed plan can run
alone. A completed stage hands off its intermediate files with a verified
marker. The key includes its dependencies, source blobs, command, shared
files, input revisions and `cache_key_inputs`. A repaired build can rerun
the cause with valid upstream outputs. A failure returns to repair and
a pass triggers one full measurement. A manual stage test never grants
approval. See the [script contract](../../../tool/prompts/oneshot-measure-contract.md)
for the environment variables and file layout.

## Verification

`tool/test_oneshot_chapters.py` checks plan compatibility, cycles, three
pipeline shapes, task progress, fault attribution, the repair prompt,
workbench isolation, file containment and masking. Run the measurement
and build suites alongside it, then build the web client and run
`web/tests/oneshot_browser.py` and `web/tests/graph_layout_browser.py`.
`tool/test_oneshot_pipeline.py` covers incremental generation, historical
lookup, failure attribution, cache invalidation and the manual route.
