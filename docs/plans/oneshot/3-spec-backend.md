# Step 3 — Spec conversation, backend design, R1 and the backend build

The overall design is in the [overview](0-overview.md); this step starts
where [step 2](2-bootstrap.md) leaves the run: a spec in state `spec` with a
worktree on its branch.

Goal. A few turns of options turn the owner's sentence into scenarios and a
glossary; the agent designs the backend alone and shows it as one Korean sheet
(R1); after approval it writes the contract tests first, implements against
them, passes the gate and an independent read-only review, and hands a working
backend to step 4 without asking anything and without publishing anything:
nothing in this step pushes the branch or opens a pull request.

## What already exists and is reused

| Need | Existing piece | Where |
| --- | --- | --- |
| Requirements with status and grounds | `requirements` items: `id`, `text`, `source`, `status` (`confirmed`, `assumed`, `undecided`, `not_applicable`), conditions, `verify`, checked by `requirements` | `tool/main/oneshot_sheet.py` |
| A requirement the run cannot pass | `ended` names undecided items, and `cycle` refuses a loop through `depends_on` | `tool/main/oneshot_spec.py`, `tool/main/oneshot_sheet.py` |
| Asking with options inside an answer | The `choices` block and its buttons | `tool/main/specs.py` (`blocks`, `answered`) |
| A write session on a spec | The work session with the spec as system prompt, `done-report`, and the server rerunning `gate_cmd` | `tool/main/work.py`, `tool/prompts/work-spec.md` |
| Leaving the done-report before the pull request | The refactor branch: a spec with its own completion returns before `pr_turn` (`refactor_run.published`) | `tool/main/specs.py:1773` |
| Read-only sessions | `agent.read_tools`, as the review and prerequisite readings use | `tool/agent` |
| Syntax comparison of test files | `refactor_run.equivalent`, the whole-file AST comparison the refactor contract uses | `tool/main/refactor_run.py:473` |
| Blocks returned and written by the server | Planner pattern: the model returns named JSON blocks, the server validates and writes only inside a named folder | `tool/main/planning.py` |

Two existing pieces are deliberately not reused as they are.
`prerequisite_review` runs only inside a published pull request's Review Loop
and, once it passes, tells the session to implement everything and push; S4
has no pull request yet and must not push. The refactor test contract
(`refactor_run.contract`) reads `spec["refactor"]` and compares against
`start_head`, where the oneshot's contract tests do not exist yet, so it would
skip them as new files. S4 below reuses only their parts.

The oneshot run keeps its requirements in the spec record and renders them
with its own sheet; the ordinary write session never receives them.

## Stage states

