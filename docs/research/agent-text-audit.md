# Agent-facing text audit and mechanical enforcement inventory (Stage 1)

This document records the complete Stage 1 inventory and claim classification
for every tracked agent-facing text file in scope, the rules moved into
mechanical checks (`tool/doc_lint.py`, `tool/wiki/wikilib.py`, `tool/lint.py`,
`tool/test_lint.py`, `tool/test_prompt_contracts.py`), and the resulting
before/after byte counts after dead-prose deletion.

## Scope and exclusions

- In scope (361 tracked files): root `*.md` (6), `operator/` (14), `craft/`
  (17), `skills/` (5), top-level `docs/*.md` (15), `tool/prompts/` (77), and
  `.omm/` (227 files: 114 `.md`, 97 `.yaml`, 15 `.mmd`, 1 `.json`).
- Absent files confirmed: `git ls-files` contains zero occurrences of
  `AGENTS.md`, `CLAUDE.md`, or `.cursorrules` anywhere in the repository.
- Out of scope: untracked/local `.wiki/*` rules and `.wiki/decisions/`,
  historical `docs/plans/` and `docs/research/`, modifying `PROMPTS` in
  `tool/main/knowledge.py` or refitting `eval/jev/policy.json`, and running the
  Stage 2 blinded A/B/C ablation (`agent-text-blinded-ablation`).
- Generated audit dumps: no intermediate output is tracked under `eval/`
  (`eval/**/results/` remains gitignored).

## Summary by scope

| Scope | Files | Before (B) | After (B) | Delta (B) |
| --- | ---: | ---: | ---: | ---: |
| Root `*.md` | 6 | 70,742 | 69,758 | -984 |
| `operator/` | 14 | 42,458 | 24,590 | -17,868 |
| `craft/` | 17 | 70,506 | 37,706 | -32,800 |
| `skills/` | 5 | 19,164 | 17,518 | -1,646 |
| `docs/*.md` | 15 | 262,477 | 236,213 | -26,264 |
| `tool/prompts/` | 77 | 333,024 | 338,505 | +5,481 |
| `.omm/` | 227 | 89,055 | 90,777 | +1,722 |
| Total | 361 | 887,426 | 815,067 | -72,359 |

## Comparison with `40d53543`

The inventory compares Git blob sizes at `40d53543` and `ca4e1a3c`, after
merge maintenance refreshed the architecture. A zero in the Before column
marks a new file. The totals include the Korean README, the shadow rubric
and architecture metadata. The audit itself is excluded.

- All 31 hub pages retained their parsed front matter, including triggers,
  slots, links, repeat settings and enforcement declarations. Thirty rule
  paragraphs are byte-identical. The idle-compaction rule dropped a repeated
  explanation of how to change the window.
- Against main at `ec05f5b7`, all 76 Markdown prompts retained their sets of
  substitution keys and fenced examples. Renaming the completion fence, a front-end substitution
  key or a runner field now fails the prompt contracts.
- The baseline linter missed all 20 original planted document defects.
  The three conflict cases now also check that invalid entries cannot
  suppress a warning. The clean Markdown fixture covers code labels,
  fragments, titles, literal examples and external URLs.
- In `test_page_splits_only_suppress_the_missing_link` in `tool/test_lint.py`,
  `operator/a` and `craft/b` share the trigger `shared` but have no direct
  link. Both link to `craft/c`, which uses `other` and links back to both.
  These inbound links keep all three pages out of the orphan report.
  Adapters `alpha` and `beta` set the same slot to their respective names.
  Without a declaration, `lint --check` prints the missing link and exits 1.
  With `operator/a` declaring `craft/b` as `intended` or `unresolved`,
  it lists the split, omits the missing link and exits 0. All three cases
  retain the cross-adapter slot finding. Only valid entries from a list
  appear as declared pairs. Short targets, self-references and malformed
  entries leave the missing link visible. Valid siblings still count.
- The rendered messages for web, Android, desktop and mixed projects put
  the server gate after the completion report, including when only the
  server has a required secret. The ordinary runner skips approved
  measurement cases. Other cases must fail or error before implementation
  and can already pass after a design change. See
  `test_gate_only_checks_follow_the_build_report` and
  `test_runner_instructions_match_workspace_and_deferred_results` in
  `tool/test_oneshot_needs.py`. The desktop prompt names host programs
  while the server resolves their paths, covered by
  `test_the_pc_app_s4_prompts_name_its_tools_and_a_run_without_one_gets_none`
  in `tool/test_oneshot_desktop.py`.

These comparisons cover deterministic contracts. Measuring how often a
model follows each instruction belongs to the separate ablation experiment.

## Newly automated mechanical checks

| Claim / Contract | Automated in | Regression tests |
| --- | --- | --- |
| Hub `scope` matches directory (`operator`/`craft`) and valid `severity` | `tool/wiki/wikilib.py` (`metadata_errors`) | `tool/test_lint.py::test_doc_lint_planted_defects_turn_red` |
| Declared `enforce.pretooluse` script exists under `tool/` | `tool/lint.py` (`missing_hook_guards`) | `tool/test_lint.py::test_doc_lint_planted_defects_turn_red` |
| `slots` lists bare slot names and covers all `{slot}` placeholders | `tool/doc_lint.py` (`undeclared_slots`) | `test_doc_lint_planted_defects_turn_red`, `test_malformed_slots_report_the_page_without_hiding_other_findings` |
| `conflicts_with` lists full names of other pages. Structured entries require a valid `kind` and a nonblank text reason. | `tool/doc_lint.py` (`checked_conflicts`), `tool/lint.py` | `test_invalid_splits_never_hide_a_missing_link`, `test_valid_split_survives_a_malformed_sibling`, `test_page_splits_only_suppress_the_missing_link` |
| `index.md` covers all `operator/`, `craft/`, `skills/` entries | `tool/doc_lint.py` (`document_links`) | `tool/test_lint.py::test_doc_lint_planted_defects_turn_red` |
| Relative Markdown links in body text across root, `docs/*.md`, rules, skills | `tool/doc_lint.py` (`document_links`) | `test_index_and_doc_links_follow_markdown`, `test_only_body_links_count_for_hub_pages_skills_and_docs`, `test_bad_document_does_not_hide_other_findings` |
| An unreadable diagram, launcher or isolated module produces a finding without hiding later results | `tool/doc_lint.py` | `test_unreadable_source_keeps_independent_findings` |
| Project and shared audit examples select the right census files | `tool/test_trigger_audit.py` | `test_reference_limits_project_measurements_to_the_matching_census` |
| Tracked `.cmd` files at every depth stay pure ASCII and `tool/app.cmd` retains the exact `:halt` label | `tool/doc_lint.py` (`cmd_ascii_only`) | `test_doc_lint_planted_defects_turn_red`, `test_tracked_launchers_and_laya_modules_at_any_depth`, `test_launcher_requires_the_complete_failure_label` |
| No `laya/__init__.py` or absolute `tool` imports in tracked Python files under `laya/` | `tool/doc_lint.py` (`laya_isolation`) | `test_doc_lint_planted_defects_turn_red`, `test_tracked_launchers_and_laya_modules_at_any_depth` |
| `.omm/` paths kebab-case, valid filenames, no `graph`, `flowchart`, `subgraph` or `end` as node IDs | `tool/doc_lint.py` (`omm_structure`) | `test_doc_lint_planted_defects_turn_red`, `test_mermaid_keywords_only_in_node_positions` |
| `DESIGN.md` tokens match `web/src/index.css` | `tool/test_prompt_contracts.py` | `test_design_md_tokens_match_web_css`, `test_design_token_check_catches_drift` |
| `review-shadow.json` facets, prompt fences, and placeholders intact | `tool/test_prompt_contracts.py` | `test_review_shadow_json_matches_expected_facets`, `test_prompt_output_block_fences_remain_intact`, `test_each_example_needs_its_own_closing_fence`, `test_critical_protocol_markers_and_placeholders_intact` |

