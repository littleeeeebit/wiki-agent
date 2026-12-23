# Step 26 — Merge-as-you-go pipeline PR slices

The overall design is in the [overview](0-overview.md). S3 and the backend
review are [step 3](3-spec-backend.md), the draft pull request and the
measurement before the review are
[step 12](12-review-converges-on-measurement.md), the screen entry is
[step 5](5-screen-pr.md), and the stage smoke and the eye are
[step 22](22-stage-smoke-before-measurement.md) and
[step 25](25-the-agent-watches.md).

Goal. A oneshot run finishes its backend as a short series of merge-as-you-go
pull requests instead of one branch that carries everything. Slice 1 is a
walking skeleton carrying the approved design and the API contract. Each
merge starts the next eligible backend slice in plan order. Screen work
starts after the final backend merge. Every pull request, review diff, contract-test pin
and build prompt speaks about one slice, and a defect in an already-merged
slice goes to its own small fix pull request off `main`.

## Why this step exists

`vtuber-ko-dub` has sat in its S4 on one branch, `oneshot-initial`, and one
draft pull request, #1, since 2026-11-19. Read on 2026-12-17 from
`raw/specs/vtuber-ko-dub/oneshot-initial.json`, the run had never reached
`split` (S5), and its stage was still `build`. It holds 111 requirements, 169
planned tests, 12 design modules, 12 API endpoints and 63 pinned contract
files. Its backend review refused 47 times (2026-11-20 09:24 → 2026-11-23
21:23), 47 measurements ran (2026-11-24 07:37 → 2026-12-17 02:15), and 57
escalations were answered.

