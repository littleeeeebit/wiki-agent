# Self-improvement — two owners, measured candidate selection

Self-improvement has two independent scopes. The same deterministic runner
serves both; their evidence, budgets, hypotheses and adoption state never mix.

| Scope | Owner | What can improve | Adoption |
| --- | --- | --- | --- |
| `hub` | This Git repository | wiki-agent's harness, shared workflows and rules | A hub change enters the existing review and final gate; deployment remains explicit |
| `project` | One connected Git repository | Its code, harness, documentation and local workflows | A branch in that repository enters its existing review and gate |

A project result is not a shared rule. Promoting a lesson to the hub requires
a separate hub proposal, evidence of general applicability, and the admission
thresholds in [Schema](../SCHEMA.md). Project-private sources and slot values
are never automatically copied into `operator/`, `craft/`, or another project.

## What runs

`tool/improvement.py` owns a bounded experiment. `tool/improve.py` exposes it
as an explicit CLI; `GET /api/improvements` lists only the selected project's
status. Ordinary conversations, retrospectives and Stop hooks start no
experiment and spend no additional model calls.

1. Freeze the experiment contract, policy model, role commands, evaluator
   dependencies, task snapshots, domain guards and total allowance.
2. Evaluate the baseline in a detached checkout.
3. Propose independent candidate patches from the incumbent. Supply earlier
   hypotheses, measured results and owner-selected context to the proposer.
4. Check edit ownership, protected paths and declared leakage patterns. Run
   the independent critic before evaluating accepted patches.
5. Measure every expected evolve trial. Select the highest-scoring admissible
   candidate, retaining the incumbent if no candidate qualifies.
6. Repeat within the recorded round and time/call/token limits.
7. Reveal the separate held-out tasks once, compare the original baseline and
   selected incumbent, and prepare a local adoption branch only if guards and
   the held-out score floor pass. Review and the repository gate still follow.

Changes use UTF-8 without BOM. Candidate source edits must be tracked text
files; ignored local wiki pages may supply frozen context but are not silently
force-added to a publishable branch. A candidate may not edit its evaluator,
task snapshots, supervisor, or `.wiki/adapter.toml` gate contract.

