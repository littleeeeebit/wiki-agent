# Model overlay comparison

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

The commands in the original record describe revision `a8f421e8` only. The current runner targets `fresh-01`.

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