`spec → design → r1 → tests → build → review → split`, held in the spec's
`oneshot.stage`. `split` is where step 4 begins. Stops follow step 2's
table, plus `tests` (the tests-first turn was refused three times), `gate`
(the build could not pass its checks within its attempts) and `review` (the
read-only review refused as many times as the Review Loop's round cap).

The step ships as three pull requests, in order:

| Part | Holds |
| --- | --- |
| 3a | S2, S3 and R1: `tool/main/oneshot_spec.py` (stages and HTTP), `tool/main/oneshot_sheet.py` (checks, sheet, translationese) |
| 3b | S4 tests first and the build, with the contract-test protection: `tool/main/oneshot_build.py` |
| 3c | The backend review: `tool/main/oneshot_review.py` |

The bootstrap's last act starts the first S2 turn. Each stage's worker hands
over to the next one itself; a hand-over refused because the server is going
down leaves the new stage stopped with `restart`. At start-up, a spec whose
run has written its commit point but whose first S2 turn never ran is stopped
with `restart` too, so `[재개]` starts it. A worker that fails in a way no
check foresaw stops with `block` and the exception named.

## S2 — Spec conversation

Runs in the run's own chat, with the `next`-style blocks.

1. The first turn reads the owner's sentence, the restatement and the profile,
   and asks at most three `choices` at a time: who uses it, the core
   scenarios, and what is out.
2. Each answer is folded into `requirements`. A scenario becomes one item
   whose `text` is written as "~하면 ~된다" and whose `postconditions` carry
   the observable result; `source.kind` is `original` when it comes from the
   owner's words, `decision` when from an answer, `policy` when the agent
   added it.
3. The glossary is a list of `{term, meaning, avoid}` taken from the owner's
   words; `avoid` lists the words not to use for the same thing. The agent
   may add terms but may not rename or drop one the owner used: a term of the
   previous glossary that appears in the owner's sentence or answers must
   still be there.
4. The stage ends when the server finds no `undecided` item and every
   `original` item has at least one scenario (a requirement with
   `postconditions` that is the item or names it in `depends_on`). The server
   judges the requirements as it will store them: a kept requirement keeps
   its stored `source` whatever the turn claims, an `original` item may not
   be dropped, and a cycle among the requirements' `depends_on` is refused
   here, where the conversation can still fix it. The agent cannot end it by saying so; a `choices` block in
   the turn that ends it is dropped. Until then the server records what is
   still open. The conversation keeps the agent's prose without its blocks.

Each turn replaces the requirements and the glossary whole in an
`oneshot-spec` block and may ask at most three questions in one `choices`
block. The owner answers through `POST /api/oneshot/spec/{repo}/say`.

The owner's turns are the only human input until R1, so S2 asks everything
the design depends on. What the agent still has to guess later becomes an
`assumed` item, which R1 lists first.

## S3 — Backend design

One model turn in the worktree, read-only, returning blocks. The server
validates them and writes the files.

| Block | Shape | Becomes |
| --- | --- | --- |
| `oneshot-entities` | `[{id: E1…, name, fields: [{name, type, rule, key}], relations, depends_on}]` | An entity diagram (Mermaid) and the storage keys |
| `oneshot-api` | `[{id: P1…, method, path, does, request, response, errors, depends_on}]` | The API table and the OpenAPI document |
| `oneshot-flows` | `[{id: F1…, name, steps: [{from, to, say, api}], depends_on}]` for the main scenarios | Sequence diagrams |
| `oneshot-assumptions` | `[{id: A1…, what, why, rejected, depends_on}]` | The sheet's first section, and part of the approved design the build receives |
| `oneshot-tests` | `[{id: T1…, test_name, given, when, then, depends_on}]` | The contract test plan |

Every item has a stable `id`, and `depends_on` lists the ids of the items it
was derived from: requirements, assumptions, entities and endpoints. The
server checks the references: every id exists, there is no cycle through the
requirements and the items together, an endpoint depends on at least one
requirement, a test on its requirement and
on every endpoint it calls, a flow on the endpoints in its steps, and
anything shaped by an assumption names it (the prompt asks for this; no code
can tell what an assumption shaped). A missing or dangling reference
refuses the block like any other S3 check.

Server checks before R1 is shown, each a refusal sent back to the model once:

- Every scenario requirement is covered by an endpoint and a test.
- Every endpoint names the requirements it serves; one serving nothing is
  refused as out of scope. No two endpoints share a method and path, so the
  OpenAPI document holds every approved row.
- A path uses letters, digits and `-_.{}/` only; nested lists (`relations`,
  `errors`, `avoid`) are lists of strings, and a field's `key` is a boolean. A wrong shape is a refusal, never
  a failed worker.
- No entity name, field, path or `does` uses a word the glossary's `avoid`
  lists.
- The profile is respected. Authentication is checked on whole path
  segments (`/login`, `/sessions`, `/auth`; not `/authors`): with `none`, no
  such endpoint, and with `password` or `oauth`, at least one. The data store and the framework are stated on the sheet and
  in the documents from the profile, not read from the blocks.

These refusals go back to the model once and stop the run with `block` on the
second. The length budget and the translationese check below also go back
once, but a second answer still over them is shown with the warnings listed.

When R1 is approved, the server writes into the worktree and commits:
`docs/design/backend.md` (the sheet) and `docs/design/api.yaml` (an OpenAPI
3.1 document written as JSON, which is valid YAML). It first checks that the
worktree is still the Git root on the oneshot branch and that the output
folder and both files resolve inside it, neither file a link, and the commit names the two files, so nothing
else staged meanwhile goes in. It records the commit as
`oneshot.design_head`. They are the new project's own documents.

## R1 — the backend sheet

### Language

The decision is Korean written directly, not translated. So every
person-facing string in the S2 and S3 blocks (`text` of requirements,
`does`, `what`, `why`, the glossary) is written in Korean by the model in the
same turn, under the style rules in the prompt. Identifiers, paths, types and
status values stay as they are. This is the new project's content, read by its
owner, like a pull request body, so it is not hub text that
`operator/english-progress` governs.

### Rendering

Code renders the sheet from the stored blocks; no model takes part, so the
sheet and the record cannot disagree. Order, top to bottom:

1. One line: what will be built, quoting the owner's sentence.
2. Assumptions the agent made, each with what it rejected. This is the part to
   read if nothing else is read.
3. What cannot easily be undone later: the storage schema's keys, the
   authentication choice, anything the profile marked public.
4. The entity diagram and the API table (method, path, one line).
5. Scenarios as "~하면 ~된다", each with the test that will check it.
6. Folded: flows, full request and response shapes, the glossary.

Length budget: sections 1–5 fit one screen at the app's default size, at most
seven assumptions and at most twelve API rows unfolded. The sheet folds
extra endpoints and reports their count. Adding an operation during screen
work must preserve existing operations and their callers regardless of row count.

### The translationese check

Deterministic, in `tool/main/oneshot_sheet.py`, run on every person-facing
string before the sheet is shown.

| Pattern | Example |
| --- | --- |
| Double passive | `~되어지다`, `~되어진다` |
| Noun chains | three or more `~의` in one clause |
| Calque connectives | `~에 대해`, `~에 있어서`, `~를 통해` used for "via" |
| Nominalised endings | `~하는 것이다`, `~할 것이다` closing a plain statement |
| Plural marker on things | `~들` on non-human nouns |
| English parentheses | an English word in parentheses after a Korean word that already says it |

A string over the threshold goes back to the model once with the matched spans
named; the check counts and names, it never rewrites. The threshold starts at
one match per string. Plural `~들` skips a list of words for people, and `~의`
chains skip nouns that end in `의` (`회의`, `동의`, …). The threshold, the
pattern list and the skip lists are the knobs; all are tuned on real sheets
from the first runs, not guessed further now.

### Approval

Per item: each assumption, endpoint row and scenario has approve or edit with a
comment, and the server moves the run on only when every item on the sheet,
folded or not, has a recorded decision (step 5 gives folded sections an
explicit approve-all).

Items depend on each other through `depends_on` (S3 above), so an edit to a
requirement, an assumption, an entity or an endpoint reaches the tests and
flows built on it. An edit therefore reaches further than the edited item:

1. The server collects the edited items and every item whose `depends_on`
   reaches one of them, transitively.
2. One turn receives the owner's comments and that whole set, and returns
   replacements for all of it; the S3 checks run again on the full design.
   An item outside the set that changed or disappeared refuses the answer,
   because its approval survives. Changed requirements follow S2's rules:
   stored sources, no original dropped, no owner's term renamed; a new one
   counts as a decision.
3. Every item in the set loses its approval, whether or not its text changed.
4. The sheet is shown again with the set marked: edited by the owner, changed
   as a consequence, or unchanged but needing approval again.

The number of rounds is recorded on the spec. The decisions arrive in one
`POST /api/oneshot/spec/{repo}/r1`, each item `{approve: true}` or `{edit:
comment}`; the server refuses a submission that leaves any item without a
decision. The items needing a decision are every requirement, a scenario or
not (a condition without `postconditions` is listed under the scenarios), and
every entity, endpoint, flow, assumption and test. An approval survives a
regeneration only when its item is outside the reached set and unchanged. An
edit turn that stops leaves the sheet as it was, and `[재개]` returns to it.

## S4 — Backend build

No human input. Three parts, each checked by the server rather than by the
agent's word.

A oneshot spec's turn never reaches `pr_turn` before S8. `specs._check` hands
every turn in a oneshot spec's worktree to `oneshot_build.checked` before any
general branch (a `spec-update`, the `done-report` check, the round gate, the
pull request). Success in `tests` means the planned tests fail, which the
general gate would count as a failure. In `build` the general round gate is
scoped (`git diff --check` for an unmapped change), so the stage reads its
own report and runs the full gate itself. A person's turn in the worktree,
or a turn in a stage S4 does not own, changes nothing. The branch stays
local until S8. Once S8 publishes (stage `done`), the hand-over ends and the
pull request's review loop is the ordinary one: a repair turn's `spec-update`
revises the spec, so a scope decision the person makes during review reaches
the reviewer. The screens replace `done` outside a revision, so its first item
is a screen, not a gate: a revision retires only the gates earlier revisions
put in (`revision_gates`).

The turns are the ordinary work session's (`work.session` on the run's
`build` model, `2-bootstrap.md` S0), sent as an `oneshot_build.Turn`. Each is checked against the run's
ledger before it is sent and charged when it ends, its cost unknown when the
CLI reported none. A turn that ends without reaching its check (stopped,
failed, cut by a shutdown) stops the stage with `block` or `restart` and the
reason, or with `provider` when the CLI's own words say its login is gone
(plan 21c). A refusal goes back to the session as the next turn with the reason;
the third refusal of a stage stops it (`tests` or `gate`). `[재개]` sends the
stage's turn again with fresh attempts, and start-up stops a stage whose turn
was running with `restart`.