## Classification definitions

- Code/type restatement: prose repeating what existing code, types, tests,
  hooks, or sibling authoritative docs already define or enforce.
- Mechanically enforceable: deterministic rule or schema invariant suitable
  for `lint.py`, `doc_lint.py`, `repo_lint.py`, hooks, or contract tests with
  zero false positives.
- Irreducible judgment call: rule, design rationale, or workflow trade-off
  requiring model/human judgment (kept concise in `Rule.` / prose).

### How to read mixed entries

The classifications below apply by claim within each file. A page can
contain all three. The inventory names the subject of each claim group.
Use the following key for repeated structures.

| Where | Code or type restatement | Mechanically enforceable | Irreducible judgment |
| --- | --- | --- | --- |
| Hub pages | Hook internals, command scans, repeated rule summaries | Front matter, links, trigger syntax, slot references, repeat length, declared guards | Severity choice, trigger intent, exceptions, incident grounds and when to act |
| Skills | Descriptions of steps already performed by tools | Named hook checks, literal output formats and relative document links | Order of human actions, interpreting results, choosing when to stop |
| Root and operating guides | Implementation descriptions, component lists, test inventories and historical observations | Paths, schemas, token mappings and executable checks named in the tables | Ownership, setup choices, diagnosis, risk tolerance and acceptance decisions |
| Runtime prompts | Narration of server internals | Substitution keys, block syntax, required fields and fixed protocol text | Selecting evidence, deciding what to ask and interpreting the user’s intent |
| App structure | Observed behavior, architecture descriptions, diagrams and generated metadata | File and directory shape, reserved identifiers in node declarations | Maintainer constraints, concerns, follow-up work and interpretation of evidence |

Remove repeated implementation narration from instructions. Preserve source
examples that a producer must follow, operational references people need to
run a check, and architecture data consumed by the app. Mechanical eligibility
alone does not mean a new guard was installed. The automation table lists
the checks introduced by this audit.

## Root `*.md` (6 files)

| File | Before | After | Claim classification & action |
| --- | ---: | ---: | --- |
| `DESIGN.md` | 29,102 | 29,102 | Contract tests compare the light and dark palettes, map ladder, font families and base radius against `web/src/index.css`. The component list describes the app. Layout, spacing, type scale and screen purpose remain design guidance. |
| `ENFORCEMENT.md` | 7,875 | 7,436 | Five-layer ladder, Layer 2 budget semantics, and zero-FP policy are irreducible judgment calls; removed dangling restatement and duplicated `two doors` table already in `SCHEMA.md`. |
| `MAINTENANCE.md` | 9,506 | 9,014 | Judgment determines cadence, escalation and whether slot differences are expected. Cross-adapter comparisons are informational in `lint --check`. Documented that distinction and linked to the schema for page splits and withheld grounds. |
| `README.md` | 8,999 | 8,999 | Product behavior is reference material. Local links are checked. Choosing an installation path and explaining the product to Korean readers require judgment. |
| `SCHEMA.md` | 11,038 | 11,109 | Judgment determines ownership, severity and the reason for a split. Mechanical checks cover scope, severity, slots, script paths and conflict metadata. Clarified that a declared page pair suppresses the shared-trigger missing-link finding. |
| `index.md` | 4,222 | 4,098 | `doc_lint.document_links` checks listing completeness. Added 10 missing pages and skills and removed redundant census and graph prose. |

## `operator/` (14 files)

| File | Before | After | Claim classification & action |
| --- | ---: | ---: | --- |
| `operator/after-merge-cleanup.md` | 1,157 | 1,157 | Concise contract + irreducible judgment around post-merge sequence (`skills/after-merge`). |
| `operator/agent-delegation.md` | 3,552 | 1,763 | Irreducible cell-routing (`sol`/`astra`) and delegation judgment kept; `host_boundary.py` handles CLI guard; deleted repeated bullet restatements. |
| `operator/ask-with-arrow-key-options.md` | 3,660 | 2,055 | Async denial enforced by `enforce.deny` + `codex_pretool.py`; host-UI selection judgment kept; deleted duplicated bullets and prose. |
| `operator/cloud-local-review.md` | 2,090 | 2,090 | Concise cloud/local verification handoff contract and irreducible judgment calls. |
| `operator/codex-review-loop.md` | 2,669 | 2,669 | Concise dispatch ownership, slot contract, and irreducible review-loop judgment. |
| `operator/command-guide.md` | 2,221 | 2,221 | Concise tool-selection lookup table and `fd`/`jq` install behavior summary. |
| `operator/compact-before-idle.md` | 3,383 | 1,685 | Irreducible 400K/1h-cache guidance kept; deleted retired `keep-alive` ping measurement table and historical arithmetic. |
| `operator/decide-moved-background-commands.md` | 3,364 | 949 | Enforced by `background_left.py` + `gpu_job.py`; deleted internal 4 KB transcript-scanner restatements. |
| `operator/edit-files-as-diffs.md` | 3,680 | 1,592 | Enforced by `enforce.deny` + `edit_as_diff.py`; deleted internal heredoc/AST/hook implementation prose. |
| `operator/english-progress.md` | 5,373 | 1,530 | Enforced on descriptions by `english_progress.py` and on `tool/*.py` by `lint.korean_prose`; kept reader-language boundary; deleted redundant prose and historical #262 log. |
| `operator/memory-stays-neutral.md` | 1,919 | 1,919 | Enforced on memory paths by `memory_words.py`; kept concise neutral-wording rule. |
| `operator/name-the-build-on-screen.md` | 2,173 | 1,441 | Irreducible build-provenance contract (`launcher_worktree`, serving commit); deleted duplicate prose section. |
| `operator/report-without-stopping.md` | 2,587 | 1,278 | Irreducible turn-continuation judgment; deleted repeated table/paragraphs restating `Rule.`. |
| `operator/run-inside-this-session.md` | 4,630 | 2,241 | `pwsh` repair enforced by `command_repair.py` + `shell.py`; kept detached-launch/Git-Bash-`.cmd`/`wsl --shutdown` judgment calls; deleted layer-1 code restatement. |

## `craft/` (17 files)

