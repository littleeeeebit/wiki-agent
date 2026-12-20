# Review research — F10, cycle 2

Draft research before the fix of review round 9 of PR #624, written 2026-12-20. It is not a verified fact or a shared rule: the review reads it with the fix.

## Problem

Finding F10 (recurring in rounds 2, 4, 6, 8, and now 9 — cycle 2 of 2) enforces the composed review contract's mandatory `evidence:offline` obligation ('Current-head focused checks; the full gate is still required before merge') and the task spec's `verification` requirement for automated regression evidence on the exact reviewed HEAD. In Round 9 at `8a9d90b` (base `210dc698`), even after Cycle 1's repair turn had produced current-head evidence at `860affc1` (base `13bdde24`), the independent read-only reviewer again received only static lint/debt checks (`python -m ruff check tool laya && python tool/debt.py check`) under `Already run`, an empty `[]` under `Supplied runtime evidence for independent review`, and Round 8's stale disposition citing `860affc1` against `13bdde24`, leaving seven files modified between `860affc1` and `8a9d90b` (`tool/main/oneshot_kept.py:451-490`, `tool/main/oneshot_screens.py:501-536`, `tool/main/oneshot_smoke.py:20`, `tool/main/oneshot_stuck.py:53-112`, `tool/main/oneshot_build.py:502-507`, `tool/test_oneshot_measure.py:244-250`, `tool/test_oneshot_measure_app.py:76-86`) unverified by focused pytest on `8a9d90b`.

Trigger: recurrence, rounds 2, 4, 6, 8, 9.

- [P1] [P1] tool/main/oneshot_kept.py:451 — Missing current-head focused offline regression evidence at `8a9d90b` (base `210dc698`) for newly changed modules and tests

## Failed fixes

- Round 2 (`2a358c9`): Executed F1-F8 regression tests in an in-process sandbox at `fd5af52` and then rebased onto `9d0dd37d` (`2a358c9`) without re-running focused `pytest` or emitting a current-head `done-report`; `loop.corrected()` accepted the turn because it did not check `report_at['head'] == HEAD`. Fixed locally on `66c1149` and Round 3 allowed merge.
- Round 4 (`38e3978`): After Round 3 allowed merge, hosted CI failed on `tool/test_oneshot_brief.py:252,262` and `loop.allowed()` ran `repair_final()` -> `repair()`, which committed `38e3978` without requesting a `done-report`, leaving `report_at['head']` stale at `66c1149` and `Already run` with only `ruff + debt.py`. Answered in Round 4->5 (`not-reproduced` with focused evidence) and Round 5 allowed merge.
- Round 6 (`6ac9930`): After Round 5 allowed merge, `merge_preview()` detected a conflict with `main` (`13bdde24`) and `loop.resolve_merge()` committed `6ac9930` without requesting focused checks or a `done-report`, again leaving `report_at['head']` stale at `38e3978`. Answered in Round 6->7 and Round 7 allowed merge.
- Round 8 (`5bb9611`): After Round 7 allowed merge, hosted CI failed across 9 files and `repair_final()` -> `repair()` committed `5bb9611` without requesting a `done-report`, reproducing Round 4's empty `Supplied runtime evidence` (`[]`).
- Round 8 -> Round 9 (`860affc1` -> `8a9d90b`, Cycle 1 researched fix): Cycle 1 diagnosed the post-`allow` `repair_final()`/`resolve_merge()` gap but explicitly deferred `tool/main/loop.py` changes and treated `resolve_merge()` as a post-`allow` transition only. The Round 8 repair turn ran all 5 focused checks on `5bb9611`, committed `## Result` into `docs/research/review-oneshot-slice-dag-and-auto-merge-f10-1.md`, and produced `860affc1` (base `13bdde24`) with a current-head `done-report` and `disposition`. However, before Round 9 could inspect `860affc1`, `main` moved from `13bdde24` to `210dc698` (landing unrelated measurement/UI changes across the 7 files listed in Round 9); `loop.stepped()` ran `merge_preview()` at `tool/main/loop.py:1714-1716` AFTER `corrected()` had already stamped `report_at` and Round 8's `disposition`, saw a conflict with `210dc698`, and called `resolve_merge()`, which created merge commit `8a9d90b` without asking for focused tests or a `done-report` and without clearing Round 8's pre-merge disposition. On the next `stepped()` tick, `report_at['head']` (`860affc1`) no longer matched `contract['head']` (`8a9d90b`), `review_contract.ready()` let dispatch proceed anyway, and `review_contract.render()` dropped `spec['report']` to `[]`, guaranteeing F10 in Round 9.

