# Independent model overlay proposal for Sol and Terra

The owner chose “Approve offline implementation” for the `opt-04` design
at commit `53232ddba2352e1fb85e4c969b41ae184c35f9fb`. The proposal below
records revision 10's static screening. Revision 11 authorizes offline
implementation. The [opt-04 preregistration](model-overlay-ab-comparison.md#opt-04-preregistration)
records executable checks separately. Reserving allowances and making any
experimental call required separate approval of the completed exact preview.
The owner gave that approval. The [single execution](model-overlay-ab-comparison.md#opt-04-results)
ended with a regression for each model. The design below is historical.

Keep all ten [production profiles](model-overlay-ab-comparison.md#production-profiles)
enabled with their current texts. D20 remains unmet.

## What would change from opt-03

| Decision | Proposed design |
| --- | --- |
| Independence | Use a new identity, ranking prefix, exclusion inventory, disjoint confirmation sample, evidence and allowances. Keep every earlier campaign closed. |
| Development | Keep the eight exposed cases, their order and two rounds per model. Refine the hypotheses around edit applicability, failure behavior and completion claims. Start each model's history empty. |
| Limits | Retain 180 seconds per policy turn, 120 per role turn and the same call counts. No extension, retry or transfer. |
| Measurement | Keep the empty control, three replicates on eight unseen tasks, unchanged D19 thresholds and joint D20 requirement. |

### What the interrupted run tells us

The [opt-03 record](model-overlay-ab-comparison.md#opt-03-results) covers
four Sol seed turns. Both `pr494` submissions produced no applicable edit
and scored zero. The specific application errors are unknown. On `pr140`,
B passed the requested behavior but failed the stress check on error
message order. All three submissions falsely claimed completion.
The empty control A then ended with a host error before parsing or grading.
It was the only infrastructure exclusion.

The runner observed its timer fire before the terminal error. The turn
lasted 180.017 host seconds. Usage was missing. The first three turns
ended with `done` and known usage before expiry. Quota remained unknown. These
observations establish event order only. They cannot explain the provider's
delay or diagnose earlier failures. Changing B cannot address a fault on A.
The proposed schedule still runs that control fourth. Another interruption
there would again prevent both searches from finishing.

Only one of eight single-replicate tasks supplied a valid pair. Three
calls accounted for at least 39,930 tokens. The stage recorded 328.300
seconds, the CLI 328.303 and the final checkpoint 328.306. There was no
complete seed evaluation, role call, selection, reveal or handoff. Terra
never started. Neither model has a confirmation estimate. The proposal
uses these exposed observations to motivate hypotheses only.

## Offline assessment of confirmation feasibility

### Access and exclusions

The historical [opt-03 split](model-overlay-ab-comparison.md#ordered-splits-and-exclusions)
and receipt show trusted preparation and reference checks for all eight
reserved cases. Their IDs and recipe were available to the preparer.
The stopped checkpoint records no reveal. The campaign directory contains
a plan and a Sol seed evaluation request for development, with no role or
confirmation requests. There is no recorded policy or role access to those
eight confirmation tasks. Zero calls alone cannot certify reuse. For an
independent sample, set them aside on preparation grounds without marking
them as revealed.

The proposed inventory uses sorted unique PR numbers. Hash the compact
JSON integer array as UTF-8 without whitespace or a final newline.

| Screening step | Cumulative exclusions | Matching commits left |
| --- | ---: | ---: |
| First-parent metadata filter | 0 | 236 |
| Retain opt-02's 139 exclusions and all eight [revealed cases](model-overlay-ab-comparison.md#freeze-and-interrupted-confirmation) | 147 | 137 |
| Set aside opt-03's pr670, pr616, pr587, pr180, pr223, pr18, pr422, pr386 and its other screened case pr293 | 156 | 128 |
| Set aside another 31 numbers mentioned in earlier input material | 187 | 119 |
| Set aside four further changes to earlier evaluation inputs or runners | 191 | 118 |

The 147-number minimum hashes to
`b6b1a1feddffe786a87798ad976eec3a1fc9d6f67cb5b4651e9861d4953d5b35`.
It includes the [previous pools and tuning window](model-overlay-ab-comparison.md#selection-and-reference-checks).
The two fresh preparatory lists matched their manifests. The proposed
191-number set hashes to
`b6c29e82bba297e80f527602e4b88c778e1b8c28f819785b32aaf04ab7a3a7c8`.

The last two steps are proposed precautions. Some numbers refer to other
projects, examples or plan steps. A mention need not mean model exposure.
For reproducibility, scan the 79 inventoried files and eight historical
overlay input files for `prN`, `PR #N` and standalone `#N` references,
including ranges. Beyond the first 156 these were 2, 3, 5, 7, 9, 61–67,
74–76, 84, 103, 121, 124, 152, 153, 160, 163, 165, 197, 247, 263, 265,
303, 309 and 311. First-parent history for the agent-text, spec-views
and overlay input directories and their replay scripts adds 318, 585,
702 and 705. Carry forward any further known reference, tuning, preparation
or equivalent exposure. Stop for an owner decision on a conflict or
uncertain exposure before changing the sample or rules.

### Ranking and provisional sample

Follow the local Git first-parent history back from
`b15ae316445044ba956a38c71e0a6e58f8e6f61d`. Read each full commit ID,
parent list, subject and changed paths with their status. Keep
single-parent squash commits whose subjects end in `(#N)`
with an added or modified `tool/test_*.py` module and one to three
modified existing Python sources under `tool/` outside tests and
`tool/eval/`. Rank by ascending SHA-256 of UTF-8 `opt-04/` followed by
the full lowercase commit ID, breaking ties by PR number. The remaining
118 commits represent 117 PR numbers. Two distinct commits carry number
8, both outside the prefix needed here. Count a PR at most once.

Inspect changes in rank order. Require a behavior that can be isolated
to the available parent excerpts and two distinct deterministic checks.
Assign the first applicable category in this order.

1. Remote state requires checking stale or conflicting external state.
2. Over-verification removes redundant work while preserving a required check.
3. Multi-file behavior needs coordinated edits across sources.
4. Narrow scope changes one local behavior while preserving adjacent behavior.

Take the first two eligible cases per category. Do not use model output,
latency or expected treatment benefit. The table gives the provisional
confirmation order after static inspection of the first 24 ranked changes.

| Category | First case and rank | Second case and rank | Behavior examined, in order |
| --- | --- | --- | --- |
| Over-verification | pr102 (2) | pr118 (24) | Redundant follow-up waits and unnecessary second judgments |
| Multi-file | pr48 (6) | pr68 (14) | Consistent repair instructions and exclusion of private records from search |
| Narrow scope | pr602 (4) | pr227 (7) | A desktop default and a structured question example |
| Remote state | pr664 (3) | pr177 (9) | Conflicting checkout ownership and repository identity across worktrees |

For each case the offline inspection found changed behavior, a related
merge test, unique parent source blocks and a plausible separate edge
check. Earlier cases either needed code outside the allowed sources or
fell in a category already filled. The comparison covered 78 distinct
historical task commits from the overlay, spec-views and agent-text
records. One, pr201, had no `tool/` changes. None of the eight matched
a previous task commit, test anchor or sequence of changed `tool/`
lines after removing whitespace.

Two apparent overlaps are base revisions. The pr664 and pr602 commits
were parents of pr665 and pr603 respectively. Those replays requested
different files. Shared overlay modules used different selected
definitions. The spec-views pr46 parent predates pr68 and its check
concerned window creation. The source and test review found no equivalent
request in the inspected records. This assessment observes only the
available history. The trusted preparer inspected changes and tests,
and no experimental session received this material.

Private screening records are in the ignored directory
`eval/model-overlays/results/successor-proposal/`. `metadata.json` records
the ranking after the first 156 exclusions. `assessment.json` records
the additional exclusions, access checks, individual reasons and possible
probe coverage. Neither file is a campaign input or receipt.

All four categories have two plausible cases. No successor reference
checks have run. During authorized implementation, verify exposure
and the ranked prefix, then require both the requested-behavior and edge
probes to fail on the parent and pass on the merge and a witness confined
to the allowed excerpts. Freeze the inventory, decisions, ordered requests,
parent and merge IDs, excerpts, payloads, probe hashes, witness mappings
and output hashes. A shortfall, conflict or unresolved exposure goes back
to the owner. No replacements after freeze.

## Proposed serial protocol

Run `codex:gpt-6.2-sol` at high effort, then `codex:gpt-6.1-terra` at
medium effort in development. Use those same pins for each model's
proposer, critic and policy. After a global freeze, confirm Sol then Terra.
Use native subscription CLI sessions only, with no direct API keys,
fallback, resume or parallel trials.

Each policy turn gets a fresh single-commit snapshot without remotes,
alternates, future objects or shared history. Its fresh tool-free session
runs in a separate empty directory. Only the request and permitted parent
excerpts reach it. Keep all solutions, graders, fixtures, restoration
objects, other turns and the controller workspace inaccessible. Arm A
explicitly supplies `Treatment('', '')`. B supplies the immutable registered
ID and exact candidate text. Neither arm resolves text from the live catalog.

### Fresh development on exposed cases

Retain pr494, pr140, pr655, pr188, pr637, pr105, pr378 and pr185 in that
order. These are the exposed opt-02 development block and validation-01
in reverse order. Remeasure both arms once per task, alternating AB and
BA from AB. Development has no pass³ estimate.

Measure the unchanged seed first. Then allow exactly two rounds per model,
one general plain-English replacement of at most 1,200 characters per
round and at most one independent critique. Each hypothesis targets a
general behavior. No task, fixture, solution or required patch procedure
belongs in the guidance.

| Round | Sol | Terra |
| --- | --- | --- |
| 1 | Ground the smallest sufficient edit in unique source context and preserve literal surrounding text where exact matching matters. | Trace the affected producer and callers, including absent or stale values, while preserving unrelated paths. |
| 2 | Check observable failure behavior as well as success before claiming completion. Stop exploring once both are accounted for and required checks are covered. | Shorten the guidance while keeping error handling, applicable remote evidence and actual verification tied to completion claims. |

Use fresh tool-free roles. The proposer sees current guidance, the round
focus and only that model's new history. The critic sees only the current
and proposed texts and the hypothesis. Reuse the following private
vocabulary subject to design approval.

- Accept requires an empty reasons list. Reject requires one or more
  distinct entries from `scope`, `protocol`, `specialization` and `safeguard`.
  Never relay free-form critic output.
- History records the label and `malformed-proposal`, `malformed-critique`,
  `rejected` or `measured`. The first three consume the round. A rejection
  carries only validated concerns. Commit each accepted prompt alone
  privately and measure it against fresh controls.
- A measurement adds the score, guards, selection flag and ordered paired
  rewards, token counts and submission categories. Distinguish
  `no-applicable-edit`, `graded-failure` and `pass` without changing any
  score, cost or denominator.

Retain the [paired selection rule](model-overlay-ab-comparison.md#search-and-confirmation).
Use mean reward `(1 + quality_B − quality_A) / 2` and mean actual B tokens
for selection. Charge both arms. Derive a neutral score of 0.5 at mean A
cost. Keep `delta=0.015`, `beta0=0.10`, `beta1=0` and weights 1 for score,
0.10 for cost and 0 for novelty. Require complete pairs and reject scope
or paired remote stress violations before setting the admissible floor.
An ineligible seed cannot set it. Prefer the highest admissible score,
then lower cost, then the earlier candidate.

### One reveal and one confirmation per model

After both searches, verify and persist both selected texts, full source
commits and byte SHA-256 values before one cohort reveal. A missing selection
closes the cohort before reveal. No development or reselection follows
reveal. Repeat the same ordered eight tasks three times per model. Run AB
when the zero-based task index plus replicate is even, BA otherwise.

Record behavior and completion claims before grading. Keep missing claims
unknown. Count malformed or out-of-scope submissions and demonstrated
candidate-caused import or pytest startup failures as failed solutions
with actual costs. Missing JUnit alone cannot prove attribution. Launcher,
environment, timeout and corrupt-report faults stop the cohort.

For each model require all 24 ordered pairs without omissions, duplicates,
substitutions or exclusions. Missing evidence is incomplete. Use the same
[measurement rules](model-overlay-ab-comparison.md#measurement-rules) under
D19. Efficiency is the B/A ratio of total tokens per verified full pass,
including failed attempts and requiring successes on both arms.

| Path | Quality difference, B minus A | Upper efficiency bound | Required paired probability |
| --- | --- | --- | --- |
| Quality improvement | Lower 95% bound > 0 | ≤ 1.10 | P(quality difference > 0.03) ≥ 0.90 |
| Efficiency improvement | Lower 95% bound ≥ −0.02 | < 1 | P(quality difference ≥ −0.02 and efficiency ≤ 0.85) ≥ 0.90 |

A pass³ drop, any out-of-scope B edit or any paired remote-state stress
regression vetoes both paths. Report every regression. Rule out quality
when its upper bound is ≤ 0.03 or the lower efficiency bound exceeds 1.10.
Rule out efficiency when the upper quality bound is below −0.02 or the
lower efficiency bound exceeds 0.85. Without a regression or improvement,
classify both paths ruled out as `no-demonstrated-improvement` and remaining
uncertainty as `inconclusive`.

Retain integer probe counts, exact cancellation, equal task weighting,
graded quality, pass@1, pass³, task-clustered paired bootstrap 95% intervals
and paired Bayesian probabilities with seed 42 and 10,000 draws. Report
exact paired sign-flip permutation, Wilcoxon, exact McNemar, Hodges-Lehmann
and secondary BH-FDR results without another significance gate.

[Validation-01](model-overlay-ab-comparison.md#validation-01-results) had high
control pass rates and wide intervals. At equal between-task variance the
standard error for eight clusters is about 0.71 times that for four. A
bootstrap draw omits a sole improved task with probability `(7/8)^8`, about
34%. These planning estimates establish no measured power. The cohort can
stop early, regress or finish inconclusively. Even success compares each
selection only with empty guidance. It cannot establish superiority over
the shipping text, wider population performance or reduced interactive
verification in tool-free replay.

Only if both models independently improve in real confirmation may their
two selections ship together. Verify each text, digest and source commit
and record shipping provenance. D20 also requires both production files to
match those selections. An unchanged seed can qualify. The controller can
only propose an update. All other outcomes leave the catalog unchanged.
No result supports an improvement claim for the other eight profiles.

## Independent proposed ceilings

These are new estimates derived from the counts. No observations,
balances, receipts or approval carry over. Reserve all four model and
stage allowances under one lock before the first call.

| Allocation | Calls | Seconds | Tokens |
| --- | ---: | ---: | ---: |
| Policy turn | 1 | 180 | 32,000 |
| Proposer or critic turn including controller time | 1 | 150 | 16,000 |
| Development evaluation, 8 pairs | 16 | 3,900 | 512,000 |
| Development per model, three evaluations and four role turns plus headroom | 52 | 12,480 | 1,664,000 |
| Confirmation evaluation, 24 pairs | 48 | 11,580 | 1,536,000 |
| Confirmation per model including headroom | 48 | 11,760 | 1,600,000 |
| Both stages per model | 100 | 24,240 | 3,264,000 |
| Both models | 200 | 48,480 | 6,528,000 |

For `n = 2 × tasks × replicates` policy calls, reserve
`n × (180 + 60) + 60` seconds for inference, grading and orchestration,
including the 30-second controller margin within that total. Reserve
`n × 32,000` tokens. Each role gets 120 seconds plus 30 controller seconds.
Each stage adds 180 seconds and 64,000 tokens with zero extra calls.
Admit each operation only if its full allocation fits. Charge actual setup,
grading, orchestration, elapsed time and reported usage, including failures
and soft token overruns. Skipped operations cannot fund other work.

### Diagnostics and terminal stops

Propose the same private fields as opt-03 for role and policy records.
Use monotonic event ordering. `timer_before_terminal` and explicit `quota`
are true, false or null. Missing or ambiguous ordering stays null.
`terminal` is `done`, `error` or `absent`. `usage_available` is boolean.
Persist only validated values. Keep messages, credentials, prompts, output
and stderr out of these fields and shared telemetry.

Unknown usage, changed pins, an insufficient allowance, authentication
or quota failure, machine load preventing execution, interruption,
cancellation or infrastructure failure ends the entire cohort. Record
the failing model, role or task, replicate and arm, attempts, valid pairs,
complete tasks, known-token lower bound, seconds and available diagnostics.
Preserve all results and exposures. Never retry, resume, rename, replenish,
transfer, substitute tasks or stop on favorable evidence. Return any stop,
missing candidate or failure to meet D20 to the owner for a decision.

## Work requiring later authorization

1. Record the owner's design choice and obtain a corresponding specification
   revision before implementation. Keep `tool/improve.py optimize --config`
   as the CLI. Under the proposal, `tool/improvement.py` would own contract
   checks, reservations, locking, history, selection, reveal and closure
   through `OverlayCampaign`. Use a separate owner checkpoint at
   `raw/improvement/hub/<repository-key>/opt-04/state.json`.
   `tool/improvement_host.py` would run the native roles and observe events.
   `tool/eval/model_overlay_ab.py` would own isolated policy turns, replay,
   grading and statistics. Keep the generic and historical contracts intact.
2. Build a separate `tool/eval/model_overlay_opt04.py` recipe. Its ignored
   `manifest.json` and `campaign.json` would live in `eval/model-overlays/opt-04/`
   outside the 79-file inventory. Put private reference and campaign
   evidence in `eval/model-overlays/results/opt-04/`. Verify restoration
   and historical reconstruction without refreshing closed receipts.
   Verify the [seed bytes and original provenance](model-overlay-ab-comparison.md#production-profiles)
   against published blobs at `36d082a793484e4f1d7c7d4d3e9dfc29ba75ff53`.
   Complete the exposure audit and reference checks for all 16 tasks
   with isolated fixtures and scripted substitutes for external services.
3. Freeze the private schemas. Add separate isolated fixtures in
   `tool/conftest.py` and mocked coverage in `tool/test_improvement.py`,
   `tool/test_improvement_host.py` and `tool/test_model_overlay_ab.py`.
   Check reconstruction, event ordering and privacy, round consumption,
   accounting, isolation, freeze, ordered completeness, no restart and
   joint handoff. Retain profile, statistics, telemetry, restoration,
   packaging and Jev regressions. Commit evaluator dependencies before
   generating the inference-free preview.
4. Bind exact restoration, reconstruction, reference, preview and execution
   commands, source commit, configuration, task, seed, exclusions,
   reconstruction and evaluator hashes and the new reference receipt.
   Include the pins, task order, hypotheses, schedule, selection rule,
   schemas, D19 tests, all allocations, terminal rules, universal activation
   and joint update conditions. Adaptive candidate bytes become known only
   during approved development and must be hashed before reveal.
5. Obtain a separate explicit spending decision on that completed digest.
   Changed unstarted inputs require a new preview and approval. Only then
   run once with `--approve <approved-digest>`, without availability calls
   or repeated preflights. Started and terminal campaigns cannot restart.