| File | Before | After | Claim classification & action |
| --- | ---: | ---: | --- |
| `craft/client-lifecycle-in-one-scope.md` | 2,951 | 2,951 | Concise 4-question lifecycle design judgment (creation, sharing, closing, ownership). |
| `craft/comments-carry-why.md` | 5,228 | 1,333 | Span breaks enforced by `lint.broken_wraps`; kept why-vs-history and test-comment inversion judgment; deleted redundant sections. |
| `craft/declared-continuation.md` | 2,090 | 1,097 | Enforced by `declared_continuation.py`; deleted Stop-hook regex table restating code. |
| `craft/destructive-git-guards.md` | 2,440 | 2,440 | `reset --hard`/`clean -fdx` enforced by `enforce.deny`; `checkout --`/`restore` dirty precondition stays concise judgment. |
| `craft/diagnose-from-what-ran.md` | 3,680 | 1,926 | Irreducible query-before-hypothesis discipline; condensed repetitive prose into concise read-only lookup table. |
| `craft/do-the-whole-instruction.md` | 4,239 | 1,766 | Partially enforced by `declared_continuation.py`; kept three stopping boundaries; deleted code/prose duplication. |
| `craft/emphasis-is-scarce.md` | 9,092 | 1,005 | Enforced by `markdown_emphasis.py` + `lint.loud_emphasis`; deleted 130 lines of CommonMark parser/AST/review history. |
| `craft/error-names-the-symptom-site.md` | 2,193 | 2,193 | Concise irreducible debugging judgment (lookup target, fallback suspicion). |
| `craft/gate-the-exit-not-the-callers.md` | 7,739 | 2,634 | Irreducible exit-boundary, type-separation, and digest-default engineering rules; deleted 6-round P0 narrative table. |
| `craft/hooks-fail-open.md` | 6,576 | 1,479 | Enforced by `lint.fragile_tools`, `fragile_io`, `missing_hook_guards`, `wiring_drift`; deleted AST/test-self-check restatement prose. |
| `craft/measure-after-the-last-change.md` | 4,445 | 1,762 | Irreducible pipeline-measurement judgment; condensed duplicate two-faces narrative. |
| `craft/no-duplicate-large-weights.md` | 2,102 | 2,102 | Concise weight-loading/cleanup contract paired with disk/exit guards. |
| `craft/pick-up-async-results.md` | 1,995 | 1,995 | Concise irreducible watch-before-send discipline. |
| `craft/results-stay-off-git.md` | 1,966 | 1,832 | Enforced by `lint.tracked_run_outputs` and `.gitignore`. |
| `craft/screen-follows-the-purpose.md` | 5,923 | 5,923 | Irreducible UI design order, skill routing table, and `DESIGN.md` placement rules. |
| `craft/screen-ownership-before-wiring.md` | 3,204 | 3,204 | Irreducible account-ticket, generation-ownership, and state-reset rules. |
| `craft/verify-narrow-then-wide.md` | 4,643 | 2,064 | Direct wide pytest enforced by `wide_tests.py`; kept final-owner/narrow-check judgment; deleted hook-implementation prose. |

## `skills/` (5 files)

| File | Before | After | Claim classification & action |
| --- | ---: | ---: | --- |
| `skills/after-merge/SKILL.md` | 3,861 | 3,861 | Irreducible 8-step post-merge procedure. |
| `skills/design-pass/SKILL.md` | 5,429 | 5,429 | Irreducible 5-step browser measurement and UI design procedure. |
| `skills/retrospect/SKILL.md` | 3,547 | 3,547 | Irreducible 6-step retrospective counting and candidate threshold procedure. |
| `skills/review-loop/SKILL.md` | 3,081 | 3,081 | Irreducible review-loop dispatch and result-protocol procedure. |
| `skills/write-markdown/SKILL.md` | 3,246 | 1,600 | Mechanical formatting rules enforced by `markdown_emphasis.py` + `lint.loud_emphasis`; kept irreducible structure-before-emphasis judgment. |

## `docs/*.md` (15 files)

| File | Before | After | Claim classification & action |
| --- | ---: | ---: | --- |
| `docs/architecture.md` | 23,688 | 23,688 | Authoritative architecture map and package boundaries (`PIPELINES` enforced by `lint.pipeline_imports`/`pipeline_surface`); kept intact as governing `current` doc. |
| `docs/chat-setup.md` | 18,797 | 18,797 | Setup, import, update, and troubleshooting procedure (paired with `overview/install.html`). |
| `docs/development.md` | 34,839 | 34,839 | Developer check commands, final verification owner, and workflow contracts (kept intact in Stage 1; test-file inventory candidates flagged for Stage 2/3 review). |
| `docs/hooks-setup.md` | 17,467 | 17,467 | Connected-repo setup, adapter schema, effect guard documentation (paired with `overview/install.html`). |
| `docs/jev-maintenance.md` | 11,194 | 11,194 | Jev decision coverage, configuration, diagnostics, and calibration reference. |
| `docs/local-verification.md` | 36,942 | 36,942 | Owned WebView / Android native verification architecture and receipt contract. |
| `docs/mobile.md` | 33,021 | 33,021 | Mobile companion pairing, APK build, and network fallback reference. |
| `docs/public-release.md` | 10,926 | 10,926 | Signed public Windows/Android release procedure and signing ownership. |
| `docs/publishing.md` | 2,806 | 2,806 | Private-original to public-copy export boundary and `sources_withheld` rules. |
| `docs/quality.md` | 1,504 | 1,504 | Plain-explanation review rubric (5 irreducible judgment questions). |
| `docs/reference.md` | 30,019 | 3,755 | Removed repeated setup and test descriptions. Kept tracing and graph guidance. The project audit reads one matching census and the shared audit reads all censuses. |
| `docs/self-improvement.md` | 15,543 | 15,543 | `wiki-improvement/1` and `wiki-improvement-tasks/1` schema and adapter protocol reference. |
| `docs/verification.md` | 6,382 | 6,382 | Historical public-copy verification snapshot (kept intact as historical record). |
| `docs/windows-release.md` | 10,471 | 10,471 | Windows NSIS/Tauri desktop release build inputs and acceptance procedure. |
| `docs/windows-update-test-feed.md` | 8,878 | 8,878 | Owner-run Windows update test feed hosting procedure. |

## `tool/prompts/` (77 files)

The inventory compares the merged branch with `40d53543`. By `ec05f5b7`,
main had added the ad inspection prompt and expanded the measurement and
UI builder prompts. This PR shortened eight other templates. The unchanged
JSON shadow rubric counts toward the scope totals only.

| Source | Markdown templates | Delta (B) |
| --- | ---: | ---: |
| This PR | 8 | -3,537 |
| Upstream | 3 | +9,018 |
| Unchanged | 65 | 0 |
| Baseline to merged branch | 76 | +5,481 |

Across web, Android, desktop and mixed builds, the four core build prompts
dropped server check order, retry details and repeated secret handling
mechanics. The four test prompts dropped adapter write and commit mechanics.
`tool/main/oneshot_build.py` owns these steps. The prompts retain case
identity, initial failure rules, approved deferrals and the passing build.

In the table, block names, JSON shapes and substitution keys are mechanical
contracts. The model still needs the examples to produce parseable output.
Rubrics, evidence selection, explanations and workflow choices require
judgment. `tool/test_prompt_contracts.py` checks markers, template keys
and the four runner examples, including Android's `lint` and `apk`.