| What the record shows | What caused it |
| --- | --- |
| Monolithic S4 gate | Tests, build, measurement and backend review all run on one branch for every requirement at once. A fault in one pipeline holds the whole product at `build`, and no screen can be reached while any other pipeline is unsolved |
| 55-file contract-pin deadlocks | `oneshot_pins.differences` pins every contract file whole (blob id, then a whole-file AST comparison). The list began with the run's 28 contract tests of 2026-11-19, held 55 files at the pin deadlock the owner reported, and 63 today. Any content difference in any pinned file refuses a build turn, and `oneshot_pins.hold` routes it to the tests stage as a pin decision, so a build that must adjust one fixture stops on a list spanning unrelated pipelines |
| 120 s T167 timeouts | `T167` passed alone in 87.464 s with 531 of the other 532 cases passing, but its one `#[test]` bundles independent fixture suites (history 50.3 s, preflight-reentry 27.7 s, predecessor-audit 12.2 s) and subprocesses that import torch (9 restarts, 3 unchanged), so the parallel gate crossed the 120 s per-test limit (`.config/nextest.toml:5`) repeatedly. `T167::timeout` stayed an open build item while every other case passed |
| Exhausted A3/R105 quality loops | Measurement 47 ran all 17 windows through BSRNN and htdemucs; htdemucs cut confirmed residual speech from 57 to 0, but 8 windows kept 30 uncertain spans (28 in the final render, 17 in the dub53 smoke) whose unrecognized activity could not be classified. R105 blocks the whole-video download with HTTP 409 while any remain, A3's one approved repair sequence is spent (the area `video preparation threshold` was replaced once), and the run escalated for another design change (`scope=design`) rather than reaching a screen |
| Frozen draft PR title | `oneshot_publish.published` writes `--title` only on `gh pr create`, as `[초안] 백엔드 — <goal cut to 200 characters>`. Every later refresh passes only the body file and never a title, so #1 has kept the title it was opened with while its scope changed many times |
| Full R1..Rn body dump | `oneshot_publish.body` writes one line per requirement (`- R105: …`) under `## 요구`, plus the measurement and review counts. For this run that is all 111 requirements, long Korean paragraphs included, rewritten on every publication |
| Cumulative `start_head..HEAD` review diffs | `oneshot_review.frozen` writes `git diff` from `start_head` to `head`, and `review_text` embeds the whole design, all requirements and every earlier refusal. The fourteen reviews that recorded `added` read between 30,304 and 30,743 added lines each, and the run folder (`%LOCALAPPDATA%/wiki-agent-data/oneshot/spec-vtuber-ko-dub`) keeps 47 `review-*.diff` files around 1.7 MB each. The reviewer re-reads code that merged long ago, and a finding repeats (round 46 repeated round 21's `session file cleanup` finding) |

## Decided with the owner (2026-12-17)

| Question | Decision |
| --- | --- |
| PR strategy | Merge-as-you-go slices: one slice per pipeline area, merged to `main` as it passes; a repair updates that slice's branch before it merges |
| Screen gate | Walking skeleton first: Slice 1 carries the design and the API contract, and S5–S7 unlock after all backend slices merge |
| PR metadata | Slice-scoped PR and diff: the title, body, review diff and contract pins describe the active slice only |
| Next step | Write this plan document first, then the four implementation specs (26a–26d) in the order below |
| Slice merge | Auto-merge reviewed backend slices, authorized at R1 for that run only |
| Rescue path | Rescue existing runs too: checkpoint-and-split a monolithic `oneshot-initial` run such as `vtuber-ko-dub` |
| Cross-slice | A defect in an already-merged slice goes to a separate targeted fix PR off `main` |

What this step does not change: `tool/main/loop.py`'s explicit human `[머지]`
and the maintenance preparation it runs
([architecture](../../architecture.md), "The four graphs") — the one rule
added there is the read-only exclusion of slice and fix pull requests — the
final/screen pull request's hand-off to the existing Review Loop, any Jev
prompt or fitted policy, and the live `vtuber-ko-dub` repository and its raw
spec state (the rescue endpoint is exercised offline on a synthetic fixture;
the owner runs it on the live run when they choose to).

## The slice plan in S3

The S3 design turn returns one more block, `oneshot-slices`, beside the blocks
the run's kind already asks for. Each slice is one merge-as-you-go pull
request.

```json
{"slices": [
  {"id": "S1", "title": "Walking skeleton: app shell, watch session and the API contract",
   "walking_skeleton": true, "modules": ["M1", "M2"], "requirements": ["R1", "R12", "R105"],
   "depends_on": [], "verify": {"smoke": ["receive"], "measure": ["R105"]}},
  {"id": "S2", "title": "Video separation and background repair",
   "modules": ["M4", "M5"], "requirements": ["R33", "R47"],
   "depends_on": ["S1"], "verify": {"smoke": ["separate"], "measure": ["R33"]}}
]}
```

- `modules` names the design items the slice owns: `M…` ids when the design
  has modules (a core: several kinds, `android`, `desktop`), otherwise the API
  rows `P…` of a web app's backend.
- `requirements` names the requirement ids the slice serves; one may repeat
  across slices.
- `depends_on` names the slices it builds on. The walking skeleton has none.
- `verify` names the slice's own check: `smoke` lists stage ids of the
  built plan's `.wiki/measure.json` `smoke.stages`, `measure` lists requirement
  ids the plan's metrics must reach. Either may be empty; a slice with an
  empty `measure` is checked by its gate and smoke alone and runs no
  measurement of its own (below).

`oneshot_sheet` validates the block with the other S3 checks: at least one
slice; exactly one with `walking_skeleton: true`, and that slice is the first
row; ids match `S[1-9]\d*` and are unique; `depends_on` names only existing
slices and the graph is acyclic (a cycle is reported by its path, as a
requirement cycle is), with the stored order topological; every slice names
at least one module and one requirement, and both exist; every module belongs
to exactly one slice; every requirement the design's items reach belongs to
at least one slice; a non-skeleton slice depends on at least one slice. A
refusal goes back to the model once, as every S3 check does.

The build check answers the parts of `verify` only the built plan can
(`oneshot_build.built`, `oneshot_measure_plan.checked`), and it judges the plan
for the active slice rather than for the whole design: the plan's
`smoke.stages` contains every stage id the active slice's `verify.smoke`
names; the plan's metrics reach every requirement `verify.measure` names; the
outside calls (`design.outside`) only the slice's requirements reach through
`depends_on` must be covered by its metrics or `excluded_calls`; the metrics'
`requirements` and `calls`, the episodes and the deferred contract checks are
the slice's; and a slice whose `verify.measure` is empty may carry an empty
`metrics` list. `oneshot_build.built` runs the measurement only when
`verify.measure` is not empty, and `oneshot_review` requires
`oneshot_kept.measured_text` only for such a slice: a gate-and-smoke-only
slice enters its review with its gate and smoke records. A refusal names the
plan and the slice, as the other plan refusals do.

A slice's build turns may touch its owned modules, its own tests and contract
files, the design documents, and the files no slice owns. A change that
belongs to another slice is reported (the cross-slice route below), never
made.

## R1: the slice plan and the authorization

The R1 sheet gains one section, the slice table: id, title, the owned modules
with their requirement ids, `depends_on` and `verify`, with the walking
skeleton unfolded and the rest folded. Slice ids join the sheet's decidable
items beside the assumptions, endpoints and scenarios, so a submission leaving
one undecided is refused and an edited slice is regenerated with its
dependents (`sheet.dependents`).

The authorization for backend slice auto-merge is not one of the sheet's
decidable items. It is a separate field the owner must send explicitly beside
`decisions`:

```json
{"decisions": {…}, "slice_merge": true}
```

`oneshot_spec.decide` refuses a submission without `slice_merge` (400), and
nothing else fills it in: it is not a `sheet.decidable` id, `모두 승인 (N)`
does not send it, an edit round does not carry it, and the R1 brief's
`rest: true` leaves it unanswered (its line must be answered on its own). The
screen preselects the recorded answer on a re-shown sheet.

`true` writes on the spec, in the same save (`oneshot_spec.saved`) as the
approval itself:

```json
"auto_merge": {"run": "<oneshot.run>", "r1_round": 2, "at": 1766000000}
```

`false` writes no `auto_merge` and records the choice as
`slice_merge: {"run": "<oneshot.run>", "r1_round": 2, "auto_merge": false,
"at": …}`; every slice then takes the human merge path (`merge.how =
"human"`). The screen shows the choice as its own two-option control with the
sentence it authorizes:

> 승인하면 이 실행의 백엔드 조각 PR 은 리뷰를 통과하고 조건이 맞을 때 자동으로 `main` 에 머지된다. 일반 리뷰 루프 PR 과 마지막 화면 PR 은 지금처럼 주인이 머지한다.

The R1 brief (`oneshot_brief`) shows the walking skeleton and the
authorization as two lines of its own, in plain Korean.

## The active slice and its lifecycle

For a sliced record the S4 stages read the active slice record
(`oneshot_slice.current(spec)`, the entry of `oneshot.slices` named by
`oneshot.active_slice`) instead of the run-level `tests_head`, `built_head`,
`contract`, `cases` and `reviews` an unsliced record keeps as today. The
unsliced fields stay readable as the legacy fallback the review and pin
changes below rely on.

Branches and worktrees. Every slice has its own branch and linked worktree.
For a new run Slice 1's is the run's bootstrap branch `oneshot-initial` in
`<repo>-worktrees/oneshot-initial`, cut off the repository base commit on
`main` (the approved design is committed there, `design_committed`). Every
later slice gets `oneshot-initial-s<k>` in
`<repo>-worktrees/oneshot-initial-s<k>`, cut off the current `main`; its
`base` and `slice_base` are that commit. A targeted fix gets
`oneshot-fix-s<k>-<n>` (below). After all backend slices merge, `oneshot-initial` is
created again at the merged `main` for the screen work (S5–S8); the final pull
request from `oneshot-initial` therefore carries only the screen work. A
rescued run (below) keeps its monolith branch and pull request untouched: its
slices, Slice 1 included, use `oneshot-initial-s<k>` and its screen lane uses
`oneshot-initial-screen` (see "The screen lane's state"), so no push ever
needs to replace an existing remote branch and nothing is force-pushed.

A slice's record carries `id`, `title`, `walking_skeleton`, `modules`,
`requirements`, `depends_on`, `verify`, `branch`, `worktree`, `base`,
`slice_base`, `status`, `head`, `tests_head`, `contract`, `cases`, `pr`,
`gate`, `smoke`, `measure`, `review`, `merge`, `working` and `stopped`.

Statuses: `queued` → `active` → (`measure`) → `review` → `merging` → `merged`,
with `paused` (a targeted fix is ahead of it) and `stopped` (its own reason).

1. A slice is unblocked when every slice its `depends_on` names is `merged`.
   The server cuts its branch off current `main` and starts its tests turn
   (`oneshot_build`, S4 tests-first) with only the slice's requirements,
   planned tests and modules.
2. The slice runs the existing stages in its own worktree: tests → build →
   gate → smoke → measurement → review. Each record goes into the slice's
   entry under `oneshot.slices`; the run-level fields of an unsliced record
   are not written.
3. As soon as its build passes, the slice opens its own draft pull request on
   `main` (as step 12 does for #1), with the slice-scoped title and body
   below. The pull request stays a draft until the backend review allows the
   slice's head: the allow makes it ready (the ready transition
   `oneshot_pr.handed` already makes with the person's `gh`), which is what
   lets a human-merge slice be merged and what the auto-merge gate needs.
4. When `verify.measure` is not empty, the slice's measurement runs on its
   head and the owner approves it, as in step 12; the measurement and its
   comment stay on the slice's pull request. A slice with an empty
   `verify.measure` runs no measurement.
5. `oneshot_review` reads `slice_base..HEAD`; a refusal goes to that slice's
   build turn, and a conflict goes to the owner's board as today. An allow
   records the review and marks the pull request ready (the same ready
   transition) before anything merges.
6. On an allow, the isolated merge below runs when auto-merge is authorized;
   otherwise the owner merges the ready pull request on GitHub and the next
   server read records `merge.how = "human"`.
7. After the merge the slice's worktree is removed and its branch deleted
   (locally, and on the remote only while the branch's tree is the merged
   commit's, the rule the Review Loop's own cleanup uses), and the next
   unblocked slice starts.

A slice's `stopped` stops only that slice. The run's own `stopped` belongs to
the lane the owner is looking at: the active slice's stage or the screen lane.

## Screen entry after the backend

`slice.backend_merged` requires a nonempty plan with every slice marked
`merged` before the server can enter `split`. Until it holds, the run's stage
stays in the backend lane (`slices`, `tests`, `build`, `measure`, `review`,
`conflict`) and `split` is unreachable. When the last slice merges the server sets
the run's stage to `split`, creates the screen branch at the merged `main`
(`oneshot-initial`, or `oneshot-initial-screen` for a rescued run), and starts
S5's worker there. S5 reads the API from the server's own design copy
(`oneshot_front.served`), whose walking skeleton is now built on `main`; S7's
build and end-to-end tests run against that API.

Older runs that already opened their screen branch retain both lanes.
Each slice's worker runs under its own store key (`spec:<repo>:<sid>`) with its
own `working` and `stopped`; the screen lane keeps `spec:<repo>`. An owner
gate submission (`board`, `r2`, `r3`) is refused only while that gate's own
worker holds the run, and a stopped slice never blocks a screen stage. A
merge into `main` meanwhile is picked up at the start of each screen stage's
worker: the screen branch merges `main` when that is clean, and stops the
screen stage with the conflicting paths when it is not.

## The screen lane's state

S5–S8 run in the run's own worktree. A new run's screen branch is
`oneshot-initial`, recreated at the merged `main` after all backend slices merge. A
rescued run's is `oneshot-initial-screen`, cut from the merged `main` and
checked out in the run's worktree, because its `oneshot-initial` still holds
the monolith branch and its pull request. Both names are recorded in
`oneshot.screen.branch`, and `oneshot_spec.own_tree` accepts that branch for
the screen lane as it accepts `oneshot-initial` for the backend lane. A
sliced record does not write the run-level `tests_head`, `built_head`,
`contract`, `cases`, `runner` and `gate` that the screen stages read today,
so the screen lane keeps its own record in `oneshot.screen`:

| Field | What it holds |
| --- | --- |
| `branch` | `oneshot-initial` (a new run, recreated at `main`) or `oneshot-initial-screen` (a rescued run) |
| `base` | the `main` commit the screen branch was cut from or last synced with |
| `head` | the worktree HEAD the current screen stage was opened on |
| `synced` | the `main` commit merged into the screen branch last |
| `tests_head`, `contract`, `cases` | built at each screen stage start from every slice whose status is `merged` (and every merged fix): `tests_head` the newest one's, `contract` and `cases` their union |
| `pins` | `[{slice, commit, contract}]`, one entry per merged slice: `commit` is the slice's `merge.commit`, the squash commit on `main`, and `oneshot_pins.differences` compares that slice's contract files at it |
| `runner`, `gate` | the adapter's `gate_cmd` and the runner at `head`, as `built_front` already reads them from the adapter |

- S5, S6 and R2 call `oneshot_review.holding` and `approval` with
  `passed="screen_head"` (the `screen.head` value); a tree that moved off it
  stops the screen stage with that reason, and `[재개]` takes `screen.head`
  from the worktree and runs the stage's check again. A screen stage is never
  bounced to `build`, which `oneshot_review.rebuild` does for the backend lane.
- `oneshot_front_build.built_front` and `build_front_text` read `screen`'s
  `pins`, `cases`, `tests_head`, `contract` and `gate` instead of the
  run-level fields: the pin check runs once per `pins` entry, each against
  the merged slice's squash commit on `main` (an ancestor of the screen head,
  never its pre-squash `tests_head`), and the pinned-case check runs over the
  union of the merged slices' `cases`; `{tests_head}`, `{contract}` and
  `{gate}` in the build turn's text come from the same place. From
  `build-front` on, `front_built_head` and the stages that read it
  (`critique`, `phone`, `pc`, R3) stay exactly as they are.
- S8 opens the final pull request from the screen branch with no `only`
  record: `specs._opened` passes `only` only when the record has no `slices`,
  and a rescue clears the legacy `oneshot.pr1` (keeping its value in
  `rescue.monolith.pr1`), so a sliced or rescued record never passes `pr1` to
  `specs.existing_pr`; `specs.opened` creates the final draft, the existing
  ready step after the text turn takes it out of draft, the run records it as
  `spec["pr"]`, and its stage becomes `done`. S8 does not wait for the
  remaining slices: the screen pull request carries the screen work alone, and
  an open specialized slice or fix pull request stays out of it and out of
  Review Loop.

## Isolated auto-merge for reviewed backend slices

Authorization. The owner's explicit `slice_merge: true` at R1 (above) writes
on the spec, in the same save as the approval itself:

```json
"auto_merge": {"run": "<oneshot.run>", "r1_round": 2, "at": 1766000000}
```

It belongs to that run record only. It is not a `loop.py` setting, and it
authorizes only the backend slice and targeted-fix pull requests of this run:
the branch is one of `oneshot.slices[].branch` or `oneshot.fixes[].branch`,
and the pull request number is the one recorded on that slice or fix. The
final/screen pull request and ordinary Review Loop pull requests are never its
object.

Review Loop does not see slice or fix pull requests. Its lookup that resolves
a pull request to a specification (`loop.by_pr`, `loop.unlinked`) knows only
`spec["pr"]` and the run's own branch, so one exclusion rule joins those two
lookups in `tool/main/loop.py`: a pull request whose number is a
`slices[].pr.number` or `fixes[].pr.number` of any oneshot run, or whose
branch is a `slices[].branch` or `fixes[].branch` other than the run's own
`oneshot-initial`, is never listed by `loop.prs()` and refused by
`loop.take()` (409) with that reason, whatever the run's stage
(`oneshot_slice.loop_excluded(name, number, branch)`). The `oneshot-initial`
branch is left out of that rule because a new run uses it for Slice 1 and
then for the screen lane: a pull request on it is resolved by today's
`unlinked`/`by_pr` lookups and `oneshot_profile.in_run` — Slice 1's draft is
excluded while the run is unfinished, and the run's final pull request
(`spec["pr"]`, S8's final/screen pull request) is admitted once its stage is
`done`. Nothing else in `loop.py` changes: its human `[머지]` authorization,
its maintenance preparation and its merge path stay as they are (PR #75).

The merge gate (`oneshot_merge.ready`), read under `oneshot._lock` right before
acting; each failure is a stop reason on the slice and changes nothing:

- authorized: `auto_merge.run` is this run's, and the slice sits in `review`
  with its review allowing this `head`;
- exact identity: the worktree HEAD is that `head` and the tree is clean
  (`oneshot_review.moved`); the pull request's base is `main`, and GitHub's
  own head and base for the PR are that `head` and `main`
  (`gh pr view <n> --json headRefOid,baseRefName`), with its state and merge
  commit read back (`gh pr view <n> --json state,mergeCommit,baseRefName`) and
  its draft flag read the same way (`gh pr view --json`). A draft is made
  ready (the same ready transition) and its head is read back after that
  call; the merge then binds the reviewed head through `--match-head-commit`.
  Also `specs.current_merge_base(path, base, head)` equals the `base` recorded
  on the slice;
- scoped gate: the slice's gate passed on that head, with the slice's pinned
  cases run and passing, and the main regression check passed: the pinned
  cases of every already-merged slice are in the same run's report as
  `[classname, name, file]` and pass; a dropped, skipped or renamed one fails;
- smoke and measurement: every `verify.smoke` stage passed on that head, and
  when `verify.measure` is not empty the owner approved a measurement of that
  head (`oneshot_kept.measured_text` for the slice);
- review: `review.verdict == "approve"` and `review.head == head`;
- no open conflict and no stop on that slice.

Merging: `gh pr merge <n> --squash --match-head-commit <approved>`, the flags
the Review Loop's own merge already uses, then the merge state read back. A
merged pull request records `merge = {commit, base, at, how: "auto"}`,
fast-forwards local `main` to `origin/main` as `loop.finish` does, removes the
slice's worktree and deletes its branch under the rule above, and starts the
next unblocked slice or S5. Any mismatch writes the stop and stops there: no
build turn, no retry, no partial merge. `[재개]` runs the gate again from its
first read.

## Slice-scoped pull request metadata

Title: Korean, at most 80 characters, naming the slice and its outcome:
`원샷 S2 · 영상 분리와 배경 복구`. `oneshot_publish` trims the slice title to
fit and never uses the raw `spec.goal`. Every publication compares the wanted
title and body with what the slice last published and edits the open pull
request with both `--title` and `--body-file`, so a slice title edited at R1
reaches the pull request on the next publish, not only at create.

Body: four sections and no requirement dump.

```
## 이 조각이 하는 일
S2 · 영상 분리와 배경 복구 — <one line>

## 맡은 모듈과 요구
- M4 video separation — R33, R47
- M5 background repair — R47

## 검사와 실측
- 게이트 통과: <head 앞 12자> (조각 계약 7개, 머지된 조각의 계약 12개 회귀)
- 스모크: separate 통과
- 실측: m12 승인 (<head 앞 12자>)

## 막힌 것과 주인 결정
- 없음
```

The full requirement text and the API stay in the committed
`docs/design/core.md` and `docs/design/api.yaml` (or `backend.md`), named by
path in the body's first line, never copied. The measurement comment on the
pull request stays as step 12 writes it.

## Slice-scoped review, pins and prompts

Review diff. `oneshot_review.frozen` writes `git diff` from `slice_base` to
`head` for a sliced record and keeps `start_head..HEAD` for an unsliced one.
The review prompt carries only the active slice's part of the design (its
owned items and the items their `depends_on` reaches, entities and flows
included), the requirements its `depends_on` reaches, its contract files, its
own earlier refusals with their answers and rulings, and the measurement of
that head.

Contract pins. `oneshot_pins.differences` and `oneshot_build`'s pin check
compare the active slice's `contract` files against that slice's `tests_head`,
never the whole run's list. A merged slice's contract files live on `main` and
run as ordinary regression tests: the main regression check runs their pinned
cases by identity from the merged slices' records. A change a slice needs in a
merged slice's file is not a pin conflict of the active slice; it takes the
cross-slice route below.

Turns. The tests and build turns receive the active slice's modules,
requirements, planned tests, contract files and `verify`, plus the merged
slices' regression cases; the committed design files stay readable for
reference. `oneshot_tell` and `oneshot_tell_prompt` inject only the active
slice's defects and requirements. The prompts and the fitted policies are not
changed by anything else in this step.

## A defect in an already-merged slice

A later slice's build or tests turn, the server's measurement, or the owner's
report (`oneshot_tell`) may name files or requirements of a slice whose status
is `merged`. The server never widens the active slice:

1. It pauses the active slice (`status = "paused"`, worktree and head kept),
   writes a fix record in `oneshot.fixes`, and cuts `oneshot-fix-s<k>-<n>` off
   current `main` in its own worktree.
2. The fix is scoped to that merged slice's `modules` and its regression
   tests; its gate, smoke and contract check are the merged slice's; its
   review is `oneshot_review` on the fix branch's `slice_base..HEAD`.
3. It merges under the same auto-merge contract, or waits for the owner when
   no auto-merge is authorized.
4. After the fix merges, the paused slice's branch is brought up to date:
   the merged `main` is merged into the slice branch (a merge commit, never a
   rebase), which moves `base` and `slice_base` to that `main` commit and the
   slice's `head` to the merge commit. The slice then runs its build check —
   gate, pinned cases, main regression and smoke — and the backend review
   again on that new head before it may merge; its `oneshot_review.frozen`
   diffs from the new `slice_base`, so only the slice's own change is read
   again. A conflict stops the slice with the conflicting paths and both
   branches left exactly as they are; nothing is force-overwritten.
5. The fix record keeps `implicated_by` (which worker, the requirement or
   location, and the owner's words when there were any) and `resume_slice`.

The pause, the fix and the resume are idempotent across restarts: start-up
reads each fix's pull request and merge state, records a merge it finds, and
resumes the slice only when the fix's merge commit is an ancestor of the slice
head.

## Rescue: checkpoint-and-split an existing monolithic run

A run that already holds one long `oneshot-initial` branch is offered a rescue
that keeps everything committed and every record, freezes a working core as
Slice 1, and splits the unresolved pipelines into follow-up slices. It is
exercised only on a synthetic fixture of this shape; nothing in this step runs
against the live repository.

The endpoints. `GET /api/oneshot/spec/{repo}/rescue` returns the preview and a
`digest` of it: the checkpoint head and why it was chosen, the file set
proposed for the core slice, the modules and requirements proposed for Slice
1, the follow-up slices with their modules, requirements, planned test ids and
contract files, and every item that would block the rescue.
`POST /api/oneshot/spec/{repo}/rescue` with `{"digest": "…"}` applies exactly
that preview; a record changed since answers 409.

Validation, fail closed with nothing written and the exact items listed: the
record is monolithic (no `slices`); its stage is in the backend lane; no turn
is in flight and no worker runs; the worktree is the `oneshot-initial`
checkout of the run's repository and clean (`specs.dirty` false, uncommitted
paths listed); `design_head` and `tests_head` are commits in the worktree and
`tests_head` is an ancestor of the chosen head; every path in `contract`
exists at `tests_head` and at the chosen head; every case in `cases` maps to a
contract file — by the `file` the report names, or, where the report names
none (a `cargo nextest` report omits it, and `oneshot_answers.ran` already
matches such cases by class and name), by the planned test its class and name
match in the design, whose contract file is the case's — and every contract
file to a slice. Only a case that still matches no contract file blocks the
rescue, listed with its class and name.

The checkpoint. The preview proposes the highest head the run already
verified: `built_head` when it is set — `oneshot_build.built` writes it only
after the gate, the pinned cases, the health check and the smoke all passed —
else a head an approved measurement names, else `tests_head`. The owner keeps
it or picks another recorded head. Slice 1 is not the monolithic head itself:
its branch, `oneshot-initial-s1`, is cut from `main` in its own linked
worktree `<repo>-worktrees/oneshot-initial-s1` (the run's own worktree stays
on the monolith branch until the screen lane takes it), and only the core
slice's files are taken from the checkpoint commit (`git checkout` of those
paths at that commit), so Slice 1's pull request carries the core slice alone
and the unresolved pipelines' code and tests never reach `main`. The preview
proposes that file set — `docs/design/**`, the core's contract files, and the
paths the product's smoke stages declare for the core's stages
(`smoke.stages[].owns`) — and the owner may add or drop paths. The monolith
branch and its pull request stay exactly as they are: no remote branch is
renamed or replaced, and `rescue.monolith` records the branch, its head and
its draft pull request. Slice 1 gets `walking_skeleton: true`, `head` = the
rescue commit, `tests_head` = that commit, its `contract` and `cases` = the
core's files and cases, and `base` / `slice_base` = the repository base
commit on `main`. It is pushed as a draft pull request from
`oneshot-initial-s1`, now titled and bodied as Slice 1.

The split. The remaining modules, in design `depends_on` order, become
`S2..Sn` off `main`: each owns its modules and requirements, `depends_on` from
the modules' own dependencies, `verify` from the design's tests and the plan's
smoke stages where they match, `status: queued`, and `contract` = the contract
files its planned tests live in. Their planned tests stay in the design, and
each follow-up's own tests turn writes them again on its branch — they fail
there first, because its code is not on `main`, so the red check of the
tests-first stage holds. A contract file whose cases point into two slices or
into none blocks the rescue and is listed; the preview lets the owner place it
in a named slice or leave it in Slice 1, and applying without that answers
409.

What is preserved. The committed code on the monolithic branch and its pull
request stay, and so does every earlier field of the record: `reviews`,
`measures`, `answers`, `rulings`, `escalations`, `told` and the history are
not rewritten or dropped, and the run folder beside the record keeps its
measurement ledgers and inputs (`review-*.diff`, `answer-design-*`,
`measure`, `measure-app`, `smoke`, `listen-cache`) as they are. The one
pointer the rescue clears is `oneshot.pr1`, whose whole value is kept in
`rescue.monolith.pr1` — S8's publication must not be bound to the monolith's
draft pull request. The rescue adds one field and the `slices` list beside it:

```json
"rescue": {"at": 1766000000, "from_head": "0fee0559a574", "from_tests_head": "418c1ffeb3fe",
           "design_head": "66c036083e80", "core": "S1", "follow_ups": ["S2", "S3"],
           "monolith": {"branch": "oneshot-initial", "head": "0fee0559a574", "pr1": 1},
           "preserved": {"reviews": 47, "measures": 47, "escalations": 57}}
```

Old reviews keep their round numbers; a slice's own reviews start at round 1
in its record. After the rescue the run is an ordinary sliced run: Slice 1
goes through its slice checks on its own head (its build turns repair anything
the core's own cases still fail there, as any slice's do), its review, its
merge and the remaining slices. S5 starts after the last backend merge. The
monolithic record's approved measurement stays as history; a sliced run's
measurement is one of the slice's own head.

## State schema

| Field (under `oneshot`) | Shape | Meaning |
| --- | --- | --- |
| `slices` | list, in merge order | one record per slice, the fields named above |
| `active_slice` | `"S2"` or `""` | the slice a turn or worker is on; empty between slices and in the screen lane |
| `auto_merge` | `{"run", "r1_round", "at"}` or absent | the owner's explicit `slice_merge: true` at R1, for this run's backend slice and fix merges |
| `slice_merge` | `{"run", "r1_round", "auto_merge": false, "at"}` or absent | the owner's recorded `slice_merge: false`, the human merge path |
| `fixes` | list | targeted fix records: `id`, `slice`, `branch`, `worktree`, `base`, `slice_base`, `head`, `tests_head`, `contract`, `cases`, `pr`, `gate`, `review`, `merge`, `status`, `implicated_by`, `resume_slice`, `working`, `stopped` |
| `screen` | object or absent | the screen lane's `branch`, `base`, `head`, `synced`, `tests_head`, `contract`, `cases`, `pins`, `runner` and `gate`, read instead of the run-level S4 fields once Slice 1 has merged |
| `rescue` | object or absent | the checkpoint-and-split record above; `rescue.monolith` keeps the monolith branch, head and `pr1` |
| `stage` | adds `slices` | between backend slices: no build turn runs, a merge or the next slice is waited on |

The run-level `tests_head`, `built_head`, `contract`, `cases`, `reviews` and
`pr1` keep today's meaning for an unsliced record only: a sliced record never
writes them (slice publications use `slices[i].pr`; the screen lane uses
`screen` and S8's final pull request is the task's own `pr`), and a rescue
clears `pr1` while keeping its value in `rescue.monolith.pr1`. For a sliced
record the active slice's entry is the only copy the S4 stages write and read,
and the slice records hold the per-slice history after the active slice moves
on.

## Module ownership

| Module | What it owns in this step |
| --- | --- |
| `tool/main/oneshot_sheet.py` | the `oneshot-slices` block, the DAG and ownership checks, the sheet's slice section, slice ids in `decidable`; `slice_merge` kept out of `decidable` and out of the brief's `rest` |
| `tool/main/oneshot_spec.py` | stage `slices`; the R1 submission's required `slice_merge` field and the `auto_merge` or `slice_merge` write it makes; `active_slice`; `own_tree` accepting `screen.branch` for the screen lane; resume routing per lane |
| `tool/main/oneshot_slice.py` (new) | the slice records, the unblocked queue, branch and worktree cut and cleanup, per-slice stores (`spec:<repo>:<sid>`), `current(spec)`, `loop_excluded(name, number, branch)` (numbers of slice/fix PRs and slice/fix branches other than `oneshot-initial`) |
| `tool/main/oneshot_merge.py` (new) | the isolated merge gate, the ready transition, the squash merge, the main fast-forward and cleanup |
| `tool/main/oneshot_build.py` | slice-scoped tests and build checks, the slice's `cases`/`contract`, the main regression check, `record` and `lost_tree` over slice worktrees, measurement only when `verify.measure` is not empty |
| `tool/main/oneshot_measure.py` | the slice measurement, per-slice records |
| `tool/main/oneshot_measure_plan.py` | the plan check judged for the active slice: its requirements and reachable outside calls, its `verify.smoke`/`verify.measure`, its episodes and deferred checks; a measurement-free slice's empty `metrics` |
| `tool/main/oneshot_smoke.py` | the slice's declared smoke stages |
| `tool/main/oneshot_publish.py` | the slice title (at most 80 characters, refreshed with `--title`) and the four-section body; the slice's own `pr` record, never `pr1` |
| `tool/main/specs.py` | `_opened` passes `only` to `pull_request`/`existing_pr` only when the record has no `slices`, so a sliced or rescued record never binds S8's publication to `pr1` |
| `tool/main/oneshot_review.py` | the `slice_base..HEAD` frozen diff, the slice-scoped prompt, prior refusals, answers and rulings; `measured_text` required only when `verify.measure` is not empty; `passed="screen_head"` and the screen lane's stop for S5, S6 and R2 |
| `tool/main/oneshot_pins.py` | the active slice's pins, the screen lane's one comparison per merged slice, and the merged slices' cases as regression checks |
| `tool/main/oneshot_tell.py`, `oneshot_tell_prompt.py` | slice-scoped defects and requirements in the build and tests turns |
| `tool/main/oneshot_fix.py` (new) | the targeted fix branch, the active slice's pause, merge of `main` into the slice branch, `base`/`slice_base` move and resume |
| `tool/main/oneshot_rescue.py` (new) | the checkpoint-and-split preview and apply; the core file set on a fresh `oneshot-initial-s1` branch; the monolith branch and `pr1` kept in `rescue.monolith`; the screen branch name `oneshot-initial-screen` |
| `tool/main/oneshot_profile.py` | `STAGE_ORDER` with `slices`; `in_run` keeps its meaning for the run's own `pr` |
| `tool/main/loop.py` | one exclusion rule beside `by_pr` and `unlinked`: slice and fix pull requests are never listed by `prs()` and refused by `take()`, by PR number and by slice/fix branch other than `oneshot-initial`; its merge policy untouched |
| `tool/main/oneshot_front.py`, `oneshot_front_build.py` | the S5 entry after all backend slices merge; the screen branch (`oneshot-initial` or `oneshot-initial-screen`) cut from `main` and its sync; `screen.head` for S5, S6 and R2; `built_front` and `build_front_text` reading `screen`'s pins (at each merged slice's squash commit), cases and gate |
| `tool/main/oneshot_pr.py` | S8 from the screen branch: the final pull request with no `only` record, recorded as `spec["pr"]`, independent of the remaining slices |
| `tool/prompts/oneshot-design*.md`, `oneshot-tests*.md`, `oneshot-build*.md`, `oneshot-review.md` | the slice rules each turn is given |
| `web/src/lib/oneshot.ts` | slice types, `STAGES` gains `slices`, the `slice_merge` field on the R1 submission, labels |
| `web/src/components/OneshotSpec.tsx` | the R1 slice table, the `slice_merge` two-option control, the rescue preview and confirm |
| `web/src/components/OneshotTrack.tsx`, `OneshotWindow.tsx` | the slice list and statuses, the active slice on the run row |
| `web/src/components/OneshotMeasure.tsx` | which slice a measurement belongs to |

