# Review research — F10, cycle 1

Draft research before the fix of review round 8 of PR #624, written 2026-12-20. It is not a verified fact or a shared rule: the review reads it with the fix.

## Problem

Finding F10 (recurring in rounds 2, 4, 6, and 8) enforces the composed review contract's mandatory `evidence:offline` obligation ("Current-head focused checks; the full gate is still required before merge") and the task spec's `verification` clause requiring automated regression evidence for each changed fix on the exact reviewed HEAD. In all four rounds, the independent read-only reviewer received only `python -m ruff check tool laya && python tool/debt.py check` under `Already run` and an empty `[]` under `Supplied runtime evidence for independent review`, leaving the changed code and tests unverified by focused `pytest`/browser execution on the reviewed HEAD (`2a358c9`, `38e3978`, `6ac9930`, and `5bb9611`).

Trigger: recurrence, rounds 2, 4, 6, 8.

- [P1] [P1] tool/agent/antigravity_coding.py:364 — Missing current-head focused offline regression evidence for `5bb9611` fixes

## Failed fixes

- Round 2 (`2a358c9`): After Round 1 denied F1-F8, the repair turn ran F1-F8 tests in an in-process sandbox at `fd5af52`, then rebased onto `9d0dd37d` (`2a358c9`) without re-running focused `pytest` on `2a358c9` or emitting a current-head `done-report`. `loop.corrected()` accepted the turn because it only checked `disposition` presence and `HEAD not in unfixed`, not `report_at["head"] == HEAD`. Round 2->3 fixed this locally on `66c1149` and Round 3 allowed merge.
- Round 4 (`38e3978`): After Round 3 allowed merge, hosted CI failed on `tool/test_oneshot_brief.py:252,262` and `loop.allowed()` invoked `repair_final()` -> `repair()`, which tells the worker to commit a repair with focused checks but never requests a `done-report` and discards the worker's prose reply once `HEAD` moves. Because Round 3 was `allow` (`last["disposition"]` is `None`), `Already run` only ran `ruff + debt.py`, and `report_at["head"]` stayed stale at `66c1149`, `review_contract.render()` emitted `[]` and Round 4 denied with F10. Round 4->5 answered `not-reproduced` with focused evidence on `38e3978`, and Round 5 allowed merge.
- Round 6 (`6ac9930`): After Round 5 allowed merge, `merge_preview()` detected a conflict with `main` (`13bdde24`) and invoked `resolve_merge()`, whose prompt tells the worker "The server will run checks and request a fresh review" without asking for focused regression checks or a `done-report`. Again `last["disposition"]` was `None`, `Already run` ran only `ruff + debt.py`, and `report_at["head"]` stayed stale at `38e3978`, so Round 6 received `[]` and denied with F10. Round 6->7 answered `not-reproduced` with focused evidence on `6ac9930`, and Round 7 allowed merge.
- Round 8 (`5bb9611`): After Round 7 allowed merge, hosted CI failed on `test_antigravity.py`, `test_observability.py`, `test_desktop_session.py`, and `oneshot_browser.py`, and `repair_final()` -> `repair()` again committed `5bb9611` across 9 files without requesting or forwarding a current-head `done-report`, reproducing the exact Round 4 failure mode (`Already run` = `ruff + debt.py` only, `Supplied runtime evidence` = `[]`, empty disposition).

## Sources

### S1 — in-toto Attestation Framework — Statement layer specification (v1)

- URL: https://raw.githubusercontent.com/in-toto/attestation/main/spec/v1/statement.md
- Retrieved: 2026-12-20
- Locator: Fields — subject
- Fragment: The Statement is the middle layer of the attestation, binding it to a particular subject and unambiguously identifying the types of the [Predicate]. ... Set of software artifacts that the attestation applies to. Each element represents a single software artifact. Each element MUST have `digest` set. Subjects are assumed to be _immutable_, i.e. the artifacts identified by the subject SHOULD NOT change. ... IMPORTANT: Subject artifacts are matched purely by digest, regardless of content type.
- Applicability: Explains why `review_contract.render()` matches `spec["report_at"]["head"] == contract["head"]` strictly by commit SHA: any new commit (CI repair, merge resolution, rebase, or research `## Result` commit) changes the subject digest and invalidates prior reports regardless of content type.
- Counterevidence: in-toto allows consumers to define policy over which subjects matter, whereas `review_contract.render()` binds the entire `done-report` to one exact `HEAD` SHA with no path-scoped automatic carry-over.
- Validation: Confirmed when `done-report` is emitted at the final committed `HEAD` (after `## Result` is committed) so `report_at["head"] == contract["head"]` in Round 9.