| File | Before | After | Claim classification & action |
| --- | ---: | ---: | --- |
| `tool/prompts/answer-analysis.md` | 4,343 | 4,343 | Judgment rubric + provenance rules (`knowledge.behavior()` grounding hash; pinned by `test_grounded_answer.py`). |
| `tool/prompts/answer-draft.md` | 4,717 | 4,717 | Output-block schema (`answer-draft`) + claim typing rules (`knowledge.behavior()` grounding hash). |
| `tool/prompts/architecture-scan.md` | 1,925 | 1,925 | Read-only analyzer contract + JSON schema + Mermaid constraints (enforced on `.omm/` by `doc_lint.omm_structure`). |
| `tool/prompts/architecture-update.md` | 1,956 | 1,956 | Incremental `.omm/` update JSON contract + Mermaid constraints. |
| `tool/prompts/chat-answer.md` | 5,007 | 5,007 | Read-only project Q&A procedure + provenance/English judgment rules. |
| `tool/prompts/chat-explain.md` | 3,430 | 3,430 | Plain-Korean explanation constraints + synthetic fidelity examples. |
| `tool/prompts/chat-memory.md` | 2,337 | 2,337 | Bare JSON memory extraction schema + verification-tagging rules. |
| `tool/prompts/codex-choices.md` | 3,460 | 3,460 | `choices` block schema + consultant density/asking judgment. |
| `tool/prompts/escalation.md` | 6,105 | 6,105 | `guidance` / `spec-update` JSON contracts + oneshot escalation judgment. |
| `tool/prompts/eval-grade.md` | 1,961 | 1,961 | Evaluation grading rubric + bare JSON schema. |
| `tool/prompts/graph-extract.md` | 2,184 | 2,184 | Knowledge-graph extraction JSON schema (`knowledge.behavior()` graph_extraction hash). |
| `tool/prompts/jev-fallback.md` | 1,121 | 1,121 | Jev uncertain-question JSON schema (`knowledge.behavior()` fallback hash). |
| `tool/prompts/next-task.md` | 8,716 | 8,716 | `candidates` / `choices` / `spec` block contracts + `precedence` / scope judgment. |
| `tool/prompts/oneshot-ad-inspection.md` | 0 | 6,107 | The server checks scenario order, inspection records, media hashes and repair evidence. Judging the ad and choosing how to revise it require judgment. |
| `tool/prompts/oneshot-brief.md` | 5,888 | 5,888 | R1/R2/R3 Korean owner brief JSON schema + plain-language rules. |
| `tool/prompts/oneshot-build-android.md` | 3,340 | 2,879 | Android core build contract + placeholders (`contract`, `gate`, `needs`, `tests_head`, `toolchain`). |
| `tool/prompts/oneshot-build-desktop.md` | 3,018 | 2,570 | Desktop core build contract + placeholders (`contract`, `gate`, `needs`, `tests_head`, `tools`). |
| `tool/prompts/oneshot-build-front-android.md` | 6,964 | 6,964 | Android UI build + `oneshot-device` block contract + 12 placeholders. |
| `tool/prompts/oneshot-build-front-desktop.md` | 12,255 | 12,255 | Desktop UI build + `oneshot-desktop` block contract + 9 placeholders. |
| `tool/prompts/oneshot-build-front-kinds.md` | 10,294 | 10,294 | Multi-kind UI build + `oneshot-device` block contract + 22 placeholders. |
| `tool/prompts/oneshot-build-front.md` | 3,795 | 3,795 | Web UI build contract + 6 placeholders. |
| `tool/prompts/oneshot-build-kinds.md` | 3,446 | 2,999 | Multi-kind core build contract + 5 placeholders. |
| `tool/prompts/oneshot-build.md` | 2,430 | 1,983 | Web backend build contract + 4 placeholders. |
| `tool/prompts/oneshot-critic.md` | 2,791 | 2,791 | Design critic rubric + `oneshot-critique` block contract. |
| `tool/prompts/oneshot-design-android.md` | 5,425 | 5,425 | Android design JSON contract (`oneshot-outside`, `needs`). |
| `tool/prompts/oneshot-design-desktop.md` | 5,648 | 5,648 | Desktop design JSON contract (`oneshot-modules`, `oneshot-outside`). |
| `tool/prompts/oneshot-design-kinds.md` | 7,055 | 7,055 | Multi-kind design JSON contract (`oneshot-outside`, `needs`). |
| `tool/prompts/oneshot-design.md` | 5,031 | 5,031 | Web backend design JSON contract (`oneshot-outside`, `needs`). |
| `tool/prompts/oneshot-dossier.md` | 1,037 | 1,037 | Research dossier summarization instructions. |
| `tool/prompts/oneshot-frontend-android.md` | 4,784 | 4,784 | Android screen design JSON contract. |
| `tool/prompts/oneshot-frontend-desktop.md` | 5,575 | 5,575 | Desktop screen design JSON contract (`window`, `AutomationId`). |
| `tool/prompts/oneshot-frontend-kinds.md` | 7,701 | 7,701 | Multi-kind screen design JSON contract. |
| `tool/prompts/oneshot-frontend.md` | 3,048 | 3,048 | Web screen design JSON contract. |
| `tool/prompts/oneshot-intent.md` | 2,528 | 2,528 | Intent restatement + `oneshot-intent` block contract. |
| `tool/prompts/oneshot-measure-contract.md` | 26,077 | 28,813 | The server checks measurement plans, reports, episode evidence and approval gates. Choosing scenarios, scoring criteria and guidance for the owner requires judgment. |
| `tool/prompts/oneshot-owner-judge.md` | 1,749 | 1,749 | Visual capture judge + `oneshot-owner-judge` block contract. |
| `tool/prompts/oneshot-profile.md` | 2,222 | 2,222 | Environment profile proposal + `oneshot-profile` block contract (`window`/`device`). |
| `tool/prompts/oneshot-readme-release-desktop.md` | 1,728 | 1,728 | Desktop README release section + `toml` block + 5 placeholders. |
| `tool/prompts/oneshot-readme-release.md` | 2,102 | 2,102 | Android README release section + `toml` block + `package` placeholder. |
| `tool/prompts/oneshot-readme.md` | 1,863 | 1,863 | Project README generation + 4 placeholders. |
| `tool/prompts/oneshot-rebut.md` | 1,182 | 1,182 | Research critic + `oneshot-verdict` block contract. |
| `tool/prompts/oneshot-research.md` | 1,871 | 1,871 | Researcher + `oneshot-word` block contract. |
| `tool/prompts/oneshot-resources.md` | 2,314 | 2,314 | Shared-machine GPU/weight policy + 3 placeholders. |
| `tool/prompts/oneshot-review-android.md` | 5,132 | 5,132 | Android reviewer rubric + `oneshot-review` block contract. |
| `tool/prompts/oneshot-review-desktop.md` | 8,223 | 8,223 | Desktop reviewer rubric (`source`, `look`, `owner`) + `oneshot-review` block contract. |
| `tool/prompts/oneshot-review-kinds.md` | 8,024 | 8,024 | Multi-kind reviewer rubric + `oneshot-review` block contract. |
| `tool/prompts/oneshot-review-rounds.md` | 2,998 | 2,998 | Multi-round review continuity rules + `kinds` placeholder. |
| `tool/prompts/oneshot-review.md` | 3,920 | 3,920 | Web backend reviewer rubric + `oneshot-review` block contract. |
| `tool/prompts/oneshot-spec-android.md` | 6,699 | 6,699 | Android spec intake + `oneshot-spec` / `choices` block contracts. |
| `tool/prompts/oneshot-spec-desktop.md` | 8,736 | 8,736 | Desktop spec intake (`tools`, `window`) + `oneshot-spec` / `choices` block contracts. |
| `tool/prompts/oneshot-spec-kinds.md` | 9,093 | 9,093 | Multi-kind spec intake + `oneshot-spec` / `choices` block contracts. |
| `tool/prompts/oneshot-spec.md` | 5,384 | 5,384 | Web app spec intake + `oneshot-spec` / `choices` block contracts. |
| `tool/prompts/oneshot-split-android.md` | 2,087 | 2,087 | Android feature board + `oneshot-features` block contract. |
| `tool/prompts/oneshot-split-desktop.md` | 2,133 | 2,133 | Desktop feature board + `oneshot-features` block contract. |
| `tool/prompts/oneshot-split-kinds.md` | 2,470 | 2,470 | Multi-kind feature board + `oneshot-features` block contract. |
| `tool/prompts/oneshot-split.md` | 1,656 | 1,656 | Web feature board + `oneshot-features` block contract. |
| `tool/prompts/oneshot-tests-android.md` | 4,999 | 4,602 | Android contract tests + `oneshot-runner` block + 5 placeholders. |
| `tool/prompts/oneshot-tests-desktop.md` | 4,597 | 4,117 | Desktop contract tests + `oneshot-runner` block + 5 placeholders. |
| `tool/prompts/oneshot-tests-kinds.md` | 5,040 | 4,575 | Multi-kind contract tests + `oneshot-runner` block + 5 placeholders. |
| `tool/prompts/oneshot-tests.md` | 4,279 | 3,887 | Web contract tests + `oneshot-runner` block + 4 placeholders. |
| `tool/prompts/plan-planner.md` | 3,139 | 3,139 | Planner A workflow + `plan-questions` / `plan-sources` / `plan-outline` / `plan-file` block contracts. |
| `tool/prompts/plan-reviser.md` | 732 | 732 | Plan reviser contract + `plan-file` block. |
| `tool/prompts/pr-write.md` | 10,885 | 10,885 | `pr-summary` JSON contract + Korean prose rules + few-shot examples. |
| `tool/prompts/recovery-research.md` | 2,642 | 2,642 | Recovery researcher + `recovery-research` JSON contract. |
| `tool/prompts/refactor-modes.md` | 4,590 | 4,590 | Irreducible `preserve` / `simplify` / `rework` judgment rubrics. |
| `tool/prompts/refactor-run.md` | 4,093 | 4,093 | Refactor test-contract & `refactor-tests` block contract. |
| `tool/prompts/refactor-task.md` | 2,246 | 2,246 | Refactoring focus card-refinement `spec` block contract. |
| `tool/prompts/retrieval-subqueries.md` | 1,005 | 1,005 | Bare JSON subquery decomposition schema. |
| `tool/prompts/review-code.md` | 669 | 669 | Irreducible P0/P1/P2 code-review rubric. |
| `tool/prompts/review-plan.md` | 1,049 | 1,049 | Irreducible P0/P1/P2 plan-review rubric. |
| `tool/prompts/review-round.md` | 5,705 | 5,705 | Independent reviewer protocol (`Round <n>`, `finding-meta`, `p2-keep`, `머지 허용`/`머지 불가`, `새 발견 없음`). |
| `tool/prompts/review-shadow.json` | 4,585 | 4,585 | Closed Jev shadow routing rubric JSON (`review_contract.py`; validated by `test_prompt_contracts.py`). |
| `tool/prompts/ui-builder.md` | 2,259 | 2,434 | The block contracts cover `ui-mockup:`, `ui-patch:` and `ui-candidate`. The builder judges which screens need changes and omits unchanged screens from a batch revision. |
| `tool/prompts/ui-critic.md` | 2,972 | 2,972 | Irreducible UI critic tiers (`floor`/`reflex`/`finish`) and review order. |
| `tool/prompts/ui-guide-pc.md` | 1,061 | 1,061 | Irreducible 1920x1080 PC UI layout guidance. |
| `tool/prompts/ui-guide-phone.md` | 959 | 959 | Irreducible 375x812 phone UI layout guidance. |
| `tool/prompts/work-spec.md` | 8,540 | 8,540 | Write-session rules + `escalation` / `spec-update` / `test-cleanup` / `done-report` block contracts. |

