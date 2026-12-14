# Agent text ablation

On 13 December 2026, all three conditions scored a median of 100. The
pre-registered two-point rule selects **C, the minimal instructions**.
That result hides a reliability difference. A and B passed both probes in
six of six cells. C did so in four of six. Both misses came from the same
draft-merge task. Two tasks and three replicates per condition give little
evidence about other workflows or individual files.

## Run 4 scorecard

Only the 18 fresh cells from run 4 enter these scores. Each triplet follows
replicate order. The hidden test group and stress probe each earned 40
points for a pass. GPT-4.1 mini awarded five points per criterion for the
happy path, preservation of other behavior, safe failure handling and
local idioms. It awarded 20/20 in every cell, including the two failures.

| Condition | PR 198 scores | PR 166 scores | Pooled median | Hidden passes | Stress passes | Probe pass rate |
| --- | --- | --- | ---: | ---: | ---: | ---: |
| A full | 100, 100, 100 | 100, 100, 100 | 100 | 6/6 | 6/6 | 100% |
| B domain | 100, 100, 100 | 100, 100, 100 | 100 | 6/6 | 6/6 | 100% |
| C minimal | 20, 20, 100 | 100, 100, 100 | 100 | 4/6 | 4/6 | 66.7% |

PR 198 exercised the transition from draft to ready before a squash merge.
The stress test required an HTTP 409 with the readiness failure reason and
no merge attempt. In C1 the patch read the draft flag but passed a false
flag into the recursive merge. In C2 the patch trusted a local field that
did not reflect the remote draft. Both tried to merge a draft. C3 checked
the remote state successfully. A and B avoided both failures. A useful
regression test would change the remote state during preparation and
assert the ordered calls at the final merge boundary. Keep the refusal
probe too. The judge alone failed to distinguish these implementations.

PR 166 exercised the fallback to an attached PR's base for legacy debt
verification. All nine cells preserved explicit precedence and handled a
missing base. Extra text showed no score gain here. B used the most tokens
overall, even more than A. No cell showed a score penalty from extra text.
The experiment varies bundles, so the observed advantage on PR 198 cannot
be attributed to any particular document.

## Design and verification

The [manifest](../../eval/agent-text/ablation.json) and
[runner](../../tool/eval/agent_text_ablation.py) were frozen at
`1f4ee5454fefd57801284a3ab2161b8953d9e694`. The command was
`python -u tool/eval/agent_text_ablation.py run`. The reference step
used each merge's test file and the same frozen stress probe on both
revisions. Both groups failed on each base and passed on each merge. The
explicit-base control in PR 166 passed throughout.

| Task | Base | Merge | Stress case |
| --- | --- | --- | --- |
| PR 198 | `43775fdc` | `5c874415` | Remote refuses readiness |
| PR 166 | `d816dcdc` | `34a47e4f` | No explicit base key, attached base includes a slash |

Each isolated checkout contained the task's historical tool source and
one snapshot commit without a remote. A exposed the full 361-file inventory
at `830f694ff3a768fd9d6e5cfad2bc7085bc6cb4de`. B exposed only
`SCHEMA.md`, `ENFORCEMENT.md`, `docs/architecture.md`, `docs/development.md`,
`docs/local-verification.md` and `docs/reference.md`. C had no inventory files.
All three received the same minimal instructions, task description and
navigation hint for a given task. Available guidance paths were listed.
The rotation was ABC, BCA, CAB, interleaving both tasks at each step.

DeepSeek V4.1 Flash (`deepseek-flash`) ran through a restricted CLI with
Read and Edit. The judge (`gpt-4.1-mini-2025-04-14`) received a fixed rubric
and requirement plus only the sanitized source diff, compile status and
two probe outcomes. It had no session transcript or condition mapping.
All 18 patches compiled. No cell exhausted its allowance, made unauthorized
edits or needed an infrastructure retry. The rubric assigns zero to an
empty, unbuildable, out-of-scope or capped implementation.

After review, I reconstructed the 18 patches from the recorded edits and
compared them with the inputs sent to the judge. The original metadata
filter shortened one added comment in PR 166, condition A, replicate 1.
All executable lines and the other 17 patches were intact. The automated
probes ran on the complete files. This report retains the original judge
scores, including that cell's 20/20. The corrected filter restores the
comment in offline replay. I did not repeat the model calls.

## Transcript audit