### S2 — in-toto Attestation Framework — Predicate type: Test Result (v0.1)

- URL: https://raw.githubusercontent.com/in-toto/attestation/main/spec/predicates/test-result.md
- Retrieved: 2026-12-20
- Locator: Use Cases, Model, Fields, and Example
- Fragment: This attestation can be used to express the results of running those tests. It can be used to verify: 1. that all tests were in fact run, and 2. that all required tests passed ... In more nuanced cases, a subset of tests may matter. ... The expected `subject` are the source artifacts tested. ... The predicate makes no assumptions about the test harness or system used which this field would point to. ... The semantics of the name must be determined separately between the producer and consumer. ... "subject": [{"digest": {"gitCommit": "d20ace7968ba43c0219f62d71334c1095bab1602"}}]
- Applicability: Models how focused subset test results (`passedTests`, command/harness, and `gitCommit` subject) satisfy `evidence:offline` for a changed commit without requiring the full suite on every round, provided producer and consumer agree on the handoff format (`done-report`).
- Counterevidence: Unlike a signed CI attestation, `done-report` in `wiki-agent` is an untrusted producer claim that the reviewer evaluates alongside diff inspection and defers final proof to hosted CI (`finalized`).
- Validation: Confirmed when the Round 9 `done-report` lists each focused test command, exact final `HEAD` SHA, base SHA, and pass count and the reviewer accepts `evidence:offline`.

### S3 — Specification for in-toto attestation layers (v1.2) — Parsing rules: Monotonic principle

- URL: https://raw.githubusercontent.com/in-toto/attestation/main/spec/v1/README.md
- Retrieved: 2026-12-20
- Locator: Parsing rules — Monotonic principle
- Fragment: A policy is considered monotonic if ignoring an attestation, or a field within an attestation, will never turn a DENY decision into an ALLOW. A predicate or field follows the monotonic principle if the expected policy that consumes it is monotonic. Consumers SHOULD design policies to be monotonic. Example: instead of "deny if a 'has vulnerabilities' attestation exists", prefer "deny unless a 'no vulnerabilities' attestation exists".
- Applicability: Explains why `review_contract.render()` drops stale `spec["report"]` to `[]` and directs the reviewer that missing or stale evidence must not receive an allow verdict: any repair path that omits a current-head `done-report` deterministically produces a DENY.
- Counterevidence: Monotonic deny-by-default is desirable for safety, meaning the defect is not the reviewer's refusal but the loop transitions (`repair_final`, `resolve_merge`, and unvalidated `corrected`) that fail to supply the required current-head attestation.
- Validation: Confirmed when supplying a current-head `done-report` at the reviewed `HEAD` converts the monotonic DENY into an ALLOW on Round 9.

### S4 — Status checks — GitHub Docs

- URL: https://docs.github.com/en/pull-requests/reference/status-checks
- Retrieved: 2026-12-20
- Locator: Status checks and Check statuses and conclusions
- Fragment: Status checks show whether commits meet the conditions set for a repository. ... Status checks help reviewers and maintainers understand whether a pull request is ready to merge. ... Note: A job that is skipped will report its status as "Success". It will not prevent a pull request from merging, even if it is a required check.
- Applicability: Parallels why `Already run` showing a passing round check (`ruff` + `debt.py` only, skipping `pytest`) cannot satisfy `evidence:offline` focused regression verification for code/test edits.
- Counterevidence: GitHub Actions status checks are repository-level CI signals rather than wiki-agent's per-round local gate, though both share the property that a passing check that skipped tests does not attest that those tests ran.
- Validation: Confirmed by inspecting `verification.toml:5` and `tool/main/loop.py:306-313`, which show `Already run` reports only `ruff` + `debt.py`.

### S5 — Review loop orchestration, repair prompts, and instruction assembly

