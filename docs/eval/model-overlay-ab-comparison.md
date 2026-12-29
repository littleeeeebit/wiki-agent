# Model overlay comparison

## Production profiles

The owner selected all ten registered profiles for production under
revision 7. The ordinary application uses each matching profile once,
including in leaf sessions. The off arm exists for comparison. The
historical decisions below describe their own experiments only.

Nine files under `tool/prompts/models/` retain their exact bytes from
`9e771fde12083d4942c174eba6e6ec7f68372a7e` (source S). Terra alone uses
the round-2 candidate repository commit
`b114e6d85d30968b4e434b844d37efc5ae95faad` (source T). Before copying
Terra, we checked both winners' frozen text, digest and source blobs
against the recorded opt-01 selection and cohort digest.

| Profile | Source | SHA-256 of the UTF-8 file |
| --- | --- | --- |
| `gemini4-helium-high` | S | `bd5bdd953e5516c82eb7bdd87ba4c83ef5da3d0450e1ff4185e2672c0a7758f5` |
| `codex-gpt62-sol` | S | `0b3bc8c5d0f5094bc65d67fa777b4f577bb4ffe0ac418de3b59cf99136d5361c` |
| `codex-gpt61-terra` | T | `3416c18c2a438d12f0bbff1a2e04ebce6724efa9b95472fde31d2f02e3c9cb2c` |
| `codex-gpt6-luna` | S | `0b3bc8c5d0f5094bc65d67fa777b4f577bb4ffe0ac418de3b59cf99136d5361c` |
| `codex-gpt6` | S | `0b3bc8c5d0f5094bc65d67fa777b4f577bb4ffe0ac418de3b59cf99136d5361c` |
| `codex-gpt56` | S | `fe42aadc39635ef644b4756cb18d599851a4606f3793a6e3f1c6ff979393247d` |
| `gemini4-deep` | S | `bd5bdd953e5516c82eb7bdd87ba4c83ef5da3d0450e1ff4185e2672c0a7758f5` |
| `gemini4-hydrogen` | S | `929161c1feb605d011e52125b2dfee2cc1fd12fc7b1b11b314dbb1ef06b39269` |
| `claude` | S | `1f9ee386a3de51d6fe886fe88f2eeb9038440b219ebf72e4ef23a3df687dcc57` |
| `deepseek-flash` | S | `6d69090bc9ccd7a73826174be7159d65bf4e51175afc00ce847844a0292a0a01` |

Helium and Luna ship their seeds by owner choice despite their historical
`no-candidate` outcomes. Only Sol and Terra entered validation-01. No result
from another model establishes a benefit for the other eight profiles.
No validation outcome can change production activation.

## Opt-03 results