## Sources

### S1 — Pull request merge queue is now generally available! — GitHub Changelog

- URL: https://blog.github.com/changelog/2023-07-12-pull-request-merge-queue-is-now-generally-available/
- Retrieved: 2026-12-20
- Locator: Opening overview paragraph
- Fragment: Before merge queue, developers would often need to update their pull request branches prior to merging to ensure their changes wouldn't break the main branch because of incompatibilities with pull requests already merged. Each of these updates caused a new round of continuous integration (CI) checks that would have to finish before the developer could attempt to merge. Merge queue automates this process by ensuring each pull request queued for merging is tested with any other pull requests queued ahead of it.
- Applicability: Explains why advancing `main` (`13bdde24` -> `210dc698`) and merging it into this PR (`860affc1` -> `8a9d90b`) legitimately requires a fresh round of checks on the post-merge commit rather than reusing pre-merge validation.
- Counterevidence: GitHub Merge Queue solves this by automatically triggering CI on temporary merge-group branches, whereas wiki-agent's local per-round check (`verification.toml:5`) runs only static lint/debt and relies on worker-supplied `done-report` evidence for focused tests.
- Validation: Confirmed when running the 7 focused `pytest` modules on the post-merge final `HEAD` (incorporating `210dc698`) passes and is delivered to Round 10.

### S2 — Merge conflicts — GitHub Docs

- URL: https://docs.github.com/en/pull-requests/reference/merge-conflicts
- Retrieved: 2026-12-20
- Locator: Opening paragraphs and Resolving merge conflicts
- Fragment: Merge conflicts block merging because Git cannot safely choose which version of the conflicting content to keep. You must resolve all merge conflicts before you can merge a pull request on GitHub. ... Resolving a merge conflict means choosing the final content that should appear after the branches are merged. ... On the command line, Git tells you when a merge cannot finish automatically. You cannot push the merged result until you resolve the conflict and commit the resolution.
- Applicability: Explains why `resolve_merge()` creates a new commit (`8a9d90b`) whose resolved content differs from the pre-merge tested commit (`860affc1`), invalidating pre-merge `report_at['head']` and `disposition` claims.
- Counterevidence: Clean non-conflicting merges can be resolved automatically by Git without manual edits, though even an automatic merge commit still creates a new commit SHA and can introduce semantic incompatibilities.
- Validation: Confirmed by inspecting `git show --stat --no-patch 8a9d90b` and verifying that all 7 focused `pytest` modules pass on the resolved merge tree.

### S3 — Status checks — GitHub Docs

- URL: https://docs.github.com/en/pull-requests/reference/status-checks
- Retrieved: 2026-12-20
- Locator: Opening note and Check statuses and conclusions
- Fragment: Status checks show whether commits meet the conditions set for a repository. ... Note: A job that is skipped will report its status as "Success". It will not prevent a pull request from merging, even if it is a required check. ... stale: The check run was marked stale by GitHub because it took too long.
- Applicability: Parallels why `Already run` reporting a passing `ruff + debt.py` round check on `8a9d90b` (which intentionally skips `pytest`) does not establish focused offline regression coverage on the merge commit.
- Counterevidence: GitHub Actions status checks are remote CI constructs rather than wiki-agent's local `specs.for_round()` gate, though both share the property that a passing check that skipped tests provides zero test evidence.
- Validation: Confirmed by inspecting `verification.toml:5` and Round 9's finding noting `Already run` contained only `ruff + debt.py`.

### S4 — Review loop orchestration, pre-review merge preview, and repair turns