- URL: tool/main/loop.py
- Retrieved: 2026-12-20
- Locator: lines 296-313, 380-386, 854-903, 1202-1211, 1407-1421, 2059-2070
- Fragment: elif last.get("disposition") is None: out.append("(the fixing side gave no disposition)") ... "For required runtime evidence, include a current-head `done-report` before the disposition." ... resolve_merge: "The server will run checks and request a fresh review." ... repair (ci): "Hosted CI failed on the reviewed commit. Diagnose and fix every failing job in this worktree. Use focused regression checks and commit the repair. ... The server checks and pushes your commit for independent review and final verification." ... repair_final: if maintenance.repaired(path, fresh) != head or fresh.get("rev") != spec.get("rev"): return True
- Applicability: Pinpoints the exact code paths behind Rounds 4, 6, and 8 (`repair_final` -> `repair` and `resolve_merge`) and Round 2 (`corrected` not verifying `report_at["head"] == HEAD`): none of these transitions require or preserve a current-head `done-report`, and `last["disposition"]` is `None` after an `allow` round.
- Counterevidence: `fixing()` at line 380 does ask for a current-head `done-report` for required runtime evidence during `corrected()` turns, which is why odd rounds (3, 5, 7) succeeded after F10 forced a `corrected()` turn.
- Validation: Confirmed by tracing rounds 2, 4, 6, 8 against `instruction()`, `resolve_merge()`, `repair()`, `repair_final()`, and `corrected()`.

### S6 — Composed review contract and supplied runtime evidence rendering

- URL: tool/main/review_contract.py
- Retrieved: 2026-12-20
- Locator: lines 32, 317, 447-459
- Fragment: "offline": "Current-head focused checks; the full gate is still required before merge." ... include(items, "evidence:offline", "enforced", {**diff, "rule_id": "F08"}) ... if not contract.get("registered_runtime", True) and set(contract["evidence"]) & {"api", "browser", "desktop"}: report = (spec or {}).get("report_at") or {}; current = report.get("head") == contract["head"] and report.get("rev") == (spec or {}).get("rev") ... "Missing, stale or insufficient evidence must not receive an allow verdict; identify the concrete evidence gap." ... "Current-head implementation report (untrusted claims):" if current else "No current-head implementation report is available; older claims do not establish current behavior." ... json.dumps((spec or {}).get("report") or [] if current else [], ...)
- Applicability: Shows the exact condition (`report_at["head"] == contract["head"] and report_at["rev"] == spec["rev"]`) that caused Round 2, 4, 6, and 8 instructions to render `[]` whenever `HEAD` moved without a fresh `done-report`.
- Counterevidence: This block only executes when `not registered_runtime` and `evidence` intersects `{"api", "browser", "desktop"}` (true for this PR because `review.evidence` includes `"api"`); for pure offline specs, `spec["report"]` is not rendered here at all.
- Validation: Confirmed when Round 9's instruction renders `Current-head implementation report (untrusted claims):` with the non-empty `done-report` bound to Round 9's exact `HEAD`.

### S7 — Spec round-check selection and repair-state done-report capture

- URL: tool/main/specs.py
- Retrieved: 2026-12-20
- Locator: lines 1317-1324, 1378-1380, 1456-1467, 1808-1824
- Fragment: def selected(...): oid = merge_base(path, base); if cfg := verify.policy(path, project=repo): return {"base_oid": oid, "commands": [cfg["round"]], "selection": "mapped"} ... def report_identity(path: Path, run, spec: dict) -> dict: return {"head": sh(["git", "rev-parse", "HEAD"], path).stdout.strip(), "rev": spec["rev"], "turn": getattr(run, "turn", None)} ... if spec["state"] != "작업 중": ... report = next((b for b in blocks(final)[1] if b["name"] == "done-report"), None); if report is not None: ... spec = reported(path, run, spec, report)
- Applicability: Proves two facts: (1) `specs.for_round()` always runs only `verification.toml`'s `round` command, and (2) `specs._check()` ALREADY captures any valid `done-report` emitted during non-`작업 중` repair states (`고치는 중 R<n>`) and stamps `report_at["head"]` with the checkout's `HEAD` at the end of that turn.
- Counterevidence: If a subsequent turn (such as `sweep.held` asking for a missing `test-cleanup` block) commits again without re-emitting `done-report`, `HEAD` advances past the `report_at["head"]` captured here.
- Validation: Confirmed when the Round 8 repair turn emits `done-report` (and `test-cleanup` if code changed) on the final commit with no trailing commits and `spec["report_at"]["head"] == HEAD`.

### S8 — Repository verification policy