Each turn names itself in `oneshot.inflight` with a token. A turn whose end
arrives after a newer turn was sent is still charged, but it clears and stops
nothing: the in-flight entry is the newer turn's. A turn `work.begin` refuses
before its thread starts ran no model, so it is not charged and leaves
nothing in flight, including when `work.begin` ends the turn itself before
refusing it: that end arrives on the thread that sent the turn, never on the
turn's own. `[재개]` is refused (409) while a stopped turn is still in
flight, because the next turn would lose that turn's charge. The next turn
a check hands back is sent only if no stop arrived by the time
`work.run_turn` sends it; a stop during the check or while the turn is
recorded leaves the stage stopped and resumable.

### Tests first

Starting with run version 4, each planned test declares `execution`. A
`review` case checks deterministic production logic locally and also runs
in the full suite. A `full` case can exercise real services, render output
or require measurement evidence through `after_measure`. Split a scenario
that needs both kinds of evidence into separate cases. Existing pins keep
their original full gate until the contract is revised.

After R1's approval, a write session receives the planned tests
(`oneshot-tests.md`), reads the committed design, and writes the tests in the
project's own test tool. It ends with an `oneshot-runner` block: the one-line
`command` that runs every test and writes a JUnit XML report to `{report}`,
the `contract` files holding the planned tests, and the `config` files that
change how the tool runs them. The block, the checks and what they cannot
prove are in [step 6](6-free-stack.md#s4--contract-tests-in-the-projects-own-tool).
The server then checks:

- Every listed file exists inside the worktree, and a file the turn changed
  that names a planned test is in `contract`.
- One run of `command`, with `{report}` set to a path in the run's folder
  outside the worktree, writes the report, and every planned test is in it
  and fails or errors. A planned name matches a testcase's name in any case,
  or followed by a parameter (`name[…]`, `name (…)`). A case that passes
  checks nothing, a skipped one neither, and two cases with the same class,
  name and file cannot be told apart.
- The changed files and HEAD read the same after the run as before it, so a
  file the run itself rewrote is never committed.

When all three hold, the server writes the command, with `{report}` set to
`artifacts/junit.xml`, into the adapter's `gate_cmd`, commits the turn's
paths and the adapter alone, and records the commit as `oneshot.tests_head`.
It also records `contract` plus `config` as `oneshot.contract`, the command
as `oneshot.runner`, the gate as `oneshot.gate`, and each planned case as
`[classname, name, file]` in `oneshot.cases`. That commit, not the base
commit, is what later changes are compared against. The spec's `done` becomes
the gate and one line per scenario (`R1: <text>`), and the build turn
follows.

When this slice or a merged slice has review cases, the block also needs
a distinct `review_command` with one `{report}` placeholder. Pin the
selectors and configuration for both commands. The server checks the
review report against the full report at the tests commit and records
`review_runner` and `review_cases`. Selected identities must agree and
run exactly once. Full-only cases may be absent or explicitly skipped.
Only the full command goes into the adapter.

For a legacy run with pinned tests, resuming a clean backend build or
starting a review repair lets the design model classify the active slice's
unassigned tests. The model can return only test IDs and execution modes.
Measurement-bound tests stay full. Existing edits, queued owner instructions
and measurement repairs take precedence. The run keeps its original version
because other slices can still have older contracts. A later slice classifies
its own tests before its first tests turn.

When the classification requires a review command, the tests turn can
change runner configuration and add selector files. It must preserve the
full gate, existing test files and all pinned case identities. The server
compares both reports before accepting the selector. The build then resumes
with any outstanding review refusal.

### Implementation

The build turn (`oneshot-build.md`) names the pinned files and the checks.
Its `done-report` must cover every `done` item (`specs.shortfall`); the
server then runs `oneshot.gate` itself on the clean, committed HEAD
(`specs.judge`). The contract tests are protected against `tests_head` in
two ways, because a file that is unchanged is not yet a test that ran:

1. Unchanged. Before each gate, `oneshot_build` compares each `contract` and
   `config` file with its blob at `tests_head`: by blob id first, then, for
   a Python file, with `refactor_run.equivalent`, the whole-file AST
   comparison. A deleted or changed file is a refusal; new tests go in new
   files.
2. Ran and passed. After the gate passes, `oneshot_build` runs
   `oneshot.runner` once more and reads its report. Each pinned case must be
   there exactly once and passed; skipped, failing, missing or reported
   twice is a failure, whatever the gate's exit code said. A same-named test
   in another class, or in another file the report names, stands in for
   nothing, and a configuration the tests turn never listed shows here in
   what it does to the pinned cases.

Up to three attempts, then `stopped` with `gate`. When all checks hold, the
stage becomes `review` with the HEAD as `oneshot.built_head`; that is where
the backend review (3c) begins.

### Backend review

A oneshot reading of its own (`tool/main/oneshot_review.py`), between
agents and before any pull request. The build's success hands over to it as
a worker of the spec's store, like S2 and S3. The passed build is saved with
`working: "review"` before the worker starts, so a server that stops in
between leaves the run for `recover` and `[재개]`. The worker holds the
worktree, as a work turn does, from freezing its input until its verdict is
saved, so no other turn writes the tree it reads. When it lets go, the
instruction the person queued for the worktree meanwhile is sent, as after
any turn (`work.dispatch`); after a refusal it waits behind the build turn:

1. The server freezes the review input: the approved design, the
   requirements, and the diff from the base commit (`start_head`) to the
   worktree's HEAD, with that HEAD named. The HEAD must be the
   `built_head` the build checks passed, on a clean tree, both before the
   review turn and again before its verdict is applied. Otherwise the run
   goes back to `build`, stopped with `gate`, and `[재개]` sends the build
   turn so its checks run again. A worktree another turn holds stops the
   review with `block`. A
   copy of the diff is kept in the run's folder as the record, but the
   reviewer never reads it there: the read-only tools reach only tracked
   files of the worktree (`agent/read_tools.py`, `git ls-files`).
2. Delivery: the design, the requirements, the profile and the pinned files
   go into the review turn's prompt itself; the diff is written with
   `read_tools.save_diff` to the fixed path inside the worktree's Git
   directory that the existing `pr_diff` tool reads, as Review Loop does (a
   Claude reviewer is told that file's path). The source files are tracked,
   so `repo_read` reaches them. No read outside the repository is added.
3. A read-only session (`Read,Glob,Grep`, on the run's `review` model; an
   empty one is what the Review Loop settings name, through
   `oneshot.ROLES["review"]`) returns an
   `oneshot-review` block (`oneshot-review.md`): `{verdict, head,
   findings: [{location, severity, reason, evidence, area}]}`. `area` names
   the mechanism a P0 or P1 finding is about, in a few English words. The
   server refuses the block, and asks again once, when `head` is not the
   HEAD it was given (a verdict on another commit counts as none), when an
   approval carries a P0 or P1 finding, when a refusal carries none, or when
   a P0 or P1 finding has no `area`. Each review after the first also gets
   every earlier refusal's blocking findings, numbered by round with their
   areas: the reviewer checks those first, leaves out the fixed ones, and
   gives one that still holds, or that a fix moved to another case of the
   same mechanism, the earlier `area` word for word. A finding recorded
   before areas is listed without one, and the reviewer gives it a new one;
   such records never count towards `STUCK`. The turn is metered as
   the role `review`.

   A finding blocks only when the person would meet it: P0 and P1 are what an
   ordinary input, or a sequence of ordinary actions the design's flows allow,
   does wrong, and a case that needs unusual timing, a resource running out
   or a failure the design names no handling for is P2 unless it loses or
   corrupts data. A credential committed to the repository is P0; what a
   later deletion leaves in the history is plan 11's
   ([11-real-outside.md](11-real-outside.md)). The rules
   adapt to the rounds before, and the server checks each blocking finding
   against them (`oneshot_review.ruled`, `held`), asking again once like any
   other shape it refuses:

   | Rule | Applies | Holds |
   | --- | --- | --- |
   | `breaks` names the design items or requirements a finding breaks | every P1; a P0 may | ids of the design's items and the requirements they reach, through requirements' own `depends_on` (`anchors`), and for an Android or Windows run `CAP`, the approved capability list a permission no capability names breaks; a P1 that breaks none is P2 |
   | `repro` gives the ordinary inputs, in order, and the wrong result | P0 and P1 in an area refused in two rounds or more | the bar rises where repairs keep meeting new cases |
   | a P1 in an area no earlier refusal names points at a line changed since the last review, or carries `breaks` and a `repro` that shows it on this HEAD | rounds after two refusals whose later one had no fewer blocking findings (`narrowing`) | Git's `-U0` diff since the last reviewed HEAD; a P0 is never held back |

   The second rule and the third replace no stop: the loop keeps running and
   only the next round's reading changes. Each verdict records the added
   lines of the diff it read (`added`) and whether it read narrowly
   (`focus`), and the card shows the blocking findings, the areas no earlier
   round named and the added lines per round side by side.
4. On a refusal, the P0 and P1 findings go to the work session as one build
   turn with fresh attempts, saved with `working: "build"` and the worktree
   released before that turn is sent; a resumed build sends the same
   findings again while the refusal of the built HEAD stands. The turn also
   carries the earlier refusals in the same areas. An area refused in three
   rounds or more (`STUCK`) has its mechanism replaced, not patched: the
   same build turn is told that each fix of one case led to the next, to name
   the assumption the area's findings share, and to replace the mechanism and
   drop the special cases the old one gathered. Nothing stops for the person
   there; the loop keeps running with that turn. The
   contract-test check and the gate run again; the review runs again on
   the new HEAD with a new frozen input, and so on until an approval.
   The refusal that reaches the Review Loop's round cap (`rounds` in its
   settings) stops the run with `review`, the stop naming the HEAD it
   refused; `[재개]` of that stop counts refusals afresh and sends that
   refusal's findings to the build. Any other stop of the review (a restart,
   a turn that failed) reads the current HEAD again, whatever the cap is now.
