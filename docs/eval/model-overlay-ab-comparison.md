# Model overlay comparison

The offline reference check separated all 12 historical bases from their merges on both probes. No live comparison has run yet. There is no adoption verdict.

## Frozen design

In each pair A omits Layer 2 and B supplies the selected profile text. Both arms get the same request, source excerpts, response format, model and effort. The [manifest](../../eval/model-overlays/manifest.json) pins each merge and its first parent. Each probe digest covers the merge's test module, a newline, any extra test code, a zero byte and the test name. The runner also pins the complete manifest.

| Stratum | Merged PRs |
| --- | --- |
| Over-verification | 301, 473, 689 |
| Multi-file edge cases | 114, 299, 601 |
| Narrow scope | 302, 455, 613 |
| Remote state | 161, 198, 489 |

Each profile gets three passes through the list. Adjacent tasks alternate AB and BA. The order for every task reverses on the second pass and reverses again on the third. This yields 36 pairs and 72 fresh turns per profile.

Each turn starts with a clean archive of named base sources in a new one-commit repository with no remote or shared object store. The [native CLI host](../self-improvement.md#native-cli-experiments) runs in a separate empty directory without tools or resume. It sees only the request and excerpts. A separate archive of the base receives exact source replacements and the pinned grading modules. Generated code runs locally in a subprocess with a temporary home and restricted environment. Use a machine suitable for executing untrusted code.

## Scoring and denominators

Each hidden regression and stress probe supplies half the grade. A full pass requires both. Malformed, unchanged or out-of-scope patches fail and still consume the reported tokens. The task grade and pass@1 are the mean grade and full-pass fraction over three turns. Pass³ is the fraction of tasks with three full passes. A claimed completion that fails either probe counts as false. Churn counts distinct requested paths outside the allowed source set.

A tool call invalidates isolation. Tool calls and redundant verification therefore have no variation in valid trials. The over-verification tasks measure whether the submitted code avoids repeated work. They cannot establish whether an interactive agent runs fewer checks.

The unit of analysis is one PR. A host or grading fault excludes the entire affected task from paired inference and is counted separately by arm. With exactly 12 tasks, the first such fault leaves too few tasks and stops the run. Unknown usage, a changed pin or an exhausted total allowance also stops the run without adoption. The ledger preserves reservations, actual usage and soft overruns. A stopped run cannot be redrawn under the same profile.

## Decision rule before inference

Quality change is B minus A. Efficiency is B divided by A in total input plus output tokens per full pass, including the cost of failures. Both arms need observed successes to establish a finite ratio. Resampling uses 10,000 draws with seed 42. The percentile 95% intervals resample whole tasks with replacement. The Bayesian bootstrap gives all six turns of a task one shared exponential weight, normalized across tasks.

Both adoption paths require at least 12 complete tasks, no drop in pass³, no out-of-scope treatment edit and no loss of a previously passing paired remote-state stress probe. A critical or repeatability regression disables the overlay.

- Quality requires a positive lower quality bound, an upper efficiency bound within the predeclared cost ceiling and enough posterior probability of a gain above 0.03.
- Efficiency requires a lower quality bound of at least −0.02, an upper efficiency bound below 1 and enough joint posterior probability of a quality change of at least −0.02 and an efficiency ratio at most 0.85.

The CLI requires the probability threshold and cost ceiling before it starts. If neither path passes, the verdict is disable when the intervals rule out both paths and revise otherwise. Only adoption qualifies for default use.

The primary p-value enumerates two-sided sign flips of task-grade deltas. The secondary family contains exact McNemar on discordant pass³ pairs, exact signed-rank tests of positive paired token, latency and tool-count ratios on the log scale, and paired sign flips for false completion, redundant verification and churn. Report the exponentiated Hodges–Lehmann shift and the number of valid ratios. Zero denominators or numerators give no log ratio. Benjamini–Hochberg adjusts the estimable secondary p-values within each profile.

## Reproduction

Use a full checkout containing the pinned Git objects. These commands check the fixtures and show the required live arguments without spending model quota.

```powershell
python tool/eval/model_overlay_ab.py reference
python tool/eval/model_overlay_ab.py run --help
```

The runner checks the reference receipt, clean evaluator inputs and ignored output directory before inference. Contracts, per-turn reservations and settlements, grader logs and machine-readable summaries stay under `eval/model-overlays/results/`. The contract records model, effort, overlay digest, caps, thresholds, Git revision and fingerprints of the evaluator, executables and environment.