## Restart, failure and idempotency

- One worker per store key still holds: the run lane on `spec:<repo>`, each
  slice on `spec:<repo>:<sid>`. At server start a slice whose worker was
  running is stopped with `restart` on that slice (its cut turn charged once
  through `oneshot.settled`), resumable by `[재개]`, and the other lane is left
  alone.
- `[재개]` resumes the lane that stopped: a stopped slice its own stage through
  the slice store, a stopped run the screen lane as today.
- A slice is created once: `branch` and `worktree` are written before
  `git worktree add`; an existing branch or worktree is adopted only when its
  HEAD is the recorded head, else the slice stops naming both.
- The merge reads GitHub before it acts: a pull request already merged is
  recorded, cleaned up and never merged again; a slice left `merging` by a
  crash is settled the same way at start-up.
- The local fast-forward of `main` and the worktree and branch cleanup are
  re-runnable and check before doing; a failure stops the slice with Git's
  message and nothing is forced.
- Pause, fix and resume are idempotent: the fix record is written before its
  branch is cut, the merge state is read before resuming, and a merge conflict
  stops with the paths and leaves both branches as they were.
- Each transition is one save under `oneshot._lock` (the spec file lock), so a
  crash leaves the old record or the new one. The only asymmetry is a GitHub
  write that succeeded and a record write that failed, and the start-up read
  resolves it.