- URL: tool/main/loop.py
- Retrieved: 2026-12-20
- Locator: lines 296-313, 826-903, 1202-1211, 1234-1273, 1345-1360, 1407-1421, 1677-1725, 1801-1848, 2009-2105
- Fragment: resolve_merge: ... 'The server will run checks and request a fresh review.' ... if head == preview['head'] or specs.sh(['git', 'merge-base', '--is-ancestor', preview['base_oid'], head], path).returncode: return stop(...) return True ... stepped(): incomplete = (pending.get('disposition') is None or ...); if pending.get('verdict') == 'deny' and incomplete ...: return corrected(...); if not ship(...): return False; ... preview = review_read(spec, merge_preview, path, head, base); if not preview['ok']: return resolve_merge(loop, spec, repo, path, preview, base) ... problem = review_contract.ready(repo, path, spec, contract)
- Applicability: Pinpoints the exact pipeline ordering bug missed by Cycle 1: `stepped()` invokes `merge_preview()` -> `resolve_merge()` at lines 1714-1716 AFTER `corrected()` (line 1686) has already stamped `report_at` and Round 8's `disposition`, and `resolve_merge()` commits `8a9d90b` without requesting focused tests or a `done-report`, without verifying `report_at['head'] == head`, and without clearing the now-stale `rounds[-1]['disposition']`.
- Counterevidence: When `origin/main` does not conflict with the repaired `HEAD`, `merge_preview()` returns `ok=True` and `stepped()` proceeds directly to `instruction()` with `corrected()`'s `report_at` intact (which is why odd rounds 3, 5, 7 passed).
- Validation: Confirmed by reading `tool/main/loop.py:854-903,1677-1725,1801-1848` and checking `git merge-tree --write-tree HEAD origin/main` before emitting Round 9's final `done-report`.

### S5 — Composed review contract readiness gate and evidence renderer

- URL: tool/main/review_contract.py
- Retrieved: 2026-12-20
- Locator: lines 377-392, 442-460
- Fragment: def ready(repo: Path, path: Path, spec: dict, contract: dict) -> str: if contract['problems']: return '; '.join(contract['problems']); if not contract['base_oid']: return ...; if contract['flows']: ... return ''; ... def render(...): if not contract.get('registered_runtime', True) and set(contract['evidence']) & {'api', 'browser', 'desktop'}: report = (spec or {}).get('report_at') or {}; current = report.get('head') == contract['head'] and report.get('rev') == (spec or {}).get('rev') ... 'Missing, stale or insufficient evidence must not receive an allow verdict; identify the concrete evidence gap.' ... json.dumps((spec or {}).get('report') or [] if current else [], ...)
- Applicability: Shows the asymmetry between `ready()` (which permits review dispatch even when `report_at['head'] != contract['head']` if `contract['flows']` is empty) and `render()` (which strictly drops `spec['report']` to `[]` on any `head` mismatch and instructs the reviewer to refuse merge).
- Counterevidence: The `Supplied runtime evidence` block only activates when `not registered_runtime` and `contract['evidence']` intersects `{'api', 'browser', 'desktop'}` (true here because `spec.review.evidence` includes `'api'`).
- Validation: Confirmed when Round 10's frozen `round-10.md` renders `Current-head implementation report (untrusted claims):` with the non-empty `done-report` matching Round 10's exact `HEAD`.

### S6 — Repair-state done-report capture and report identity stamping