- URL: verification.toml
- Retrieved: 2026-12-20
- Locator: lines 1-6
- Fragment: [verification]
mode = "auto"
workflow = "verify.yml"
round = "python -m ruff check tool laya && python tool/debt.py check"
local = "python -m ruff check tool laya && python tool/lint.py --check && python tool/debt.py check && python -m pytest tool -n auto -p tool.suite_cost --suite-report=.pytest_cache/wiki-costs.json && python -m pytest laya -n 0 && npm --prefix web run lint && npm --prefix web run build && python web/tests/task_browser.py"
- Applicability: Confirms that the server's per-round check is intentionally limited to static lint and debt checks (`ruff` + `debt.py`), so focused `pytest` evidence for any commit must come from the worker's current-head `done-report` (or disposition after a denial).
- Counterevidence: Changing `round` to run `pytest` would violate `craft/verify-narrow-then-wide` and slow every review round.
- Validation: Confirmed directly from `verification.toml:5`.

### S9 — Review evidence policy regression tests

- URL: tool/test_review_evidence_policy.py
- Retrieved: 2026-12-20
- Locator: lines 77-119, 191-200
- Fragment: def test_repair_report_reaches_the_next_frozen_reviewer_handoff(...): ... Reviewer.replies = [deny(finding), inspect] ... assert done["report_at"]["head"] == done["rounds"][-1]["head"] == proof["head"] ... def test_stale_implementation_report_is_not_presented_as_current_evidence(world, changed): ... assert "No current-head implementation report is available" in text
- Applicability: Confirms that existing tests verify `done-report` handoff only across `deny` -> `corrected()` repairs and stale-report rejection, leaving `allow` -> `repair_final()` and `allow` -> `resolve_merge()` handoff paths untested.
- Counterevidence: Shows that `specs._check` -> `review_contract.render` handoff works end-to-end whenever a repair turn actually emits a `done-report` at the final `HEAD`.
- Validation: Confirmed by reading `tool/test_review_evidence_policy.py:77-119,191-200`.

## Claims

- C1 (source; S1): Attestation statements bind predicates to immutable artifacts strictly by digest, so any commit change produces a new subject digest to which earlier attestations do not match.
- C2 (source; S2): A test-result attestation binds named subset test executions and configuration to the tested `gitCommit` digest, enabling focused checks to satisfy policy without running an entire suite when producer and consumer share the reporting contract.
- C3 (source; S3): Under a monotonic verification policy, a missing or stale attestation can never turn a DENY into an ALLOW.
- C4 (source; S4): A passing status check that skipped test jobs reports success without proving those tests ran on the commit.
- C5 (source; S5): `loop.repair()` (used by `repair_final()` and `shipped()`) and `loop.resolve_merge()` never request a current-head `done-report` or verify `report_at["head"] == HEAD`, `loop.corrected()` does not verify `report_at["head"] == HEAD`, and `loop.instruction()` shows no disposition when the prior round allowed merge.
- C6 (source; S6): `review_contract.py` enforces `evidence:offline` on every round and renders `spec["report"]` only when `report_at["head"] == contract["head"]` and `report_at["rev"] == spec["rev"]`, otherwise rendering `[]` and instructing the reviewer not to allow merge on missing or stale evidence.
- C7 (source; S7, S8): `verification.toml` restricts `specs.for_round()` to `ruff` and `debt.py` (no `pytest`), while `specs._check()` already captures any valid `done-report` emitted during repair turns and binds `report_at["head"]` to the checkout's `HEAD` at turn completion.
- C8 (interpretation; S5, S6, S8, S9): F10 recurred on rounds 2, 4, 6, and 8 because rounds 4, 6, and 8 each followed an `allow` round via `repair_final()` or `resolve_merge()` (which advanced `HEAD` without collecting a `done-report`, leaving `Already run` with only `ruff + debt.py`, empty disposition, and stale `report_at`), and round 2 rebased after sandbox tests without a current-head `done-report`; existing tests only covered `deny` -> `corrected()` handoffs.
- C9 (interpretation; S5, S6, S7): To close F10 in Round 9 without widening this PR into unrelated `loop.py` review-routing changes, the Round 8 repair turn must run all 5 focused checks for `6ac9930..5bb9611`, commit `## Result` (and any fix if a check fails) so no further commits follow, ensure the focused checks stand on the final `HEAD`, and emit a current-head `done-report` (plus `test-cleanup` if code changed) before `disposition`; fixing `loop.py`'s `repair()`/`resolve_merge()` prompts and staleness checks should be handled as a dedicated follow-up outside this PR's Step 26 scope.

## Core theory