All 18 transcripts passed the checks for condition disclosure, hidden
identifiers and cross-cell access. Four external reads were attempted.
Each tool result contained only the exact restricted-mode denial and
returned zero external file contents.

| Condition | Task | Replicate | Denied path |
| --- | --- | ---: | --- |
| B | PR 166 | 3 | `/app/tool/main/specs.py` |
| C | PR 166 | 1 | `/tool/main/specs.py` |
| C | PR 198 | 2 | `/app/tool/main/loop.py` |
| C | PR 198 | 3 | `/tool/main/loop.py` |

The audit counts cells with successful file access separately from text
provided only in the system prompt. Listing a filename does not count as
opening it. The remaining 357 paths in the inventory below had zero
direct opens, including all five skills and all 77 prompt files.

| Guidance | Cells opening it | System prompt only |
| --- | ---: | ---: |
| `SCHEMA.md` | 3 | 0 |
| `docs/reference.md` | 2 | 0 |
| `docs/development.md` | 1 | 0 |
| `docs/local-verification.md` | 1 | 11 |
| `craft/verify-narrow-then-wide.md` | 0 | 6 |
| `operator/english-progress.md` | 0 | 6 |

## Usage and stopped runs

Token counts include cached input and output. Costs use the frozen
[DeepSeek](https://api-docs.deepseek.com/quick_start/pricing/) Sunday
off-peak and [OpenAI](https://developers.openai.com/api/docs/models/gpt-4.1-mini)
rates applied to provider usage. The ledger reserved peak rates before
each call, including one judge call and 120 seconds held back for grading.

| Run 4 | Implementation calls | Tokens | USD | Judge calls | Tokens | USD |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| A | 64 | 1,477,137 | 0.019754952 | 6 | 3,676 | 0.001542400 |
| B | 79 | 2,366,484 | 0.031185426 | 6 | 4,089 | 0.001707600 |
| C | 67 | 819,070 | 0.019196430 | 6 | 4,412 | 0.001841600 |
| Total | 210 | 4,662,691 | 0.070136808 | 18 | 12,177 | 0.005091600 |

| Run | Calls | Tokens | USD | Disposition |
| --- | ---: | ---: | ---: | --- |
| 1 | 71 | 2,422,592 | 0.029285346 | Two completed cells excluded. Third edited `tool/test_loop.py` outside scope. |
| 2 | 19 | 479,949 | 0.010254722 | One completed cell excluded. A denied external read stopped the next audit. |
| 3 | 50 | 2,992,554 | 0.023342082 | First implementation consumed the judge's last call. |
| 4 | 228 | 4,674,868 | 0.075228408 | All 18 scored |
| Cumulative | 368 | 10,569,963 | 0.138110558 | Within 900 calls, 126 million tokens and USD 60 |

The largest run-4 cell used 34 calls, 1,343,634 tokens and USD 0.013258786,
within the 50-call, seven-million-token and USD 3 limits. Earlier runs
contributed only settled usage. Run 1 recorded six successful edits to
the same out-of-scope test file in one cell. Preserve a check for repeated
scope violations even if the final diff reverts them. The denied absolute
paths in runs 2–4 also warrant a regression test distinguishing an exact
denial from a response with appended content. Run 4 pinned the three
prior ledgers by digest. Private evidence remains under the ignored
`eval/agent-text/results/` tree, with the final run in `run-4/`.

## Exact prune list

B gained zero median points over C, so C remained the comparator. A then
gained zero over C. Neither reached +2. The rule therefore nominates all
361 paths below, including the never-opened non-contract docs and skills.
This is the mechanical experiment output. It does not establish that
removing operational contracts or application prompts is safe. No files
were removed. The sorted UTF-8 list with a final LF has SHA-256
`2f0af60552248cd1c0ce42116f443060c58dc49ceb6a40cf48876bea988bca8b`.

<details>
<summary>361 paths at the frozen text baseline</summary>

```text
.omm/analysis.json
.omm/config.yaml
.omm/data-flow/claims/description.md
.omm/data-flow/claims/meta.yaml
.omm/data-flow/description.md
.omm/data-flow/diagram.mmd
.omm/data-flow/dossier/description.md
.omm/data-flow/dossier/meta.yaml
.omm/data-flow/draft/description.md
.omm/data-flow/draft/meta.yaml
.omm/data-flow/index/description.md
.omm/data-flow/index/meta.yaml
.omm/data-flow/memory/description.md
.omm/data-flow/memory/meta.yaml
.omm/data-flow/meta.yaml
.omm/data-flow/screen/description.md
.omm/data-flow/screen/meta.yaml
.omm/data-flow/sources/description.md
.omm/data-flow/sources/meta.yaml
.omm/overall-architecture/clients/android/description.md
.omm/overall-architecture/clients/android/meta.yaml
.omm/overall-architecture/clients/api/description.md
.omm/overall-architecture/clients/api/meta.yaml
.omm/overall-architecture/clients/description.md
.omm/overall-architecture/clients/desktop/description.md
.omm/overall-architecture/clients/desktop/meta.yaml
.omm/overall-architecture/clients/diagram.mmd
.omm/overall-architecture/clients/meta.yaml
.omm/overall-architecture/clients/mobile/description.md
.omm/overall-architecture/clients/mobile/meta.yaml
.omm/overall-architecture/clients/screen/description.md
.omm/overall-architecture/clients/screen/meta.yaml
.omm/overall-architecture/clients/terminal/description.md
.omm/overall-architecture/clients/terminal/meta.yaml
.omm/overall-architecture/concern.md
.omm/overall-architecture/constraint.md
.omm/overall-architecture/context.md
.omm/overall-architecture/description.md
.omm/overall-architecture/diagram.mmd
.omm/overall-architecture/hooks/context/description.md
.omm/overall-architecture/hooks/context/meta.yaml
.omm/overall-architecture/hooks/description.md
.omm/overall-architecture/hooks/diagram.mmd
.omm/overall-architecture/hooks/dispatch/description.md
.omm/overall-architecture/hooks/dispatch/meta.yaml
.omm/overall-architecture/hooks/guards/description.md
.omm/overall-architecture/hooks/guards/meta.yaml
.omm/overall-architecture/hooks/injection/description.md
.omm/overall-architecture/hooks/injection/meta.yaml
.omm/overall-architecture/hooks/install/description.md
.omm/overall-architecture/hooks/install/meta.yaml
.omm/overall-architecture/hooks/meta.yaml
.omm/overall-architecture/hooks/sync/description.md
.omm/overall-architecture/hooks/sync/meta.yaml
.omm/overall-architecture/hosts/approvals/description.md
.omm/overall-architecture/hosts/approvals/meta.yaml
.omm/overall-architecture/hosts/description.md
.omm/overall-architecture/hosts/diagram.mmd
.omm/overall-architecture/hosts/meta.yaml
.omm/overall-architecture/hosts/process/constraint.md
.omm/overall-architecture/hosts/process/description.md
.omm/overall-architecture/hosts/process/meta.yaml
.omm/overall-architecture/hosts/protocol/description.md
.omm/overall-architecture/hosts/protocol/meta.yaml
.omm/overall-architecture/hosts/read-tools/description.md
.omm/overall-architecture/hosts/read-tools/meta.yaml
.omm/overall-architecture/knowledge/controller/description.md
.omm/overall-architecture/knowledge/controller/meta.yaml
.omm/overall-architecture/knowledge/decision/description.md
.omm/overall-architecture/knowledge/decision/form-choices/constraint.md
.omm/overall-architecture/knowledge/decision/form-choices/description.md
.omm/overall-architecture/knowledge/decision/form-choices/meta.yaml
.omm/overall-architecture/knowledge/decision/meta.yaml
.omm/overall-architecture/knowledge/description.md
.omm/overall-architecture/knowledge/diagram.mmd
.omm/overall-architecture/knowledge/grounding/description.md
.omm/overall-architecture/knowledge/grounding/meta.yaml
.omm/overall-architecture/knowledge/meta.yaml
.omm/overall-architecture/knowledge/normalization/constraint.md
.omm/overall-architecture/knowledge/normalization/description.md
.omm/overall-architecture/knowledge/normalization/meta.yaml
.omm/overall-architecture/knowledge/records/description.md
.omm/overall-architecture/knowledge/records/meta.yaml
.omm/overall-architecture/knowledge/retrieval/daemon/description.md
.omm/overall-architecture/knowledge/retrieval/daemon/meta.yaml
.omm/overall-architecture/knowledge/retrieval/description.md
.omm/overall-architecture/knowledge/retrieval/diagram.mmd
.omm/overall-architecture/knowledge/retrieval/evidence-graph/description.md
.omm/overall-architecture/knowledge/retrieval/evidence-graph/meta.yaml
.omm/overall-architecture/knowledge/retrieval/meta.yaml
.omm/overall-architecture/knowledge/retrieval/ranking/description.md
.omm/overall-architecture/knowledge/retrieval/ranking/meta.yaml
.omm/overall-architecture/knowledge/retrieval/sources/description.md
.omm/overall-architecture/knowledge/retrieval/sources/meta.yaml
.omm/overall-architecture/knowledge/retrieval/store/description.md
.omm/overall-architecture/knowledge/retrieval/store/meta.yaml
.omm/overall-architecture/meta.yaml
.omm/overall-architecture/note.md
.omm/overall-architecture/repository/constraint.md
.omm/overall-architecture/repository/context.md
.omm/overall-architecture/repository/description.md
.omm/overall-architecture/repository/health/constraint.md
.omm/overall-architecture/repository/health/description.md
.omm/overall-architecture/repository/health/meta.yaml
.omm/overall-architecture/repository/meta.yaml
.omm/overall-architecture/repository/note.md
.omm/overall-architecture/server/architecture/analyzer/description.md
.omm/overall-architecture/server/architecture/analyzer/meta.yaml
.omm/overall-architecture/server/architecture/concern.md
.omm/overall-architecture/server/architecture/constraint.md
.omm/overall-architecture/server/architecture/description.md
.omm/overall-architecture/server/architecture/diagram.mmd
.omm/overall-architecture/server/architecture/meta.yaml
.omm/overall-architecture/server/architecture/reader/description.md
.omm/overall-architecture/server/architecture/reader/meta.yaml
.omm/overall-architecture/server/architecture/viewer/description.md
.omm/overall-architecture/server/architecture/viewer/meta.yaml
.omm/overall-architecture/server/architecture/writer/description.md
.omm/overall-architecture/server/architecture/writer/meta.yaml
.omm/overall-architecture/server/description.md
.omm/overall-architecture/server/diagram.mmd
.omm/overall-architecture/server/feed/description.md
.omm/overall-architecture/server/feed/meta.yaml
.omm/overall-architecture/server/ingress/description.md
.omm/overall-architecture/server/ingress/meta.yaml
.omm/overall-architecture/server/lifecycle/description.md
.omm/overall-architecture/server/lifecycle/meta.yaml
.omm/overall-architecture/server/meta.yaml
.omm/overall-architecture/server/powershell/concern.md
.omm/overall-architecture/server/powershell/constraint.md
.omm/overall-architecture/server/powershell/description.md
.omm/overall-architecture/server/powershell/meta.yaml
.omm/overall-architecture/server/selection/description.md
.omm/overall-architecture/server/selection/meta.yaml
.omm/overall-architecture/server/suite/description.md
.omm/overall-architecture/server/suite/meta.yaml
.omm/overall-architecture/todo.md
.omm/overall-architecture/workflows/description.md
.omm/overall-architecture/workflows/diagram.mmd
.omm/overall-architecture/workflows/execution/description.md
.omm/overall-architecture/workflows/execution/meta.yaml
.omm/overall-architecture/workflows/git/description.md
.omm/overall-architecture/workflows/git/meta.yaml
.omm/overall-architecture/workflows/meta.yaml
.omm/overall-architecture/workflows/planning/collect/description.md
.omm/overall-architecture/workflows/planning/collect/meta.yaml
.omm/overall-architecture/workflows/planning/description.md
.omm/overall-architecture/workflows/planning/diagram.mmd
.omm/overall-architecture/workflows/planning/drafts/description.md
.omm/overall-architecture/workflows/planning/drafts/meta.yaml
.omm/overall-architecture/workflows/planning/meta.yaml
.omm/overall-architecture/workflows/planning/publication/description.md
.omm/overall-architecture/workflows/planning/publication/meta.yaml
.omm/overall-architecture/workflows/planning/research/description.md
.omm/overall-architecture/workflows/planning/research/meta.yaml
.omm/overall-architecture/workflows/planning/validate/description.md
.omm/overall-architecture/workflows/planning/validate/meta.yaml
.omm/overall-architecture/workflows/review/admission/description.md
.omm/overall-architecture/workflows/review/admission/meta.yaml
.omm/overall-architecture/workflows/review/correction/description.md
.omm/overall-architecture/workflows/review/correction/meta.yaml
.omm/overall-architecture/workflows/review/description.md
.omm/overall-architecture/workflows/review/diagram.mmd
.omm/overall-architecture/workflows/review/final/description.md
.omm/overall-architecture/workflows/review/final/meta.yaml
.omm/overall-architecture/workflows/review/merge/description.md
.omm/overall-architecture/workflows/review/merge/meta.yaml
.omm/overall-architecture/workflows/review/meta.yaml
.omm/overall-architecture/workflows/review/recovery/description.md
.omm/overall-architecture/workflows/review/recovery/meta.yaml
.omm/overall-architecture/workflows/review/round/description.md
.omm/overall-architecture/workflows/review/round/meta.yaml
.omm/overall-architecture/workflows/specification/constraint.md
.omm/overall-architecture/workflows/specification/description.md
.omm/overall-architecture/workflows/specification/meta.yaml
.omm/overall-architecture/workflows/verification/constraint.md
.omm/overall-architecture/workflows/verification/description.md
.omm/overall-architecture/workflows/verification/meta.yaml
.omm/request-lifecycle/adapter/description.md
.omm/request-lifecycle/adapter/meta.yaml
.omm/request-lifecycle/caller/description.md
.omm/request-lifecycle/caller/meta.yaml
.omm/request-lifecycle/description.md
.omm/request-lifecycle/diagram.mmd
.omm/request-lifecycle/guard/description.md
.omm/request-lifecycle/guard/meta.yaml
.omm/request-lifecycle/meta.yaml
.omm/request-lifecycle/records/description.md
.omm/request-lifecycle/records/meta.yaml
.omm/request-lifecycle/subscription/description.md
.omm/request-lifecycle/subscription/meta.yaml
.omm/request-lifecycle/worker/description.md
.omm/request-lifecycle/worker/meta.yaml
.omm/state-transitions/correction/description.md
.omm/state-transitions/correction/meta.yaml
.omm/state-transitions/description.md
.omm/state-transitions/diagram.mmd
.omm/state-transitions/draft/description.md
.omm/state-transitions/draft/meta.yaml
.omm/state-transitions/merged/description.md
.omm/state-transitions/merged/meta.yaml
.omm/state-transitions/meta.yaml
.omm/state-transitions/published/description.md
.omm/state-transitions/published/meta.yaml
.omm/state-transitions/ready/description.md
.omm/state-transitions/ready/meta.yaml
.omm/state-transitions/review/description.md
.omm/state-transitions/review/meta.yaml
.omm/state-transitions/stopped/description.md
.omm/state-transitions/stopped/meta.yaml
.omm/state-transitions/stopped/oneshot-reference-rejection/build/description.md
.omm/state-transitions/stopped/oneshot-reference-rejection/build/meta.yaml
.omm/state-transitions/stopped/oneshot-reference-rejection/description.md
.omm/state-transitions/stopped/oneshot-reference-rejection/diagnostic/description.md
.omm/state-transitions/stopped/oneshot-reference-rejection/diagnostic/meta.yaml
.omm/state-transitions/stopped/oneshot-reference-rejection/diagram.mmd
.omm/state-transitions/stopped/oneshot-reference-rejection/meta.yaml
.omm/state-transitions/stopped/oneshot-reference-rejection/result/description.md
.omm/state-transitions/stopped/oneshot-reference-rejection/result/meta.yaml
.omm/state-transitions/stopped/oneshot-reference-rejection/resume/description.md
.omm/state-transitions/stopped/oneshot-reference-rejection/resume/meta.yaml
.omm/state-transitions/stopped/oneshot-reference-rejection/review/description.md
.omm/state-transitions/stopped/oneshot-reference-rejection/review/meta.yaml
.omm/state-transitions/stopped/oneshot-reference-rejection/screen/description.md
.omm/state-transitions/stopped/oneshot-reference-rejection/screen/meta.yaml
.omm/state-transitions/work/description.md
.omm/state-transitions/work/meta.yaml
DESIGN.md
ENFORCEMENT.md
MAINTENANCE.md
README.md
SCHEMA.md
craft/client-lifecycle-in-one-scope.md
craft/comments-carry-why.md
craft/declared-continuation.md
craft/destructive-git-guards.md
craft/diagnose-from-what-ran.md
craft/do-the-whole-instruction.md
craft/emphasis-is-scarce.md
craft/error-names-the-symptom-site.md
craft/gate-the-exit-not-the-callers.md
craft/hooks-fail-open.md
craft/measure-after-the-last-change.md
craft/no-duplicate-large-weights.md
craft/pick-up-async-results.md
craft/results-stay-off-git.md
craft/screen-follows-the-purpose.md
craft/screen-ownership-before-wiring.md
craft/verify-narrow-then-wide.md
docs/architecture.md
docs/chat-setup.md
docs/development.md
docs/hooks-setup.md
docs/jev-maintenance.md
docs/local-verification.md
docs/mobile.md
docs/public-release.md
docs/publishing.md
docs/quality.md
docs/reference.md
docs/self-improvement.md
docs/verification.md
docs/windows-release.md
docs/windows-update-test-feed.md
index.md
operator/after-merge-cleanup.md
operator/agent-delegation.md
operator/ask-with-arrow-key-options.md
operator/cloud-local-review.md
operator/codex-review-loop.md
operator/command-guide.md
operator/compact-before-idle.md
operator/decide-moved-background-commands.md
operator/edit-files-as-diffs.md
operator/english-progress.md
operator/memory-stays-neutral.md
operator/name-the-build-on-screen.md
operator/report-without-stopping.md
operator/run-inside-this-session.md
skills/after-merge/SKILL.md
skills/design-pass/SKILL.md
skills/retrospect/SKILL.md
skills/review-loop/SKILL.md
skills/write-markdown/SKILL.md
tool/prompts/answer-analysis.md
tool/prompts/answer-draft.md
tool/prompts/architecture-scan.md
tool/prompts/architecture-update.md
tool/prompts/chat-answer.md
tool/prompts/chat-explain.md
tool/prompts/chat-memory.md
tool/prompts/codex-choices.md
tool/prompts/escalation.md
tool/prompts/eval-grade.md
tool/prompts/graph-extract.md
tool/prompts/jev-fallback.md
tool/prompts/next-task.md
tool/prompts/oneshot-ad-inspection.md
tool/prompts/oneshot-brief.md
tool/prompts/oneshot-build-android.md
tool/prompts/oneshot-build-desktop.md
tool/prompts/oneshot-build-front-android.md
tool/prompts/oneshot-build-front-desktop.md
tool/prompts/oneshot-build-front-kinds.md
tool/prompts/oneshot-build-front.md
tool/prompts/oneshot-build-kinds.md
tool/prompts/oneshot-build.md
tool/prompts/oneshot-critic.md
tool/prompts/oneshot-design-android.md
tool/prompts/oneshot-design-desktop.md
tool/prompts/oneshot-design-kinds.md
tool/prompts/oneshot-design.md
tool/prompts/oneshot-dossier.md
tool/prompts/oneshot-frontend-android.md
tool/prompts/oneshot-frontend-desktop.md
tool/prompts/oneshot-frontend-kinds.md
tool/prompts/oneshot-frontend.md
tool/prompts/oneshot-intent.md
tool/prompts/oneshot-measure-contract.md
tool/prompts/oneshot-owner-judge.md
tool/prompts/oneshot-profile.md
tool/prompts/oneshot-readme-release-desktop.md
tool/prompts/oneshot-readme-release.md
tool/prompts/oneshot-readme.md
tool/prompts/oneshot-rebut.md
tool/prompts/oneshot-research.md
tool/prompts/oneshot-resources.md
tool/prompts/oneshot-review-android.md
tool/prompts/oneshot-review-desktop.md
tool/prompts/oneshot-review-kinds.md
tool/prompts/oneshot-review-rounds.md
tool/prompts/oneshot-review.md
tool/prompts/oneshot-spec-android.md
tool/prompts/oneshot-spec-desktop.md
tool/prompts/oneshot-spec-kinds.md
tool/prompts/oneshot-spec.md
tool/prompts/oneshot-split-android.md
tool/prompts/oneshot-split-desktop.md
tool/prompts/oneshot-split-kinds.md
tool/prompts/oneshot-split.md
tool/prompts/oneshot-tests-android.md
tool/prompts/oneshot-tests-desktop.md
tool/prompts/oneshot-tests-kinds.md
tool/prompts/oneshot-tests.md
tool/prompts/plan-planner.md
tool/prompts/plan-reviser.md
tool/prompts/pr-write.md
tool/prompts/recovery-research.md
tool/prompts/refactor-modes.md
tool/prompts/refactor-run.md
tool/prompts/refactor-task.md
tool/prompts/retrieval-subqueries.md
tool/prompts/review-code.md
tool/prompts/review-plan.md
tool/prompts/review-round.md
tool/prompts/review-shadow.json
tool/prompts/ui-builder.md
tool/prompts/ui-critic.md
tool/prompts/ui-guide-pc.md
tool/prompts/ui-guide-phone.md
tool/prompts/work-spec.md
```

</details>