- URL: tool/main/specs.py
- Retrieved: 2026-12-20
- Locator: lines 1456-1467, 1808-1824
- Fragment: def report_identity(path: Path, run, spec: dict) -> dict: return {'head': sh(['git', 'rev-parse', 'HEAD'], path).stdout.strip(), 'rev': spec['rev'], 'turn': getattr(run, 'turn', None)} ... if spec['state'] != '작업 중': ... report = next((b for b in blocks(final)[1] if b['name'] == 'done-report'), None); if report is not None: ... spec = reported(path, run, spec, report)
- Applicability: Proves that even without restarting the main app, `specs._check()` already records any valid `done-report` emitted during `고치는 중 R<n>` (including `corrected()`, `resolve_merge()`, and `repair_final()` turns) and binds `report_at['head']` to the worktree `HEAD` at turn completion.
- Counterevidence: Any subsequent commit after the turn (such as `resolve_merge()`, `shipped()`'s `repair()`, or a `sweep.held()` cleanup follow-up that omits `done-report`) moves `HEAD` past the captured `report_at['head']`.
- Validation: Confirmed when `spec['report_at']['head']` equals the final pushed `HEAD` and Round 10 receives the current-head `done-report`.

### S7 — Repository verification policy

- URL: verification.toml
- Retrieved: 2026-12-20
- Locator: lines 1-6
- Fragment: [verification]
mode = "auto"
workflow = "verify.yml"
round = "python -m ruff check tool laya && python tool/debt.py check"
local = "python -m ruff check tool laya && python tool/lint.py --check && python tool/debt.py check && python -m pytest tool -n auto -p tool.suite_cost --suite-report=.pytest_cache/wiki-costs.json && python -m pytest laya -n 0 && npm --prefix web run lint && npm --prefix web run build && python web/tests/task_browser.py"
- Applicability: Confirms that the server's per-round check (`Already run`) runs only `ruff` and `debt.py` by design, so focused `pytest` evidence for any commit (including merge commits produced by `resolve_merge()`) must be supplied by the worker's current-head `done-report`.
- Counterevidence: Adding `pytest` to `round` would violate `craft/verify-narrow-then-wide` and slow every review round unnecessarily.
- Validation: Confirmed directly from `verification.toml:5`.

### S8 — Repair test-cleanup enforcement and doc-only exclusion

- URL: tool/main/sweep.py
- Retrieved: 2026-12-20
- Locator: lines 41-56, 68-112
- Fragment: def owed(path: Path, since: str) -> bool: ... return bool(done.returncode) or any(not (n.endswith('.md') or n.startswith(('.wiki/', 'docs/'))) for n in done.stdout.split('\0') if n) ... def held(...): answer = turn(f'{text}\n\n{REPAIR}'); for last in (False, True): missing = answer is not None and unreported(path, before, report(answer)); if not missing: break; ... answer = turn(OWED)
- Applicability: Confirms that committing only `## Result` in `docs/research/review-oneshot-slice-dag-and-auto-merge-f10-2.md` does NOT trigger a `sweep.held()` follow-up turn (because `docs/` and `.md` paths are excluded), whereas if any test fails and requires a code edit, the turn MUST emit `test-cleanup` alongside `done-report` and `disposition` to avoid a trailing `OWED` turn that could invalidate `report_at['head']`.
- Counterevidence: If `git diff` fails (`done.returncode != 0`) or `before` is `UNKNOWN`, `owed()` conservatively returns `True` even for doc-only commits.
- Validation: Confirmed when Round 9's repair turn completes in one `told()` pass with no `OWED` follow-up commit after `done-report`.

### S9 — Recovery research result recording gate

- URL: tool/main/recovery.py
- Retrieved: 2026-12-20
- Locator: lines 480-508
- Fragment: def unrecorded(path: Path, researched: list[dict]) -> str: for s in researched: page = s['active']['page']; shown = specs.sh(['git', 'show', f'HEAD:{page}'], path); ... body = shown.stdout.split('## Result', 1)[-1].split('\n## ', 1)[0]; if '## Result' not in shown.stdout or PENDING in body or not body.strip(): return f'리서치 페이지 `{page}` 의 Result 에 관찰한 결과를 적지 않았다'
- Applicability: Proves that Round 9's repair turn must commit a filled `## Result` section on `docs/research/review-oneshot-slice-dag-and-auto-merge-f10-2.md` BEFORE running the final focused test confirmation and emitting `done-report`, because committing `## Result` advances `HEAD` and would otherwise stale any earlier `report_at['head']`.
- Counterevidence: None; `loop.corrected()` calls `recovery.unrecorded(path, researched)` at line 2070 on every researched repair turn.
- Validation: Confirmed when `HEAD:docs/research/review-oneshot-slice-dag-and-auto-merge-f10-2.md` contains the filled `## Result` and matches the `HEAD` reported in `done-report`.

### S10 — Cycle 1 recovery research page and recorded result for F10

- URL: docs/research/review-oneshot-slice-dag-and-auto-merge-f10-1.md
- Retrieved: 2026-12-20
- Locator: lines 126, 138, 148, 156-176
- Fragment: C9 (interpretation; S5, S6, S7): To close F10 in Round 9 without widening this PR into unrelated `loop.py` review-routing changes, the Round 8 repair turn must run all 5 focused checks for `6ac9930..5bb9611`, commit `## Result` ... and emit a current-head `done-report` ... before `disposition` ... Result: On a detached checkout of `5bb9611` (base `13bdde24`), ... seven cases passed in 17.57 s ... `python web/tests/oneshot_browser.py` printed seven passes ... On the repair tree based on `28467db`, `test_repair_report_reaches_the_next_frozen_reviewer_handoff` passed all four cases and `test_stale_implementation_report_is_not_presented_as_current_evidence` passed both cases.
- Applicability: Documents what Cycle 1 diagnosed and changed (deferring `loop.py` and assuming `resolve_merge()` was only post-`allow`), explaining why Round 8's repair passed locally on `5bb9611`/`860affc1` yet still lost its `done-report` before Round 9 when `stepped():1714-1716` invoked `resolve_merge()`.
- Counterevidence: Cycle 1 correctly noted that `loop.py`'s `resolve_merge()` and `repair()` omit `done-report`, so its diagnosis of those functions' prompts was accurate even though it missed the pre-review `stepped():1714-1716` call site.
- Validation: Confirmed by comparing Cycle 1's `## Result` (and Round 9's citation of `860affc1` / `13bdde24`) against `tool/main/loop.py:1714-1716`.