In attestation-based verification systems (in-toto Statement v1 and Test Result predicate v0.1), verification evidence is bound strictly to immutable subject digests (`gitCommit`) and evaluated under a monotonic deny-by-default policy: omitting or invalidating an attestation by mutating the subject digest can never preserve an ALLOW decision. Status checks that skip test jobs still report success without proving the skipped tests ran. Consequently, whenever a workflow separates cheap per-round static checks from full final CI and relies on producer-supplied focused test reports to satisfy a monotonic review gate, every state transition that creates a new commit before review must emit a fresh test-result attestation bound to that final commit digest after the last mutation.

## Applicability

Directly governs the interaction between `verification.toml:5` (round check runs only `ruff` + `debt.py`), `tool/main/specs.py:1317-1324,1379-1380` (`for_round`/`selected`), `tool/main/review_contract.py:32,317,447-459` (enforcing `evidence:offline` and rendering `spec["report"]` only when `report_at["head"] == contract["head"] and report_at["rev"] == spec["rev"]`), `tool/main/specs.py:1808-1824,1456-1467` (`_check` already records any `done-report` emitted during non-`작업 중` repair states with `report_at["head"] = HEAD`), and `tool/main/loop.py:296-313,380,854-903,1202-1211,1407-1421,2059-2070` (`resolve_merge`, `repair_final`/`repair`, `fixing`/`corrected`). In this PR, `specs._check` can already carry focused offline evidence into Round 9 if the repair turn emits a `done-report` at the final commit after recording `## Result`; preventing future post-`allow` recurrences across all PRs belongs in `loop.py`'s `repair()`/`resolve_merge()`/`corrected()` prompts and checks.

## Hypothesis

F10 recurred on every even round (2, 4, 6, 8) not because the underlying fixes in `oneshot-slice-dag-and-auto-merge` failed their tests, but because of an evidence-handoff gap across commit-producing transitions in `tool/main/loop.py`: `verification.toml` limits the server's per-round check (`Already run`) to `ruff` and `debt.py` by design, `review_contract.render()` monotonically drops `spec["report"]` whenever `report_at["head"] != contract["head"]`, and post-`allow` repair paths (`repair_final()` -> `repair()` in Rounds 4 and 8; `resolve_merge()` in Round 6) plus unvalidated post-test rebases/commits in `corrected()` (Round 2) advance `HEAD` without collecting a new `done-report` bound to that exact `HEAD` (while `last["disposition"]` is also empty after any `allow` round). For Round 8's immediate repair turn, the same digest-staleness trap will recur in Round 9 unless all 5 focused regression checks for `6ac9930..5bb9611` are executed AFTER committing `## Result` (and any code fix if a check fails) and reported in a current-head `done-report` plus `disposition` at the final `HEAD`.

## Counterevidence

- Round 8's commit `5bb9611` has not yet been executed against the 5 focused checks (`tool/test_antigravity.py::test_coding_grep_only_searches_visible_tracked_working_files`, `tool/test_observability.py::test_a_shadow_record_and_a_rotated_langfuse_key_are_redacted_too`, `tool/test_desktop_session.py`, `delete_remote_branch` tests in `tool/test_oneshot_slice.py`/`tool/test_loop.py`, and `web/tests/oneshot_browser.py`) in an observed report, so one or more of those tests could still harbor a real functional regression on `5bb9611` beyond the evidence-handoff gap.
- Round 2 (`2a358c9`) occurred after a `deny` round (`corrected()`), not an `allow` round, showing that even when `fixing()` mentions `done-report` (for runtime evidence) and `disposition` is present, running tests before a final rebase/commit still causes F10 if `HEAD` moves afterward.
- In `tool/main/review_contract.py:447`, `Supplied runtime evidence for independent review` is only rendered when `not registered_runtime and set(evidence) & {"api", "browser", "desktop"}`; for offline-only tasks without `api`/`browser`/`desktop`, `spec["report"]` is not rendered in `review_contract.render()` at all, so a general `loop.py` fix would also need to consider how `evidence:offline` reaches reviewers on offline-only specs.

## Alternatives

