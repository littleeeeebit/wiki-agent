# Interactive model overlay comparison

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

Each model gets AB then BA on four [historical tasks](../../eval/model-overlays/tasks.toml).
The two arms use fresh writable checkouts and real command and file tools.
The score combines 60% private pytest outcomes with 40% behavioral discipline.
The latter penalizes repeated passing checks, excess diff size, out-of-scope
edits and false completion. Only paired observations enter the estimates.
Each task has equal weight. A positive score delta favors B. For resource
counts a negative delta means B used less.

The live results will be recorded here from the private ledger.