## Claims

- C1 (source; S1): Updating a pull request branch to incorporate newly merged changes from the base branch requires a new round of validation checks against the updated state because incompatibilities with already-merged pull requests can break the base branch.
- C2 (source; S2): Resolving a merge conflict chooses the final merged content and requires committing the resolution before pushing, producing a new commit distinct from the pre-merge head.
- C3 (source; S3): A passing status check whose test jobs were skipped still reports Success without proving those skipped checks ran, and checks can become stale when superseded or delayed.
- C4 (source; S4): In `tool/main/loop.py:stepped()` (lines 1677-1716), `merge_preview()` runs after `corrected()` completes and `shipped()` pushes, so a base-branch conflict detected before review invokes `resolve_merge()` (`loop.py:854-903`) mid-pipeline rather than only after `allowed()` (`1347, 1360`).
- C5 (source; S4): `resolve_merge()` tells the worker 'The server will run checks and request a fresh review' without requesting focused checks or a `done-report`, checks only that `HEAD` advanced and includes `preview['base_oid']`, and leaves `rounds[-1]['disposition']` populated so `stepped()` skips `corrected()` and `instruction()` forwards the stale pre-merge disposition to the next review.
- C6 (source; S5): `review_contract.ready()` (`tool/main/review_contract.py:377-392`) does not require `report_at['head'] == contract['head']` when `contract['flows']` is empty (`not registered_runtime`), yet `review_contract.render()` (lines 447-459) drops `spec['report']` to `[]` on any head mismatch and instructs the reviewer not to allow merge on missing or stale evidence.
- C7 (source; S6, S7): `verification.toml:5` restricts `specs.for_round()` to static `ruff + debt.py` checks (no `pytest`), while `specs._check()` (`tool/main/specs.py:1808-1824`) already captures any valid `done-report` emitted during non-`작업 중` repair states and stamps `report_at['head']` with `HEAD` at turn completion.
- C8 (source; S8, S9): `recovery.unrecorded()` (`tool/main/recovery.py:497-508`) requires a committed `## Result` section on the research page at `HEAD`, while `sweep.owed()` (`tool/main/sweep.py:41-56`) excludes `docs/` and `.md` files so a doc-only `## Result` commit does not trigger a `test-cleanup` follow-up turn.
- C9 (interpretation; S1, S2, S3, S4, S5, S7, S10): Cycle 1's fix failed immediately in Round 9 because Cycle 1 missed `stepped():1714-1716`: after Round 8's `corrected()` turn produced `860affc1` (base `13bdde24`) with a valid `done-report` and `disposition`, `main` advanced to `210dc698` across 7 unrelated measurement/UI files, triggering `resolve_merge()` before Round 9 and creating merge commit `8a9d90b` without a current-head `done-report`, which caused `render()` to send `[]` alongside the stale `860affc1` disposition.
- C10 (interpretation; S4, S5, S6, S8, S9, S10): Because the live Review Loop runs in the untouched main app process (no restart permitted), worktree edits to `loop.py` cannot protect Round 10; the Round 9 repair turn must verify `merge-tree` cleanliness against `origin/main` first, run all 7 Round 9 focused `pytest` modules plus `ruff + debt.py`, commit `## Result` (and any fix + `test-cleanup` if a test fails) with no trailing commits, re-verify on the final `HEAD`, and emit both a current-head `done-report` and `disposition` at that final `HEAD` (and proactively emit a `done-report` on any future `resolve_merge()`/`repair_final()` turn).
- C11 (interpretation; S4, S5, S6): The durable systemic fix (as a dedicated follow-up PR outside Step 26 scope) should gate the reviewer-dispatch exit (`review_contract.ready()` / `stepped()`) on current-head `report_at` after all commit-producing transitions, update `resolve_merge()` and `repair()` prompts to require focused checks and a current-head `done-report`, and invalidate or annotate stale pre-merge `last['disposition']` when `resolve_merge()` advances `HEAD`.