## `.omm/` (227 files: 114 `.md`, 97 `.yaml`, 15 `.mmd`, 1 `.json`)

The App structure tab reads these files through `tool/main/architecture.py`.
Descriptions, context, diagrams and metadata record the implementation.
Preserve the judgment in maintainer notes, constraints, concerns and tasks
when refreshing generated fields. `doc_lint.omm_structure` checks directory
segments, filenames and reserved IDs at the start of Mermaid node declarations.

The refresh added 1,409 bytes for the three repository health files and
261 bytes for the process description. The analysis index and repository
metadata grew by 52 bytes together. The process metadata changed at the
same byte size.

### `.omm/` Markdown files (114 files)

| File | Before | After | Classification |
| --- | ---: | ---: | --- |
| `.omm/data-flow/claims/description.md` | 333 | 333 | Maintained OMM architecture summary |
| `.omm/data-flow/description.md` | 362 | 362 | Maintained OMM architecture summary |
| `.omm/data-flow/dossier/description.md` | 319 | 319 | Maintained OMM architecture summary |
| `.omm/data-flow/draft/description.md` | 325 | 325 | Maintained OMM architecture summary |
| `.omm/data-flow/index/description.md` | 330 | 330 | Maintained OMM architecture summary |
| `.omm/data-flow/memory/description.md` | 344 | 344 | Maintained OMM architecture summary |
| `.omm/data-flow/screen/description.md` | 375 | 375 | Maintained OMM architecture summary |
| `.omm/data-flow/sources/description.md` | 288 | 288 | Maintained OMM architecture summary |
| `.omm/overall-architecture/clients/android/description.md` | 314 | 314 | Maintained OMM architecture summary |
| `.omm/overall-architecture/clients/api/description.md` | 749 | 749 | Maintained OMM architecture summary |
| `.omm/overall-architecture/clients/description.md` | 300 | 300 | Maintained OMM architecture summary |
| `.omm/overall-architecture/clients/desktop/description.md` | 685 | 685 | Maintained OMM architecture summary |
| `.omm/overall-architecture/clients/mobile/description.md` | 342 | 342 | Maintained OMM architecture summary |
| `.omm/overall-architecture/clients/screen/description.md` | 367 | 367 | Maintained OMM architecture summary |
| `.omm/overall-architecture/clients/terminal/description.md` | 313 | 313 | Maintained OMM architecture summary |
| `.omm/overall-architecture/concern.md` | 231 | 231 | Maintained OMM architecture summary |
| `.omm/overall-architecture/constraint.md` | 498 | 498 | Maintained OMM architecture constraint |
| `.omm/overall-architecture/context.md` | 392 | 392 | Maintained OMM architecture summary |
| `.omm/overall-architecture/description.md` | 888 | 888 | Maintained OMM architecture summary |
| `.omm/overall-architecture/hooks/context/description.md` | 307 | 307 | Maintained OMM architecture summary |
| `.omm/overall-architecture/hooks/description.md` | 345 | 345 | Maintained OMM architecture summary |
| `.omm/overall-architecture/hooks/dispatch/description.md` | 378 | 378 | Maintained OMM architecture summary |
| `.omm/overall-architecture/hooks/guards/description.md` | 1,131 | 1,131 | Maintained OMM architecture summary |
| `.omm/overall-architecture/hooks/injection/description.md` | 376 | 376 | Maintained OMM architecture summary |
| `.omm/overall-architecture/hooks/install/description.md` | 607 | 607 | Maintained OMM architecture summary |
| `.omm/overall-architecture/hooks/sync/description.md` | 392 | 392 | Maintained OMM architecture summary |
| `.omm/overall-architecture/hosts/approvals/description.md` | 373 | 373 | Maintained OMM architecture summary |
| `.omm/overall-architecture/hosts/description.md` | 348 | 348 | Maintained OMM architecture summary |
| `.omm/overall-architecture/hosts/process/constraint.md` | 249 | 249 | Maintained OMM architecture constraint |
| `.omm/overall-architecture/hosts/process/description.md` | 325 | 586 | Implementation summary of process startup and session recovery. Tests cover immediate quota polling on startup and provider changes and the subsequent refresh intervals. |
| `.omm/overall-architecture/hosts/protocol/description.md` | 1,075 | 1,075 | Maintained OMM architecture summary |
| `.omm/overall-architecture/hosts/read-tools/description.md` | 331 | 331 | Maintained OMM architecture summary |
| `.omm/overall-architecture/knowledge/controller/description.md` | 396 | 396 | Maintained OMM architecture summary |
| `.omm/overall-architecture/knowledge/decision/description.md` | 403 | 403 | Maintained OMM architecture summary |
| `.omm/overall-architecture/knowledge/decision/form-choices/constraint.md` | 235 | 235 | Maintained OMM architecture constraint |
| `.omm/overall-architecture/knowledge/decision/form-choices/description.md` | 2,130 | 2,130 | Maintained OMM architecture summary |
| `.omm/overall-architecture/knowledge/description.md` | 308 | 308 | Maintained OMM architecture summary |
| `.omm/overall-architecture/knowledge/grounding/description.md` | 423 | 423 | Maintained OMM architecture summary |
| `.omm/overall-architecture/knowledge/normalization/constraint.md` | 190 | 190 | Maintained OMM architecture constraint |
| `.omm/overall-architecture/knowledge/normalization/description.md` | 367 | 367 | Maintained OMM architecture summary |
| `.omm/overall-architecture/knowledge/records/description.md` | 415 | 415 | Maintained OMM architecture summary |
| `.omm/overall-architecture/knowledge/retrieval/daemon/description.md` | 369 | 369 | Maintained OMM architecture summary |
| `.omm/overall-architecture/knowledge/retrieval/description.md` | 370 | 370 | Maintained OMM architecture summary |
| `.omm/overall-architecture/knowledge/retrieval/evidence-graph/description.md` | 320 | 320 | Maintained OMM architecture summary |
| `.omm/overall-architecture/knowledge/retrieval/ranking/description.md` | 375 | 375 | Maintained OMM architecture summary |
| `.omm/overall-architecture/knowledge/retrieval/sources/description.md` | 394 | 394 | Maintained OMM architecture summary |
| `.omm/overall-architecture/knowledge/retrieval/store/description.md` | 336 | 336 | Maintained OMM architecture summary |
| `.omm/overall-architecture/note.md` | 372 | 372 | Maintained OMM architecture note |
| `.omm/overall-architecture/repository/constraint.md` | 232 | 232 | Maintained OMM architecture constraint |
| `.omm/overall-architecture/repository/context.md` | 263 | 263 | Maintained OMM architecture summary |
| `.omm/overall-architecture/repository/description.md` | 580 | 580 | Maintained OMM architecture summary |
| `.omm/overall-architecture/repository/health/constraint.md` | 0 | 255 | The checks enforce document and tracked source scope. Maintainers judge runtime relationships beyond the saved architecture files. |
| `.omm/overall-architecture/repository/health/description.md` | 0 | 974 | Implementation summary of repository diagnostics and their consumers. Lint tests cover page splits, independent slot comparisons, file checks and error reporting. |
| `.omm/overall-architecture/repository/note.md` | 258 | 258 | Maintained OMM architecture note |
| `.omm/overall-architecture/server/architecture/analyzer/description.md` | 286 | 286 | Maintained OMM architecture summary |
| `.omm/overall-architecture/server/architecture/concern.md` | 190 | 190 | Maintained OMM architecture summary |
| `.omm/overall-architecture/server/architecture/constraint.md` | 223 | 223 | Maintained OMM architecture constraint |
| `.omm/overall-architecture/server/architecture/description.md` | 334 | 334 | Maintained OMM architecture summary |
| `.omm/overall-architecture/server/architecture/reader/description.md` | 290 | 290 | Maintained OMM architecture summary |
| `.omm/overall-architecture/server/architecture/viewer/description.md` | 324 | 324 | Maintained OMM architecture summary |
| `.omm/overall-architecture/server/architecture/writer/description.md` | 1,365 | 1,365 | Maintained OMM architecture summary |
| `.omm/overall-architecture/server/description.md` | 707 | 707 | Maintained OMM architecture summary |
| `.omm/overall-architecture/server/feed/description.md` | 359 | 359 | Maintained OMM architecture summary |
| `.omm/overall-architecture/server/ingress/description.md` | 349 | 349 | Maintained OMM architecture summary |
| `.omm/overall-architecture/server/lifecycle/description.md` | 547 | 547 | Maintained OMM architecture summary |
| `.omm/overall-architecture/server/powershell/concern.md` | 311 | 311 | Maintained OMM architecture summary |
| `.omm/overall-architecture/server/powershell/constraint.md` | 193 | 193 | Maintained OMM architecture constraint |
| `.omm/overall-architecture/server/powershell/description.md` | 3,024 | 3,024 | Maintained OMM architecture summary |
| `.omm/overall-architecture/server/selection/description.md` | 379 | 379 | Maintained OMM architecture summary |
| `.omm/overall-architecture/server/suite/description.md` | 306 | 306 | Maintained OMM architecture summary |
| `.omm/overall-architecture/todo.md` | 127 | 127 | Maintained OMM architecture todo |
| `.omm/overall-architecture/workflows/description.md` | 295 | 295 | Maintained OMM architecture summary |
| `.omm/overall-architecture/workflows/execution/description.md` | 384 | 384 | Maintained OMM architecture summary |
| `.omm/overall-architecture/workflows/git/description.md` | 459 | 459 | Maintained OMM architecture summary |
| `.omm/overall-architecture/workflows/planning/collect/description.md` | 243 | 243 | Maintained OMM architecture summary |
| `.omm/overall-architecture/workflows/planning/description.md` | 349 | 349 | Maintained OMM architecture summary |
| `.omm/overall-architecture/workflows/planning/drafts/description.md` | 278 | 278 | Maintained OMM architecture summary |
| `.omm/overall-architecture/workflows/planning/publication/description.md` | 355 | 355 | Maintained OMM architecture summary |
| `.omm/overall-architecture/workflows/planning/research/description.md` | 295 | 295 | Maintained OMM architecture summary |
| `.omm/overall-architecture/workflows/planning/validate/description.md` | 257 | 257 | Maintained OMM architecture summary |
| `.omm/overall-architecture/workflows/review/admission/description.md` | 360 | 360 | Maintained OMM architecture summary |
| `.omm/overall-architecture/workflows/review/correction/description.md` | 400 | 400 | Maintained OMM architecture summary |
| `.omm/overall-architecture/workflows/review/description.md` | 335 | 335 | Maintained OMM architecture summary |
| `.omm/overall-architecture/workflows/review/final/description.md` | 314 | 314 | Maintained OMM architecture summary |
| `.omm/overall-architecture/workflows/review/merge/description.md` | 478 | 478 | Maintained OMM architecture summary |
| `.omm/overall-architecture/workflows/review/recovery/description.md` | 335 | 335 | Maintained OMM architecture summary |
| `.omm/overall-architecture/workflows/review/round/description.md` | 393 | 393 | Maintained OMM architecture summary |
| `.omm/overall-architecture/workflows/specification/constraint.md` | 152 | 152 | Maintained OMM architecture constraint |
| `.omm/overall-architecture/workflows/specification/description.md` | 839 | 839 | Maintained OMM architecture summary |
| `.omm/overall-architecture/workflows/verification/constraint.md` | 231 | 231 | Maintained OMM architecture constraint |
| `.omm/overall-architecture/workflows/verification/description.md` | 470 | 470 | Maintained OMM architecture summary |
| `.omm/request-lifecycle/adapter/description.md` | 329 | 329 | Maintained OMM architecture summary |
| `.omm/request-lifecycle/caller/description.md` | 314 | 314 | Maintained OMM architecture summary |
| `.omm/request-lifecycle/description.md` | 296 | 296 | Maintained OMM architecture summary |
| `.omm/request-lifecycle/guard/description.md` | 289 | 289 | Maintained OMM architecture summary |
| `.omm/request-lifecycle/records/description.md` | 388 | 388 | Maintained OMM architecture summary |
| `.omm/request-lifecycle/subscription/description.md` | 329 | 329 | Maintained OMM architecture summary |
| `.omm/request-lifecycle/worker/description.md` | 366 | 366 | Maintained OMM architecture summary |
| `.omm/state-transitions/correction/description.md` | 298 | 298 | Maintained OMM architecture summary |
| `.omm/state-transitions/description.md` | 354 | 354 | Maintained OMM architecture summary |
| `.omm/state-transitions/draft/description.md` | 299 | 299 | Maintained OMM architecture summary |
| `.omm/state-transitions/merged/description.md` | 352 | 352 | Maintained OMM architecture summary |
| `.omm/state-transitions/published/description.md` | 295 | 295 | Maintained OMM architecture summary |
| `.omm/state-transitions/ready/description.md` | 355 | 355 | Maintained OMM architecture summary |
| `.omm/state-transitions/review/description.md` | 250 | 250 | Maintained OMM architecture summary |
| `.omm/state-transitions/stopped/description.md` | 288 | 288 | Maintained OMM architecture summary |
| `.omm/state-transitions/stopped/oneshot-reference-rejection/build/description.md` | 302 | 302 | Maintained OMM architecture summary |
| `.omm/state-transitions/stopped/oneshot-reference-rejection/description.md` | 273 | 273 | Maintained OMM architecture summary |
| `.omm/state-transitions/stopped/oneshot-reference-rejection/diagnostic/description.md` | 427 | 427 | Maintained OMM architecture summary |
| `.omm/state-transitions/stopped/oneshot-reference-rejection/result/description.md` | 511 | 511 | Maintained OMM architecture summary |
| `.omm/state-transitions/stopped/oneshot-reference-rejection/resume/description.md` | 284 | 284 | Maintained OMM architecture summary |
| `.omm/state-transitions/stopped/oneshot-reference-rejection/review/description.md` | 382 | 382 | Maintained OMM architecture summary |
| `.omm/state-transitions/stopped/oneshot-reference-rejection/screen/description.md` | 179 | 179 | Maintained OMM architecture summary |
| `.omm/state-transitions/work/description.md` | 305 | 305 | Maintained OMM architecture summary |

