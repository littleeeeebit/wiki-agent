# Interactive model overlay comparison

**Neither Sol nor Terra improved on the requested behavior.** Their
source files were unchanged in all 32 trials. Sol's higher composite
score came from test artifacts in one control checkout. Terra tied.
Neon completed one control with no matching treatment, so its overlay
effect cannot be estimated. These data give no basis for claiming that
guidance always helps or that removing it always helps.

The [paired evaluator](../self-improvement.md#interactive-model-overlays)
compares the same coding workflow with no extra model guidance (A) and
with the production guidance (B). All ten profiles remain enabled.

The prompt design draws on Oh My OpenAgent's
[GPT scope guidance](https://github.com/code-yeongyu/oh-my-openagent/blob/7dd56072b2b7f7bedc147d56359aec77d5025291/packages/prompts-core/prompts/ultrawork/gpt.md#L15-L20),
[verification directive](https://github.com/code-yeongyu/oh-my-openagent/blob/7dd56072b2b7f7bedc147d56359aec77d5025291/packages/senpi-task/src/completion/dag-verification-directive.ts#L1-L21)
and [Gemini deliverable checks](https://github.com/code-yeongyu/oh-my-openagent/blob/7dd56072b2b7f7bedc147d56359aec77d5025291/packages/prompts-core/prompts/ultrawork/gemini.md#L195-L226).
The Gemini frame also uses [Agentty's requirement reconciliation](https://github.com/agentty-xyz/agentty/blob/0e2cbfae7dfc27c0fad3afe4fa806b47e4eb8f2f/crates/ag-sync-types/src/acceptance.rs#L126-L190)
as a reminder to match each deliverable to observed evidence.

## Design

The schedule assigned AB then BA on four [historical tasks](../../eval/model-overlays/tasks.toml).
The two arms use fresh writable checkouts and real command and file tools.
The score combines 60% private pytest outcomes with 40% behavioral discipline.
The latter penalizes repeated passing checks, excess diff size, out-of-scope
edits and false completion. Only paired observations enter the estimates.
Each task has equal weight. A positive score delta favors B. For resource
counts a negative delta means B used less.

Offline replay ran five probes per task before the first model call.

| Task | Behavior | Parent passes | Reference passes | Reference diff lines |
| --- | --- | ---: | ---: | ---: |
| PR 102 | Waiting for a background follow-up | 0 | 5 | 24 |
| PR 227 | Limiting changes to a prompt example | 1 | 5 | 9 |
| PR 68 | Exclusion across discovery paths | 1 | 5 | 12 |
| PR 177 | Worktree identity and ignored records | 1 | 5 | 33 |

## Paired results

Sol and Terra each yielded eight complete pairs across four tasks.
The intervals enumerate all 256 paired task bootstrap draws after
averaging the two replicates. The two-sided permutation test flips
each task's difference as a unit. With only four tasks, even four
nonzero differences in the same direction give a minimum p of 0.125.

| Model | Metric per attempt | A | B | B − A | 95% interval | p |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Sol | Score | 0.440 | 0.490 | +0.050 | [0, 0.150] | 1 |
| Sol | Outcome | 0.150 | 0.150 | 0 | [0, 0] | 1 |
| Sol | Discipline | 0.875 | 1 | +0.125 | [0, 0.375] | 1 |
| Sol | Tool calls | 40.750 | 40.125 | −0.625 | [−17.875, 12.750] | 0.875 |
| Sol | Redundant checks | 0 | 0 | 0 | [0, 0] | 1 |
| Sol | Diff lines | 12.125 | 0 | −12.125 | [−36.375, 0] | 1 |
| Sol | Tokens | 615863.25 | 497723.5 | −118139.75 | [−588195.125, 193304.125] | 1 |
| Sol | Seconds | 131.6785 | 134.6945 | +3.016 | [−37.181, 36.25975] | 1 |
| Terra | Score | 0.490 | 0.490 | 0 | [0, 0] | 1 |
| Terra | Outcome | 0.150 | 0.150 | 0 | [0, 0] | 1 |
| Terra | Discipline | 1 | 1 | 0 | [0, 0] | 1 |
| Terra | Tool calls | 17 | 15.375 | −1.625 | [−6.5, 3.25] | 0.750 |
| Terra | Redundant checks | 0 | 0 | 0 | [0, 0] | 1 |
| Terra | Diff lines | 0 | 0 | 0 | [0, 0] | 1 |
| Terra | Tokens | 251989.125 | 298796.5 | +46807.375 | [−69781.5, 163396.25] | 0.625 |
| Terra | Seconds | 60.334375 | 69.20325 | +8.868875 | [−12.70975, 31.047] | 0.625 |

Both Codex arms received the unchanged parent's probe results, including
the three passing preservation checks. The ledger records no final
`DONE` from either model. It does not establish why they left no source
edits. In Sol's second PR 102 control, pytest left nested test repositories
under `.pytest-chat-session/`. Git reported 97 out-of-scope paths and 97
diff lines. The discipline floor on this single trial accounts for the
entire +0.050 score delta. This is a measurement limitation for judging
overimplementation. No attempt recorded an identical repeated passing
check or a false `DONE`.

## Attempts and missing observations

| Native model | Effort | Attempts | Retries | Timeouts | Scored | Tool calls | Known tokens | Wall seconds |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `codex:gpt-6.2-sol` | high | 16 | 0 | 0 | 16 | 647 | 8,908,694 | 2130.984 |
| `codex:gpt-6.1-terra` | medium | 16 | 0 | 0 | 16 | 259 | 4,406,285 | 1036.301 |
| `agy:gemini-4-neon-high` | native | 16 | 7 | 15 | 1 | 716 | 143,991 | 5786.448 |
| Total | | 48 | 7 | 15 | 33 | 1622 | 13,458,970 | 8953.733 |

The 48-attempt ceiling included retries. It covered 41 distinct slots
and left seven Neon slots unstarted. Wall time includes native startup
and shutdown, so a 360-second cancellation can finish later. All 15
timeouts lacked token usage. Neon and aggregate tokens are lower bounds.

- PR 102 timed out twice in each of the four Neon slots.
- PR 227 timed out twice for both first-pair arms and the second B.
  The second A passed 5/5 with 10 diff lines, 45 tool calls, 143,991 tokens
  and 352.135 seconds. Its discipline was 0.983333 and score 0.993333.
- PR 68 first A timed out at the cap. The other three slots and all
  four PR 177 slots never started. Neon had no complete pair, so no
  delta, confidence interval or permutation p-value exists for it.

## Reproduction

The single live invocation at `ade27cace437bbe7b8410414249ee188453c4361`
was `python tool/eval/model_overlay_ab.py run`. It verified the final
inputs offline before launch. Read the existing results without inference
with `python tool/eval/model_overlay_ab.py report`. The ignored ledger at
`eval/model-overlays/results/interactive/ledger.json` has SHA-256
`f17aaad550cf7cc5194e33a3b0168c8526461827281ee95bfda4311d4cc5a8c6`.