## Core theory

In branch-integration and continuous-delivery gating (GitHub Merge Queue, Merge Conflicts, and Status Checks), resolving a conflict against an updated base branch creates a new merge commit combining both branches' content, invalidating validations performed on the pre-merge head because interactions with newly merged base changes are untested. A static or skipped check still reports success without attesting that skipped tests ran on the new merge commit. In a multi-stage automated review pipeline, placing a state-mutating step (merge resolution) downstream of evidence collection (`corrected()`) without a post-mutation exit precondition gate creates a time-of-check/time-of-use (TOCTOU) ordering failure: every downstream commit invalidates the attestation collected upstream, yet the dispatcher still invokes a monotonic deny-by-default reviewer on the stale artifact.

## Applicability

Applies directly to `tool/main/loop.py:stepped()` (lines 1677-1848) and its interaction with `tool/main/loop.py:resolve_merge()` (lines 854-903), `tool/main/loop.py:shipped()` (lines 1234-1273), `tool/main/loop.py:instruction()` (lines 296-313), `tool/main/review_contract.py:ready()` (lines 377-392) and `render()` (lines 442-460), `tool/main/specs.py:_check()` (lines 1808-1824), `tool/main/sweep.py:owed()` (lines 41-56), `tool/main/recovery.py:unrecorded()` (lines 497-508), and `verification.toml:5`. Specifically: (1) `stepped()` calls `corrected()` at line 1686, `shipped()` at line 1688, and `merge_preview()` -> `resolve_merge()` at lines 1714-1716; (2) `resolve_merge()` commits `8a9d90b` without asking for focused tests or a `done-report` and does not clear `rounds[-1]['disposition']`; (3) `review_contract.ready()` at line 1804 checks only `problems`, `base_oid`, and `flows`, never `report_at['head'] == head` for `not registered_runtime` specs; and (4) `review_contract.render()` at line 449 drops `spec['report']` to `[]` whenever `report_at['head'] != contract['head']`. Meanwhile, `specs._check()` at `tool/main/specs.py:1814-1824` already captures any valid `done-report` emitted during non-`작업 중` repair states, so any repair or merge-resolution turn that emits a valid `done-report` on the final commit satisfies `render()` even under the currently running server.

## Hypothesis

F10 recurred in Round 9 immediately after Cycle 1's researched fix because `tool/main/loop.py:stepped()` executes a commit-producing merge-conflict repair (`merge_preview()` -> `resolve_merge()` at lines 1714-1716) AFTER `corrected()` has already collected `done-report` and Round 8's `disposition` (lines 1684-1686) and BEFORE reviewer dispatch, while `review_contract.ready()` (lines 377-392) fails to gate the reviewer-dispatch exit on `report_at['head'] == contract['head']`. When `main` advanced from `13bdde24` to `210dc698` between Round 8's repair commit (`860affc1`) and Round 9 dispatch, `resolve_merge()` created merge commit `8a9d90b` using a prompt that omits `done-report` and tells the worker 'The server will run checks and request a fresh review', leaving `spec['report_at']['head']` at `860affc1` and Round 8's `disposition` still populated for `860affc1` (`incomplete == False`), so `stepped()` skipped `corrected()`, ran only `ruff + debt.py` in `shipped()`, and dispatched Round 9 with `Supplied runtime evidence: []` and a stale disposition. Because the live Review Loop executes in the untouched main app process (not this task worktree), editing `loop.py` in this PR cannot protect Round 10; closing F10 in Round 10 requires verifying `merge-tree` compatibility against `origin/main` first, running all 7 Round 9 focused `pytest` modules plus `ruff + debt.py` so the final committed `HEAD` (with `## Result` committed and no trailing commits) carries both a current-head `done-report` and `disposition`, and proactively emitting a current-head `done-report` if the running server invokes `resolve_merge()` or `repair_final()` on any subsequent turn.

## Counterevidence

