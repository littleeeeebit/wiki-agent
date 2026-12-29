# Architecture — what runs, who owns what, and where to read

For whoever maintains this program. Local setup and the checks are in
[development](development.md); this page says how the parts fit and which
document is the authority for each question.

Windows release builds put immutable application resources and an isolated
Python runtime in the Tauri installer. `common.paths` separates those resources
from per-user records under `%LOCALAPPDATA%\wiki-agent-data`; source development keeps
its existing layout. `main.onboarding` owns local preparation and cancellable
installer/login process trees. Source import makes a verified backup before
conversion and resumes interrupted writes before workflow recovery. Tauri owns
signed update downloads and coordinates shutdown before replacement. See the
[Windows release procedure](windows-release.md) for build inputs and acceptance.

Settings and Updates are singleton native windows on that same server, routed
before task screens mount. Preparation shares account and tool controls with
Settings; Claude, Codex and GitHub remain separate CLI-owned accounts. Local
machine settings use a closed route list without a project ticket; repository
writes still name their project. A first install with no repository opens the
project connection screen. Update metadata retains versioned release notes even
when no newer payload exists.

## Documentation map

One repository, three maintenance audiences, one authority per question.
Shared rules are written once, in the hub, and never copied into an area.

| Audience | Authority | Content |
| --- | --- | --- |
| Product maintainer | This page, [development](development.md) | Pipelines, process and state ownership, local development and the final gate |
| Connected-repository operator | [hooks setup](hooks-setup.md), [chat setup](chat-setup.md) | Installation, real host event checks, adapter lifecycle, troubleshooting |
| Jev maintainer | [Jev maintenance](jev-maintenance.md) | Decision coverage, graph types, data revisions, diagnostics, calibration and rollback |
| Shared behaviour | `operator/`, `craft/` ([index](../index.md)) | Rules that apply across projects, no project-specific values |
| Target knowledge | The target's own `.wiki/` and `docs/` | Its architecture, decisions, memories and adopted research |

Plans under `docs/plans/` record why and how something was built; the pages
above say how it is now. A finished series moves to `docs/plans/done/` and is
kept as history, not rewritten.

## Pipelines

The packages under `tool/` are pipelines whose imports `tool/lint.py` checks
(`PIPELINES`); `tool/common/` is below all of them.

| Package | Owns |
| --- | --- |
| `tool/common/` | Settings reader, budgets, process options; imports no pipeline |
| `tool/wiki/` | Hub pages, their front matter and matching |
| `tool/workspace/` | Task branches, explicit linked checkouts and host session records |
| `tool/translate/` | English normalization and the Korean overlay |
| `tool/search/` | Sources, chunks, the evidence store, the knowledge graph and retrieval |
| `tool/decision/` | Jev transport, typed decisions, policy and claims; no retrieval or execution |
| `tool/agent/` | Generative models and host sessions |
| `tool/main/` | The program: composes the others into the query, work, specification, planning and loop workflows |
| `web/src/` | The screen; `web/src-tauri/` is the desktop window around it |
| `android/` | Tauri Android companion: QR pairing, saved HTTPS origin and hardened managed WebView; execution stays on the PC |

The hooks (`tool/inject.py`, `tool/hook.py` and the other `PreToolUse` checks)
are separate from the program. They match the hub's rules against the
utterance without the search daemon or Jev, so a rule reaches the host
whatever retrieval or its audience scope does.

[Self-improvement](self-improvement.md) has two separately owned scopes: the
hub's harness and each connected repository's code and workflows. The explicit
`tool/improve.py` runner compares candidate patches under a frozen evaluator,
records their performance and cost, and prepares a local review branch after
held-out validation. Operating records are namespaced by scope and canonical
Git identity; project results never become shared rules automatically. Normal
Stop hooks and conversations do not start experiments.