5. An approval of the HEAD the input named moves the run to `split`. Every
   verdict is kept in `oneshot.reviews`.

Nothing in this reading pushes or opens a pull request. The owner sees its
verdict folded under R2.

## Prompts

`tool/prompts/oneshot-spec.md` (S2), `oneshot-design.md` (S3),
`oneshot-tests.md` (S4 tests first), `oneshot-build.md` (S4 build) and
`oneshot-review.md` (the backend review). The two S4 prompts are the turn's
text, after the work session's own system prompt; they forbid pushing,
opening a pull request and asking the person, which that prompt allows. English instructions, with a section of Korean style rules and the
requirement that person-facing strings are written in Korean directly.

## Completion

- New tests in `tool/test_oneshot.py`: S2 refusing to end with an undecided
  item or an uncovered original item; each S3 check refusing; the sheet's
  order and length budget; each translationese pattern counted and named on
  fixtures, and clean Korean passing; a submission with any item undecided,
  folded or not, refused by the server; dangling, missing and cyclic
  `depends_on` refused; an edited scenario, an edited endpoint response (a
  field renamed) and an edited assumption each regenerating the tests and
  flows that depend on them and resetting their approvals; a `tests` turn
  whose planned tests fail reaching `build` without being counted as a gate
  failure or an incomplete spec; the tests-first checks (a malformed runner
  block, a missing listed file and an unlisted file naming a planned test
  refused, passing or skipped planned test reported, each parameter case
  pinned with its file when the report names one, nothing staged outside the
  turn's files committed, a file changed during the run refused, a stop
  during the check sending no build turn); a late end of an earlier turn
  leaving the newer turn's in-flight entry alone, a turn `work.begin`
  refused leaving nothing in flight, and a resume refused while a turn is in
  flight, and a stop after the check sending no next turn; a case pinned by
  its class through an inherited class and a parameter id holding `::`; a
  changed `config` file refused in the build, and an unlisted configuration
  that skips or deselects a pinned case caught at green; a same-named
  passing test in another file not standing in for a failing contract test,
  and a case from another file or reported twice not standing in for a
  pinned one; a version 1 run past its tests turn refused on resume and on
  the R2 submission; a contract test created after the
  base commit then weakened
  (an expected value changed, a skip mark, a deleted test) refused against
  `tests_head`, and a deleted or unparsable pinned file refused; a
  module-level skip appended to an otherwise unchanged pinned file refused;
  a planned test skipped, xfailed or not collected counted as failing while
  the gate itself is green; review
  refusal looping to the round cap then stopping, and its resume sending
  the findings to the build; a verdict on an older HEAD ignored; the
  review turn, run with the real Codex read profile, receiving the design
  and requirements in its prompt and the diff through `pr_diff`, and
  returning a verdict on the current HEAD; a full S4 run that ends in `split` with no push, no
  pull request and no Review Loop.
- The repository's gate, `tool/lint.py --check` and `tool/debt.py check`.
- One real run from step 2's throwaway repository through `split`, with the
  R1 sheet's screenshot and the review verdict in the pull request.

## Decided with the owner

Nothing yet for this step.