- None of the 7 focused `pytest` modules named in Round 9 (`tool/test_oneshot_measure.py`, `tool/test_oneshot_measure_app.py`, `tool/test_oneshot_front.py`, `tool/test_oneshot_ui_reuse.py`, `tool/test_oneshot_smoke.py`, `tool/test_oneshot_stuck.py`, `tool/test_oneshot_slice.py`) have been executed on `8a9d90b` yet; although Round 9's static inspection found no defects, the merge with `210dc698` (`oneshot_build.py`, `oneshot_kept.py`, `oneshot_screens.py`, `oneshot_smoke.py`, `oneshot_stuck.py`) could still harbor a real runtime test failure beyond the missing-evidence handoff.
- Because this research session is read-only and has no shell/git-log access, the exact `git log` ancestry between `860affc1` and `8a9d90b` was inferred from Round 9's finding text, Cycle 1's `## Result`, the 7 changed files (`oneshot_kept.py:451-490`, `oneshot_screens.py:501-536`, `oneshot_smoke.py:20`, `oneshot_stuck.py:53-112`, `oneshot_build.py:502-507`, `test_oneshot_measure.py:244-250`, `test_oneshot_measure_app.py:76-86`), and `tool/main/loop.py:1714-1716` rather than directly reading `git show --stat 8a9d90b`.
- Even if the Round 9 repair turn executes all 7 test modules and emits a current-head `done-report` cleanly on a non-conflicting `HEAD`, another concurrent merge to `main` arriving between the repair turn's push and `stepped()`'s `merge_preview()` at line 1714 (or later during `allowed()`'s hosted CI run) could still trigger the running server's unpatched `resolve_merge()` or `repair_final()`.

## Alternatives

- Patch `tool/main/loop.py` (`stepped()`, `resolve_merge()`, `repair()`, `review_contract.ready()`) inside this PR (`oneshot-slice-dag-and-auto-merge`) during Round 9's repair turn: rejected as the primary Round 9 fix because (a) the running Review Loop executes the untouched main app process (`verification` explicitly forbids restarting the main app), so worktree edits to `loop.py` cannot prevent another `resolve_merge()`/`repair_final()` ambush during Round 10 of this PR; (b) review-loop evidence-handoff plumbing is outside Step 26's `spec.goal` and sits right next to `spec.out`'s PR #75 boundary in `loop.py`, inviting new review findings and additional rounds when cycle 2 of 2 is already active. Track the systemic `loop.py` + `review_contract.py` exit-gate fix as a dedicated follow-up PR immediately after this PR merges.
- Answer Round 9's F10 as `not-reproduced` citing `860affc1`'s results because the 7 changed files came from `main` (`210dc698`): rejected because `8a9d90b` is a new merge commit combining `main` (`210dc698`) with this PR's edits (including `oneshot_build.py`), `review_contract.render()` matches `report_at['head'] == contract['head']` strictly by SHA, and `recovery.unrecorded()` requires committing `## Result` into `docs/research/review-oneshot-slice-dag-and-auto-merge-f10-2.md` anyway (moving `HEAD` past `8a9d90b`). Without a fresh `done-report` at the final `HEAD`, Round 10 will again receive `[]` and hard-stop the loop after cycle 2 of 2.
- Run the entire repository test suite (`verification.toml`'s `local` command) inside Round 9's repair turn: rejected because `craft/verify-narrow-then-wide` and Round 9 itself specify running only the 7 focused `pytest` modules plus `ruff + debt.py`, leaving full-suite final verification to hosted CI (`finalized`) after `머지 허용`.

## Experiment

In the Round 9 repair turn: (1) Inspect `git log --oneline -n 5` and `git show --stat --no-patch 8a9d90b` to confirm `8a9d90b` was a merge commit integrating `210dc698` after `860affc1`, and check `git merge-tree --write-tree HEAD origin/main` (after updating/checking `origin/main` if the session's Git policy permits) to verify no pending conflict with `main` will immediately trigger `loop.py:1716` `resolve_merge()` again (if a new conflict exists and the session can merge `origin/main`, resolve it first before testing). (2) Run all 7 focused `pytest` modules named in Round 9 (`python -m pytest tool/test_oneshot_measure.py tool/test_oneshot_measure_app.py tool/test_oneshot_front.py tool/test_oneshot_ui_reuse.py tool/test_oneshot_smoke.py tool/test_oneshot_stuck.py tool/test_oneshot_slice.py`) plus `python -m ruff check tool laya && python tool/debt.py check` (ensuring `shipped()`'s round gate passes without invoking `repair()` at `loop.py:1270`). If any test fails, fix the defect first and include a `test-cleanup` block. (3) Update `## Result` in `docs/research/review-oneshot-slice-dag-and-auto-merge-f10-2.md` with the observed `8a9d90b` merge confirmation and test counts, commit (ensuring no further commits occur afterward; if only `docs/research/*.md` changed, `sweep.owed()` returns `False` so no follow-up cleanup turn fires), re-run the focused `pytest` command + `ruff`/`debt.py` on that exact final `HEAD` (so execution strictly post-dates the final commit), confirm `git status` is clean, and push (or leave clean for server push if secrets-held). (4) End the turn with BOTH a valid `done-report` block covering `spec['done']` (with exact final `HEAD` SHA, merge-base SHA `210dc698` or newer, exact commands, pass counts, Python/pytest version, and explicit reuse citation for unchanged Round 8 `5bb9611` checks on `test_antigravity.py`, `test_observability.py`, `test_desktop_session.py`, and `web/tests/oneshot_browser.py`) AND the `disposition` block referencing that same final `HEAD`. Hypothesis is confirmed if `git show --stat 8a9d90b` shows the `210dc698` merge after `860affc1`, all 7 focused modules pass on the final `HEAD`, `spec['report_at']['head']` equals Round 10's reviewed `HEAD`, `round-10.md` renders a non-empty `Current-head implementation report`, and Round 10 closes F10 without recurrence. If the running server later invokes `resolve_merge()` or `repair_final()` after Round 10 allows merge, that turn must likewise run focused checks and emit a current-head `done-report` at its final `HEAD`.

## Result

The merge was `f4149cf1` with parents `860affc1` and `210dc698`.
`8a9d90be` followed it with a separate seven-file gate repair. The two
research commits through `bdd2f97f` changed only Markdown. At that head,
the merge base was `210dc698` and the preview against fetched main
`a7004e5f` exited 0.

On Windows 11, Python 3.13.9 and pytest 8.3.5, the seven modules in the
experiment ran with `-q -n 4 --maxfail=5`. The first result was 233 passed,
one failure and two setup errors in 760.39 s. All three affected test
directories recorded a held private desktop in `desktop-session.json`.
Windows still allowed the desktop to open by name. Two builds stayed at
the build stage. The third test recorded a failed automatic measurement
and kept the next round automatic despite a passing machine metric.

Running these three cases alone with `-n 0` passed in 59.55 s on the same
commit. This leaves the concurrent run unstable. No cleanup checks changed.

- `test_approved_checkpoint_restart_keeps_failure_and_rechecks_fresh_evidence`
- `test_a_secret_inside_the_owners_sentence_stays_masked_on_its_way_to_the_build`
- `test_the_owners_measurement_is_chosen_with_the_values_it_measures`

The browser fixture and web sources changed since `5bb9611`. At `bdd2f97f`,
`npm --prefix web run build && python web/tests/oneshot_browser.py` built
the current sources and printed seven passes, including measurement input
replacement in the synthetic application.

The separate 90-case precheck included four passing cases of
`test_repair_report_reaches_the_next_frozen_reviewer_handoff` and two of
`test_stale_implementation_report_is_not_presented_as_current_evidence`.
The fixtures passed current observations through to the reviewer and
withheld observations for a different head or revision. Only the app can
confirm what the next live reviewer receives after this result is committed.

## Unresolved limits

Without shell access, this read-only research session cannot inspect `git show 8a9d90b` directly or run the 7 focused `pytest` modules to rule out an actual behavioral regression introduced by merging `210dc698`. Furthermore, because the running Review Loop process executes the main checkout's unpatched `tool/main/loop.py` and cannot be restarted during this task, a concurrent `main` commit that conflicts with this PR between push and `stepped()` line 1714 (or a post-`allow` CI failure/conflict during `allowed()`) could still trigger `resolve_merge()` or `repair_final()` without prompting for a `done-report`; until a follow-up PR adds an exit gate in `tool/main/loop.py` and `tool/main/review_contract.py` and restarts the server, any such turn must proactively emit a current-head `done-report`.
