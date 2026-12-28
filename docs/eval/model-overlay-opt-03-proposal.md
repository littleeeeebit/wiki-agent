# Model overlays after opt-02 — investigation and successor proposal

The owner authorized offline investigation and a specification proposal
on the current task branch. Revision 8 still governs. The proposed
`opt-03` has no registered identity, selected confirmation set, allowance
or execution approval. [Opt-02 closed](model-overlay-ab-comparison.md#opt-02-results)
with D20 unmet. All ten production profiles and prompt files stay as they are.

## What stopped Sol

The owner checkpoint agrees with the approved plan, reservation rows
and adapter result. The five source files named below match the dependency
hashes recorded for commit `0028f45b8eac0386c10bcca9d7a8d3199bb83481`.
The evaluator files are under
`eval/model-overlays/results/opt-02/campaign/codex-gpt62-sol/final/evaluate/`.

| Record | Finding |
| --- | --- |
| `request.json` | Sol high had 48 calls, 1,536,000 policy tokens and 11,550 adapter seconds. The stage had 1,600,000 tokens available. |
| `ledger.jsonl` | Both arms on `pr314` passed. The runner reserved one call and 32,000 tokens for `pr683-0-B`. The row returned `infra=host`, 180.014 seconds, zero tool calls and unknown tokens. No probe results or completion claim were recorded. |
| Grading logs | Only the two `pr314` logs exist. The adapter returned before parsing or grading the third submission. |
| `result.json` | The adapter returned a structured stop with three attempts, 34,224 known tokens, one valid pair and zero complete tasks. The controller received this result before its evaluation deadline. |
| Owner checkpoint | The Sol confirmation stage used 360.743 seconds. The cohort stopped with no active operation, no measurement and no handoff. Terra confirmation never started. |

The ledger SHA-256 is
`88d761fae6c0ba47aa99a66ca80482085ca31f9f41fc03b2386fa4bbad316265`.
The result SHA-256 is
`7725a908fa5e09c9ff8a35e9c08254e247e6b1b4755fcbbdc7ef16d27cfdfe62`.
Both seed selections still match the frozen file pins and cohort digest
`611c489222f67986b9f8d7a00c78d6d5f7b259e2a4c1d07fb7ed22a988e89cbf`.
Keep all 47 calls, 46 with known usage, at least 509,537 tokens and
1,524.294 charged seconds. Preserve every failure and the original receipts.

### Limits of the diagnosis

1. `tool/agent/chat_session.py` uses ephemeral `codex exec` for isolated
   turns. Process closure, a CLI error and a failed turn can all produce
   an error event. The experimental path bypasses automatic recovery.
2. `tool/improvement_host.py` arms a timer around the turn. Its callback
   sets the halt flag and requests a stop. The adapter does not retain
   whether that callback ran before a terminal event. The measured time
   includes session cleanup.
3. In `tool/eval/model_overlay_ab.py`, the `host` fault means the adapter
   saw a failure without an explicit quota flag. Missing usage alone maps
   to `unknown_usage`. The failure text stays private. `tool/main/tracing.py`
   exports only allowed measurements. The initial `false_done_flag=false`
   in this ungraded row cannot establish what the model claimed.
4. `tool/improvement.py` saved the adapter result and stopped the whole
   cohort. No admission refusal, grading fault or stage exhaustion
   appears in this sequence.

The rendered request and excerpts for `pr683` measured 9,480 UTF-8 bytes,
compared with 12,857 for `pr314`. Both matched their approved payload
digests. Input size alone does not explain this failure. The
[opt-01 stop](model-overlay-ab-comparison.md#sol-final-evidence-and-stop) also occurred
near 180 seconds. Neither incident records the order of timer and host
events.

The campaign records lack the native exit reason and contemporaneous
resource measurements. A read-only query for native log metadata was
blocked by host policy. The evidence cannot distinguish a timer stop
from an independent host failure or establish an authentication, quota
or load problem. Keep the 180-second limit. The elapsed time cannot
recover missing usage.

## Proposed revision for the spec author

Authorize one independent optimization and confirmation in this task
and branch. Retain the repository gate, migration, packaging, telemetry,
historical reconstruction, statistical methods and every closed result.
Keep the opt-02 contract and stop as history. Replace the opt-02 identity
in the prospective parts of D11 and D13–D23 with `opt-03`. Apply the
prompt replacement condition only to the new cohort. Preserve D19 in full.
No observation, remaining balance or execution receipt carries forward.

### Bound the change to the existing runner

Keep `tool/improve.py optimize` as the entry point. Give `OverlayCampaign`
in `tool/improvement.py` one pinned contract, one lock, its own `raw/improvement/`
checkpoint and private evidence under `eval/model-overlays/results/opt-03/`.
Keep the generic, refactoring and historical contracts unchanged. Require
a separate deterministic recipe under `tool/eval/` for the ignored
`eval/model-overlays/opt-03/` inputs. Retain `tool/improvement_host.py`
for roles and `tool/eval/model_overlay_ab.py` for replay, grading and
statistics. Run serially, without parallel experimental work or extra
inference to test availability.

For this identity only, have the native adapter record whether its timer
fired before the terminal event, the observed terminal kind (`done`,
`error` or absent), explicit quota indication and usage availability.
Use monotonic ordering and keep ambiguous or missing signals unknown.
Save only bounded flags and categories in the private result or ledger.
Keep provider messages, prompts, output, stderr and credentials out of
diagnostics and shared telemetry. A timer signal describes an action by
the runner. It does not explain why a provider had yet to answer.

### Develop from fresh measurements

Develop `codex:gpt-6.2-sol` at high effort, then `codex:gpt-6.1-terra` at
medium effort. Start from the [unchanged production seeds](model-overlay-ab-comparison.md#production-profiles)
verified against their published blobs at
`36d082a793484e4f1d7c7d4d3e9dfc29ba75ff53`. Use both complete exposed
blocks, first opt-02 left to right, then validation-01 right to left.
Alternate AB and BA from the first case. This gives each stratum both
orders without choosing individual wins or losses.

| Exposed source | Over-verification | Multi-file | Narrow scope | Remote state |
| --- | --- | --- | --- | --- |
| Opt-02 development | `pr494` | `pr140` | `pr655` | `pr188` |
| Validation-01 | `pr185` | `pr378` | `pr105` | `pr637` |

Opt-02 recorded ten development submissions with no applicable patch
and twelve other failures that reached grading. All three Sol proposals
were rejected. The only feedback on each rejection available to the
proposer in rounds 2 and 3 was `critic rejected or malformed`.
The last two critiques both objected
to mandatory diff and remote checks. Terra's accepted edits tied the
seed at higher cost or lost quality. These observations motivate two
changes for development only.

- Distinguish a submission that produced no applicable edit from a
  graded failure. Keep both in the score and cost denominators. Let
  the proposer see only its own fresh development history, current
  guidance, round focus and bounded decision categories. Have the critic
  identify scope, protocol, specialization or safeguard concerns in a
  closed vocabulary. Keep malformed responses distinct from rejection.
  Never relay free-form critic output, fixtures or solutions.
- Use two rounds per model, one proposal and at most one fresh independent
  critique in each. The critic sees only the current text, proposed text
  and hypothesis. Preserve the generality, scope and 1,200-character
  restrictions. A malformed proposal or rejection consumes the round.
  Measure each seed and every accepted edit with eight new pairs, one
  per case. Do not reuse controls. Development has no pass³ estimate.

| Round | Sol hypothesis | Terra hypothesis |
| --- | --- | --- |
| 1 | Ground edits in the available source and preserve the surrounding text when exact matching applies. Avoid imposing a universal patch procedure. | Check how a change reaches affected callers and which behavior must remain intact. Avoid expanding the edit to unrelated paths. |
| 2 | Stop exploring alternatives once the requested behavior and its failure paths are accounted for. Preserve required checks. | Compress the current guidance while retaining the link between actual results, remote state when applicable and completion claims. |

Preserve the [paired selection rule](model-overlay-ab-comparison.md#search-and-confirmation).
Use `(1 + quality_B − quality_A) / 2`, mean B tokens, a derived neutral
score of 0.5 at mean A cost, `delta=0.015`, `beta0=0.10`, `beta1=0` and
score, cost and novelty weights of 1, 0.10 and 0. Disqualify scope or
paired remote stress violations before setting the floor. Prefer the
highest admissible score, then lower cost, then the earlier candidate.
Keep prompt-only candidate commits private. Finish both searches and
verify both selected texts, full commits and byte hashes before persisting
one reveal. A missing selection ends the cohort before reveal.

### Reserve eight genuinely unseen tasks

Use the first-parent history through
`b15ae316445044ba956a38c71e0a6e58f8e6f61d`. The minimum exclusion set
is the 139 numbers in the opt-02 manifest plus the entire reveal,
`pr314`, `pr683`, `pr288`, `pr441`, `pr372`, `pr684`, `pr401` and `pr645`.
The 147 unique integers in ascending order, encoded as a compact JSON
array without whitespace or a trailing newline, have SHA-256
`b6b1a1feddffe786a87798ad976eec3a1fc9d6f67cb5b4651e9861d4953d5b35`.
Both earlier preparatory lists match their respective fresh manifests.
Exclude any further known exposure, including equivalent tasks, tuning,
reference experiments and preparatory lists. Pin the complete inventory.

1. Take numbered single-parent squash commits ending in `(#N)`. Require
   an added or modified `tool/test_*.py` module and one to three modified
   existing Python source files under `tool/` outside tests and `tool/eval/`.
   A metadata-only count after the 147 exclusions found 137 such commits,
   48 with one modified source and 89 with multiple. No new case was
   selected. Counts alone do not establish eligibility in any stratum.
2. Rank by ascending SHA-256 of UTF-8 `opt-03/` followed by the full
   lowercase commit ID, breaking ties by PR number. Assign each eligible
   change to the first applicable stratum in this priority order.
   Remote state requires a stale or conflicting external state check.
   Over-verification requires avoiding redundant work without losing a
   required check. Multi-file requires coordinated edits across sources.
   Narrow scope requires a localized edit preserving adjacent behavior.
3. Use two distinct deterministic probes for the requested behavior and
   an edge case. Require both to fail on the parent and pass on the merge
   and on a witness confined to the visible excerpts. Record considered
   cases and exclusion reasons privately. Take the first two eligible
   cases per stratum. Stop on a shortfall or discovered exposure. Never
   rank by model output, latency or expected treatment advantage.
4. Freeze the ordered requests, parent and merge IDs, excerpts, payload
   and probe hashes, witness mappings and input hashes before approval.
   Order the pairs by over-verification, multi-file, narrow scope and
   remote state, then by rank within each stratum. Use identical tasks
   and order for both models. Keep the preparation workspace, Git
   history, fixtures and prior solutions outside all sessions. Policy
   inputs are limited to the current request and allowed parent excerpts.

Eight task clusters keep two cases per stratum and limit exposure to
long-running turns. At equal between-task variance, the standard error
would be about 0.71 times that of four clusters. A bootstrap draw still
misses a sole improved task about 34% of the time. This planning estimate
cannot guarantee either model will improve.

### Proposed independent ceilings

| Allocation | Calls | Seconds | Tokens |
| --- | ---: | ---: | ---: |
| Policy turn | 1 | 180 | 32,000 |
| Proposer or critic turn | 1 | 120 | 16,000 |
| One development evaluation | 16 | 3,900 | 512,000 |
| Development per model | 52 | 12,480 | 1,664,000 |
| One confirmation evaluation | 48 | 11,580 | 1,536,000 |
| Confirmation per model | 48 | 11,760 | 1,600,000 |
| Both stages per model | 100 | 24,240 | 3,264,000 |
| Both models | 200 | 48,480 | 6,528,000 |

Development covers three evaluations and four role turns per model.
Reserve 60 seconds per policy turn plus 60 per evaluation for grading
and orchestration, and 30 seconds per role for controller work. Each
stage includes 180 seconds and 64,000 tokens of headroom with no extra
calls. Reserve all four budgets before inference. Require the full next
allocation to fit. Charge setup, elapsed time and actual reported usage
including failures and soft overruns. Never transfer balances.

### Confirmation and acceptance

Run Sol, then Terra, once over the same eight cases. Use three repetitions
in order, alternating AB and BA by task index plus repetition starting AB.
All roles and policy turns use fresh isolated tool-free CLI sessions
without resume, fallback or direct API keys. Each policy turn uses a
single-commit snapshot without remotes or alternates. A explicitly
supplies empty guidance and B the frozen selection. Retain D18
attribution and require exactly 24 ordered
pairs per model. No tuning, replacement, optional stopping or pooling.

Apply the [unchanged numerical criteria](model-overlay-ab-comparison.md#measurement-rules)
independently over eight clusters. Let Q be B minus A graded quality
and R the B/A ratio of total tokens per verified pass. Count failures
in cost and require successes in both arms.

| D19 path | Lower 95% bound for Q | Upper 95% bound for R | Probability required |
| --- | --- | --- | --- |
| Quality | > 0 | ≤ 1.10 | P(Q > 0.03) ≥ 0.90 |
| Efficiency | ≥ −0.02 | < 1 | P(Q ≥ −0.02 and R ≤ 0.85) ≥ 0.90 |

Any pass³ drop, out-of-scope treatment edit or paired remote-state
stress regression vetoes both claims. Keep the original rules for ruling
out paths, uncertainty and incomplete results. Preserve D07 statistics
and report every attempt, failure, cost, exclusion and result. Both
models must independently improve on quality or efficiency before
replacing both prompts together with the exact verified selections.
The controller may only propose the update. An unchanged seed can
qualify. Evidence compares against
empty guidance and cannot establish a gain over the prior shipping text,
reduced interactive verification or improvement on the other eight models.

Any host or infrastructure fault, unknown usage, pin drift, interruption,
quota, authentication or allowance failure closes the whole cohort.
Retain the reveal, counts, known spending and failing operation. No retry
or restart. A stop or unsuccessful result leaves production unchanged
and D20 open for an owner decision.

### Before any new spending

The spec author must revise the goal, campaign exclusion and affected
completion items first. After that revision, require mocked isolation,
diagnostic privacy and timer ordering tests, including a host error
independent of the timer. Keep `test_unusable_host_stops_before_a_second_turn`
and `test_successor_never_partially_updates_or_restarts` unchanged. Test the
new identity separately for exclusions, allowance arithmetic, selection,
global freeze, exact ordered completeness, terminal closure and joint
source replacement. Retain all historical hashes and stop regressions.

Require the committed recipe, offline reference checks, focused tests
and one exact preview with commands, task order, seed, source, input,
evaluator and receipt hashes, role protocol and all caps. Obtain separate
owner approval of that digest before any model call. A changed unstarted
plan needs new approval. This proposal grants no spending authority.