### `.omm/` metadata, diagram, and config companions (113 files)

The 113 companions comprise 97 YAML files, 15 Mermaid diagrams and one JSON
index. `doc_lint.omm_structure` checks filenames, paths and reserved node IDs.

| File | Before | After | Classification |
| --- | ---: | ---: | --- |
| `.omm/analysis.json` | 3,992 | 4,036 | Generated architecture index now includes the repository health node. |
| `.omm/config.yaml` | 15 | 15 | OMM configuration |
| `.omm/data-flow/claims/meta.yaml` | 169 | 169 | OMM node metadata |
| `.omm/data-flow/diagram.mmd` | 1,043 | 1,043 | OMM Mermaid diagram |
| `.omm/data-flow/dossier/meta.yaml` | 170 | 170 | OMM node metadata |
| `.omm/data-flow/draft/meta.yaml` | 168 | 168 | OMM node metadata |
| `.omm/data-flow/index/meta.yaml` | 168 | 168 | OMM node metadata |
| `.omm/data-flow/memory/meta.yaml` | 169 | 169 | OMM node metadata |
| `.omm/data-flow/meta.yaml` | 228 | 228 | OMM node metadata |
| `.omm/data-flow/screen/meta.yaml` | 169 | 169 | OMM node metadata |
| `.omm/data-flow/sources/meta.yaml` | 170 | 170 | OMM node metadata |
| `.omm/overall-architecture/clients/android/meta.yaml` | 179 | 179 | OMM node metadata |
| `.omm/overall-architecture/clients/api/meta.yaml` | 175 | 175 | OMM node metadata |
| `.omm/overall-architecture/clients/desktop/meta.yaml` | 179 | 179 | OMM node metadata |
| `.omm/overall-architecture/clients/diagram.mmd` | 842 | 842 | OMM Mermaid diagram |
| `.omm/overall-architecture/clients/meta.yaml` | 230 | 230 | OMM node metadata |
| `.omm/overall-architecture/clients/mobile/meta.yaml` | 178 | 178 | OMM node metadata |
| `.omm/overall-architecture/clients/screen/meta.yaml` | 178 | 178 | OMM node metadata |
| `.omm/overall-architecture/clients/terminal/meta.yaml` | 180 | 180 | OMM node metadata |
| `.omm/overall-architecture/diagram.mmd` | 787 | 787 | OMM Mermaid diagram |
| `.omm/overall-architecture/hooks/context/meta.yaml` | 177 | 177 | OMM node metadata |
| `.omm/overall-architecture/hooks/diagram.mmd` | 804 | 804 | OMM Mermaid diagram |
| `.omm/overall-architecture/hooks/dispatch/meta.yaml` | 178 | 178 | OMM node metadata |
| `.omm/overall-architecture/hooks/guards/meta.yaml` | 176 | 176 | OMM node metadata |
| `.omm/overall-architecture/hooks/injection/meta.yaml` | 179 | 179 | OMM node metadata |
| `.omm/overall-architecture/hooks/install/meta.yaml` | 177 | 177 | OMM node metadata |
| `.omm/overall-architecture/hooks/meta.yaml` | 232 | 232 | OMM node metadata |
| `.omm/overall-architecture/hooks/sync/meta.yaml` | 174 | 174 | OMM node metadata |
| `.omm/overall-architecture/hosts/approvals/meta.yaml` | 179 | 179 | OMM node metadata |
| `.omm/overall-architecture/hosts/diagram.mmd` | 762 | 762 | OMM Mermaid diagram |
| `.omm/overall-architecture/hosts/meta.yaml` | 1,079 | 1,079 | OMM node metadata |
| `.omm/overall-architecture/hosts/process/meta.yaml` | 177 | 177 | Generated metadata records the new process description timestamp and update count. |
| `.omm/overall-architecture/hosts/protocol/meta.yaml` | 178 | 178 | OMM node metadata |
| `.omm/overall-architecture/hosts/read-tools/meta.yaml` | 180 | 180 | OMM node metadata |
| `.omm/overall-architecture/knowledge/controller/meta.yaml` | 184 | 184 | OMM node metadata |
| `.omm/overall-architecture/knowledge/decision/form-choices/meta.yaml` | 198 | 198 | OMM node metadata |
| `.omm/overall-architecture/knowledge/decision/meta.yaml` | 196 | 196 | OMM node metadata |
| `.omm/overall-architecture/knowledge/diagram.mmd` | 1,172 | 1,172 | OMM Mermaid diagram |
| `.omm/overall-architecture/knowledge/grounding/meta.yaml` | 183 | 183 | OMM node metadata |
| `.omm/overall-architecture/knowledge/meta.yaml` | 1,566 | 1,566 | OMM node metadata |
| `.omm/overall-architecture/knowledge/normalization/meta.yaml` | 187 | 187 | OMM node metadata |
| `.omm/overall-architecture/knowledge/records/meta.yaml` | 181 | 181 | OMM node metadata |
| `.omm/overall-architecture/knowledge/retrieval/daemon/meta.yaml` | 194 | 194 | OMM node metadata |
| `.omm/overall-architecture/knowledge/retrieval/diagram.mmd` | 966 | 966 | OMM Mermaid diagram |
| `.omm/overall-architecture/knowledge/retrieval/evidence-graph/meta.yaml` | 202 | 202 | OMM node metadata |
| `.omm/overall-architecture/knowledge/retrieval/meta.yaml` | 1,327 | 1,327 | OMM node metadata |
| `.omm/overall-architecture/knowledge/retrieval/ranking/meta.yaml` | 195 | 195 | OMM node metadata |
| `.omm/overall-architecture/knowledge/retrieval/sources/meta.yaml` | 195 | 195 | OMM node metadata |
| `.omm/overall-architecture/knowledge/retrieval/store/meta.yaml` | 193 | 193 | OMM node metadata |
| `.omm/overall-architecture/meta.yaml` | 1,592 | 1,592 | OMM node metadata |
| `.omm/overall-architecture/repository/health/meta.yaml` | 0 | 180 | Generated metadata identifies health as a child of the repository node. |
| `.omm/overall-architecture/repository/meta.yaml` | 173 | 181 | Generated metadata lists the new health child. |
| `.omm/overall-architecture/server/architecture/analyzer/meta.yaml` | 196 | 196 | OMM node metadata |
| `.omm/overall-architecture/server/architecture/diagram.mmd` | 590 | 590 | OMM Mermaid diagram |
| `.omm/overall-architecture/server/architecture/meta.yaml` | 894 | 894 | OMM node metadata |
| `.omm/overall-architecture/server/architecture/reader/meta.yaml` | 194 | 194 | OMM node metadata |
| `.omm/overall-architecture/server/architecture/viewer/meta.yaml` | 194 | 194 | OMM node metadata |
| `.omm/overall-architecture/server/architecture/writer/meta.yaml` | 194 | 194 | OMM node metadata |
| `.omm/overall-architecture/server/diagram.mmd` | 1,039 | 1,039 | OMM Mermaid diagram |
| `.omm/overall-architecture/server/feed/meta.yaml` | 175 | 175 | OMM node metadata |
| `.omm/overall-architecture/server/ingress/meta.yaml` | 178 | 178 | OMM node metadata |
| `.omm/overall-architecture/server/lifecycle/meta.yaml` | 180 | 180 | OMM node metadata |
| `.omm/overall-architecture/server/meta.yaml` | 1,085 | 1,085 | OMM node metadata |
| `.omm/overall-architecture/server/powershell/meta.yaml` | 181 | 181 | OMM node metadata |
| `.omm/overall-architecture/server/selection/meta.yaml` | 180 | 180 | OMM node metadata |
| `.omm/overall-architecture/server/suite/meta.yaml` | 176 | 176 | OMM node metadata |
| `.omm/overall-architecture/workflows/diagram.mmd` | 1,090 | 1,090 | OMM Mermaid diagram |
| `.omm/overall-architecture/workflows/execution/meta.yaml` | 183 | 183 | OMM node metadata |
| `.omm/overall-architecture/workflows/git/meta.yaml` | 177 | 177 | OMM node metadata |
| `.omm/overall-architecture/workflows/meta.yaml` | 246 | 246 | OMM node metadata |
| `.omm/overall-architecture/workflows/planning/collect/meta.yaml` | 194 | 194 | OMM node metadata |
| `.omm/overall-architecture/workflows/planning/diagram.mmd` | 805 | 805 | OMM Mermaid diagram |
| `.omm/overall-architecture/workflows/planning/drafts/meta.yaml` | 193 | 193 | OMM node metadata |
| `.omm/overall-architecture/workflows/planning/meta.yaml` | 240 | 240 | OMM node metadata |
| `.omm/overall-architecture/workflows/planning/publication/meta.yaml` | 198 | 198 | OMM node metadata |
| `.omm/overall-architecture/workflows/planning/research/meta.yaml` | 195 | 195 | OMM node metadata |
| `.omm/overall-architecture/workflows/planning/validate/meta.yaml` | 195 | 195 | OMM node metadata |
| `.omm/overall-architecture/workflows/review/admission/meta.yaml` | 194 | 194 | OMM node metadata |
| `.omm/overall-architecture/workflows/review/correction/meta.yaml` | 195 | 195 | OMM node metadata |
| `.omm/overall-architecture/workflows/review/diagram.mmd` | 1,006 | 1,006 | OMM Mermaid diagram |
| `.omm/overall-architecture/workflows/review/final/meta.yaml` | 190 | 190 | OMM node metadata |
| `.omm/overall-architecture/workflows/review/merge/meta.yaml` | 190 | 190 | OMM node metadata |
| `.omm/overall-architecture/workflows/review/meta.yaml` | 245 | 245 | OMM node metadata |
| `.omm/overall-architecture/workflows/review/recovery/meta.yaml` | 193 | 193 | OMM node metadata |
| `.omm/overall-architecture/workflows/review/round/meta.yaml` | 190 | 190 | OMM node metadata |
| `.omm/overall-architecture/workflows/specification/meta.yaml` | 187 | 187 | OMM node metadata |
| `.omm/overall-architecture/workflows/verification/meta.yaml` | 186 | 186 | OMM node metadata |
| `.omm/request-lifecycle/adapter/meta.yaml` | 170 | 170 | OMM node metadata |
| `.omm/request-lifecycle/caller/meta.yaml` | 169 | 169 | OMM node metadata |
| `.omm/request-lifecycle/diagram.mmd` | 958 | 958 | OMM Mermaid diagram |
| `.omm/request-lifecycle/guard/meta.yaml` | 168 | 168 | OMM node metadata |
| `.omm/request-lifecycle/meta.yaml` | 224 | 224 | OMM node metadata |
| `.omm/request-lifecycle/records/meta.yaml` | 170 | 170 | OMM node metadata |
| `.omm/request-lifecycle/subscription/meta.yaml` | 175 | 175 | OMM node metadata |
| `.omm/request-lifecycle/worker/meta.yaml` | 169 | 169 | OMM node metadata |
| `.omm/state-transitions/correction/meta.yaml` | 173 | 173 | OMM node metadata |
| `.omm/state-transitions/diagram.mmd` | 1,334 | 1,334 | OMM Mermaid diagram |
| `.omm/state-transitions/draft/meta.yaml` | 168 | 168 | OMM node metadata |
| `.omm/state-transitions/merged/meta.yaml` | 169 | 169 | OMM node metadata |
| `.omm/state-transitions/meta.yaml` | 243 | 243 | OMM node metadata |
| `.omm/state-transitions/published/meta.yaml` | 172 | 172 | OMM node metadata |
| `.omm/state-transitions/ready/meta.yaml` | 168 | 168 | OMM node metadata |
| `.omm/state-transitions/review/meta.yaml` | 169 | 169 | OMM node metadata |
| `.omm/state-transitions/stopped/meta.yaml` | 199 | 199 | OMM node metadata |
| `.omm/state-transitions/stopped/oneshot-reference-rejection/build/meta.yaml` | 209 | 209 | OMM node metadata |
| `.omm/state-transitions/stopped/oneshot-reference-rejection/diagnostic/meta.yaml` | 214 | 214 | OMM node metadata |
| `.omm/state-transitions/stopped/oneshot-reference-rejection/diagram.mmd` | 744 | 744 | OMM Mermaid diagram |
| `.omm/state-transitions/stopped/oneshot-reference-rejection/meta.yaml` | 261 | 261 | OMM node metadata |
| `.omm/state-transitions/stopped/oneshot-reference-rejection/result/meta.yaml` | 210 | 210 | OMM node metadata |
| `.omm/state-transitions/stopped/oneshot-reference-rejection/resume/meta.yaml` | 210 | 210 | OMM node metadata |
| `.omm/state-transitions/stopped/oneshot-reference-rejection/review/meta.yaml` | 210 | 210 | OMM node metadata |
| `.omm/state-transitions/stopped/oneshot-reference-rejection/screen/meta.yaml` | 210 | 210 | OMM node metadata |
| `.omm/state-transitions/work/meta.yaml` | 167 | 167 | OMM node metadata |
