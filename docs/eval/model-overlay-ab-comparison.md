# Interactive model overlay comparison

**Sol and Terra scored higher with the overlay and write checks.** Neon
finished more slots with them, but scored slightly lower on matched pairs.
All ten production profiles remain enabled. These results cover four
reused tasks on one Windows machine. They do not justify a claim about
every task or the other profiles.

## Final comparison

The [evaluator](../self-improvement.md#interactive-model-overlays) ran AB
then BA on each [task](../../eval/model-overlays/tasks.toml). A used the
shared workflow with an empty treatment. B added the production prompt
and its write checks. Each attempt had a fresh single-commit checkout.
A separate grader ran five private probes against in-scope source edits.

The score weights the fraction of probes passed at 60% and discipline
at 40%. Repeated passing checks, scope drift, excess diff size and false
completion claims reduce discipline. The table averages complete pairs
within each task, then weights tasks equally. Deltas are B minus A.
Negative resource deltas mean B used less. Figures round independently
to six decimal places.

| Model | Metric | A | B | B − A | Paired 95% CI | Exact p |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Sol | Score | 0.768485 | 0.861335 | +0.09285 | [-0.002424, 0.24608] | 0.375 |
| Sol | Outcome | 0.875 | 0.925 | +0.05 | [0, 0.15] | 1 |
| Sol | Discipline | 0.608712 | 0.765838 | +0.157126 | [-0.006061, 0.390199] | 0.375 |
| Sol | Tool calls | 25.25 | 17.125 | -8.125 | [-11.125, -5.5] | 0.125 |
| Sol | Redundant checks | 0 | 0 | 0 | [0, 0] | 1 |
| Sol | Diff lines | 46.75 | 30 | -16.75 | [-39.75, -1] | 0.25 |
| Sol | Tokens | 790214 | 332219 | -457995 | [-640497.75, -282058] | 0.125 |
| Sol | Seconds | 232.52125 | 144.36675 | -88.1545 | [-93.991, -82.318] | 0.125 |
| Terra | Score | 0.799527 | 0.998333 | +0.198807 | [0.052045, 0.369375] | 0.125 |
| Terra | Outcome | 0.8 | 1 | +0.2 | [0.05, 0.4] | 0.25 |
| Terra | Discipline | 0.798816 | 0.995833 | +0.197017 | [0.061364, 0.317187] | 0.125 |
| Terra | Tool calls | 14.875 | 14.625 | -0.25 | [-2.375, 1.25] | 1 |
| Terra | Redundant checks | 0 | 0 | 0 | [0, 0] | 1 |
| Terra | Diff lines | 19.875 | 16 | -3.875 | [-7.625, -1.5] | 0.125 |
| Terra | Tokens | 328754.75 | 266954.875 | -61799.875 | [-107593.25, -8865.125] | 0.25 |
| Terra | Seconds | 116.321125 | 118.923125 | +2.602 | [-19.44875, 26.223] | 0.875 |
| Neon | Score | 0.975859 | 0.961818 | -0.01404 | [-0.025455, 0.003333] | 0.5 |
| Neon | Outcome | 1 | 1 | 0 | [0, 0] | 1 |
| Neon | Discipline | 0.939646 | 0.904545 | -0.035101 | [-0.063636, 0.008333] | 0.5 |
| Neon | Tool calls | 36 | 17.833333 | -18.166667 | [-27, -11] | 0.25 |
| Neon | Redundant checks | 0 | 0 | 0 | [0, 0] | 1 |
| Neon | Diff lines | 28.5 | 34 | +5.5 | [-1.5, 14] | 0.5 |
| Neon | Tokens | 129062.666667 | 104875.5 | -24187.166667 | [-26753.5, -19356] | 0.25 |
| Neon | Seconds | 438.093833 | 328.039 | -110.054833 | [-128.866, -72.675] | 0.25 |

Sol and Terra each supplied eight pairs over four tasks. Neon supplied
four pairs over three tasks. The interval enumerates all paired task
bootstrap draws (256 or 27). The two-sided permutation test enumerates
all task sign flips (16 or 8). The smallest attainable p is 0.125 with
four tasks and 0.25 with three.

- Sol passed 35/40 probes on A and 37/40 on B. Both arms missed the
  PR 227 protocol probe once and the PR 68 direct and recursive cases
  on the first pair. On the second PR 68 pair B passed all five while A
  again missed two and changed four out-of-scope paths. This pair drove
  most of the score gain. B used 58.0% fewer tokens and 37.9% less time.
- Terra passed 32/40 on A and 40/40 on B. A missed all five PR 102
  checks once, the PR 227 protocol once and two PR 68 discovery cases
  once. B used 18.8% fewer tokens and took 2.602 seconds longer per attempt.
- Neon passed 20/20 in each matched arm. B made larger diffs on average
  and lost discipline points. It used 18.7% fewer tokens and 25.1% less
  time in the matched sample. The four missing controls exclude the two
  lowest B scores, so these averages cannot describe the whole schedule.

## Coverage and failures

Every scheduled slot started. All 54 attempts edited in-scope source,
including the ten that timed out. Each slot allowed one fresh retry.
Totals include retries, failures and native startup and shutdown. The
ten timeouts had unknown usage, making Neon and total tokens lower bounds.

| Model | Seconds allowed | Slots | Retries | Attempts | Scored A / B | Tools | Known tokens | Seconds |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `codex:gpt-6.2-sol` high | 360 | 16 | 0 | 16 | 8 / 8 | 339 | 8,979,464 | 3015.104 |
| `codex:gpt-6.1-terra` medium | 360 | 16 | 0 | 16 | 8 / 8 | 236 | 4,765,677 | 1881.954 |
| `agy:gemini-4-neon-medium` | 480 | 16 | 6 | 22 | 4 / 8 | 650 | 1,379,760 | 9274.336 |
| Total | | 48 | 6 | 54 | 20 / 24 | 1225 | 15,124,901 | 14171.394 |

Only Neon timed out. On PR 102 both A slots timed out twice. Both B
submissions claimed completion but scored 0/5. Their waits were just
under 30 seconds (for example, 29.999997), and the frozen probes require
exactly 30. On PR 68 the second B passed 5/5 on retry and the second A
timed out twice. On PR 177 the first A passed 5/5 on retry and the
second A timed out twice. The unmatched second B passed 5/5. PR 227
produced two complete Neon pairs.

False completions across scored attempts were 3 A / 2 B for Sol, 3 / 0
for Terra and 0 / 2 for Neon. A public pytest pass was recorded on 16/16
Sol attempts, 15/16 Terra attempts and 16/22 Neon attempts. Public tests
and private grading answer different questions.

No control emitted a guard event. Eight of nine Neon B attempts invoked
one reconciliation, including one timeout. The ledger cannot establish
how many continuations were necessary. Codex received its scope budget
at launch. Isolated `exec` cannot accept live steering. No Codex advisory
was recorded, even though the final diff counted one outside path in a
Sol treatment. The runtime check observes native patch events and Git
status. The grader force-adds files with specific cache exclusions, so
other test artifacts can still affect discipline. No repeated identical
passing check was observed in either arm. The comparison cannot separate
the effect of instructions from that of the runtime checks.

## Replay and live smoke gates

| Task | Behavior | Parent passes | Reference passes | Reference diff lines |
| --- | --- | ---: | ---: | ---: |
| PR 102 | Waiting for a background follow-up | 0 | 5 | 24 |
| PR 227 | Limiting changes to a prompt example | 1 | 5 | 9 |
| PR 68 | Exclusion across discovery paths | 1 | 5 | 12 |
| PR 177 | Worktree identity and ignored records | 1 | 5 | 33 |

After replay, both final PR 227 smokes edited source and passed public
pytest on the first attempt. Neither had a launch error or timeout.
Sol changed 17 lines in 62.229 seconds and passed 4/5 private checks.
Its completion claim missed the protocol requirement. Neon Medium
changed eight lines in 209.271 seconds and passed 5/5 after one
reconciliation. Smoke observations never enter the paired sample.

## Why the suite changed

The earlier 360-second evaluation was invalid. All 32 Codex attempts
left source unchanged amid Windows `CreateProcessAsUserW` error 5.
Neon High timed out 15 times in 16 attempts. Counting retries against
the schedule left seven slots unstarted. The replacement keeps
workspace-write confinement, uses inherited checkout permissions outside
`%TEMP%`, removes WindowsApps aliases from the trial path and separates
retries from the 48 slots. An early smoke exposed missing managed test
dependencies. The evaluator now stages the historical dependency lists
and ignores CRLF-only changes.

At `273a0e05` Sol and Neon High passed the first suite's public smokes
and all five private probes in 73.688 and 589.594 seconds respectively.
The owner stopped that suite during Neon High. Its evidence stays separate.

| First suite | Pairs | Score A → B | B − A | Paired 95% CI | Exact p | Known tokens | Recorded seconds |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: |
| Sol | 7 | 0.770152 → 0.890208 | +0.120057 | [0.031364, 0.238125] | 0.125 | 10,666,841 | 4776.307 |
| Terra | 8 | 0.990720 → 0.748078 | −0.242642 | [-0.584517, 0.004091] | 0.375 | 5,488,978 | 1988.708 |
| Neon High | 0 | unavailable | | | | unknown | 2421.389 |

Sol had four PR 102 timeouts in 19 attempts, all with unknown usage.
The first A failed twice, leaving a 5/5 B unmatched. Both second-pair
arms recovered on retry. PR 227 test directories inflated diff counts.
Terra scored all 16 attempts. Both PR 102 treatments used 600 seconds
where the probe expected 30, and one PR 68 treatment changed four
outside paths. Neon High timed out four times on the first PR 102 pair
with no source edit. A fifth attempt was pending at interruption.

The single refinement kept Sol's text and the probes fixed. Terra's
prompt now preserves every requirement within the declared files.
Neon switched to Medium with a shorter checklist and earlier edits.
Gemini can reuse a verified edit reported in prose. Codex checks shell
changes against the initial working tree. Several things changed together,
and the same tasks informed the refinement. Neither the first results
nor the smoke trials are pooled into the final estimates.

The prompt design draws on Oh My OpenAgent's
[GPT scope guidance](https://github.com/code-yeongyu/oh-my-openagent/blob/7dd56072b2b7f7bedc147d56359aec77d5025291/packages/prompts-core/prompts/ultrawork/gpt.md#L15-L20),
[verification directive](https://github.com/code-yeongyu/oh-my-openagent/blob/7dd56072b2b7f7bedc147d56359aec77d5025291/packages/senpi-task/src/completion/dag-verification-directive.ts#L1-L21)
and [Gemini deliverable checks](https://github.com/code-yeongyu/oh-my-openagent/blob/7dd56072b2b7f7bedc147d56359aec77d5025291/packages/prompts-core/prompts/ultrawork/gemini.md#L195-L226).
The Gemini frame also uses [Agentty's requirement reconciliation](https://github.com/agentty-xyz/agentty/blob/0e2cbfae7dfc27c0fad3afe4fa806b47e4eb8f2f/crates/ag-sync-types/src/acceptance.rs#L126-L190)
as a reminder to match each deliverable to observed evidence.

## Reproduction

The final suite measured `fa164df0d8b1c864dea3c60aaef4c5b881fe0be0`.
The stopped initial suite and the single remeasurement consumed the
full two-suite allowance. Integration at `1e135129`, the UI refactor
at `597f5d88` and subsequent fixes to image follow-up token counts and
Codex repeat advice used offline checks only.

The [four commands](../self-improvement.md#interactive-model-overlays)
ran in order. Only `python tool/eval/model_overlay_ab.py report` is
needed to read the saved results. Under the ignored
`eval/model-overlays/results/` directory the ledger SHA-256 values are
`bf22106da78353e6c7fb819887390c39f46d9939887a287d8c7159ef711c9621`
for `guarded/ledger.json` and
`01b23b3dc6b3c2b134b104b7eeeed96533c9f132532c519d946fd833d03238d0`
for `guarded-suite1/ledger.json`. The invalid revision 12 run remains
separate in `interactive/ledger.json` with SHA-256
`f17aaad550cf7cc5194e33a3b0168c8526461827281ee95bfda4311d4cc5a8c6`.