The [RRSI method](https://github.com/google-research/rrsi) supplies the search
principles: annealed independent-edit budgets, history-aware proposals,
exploration of untried components during stalls, leakage screening,
noise-aware selection, cost constraints and removal experiments. This runner
uses the same score-floor and cost/novelty selection structure. Bounded experiments
reject unknown costs. Refactoring records a lower bound when usage is missing.

Each edit in a bundled candidate shares that candidate's measured result.
It does not establish the causal contribution of each edit. Prune directives
ask for a measured removal experiment; they do not delete machinery themselves.
Critic judgments and component declarations still require review.

## Configure an experiment

The owner supplies a JSON file with schema `wiki-improvement/1`. These fields
are required for bounded experiments.

| Field | Contract |
| --- | --- |
| `model` | Fixed policy model and version passed to every evaluation |
| `rounds`, `candidates`, `trials` | Positive counts; trials are repetitions per task |
| `edits_min`, `edits_max` | Positive independent-edit bounds, minimum no greater than maximum |
| `stall_window`, `prune_window` | Positive windows for exploration and removal suggestions |
| `delta` | Measured or explicitly selected noise band, finite and nonnegative |
| `beta0`, `beta1` | Relative token-cost allowance for gains exceeding `delta` |
| `w_score`, `w_cost`, `w_novelty` | Finite nonnegative weights within the noise band |
| `limits` | Positive finite `seconds`, and positive integer `calls` and `tokens`, shared across the whole experiment |
| `caps` | `propose`, `critic`, `evaluate`: each maps to nonnegative integer `{calls, tokens}` ceilings enforced by its trusted adapter, with the CLI exception below; each bound must fit the total allowance |
| `tasks` | Disjoint nonempty `evolve` and `held_out` task-ID lists |
| `components` | Component names mapped to editable relative paths or directory prefixes ending in `/` |
| `guards` | Mandatory boolean guard names; missing or false guards fail |
| `commands` | `propose`, `critic`, `evaluate`: argument arrays, executed without a shell |
| `controller_files` | All evaluator/adapter dependencies, frozen fixtures and grading inputs |

Optional `protected` contains additional path prefixes. `leakage_patterns`
contains owner-selected regular expressions screened against candidate patches.
`context_files` names repository-relative sources, including ignored local wiki
pages, to snapshot for proposals; their combined text is bounded to 60,000
characters. Paths escaping the selected repository are refused.

Command executables, existing file arguments, the manifest and declared
dependencies are hashed. Relative command files and `controller_files` resolve
beside the manifest. Include transitive dependencies and immutable grading
inputs explicitly. The inherited environment is fingerprinted without recording
its values or secrets. Changing it or a pinned input requires a new experiment.
The evaluator must grade against these frozen inputs, not candidate-authored
expected answers.

The existing Jev comparison runner remains available. Its report intentionally
requires identical code/behavior manifests within one comparison. A domain
adapter for these experiments must evaluate each candidate separately and export
comparable per-task trial records under the shared frozen conditions; it must
not bypass the existing report's compatibility checks.

## Native CLI experiments

Choose `"profile": "cli"` for a subscription experiment. Use the installed,
signed-in Claude, Codex or Agy CLI and the same model IDs as the app. No SDK
key is required. Run both roles through `tool/improvement_host.py --profile cli`
with a model and effort for each. The proposer receives the tracked component
text, selected context, evolve history and directives. The independent critic
gets the patch, declared edits and evolve IDs. Each turn opens and closes a
fresh `ChatSession(isolated=True)` with no tools in an empty temporary directory.
There is no resume, ambient hook or shared session. A host launched without
a profile refuses before inference.

List `propose` and `critic` in `soft_caps`. Include `evaluate` for native
replay. Each named role needs positive finite call and token caps. One call
means one host turn. Its token charge is the sum of the terminal event's
nonnegative integer `in` and `out` counts. Missing counts stop the experiment,
even when the model claims zero usage. The controller admits an operation
only when its whole cap fits the remaining allowance. A turn already in
flight can exceed that cap. The controller charges actual usage and records
the crossing in `overruns`. Replay checks the evaluation allowance between
trials. If it cannot finish all repetitions, it stops with the known usage.
Crossing the experiment total stops the run before another turn, candidate
or adoption. The time limit still applies while a command runs. Use this
profile only if a single turn's possible overrun is acceptable.

The generated `refactor` profile follows the [owner's refactoring
decision](plans/refactor/0-overview.md). It has `limits: null` and no time,
call or token ceiling. Missing counts set `spent.unknown` and the recorded
tokens are a lower bound. Cancellation stops the active process tree.
Resuming archives the cancellation and preserves completed rounds and usage.
A preserve card first commits passing characterization tests. Two candidates
compete inside the listed files, or three when the card declares new files.
Frozen tests and the debt ratchet judge them. After one unsuccessful retry,
the task stops with reasons to split the step. A winner that passes the
gate fast-forwards the task branch for verification and review.

## Model overlay optimization

The owner selected [all ten profiles](eval/model-overlay-ab-comparison.md#production-profiles)
for ordinary sessions. Production uses the matching registered text even
when a measurement is unfavorable, incomplete or absent. Only the isolated
comparator explicitly supplies an empty treatment for a registered model.
The controller never edits production prompts. Revision 9 permitted a source
update only for the two confirmed opt-03 selections together.

### Closed opt-04 optimization and confirmation

The owner approved the [opt-04 design](eval/model-overlay-successor-proposal.md)
prepared under revision 10. Revision 11 authorizes offline implementation,
reference checks, isolated tests and the [spending preview](eval/model-overlay-ab-comparison.md#opt-04-preregistration).
Preview creates no checkpoint. Only separate approval of its exact digest
allows the controller to reserve both stages for both models and start
one serial run. Changed inputs before the start require a new preview and
approval. All earlier campaigns stay closed.

Develop Sol at high effort, then Terra at medium effort. Measure each seed
and consume two single-proposal rounds on eight exposed tasks. Keep fresh
feedback private to that model and charge fresh controls for every measured
candidate. Verify both selections and freeze their source commits, texts
and byte hashes before revealing the eight independent confirmation tasks.
Confirm each model once in the same order with three paired replicates.
The controller stops the cohort on infrastructure failure or unknown usage.
No retries, allowance transfers, replacement tasks or further development
are permitted. D20 remains unmet until both models independently satisfy
D19 in complete real confirmation and their production texts jointly match
the frozen selections. The other eight profiles gain no improvement claim.

The owner approved the exact preview. The [single run closed](eval/model-overlay-ab-comparison.md#opt-04-results)
with 24 confirmation pairs per model. Sol's pass³ fell and Terra lost a
paired remote-state check. Neither qualified, so the controller proposed
no update. D20 remains unmet and the approval is spent.

### Closed opt-03 optimization and confirmation

The owner authorized the [design](eval/model-overlay-opt-03-proposal.md)
and offline implementation, then separately approved the exact spending
preview. [Opt-03 closed](eval/model-overlay-ab-comparison.md#opt-03-results)
on a host fault with unknown usage during Sol's seed evaluation. Neither
model reached confirmation. The following contract governed that one run.

`tool/improve.py optimize` previews the
[preregistered plan](eval/model-overlay-ab-comparison.md#opt-03-preregistration)
without inference. Before any policy, proposer or critic call, obtain
separate owner approval of its exact digest. Approval covers one serial
campaign at the pinned commit with the specified inputs, evaluator,
hypotheses, fields, models, order and ceilings. An unstarted plan that
changes needs a new preview and approval.

Under one hub lock, `OverlayCampaign` reserves four independent allowances
before starting Sol high and then Terra medium. For each model measure
the seed, then run two rounds with one proposal and at most one fresh
critique per round. Measure every accepted replacement against fresh
controls. Each evaluation covers eight exposed development cases once.
Use the [paired selection rule](eval/model-overlay-ab-comparison.md#search-and-confirmation)
and retain every result, including losses. Invalid answers and rejections
use their round. The proposer sees only its current text, focus and fresh
model-private development history. Submission and rejection categories
distinguish failures without relaying answers or critic prose. The critic
sees the two texts and hypothesis. Keep candidate commits, ledgers and
bounded native diagnostics private under `eval/model-overlays/results/opt-03/`.
The owner checkpoint under `raw/improvement/` records the reservations,
usage, rounds, selections and reveal.

Finish development for both models, verify source commits and byte hashes,
and persist both exact texts before a single reveal. A missing selection
stops both models before reveal. Confirm Sol then Terra once each on the
same eight unseen tasks with three interleaved repetitions. Only independent
improvement by both against empty guidance permits a proposed update to
those exact files. An unchanged seed may qualify. Uncertainty, regression
or a stop leaves the existing texts in place. Any infrastructure fault,
unknown usage, interruption, changed pin or insufficient allowance ends
the cohort. Preserve evidence and return the unresolved objective to the
owner. Never retry, resume, transfer allowances or develop after reveal.

### Closed opt-02 optimization and confirmation

The [opt-02 run](eval/model-overlay-ab-comparison.md#opt-02-results)
closed on a host fault during Sol confirmation. Both production texts
remain unchanged. The contract below describes that single run.

The owner delegated the finite search design. The [opt-02 plan](eval/model-overlay-ab-comparison.md#opt-02-preregistration)
fixes three single-candidate rounds, four exposed development tasks and eight
unseen confirmation tasks. `tool/improve.py optimize` previews the exact
commit, input and evaluator hashes, hypotheses, order and budgets offline.
Only a separate owner approval of that digest permits the whole search
and its single confirmation. Changed pins invalidate approval.

Under one hub lock, `OverlayCampaign` reserves development and confirmation
separately for Sol and Terra before any inference. It measures each seed
and every critic-approved edit with fresh paired controls. The proposer
gets this model's current instructions, development history and round focus.
An independent critic sees only the current text, proposed replacement and
hypothesis. Malformed and rejected proposals consume a round. Selection uses
the [paired reward and cost rules](eval/model-overlay-ab-comparison.md#development-and-selection)
of opt-01. Private one-file candidate commits and trial evidence stay under
`eval/model-overlays/results/opt-02/`. The owner's checkpoint records the
history and references those files.

Both models finish development before the controller verifies selected
commit bytes and saves their texts and hashes. Without two eligible
selections it stops before reveal. Otherwise it records one cohort reveal
before the first confirmation call. Each model gets one result over 24
pairs. Only two independent improvements permit a proposed update naming
the exact files, commits and byte hashes. An unchanged seed can qualify.
No outcome changes profile activation. A stop, regression or uncertain
result leaves both source files in place. No restart, candidate switch,
budget transfer or further search is available.

### Closed validation-01 comparison

The hub's `validation-01` command compared the fixed Sol and Terra texts
against fresh controls. The [preregistration](eval/model-overlay-ab-comparison.md#validation-01-preregistration)
pins the task sources, exclusions, order, budgets and measurement rules.
Only this exact `validation-only` contract has a single `held_out` split
and an evaluate-only command. It cannot propose, criticize, select or
replace a candidate. Other CLI experiments still require all three roles.

`tool/improve.py` previewed the plan without inference. Approval bound a
single execution to its commit, inputs, evaluator, reference receipt and
allowances. Under one lock, `OverlayCampaign` reserves both models' budgets,
writes both frozen texts, then records the cohort reveal before the first
policy call. Each model gets one paired evaluation. Setup, grading and
orchestration count against elapsed time. The controller records measurement
classifications without opening an adoption branch. A stopped or completed
cohort cannot run again. Prior campaigns contribute no observations or budget.
Reconstruction reads both historical prompt blobs at
`36d082a793484e4f1d7c7d4d3e9dfc29ba75ff53` and verifies their original
byte hashes even if the live catalog changes. Keep the approved receipt.

### Historical opt-01 optimization

The following rules describe the closed experiment at
`9e771fde12083d4942c174eba6e6ec7f68372a7e`. Preserve the original receipt
and approval. Reconstruction is offline and grants no right to rerun it.

First [provision the retained history](development.md#preparing-evaluation-inputs).
Run `python tool/eval_inputs.py` to restore the frozen replay inputs.
`python tool/eval/model_overlay_inputs.py` reconstructs opt-01 from the
first fresh-02 task per stratum, the pinned first-parent history through
`b15ae316445044ba956a38c71e0a6e58f8e6f61d`, the recorded exclusion pools,
probe recipes and original seed files. Both output hashes must match before
either file is published. The evaluator receipt and controller check the
inventory, materializer and builder hashes. Only the trusted preparation
process uses the snapshot. Trial sessions receive no Git history, fixtures
or reconstruction code.

The hub's `opt-01` domain uses the same CLI controller and one lock for
four independently selected overlays. `tool/improve.py` previews
`eval/model-overlays/opt-01/campaign.json` without inference.
Only the owner can approve the digest of that preview. The digest binds
the source commit, task manifest, reference receipt, model order and budgets.
The controller reserves separate development and final allowances for each
model before the first turn. Time includes setup, grading and orchestration.
Proposal and critic each cost one turn. A paired evaluation reserves eight
turns in development or 24 in the final comparison. The evaluator checks
the stage balance again before each turn and charges actual usage from
both arms, including failures and soft overruns.

`tool/improvement.py` persists reservations, selection history and terminal
state under the owner's `raw/improvement/` directory. It references private
candidate files, source commits, receipts and ledgers under
`eval/model-overlays/results/opt-01/`. `tool/eval/model_overlay_ab.py`
creates historical snapshots, presents the pinned request and source excerpts
to each isolated policy session, grades patches separately and computes
paired statistics. The proposer sees only its own current guidance and
development history. A separate critic sees the current text, proposed
replacement and hypothesis. Only that model's prompt file can change.
Malformed proposals and rejections use up a round.

One development pair per task measures the seed and each approved edit.
Each reward is `(1 + treatment quality - control quality) / 2`. Selection
uses the mean reward and mean treatment tokens. Until a candidate qualifies,
the reference is a derived score of 0.5 and the measured mean control cost.
Guard failures disqualify a candidate and cannot raise the score floor.
The controller keeps the highest admissible score, breaking ties by lower
cost and then earlier evaluation. Development has no pass³ estimate.

The controller freezes every winner before recording a single cohort
reveal. Each eligible model gets one paired final evaluation, including
an unchanged winning seed. Under that plan a model without a winner
stayed off. Handoff required recorded paired results for every eligible
model. Unknown usage, changed inputs, exhausted allowances, interruption
and infrastructure faults ended the cohort without rollout or retry. The
[preregistered comparison](eval/model-overlay-ab-comparison.md#opt-01-preregistration)
records the historical four-task rollout rules. Earlier twelve-task decisions and
the two-evaluation handoff in other domains retain their original rules.

## Frozen merged-PR replay

From a full wiki-agent checkout with the [evaluation inputs](development.md#preparing-evaluation-inputs)
restored, build the task manifest offline.

```powershell
python tool/improvement_replay.py --build
```

The builder uses the pinned commit pairs, regression tests and stress probes
in `eval/agent-text/ablation.json`. It requires both checks to fail on each
base and pass on its merge. It writes `eval/improvement/results/tasks.json`
with schema `wiki-improvement-tasks/1`. PR 198 (draft readiness) is for
evolution. PR 166 (attached base selection) stays sealed until handoff.
This two-task benchmark is a small replay of historical failures. Once
revealed, its held-out task cannot serve as unseen evidence for further tuning.

The replay adapter uses a fresh single-commit checkout without a remote per
trial. The pinned policy gets only the historical request, navigation hint,
source and current harness files as guidance. Choose text components that
can affect that guidance. The model returns exact replacements for the named
source. A separate clean checkout grades only that file against the merge's
test and the frozen stress probe. Both must pass for reward 1. Model calls
are charged even for a failed solution. Logs and trial reports stay under
the ignored `eval/improvement/results/` directory. Treat generated code as
untrusted and run on a machine suitable for executing it.

For example, save the following as `C:/experiments/hub.json`. Replace the
paths and model ID with your checkout and pinned CLI model. Choose limits
and thresholds before running. The numbers illustrate a one-round comparison
and grant no spending permission.

```json
{
  "schema": "wiki-improvement/1",
  "profile": "cli",
  "model": "codex:<pinned-id>",
  "rounds": 1, "candidates": 2, "trials": 1,
  "edits_min": 1, "edits_max": 1, "stall_window": 1, "prune_window": 1,
  "delta": 0, "beta0": 0.1, "beta1": 1,
  "w_score": 1, "w_cost": 1, "w_novelty": 0,
  "limits": {"seconds": 3600, "calls": 9, "tokens": 500000},
  "caps": {
    "propose": {"calls": 1, "tokens": 20000},
    "critic": {"calls": 1, "tokens": 20000},
    "evaluate": {"calls": 1, "tokens": 80000}
  },
  "soft_caps": ["propose", "critic", "evaluate"],
  "tasks": {"evolve": ["pr198"], "held_out": ["pr166"]},
  "components": {"guidance": ["tool/prompts/work-spec.md"]},
  "guards": ["integrity"],
  "commands": {
    "propose": ["python", "C:/path/to/wiki-agent/tool/improvement_host.py", "--profile", "cli", "--model", "codex:<pinned-id>", "--effort", "high"],
    "critic": ["python", "C:/path/to/wiki-agent/tool/improvement_host.py", "--profile", "cli", "--model", "codex:<pinned-id>", "--effort", "high"],
    "evaluate": ["python", "C:/path/to/wiki-agent/tool/improvement_replay.py", "--tasks", "C:/path/to/wiki-agent/eval/improvement/results/tasks.json"]
  },
  "controller_files": ["C:/path/to/wiki-agent/eval/improvement/results/tasks.json",
                       "C:/path/to/wiki-agent/tool/agent/chat_session.py"]
}
```

The replay adapter also pins the ablation script and plan. Include any other
local dependencies in `controller_files`. Use the hub commands under
[Run and adopt](#run-and-adopt). Initialization already spends a baseline
evaluation. Handoff spends two held-out evaluations if there is a winner.

## Task-command evaluation

`tool/improvement_evaluate.py --tasks <frozen-tasks.json>` supplies a task-command
evaluator for both scopes. Its task manifest uses schema `wiki-improvement-tasks/1`:

```json
{
  "schema": "wiki-improvement-tasks/1",
  "tasks": {
    "case-a": {"argv": ["python", "-m", "pytest", "C:/frozen/test_case_a.py"], "inference": false, "seconds": 30},
    "case-b": {"argv": ["python", "-m", "pytest", "C:/frozen/test_case_b.py"], "inference": false, "seconds": 30}
  },
  "guards": {"evolve": {"integrity": []}, "held_out": {"integrity": []}}
}
```

This is a shape example, not approved experiment thresholds or a ready dataset.
Declare the manifest, external test files and their dependencies in
`controller_files`. Include separate task IDs and fixtures for each split.
`inference: false` explicitly declares offline commands: exit zero scores one,
other exits score zero, and model cost is zero. Adding `scored: true` makes an
offline command print its own JSON `reward` instead, still at zero cost. The CLI profile accepts only offline tasks through this adapter. In a default
contract an inference command instead requires positive `max_usage: {calls, tokens}` bounds enforced by that command
and returns JSON with `reward` and known `usage: {calls, tokens}`. Before
each trial, the evaluator checks that the entire bound fits its unused allowance.
If not, it returns an error with known usage without starting that trial.
The task receives JSON on stdin with `stage: "task"`, `id`, `trial`,
`root`, `model`, `split`, owner fields and `limits`; those limits contain
its own call/token ceiling and bounded timeout. The pinned policy model also
reaches it through `WIKI_IMPROVEMENT_MODEL`. Guard values list the tasks
that must pass every repetition; an empty integrity guard relies on the
controller's unchanged-checkout check. Other mandatory guards must have real
task checks. Each command receives a separate cache per task and repetition.
`{root}` in command arguments substitutes the candidate checkout.

## Domain adapter protocol

Every command reads one JSON object on stdin and writes one JSON object to
stdout. Diagnostics go to stderr. Requests include `stage`, `scope`,
`repo_key`, candidate `root`, pinned policy `model`, and allocated `limits`.
The controller admits a whole operation only if its frozen `caps` fit the
persisted remaining budget; the request's call/token limits are those caps,
not the experiment's entire remainder. Zero ceilings are for genuinely
offline commands only; offline work can continue with no inference allowance.
For example, `caps.evaluate: {calls: 4, tokens: 4000}` covers one complete
evaluation, including every task repetition and any grading overhead, not one
trial. A generic evaluator's per-trial `max_usage` must fit within that allocation.
Every result includes `usage: {calls, tokens}` with known nonnegative integers.
The evaluator's total reported tokens must include all measured policy tokens
and any grading overhead. Unknown usage stops bounded experiments. Restarting does
not grant a new allowance. Outside the soft CLI roles, bounded adapters must
enforce allocated ceilings before
making inference: bound input plus output tokens, retries, tool/agent calls
and grading overhead, or refuse without inference. An output-token option alone
does not cap total tokens. Declaring a number is not enforcement: the owner must
verify the frozen adapter and provider actually implement the cap. A host lacking
that capability must not be used. Hard cap violations preserve actual usage
and stop the experiment without another operation or adoption; that check detects
a broken trusted adapter, it does not make an uncapped one safe.

Adapters must use
the supplied `WIKI_IMPROVEMENT_CACHE` root for their state. Namespace trial
memory and caches by split, task, repetition and candidate; never retain a task
solution for another trial. This directory is separate for every candidate
operation and repository.
All model/role inputs must be frozen or supplied in the request. Disable ambient
instructions, settings, hooks and persistent sessions; never fall back to an
ordinary interactive host. Include any explicit settings in the frozen inputs.

Proposal requests contain evolve results, history, context, component mappings
and directives. Their response has this form:

```json
{
  "edits": [{"component": "context_mgmt", "hypothesis": "Remove irrelevant context", "paths": ["agent/context.py"]}],
  "patch": "diff --git a/agent/context.py b/agent/context.py\n...",
  "usage": {"calls": 1, "tokens": 1200}
}
```

Critic requests contain the patch, declared edits and evolve task IDs. Return
`verdict: "accept" | "reject"`, `reasons: [...]`, and usage. Screen for task
specialization, memory leakage, rubric manipulation, missing safety replacements,
unbounded work and undeclared bundled mechanisms.

Evaluation requests contain `commit`, `split`, `ids` and `trials`. Return:

```json
{
  "trials": [{"id": "task-a", "trial": 0, "reward": 0.8, "tokens": 900}],
  "guards": {"integrity": true},
  "usage": {"calls": 1, "tokens": 900}
}
```

Rewards are in `[0, 1]`. Return one row per task and zero-based repetition;
duplicate or unknown rows are refused. Missing trials contribute zero to the
full score denominator and make the candidate inadmissible. Unknown token
counts cannot pass the cost rule. Mandatory guards are noncompensatory.

## Run and adopt

Use separate names and configurations for each owner. These commands perform
local experiments; only `handoff` creates a local branch, and none publishes,
merges, deploys hooks or changes the source checkout's current branch.

```powershell
python tool/improve.py --repo C:/path/to/wiki-agent --scope hub --name context-v1 init --config C:/experiments/hub.json
python tool/improve.py --repo C:/path/to/wiki-agent --scope hub --name context-v1 round
python tool/improve.py --repo C:/path/to/wiki-agent --scope hub --name context-v1 run
python tool/improve.py --repo C:/path/to/wiki-agent --scope hub --name context-v1 status
python tool/improve.py --repo C:/path/to/wiki-agent --scope hub --name context-v1 handoff

python tool/improve.py --repo C:/path/to/project --scope project --name project-v1 init --config C:/experiments/project.json
python tool/improve.py --repo C:/path/to/project --scope project --name project-v1 run
python tool/improve.py --repo C:/path/to/project --scope project --name project-v1 handoff
```

`round` runs one round. `run` completes any remaining rounds and resumes only
between completed rounds. For bounded runs, interruption or unknown
usage stops the experiment with its evidence intact; it is not redrawn with
a fresh budget. OS locks prevent concurrent operations. Held-out reveal ends
search whether it passes or fails. Further tuning requires new unseen tasks.
Handoff includes immutable commit and contract IDs plus the evidence location.
Open the branch's PR through the normal workflow and use the current host's
independent review loop and repository gate. An app-managed session uses its
Review Loop control; an Orca-hosted session reuses its supplied native review cell.
Keep private trial content out of public PR bodies.

Records live under `raw/improvement/<scope>/<git-identity>/<experiment>/` on
the host, outside the shared knowledge corpus. Git identity uses the canonical
common Git directory, so same-named repositories stay distinct and linked
checkouts retain the same owner. These are private operating records, not
adopted hub knowledge. Candidates remain in detached checkouts for inspection.
Document listing and retrieval exclude these private checkouts, even during
Git discovery failure. Explicit evaluation inside a candidate can still retrieve
that candidate's own documents.

Source checkouts and evaluator hashes provide experiment integrity checks;
they do not sandbox arbitrary domain commands at the OS level. Use trusted
adapters. Scope and cache fields are adapter contracts, not permission to read
other repositories. The [general recurrence recovery plan](plans/reliability/8-recovery.md)
remains a separate workflow; this implementation does not mark it complete.

## Verification

`python -m pytest -q tool/test_improvement.py tool/test_improvement_host.py tool/test_improvement_evaluate.py tool/test_refactor_profile.py tool/test_refactor_run.py` exercises both scopes with real
Git and subprocess adapters over synthetic repositories. It checks selection,
critic ordering, repository separation, immutable inputs, budgets, interruption,
held-out reveal, review handoff and source preservation without model calls.
Live model quality and project-specific generalization require separately
configured, budgeted experiments; synthetic tests do not establish them.