## Verification criteria

The four code specs each land on their own pull request and declare their
review obligations:

| Step | Spec | Criteria | Evidence |
| --- | --- | --- | --- |
| 26a | `oneshot-slice-dag-and-auto-merge` | async, data, security | api, offline |
| 26b | `oneshot-slice-pr-metadata-and-scoping` | data | offline |
| 26c | `oneshot-cross-slice-fix-and-rescue` | async, data | api, offline |
| 26d | `oneshot-slice-ui-and-e2e-verify` | async, data | api, browser, offline |

Offline (all four, on temporary Git repositories and isolated records in
`tool/test_oneshot*.py`):

- the DAG checks: a cycle, an orphan slice, a module in two slices, an unknown
  module or requirement id, no walking skeleton and two walking skeletons each
  refused with their reason; a valid plan stored in topological order;
- the R1 authorization: a submission without `slice_merge` refused (400);
  `모두 승인 (N)`, an edit round and the brief's `rest: true` never write
  `auto_merge`; `slice_merge: true` writes it in the approval's own save and
  `slice_merge: false` records the human merge path and writes no
  `auto_merge`;
- the lifecycle: a three-slice DAG runs tests → build → gate → smoke →
  measurement → review → merge per slice, each cut off current `main`, the next
  only after the previous merged; the walking skeleton merging starts S5; a
  stopped slice 2 leaves the screen stage running; a slice's draft PR is made
  ready only by its review's allow (or by the auto-merge gate before merging);