For the hub's [model overlay campaigns](self-improvement.md#model-overlay-optimization),
`tool/improvement.py` owns the lock, allowances, frozen treatments, cohort
reveal and terminal state. Its owner-scoped `raw/improvement/` checkpoints
refer to separate private directories under `eval/model-overlays/results/`.
The closed `opt-01` optimizer used `tool/improvement_host.py` for proposal
and criticism. The closed `validation-01` contract used only paired evaluation.
The [opt-02 host fault](eval/model-overlay-ab-comparison.md#opt-02-results)
closed its independent optimization and confirmation without a source update.
Keep all earlier campaigns and their receipts closed.

For [opt-03](eval/model-overlay-ab-comparison.md#opt-03-preregistration),
`tool/improve.py optimize` computed the exact spending preview offline.
The owner approved the design and then the preview digest separately.
The [single run closed](eval/model-overlay-ab-comparison.md#opt-03-results)
during Sol development, before selection or reveal. The controller reserves
development and confirmation for both models before inference. For each
model it measures the seed and each approved edit on eight exposed cases
over two single-candidate rounds. It limits feedback to fresh model-private
measurements and closed decision categories. `tool/improvement_host.py`
runs isolated native roles and observes timer ordering, terminal kind,
explicit quota and usage availability at the native turn boundary.
These fields stay in private opt-03 role results and policy ledgers.
Shared telemetry stays unchanged. The controller verifies and freezes both
selected commits, texts and hashes before a single reveal and one paired
confirmation per model on eight unseen tasks.
`tool/eval/model_overlay_ab.py` owns historical replay, policy turns, grading
and paired statistics. The historical opt-01 decision did not authorize
rollout. All ten profiles stay enabled by owner choice. The
[shipping matrix](eval/model-overlay-ab-comparison.md#production-profiles)
pins each starting prompt's source and bytes. Replacing the Sol and Terra
files required independent improvement by both models in opt-03. The
controller could only propose the exact selections. It made no proposal
and left the catalog unchanged.

Revision 11 authorizes offline implementation of the owner's
[opt-04 design](eval/model-overlay-successor-proposal.md). The same
`OverlayCampaign` controller computes a preview without a reservation.
Separate approval of its digest is required before creating
`raw/improvement/hub/<repository-key>/opt-04/state.json` and reserving
the four model and stage allocations. The host and evaluator keep event
ordering, terminal, quota and usage observations private to opt-04 under
`eval/model-overlays/results/opt-04/`. Shared telemetry stays unchanged.
After two rounds per model on eight exposed cases, both selections must
freeze before a single reveal. Only complete independent improvement by
both models on eight confirmation cases permits a joint source proposal.
All ten profiles remain enabled regardless of the outcome.
The [owner-approved run](eval/model-overlay-ab-comparison.md#opt-04-results)
ended with two regressions. Its checkpoint is closed with no handoff.

### Evaluation inputs

`tool/eval-inputs.toml` records the 79 original paths, consumers, lengths,
SHA-256 digests and blob IDs at commit
`9bbe22dda897a1839ff76b1e1d561f3f3b9be4f3`. The repository retains that
commit under `refs/tags/eval-inputs-model-overlay-opt-01-v1`.
`tool/eval_inputs.py` verifies local Git objects and preflights every
destination in a requested group before atomically publishing missing
files. It refuses conflicting bytes. The [checkout procedure](development.md#preparing-evaluation-inputs)
explains how to acquire the snapshot separately.

Source startup restores six fitted Jev policy files and the unfitted shadow
router policy before importing the application. Pytest prepares all inputs
after isolating the environment and before collection. The
[installer](windows-release.md#build-inputs) reads the six fitted policies
directly from the pinned blobs. Installed startup reads immutable resources
without invoking Git. Five builders in `tool/eval/` reconstruct separate
ignored manifests and configurations. `model_overlay_inputs.py` owns
opt-01. `model_overlay_validation.py` reads the validation-01 prompts
from their published local Git blobs at
`36d082a793484e4f1d7c7d4d3e9dfc29ba75ff53`. `model_overlay_opt02.py`
pins those starting bytes and its own exclusions, examples, probe pairs,
restricted witness patches and schedule. `model_overlay_opt03.py` verifies
the same published starting bytes, both exposed development blocks and
its own ranked selection, exclusion inventory, probes and witnesses.
After those four reconstructions, `model_overlay_opt04.py` verifies their
hashes, the published seeds, 191 exclusions and the approved ranked prefix.
It builds independent ignored inputs in `eval/model-overlays/opt-04/`.
The evaluator checks both probes on each parent, merge and restricted
witness before issuing a private receipt. These recipes stay outside
policy and role sessions. Only the trusted controller can access the restoration
checkout and confirmation fixtures during preparation.

### Session and workflow ownership

Native hooks own SessionStart context, UserPromptSubmit injection, PreToolUse
checks and Stop reconciliation. `host_boundary.py` redirects accidental legacy
desktop commands to the application's workflow. Reinstall removes the old
desktop hook bridge and this hub's retired keepalive commands while preserving
unrelated hooks. The search daemon has no terminal transport or idle model turns.
Managed sessions strip inherited desktop transport variables. Claude's automatic
skill loading is disabled; Codex disables inherited skills whose instructions
reference the retired desktop host using process-local `skills.config` overrides.
The selected CLI login and unrelated Codex skills stay in their current home.

A spec names its single `task`, the documents that govern it in order
(`precedence`, with line ranges where one file holds designs from different
stages) and its stop conditions (`escalate`); `main.handoff` puts them above
every rule the write session reads, with each file's length. The spec records
the model that wrote it as its `author`: the next-task conversation's model, a
refactoring survey's model, or a oneshot's spec model. An implementer that meets
a stop condition ends with an `escalation` block instead of redesigning, and
the server asks the author in a read-only turn for `guidance` or a
`spec-update`; work that has to land first becomes earlier done items of the
same task in its own branch, never a separate prerequisite card. No count of
such answers stops the task. The card waits for the person only when no author
is on record, the author's round trip fails or its answer cannot be applied, a
prerequisite review is running, or the answer would change a oneshot's
approved design. The implementer's own
`spec-update` never moves the goal or these fields.

PR publication, including planner handoff, stops before review. The person
explicitly starts Review Loop once per PR; only that authorized loop resumes
automatically after interruption. A task PR published manually may precede
`done-report`. The review-loop button
matches that PR by exact task branch, verifies repository and checkout ownership,
and attaches it to the existing specification through server-owned metadata.
Requirements, revision, history and task identity survive. Busy or wrong-branch
checkouts are refused before metadata changes; review still checks the real PR
head and runs the repository gate.

A local task may declare `prerequisite_review` when an independent reading must
precede the remaining implementation. Its committed instruction, explicit inputs
and JSON result path define that reading; they do not replace any completion item.
Evidence kept out of Git on purpose is declared by path and SHA-256: the reviewer's
`repo_read` opens exactly those Git-ignored files while their bytes match, and the
pinned hashes join the input signature.
The person's one Review Loop request runs the prerequisite before final acceptance
evidence collection. The read-only cell returns its verdict in the conversation;
the server records its actual identity and committed-input hashes. A pass returns
the exact verdict to implementation, which commits it and finishes the full spec.
Normal acceptance review and owned final verification still follow. A failure,
stale input or incomplete continuation stops without merge approval. Details and
regression evidence are in [prerequisite review handoff](research/prerequisite-review-handoff.md).

Observed causes, regression scope and real host-event evidence are recorded in
[native host boundary and PR recovery](research/native-host-boundary.md).

## Three instruction layers

The layers describe prompt composition. The five enforcement mechanisms in
[ENFORCEMENT.md](../ENFORCEMENT.md) still govern how rules take effect.

1. The workflow owns the task, permissions and response schema. Shared
   instructions live in `ChatSession.system` and stay independent of the model.
2. The active model selects one short behavioral overlay. The first matching
   pattern in `agent.model_profiles` names a file in `tool/prompts/models/`.
   All ten registered profiles are active. Unknown models get empty text.
   Exact Helium, Sol, Terra and Luna entries precede family patterns.
   `resolve()` normalizes the production model and `candidate()` identifies
   its registered profile. The isolated evaluator supplies an immutable
   profile ID and frozen text, or an empty control. This choice lasts
   one tool-free session, bypasses retries and clears on close or model
   change. At process or thread start and resume,
   `resolved_instructions()` combines the shared text, overlay and current
   question protocol for the provider's system or developer channel. Direct
   Gemini ear and eye requests carry the overlay in `systemInstruction`.
3. The user turn carries changing inputs, evidence and compatible wiki rules.
   Managed hooks receive `WIKI_AGENT_MODEL` and leave Layer 2 to the session.
   [Standalone hooks](hooks-setup.md) supply it once at SessionStart.

Changing the provider or overlay ID closes the process, drops the native
session and resume IDs and schedules a fresh architecture header. This also
applies to automatic fallback and recovery. The server supplies task context
and strips marked profile blocks before clipping history for a handoff.
An effort change within the same provider and profile can resume the thread.

## Reasoning tiers and leaf turns

`tool/main/subagent_tiers.py` separates T0 deterministic code and checks,
T1 narrow work at reduced effort or on a fast model, and T2 coordination
and deeper analysis. Each main role has its own closed set of assignments.

| Main role | T1 | T2 |
| --- | --- | --- |
| Spec | `scout`, `intake_extract` | `deep_researcher` |
| Build | `mechanical_finisher` | `fresh_debugger` |
| Review | `facet_screener` | `domain_auditor` |
| UI | `fast` | `main` |
| Refactor | `local` (L0, L1) | `structural` (L2, L3) |

Code alone starts a leaf. The work queue gives a separate test cleanup
request and each PR summary request to the build finisher. A second
consecutive failure of the same gate command or registered check, with
the same failing test IDs when available, starts one debugger. It receives
the spec and a bounded failure diagnostic in a
fresh conversation on the same checkout. A different failure or a pass
breaks the streak. A third identical failure stays with the coordinator.
The ordinary gate, approval and publication checks still apply.

The coordinator retains its session and model selection. Each leaf opens
its own `ChatSession` with the normal model overlay, shares cancellation
with its owner and closes at the end of one turn, including on error.
The budget permits one turn of at most 600 seconds or the caller's shorter
deadline. A leaf cannot start another leaf. Refactor proposals use the
worker model with effort selected by level. If no lower effort is available,
the configured effort stands. `ui_roles.tier_for` describes the resolved
slot, including the existing fallback to main when fast is unset.

The server reserves a build leaf's session ID before announcing its turn. The
change feed, the running turn in the work log and all events through the
gate use that ID. Approval replies go only to the active child. The
work log keeps the coordinator's ID for its session rules.

Codex leaves disable native delegation even with write access. If Codex
reports delegation as permanently enabled, a leaf can start only when
the isolated command supports a separate switch to prevent delegation.

Spec and review assignments describe available choices only. The
[shadow router](jev-maintenance.md#subagent-shadow-observations) records
predictions separately from execution. It never changes a session's
tools, the model picker, UI actions or guards.

`ChatSession.say` counts tool starts within a turn. A repeated verification
command counts as redundant until an observed edit resets the comparison.
This estimate uses the host's displayed command, which can be truncated.
The work queue adds rejected completion claims and the number of changed
paths outside the declared refactor scope after the gate runs. Unconstrained
writes have unknown churn. An absent or invalid completion flag stays
unknown at the telemetry boundary. The grounding inventory never limits edits.

`main.tracing.turn_fields` keeps only known profile IDs, catalog leaf names
and their tiers, counts, a ratio and a flag. The coordinator is T2 and has
no leaf name. Task usage is recorded once at exit, including failures with
unknown usage. Replaying a prior answer incurs no new call. The
[paired comparison](eval/model-overlay-ab-comparison.md) uses a separate
local ledger and scores completion claims with frozen tests.

## Processes and state

| Process | Started by | State it owns |
| --- | --- | --- |
| The app server (`tool/main`) | `tool/app.cmd` or the Tauri window | Chat records in `raw/chat/`, runs, revisable specifications, task branches and legacy worktrees |
| The search daemon (`tool/search/daemon.py`) | The first search that needs it; replaced when its code hash differs | The evidence store and vectors in the user cache, per hub and project |
| Host sessions (Claude, Codex) | The app's work and review cells | Their own transcripts; the program reads their events |
| Mobile tunnel (`cloudflared`) | Explicitly enabled in desktop Settings | Temporary HTTPS hostname; paired browser requests reach the same app server |
| Hooks | The host, per event | The target's `.wiki/trajectory.jsonl` and hook diagnostics |

One app server owns a hub's persisted workflows. Startup holds an OS lock on
`raw/server.lock` before recovering interrupted tasks; a second server cannot
mark the first server's live review as stopped. Startup resumes active loops
and previous restart stops after recovery; explicit user stops and blockers
remain stopped. The poller reattaches active states without a driver; while a
clicked merge holds the landing lock through its `.omm` analysis, it skips that
minute's merge and cleanup work instead of waiting, so reattachment continues. Shutdown
gates new driver creation, stops watchers and review drivers, and drains work
callbacks and planning handoffs before releasing ownership. Accepted late
review handoffs stay queued for the next owner's startup recovery.
Review correction stays in its current round until the work session returns a
complete finding report. A report without an id must uniquely identify one
finding, including when distinct findings share a file and line. Claimed fixes
need a new commit, and round checks and publication precede the next review.
Evidence and regression scope are in
[task lifecycle recovery](research/task-lifecycle-recovery.md).

The Suite tab reads scoped work, planning, review and conversation records and
their live runs through `GET /api/suite`. It shows active cells and the latest
100 historical executions, including failures and unanswered approvals. It
does not dispatch work; server-owned completion callbacks advance tasks even
when transcript or feed publication fails.

The 리팩터링 focus drives `tool/main/refactor.py` through the routes in
`tool/main/refactor_api.py` (`docs/plans/refactor/7-purpose-modes.md`). A
survey (`tool/main/refactor_survey.py`) reads a detached linked worktree of
the base commit with read-only turns. It records the gate there, a pipeline
map, each pipeline's report and the specs, then writes those specs as
ordinary unstarted cards. Survey records live in `raw/refactor/runs/`; a
restart stops a running one instead of replaying it. Starting a card is the
ordinary `specs.start`, held to its mode by `tool/main/refactor_run.py`.
`preserve` freezes characterization tests first. Every mode keeps its test
contract, and the final command is compared with the survey's baseline before
the pull request opens. On the hub, a card runs in a linked worktree of its
own, so the server's checkout never switches. A merged hub change takes effect
after an app restart. Runs of the earlier cleanup/restructure/full workflow
are read only; a restart sets their unstarted cards aside.
Plans
and status are in
[the refactor plan](plans/refactor/0-overview.md).

A survey card's test contract (`refactor_run.contract`) keeps every existing
test file's Python syntax tree or decoded JSON values identical (`equivalent`)
or only adds lines. Exceptions are the removals and contract updates the spec
declares. Deleting a file needs the file declared, not only its tests; when a
survey named only the tests, the person reads the deleted file and declares it
on the card (`[테스트 파일 삭제 승인]`, `refactor_run.approve_removal`). An edit
to a test or test double the contract does not list is declared the same way:
the person reads the diff and declares the changed definitions by name
(`[테스트 계약 변경 승인]`, `refactor_run.approve_amendment`), so any other edit
in that file is still refused. A `spec-update` cannot reach the contract, and
`specs.revise` refuses any key it does not apply. A survey spec that lists an
existing test file in `files` must declare it in `tests.contract` or
`tests.remove`, or name it in `tests.add`. Either way the card
then goes on by itself (`specs.resumed`), while the checkout still belongs to
that card. The done report `_check` kept is checked again with no model turn
while the head and spec revision it was stamped with still stand, and its turn's
record shows it neither cancelled nor failed; otherwise the worker is asked for
one once. A stop taken after that record is written only keeps the turn from
going on by itself; the approval is the person's later word, so the recorded
answer still counts. Research is in
[verified test cleanup](research/refactoring-test-cleanup.md). Suite resolves
shared checkouts by their current branch owner, so a merged task cannot label
another task's live run.

Claude background execution stays within the work turn until task lifecycle
events settle and the provider's follow-up result arrives. `_drain` forwards
task start/progress/update/notification, elapsed tool progress and bounded raw
tool output to the same Agent stream and history. A foreground result is
intermediate while any task still owes a follow-up, even if execution already
ended. Result `origin` distinguishes human and task-notification responses;
empty batched results do not close the turn. `task_updated.patch.status` can
settle execution even without `task_notification`. Child text never replaces the parent
answer. Raw tool output remains outside automatic translation.
Older unattributed results use replayed human/synthetic boundaries and count
each task's follow-up independently. Only a task that ran to its end owes one;
a stopped or killed task does not. A completion the turn itself read before its
answer is consumed in the turn (the transcript's queue `remove`) and owes
nothing: with no task left running, 30 seconds after the answer with only idle
traffic (`rate_limit_event`, `keep_alive`) ends the turn with that answer. Any
other frame may start the follow-up — 2.1.296 sends `status: requesting` first —
and a zero-turn placeholder promises a batch's combined answer; both return to
the ordinary wait. A turn ended this way retires its provider process, as a
closing answer does, so a late frame never answers the next prompt; that
prompt resumes the conversation. Before, the turn stayed open, held its
worktree and stalled the review loop until a person stopped it.
While a background task is alive after the
answer, no turn clock applies: its end, or the process's, ends the wait. An
answer that closes the work — a `done-report`, a fix round's `disposition`, and
in a oneshot turn only, its stage's own block (`oneshot-runner`, `pr-summary`) —
ends the turn even with tasks still running, so the review can start; those
tasks are left over and go down with the process. On Windows each provider
process starts suspended inside a job, so whatever ends the process — a stop,
a close, a reconnect after it died — also ends its background shells, which
otherwise outlive it. A turn that took a steer waits for its tasks instead. A failed result closes its provider session
before another prompt can reuse the channel, so late frames cannot answer a new
request. The [lifecycle and publication research](research/background-lifecycle-architecture-refresh.md)
records the review reproductions and protocol evidence.
Codex command output deltas and MCP progress notifications also reach the
same stream; command output retains its raw-display marker in history.

Indexes are derived data: a changed source makes a new store generation, and
one answer reads one generation. Documents and memories stay authoritative.

The [mobile companion](mobile.md) keeps execution on the desktop. Its paired
browser or Android APK uses the same HTTP routes through a WebSocket bridge;
project and approval guards remain at those routes. The APK adds no execution
API or JavaScript bridge: it validates and opens the one-use HTTPS pairing link.
The Python listener stays on localhost, and only the desktop can create pairing
links or revoke devices.

The shared change feed also invalidates conversations and work records/state.
Both PC HTTP and paired WebSocket clients subscribe, refresh their scoped
records and follow live runs started by the other client. Feed reconnect uses
the last accepted sequence and a fresh snapshot; it never resubmits writes.
The native APK needs no execution or synchronization bridge for this behavior.

## The four graphs

The App structure tab is a separate source architecture view, backed by
local oh-my-mermaid documents in the selected repository's `.omm/`.
The server's `main/architecture.py` reads documents without generating them.
Explicit creation and `tool/omm_scan.py` use a native model CLI with read-only
source tools to trace callers, routes, state and persistence, then validate
and write architecture fields through `omm`. Diagrams have meaningful labeled
connections and described child elements. Existing maintainer context and
constraints survive generation. Frontend builds never generate architecture.
Clicking Merge runs `main/maintenance.py` on the PR checkout before merge:
wiki lint repairs, document indexes and existing `.omm` updates are committed
and pushed together. A changed head receives review and its final gate before
that clicked request continues. The request is bound to the prepared head,
PR, base and specification revision. A later repair cannot inherit it.
Generation never runs on the base after merge. The frontend polls the saved
documents every five seconds. A repository without `.omm`
offers explicit creation bound to the selected project request guard.

The [merge and translation investigation](research/merge-authorization-maintenance.md)
records the runtime evidence, defects and regression coverage.

Four different things are called a graph here. They do not stand in for each
other.

| Graph | Built by | Nodes and edges | Used for |
| --- | --- | --- | --- |
| Policy graph | `tool/graph.py`, into the root `graph.json` | Hub rules, their enforcement layer, rules injected together | The wiki map; co-injection edges feed retrieval |
| Repository document map | `tool/repo_graph.py`, into a target's `.wiki/graph.json` | A repository's documents and the paths they point at | The repository map and orphan checks |
| Evidence knowledge graph | `tool/search/knowledge_graph.py`, in the evidence store | Chunks, sources, entities, decisions; links, mentions, supersession | Retrieval's bounded graph lane; checked by `tool/relations.py check` |
| Workflow transition graph | Code: `Flow` in `tool/main/knowledge.py`, the loop in `tool/main/loop.py` | States of a question run or a review loop, and the allowed moves | Which function runs next; Jev chooses among moves code offers |

The knowledge graph finds evidence; the transition graph decides what runs.
A relationship in the knowledge graph is not proof that its content is true.

## Retrieval scope

A request carries its repository (`repo_id`), a source allowlist and optional
filters. Repository identity and `visibility` are access: a chunk from another
repository is never loaded, and a link into one is refused on the walk.

`filters.audiences` is relevance, not access. Given one or more of `product`,
`hooks`, `jev`, retrieval leaves out hub documents written for another
audience. The map is `HUB_AUDIENCES` in `tool/search/sources.py`, derived from
the path when the index loads, so no chunk id or indexed text changes:

- `operator/` and `craft/` answer every audience.
- Jev maintenance, its plans and its research answer `jev` and `product`.
- Hook and chat setup answer `hooks`.
- Other `docs/` and `.wiki/` pages answer `product`.
- Anything else, and every target repository's document, is unclassified:
  it stays eligible, and the result counts it (`audiences.unclassified`).

The filter applies before ranking and to every node the graph walk reaches.
A request without it searches as before; the screen's scope selector sends
none for "모든 문서". Hub maintenance pages are not ingested into other
projects: a connected repository sees the hub's shared rules only.

## Final gate

A repair round runs mapped checks and never expands silently into the whole
suite. One final owner runs the complete gate on the commit review allowed;
merge is bound to that head. `tool/verify.py` chooses hosted CI for a public
repository with an active configured workflow, otherwise one bounded local
run. Private repositories do not dispatch CI. Once work starts, an unavailable
CI cannot trigger duplicate local tests. Results and incomplete attempts live
under the repository's common Git directory; a host lock serializes local
final runs across projects. The flow
and its commands are in [development](development.md) and the
[reliability plan](plans/reliability/2-tests.md).

While a round or final gate runs, its task row shows how long it has left
(`specs.gating`, `main/gate_eta.py`). Each passing gate's run time is kept per
repository and command in `raw/gate-times.jsonl`. The last ten runs are taken
as log-normal, and conditioned on the time already run. For a single-command
gate, pytest's `[ 80%]` line, read from the live output, gives a second
estimate `t / p`; a chain of commands keeps its history alone. The two are
combined by precision in log space, so the progress line counts for more as it
nears its end.

The hub runs `tool/debt.py check` each round and during final verification.
Version 2 protects Python function complexity and nesting, cyclic dependencies,
deferred imports and fixture budgets. Line counts and duplication guide surveys.
Merge preparation tightens the baseline. The
[refactor plan](plans/refactor/0-overview.md) records the rules and the
refactoring workflow built on them.

For Claude Code Cloud implementations, `tool/main/verification.py` adds
repository-specific local execution evidence before the independent review.
Failures return to cloud instead of opening a local implementation turn.
Configuration, receipts and the GitHub required status are described in
[local verification](local-verification.md). The local implementation path
keeps its existing review and final gate.

The [review criteria and evidence investigation](research/review-routing-and-evidence.md)
distinguishes these existing paths and records a synthetic Jev selection
evaluation. `tool/main/review_contract.py` now composes the existing profile,
explicit task facets and registered flows before each round. Refactoring reruns
its frozen preservation check; changed obligations or receipts invalidate
approval. Jev records optional additions in shadow mode only. Local and external
runtime requirements remain independent-review obligations, even with named flows
or configured catalogs. Current implementation reports and cited artifacts reach the reviewer
as claims to assess, with machine observations distinguished from owner reports.
Only Cloud retains registered execution and receipt gates, including native-host
collection. Neither path
grants ordinary reviewers execution tools or bypasses the final gate.

The [four-stage review-routing plan](plans/review-routing/0-overview.md)
separates the completed deterministic baseline from contextual shadow advice,
per-item selection grounds, and the still-required local/native collectors.