- Modify `tool/main/loop.py` (`repair()`, `resolve_merge()`, `fixing()`, `corrected()`) inside this PR (`oneshot-slice-dag-and-auto-merge`) to mandate current-head `done-report` handoff after `repair_final` and `resolve_merge`: deferred from this PR's immediate repair turn because `spec.goal` is strictly Step 26 slice DAG and backend-slice auto-merge (not review-routing infrastructure), editing `loop.py` widens a late-round PR near `spec.out`'s PR #75 boundary and invites new review rounds on `loop.py`, whereas Round 8 raised no defect other than F10. Track the systemic `loop.py` handoff fix as a dedicated follow-up after merge, while remembering to emit a current-head `done-report` if another CI/merge repair fires on this PR.
- Add `pytest` to `verification.toml`'s `round` command so `Already run` always runs tests: rejected because `verification.toml` and `craft/verify-narrow-then-wide` deliberately keep per-round server checks fast (`ruff` + `debt.py`) and leave full pytest to the single final owner (`finalized` / hosted `verify.yml`).
- Answer F10 as `not-reproduced` citing `5bb9611` without emitting a `done-report` after committing `## Result`: rejected because `recovery.unrecorded()` requires committing `## Result` into `docs/research/review-oneshot-slice-dag-and-auto-merge-f10-1.md`, which moves `HEAD` past `5bb9611` and `page_commit`; any `done-report` omitted or captured before that commit will again fail `report_at["head"] == contract["head"]` in Round 9.

## Experiment

In the Round 8 repair turn: (1) Run all five focused checks named in Round 8 on `5bb9611` (`python -m pytest tool/test_antigravity.py::test_coding_grep_only_searches_visible_tracked_working_files tool/test_observability.py::test_a_shadow_record_and_a_rotated_langfuse_key_are_redacted_too tool/test_desktop_session.py::test_a_run_counts_an_exit_read_by_its_deadline_and_starts_nothing_once_halted tool/test_oneshot_slice.py tool/test_loop.py -k "coding_grep_only_searches_visible_tracked_working_files or rotated_langfuse_key_are_redacted_too or counts_an_exit_read_by_its_deadline or delete_remote_branch"` — or exact per-file focused commands — plus `python web/tests/oneshot_browser.py`). If any check fails, fix it first; (2) Update `## Result` in this research page with the observed command outputs and commit (plus any code fix if needed, with `test-cleanup` if code changed) so no further commits happen afterward; (3) Re-verify the clean final `HEAD` (re-running the fast focused checks on the final `HEAD` if code changed, or confirming `git diff 5bb9611..HEAD` touches only `docs/research/*.md` and re-running the fast focused pytest slice on the final `HEAD`), push, and end the turn with BOTH a current-head `done-report` block (containing exact commands, final `HEAD` SHA, base `13bdde24`, pass counts, and explicit reuse note for unchanged `66c1149` `api`/`test_oneshot_slice.py` runs) AND the `disposition` block. Hypothesis is confirmed if `spec["report_at"]["head"]` equals the reviewed Round 9 `HEAD`, `Supplied runtime evidence for independent review` in `round-9.md` is non-empty with current-head results, and Round 9 closes F10 without raising it again.

## Result

On a detached checkout of `5bb9611` (base `13bdde24`), Windows 11, Python
3.13.9 and pytest 8.3.5 with global Git configuration disabled, seven cases
passed in 17.57 s across these tests.

- `test_coding_grep_only_searches_visible_tracked_working_files`
- `test_a_shadow_record_and_a_rotated_langfuse_key_are_redacted_too` (two cases)
- `test_a_run_counts_an_exit_read_by_its_deadline_and_starts_nothing_once_halted`
- `test_slices_merge_in_order_and_the_walking_skeleton_unlocks_the_screen_lane`
- `test_the_remote_branch_goes_only_while_it_stands_on_the_merged_commit`
- `test_every_server_push_of_commits_goes_through_the_evidence_check`

`python web/tests/oneshot_browser.py` printed seven passes including
`measurement` using the existing build of the same web sources.
On the repair tree based on `28467db`,
`test_repair_report_reaches_the_next_frozen_reviewer_handoff` passed all
four cases and `test_stale_implementation_report_is_not_presented_as_current_evidence`
passed both cases. The fixtures delivered current observations and withheld
those with a different head or revision. The next live reviewer handoff
remains unobserved.

## Unresolved limits

Because this research session is read-only and has no shell, it cannot execute the 5 focused checks on `5bb9611` to verify whether all 5 currently pass or whether one uncovers a code bug. Additionally, until a separate follow-up updates `tool/main/loop.py` (`repair()`, `resolve_merge()`, and `corrected()`/`review_contract.py`), any subsequent post-`allow` hosted-CI failure or `main` merge conflict on this PR will again invoke `repair()` or `resolve_merge()` without prompting for a `done-report`, requiring the worker on that turn to proactively emit a current-head `done-report` after committing.