- the auto-merge gate refused on each mismatch (moved head, moved base, dirty
  tree, failed gate, missing smoke stage, unapproved measurement, refused
  review, missing R1 authorization, still a draft) with nothing changed, and on
  success fast-forwarding local `main`, removing the worktree and starting the
  next slice; a PR already merged on GitHub recorded once and never merged
  twice; a restart in `merging` settled the same way;
- the PR #75 non-regression and loop exclusion: `loop.py`'s merge path,
  settings and default `auto_merge` unchanged, an ordinary Review Loop PR and
  the final/screen PR still needing the owner's `[머지]`; a slice or fix PR of
  an unfinished or finished run is never listed by `prs()` and `take()`
  refuses it (409), while a PR on the run's own `oneshot-initial` branch (the
  Slice 1 draft while unfinished, S8's final PR once `done`) keeps the
  `unlinked`/`by_pr` + `in_run` rule and the final PR is admitted after `done`;
- the screen lane: S5, S6 and R2 hold and approve against `screen.head`, a
  moved tree stops the stage instead of bouncing to `build`, `built_front`
  reads `screen`'s pins and cases — each pin compared at the merged slice's
  squash `merge.commit` on `main`, never its pre-squash `tests_head` — and
  the union of merged slices' cases passes, and S8 opens the final PR from the
  screen branch with no `only` record and records it as `spec["pr"]` while a
  still-open slice PR does not block it, on a new run (branch
  `oneshot-initial`) and on a rescued one (branch `oneshot-initial-screen`,
  with the monolith's `oneshot-initial` untouched);
- the metadata: a Korean title of at most 80 characters refreshed with
  `--title` on an edit, a four-section body with no `R…: <text>` line, and the
  pull request edit call receiving both `--title` and `--body-file`;
- the review: the frozen diff is `slice_base..HEAD`, the prompt carries only
  the active slice's items, requirements and prior refusals, an unsliced record
  still reads `start_head..HEAD`; a slice with an empty `verify.measure` is
  reviewed without a measurement, one with a non-empty `verify.measure` is not;
- the plan check: the plan is judged for the active slice — only its reachable
  outside calls must be covered, its `verify.smoke` ids must be in
  `smoke.stages`, its `verify.measure` requirements must be reached, and an
  empty `metrics` list is accepted only for a slice with an empty
  `verify.measure`;
- the pins: a change to the active slice's contract file refused, a change to
  a merged slice's contract file creating a fix instead, a dropped, skipped or
  renamed case of a merged slice failing the main regression check;
- the prompts: the build, tests and tell text names only the active slice's
  defects and requirements;
- fix and rescue: a fix PR off `main`; after it merges, the paused slice's
  branch takes a merge commit, `base`/`slice_base` and `head` move to it, and
  the slice's gate and review run again on that head; a conflict stops with
  paths and both branches untouched; the rescue on a synthetic monolithic
  fixture (50+ contract tests, retained ledgers, a nextest report whose cases
  name no file) keeps every record and file, maps file-less cases by class
  and name, fails closed on uncommitted edits, a missing baseline commit or an
  unmapped contract file, takes the checkpoint from `built_head` when it is
  set (or a measured or tests head otherwise), cuts Slice 1 on the fresh
  `oneshot-initial-s1` branch from `main` with only the core file set so
  unresolved tests do not ride on it, leaves the monolith branch and its draft
  PR untouched, clears `pr1` into `rescue.monolith.pr1`, gives the screen lane
  `oneshot-initial-screen`, and yields follow-up slices that then run the
  sliced lifecycle.

API evidence (26a, 26c, 26d): the sliced lifecycle through the server's own
endpoints on an isolated repository and store, including the R1 submission
with `slice_merge`, `[재개]`, the rescue preview and its 409 on a stale digest,
and the merge outcome read back. Browser evidence (26d): the web lint, build
and browser suite over the oneshot screen flows, the R1 slice table and the
`slice_merge` control, the rescue preview and confirm, a paused slice showing
its fix PR, and the screen entry condition.

## Verification results

On 2026-12-21 the following focused checks ran in the task worktree.

- The focused pytest run passed 210 tests across `tool/test_oneshot_slice.py`,
  `tool/test_oneshot_fix_rescue.py`, `tool/test_oneshot_spec.py` and
  `tool/test_oneshot_brief.py`. The Windows account could not create a symbolic link, so
  the design-file symlink test skipped. The four focused HTTP cases passed
  again after adding the manual merge choice on the R1 brief.
- The FastAPI tests used temporary Git repositories, an isolated store and
  simulated GitHub replies. They checked R1 approval, the merged PR URL,
  S5 opening while the next slice runs, resume, a paused slice and its fix PR,
  and rescue with a stale digest (409) and a preserved monolith.
- `npm --prefix web run lint` and `npm --prefix web run build` passed with
  warnings. Both browser suites, `web/tests/oneshot_browser.py` and
  `web/tests/oneshot_proposal_browser.py`, passed against
  `web/dist` with synthetic runs. Chromium checked the two R1 submission
  paths, ordered PR links, the S5 unlock, targeted fixes, resume and rescue
  preview, cancellation, blockers and retry. The progress rows stayed aligned
  without horizontal overflow at 1600 and 400 pixels.
- During review, `web/tests/oneshot_slice_browser.py` served the built window
  with the real spec, rescue, measurement and conflict routes. Chromium
  entered a missing input, started measurement and submitted a ruling on
  a fresh first slice, a rescued first slice and a targeted fix after S5
  opened. Worker dispatch was stubbed. The rescued run kept measurement 47
  in its original history. Separate delayed rescue responses in
  `web/tests/oneshot_browser.py` checked that a refresh could neither enable
  another submission early nor hide a refusal or the final PR link.

## Done when

- The four code specs are implemented and merged in the order below, each with
  its own verification evidence, and Step 26 in the
  [overview](0-overview.md) and the step table here are marked done with their
  pull request numbers.
- A oneshot run's backend lands as ordered slice pull requests merged to
  `main` as they pass, with the final backend merge unlocking S5–S7, and each pull
  request, review diff, pin set and prompt speaking about one slice.
- The explicit human merge of `loop.py`, the final/screen pull request and the
  maintenance boundary stay exactly as they are.
- An existing monolithic run like `vtuber-ko-dub` can be checkpointed and
  split without losing committed code, ledgers or historical evidence.

## Steps

26c uses 26a's slice records. The screen in 26d uses 26c's fix and rescue
endpoints.

| Step | What | Status |
| --- | --- | --- |
| 26a | `oneshot-slice-dag-and-auto-merge` covers DAG checks, the slice lifecycle, S5 entry and R1 authorization | Done — #624 |
| 26b | `oneshot-slice-pr-metadata-and-scoping` scopes PR metadata, review diffs, pins and prompts to one slice | Done — #623 |
| 26c | `oneshot-cross-slice-fix-and-rescue` adds targeted fix PRs, pause and resume, and checkpoint-and-split rescue | Done — #652 |
| 26d | `oneshot-slice-ui-and-e2e-verify` shows the R1 plan, merge choice, progress, fixes and rescue controls | Done — [API, browser and offline checks](#verification-results) passed in this change |