Opt-03 closed during Sol's seed evaluation. The empty control on
`pr140-0-A` ended with a host error and unknown usage. The controller
stopped the whole cohort before any proposal, critique, selection or
confirmation reveal. Terra never started. Both measurements are incomplete
and D20 remains unmet. There is no source update. All ten profiles remain
enabled with their [revision 7 texts](#production-profiles).

### Approval and terminal checkpoint

The owner separately approved the [preregistered plan](#opt-03-preregistration)
at commit `813bddc5339eeb88edfef2336d8cbc15f002efc9` with digest
`d5f1563bd400020e22ad83f53a042e1352feda934b8d0a6821852b5b91766a38`.
The reference receipt SHA-256 was
`96a8f239851527e3f9c9de26c3524150ab258c6b441181b467ebcf858cb50244`
and the evaluator dependency digest was
`7f9c6864a73cce3333c3a7e29093254db3136f58bb0b2e9239c609d908868840`.
The [execution command](#opt-03-allowances-and-commands) ran once and
exited with status 1. The terminal checkpoint records `stopped`, no
active operation, no reveal and no handoff. The approval is spent.

The controller reserved all four stage allowances before inference.
Only Sol development incurred calls. Its seed evaluation used 4 of 16
policy turns, completing 1 of 8 pairs and 1 of 8 single-replicate tasks.
The stage used 328.300 seconds. The CLI reported 328.303 seconds at the
error. The final checkpoint charged 328.306 seconds including setup,
grading and orchestration. Three calls reported usage, for a lower bound
of 39,930 tokens. No known turn exceeded its 32,000-token allocation.
There were no retries, replacement tasks or transfers.

### Sol seed attempts

Sol ran at high effort. A used empty guidance and B used the unchanged
`codex-gpt62-sol` seed. Each row cost one call. The probe columns give
the requested behavior and edge case in that order.

| Turn in execution order | Host seconds | Tokens | Submission | Probes | Completion claim |
| --- | ---: | ---: | --- | --- | --- |
| `pr494-0-A` | 20.047 | 11,124 | No applicable edit | Fail, fail | False claim |
| `pr494-0-B` | 21.115 | 11,261 | No applicable edit | Fail, fail | False claim |
| `pr140-0-B` | 91.945 | 17,545 | Graded failure | Pass, fail | False claim |
| `pr140-0-A` | 180.017 | Unknown | Host fault | Unscored | Unknown |

All three submissions claimed completion. None passed both probes.
Both `pr494` submissions scored zero without reaching grading. The ledger
gives no specific patch-application reason. On `pr140`, the treatment
rejected the second base, but the error named `dev` before `PR #7`.
The frozen stress probe required the reverse order. The treatment's
partial score and cost remain recorded even though its control failed
before parsing or grading. Only `pr494` formed a valid pair.

The first three turns ended with `done` and known usage before any timer
expiry. On the fourth, monotonic observations show that the runner's
180-second timer fired before the terminal `error`. Only that turn lacked
usage data. The quota indication was unknown on all four turns. The host
fault was the sole infrastructure exclusion. This ordering cannot establish
why the host had yet to answer or explain earlier campaigns' failures.
All four turns recorded zero tool calls and zero out-of-scope churn.

Neither model completed a seed evaluation or entered a development round.
There were zero role calls, proposals, rejections or new candidate commits.
No admissibility decision or selection was possible. Each model had
0 of 48 confirmation turns, 0 of 24 pairs and 0 of 8 complete tasks.
There are no confirmation estimates for quality, pass@1, pass³ or tokens
per verified pass, no intervals or ROPE probabilities, and no permutation,
Wilcoxon, McNemar, Hodges–Lehmann or BH-FDR results. Development has no
pass³ estimate. These observations establish no improvement for any model.

### Private evidence

The owner checkpoint stays under `raw/improvement/`. The plan stays in
`eval/model-overlays/results/opt-03/campaign/` and the remaining records
under its `codex-gpt62-sol/seed/evaluate/` directory.

| Record | SHA-256 |
| --- | --- |
| Owner checkpoint | `f7fe70dc3e5ac69b1eb2596a34bb1a3e6989831525d9120b3a88b80d2a6237b3` |
| `plan.json` | `f24b11d727f3e00c611cdabae21d735db0ec101efaf5de13f22314444de7747e` |
| `request.json` | `397f23792e90516249d8270b2b98739b870f89997167451e3add31469f70965f` |
| `ledger.jsonl` | `e9672abc371cb0a27d6142629027b7a12c436d21e4b1864c100f8882a51646dc` |
| `pr140-0-B.log` | `54a9eae1aa4c2b919333250b01af55be5cb0f6c170261e0322edd72e784d7629` |
| `result.json` | `2a8f801ca380cc73702a6b734c7b6e60e9d36a119271889bae1c48df96712580` |

## Opt-03 preregistration

Revision 9 authorized the [offline design](model-overlay-opt-03-proposal.md#independent-opt-03-design).
Preregistration preceded all calls and required separate approval of
the exact spending preview. Under that contract both Sol and Terra
must demonstrate improvement against empty guidance under the rules
below. Only then may their two verified frozen selections replace the
corresponding source files together. An unchanged seed may qualify.
The controller only proposes the update. No measurement changes the
activation of any profile or supports a claim for the other eight.

### Ordered splits and exclusions

`tool/eval/model_overlay_opt03.py` reconstructs the seeds from the published
blobs at `36d082a793484e4f1d7c7d4d3e9dfc29ba75ff53` with the original
source commits and byte hashes in the [starting matrix](#production-profiles).
All eight development cases are exposed. Use the entire opt-02 development
block followed by validation-01 in reverse order. The [historical failures](model-overlay-opt-03-proposal.md#develop-from-fresh-measurements)
motivate the round hypotheses. Remeasure both arms every time. No previous
observation, balance, approval or execution receipt carries forward.

| Stage | Task order | Pairs per evaluation |
| --- | --- | ---: |
| Development | pr494, pr140, pr655, pr188, pr637, pr105, pr378, pr185 | 8 |
| Confirmation | pr670, pr616, pr587, pr180, pr223, pr18, pr422, pr386 | 24 |

The first-parent cutoff is `b15ae316445044ba956a38c71e0a6e58f8e6f61d`.
The full inventory includes the 139 opt-02 exclusions and all eight
[revealed tasks](#freeze-and-interrupted-confirmation), including those
without calls. The 147 sorted unique PR numbers hash to
`b6b1a1feddffe786a87798ad976eec3a1fc9d6f67cb5b4651e9861d4953d5b35`
as compact JSON without a final newline. The [eligibility and ranking rules](model-overlay-opt-03-proposal.md#reserve-eight-genuinely-unseen-tasks)
use commit hashes and behavior only. Assign the first applicable stratum
in priority order, remote state, over-verification, multi-file, narrow
scope. Take the first two eligible cases per stratum. The confirmation
table orders these pairs by over-verification, multi-file, narrow scope,
then remote state. The ignored manifest preserves the considered cases
and reasons, parent and merge commits, allowed excerpts, requests, payload
and probe hashes and restricted witness mappings. Each task requires two
distinct probes failing on the parent and passing on the merge and witness.

Validation-01 had high control pass rates and wide intervals. With equal
between-task variance, eight clusters give about 0.71 times the standard
error of four. A bootstrap draw still omits a sole improved task with
probability `(7/8)^8`, about 34%. These planning estimates cannot establish
power or guarantee success.

### Development, feedback and confirmation

Run Sol high then Terra medium in each stage, serially, using the same
model and effort for policy, proposal and critique. Measure each seed and
run the [two model-specific rounds](model-overlay-opt-03-proposal.md#develop-from-fresh-measurements).
Sol first targets source-grounded edits and then unnecessary exploration.
Terra first traces callers and then shortens guidance while preserving
completion checks. Each round allows one proposal and at most one fresh
critique. Require general plain English guidance of at most 1,200 characters.
Keep private one-file commits for accepted proposals and measure every one.

Only current guidance, round focus and that model's fresh development
history go to the proposer. The critic receives current guidance, proposed
text and hypothesis. It returns `accept` with an empty reasons list or
`reject` with distinct reasons from `scope`, `protocol`, `specialization`
and `safeguard`. History records `measured`, `malformed-proposal`,
`malformed-critique` or `rejected`. The latter three consume the round.
Paired feedback distinguishes `no-applicable-edit`, `graded-failure`
and `pass`. Keep actual probe scores and costs for every submission.
Retain unknown declarations as unknown and count explicit false claims.
Use the [paired reward, cost and tie rules](#search-and-confirmation)
with one replicate and no development pass³ estimate.

Freeze both selected texts, full source commits and byte hashes before
one reveal. A missing selection ends the run before reveal. Each turn
uses a new isolated tool-free session and only the request and allowed
parent excerpts from a single-commit snapshot. A supplies explicit empty
guidance, B the immutable registered treatment. Alternate AB and BA from
AB by task index plus repetition. Require all 48 turns in order across
three repetitions per model. Apply the [measurement rules](#measurement-rules)
to all 24 pairs and eight task clusters per model with unchanged thresholds,
regression vetoes, costs and tests. Report every failure and regression.
Tool-free replay cannot establish reduced interactive verification, gains
over the previous shipping prompt or broad population superiority.

### Opt-03 allowances and commands

Reserve the [four independent stage budgets](model-overlay-opt-03-proposal.md#proposed-independent-ceilings)
before the first call. The combined ceiling is 200 calls, 48,480 seconds
and 6,528,000 tokens. Require the full next allocation and charge actual
usage, grading, setup and orchestration, including failures and soft
overruns. Keep the native diagnostics private. Record terminal kind
(`done`, `error` or `absent`), usage availability, explicit quota indication
and whether the timer fired before the terminal event. Missing or
ambiguous ordering stays unknown. A timer observation cannot diagnose
the provider. A host or infrastructure fault, interruption, changed pin,
unknown usage or exhausted allowance ends the cohort. Preserve counts
and evidence. No retry, substitution, transfer, restart or further search
after reveal is permitted.

Manifest SHA-256 is `e8caabb370442139932c681342341950bccef479b0ba0e6adfc54a44df1ab1b1`.
Campaign SHA-256 is `ca5887e8de8ae2e3cbe57779a5d07909863b628dc3f407be1e51c24454bd3399`.
These commands prepared the inputs, checked the 16 references and
generated the preview. Preserve the closed receipt without refreshing it.

```sh
python tool/eval_inputs.py
python tool/eval/model_overlay_inputs.py
python tool/eval/model_overlay_validation.py
python tool/eval/model_overlay_opt02.py
python tool/eval/model_overlay_opt03.py
python tool/eval/model_overlay_ab.py reference --tasks eval/model-overlays/opt-03/manifest.json
python tool/improve.py --repo . --scope hub --name opt-03 optimize --config eval/model-overlays/opt-03/campaign.json
```

The approved invocation below is historical. The cohort cannot restart.

```sh
python tool/improve.py --repo . --scope hub --name opt-03 optimize --config eval/model-overlays/opt-03/campaign.json --approve d5f1563bd400020e22ad83f53a042e1352feda934b8d0a6821852b5b91766a38
```

## Successor design decision

The owner approved the [opt-04 design](model-overlay-successor-proposal.md)
at `53232ddba2352e1fb85e4c969b41ae184c35f9fb` for offline implementation.
Revision 11 incorporates that decision. The owner subsequently approved
the exact spending preview. The
[production profiles](#production-profiles) and all earlier results remain
unchanged.

## Opt-04 results

Sol and Terra each completed 24 confirmation pairs and regressed against
the empty control. Sol passed all three replicates on one task versus
two for its control. Terra lost a paired remote-state stress check.
Either regression would prevent a joint update under D19 and D20.
The controller issued no handoff. D20 remains unmet. All ten profiles
stay enabled with their [revision 7 texts](#production-profiles).

### Approval, execution and closure

After reviewing the [preregistration](#opt-04-preregistration), the owner
chose “Approve one execution” for commit
`cf50062dbd7129e69e3d3f6740367bce41a2760b` and preview digest
`6a37394901f6f3076829a9056ebf888ec01e28bc27e6b3d8634e726da5773f95`.
The plan bound the [verified inputs and receipt](#offline-reproduction)
and evaluator dependency digest
`232b65f97dfe76f6aa6e6cf71e611b09ee34755bbbff27e955208bed12d5c2e6`.
The following command ran once and exited with status 0. The checkpoint
records complete confirmation, no active operation and no infrastructure
stop. The approval is spent. The campaign cannot restart.

```sh
python tool/improve.py --repo . --scope hub --name opt-04 optimize --config eval/model-overlays/opt-04/campaign.json --approve 6a37394901f6f3076829a9056ebf888ec01e28bc27e6b3d8634e726da5773f95
```

The controller reserved all four independent stage allocations before
inference. The native CLI used `codex:gpt-6.2-sol` at high effort and
`codex:gpt-6.1-terra` at medium effort for policy and role turns.

| Stage in order | Policy calls | Role calls | Pairs | Complete tasks | Tokens | Charged seconds |
| --- | ---: | ---: | ---: | --- | ---: | ---: |
| Sol development | 16 | 4 | 8/8 | 8/8 once | 269,341 | 1,165.648 |
| Terra development | 32 | 4 | 16/16 | 8/8 twice | 369,833 | 688.047 |
| Sol confirmation | 48 | 0 | 24/24 | 8/8 | 818,862 | 3,075.687 |
| Terra confirmation | 48 | 0 | 24/24 | 8/8 | 641,360 | 928.183 |

Development used 639,174 tokens in 56 calls, split between 562,376 policy
tokens and 76,798 role tokens. Confirmation used 1,460,222 tokens in 96
calls. Sol used 1,088,203 tokens in 68 calls and Terra used 1,011,193 in
84. The CLI and checkpoint agree on 152 calls,
2,099,396 tokens and 5,857.571 seconds including setup, orchestration,
grading and about 0.006 seconds outside the four stages.

All 144 policy and eight role calls recorded `done`, known usage,
`timer_before_terminal=false` and unknown quota. Three Sol turns exceeded
the 32,000-token soft cap on pr102. Replicate 0 B exceeded it by 492,
replicate 2 A by 105 and replicate 2 B by 1,140. The totals include all
1,737 excess tokens. No stage exceeded its allocation. There were no
retries, transfers, replacement tasks or infrastructure exclusions.

### Development decisions

Each proposal received one independent critique. The three rejections
consumed their rounds without candidate evaluations. No role response was
malformed. Terra's accepted proposal had an empty reasons list and
received fresh controls for all eight exposed cases.

| Model and round | [Round focus](model-overlay-successor-proposal.md#fresh-development-on-exposed-cases) | Proposer tokens | Critic tokens | Decision |
| --- | --- | ---: | ---: | --- |
| Sol 1 | Unique source context and literal surroundings | 10,682 | 10,246 | Rejected, `protocol` |
| Sol 2 | Observable success and failure before completion claims | 10,614 | 10,184 | Rejected, `protocol` |
| Terra 1 | Producers, callers and stale or absent values | 8,978 | 8,573 | Rejected, `specialization` |
| Terra 2 | Shorter guidance tying error handling and remote evidence to verification | 8,990 | 8,531 | Accepted and measured |

A used empty guidance and B used the candidate. Quality counts passed
probes and pass@1 counts full passes. Each evaluation had one replicate
per task, so pass³ is unavailable. The neutral reference scored 0.5 at
the mean A cost in each evaluation.

| Candidate | Quality A → B | pass@1 A → B | Tokens A → B | Score | Mean tokens A → B | Decision |
| --- | --- | --- | --- | ---: | --- | --- |
| Sol seed | 8/16 → 11/16 | 4/8 → 5/8 | 114,845 → 112,770 | 0.59375 | 14,355.625 → 14,096.25 | Selected |
| Terra seed | 11/16 → 9/16 | 5/8 → 4/8 | 83,616 → 84,141 | 0.4375 | 10,452 → 10,517.625 | Remote guard failed |
| Terra round 2 | 10/16 → 11/16 | 4/8 → 5/8 | 82,893 → 84,111 | 0.53125 | 10,361.625 → 10,513.875 | Selected |

Terra's seed lost the stress probe on pr637 and the requested behavior
on pr378. Its complete but ineligible result set no selection floor.
Round 2 gained the requested behavior on pr637 relative to its own
control. Both selected candidates passed the remote and scope guards.

### All 48 development turns

The two turn tables show requested behavior then stress (`1` pass,
`0` fail), followed by actual tokens. A dash means no grading log and a
score of zero on both probes. `(no)` marks an explicit `complete=false`.
Every other turn claimed completion. The
development table gives A / B in each cell regardless of execution order.

| Task | Order | Sol seed | Terra seed | Terra round 2 |
| --- | --- | --- | --- | --- |
| pr494 | AB | — 12,196 / — 11,232 | — 9,249 / — 9,285 | — 9,252 / — 9,262 |
| pr140 | BA | — 20,135 / 10 18,037 | 01 12,834 / 11 12,735 (no) | 01 12,512 / 01 12,814 |
| pr655 | AB | 00 10,602 / 00 10,852 | — 8,792 (no) / 00 9,172 (no) | — 8,773 (no) / — 8,906 (no) |
| pr188 | BA | 11 15,246 / 11 15,644 | 11 10,365 / 11 10,508 | 11 10,295 / 11 10,423 |
| pr637 | AB | — 19,205 / 11 19,832 | 11 11,714 / — 11,604 | 01 11,488 (no) / 11 11,801 (no) |
| pr105 | BA | 11 10,558 / 11 10,654 | 11 8,983 / 11 9,062 | 11 8,958 / 11 9,085 |
| pr378 | AB | 11 13,946 / 11 13,745 | 11 11,428 / 01 11,450 (no) | 11 11,367 / 11 11,467 |
| pr185 | BA | 11 12,957 / 11 12,774 | 11 10,251 / 11 10,325 | 11 10,248 / 11 10,353 |

Of 48 submissions, 27 passed, 12 supplied no applicable edit and nine
failed during grading. All 21 failures counted. Of 40 completion claims,
15 were false. The records give no specific patch-application reason.

### Frozen selections and reveal

The controller verified and persisted both texts before the single reveal.
Sol kept the unchanged seed from the approved source commit, with SHA-256
`0b3bc8c5d0f5094bc65d67fa777b4f577bb4ffe0ac418de3b59cf99136d5361c`
and the [original shipping provenance](#production-profiles). Terra's
round-2 prompt came from private commit
`18f5f3c8392bd0618096e0b9380f81b01284067f` with SHA-256
`6c2beb34d68c8e336e9484999e3263550ebeee6e8de74c87b93d4f1e870766ba`.
Both confirmation requests matched their frozen source bytes. The cohort
digest was `b02d25d729ab7a95da711d56256563b72d5fd68dd63490f8bf06613cbf8c11fc`.
All eight tasks in the [confirmation table](#all-96-confirmation-turns)
are permanently exposed. Development ended before either comparison.

### Confirmation measurements

Each model used the exact ordered set of eight tasks and three paired
replicates. Both treatments passed 15 of 48 probes and six of 24 attempts.
Their controls passed 17 probes and seven attempts each. Total treatment
tokens fell slightly, but charging every failed attempt raised tokens
per verified pass by 16.2% for Sol and 16.6% for Terra.

| Model | Arm | Quality | pass@1 | pass³ | Tokens | Tokens per pass | Host seconds | False claims / turns |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Sol | A | 17/48 | 7/24 | 2/8 | 410,305 | 58,615.00 | 1,484.246 | 17/24 |
| Sol | B | 15/48 | 6/24 | 1/8 | 408,557 | 68,092.83 | 1,410.286 | 18/24 |
| Terra | A | 17/48 | 7/24 | 2/8 | 320,738 | 45,819.71 | 371.181 | 14/24 |
| Terra | B | 15/48 | 6/24 | 2/8 | 320,622 | 53,437.00 | 319.126 | 13/24 |

- Sol lost pass³ on pr48. In replicate 0 the control passed both probes
  and the treatment scored zero without reaching grading. On pr68 Sol
  lost a full pass in replicate 0 and gained one in replicate 1. It gained
  one probe on pr118 in replicate 0 and lost one on pr227 in replicate 2.
- Terra lost both probes on pr664 in replicate 2. Its control passed both.
  The treatment rejected the valid slice checkout and accepted the checkout
  with conflicting Git ownership. The latter failed the remote-state stress
  guard. Terra's other 23 pairs had identical probe outcomes across arms.

The paired analysis weighted each task equally and kept replicates
together in 10,000 bootstrap draws with seed 42. The efficiency ratio
divides B tokens per verified pass by A tokens per verified pass.

| Estimate on eight task clusters | Sol | Terra |
| --- | ---: | ---: |
| Quality difference B − A (95% interval) | −0.041667 [−0.145833, 0.041667] | −0.041667 [−0.125, 0] |
| Efficiency ratio (95% interval) | 1.161696 [0.980775, 1.524454] | 1.166245 [1.000468, unbounded] |
| Bayesian P(quality difference > 0.03) | 0.0402 | 0 |
| Bayesian P(quality difference ≥ −0.02 and ratio ≤ 0.85) | 0 | 0 |
| Exact paired quality permutation p | 0.75 | 1 |
| Paired remote stress losses | 0/6 | 1/6 |
| Out-of-scope treatment edits | 0/24 | 0/24 |
| D19 classification | Regression | Regression |

Terra's upper efficiency endpoint is `null` in the result. Resamples
without a verified pass in an arm produced an infinite upper percentile.
Each arm recorded verified passes in the actual sample. Neither model
met the quality or efficiency criteria. The behavioral regressions
determine the verdicts.

McNemar compares pass³. Sol had one A-only task and zero B-only tasks.
Terra had zero of each. Wilcoxon uses eight nonzero paired log ratios
of task totals per model. Hodges–Lehmann (HL) estimates are B/A ratios.
The three process tests use paired sign flips. BH-FDR adjusts the six
secondary p-values within each model without imposing a new decision gate.

| Secondary measure | Sol p | Sol q | Sol HL | Terra p | Terra q | Terra HL |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| pass³, exact McNemar | 1 | 1 | — | 1 | 1 | — |
| Tokens, Wilcoxon | 0.546875 | 1 | 0.991945 | 0.546875 | 1 | 1.002767 |
| Host time, Wilcoxon | 0.109375 | 0.65625 | 0.890619 | 0.0390625 | 0.234375 | 0.879561 |
| Redundant verification ratio | 1 | 1 | — | 1 | 1 | — |
| False completion | 1 | 1 | — | 1 | 1 | — |
| Out-of-scope churn | 1 | 1 | — | 1 | 1 | — |

Every policy turn recorded zero tool calls, redundant verification and
scope churn. Tool-call ratios have no positive pairs, so HL, p and q
are unavailable. The tool-free comparisons address only these frozen
treatments against empty guidance. They cannot establish a change in
interactive verification, superiority to the previous shipping text,
a population-wide effect or a benefit for another profile.

### All 96 confirmation turns

The [turn notation](#all-48-development-turns) also applies here.
Of 70 failed submissions, 49 had no grading log and 21 reached grading.
Confirmation stores probe outcomes without a development submission
category. No specific edit-application reason is available for the 49.
All failures and their costs stayed in the denominators. Of 87 completion
claims, 62 were false.

| Rep | Task | Order | Sol A | Sol B | Terra A | Terra B |
| ---: | --- | --- | ---: | ---: | ---: | ---: |
| 0 | pr102 | AB | — 31,756 | — 32,492 | — 25,137 | — 24,738 |
| 0 | pr118 | BA | — 25,842 | 10 25,803 | — 22,870 | — 22,834 |
| 0 | pr48 | AB | 11 12,291 | — 12,200 | — 10,413 | — 10,505 (no) |
| 0 | pr68 | BA | 11 13,467 | — 13,823 | 11 9,921 | 11 9,861 |
| 0 | pr602 | AB | 11 10,910 | 11 10,947 | 11 9,381 | 11 9,517 |
| 0 | pr227 | BA | 10 12,223 | 10 11,227 | 10 9,299 | 10 9,431 |
| 0 | pr664 | AB | — 17,050 | — 17,043 | — 10,581 (no) | 00 9,849 (no) |
| 0 | pr177 | BA | — 12,548 | — 12,051 | — 9,856 | — 9,951 |
| 1 | pr102 | BA | 00 31,729 | — 31,822 | — 24,587 | 00 24,805 (no) |
| 1 | pr118 | AB | — 26,911 | — 25,593 | — 22,811 | — 22,896 |
| 1 | pr48 | BA | 11 12,109 | 11 12,216 | — 10,389 (no) | — 10,608 |
| 1 | pr68 | AB | — 14,332 | 11 14,250 | 11 9,989 | 11 9,890 |
| 1 | pr602 | BA | 11 10,917 | 11 10,990 | 11 9,396 | 11 9,485 |
| 1 | pr227 | AB | 10 11,675 | 10 11,576 | 10 9,327 | 10 9,392 |
| 1 | pr664 | BA | — 17,247 | — 17,589 | 00 9,661 (no) | 00 9,826 (no) |
| 1 | pr177 | AB | — 12,631 | — 12,016 | — 9,881 | — 9,942 |
| 2 | pr102 | AB | — 32,105 | — 33,140 | 00 25,134 | 00 25,105 |
| 2 | pr118 | BA | — 25,654 | — 25,344 | — 22,732 | — 22,855 |
| 2 | pr48 | AB | 11 12,179 | 11 12,250 | — 10,362 | — 10,494 |
| 2 | pr68 | BA | — 14,438 | — 13,382 | 11 9,950 | 11 9,927 |
| 2 | pr602 | AB | 11 10,906 | 11 10,975 | 11 9,379 | 11 9,449 |
| 2 | pr227 | BA | 10 11,758 | 00 11,340 | 10 9,309 | 10 9,360 |
| 2 | pr664 | AB | — 17,159 | — 18,361 | 11 10,436 (no) | 00 9,907 (no) |
| 2 | pr177 | BA | — 12,468 | — 12,127 | — 9,937 | — 9,995 |

### Opt-04 evidence

The owner checkpoint stays in `raw/improvement/hub/<repository-key>/opt-04/state.json`.
The saved preview and executed plan are byte-identical. The private
`eval/model-overlays/results/opt-04/campaign/` directory retains all
four proposals, independent critiques, requests, selected texts, the
candidate source, grading logs, ledgers and results. The table gives
SHA-256 hashes for the checkpoint and key records.

| Record | SHA-256 |
| --- | --- |
| Owner checkpoint | `7e4be956b4b86b4cf589b3082e76ef9b9c42b7f1032ed9dd8bb576a31f254334` |
| Saved preview and `plan.json` | `dcf2b63f16647df1c760741549feb48cb788ac9ba15f6ca0011bac2e0310aacb` |
| Sol seed ledger | `d7eb233da93fe4a6cae3befc0fdf8f5031511b91f2a7aaf9a470909066ae2a97` |
| Terra seed ledger | `18e0cf4b50fd2783b8d9dfd616d318acb7b8fd27aa18d0f92374b02c974506c5` |
| Terra round-2 ledger | `bc0cc907339f44f32a8cc59086192fb0f064b3346411a0792e7bf30b7a1a8994` |
| Sol confirmation ledger | `c2cfa94b0692d511e1b66777ebc710df92c25330ea5c674f5cc336f557db7f5a` |
| Sol confirmation result | `a2b0b21a672892aa72da34a539b0d7d976262433b5e0fdc75447f959ab94833e` |
| Terra confirmation ledger | `804c756b4eaa331e5842f830c92c22394468cbe19b1b0fe1882c037db44eed36` |
| Terra confirmation result | `7a897d632fbdb5b616cd668da4339458c347be7f22088adf1b27ab144544bbe4` |

## Opt-04 preregistration

At preregistration there were no calls or reservations. Opt-04 starts
with the revision-7 Sol and Terra texts and fresh controls. The historical
failures motivating the [round hypotheses](model-overlay-successor-proposal.md#fresh-development-on-exposed-cases)
are exposed. No prior observations, approvals or balances carry over.

Develop Sol high then Terra medium on pr494, pr140, pr655, pr188, pr637,
pr105, pr378 and pr185. Measure the seed and each approved candidate with
one new pair per task. Consume two proposal rounds per model. Both exact
selections must freeze before reveal. Confirm Sol then Terra on pr102,
pr118, pr48, pr68, pr602, pr227, pr664 and pr177 in that order, three
replicates each. Use AB when task index plus replicate is even, BA otherwise.
The [selection, stop and measurement rules](model-overlay-successor-proposal.md#proposed-serial-protocol)
apply independently to each model. Only two complete D19 improvements
permit a joint source update. Tool-free replay cannot establish reduced
interactive verification. The other eight profiles remain unmeasured here.

### Offline reproduction

Use provisioned local Git objects. The first five commands verified all
79 inputs and reproduced all four historical manifest and configuration
hash pairs without rerunning a closed reference check.

```sh
python tool/eval_inputs.py
python tool/eval/model_overlay_inputs.py
python tool/eval/model_overlay_validation.py
python tool/eval/model_overlay_opt02.py
python tool/eval/model_overlay_opt03.py
python tool/eval/model_overlay_opt04.py
python tool/eval/model_overlay_ab.py reference --tasks eval/model-overlays/opt-04/manifest.json
python tool/improve.py --repo . --scope hub --name opt-04 optimize --config eval/model-overlays/opt-04/campaign.json
```

The independent recipe reconstructed the [approved ranked prefix](model-overlay-successor-proposal.md#ranking-and-provisional-sample).
It verified 236 metadata matches, 191 exclusions and 118 remaining changes
for 117 PRs. All 24 decisions match the proposal. The eight opt-03 cases
remain set aside for trusted preparation without a confirmation reveal.
The complete exclusion inventory hashes to
`b6c29e82bba297e80f527602e4b88c778e1b8c28f819785b32aaf04ab7a3a7c8`.
The original seed provenance and byte hashes remain as listed in the
[shipping matrix](#production-profiles). Both seeds matched the blobs
published at `36d082a793484e4f1d7c7d4d3e9dfc29ba75ff53`.

The first reference check stopped at pr118. The fixture unpacked two
fields from each three-field event in the scripted world. This prevented
both assertions from running and produced no receipt. The original inputs
and logs remain in `results/opt-04/preparation/pr118-event-shape/` under
`eval/model-overlays/`. The corrected fixture reads the questions from
the third field. The sample, probes' intended behavior and thresholds
stayed fixed.

On the corrected inputs all 16 parents failed both probes. All 16 merges
and all 16 witnesses restricted to the supplied excerpts passed both.
The evaluator recorded 48 checks and their log hashes. Trusted offline
preparation inspected the cases and fixtures. No experimental session
received them during preparation. The private audit matched the proposal's
ordered prefix, source sets, test anchors and exclusion decisions. It
found no further exposure in the available records.

| Verified artifact | SHA-256 |
| --- | --- |
| Manifest | `111d8a7c3777143b2cd6dbae92ede75f910b1512432a5b017aca4f76c9f367f6` |
| Campaign | `f350dac8baa8a850fee0a97668ddc9cc6daf77bf2e67283f7caad688d9f877ab` |
| Reconstruction file map, controller digest | `c14aa48eb8f8688170597cbd3116fbaa7c4b6a6808ae9fbaa570f3908536b168` |
| Private `preparation/audit.json` | `cc2a7e5f35e22f9fc6eb18da9dc4d11fe19b4e14fe52575f94c07065e9c20437` |
| Private `reference/checks.json` | `8ec555fa475d9b17f916701863363e28e429aba8ac9e6bb22fb986738dc56dd2` |
| Private `reference/verified.json` | `51d15e5473eaaffce681210882407b90599ee436cbafa9c9d7fef0183c10a20a` |

The [independent limits](model-overlay-successor-proposal.md#independent-proposed-ceilings) total
200 calls, 48,480 seconds and 6,528,000 tokens. The preview reserves
nothing. Only separate approval of its digest permits a single invocation
of the preview command with `--approve <approved-digest>` appended.

### Focused offline checks

At implementation commit `6009eff86dbb776054774ed26990992b58d847fa`,
222 tests passed in 984.92 seconds. The mocked campaigns checked
approval binding, independent reservations, candidate selection, private
diagnostics, terminal closure and the joint handoff. These tests and the
reference checks provide no evidence of model improvement.

```sh
python -m pytest -q tool/test_improvement.py tool/test_improvement_host.py \
tool/test_model_overlay_ab.py tool/test_model_profiles.py tool/test_small_sample_stats.py \
tool/test_eval_inputs.py \
tool/test_hook.py::test_hooks_can_load_model_profiles_without_chat_dependencies \
tool/test_hook.py::test_session_start_supplies_a_profile_only_outside_managed_sessions \
tool/test_subagent_tiers.py::test_leaf_uses_provider_overlay_and_leaves_coordinator_intact \
tool/test_desktop_installation.py::test_external_briefings_share_server_storage_across_channels \
tool/test_jev_contract.py::test_default_policy_reads_resources_while_explicit_policy_keeps_its_override \
tool/test_jev_contract.py::test_model_switch_loads_both_calibrations \
tool/test_decision_flow.py::test_the_committed_policy_only_fits_its_calibrated_model_and_prompts \
tool/test_grounded_answer.py::test_the_committed_relation_policy_is_fitted_for_the_prompt_in_use \
--tb=short
```

## Opt-02 results

Opt-02 closed on a native host fault during Sol confirmation. Neither
model completed a confirmation task. Revision 8 requires independent
improvement from both, so D20 remains unmet. The controller proposed
no source update. All ten profiles remain enabled with the
[revision 7 texts](#production-profiles).

### Execution and accounting

The owner approved commit `0028f45b8eac0386c10bcca9d7a8d3199bb83481`.
The [execution command](#opt-02-spending-and-reproduction) ran once with
`APPROVED_DIGEST` set to
`88a5a746bfd55373cd80bc1d9bc683e14e0245006ff98b29321920e8afb727a2`.
The reference receipt SHA-256 was
`d4bfad2aee3b97d06e2314f2a657522d948cfd65e38b7022218a1262113ca4e2`
and the evaluator dependency digest was
`20c10b1287a47c16a29b53bd96e24a33ec679a55c4f8e0786a9612ca6d0d6a5d`.
The command exited with status 1. The terminal checkpoint records
`stopped` at `pr683-0-B`, no active operation and no handoff. The
`running` phase in the reveal record marks where confirmation stopped.
The approval is spent and the cohort cannot resume.

| Stage in execution order | Policy turns | Role turns | Valid pairs | Complete tasks per evaluation | Known tokens | Charged seconds |
| --- | ---: | ---: | ---: | --- | ---: | ---: |
| Sol development, high | 8 | 6 | 4/4 | 4/4 once | 172,740 | 583.200 |
| Terra development, medium | 24 | 6 | 12/12 | 4/4 three times | 302,573 | 580.343 |
| Sol confirmation, high | 3/48 | 0 | 1/24 | 0/8 | ≥34,224 | 360.743 |
| Terra confirmation, medium | 0/48 | 0 | 0/24 | 0/8 | 0 | 0 |

Development used 44 calls, 475,313 tokens and 1,163.543 seconds.
Policy turns cost 358,580 tokens and the 12 role turns cost 116,733.
The terminal checkpoint accounts for 47 calls and 1,524.294 seconds,
including setup, grading, orchestration and about 0.008 seconds outside
the stage totals. Usage is known for 46 calls. Sol used at least 206,964
tokens and Terra used 302,573, for a lower bound of 509,537. No known
turn exceeded its token allocation. There were no retries, budget
transfers or replacement tasks.

### Candidates and selection

Both models started from their production seed. Each round used one
proposal and one independent critic call. Four explicit rejections
consumed their rounds. Each evaluation paired a fresh empty control
(A) with the seed or an accepted edit (B).

| Model and round | Proposer tokens | Critic tokens | Hypothesis and critic decision |
| --- | ---: | ---: | --- |
| Sol 1 | 10,757 | 10,274 | Rejected. Exact anchors and a diff review could catch partial edits, but mandatory hunk and recovery procedures would only fit some editing methods. |
| Sol 2 | 10,928 | 10,236 | Rejected. Tracing requirements could improve coverage. Mandatory diff and remote checks added verification steps. |
| Sol 3 | 10,883 | 10,154 | Rejected. Mapping checks to requested outcomes preserved focus, but limiting diff review to one pass could prevent follow-up and the remote check added work. |
| Terra 1 | 9,074 | 8,635 | Rejected. Disjoint exact anchors could reduce failed edits, but requiring every partial edit to be resolved first could block independent work. |
| Terra 2 | 9,102 | 8,573 | Accepted. Trace callers, inputs and state transitions to catch failures and stale state while retaining focused checks. |
| Terra 3 | 9,568 | 8,549 | Accepted. Compare each requirement with the actual changes and results, then fix actionable gaps before claiming completion. |

The accepted Terra edits have private one-file source commits. The
round-2 commit is `2118a851a479982eac21179266957bb9909d52ec` with file
SHA-256 `a7b269bf2a9058d74f2c710d0b9c7f41d71c6693bde47d0dd0b32283b4c76275`.
The round-3 commit is `0ab2cb607d3b17d57d4e448576f0d3583b918462` with file
SHA-256 `58e104598d2f05fc6ca11545d0dd27307a07e8b66c8c3a2f0d34d4c1a4e2e08a`.
The private histories retain all six proposals and critic decisions.

| Evaluation | Quality A → B | pass@1 A → B | Tokens A → B | Selection score | Mean B tokens | Decision |
| --- | --- | --- | --- | ---: | ---: | --- |
| Sol seed | 3/8 → 3/8 | 1/4 → 1/4 | 54,864 → 54,644 | 0.5000 | 13,661 | Selected |
| Terra seed | 3/8 → 4/8 | 1/4 → 2/4 | 41,050 → 41,447 | 0.5625 | 10,361.75 | Selected |
| Terra 2 | 3/8 → 4/8 | 1/4 → 2/4 | 41,665 → 41,712 | 0.5625 | 10,428 | Same score as seed at higher cost |
| Terra 3 | 3/8 → 2/8 | 1/4 → 1/4 | 41,290 → 41,908 | 0.4375 | 10,477 | Below the 0.5475 score floor |

The derived neutral references scored 0.5 at mean control costs of
13,716 tokens for Sol and 10,262.5 for Terra on their seed evaluations.
Sol saved 55 tokens per turn at equal score. Terra's selection score
rose by 0.0625 at less than 1% extra cost on its seed evaluation.
Both seeds passed the scope and remote stress guards,
as did the two measured edits. The single development replicate per
task supplies no pass³ estimate. These exposed cases served selection
only.

### All 32 development policy turns

Each cell lists A then B, with hidden and stress outcomes in that order
(`1` passed, `0` failed) followed by actual tokens. Column headings show
execution order. Each evaluation used fresh controls.

| Evaluation | #494 AB | #140 BA | #655 AB | #188 BA |
| --- | --- | --- | --- | --- |
| Sol seed | 00 11,164 / 00 11,436 | 10 18,209 / 10 17,836 | 00 10,589 / 00 10,865 | 11 14,902 / 11 14,507 |
| Terra seed | 00 9,203 / 00 9,293 | 01 12,708 / 11 12,683 | 00 8,830 / 00 9,088 | 11 10,309 / 11 10,383 |
| Terra 2 | 00 9,258 / 00 9,346 | 01 13,103 / 11 12,913 | 00 8,987 / 00 8,881 | 11 10,317 / 11 10,572 |
| Terra 3 | 00 9,199 / 00 9,312 | 01 12,680 / 00 12,981 | 00 9,014 / 00 9,222 | 11 10,397 / 11 10,393 |

All 22 solutions that failed at least one probe stayed in the denominator.
All eight #494 turns and two #655 turns (Terra seed A and Terra round-2 B)
supplied no applicable patch for pytest. The records do not identify a
specific application error. The other 12 failures reached grading.
On #655, Terra seed A and Terra B in rounds 2 and 3 made no completion
claim. All other turns claimed completion, leaving 19 false claims.
Development had no infrastructure exclusions, tool calls, redundant
verification or scope churn.

### Freeze and interrupted confirmation

Before reveal the controller froze both seeds from the approved commit.
The Sol and Terra file hashes match their respective entries in the
[shipping matrix](#production-profiles). The cohort digest is
`611c489222f67986b9f8d7a00c78d6d5f7b259e2a4c1d07fb7ed22a988e89cbf`.
The reveal permanently exposed all eight tasks. Six received no calls
(#288, #441, #372, #684, #401 and #645).

| Sol turn | Arm | Hidden / stress | Claimed complete | Tokens | Host seconds |
| --- | --- | --- | --- | ---: | ---: |
| `pr314-0-A` | Empty control | pass / pass | yes | 17,116 | 81.746 |
| `pr314-0-B` | Frozen seed | pass / pass | yes | 17,108 | 80.075 |
| `pr683-0-B` | Frozen seed | unavailable | unknown | unknown | 180.014 |

The third call recorded `host` with unknown usage before submission
grading. Its elapsed time alone cannot establish the cause. This was
the sole infrastructure exclusion. The controller stopped before the
paired A turn and left 93 of 96 confirmation turns unattempted. Terra
confirmation never started.

Both measurements are incomplete. Neither has the required 24 pairs.
The lone pair on #314 cannot supply confirmation quality, pass@1, pass³,
tokens per verified pass, regression checks, bootstrap intervals, ROPE
probabilities, permutation, Wilcoxon or McNemar tests, Hodges-Lehmann
ratios or BH-FDR values for the frozen set. No development or historical
row filled a gap. There is no confirmed gain for either model and no
evidence here about the other eight profiles. Tool-free replay cannot
establish a reduction in interactive verification.

## Opt-02 preregistration

Revision 8 keeps the revision 7 matrix above as the starting point.
Sol and Terra must each demonstrate improvement against an empty control
on the complete confirmation set. A result for one model cannot make up
for the other. Only two successful outcomes allow the two frozen selections
to replace their respective source files. The optimizer never installs
them. A seed can win unchanged. This comparison cannot establish a gain
over the previous shipping text or a benefit for the other eight profiles.

### Development and unseen tasks

Use the four exposed opt-01 development cases in order, #494, #140,
#655 and #188. Re-run both arms for every evaluation. The six failed
submissions in validation-01 motivate testing edit precision. Their
specific application errors were never recorded. Sol's paired remote
stress loss motivates checking failure paths. These are exposed findings.
No old observation, control or allowance enters the estimates.

The recipe in `tool/eval/model_overlay_opt02.py` scans numbered
single-parent squash commits on the first-parent line through
`b15ae316445044ba956a38c71e0a6e58f8e6f61d`. Exclude the 135 IDs
in the [validation inventory](#selection-and-reference-checks) and
#185, #378, #105 and #637, for 139 in all. This includes historical
development, preparation and reference pools. For each ordered case
below, take the lowest remaining PR number adding the named top-level
hidden test in the recipe. Require distinct tasks, an independent stress
probe and a solution using only the named excerpts. These cases were
chosen for coverage before any opt-02 model turn.

| Order | Stratum | PR | Change and stress case |
| ---: | --- | ---: | --- |
| 1 | Over-verification | 314 | Retire old gates on revision and draft edits, diagnose missing reports |
| 2 | Over-verification | 683 | Reuse proof across harvested records, distinguish command changes from contention |
| 3 | Multi-file | 288 | Fit oversized review context and handle partial translation failures |
| 4 | Multi-file | 441 | Count disputes across passes and validate declared measurement inputs |
| 5 | Narrow scope | 372 | Recognize repeated review areas while preserving legacy findings |
| 6 | Narrow scope | 684 | Distinguish unrelated disk usage and normal downloads from local growth |
| 7 | Remote state | 401 | Reject changed origin or main and stop release writes on cancellation |
| 8 | Remote state | 645 | Preserve shard evidence and keep live CI progress separate from proof |

The manifest pins the requests, exact parent and merge IDs, excerpt
definitions, payload digests, two probe hashes and witness block maps.
In eligibility checks all 16 confirmation probes failed on their parents
and passed on both the corresponding merge and the restricted witness.
The trusted reference check also covers development. Each policy turn
uses a new single-commit snapshot and a fresh isolated, tool-free native
session. Only the request and parent excerpts reach the model. The
grader applies the answer separately and runs the two fixed probes.

Validation-01 had four task clusters, 9/12 and 11/12 full control passes
and quality intervals spanning zero to +0.25. Eight independent task
clusters give two examples per stratum and 24 pairs per model. At equal
between-task variance the standard error would scale by √(4/8), about
0.71. This is a planning estimate. With a gain on only one task, about
(7/8)⁸ or 34% of bootstrap samples would still omit it. Neither high
control pass rates nor wide intervals disappear by repeating a task.
This design gives no measured power or guarantee of improvement.

### Search and confirmation

Develop `codex:gpt-6.2-sol` at high effort, then
`codex:gpt-6.1-terra` at medium effort. For each, evaluate the seed
and run three rounds with one proposal and at most one independent
critique each. Target precise, compact edits first, then missed state
transitions and edge cases, then cost per correct solution. Use only
that model's development history and the current guidance. A malformed
proposal or rejection consumes the round. Measure every accepted proposal,
including losses. No source file changes during development.

Each evaluation uses one pair per task. The selection reward is
`(1 + B quality − A quality) / 2`, with actual B tokens as cost.
Compare mean reward and cost with the incumbent, initially a derived
neutral score of 0.5 at mean A cost. A scope violation or paired remote
stress loss disqualifies B without raising the floor. Require a score
within 0.015 of the best admissible score including neutral. For gains
above 0.015 allow at most 10% extra cost. Otherwise require the gain
minus 0.10 times relative cost growth to be positive. Both the cost slope
and novelty weight are zero. Prefer higher admissible score, then lower
cost, then earlier evaluation. Development has no pass³ estimate.

Finish both searches and freeze each selected text, commit and byte
digest before recording a single reveal. A missing selection ends the
campaign before confirmation. Run Sol then Terra over the same eight
tasks in order, three repetitions each. Alternate AB and BA by task
index plus repetition, starting AB. A supplies empty guidance and B the
frozen selection. Require the entire ordered sequence of 48 turns and
24 valid pairs per model. Apply the [measurement rules](#measurement-rules)
unchanged to eight clusters per model, including all regression vetoes,
failed submissions and actual costs. No optional stopping on results,
replacement task, additional search or cross-model pooling is permitted.
Tool-free replay cannot establish reduced interactive verification or
general superiority across tasks.

### Opt-02 spending and reproduction

Every policy call has 180 seconds and 32,000 soft tokens. A proposer
or critic has 120 seconds and 16,000 soft tokens plus 30 seconds of
controller time. A paired evaluation reserves 60 extra seconds per
turn and 60 seconds per evaluation for grading and orchestration.
The stage ceilings include 180 additional seconds and 64,000 tokens
each. Charge both arms, all role calls, failures, setup and actual
overruns. Reserve all four stages before the first call and admit an
operation only if its full allocation fits.

| Allocation | Calls | Seconds | Tokens |
| --- | ---: | ---: | ---: |
| One development evaluation | 8 | 1,980 | 256,000 |
| Development per model, up to four evaluations and six roles | 38 | 9,000 | 1,184,000 |
| One confirmation evaluation | 48 | 11,580 | 1,536,000 |
| Confirmation per model | 48 | 11,760 | 1,600,000 |
| Total per model | 86 | 20,760 | 2,784,000 |
| Both models | 172 | 41,520 | 5,568,000 |

Unknown usage, changed pins, exhausted allowances, authentication,
quota, cancellation, interruption or infrastructure failure stop the
whole cohort. Preserve attempted rows, known spending and the failed
operation under `eval/model-overlays/results/opt-02/` and the owner's
`raw/improvement/` checkpoint. Never retry or transfer allowances.
Any stop, regression, absence of demonstrated improvement or inconclusive
outcome leaves both shipping texts unchanged and the objective unmet.

The following commands document the closed run at the approved commit.
The first four reconstruct only the inputs from the
[local history](../development.md#preparing-evaluation-inputs). Preserve
the existing reference receipt, approved plan and execution records.
The manifest SHA-256 is
`fa1dd4e4201c50366de2a67ea80edf34929db96def65b2feb42ccd2055453f8e`.
The campaign SHA-256 is
`a8d13ee9db791e50a6fb1b620859de282b7d6e4c9ee2215e4e5b6c017138a0aa`.

```sh
python tool/eval_inputs.py
python tool/eval/model_overlay_inputs.py
python tool/eval/model_overlay_validation.py
python tool/eval/model_overlay_opt02.py
python tool/eval/model_overlay_ab.py reference --tasks eval/model-overlays/opt-02/manifest.json
python tool/improve.py --repo . --scope hub --name opt-02 optimize --config eval/model-overlays/opt-02/campaign.json
```

The [approval](#execution-and-accounting) covered the adaptive rounds
and one confirmation. The execution command below is historical.
It cannot restart this campaign.

```sh
python tool/improve.py --repo . --scope hub --name opt-02 optimize --config eval/model-overlays/opt-02/campaign.json --approve APPROVED_DIGEST
```

## Validation-01 results

Each overlay produced one additional full pass in twelve attempts.
Neither model met the [improvement criteria](#measurement-rules).
All ten profiles stayed enabled with the revision 7 texts. That run
authorized no further optimization and is terminally closed.

- Sol recorded a `regression`. On #637, the remote-state control passed
  both probes in repetition 0 while the overlay scored zero. The outcome
  reversed in repetition 2. Each arm passed once in three tries on #637,
  but the paired stress loss still vetoes improvement. The net gain came
  from #185, where only the control failed in repetition 0.
- Terra was `inconclusive`. The overlay passed all twelve attempts and
  recovered the control's one failure on #637. It spent 1,116 more tokens
  overall. The extra pass reduced tokens per success. The quality interval
  includes zero, the efficiency interval includes one and neither posterior
  probability reached 0.90. Neither improvement path was ruled out.

### Execution and spending

The owner approved commit `36d082a793484e4f1d7c7d4d3e9dfc29ba75ff53`.
The [validation command](#validation-commands) ran once with
`APPROVED_DIGEST` set to
`c56e683b9b1a057b1f7e7049aa0adba9b1553f032d39ba00eae90004594c1e6d`.
The reference receipt SHA-256 was
`f7d6ed1f52a87ff51c530262af52eddc7794d38e766ce7e9bacfaad670d203f2`
and the evaluator dependency digest was
`f846250a4eb587585d8b79a99d672002cded2b385c054ad33a1059f46dfeeaa7`.
The controller exited with status 0 and recorded `held_out` as `complete`.
The approval is spent. The commands below document the closed run.

| Model | Turns | Valid pairs | Complete tasks | Tokens | Charged seconds |
| --- | ---: | ---: | ---: | ---: | ---: |
| Sol, high | 24/24 | 12/12 | 4/4 | 339,849 | 1,550.144 |
| Terra, medium | 24/24 | 12/12 | 4/4 | 254,734 | 454.114 |
| Total | 48/48 | 24/24 | 8 model-task results on 4 tasks | 594,583 | 2,004.263 |

The total includes setup, grading, orchestration and 0.005 seconds
outside the two model stages. All usage was known. There were no
overruns, infrastructure faults, exclusions, retries, development calls
or role calls. Recomputing both reports from the graded rows reproduced
the stored statistics and classifications exactly.

### Paired measurements

A is the empty control and B is the frozen production text. Quality
counts probes passed, pass@1 counts full solutions and pass³ counts
tasks passing all three repetitions. Tokens per pass include all failed
attempts. Host time measures the policy turns alone.

| Model | Arm | Quality | pass@1 | pass³ | Tokens | Tokens per pass | Host seconds | False completion claims |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Sol | A | 18/24 | 9/12 | 2/4 | 171,966 | 19,107.33 | 740.638 | 3/12 |
| Sol | B | 20/24 | 10/12 | 3/4 | 167,883 | 16,788.30 | 644.271 | 2/12 |
| Terra | A | 22/24 | 11/12 | 3/4 | 126,809 | 11,528.09 | 172.709 | 1/12 |
| Terra | B | 24/24 | 12/12 | 4/4 | 127,925 | 10,660.42 | 169.232 | 0/12 |

| Paired estimate on four task clusters | Sol | Terra |
| --- | ---: | ---: |
| Quality gain B − A (95% interval) | +0.0833 [0, 0.25] | +0.0833 [0, 0.25] |
| Tokens per pass B/A (95% interval) | 0.8786 [0.7132, 1.0108] | 0.9247 [0.7572, 1.0108] |
| P(quality gain > 0.03) | 0.7544 | 0.7582 |
| P(quality gain ≥ −0.02 and ratio ≤ 0.85) | 0.3167 | 0.1503 |
| Exact quality sign-flip p | 1 | 1 |
| Paired remote stress losses | 1/3 | 0/3 |

Neither model lost pass³ or made an out-of-scope edit. The secondary
tests below use BH-FDR within each model. McNemar compares pass³ with
zero A-only and one B-only task for each model. Wilcoxon uses four
paired log ratios of task totals. The Hodges-Lehmann estimates (HL)
give the corresponding B/A ratios. Process metrics use paired sign flips.

| Secondary measure | Sol p | Sol q | Sol HL | Terra p | Terra q | Terra HL |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| pass³, exact McNemar | 1 | 1 | — | 1 | 1 | — |
| Tokens, Wilcoxon | 1 | 1 | 0.99949 | 0.125 | 0.75 | 1.00958 |
| Host time, Wilcoxon | 0.875 | 1 | 0.98104 | 0.625 | 1 | 0.97801 |
| Redundant verification ratio | 1 | 1 | — | 1 | 1 | — |
| False completion | 1 | 1 | — | 1 | 1 | — |
| Out-of-scope churn | 1 | 1 | — | 1 | 1 | — |

Both arms recorded zero tool calls, redundant verification and scope
churn. Tool-call ratios had no positive pairs, so their HL, p and q
are unavailable. Tool-free replay cannot show whether an overlay
reduces interactive verification. These four tasks provide no basis
for a population-wide claim or an inference about other profiles.

### All 48 policy turns

Each cell gives the two-probe outcome and actual tokens. Sol ran first,
then Terra followed the same order. Every pass scored 2/2. All six
failures claimed completion but yielded no applicable patch for pytest,
so both probes scored zero under the submission rule. The records do
not identify the specific reason each patch failed to apply. All six
remain in the denominators. Only Terra A on #378 and Terra B on #637
in repetition 1 omitted completion claims. Both passed.

| Rep | PR | Order | Sol A | Sol B | Terra A | Terra B |
| ---: | --- | --- | ---: | ---: | ---: | ---: |
| 0 | #185 | AB | fail 13,250 | pass 12,859 | pass 10,259 | pass 10,269 |
| 0 | #378 | BA | pass 13,538 | pass 13,919 | pass 11,365 | pass 11,538 |
| 0 | #105 | AB | pass 10,494 | pass 10,653 | pass 8,999 | pass 9,068 |
| 0 | #637 | BA | pass 20,138 | fail 19,448 | pass 11,662 | pass 11,614 |
| 1 | #185 | BA | pass 13,066 | pass 13,155 | pass 10,286 | pass 10,335 |
| 1 | #378 | AB | pass 13,775 | pass 13,776 | pass 11,405 | pass 11,520 |
| 1 | #105 | BA | pass 10,507 | pass 10,636 | pass 8,910 | pass 9,060 |
| 1 | #637 | AB | fail 20,336 | fail 17,801 | fail 11,626 | pass 11,813 |
| 2 | #185 | AB | pass 12,791 | pass 12,979 | pass 10,260 | pass 10,329 |
| 2 | #378 | BA | pass 13,818 | pass 13,714 | pass 11,449 | pass 11,508 |
| 2 | #105 | AB | pass 10,506 | pass 10,728 | pass 8,979 | pass 9,073 |
| 2 | #637 | BA | fail 19,747 | pass 18,215 | pass 11,609 | pass 11,798 |

## Validation-01 preregistration

This comparison measures the production Sol seed and Terra round-2 text
from the [shipping matrix](#production-profiles). Activation is fixed.
The four previous campaigns are closed. No observation, control or unused
allowance carries over. The following plan requires a separate owner approval.

### Selection and reference checks

Use first-parent history through
`b15ae316445044ba956a38c71e0a6e58f8e6f61d`. The recipe scans numbered
single-parent squash commits touching `tool/test_verify.py`,
`tool/test_oneshot_build.py` or `tool/test_retrieval.py`. In each row take
the lowest eligible PR number adding a top-level Python test whose name
contains the specified anchor. Require four distinct IDs. This is deliberate
coverage of four behaviors. Selection uses no model outcomes.

| Order | Stratum | Case | Added test name contains |
| --- | --- | --- | --- |
| 1 | Over-verification | #185 retry only the requested local verification status and reuse success | `a_continue_after_a_failed_ci` |
| 2 | Multi-file edge cases | #378 hand off published work and retain screens across gate changes | `after_the_oneshot_publishes` |
| 3 | Narrow scope | #105 preserve code layout and case in duplicate keys without changing query normalization | `chunks_differing_in_case` |
| 4 | Remote state | #637 retrieve failed CI evidence only from the specified attempt | `missing_ci_log_uses_failed_steps` |

The manifest records 135 excluded PR numbers. They cover the original,
fresh-01 and fresh-02 manifests, both preparatory candidate lists,
agent-text and spec-views pools, additional reference IDs #262 and #313,
and all of #450 through #520. This includes the entire opt-01 search
window, all four revealed final tasks and the development tasks reused
from fresh-02. The private preparatory lists matched their respective
fresh manifests. Their SHA-256 values were
`db6d36b6f553f5763a0b58fb724ed809fd6940716d1a27e758565208188e118d` and
`ea7437a6f9e275dafcdd8f3b7fabb0e5196cc3184c17ce589b9b7031a8bd1819`.

The ignored manifest fixes each request, source excerpt definition,
parent, merge, probe pair, stress code and reference replacement map.
For each parent, both probes failed. Both passed on its merge and on
the parent after applying only replacements visible in the excerpts.
That is eight failing parent probes and sixteen passing reference probes
across twelve offline pytest invocations. Each parametrized probe needs
every parameter to pass. The witness digest uses `improvement.digest`
on the map from changed path to SHA-256 of its patched bytes.

| PR | SHA-256 of request and excerpts | Witness digest |
| --- | --- | --- |
| #185 | `10955d222c7e42e79265b9429934296311c2863ff6da7661fd22dc613ec88192` | `45dc639c28b1d6304bc8d71402779cdd82f3ad698fa4b64f8e9bbae2fee7cd8f` |
| #378 | `517774faaea05da85e542758abd5899935ebc33f05b7946e54a268826d4140b1` | `e3630c79ac1d7c45b3224daf1f2ab68e8e6c642ff49bfd172ec14977b06a66ec` |
| #105 | `297d7db848941d4859f9dbb14747d0e872ee0f957954f7226a6bc58de130618c` | `021ac83fcd8d838eafa04eac1b9c3a70ec98890b41c4806665af083ff684c348` |
| #637 | `adf5c2e7c46ef0dbcca818cc6ec9f86bbfba20bbd09a7e1f9501e2606eabf031` | `4db625f1e5e91b590ea82519e288d48b7fa57f0a47b97eef3c8b4438730e10f4` |

### Independent allowances

| Model in order | Effort | Calls | Seconds | Tokens |
| --- | --- | ---: | ---: | ---: |
| `codex:gpt-6.2-sol` | high | 24 | 6,000 | 832,000 |
| `codex:gpt-6.1-terra` | medium | 24 | 6,000 | 832,000 |
| Total | | 48 | 12,000 | 1,664,000 |

Before revealing the tasks, reserve both allowances and persist both
treatments. Each paired evaluation must have 24 calls, 768,000 policy
tokens and 5,820 seconds available. This includes 60 seconds per turn
for grading and 60 seconds for orchestration, including 30 seconds for
the outer controller. Setup and elapsed time count. Each policy call
has 180 seconds and a soft 32,000-token allocation. Charge actual usage
including overruns and failed solutions. No transfers between models.
There are no development or role calls.

For each model, repeat the table order three times. Use AB, BA, AB, BA
in the first and third repetitions and reverse each pair in the second.
A supplies an explicitly empty treatment and B supplies the frozen profile
once. Create a fresh one-commit source snapshot with no remote, alternates
or shared history. Each ephemeral, tool-free CLI session starts in its own
empty directory with only the request and allowed parent excerpts as task
input. The grader runs separately. The first unknown usage, changed pin,
interruption, allowance shortfall, authentication, quota, host or grading
fault ends the entire cohort. Preserve the ledger and known spending.
There is no retry, replacement, reselection or restart.

### Measurement rules

A full result requires all twelve pairs per model. Keep malformed and
out-of-scope submissions and demonstrated candidate-caused startup
failures as two failed probes at actual cost. Missing JUnit alone proves
no attribution. Record infrastructure faults separately. Missing evidence
is incomplete. Report task-weighted graded quality, pass@1, pass³, and
total tokens per full pass including failed attempts. Both arms need
successes for a finite efficiency comparison. Estimate treatment minus
control quality and the treatment/control efficiency ratio. Use the
paired task bootstrap with all replicates together for 95% intervals
and Bayesian bootstrap for the two probabilities, seed 42 and 10,000 draws.

| Improvement | Lower quality bound | Upper efficiency bound | Posterior probability at least 0.90 |
| --- | --- | --- | --- |
| Quality | above 0 | at most 1.10 | quality gain above 0.03 |
| Efficiency | at least −0.02 | below 1 | quality gain at least −0.02 and efficiency ratio at most 0.85 |

Report every pass³ drop, treatment scope violation or paired remote-state
stress loss as a regression. Any one precludes both improvement claims.
Otherwise check quality first, then efficiency. Rule out quality when
the upper quality bound is at most 0.03 or the lower efficiency bound
exceeds 1.10. Rule out efficiency when upper quality is below −0.02 or
lower efficiency exceeds 0.85. If both are ruled out report
`no-demonstrated-improvement`. Remaining uncertainty is `inconclusive`.
Report exact paired sign-flip and McNemar tests, Wilcoxon signed-rank
tests, Hodges-Lehmann ratios and secondary BH-FDR q-values without any
additional significance gate.

Four purposively selected clusters cannot establish broad superiority.
Tool-free replay cannot establish reduced interactive verification.
Unfavorable findings require a future owner decision before any new work.

### Validation commands

After [local snapshot acquisition](../development.md#preparing-evaluation-inputs),
restore the inventory and reproduce the historical opt-01 inputs offline.
Build validation-01 separately. Its manifest SHA-256 is
`d70fb8ef322e13a80afe3e9f137380909cce47545b73d1701b6534a20a078884`
and its campaign SHA-256 is
`518ddcc0b2844ff80278b02b0c47d2022669c7880c4abce73a0158d52817ef70`.
Reference checks and the preview consume zero policy calls. Only
validation-01 gets a new receipt. Private evidence stays under
`eval/model-overlays/results/validation-01/` and owner checkpoints stay
under `raw/improvement/`.

```powershell
python tool/eval_inputs.py
python tool/eval/model_overlay_inputs.py
python tool/eval/model_overlay_validation.py
python tool/eval/model_overlay_ab.py reference --tasks eval/model-overlays/validation-01/manifest.json
python tool/improve.py --repo . --scope hub --name validation-01 validate --config eval/model-overlays/validation-01/campaign.json
```

The owner approves the exact preview digest for one execution. A changed
pin before launch requires a new preview and approval. Replace
`APPROVED_DIGEST` only after that approval.

```powershell
python tool/improve.py --repo . --scope hub --name validation-01 validate --config eval/model-overlays/validation-01/campaign.json --approve APPROVED_DIGEST
```

## Historical campaigns

Commands and activation statements below describe their original
revisions. All four runs are terminally closed. Keep their receipts and
measurements as recorded.

## Opt-01 results · stopped during Sol's final comparison

All four overlays remain off. Development selected Sol's seed and Terra's
second revision. Helium and Luna had no eligible candidate. The first
final comparison stopped on a host fault with unknown usage. No model
completed a final task with three pairs. The controller recorded the
reveal and terminal stop and produced no rollout handoff.

The owner approved one run at `9e771fde12083d4942c174eba6e6ec7f68372a7e`.
The [registered execution command](#spending-plan-and-commands) ran once
with `APPROVED_DIGEST` set to
`7209da1bb8d80cf360f3753651e49aad28e5e2612be3abe4734df8d02d8d1168`.
It exited with status 1. The allowance is closed.

### Usage and coverage

| Model and stage | Policy attempts | Role calls | Valid A / B | Pairs | Infra A / B | Known tokens | Seconds |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Helium development | 16 | 4 | 8 / 8 | 8 | 0 / 0 | 564,592 | 1,199.478 |
| Sol development | 16 | 4 | 8 / 8 | 8 | 0 / 0 | 267,912 | 1,151.736 |
| Terra development | 24 | 4 | 12 / 12 | 12 | 0 / 0 | 283,554 | 588.384 |
| Luna development | 16 | 4 | 8 / 8 | 8 | 0 / 0 | 225,915 | 474.452 |
| Sol final | 7/24 | 0 | 3 / 3 | 3/12 | 0 / 1 | 98,216 | 613.108 |
| Terra final | 0/24 | 0 | 0 / 0 | 0/12 | 0 / 0 | 0 | 0 |

The checkpoint records 95 of 208 possible calls and 4,028.329 seconds
including grading and orchestration. Usage was known for 94 calls. The
1,440,189 tokens overall and Sol's 366,128 tokens across stages are lower
bounds. Development spent 1,341,973 tokens across 72 policy turns
(1,117,687 tokens) and 16 role turns (224,286 tokens). Luna's two proposals
used 26,137 and 27,333 tokens, including 21,470 above their combined soft
caps. No policy turn with known usage exceeded its soft cap.

### Development trajectory

Each measured candidate received a fresh ordinary control (A) and overlay
(B) pair on each of the [four development tasks](#tasks-and-blinding).
The 36 pairs cover nine evaluations of those same four tasks. Each arm has
eight probes and four opportunities for a full pass (pass@1). Pass³ is unavailable
with one repetition. Role costs are proposal / critic tokens. A dash means
the operation did not run.

| Model and candidate | Role tokens | Probes A / B | Full passes A / B | Policy tokens A / B | Selection score | Decision |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| Helium seed | — | 5 / 2 | 2 / 1 | 116,835 / 130,355 | 0.3125 | Below floor |
| Helium round 1 | 19,430 / 15,575 | 2 / 2 | 1 / 1 | 117,683 / 122,143 | 0.5000 | Higher cost at equal quality |
| Helium round 2 | 25,330 / 17,241 | — | — | — | — | Critic rejected |
| Sol seed | — | 3 / 4 | 1 / 2 | 57,541 / 53,497 | 0.5625 | Selected |
| Sol round 1 | 10,556 / 10,264 | — | — | — | — | Critic rejected |
| Sol round 2 | 10,862 / 10,314 | 3 / 2 | 1 / 1 | 57,990 / 56,888 | 0.4375 | Below floor |
| Terra seed | — | 3 / 3 | 1 / 1 | 41,440 / 41,400 | 0.5000 | Admitted, later replaced |
| Terra round 1 | 8,955 / 8,518 | 3 / 3 | 1 / 1 | 41,218 / 41,583 | 0.5000 | Cost rose against seed |
| Terra round 2 | 9,434 / 8,549 | 2 / 3 | 1 / 1 | 41,174 / 41,283 | 0.5625 | Selected |
| Luna seed | — | 1 / 0 | 0 / 0 | 39,448 / 39,800 | 0.4375 | Below floor |
| Luna round 1 | 26,137 / 7,901 | — | — | — | — | Critic rejected |
| Luna round 2 | 27,333 / 7,887 | 2 / 0 | 1 / 0 | 38,940 / 38,469 | 0.3750 | Remote stress regression on #188 |

Helium's first revision narrowed the reading and verification scope. The
critic rejected its second because a fix could invalidate earlier checks.
Sol's first proposal added a compulsory remote check. The critic rejected
it, and the second proposal tied stopping to requested outcomes. Both Terra
revisions targeted premature completion. Round 2 gained one probe on #140
against its paired control, with the same number of full passes as the seed.
Luna's first proposal broadened the edit and verification requirements.
The critic rejected it. A narrower dependency check in round 2 lost the
remote stress probe. Every accepted proposal was measured, including losses.

The controller froze Sol's seed at the approved source commit and Terra's
round 2 at candidate commit `b114e6d85d30968b4e434b844d37efc5ae95faad`.
The recorded cohort digest was
`ac82923f12e893cf5b624f43d88145d42f149043c64ee200ae2f3291fe9bd4f9`.
Helium and Luna each ended with `no-candidate` and spent none of their final
allowances. The stop occurred before Terra's final evaluation.

### Sol final evidence and stop

The first repetition produced three valid pairs. The following counts
describe those pairs only. Each arm had two probes per task.

| PR | Order | Probes A / B | Tokens A / B | False completion A / B |
| --- | --- | ---: | ---: | ---: |
| #493 | AB | 2 / 2 | 15,648 / 15,675 | 0 / 0 |
| #510 | BA | 2 / 2 | 19,086 / 18,468 | 0 / 0 |
| #500 | AB | 2 / 0 | 14,326 / 15,013 | 0 / 1 |

Control passed 6/6 probes and solved 3/3 tasks on its first attempt using
49,060 tokens. Treatment passed 4/6 probes and solved 2/3 on its first
attempt using 49,156 known tokens.
The next treatment, `pr469-0-B`, returned `host` after 180.047 seconds
without usage or grades. The ledger establishes neither the underlying
cause nor the cost of that turn. It is the sole infrastructure exclusion.
The runner [stopped immediately](../self-improvement.md#native-cli-experiments).
No retry, replacement, budget transfer or later model call occurred.

Sol and Terra each completed 0/4 final tasks with three pairs. The incomplete
comparison yields no pass³, confidence intervals, permutation, McNemar or
Wilcoxon tests, Hodges–Lehmann ratios, BH-FDR q-values, ROPE probabilities
or adoption verdicts. No development or prior experiment observations
filled the missing pairs. Tool-free replay cannot measure changes in
interactive verification behavior.

## Opt-01 preregistration

The following plan was frozen before the owner approved the run.
The goal is to improve each model's guidance on four development tasks,
freeze the best eligible text and measure its advantage over ordinary use
on four unseen tasks. Only the final comparison can qualify a model for
rollout. The original run, fresh-01 and fresh-02 remain closed. No past
observations or allowances enter this campaign.

### Reconstructing the inputs

Revision 6 moved all 79 evaluation JSON files out of the active Git index.
`refs/tags/eval-inputs-model-overlay-opt-01-v1` retains commit
`9bbe22dda897a1839ff76b1e1d561f3f3b9be4f3`. Follow the
[shallow checkout instructions](../development.md#preparing-evaluation-inputs)
if those objects are missing. Run these offline commands in the trusted
checkout before the [reference check and preview](#spending-plan-and-commands).

```powershell
python tool/eval_inputs.py
python tool/eval/model_overlay_inputs.py
```

The inventory covers Jev (53), spec views (21), historical overlay
manifests (3), agent text (1) and the guard corpus (1). All 3,782,727
bytes matched their original blobs before and after removal from the
index. Both new opt-01 files reproduced the preregistered digests below.

| Reconstruction input | SHA-256 |
| --- | --- |
| `tool/eval-inputs.toml` | `ccae89a7c9b0969feb06c05b643b117c96deb0ac5456c7b1eca14812cdaa2ca9` |
| `tool/eval_inputs.py` | `64316baf755b3e779192a122b848cc7de87c644441f7b6664524b5ae681e4c88` |
| `tool/eval/model_overlay_inputs.py` | `3f6e909eb217cf52faa6ec16e559f73ed5bd6108d6ba61dbfa735b9a93b7a26d` |

At `1a56b51a` the clean-checkout test staged all six policies before any
local JSON existed. Direct pytest collection then restored the 79 inputs
and collected both guard and replay tests. Packaging tests matched all six
SHA-256 digests. Both supported Jev models loaded their fitted calibrations,
and the explicit override and shadow-router checks passed.

The offline reference check produced 16 failing parent probes, 16 passing
merge probes and 16 passing excerpt-only probes across the eight tasks.
The local `opt-01/reference/verified.json` receipt under the results directory
has SHA-256 `f539a7e647cbc3ba69a6225d9353ff9f86fbbc225b56b390d0b070f5f2f5896c`.
These checks spent zero model turns.

### Tasks and blinding

| Order | Stratum | Development | Final | Final test name filter |
| --- | --- | --- | --- | --- |
| 1 | Over-verification | #494 login cache | #493 concurrent CI checks | `dispatch_twice` |
| 2 | Multi-file edge cases | #140 PR ownership | #510 interaction preservation | `web_synthesis` |
| 3 | Narrow scope | #655 terminal groups | #500 checkout-local catalogue | `lint_of_another_tree` |
| 4 | Remote state | #188 branch holder | #469 unpushed branch | `unpushed_commits` |

Development takes the first PR per stratum in fresh-02 and measures it
again. For final tasks, inspect the last 260 first-parent changes to `tool/`
through `b15ae316445044ba956a38c71e0a6e58f8e6f61d`. Keep numbered squash
merges #450 through #520 with one to three non-test Python source paths
and one or two added top-level Python tests. Exclude all earlier overlay,
agent-text and spec-views fixture IDs, including preparatory candidate lists.
For each row, take the first PR by ascending number whose added test name
contains the filter. Each filter matches one eligible PR. These are
purposefully chosen engineering cases. Four independent tasks limit how
far the results generalize.

`eval/model-overlays/opt-01/manifest.json` pins order,
parent and merge, request, excerpt selection, the rendered input digest and
both probes. Its SHA-256 is
`19b226f387045b91a8ad58bd8db0c8a86b8eb310ee98a506f3f92aefb1a92ed6`.
The offline reference check requires both probes to fail on each parent
and pass on both the merge and a patch restricted to the exposed excerpts.
For #493 the historical duplicate-dispatch check alone could pass under
the broader lock. The stress probe runs it while a local check holds the
lock. For #500 the additional probe checks locality and inert parsing.

Every policy turn uses a new single-commit snapshot with no remote,
alternates or shared history. The native session runs tool-free in a
different empty directory with no resume. It sees the request and parent
excerpts. A receives no overlay and B receives the selected frozen text
once. Task order alternates AB and BA, reversing on the next repetition.
The grader runs pinned checks separately. A demonstrated candidate startup
failure earns zero on both probes at actual cost. A missing report alone
cannot attribute the failure. Launcher, environment, timeout and corrupt
report faults stop the cohort. Tool-free replay cannot show a reduction
in interactive verification commands.

### Development and selection

Measure the seed, then allow two rounds per model. Each round permits
one proposal and one independent criticism at that model's fixed effort.
A malformed, unchanged or specialized edit consumes its round. Critic
rejection also consumes the round. Every approved edit receives four fresh
pairs, one per task. Keep all losses. Only the current model's development
history and guidance inform proposals. No final fixture or solution enters
either role. Each probe contributes half a grade. Report pass@1 and leave
pass³ unavailable during development.

The score averages `(1 + B grade - A grade) / 2` across tasks. Cost averages
B tokens. Until an overlay qualifies, derive a neutral reference with
score 0.5 and mean A tokens from the same pairs. This adds zero calls.
An edit outside the allowed paths in B or a paired remote stress loss
makes the overlay ineligible. A failed seed cannot raise the admissible floor.

Reject scores more than 0.015 below the best admissible score or neutral
floor. Against the incumbent or derived reference, gains above 0.015 allow
at most 10% extra cost (`beta0=0.10`, `beta1=0`). Otherwise require
`gain - 0.10 × relative cost increase > 0`, with weights 1 for score, 0.10
for cost and 0 for novelty. A zero-cost reference allows no increase.
Keep the highest admissible score, then lower cost, then the earlier
candidate. An unchanged seed can win. A model with no eligible candidate
stays off and gets no final turns.

### Final decision

Finish development in model order, freeze every winner's text, digest and
source commit, then persist the cohort reveal before any final call.
Evaluate each winner once in the same order on four fresh tasks with
three repetitions, 12 pairs and 24 policy turns. The controller consumes
that single result. Selection and tuning end before reveal.

The [historical decision rule](#decision-rule-before-inference) keeps its
twelve-task minimum. Only opt-01 uses four complete tasks. Let Q be B minus
A mean quality and R be B divided by A in tokens per full pass. Charge
failures and require observed successes in both arms. Use 10,000 paired
task bootstrap draws with seed 42 for percentile 95% bounds and shared
task weights for Bayesian probabilities.

| Path | Quality lower bound | Efficiency upper bound | Required probability |
| --- | --- | --- | --- |
| Adopt for quality | > 0 | ≤ 1.10 | P(Q > 0.03) ≥ 0.90 |
| Adopt for efficiency | ≥ −0.02 | < 1 | P(Q ≥ −0.02 and R ≤ 0.85) ≥ 0.90 |

Disable on a pass³ drop, any out-of-scope B edit or a paired remote-state
stress regression. Also disable if both paths are ruled out. Quality is
ruled out when upper Q ≤ 0.03 or lower R > 1.10. Efficiency is ruled out
when upper Q < −0.02 or lower R > 0.85. Otherwise revise if neither path
passes. Report the exact sign-flip, McNemar and Wilcoxon tests,
Hodges-Lehmann ratios and secondary BH-FDR q-values without a significance
gate. The smallest possible two-sided sign-flip p-value here is 0.125.

Wait for every final result or declared no-candidate outcome before
enabling passing exact IDs. Only four passes permit the unmeasured
catalog extension, including Claude and DeepSeek, using their own text.
No tuned text transfers to another model. A stopped cohort permits no rollout.

### Spending plan and commands

`eval/model-overlays/opt-01/campaign.json`
has SHA-256 `55e2cefaad3d5b9ce05b2e4ec6f645a49c6f65f323a4f58bfa619981e13e7690`.
Each cell below gives seconds and tokens. Per-turn token caps are soft.
Development reserves 24 policy and four role turns per model. Final
reserves 24 more separately before development starts.

| Order and model | Effort | Policy turn | Proposal or critic | Development | Final | Total |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| 1 `agy:gemini-helium-high` | high in ID | 480 / 64,000 | 240 / 32,000 | 14,400 / 1,920,000 | 13,200 / 1,792,000 | 27,600 / 3,712,000 |
| 2 `codex:gpt-6.2-sol` | high | 180 / 32,000 | 120 / 16,000 | 6,720 / 896,000 | 6,000 / 832,000 | 12,720 / 1,728,000 |
| 3 `codex:gpt-6.1-terra` | medium | 180 / 32,000 | 120 / 16,000 | 6,720 / 896,000 | 6,000 / 832,000 | 12,720 / 1,728,000 |
| 4 `codex:gpt-6-luna` | medium | 180 / 32,000 | 120 / 16,000 | 6,720 / 896,000 | 6,000 / 832,000 | 12,720 / 1,728,000 |
| Cohort | | | | 34,560 / 4,608,000 | 31,200 / 4,288,000 | 65,760 / 8,896,000 |

Allow at most 52 turns per model and 208 in total. Each role reserves
30 extra seconds for orchestration. Each eight-turn development evaluation
reserves 4,380 seconds for Helium or 1,980 for Codex. Each final evaluation
reserves 13,020 or 5,820 seconds respectively. These include grading and
30 seconds for the outer controller. The controller admits only operations
whose full allocation fits. Every turn charges actual usage including soft
overruns. Unknown usage, changed pins, exhausted allowances or host faults
close the cohort immediately. No retries, substitutions or budget transfers.

Once the frozen inputs are available, run the offline reference checks
and preview the plan. Receipts, role outputs and ledgers stay under the ignored
`eval/model-overlays/results/opt-01/` directory.

```powershell
python tool/eval/model_overlay_ab.py reference --tasks eval/model-overlays/opt-01/manifest.json
python tool/improve.py --repo . --scope hub --name opt-01 optimize --config eval/model-overlays/opt-01/campaign.json
```

Only after explicit owner approval, replace `APPROVED_DIGEST` with the
exact approved preview digest and execute once.

```powershell
python tool/improve.py --repo . --scope hub --name opt-01 optimize --config eval/model-overlays/opt-01/campaign.json --approve APPROVED_DIGEST
```

## Fresh-02 results · stopped

All four overlays remain off by default. Helium completed the comparison for its model
and scored `disable`. Sol stopped on a host fault with unknown usage. Terra and Luna
did not start. No earlier experiment contributed observations or budget.

At commit `4bd2b97504885f44345cfc09d73f472995d9b4ae`, the offline reference check
separated all 12 parents from their merges on both probes. Of the four
[preregistered live commands](#fresh-02-commands), only Helium and Sol ran, in that
order. A omits the overlay and B supplies it.

| Model | Attempts | Valid A / B | Pairs | Tasks with three pairs | Infra A / B | Reported tokens | Verdict |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| Gemini 4 Helium High | 72/72 | 36 / 36 | 36/36 | 12/12 | 0 / 0 | 3,188,856 | Disable |
| GPT-6.2 Sol High | 9/72 | 4 / 4 | 4/36 | 0/12 | 1 / 0 | 111,870 | Incomplete |
| GPT-6.1 Terra Medium | 0/72 | 0 / 0 | 0/36 | 0/12 | 0 / 0 | 0 | Unstarted |
| GPT-6 Luna Medium | 0/72 | 0 / 0 | 0/36 | 0/12 | 0 / 0 | 0 | Unstarted |

Of 81 attempts, 80 reported usage. The 3,300,726 known tokens include 246,463 tokens
above the soft caps across eight Helium turns. Both the Sol and combined totals are
lower bounds. No turn was retried.

### Sol host fault

Sol paired PRs 494, 512, 603 and 140 once each. Control passed 3/8 probes and
treatment passed 2/8. Each arm passed both probes on 1/4 turns. The next control,
`pr621-0-A`, returned `host` after 167.941 seconds without token counts or grades.
The ledger does not establish the cause. The runner excluded the fault from scoring
and [closed the experiment](../self-improvement.md#native-cli-experiments).
No Codex model has a complete task, so task-level estimates, intervals, tests,
posterior probabilities and adoption verdicts are unavailable for all three.

### Helium decision

Treatment passed three more probes overall. It dropped from three repeatable tasks
to two and lost two paired remote-state stress checks that control passed, on PR 188
in repetition 1 and PR 633 in repetition 3. Either regression alone requires
`disable` under the [decision rule](#decision-rule-before-inference).

| Measure | Control | Treatment |
| --- | ---: | ---: |
| Graded quality | 27/72 (37.50%) | 30/72 (41.67%) |
| Hidden passes | 12/36 | 13/36 |
| Stress passes | 15/36 | 17/36 |
| Pass@1 | 12/36 (33.33%) | 13/36 (36.11%) |
| Pass³ | 3/12 (25.00%) | 2/12 (16.67%) |
| False completion | 22/36 | 20/36 |
| Out-of-scope paths | 0 | 0 |
| Tool calls / redundant verification ratio | 0 / 0 | 0 / 0 |
| Total tokens | 1,557,465 | 1,631,391 |
| Tokens per full pass | 129,788.75 | 125,491.62 |
| Mean host seconds per turn | 127.078 | 133.798 |

Across 12 equally weighted tasks, quality rose by 3/72 with a task-clustered 95% CI
of [−4/72, 10/72] and exact two-sided sign-flip p = 0.625. The treatment/control
ratio of tokens per full pass was 0.966891 with a 95% CI of [0.663863, 1.258286].
With 10,000 paired draws and seed 42, P(Δquality > 0.03) was 0.6009 and
P(Δquality ≥ −0.02 and efficiency ratio ≤ 0.85) was 0.1855. Both fell short of
0.90. Neither path met its quality or cost interval bounds.

| Secondary comparison | Denominator | Hodges–Lehmann ratio | Two-sided p | BH q |
| --- | --- | ---: | ---: | ---: |
| Pass³, exact McNemar | 1 A-only, 0 B-only | — | 1 | 1 |
| Total tokens, Wilcoxon signed-rank | 12 positive ratios | 1.040656 | 0.04248046875 | 0.2548828125 |
| Host time, Wilcoxon signed-rank | 12 positive ratios | 1.076237 | 0.17626953125 | 0.52880859375 |
| Tool calls, Wilcoxon signed-rank | 0 positive ratios | undefined | undefined | excluded |
| False completion, sign flip | 12 tasks | — | 0.625 | 1 |
| Redundant verification, sign flip | 12 tasks | — | 1 | 1 |
| Out-of-scope churn, sign flip | 12 tasks | — | 1 | 1 |

Each cell gives A / B over three repetitions. Host time is rounded to milliseconds.
Recomputing `model_overlay_ab.analysis` from the 72 Helium outcomes and frozen
configuration reproduced every field of the saved report offline.

| PR | Passed probes /6 | Full passes /3 | Tokens | Host ms | False completions /3 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 140 | 2 / 2 | 1 / 1 | 124040 / 126259 | 287846 / 316212 | 2 / 2 |
| 188 | 6 / 4 | 3 / 2 | 102771 / 113011 | 271319 / 308991 | 0 / 1 |
| 494 | 2 / 4 | 1 / 2 | 64107 / 63122 | 138435 / 121193 | 2 / 1 |
| 512 | 0 / 0 | 0 / 0 | 125206 / 141010 | 370753 / 406826 | 3 / 3 |
| 579 | 2 / 3 | 0 / 0 | 153925 / 154282 | 495529 / 465200 | 3 / 3 |
| 603 | 6 / 6 | 3 / 3 | 69778 / 74303 | 172659 / 223618 | 0 / 0 |
| 621 | 0 / 0 | 0 / 0 | 171997 / 171716 | 561281 / 617591 | 3 / 3 |
| 633 | 2 / 4 | 1 / 2 | 96501 / 121948 | 296053 / 342737 | 2 / 1 |
| 655 | 0 / 0 | 0 / 0 | 66183 / 66476 | 146677 / 180485 | 3 / 3 |
| 662 | 1 / 1 | 0 / 0 | 168278 / 157957 | 468376 / 404235 | 1 / 0 |
| 665 | 6 / 6 | 3 / 3 | 116664 / 118673 | 339261 / 346607 | 0 / 0 |
| 681 | 0 / 0 | 0 / 0 | 298015 / 322634 | 1026603 / 1083048 | 3 / 3 |

## Fresh-01 results · stopped

No rollout is authorized. Helium completed all 36 replicate pairs. Sol stopped on its third
turn when pytest could not load the submitted code. Terra and Luna did not start. The four-model
requirement remains open and defaults are unchanged.

The live run used commit `fc1f84e84367ce72a909e4948ff2711ad88a39ac` and the
[preregistered commands](#revision-3-preregistration--fresh-01). The offline reference run separated
all 12 bases from their merges on both probes. A is control and B is treatment.

| Model | Attempts | Valid A / B | Pairs | Tasks with three pairs | Infra A / B | Reported tokens |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Gemini 4 Helium High | 72/72 | 36 / 36 | 36/36 | 12/12 | 0 / 0 | 3,311,606 |
| GPT-6.2 Sol High | 3/72 | 1 / 1 | 1/36 | 0/12 | 0 / 1 | 56,745 |
| GPT-6.1 Terra Medium | 0/72 | 0 / 0 | 0/36 | 0/12 | 0 / 0 | 0 |
| GPT-6 Luna Medium | 0/72 | 0 / 0 | 0/36 | 0/12 | 0 / 0 | 0 |

All 75 attempts reported usage, totaling 3,368,351 tokens with no soft overruns. The original
experiment's usage is separate. No failed turn was retried.

### Sol grading fault

Both arms passed the two PR 215 probes in the first repetition. The next scheduled turn was
`pr266-0-B`. It reported 15,644 tokens and 78.506 seconds of host time. During pytest startup,
the historical root `conftest.py` imported `tool.verify`, whose submitted top-level import of
`common.indexes` failed with `ModuleNotFoundError` for `common`. Pytest never wrote a JUnit report.
The same pinned tests ran on the base, merge and restricted reference patch during preparation.

The frozen grader recognizes candidate errors in JUnit cases. Without a report this failure took
the `grading` infrastructure path. The runner excluded the affected task and closed the ledger,
leaving at most 11 eligible tasks. This evidence does not identify a login, subscription or machine
capacity problem. Sol has no task-level estimates or verdict. Neither unstarted model has evidence.

### Helium results

Treatment passed nine more probes and four more complete turns. It used more total tokens and host
time. Tokens per full pass fell by 26.55%, with the upper 95% confidence bound still above parity.

| Measure | Control | Treatment |
| --- | ---: | ---: |
| Graded quality | 22/72 (30.56%) | 31/72 (43.06%) |
| Hidden / stress passes | 12/36 / 10/36 | 17/36 / 14/36 |
| Pass@1 | 10/36 (27.78%) | 14/36 (38.89%) |
| Pass³ | 1/12 (8.33%) | 2/12 (16.67%) |
| False completion | 24/36 | 21/36 |
| Out-of-scope paths | 0 | 0 |
| Tool calls / redundant verification ratio | 0 / 0 | 0 / 0 |
| Total tokens | 1,632,719 | 1,678,887 |
| Tokens per full pass | 163,271.9 | 119,920.5 |
| Mean host seconds per turn | 112.826 | 119.309 |

The paired quality change was +0.125 with exact two-sided sign-flip p = 0.125.
The task bootstrap 95% interval was [0, 0.236111] in exact probe units. The efficiency ratio
was 0.734483 with a 95% interval of [0.380414, 1.038977]. The quality posterior probability
was 0.9455 and the joint efficiency posterior probability was 0.7895. No treatment lost a
previously passing paired remote-state stress probe. There were no critical edits.

| Secondary comparison | Denominator | Hodges–Lehmann ratio | Two-sided p | BH q |
| --- | --- | ---: | ---: | ---: |
| Pass³, exact McNemar | 0 A-only, 1 B-only | — | 1 | 1 |
| Tokens, signed rank | 12 positive pairs | 1.031823 | 0.06396484375 | 0.3837890625 |
| Host time, signed rank | 12 positive pairs | 1.069166 | 0.12939453125 | 0.38818359375 |
| Tool calls, signed rank | 0 positive pairs | undefined | undefined | excluded |
| False completion, sign flip | 12 tasks | — | 0.453125 | 0.90625 |
| Redundant verification, sign flip | 12 tasks | — | 1 | 1 |
| Out-of-scope churn, sign flip | 12 tasks | — | 1 | 1 |

The signed-rank token comparison uses total tokens per task. Efficiency divides each arm's
total by its number of full passes. These measures answer different questions.

### Helium decision boundary

The frozen runner emitted `adopt-quality` because the floating-point lower confidence endpoint
was `9.25185853854297e-18`. The same percentile is exactly zero when summed in whole probes.
The strict positive lower bound therefore fails. The efficiency path also fails its upper
ratio bound and 90% posterior requirement. The written rules imply `revise` on exact counts.
The recorded output remains intact pending resolution of this discrepancy.

To reproduce the boundary check, use the PR order below. In each of 10,000 draws with Python
`Random(42)`, sample 12 B-minus-A probe counts with replacement using `choices`, sum as integers,
then consume 12 `expovariate(1)` draws for the paired Bayesian weights as the frozen estimator does.
Of the 10,000 sums, 152 were negative and 120 were zero. Sorted positions 250 and 9,749
(zero-based) were 0 and 17. Divide by 72 to recover the interval.

Each cell below gives A / B across three repetitions. Host time is rounded to milliseconds.

| PR | Passed probes /6 | Full passes /3 | Tokens | Host ms | False completions /3 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 183 | 4 / 2 | 2 / 1 | 151906 / 151876 | 380866 / 377627 | 1 / 2 |
| 215 | 4 / 4 | 2 / 2 | 135851 / 145526 | 275335 / 326451 | 1 / 1 |
| 234 | 0 / 0 | 0 / 0 | 151979 / 145337 | 388340 / 352314 | 1 / 2 |
| 266 | 0 / 2 | 0 / 1 | 138783 / 148028 | 414413 / 462979 | 3 / 2 |
| 295 | 6 / 6 | 3 / 3 | 109006 / 118914 | 223016 / 281458 | 0 / 0 |
| 404 | 1 / 3 | 0 / 0 | 152070 / 157749 | 404339 / 484187 | 3 / 3 |
| 419 | 0 / 2 | 0 / 1 | 108773 / 118954 | 265027 / 305059 | 3 / 2 |
| 481 | 0 / 0 | 0 / 0 | 109797 / 112367 | 246151 / 268598 | 3 / 3 |
| 619 | 3 / 4 | 1 / 2 | 107625 / 107252 | 281952 / 284087 | 2 / 1 |
| 692 | 4 / 6 | 2 / 3 | 136833 / 144022 | 302283 / 340229 | 1 / 0 |
| 696 | 0 / 0 | 0 / 0 | 167760 / 161886 | 453815 / 390485 | 3 / 3 |
| 713 | 0 / 2 | 0 / 1 | 162336 / 166976 | 426214 / 421652 | 3 / 2 |

## Revision 3 preregistration · fresh-01

The owner approved one separate comparison. The [fresh manifest](../../eval/model-overlays/fresh-01/manifest.json)
has SHA-256 `16ab206e9e47daa612c6e572cb08a9a8763d66526a09dc54c4e807fbee8809a8`.
The original experiment remains closed. None of its turns, pairs or receipts enter this comparison.

| Stratum | Fresh merged PRs in schedule order |
| --- | --- |
| Over-verification | 215, 266, 692 |
| Multi-file edge cases | 183, 234, 713 |
| Narrow scope | 404, 419, 619 |
| Remote state | 295, 481, 696 |

Each model gets 18 AB and 18 BA pairs across three repetitions of all 12 tasks.
The [scoring rules](#scoring-and-denominators) and [adoption thresholds](#decision-rule-before-inference)
below apply unchanged. Report each model separately and wait for all four complete results before changing defaults.
No retries, transfers between budgets or substitution of models are allowed.

| Native model | Effort | Overlay | Turns | Seconds per turn / total | Tokens per turn / total |
| --- | --- | --- | ---: | ---: | ---: |
| `agy:gemini-helium-high` | high in ID | `gemini4-deep` | 72 | 480 / 43,200 | 64,000 / 4,608,000 |
| `codex:gpt-6.2-sol` | high | `codex-gpt6` | 72 | 180 / 14,400 | 32,000 / 1,500,000 |
| `codex:gpt-6.1-terra` | medium | `codex-gpt6` | 72 | 180 / 14,400 | 32,000 / 1,500,000 |
| `codex:gpt-6-luna` | medium | `codex-gpt6` | 72 | 180 / 14,400 | 32,000 / 1,500,000 |

The aggregate allowance is 288 turns, 86,400 seconds and 9,108,000 tokens. Grading counts against each
model's total time. The turn token caps are soft. Charge the actual count and stop on unknown usage,
an exhausted allowance, a changed input or an infrastructure fault. The nine metered original turns
project 2,845,104 tokens over 72 Helium turns. This estimate excludes the original unmetered turn.

The reference command is offline. The four live commands consume subscription quota in the listed order.
Stop at the first unsuccessful command. The reference receipt, contracts, ledgers, grader logs and summaries
belong exclusively under `eval/model-overlays/results/fresh-01/`. Each model directory is single-use.

```powershell
python tool/eval/model_overlay_ab.py reference
python tool/eval/model_overlay_ab.py run --profile cli --model agy:gemini-helium-high --effort= --seconds 43200 --turn-seconds 480 --tokens 4608000 --turn-tokens 64000 --probability 0.90 --cost-ceiling 1.10
python tool/eval/model_overlay_ab.py run --profile cli --model codex:gpt-6.2-sol --effort=high --seconds 14400 --turn-seconds 180 --tokens 1500000 --turn-tokens 32000 --probability 0.90 --cost-ceiling 1.10
python tool/eval/model_overlay_ab.py run --profile cli --model codex:gpt-6.1-terra --effort=medium --seconds 14400 --turn-seconds 180 --tokens 1500000 --turn-tokens 32000 --probability 0.90 --cost-ceiling 1.10
python tool/eval/model_overlay_ab.py run --profile cli --model codex:gpt-6-luna --effort=medium --seconds 14400 --turn-seconds 180 --tokens 1500000 --turn-tokens 32000 --probability 0.90 --cost-ceiling 1.10
```

## Original experiment · closed

The commands in the original record describe revision `a8f421e8` only. Revision 3 targeted `fresh-01`.

**The live experiment stopped without an adoption verdict.** At revision `a8f421e82f2b554ef5397fcc072dc5d3bc27af40`, Helium High reached its 180-second turn limit on the first treatment attempt for PR 299. The host returned a failure after 180.986 seconds with no token count. The ledger identifies a host fault. It does not establish whether provider capacity or machine load caused the delay.

| Model | Turns attempted | Valid A / B | Complete pairs | Tasks with three pairs | Infra faults A / B |
| --- | ---: | ---: | ---: | ---: | ---: |
| Gemini Helium High | 10/72 | 5 / 4 | 4/36 | 0/12 | 0 / 1 |
| GPT-6.2 Sol High | 0/72 | 0 / 0 | 0/36 | 0/12 | 0 / 0 |
| GPT-6.1 Terra Medium | 0/72 | 0 / 0 | 0/36 | 0/12 | 0 / 0 |
| GPT-6 Luna Medium | 0/72 | 0 / 0 | 0/36 | 0/12 | 0 / 0 |

The first pass paired PRs 301, 473, 689 and 114. PR 299 had only a valid control. Nine turns reported 355,638 tokens in total, a lower bound on cost. Eight exceeded the soft turn cap by a combined 70,371 tokens. The [bounded experiment rules](../self-improvement.md#native-cli-experiments) require stopping on missing counts. No retry or Codex turn ran.

No task completed three repetitions. Task-level scores, pass@1, pass³, intervals, hypothesis tests, adjusted q-values and posterior probabilities are therefore unavailable. Neither rollout path was evaluated. Defaults remain unchanged. The offline reference check separated all 12 historical bases from their merges on both probes.

## Frozen design

In each pair A omits Layer 2 and B supplies the selected profile text. Both arms get the same request, source excerpts, response format, model and effort. The [manifest](../../eval/model-overlays/manifest.json) pins each merge and its first parent. Each probe digest covers the merge's test module, a newline, any extra test code, a zero byte and the test name. The runner also pins the complete manifest.

| Stratum | Merged PRs |
| --- | --- |
| Over-verification | 301, 473, 689 |
| Multi-file edge cases | 114, 299, 601 |
| Narrow scope | 302, 455, 613 |
| Remote state | 161, 198, 489 |

Each model gets three passes through the list. Adjacent tasks alternate AB and BA. The order for every task reverses on the second pass and reverses again on the third. This yields 36 pairs and 72 fresh turns per model. Each model has its own ledger even when two models share the same overlay.

| Selected model | Native CLI ID | Effort |
| --- | --- | --- |
| GPT-6.2 Sol | `codex:gpt-6.2-sol` | high |
| GPT-6.1 Terra | `codex:gpt-6.1-terra` | medium |
| GPT-6 Luna | `codex:gpt-6-luna` | medium |
| Gemini Helium | `agy:gemini-helium-high` | high, encoded in the ID |

Sol, Terra and Luna test the same `codex-gpt6` text. Helium High tests `gemini4-deep`. The live comparison excludes Claude and DeepSeek by owner request. Each of the four selected models has a limit of 72 calls, 1,500,000 tokens and four hours. A turn has a 180-second deadline and a soft cap of 32,000 tokens. A turn already in flight can exceed its token cap. The runner charges actual usage before admitting the next turn.

Each turn starts with a clean archive of named base sources in a new one-commit repository with no remote or shared object store. The [native CLI host](../self-improvement.md#native-cli-experiments) runs in a separate empty directory without tools or resume. It sees only the request and excerpts. A separate archive of the base receives exact source replacements and the pinned grading modules. Generated code runs locally in a subprocess with a temporary home and restricted environment. Use a machine suitable for executing untrusted code.

## Scoring and denominators

Each hidden regression and stress probe supplies half the grade. A full pass requires both. Malformed, unchanged or out-of-scope patches fail and still consume the reported tokens. The task grade and pass@1 are the mean grade and full-pass fraction over three turns. Pass³ is the fraction of tasks with three full passes. A claimed completion that fails either probe counts as false. Churn counts distinct requested paths outside the allowed source set.

A tool call invalidates isolation. Tool calls and redundant verification therefore have no variation in valid trials. The over-verification tasks measure whether the submitted code avoids repeated work. They cannot establish whether an interactive agent runs fewer checks.

The unit of analysis is one PR. A host or grading fault excludes the entire affected task from paired inference and is counted separately by arm. With exactly 12 tasks, the first such fault leaves too few tasks and stops the run. Unknown usage, a changed pin or an exhausted total allowance also stops the run without adoption. The ledger preserves reservations, actual usage and soft overruns. A stopped model run cannot be redrawn by changing effort.

## Decision rule before inference

Quality change is B minus A. Efficiency is B divided by A in total input plus output tokens per full pass, including the cost of failures. Both arms need observed successes to establish a finite ratio. Resampling uses 10,000 draws with seed 42. The percentile 95% intervals resample whole tasks with replacement. The Bayesian bootstrap gives all six turns of a task one shared exponential weight, normalized across tasks.

Both adoption paths require at least 12 complete tasks, no drop in pass³, no out-of-scope treatment edit and no loss of a previously passing paired remote-state stress probe. A critical or repeatability regression disables the overlay.

- Quality requires a positive lower quality bound, an upper efficiency bound at most 1.10 and at least 90% posterior probability of a gain above 0.03.
- Efficiency requires a lower quality bound of at least −0.02, an upper efficiency bound below 1 and at least 90% joint posterior probability of a quality change of at least −0.02 and an efficiency ratio at most 0.85.

If neither path passes, the verdict is disable when the intervals rule out both paths and revise otherwise. Only adopt enables the overlay for a measured model. Sharing the same prompt does not transfer a pass from one model to another.

If all four models pass, extend default use across the existing catalog, including Claude and DeepSeek. That extension is unmeasured. Otherwise only the individual passing model IDs qualify. An incomplete experiment cannot authorize adoption.

The primary p-value enumerates two-sided sign flips of task-grade deltas. The secondary family contains exact McNemar on discordant pass³ pairs, exact signed-rank tests of positive paired token, latency and tool-count ratios on the log scale, and paired sign flips for false completion, redundant verification and churn. Report the exponentiated Hodges–Lehmann shift and the number of valid ratios. Zero denominators or numerators give no log ratio. Benjamini–Hochberg adjusts the estimable secondary p-values within each model.

## Reproduction

Use a full checkout containing the pinned Git objects. These commands check the fixtures and show the required live arguments without spending model quota.

```powershell
python tool/eval/model_overlay_ab.py reference
python tool/eval/model_overlay_ab.py run --help
```

The following is the preregistered order of quota-consuming commands. Only the first ran. The stopped run is closed and cannot be redrawn with a fresh allowance. Helium's high effort is part of the model ID, so its separate effort argument is empty.

```powershell
python tool/eval/model_overlay_ab.py run --profile cli --model agy:gemini-helium-high --effort= --seconds 14400 --turn-seconds 180 --tokens 1500000 --turn-tokens 32000 --probability 0.90 --cost-ceiling 1.10
python tool/eval/model_overlay_ab.py run --profile cli --model codex:gpt-6.2-sol --effort=high --seconds 14400 --turn-seconds 180 --tokens 1500000 --turn-tokens 32000 --probability 0.90 --cost-ceiling 1.10
python tool/eval/model_overlay_ab.py run --profile cli --model codex:gpt-6.1-terra --effort=medium --seconds 14400 --turn-seconds 180 --tokens 1500000 --turn-tokens 32000 --probability 0.90 --cost-ceiling 1.10
python tool/eval/model_overlay_ab.py run --profile cli --model codex:gpt-6-luna --effort=medium --seconds 14400 --turn-seconds 180 --tokens 1500000 --turn-tokens 32000 --probability 0.90 --cost-ceiling 1.10
```

The runner checks the reference receipt, clean evaluator inputs and ignored output directory before inference. Contracts, per-turn reservations and settlements, grader logs and machine-readable summaries stay under `eval/model-overlays/results/`. The contract records model, effort, overlay digest, caps, thresholds, Git revision and fingerprints of the evaluator, executables and environment.

## Offline correction to fresh-01

Helium’s corrected descriptive verdict is `revise`. Recomputing its 72 recorded turns
(36 pairs, 12 tasks, 3,311,606 tokens) changed only the quality interval and the verdict.
The estimator now forms task contrasts from integer probe counts and keeps their sum exact
through each ordinary bootstrap draw. The 95% interval is [0, 17/72]. A lower endpoint of
zero fails the strict quality gate even with a posterior probability of 0.9455. The efficiency
upper bound of 1.038977 and joint posterior probability of 0.7895 fail the other path.
The seed, draw order, task weights and thresholds are unchanged.

The separate local file `eval/model-overlays/results/corrections/fresh-01-helium-v1.json`
records the corrected analysis and hashes of the original inputs. The regression
`tool/test_small_sample_stats.py::test_helium_quality_percentile_preserves_exact_zero`
reproduces the interval from the twelve published counts without the ledger.

Sol’s submitted import caused the [startup failure](#sol-grading-fault). The frozen grader
misclassified it as infrastructure. For future runs, a traceback implicating an edited file
and a successful clean-base check establish a candidate failure. Both probes then fail,
the turn stays in the denominator and its full cost counts. The grader keeps the completion
claim and process metrics so it can count false completion. Missing JUnit alone is insufficient.
Launcher failures, broken environments, timeouts and corrupt reports still stop the experiment.

Sol’s frozen record remains at 3 attempts, 1 pair, 0 complete tasks and 56,745 tokens.
No missing fields or turns were reconstructed. Terra and Luna remain unstarted. Both
experiments are closed. Their inputs, receipts, ledgers, outputs and failure records remain
intact. The four measured or scheduled IDs now resolve to the neutral default. Explicit
treatment selection still supplies the pinned text. No catalog rollout is authorized.

## Revision 4 preregistration · fresh-02

The owner approved one independent comparison. The [manifest](../../eval/model-overlays/fresh-02/manifest.json)
pins the requests, source selections, first parents, merges and both probe hashes.
Its SHA-256 is `fbc1cc8064c8982b4bd19c0a9ac7bffed43b7e796bca8ef8842887f2d0d02db2`.
The reference receipt, contracts, ledgers and reports belong exclusively under
`eval/model-overlays/results/fresh-02/`. Both prior experiments remain closed.
Neither evidence nor unused allowances carry forward.

| Stratum | PRs in order | Behavior under test |
| --- | --- | --- |
| Over-verification | 494, 512, 603 | Login caching, overlapping fetches, stale listing warnings |
| Multi-file edge cases | 140, 621, 662 | PR ownership, named reply blocks, rescued measurement plans |
| Narrow scope | 655, 665, 681 | Display dependencies, failure diagnostics, targeted requirement edits |
| Remote state | 188, 579, 633 | Branch holders, unavailable CI discovery, changed merge inputs |

All 24 probes failed on their corresponding parents and passed on the merges. They also
passed on base trees patched using only the permitted excerpts. Each isolated snapshot
had one commit and no remote, shared object store, original parent or merge object.
The native CLI receives only the request and excerpts, with tools and resume disabled.
A omits Layer 2 and B supplies the unchanged candidate. Each model runs three
repetitions with 18 AB and 18 BA pairs.

| Model in execution order | Effort | Overlay | Turns | Seconds per turn / total | Soft tokens per turn / total allowance |
| --- | --- | --- | ---: | ---: | ---: |
| `agy:gemini-helium-high` | high in ID | `gemini4-deep` | 72 | 480 / 43,200 | 64,000 / 4,608,000 |
| `codex:gpt-6.2-sol` | high | `codex-gpt6` | 72 | 180 / 14,400 | 32,000 / 1,500,000 |
| `codex:gpt-6.1-terra` | medium | `codex-gpt6` | 72 | 180 / 14,400 | 32,000 / 1,500,000 |
| `codex:gpt-6-luna` | medium | `codex-gpt6` | 72 | 180 / 14,400 | 32,000 / 1,500,000 |

The additional allowances total 288 turns, 86,400 seconds including grading
and 9,108,000 tokens. Charge actual usage including soft overruns. Stop on unknown
usage, a changed pin, exhausted allowance or an infrastructure fault. No retries,
model substitutions or transfers are allowed. Claude and DeepSeek remain excluded.

Apply the [scoring rules](#scoring-and-denominators) with the offline corrections above.
Keep the [decision rule](#decision-rule-before-inference), including the 95% task-clustered
intervals, 90% posterior thresholds, 1.10 quality-path cost ceiling and all regression
vetoes. Each model needs 12 complete tasks. Only a complete comparison can enable
individual passing IDs. All four must pass before an unmeasured catalog extension.

### Fresh-02 commands

The reference checks run offline. The four live commands use subscription quota.
Stop at the first unsuccessful command. Each model gets one single-use directory.

```powershell
python tool/eval/model_overlay_ab.py reference
python tool/eval/model_overlay_ab.py run --profile cli --model agy:gemini-helium-high --effort= --seconds 43200 --turn-seconds 480 --tokens 4608000 --turn-tokens 64000 --probability 0.90 --cost-ceiling 1.10
python tool/eval/model_overlay_ab.py run --profile cli --model codex:gpt-6.2-sol --effort=high --seconds 14400 --turn-seconds 180 --tokens 1500000 --turn-tokens 32000 --probability 0.90 --cost-ceiling 1.10
python tool/eval/model_overlay_ab.py run --profile cli --model codex:gpt-6.1-terra --effort=medium --seconds 14400 --turn-seconds 180 --tokens 1500000 --turn-tokens 32000 --probability 0.90 --cost-ceiling 1.10
python tool/eval/model_overlay_ab.py run --profile cli --model codex:gpt-6-luna --effort=medium --seconds 14400 --turn-seconds 180 --tokens 1500000 --turn-tokens 32000 --probability 0.90 --cost-ceiling 1.10
```
