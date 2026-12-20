# Review research — F9, cycle 2

Draft research before the fix of review round 9 of PR #624, written 2026-12-20. It is not a verified fact or a shared rule: the review reads it with the fix.

## Problem

Finding F9 (recurring across rounds 1, 2, 6, 8, and 9; now cycle 2 of 2) enforces the composed review contract's mandatory `evidence:api` obligation for `oneshot-slice-dag-and-auto-merge`: actual isolated HTTP API requests and expected/observed assertions bound to the exact reviewed HEAD, merge base, and runtime environment. Although Cycle 1's fix closed the local test coverage gap in `tool/test_oneshot_slice.py:1220-1374` and emitted a current-head `done-report` at `860affc1` (base `13bdde24`), Round 9 refused again at `8a9d90b` (base `210dc698`) with `Supplied runtime evidence = []` because `loop.stepped()` immediately detected a merge conflict between `860affc1` and `origin/main` (`210dc698`) and ran `loop.resolve_merge()`, which merged five changed `oneshot_*.py` modules into `8a9d90b` without requesting a new `done-report`.

Trigger: recurrence, rounds 1, 2, 6, 8, 9.

- [P1] [P1] tool/main/oneshot_build.py:502 — Missing current-head isolated API evidence at `8a9d90b` (base `210dc698`) after stale `860affc1` report and post-report edits

## Failed fixes

- Round 1 (4d8e904) -> fd5af52 -> Round 2 (2a358c9): Added `test_slice_http_api_routes_and_isolation` with FastAPI `TestClient`, but substituted AppContainer stand-ins for real Git commands and then let a base update (`9d0dd37d`) + `runtime.py` commit advance `HEAD` to `2a358c9` without refreshing `done-report`.
- Round 2 (2a358c9) -> 66c1149 -> Rounds 3-5 -> Round 6 (6ac9930): Switched `test_slice_http_api_routes_and_isolation` to real Git against a bare origin and emitted a current-head `done-report` (clearing F9 for Rounds 3-5), but when `origin/main` moved to `13bdde24` and conflicted, `loop.resolve_merge()` created `6ac9930` without requesting a `done-report`, blanking `Supplied runtime evidence` in Round 6.
- Round 6 (6ac9930) -> Round 7 (6ac9930) -> Round 8 (5bb9611): Answered `not-reproduced` with a current-head `done-report` on `6ac9930` (clearing Round 7), but `loop.allowed()` -> `finalized()` failed `tool/test_prerequisite_review.py::test_every_server_push_of_commits_goes_through_the_evidence_check` and triggered `loop.repair_final()`, which committed `5bb9611` (`specs.delete_remote_branch`) without requesting a `done-report`, blanking `Supplied runtime evidence` in Round 8.
- Round 8 (5bb9611) -> Cycle 1 research -> 28467db / 860affc1 -> Round 9 (8a9d90b): Updated `test_slice_http_api_routes_and_isolation` to push a real S1 linked-worktree branch to `origin` and assert remote branch deletion via `GET /api/oneshot/spec/budget`, ran 57 pre-commit tests, and emitted `done-report` + `disposition` at `860affc1` against stale base `13bdde24`. Because Cycle 1's experiment never checked `git fetch origin main` + `git merge-tree --write-tree HEAD origin/main` before reporting, `loop.stepped()` immediately detected a conflict with `origin/main` (`210dc698`) before Round 9 and ran `loop.resolve_merge()`, producing `8a9d90b` (incorporating `210dc698` changes in `oneshot_build.py`, `oneshot_kept.py`, `oneshot_screens.py`, `oneshot_smoke.py`, and `oneshot_stuck.py`) with no `done-report`, so `review_contract.render()` again handed Round 9 `[]`.

## Sources

### S1 — Merged results pipelines | GitLab Docs

- URL: https://docs.gitlab.com/ci/pipelines/merged_results_pipelines/
- Retrieved: 2026-12-20
- Locator: Opening section and Troubleshooting (rules:changes:compare_to)
- Fragment: Merged results pipelines test a temporary merged commit that combines code from the source and target branches. ... This approach helps verify changes work with the code in the latest target branch, catch integration issues before merging, and ensure changes in different files work together. Merged results pipelines can’t run when the target branch has changes that conflict with the changes in the source branch. In these cases, GitLab runs a standard merge request pipeline instead. ... This commit contains changes from both your merge request branch and the target branch, which can cause rules to trigger unexpectedly.
- Applicability: Explains both why verifying against the latest target branch (`210dc698`) is essential when target-branch files (`oneshot_*.py`) interact with the PR, and the exact conflict condition under which pre-merge verification cannot run until conflicts with the target branch are resolved first.
- Counterevidence: GitLab merged results pipelines construct a temporary server-side merge commit when no conflict exists, whereas `wiki-agent`'s `loop.merge_preview()` uses `git merge-tree --write-tree` and only triggers `resolve_merge()` on an actual conflict.
- Validation: Confirmed when `git merge-tree --write-tree HEAD origin/main` exits 0 before running `test_slice_http_api_routes_and_isolation` and emitting `done-report` on the final commit.

### S2 — Pull request merge queue is now generally available! - GitHub Changelog

- URL: https://blog.github.com/changelog/2023-07-12-pull-request-merge-queue-is-now-generally-available/
- Retrieved: 2026-12-20
- Locator: Opening paragraphs
- Fragment: Before merge queue, developers would often need to update their pull request branches prior to merging to ensure their changes wouldn't break the main branch because of incompatibilities with pull requests already merged. Each of these updates caused a new round of continuous integration (CI) checks that would have to finish before the developer could attempt to merge. Merge queue automates this process by ensuring each pull request queued for merging is tested with any other pull requests queued ahead of it. Merge queue is available on private and public repos on the GitHub Enterprise Cloud plan and all public repos owned by organizations.
- Applicability: Grounds why merging `210dc698` into `860affc1` to resolve the conflict created a new commit (`8a9d90b`) requiring fresh API verification rather than reusing `860affc1`'s report, and why updating the PR branch before running checks avoids an extra post-report invalidation cycle.
- Counterevidence: GitHub merge queue automates check re-execution on queued merge groups (and is limited to eligible plans/repos), whereas `wiki-agent`'s local review loop relies on the worker's `done-report` for unconfigured `evidence:api`.
- Validation: Confirmed when the branch is up to date with `origin/main` (no conflict in `merge-tree`) before executing the final API test and publishing `done-report`.

### S3 — Cycle 1 review research for F9 and its recorded Result

- URL: docs/research/review-oneshot-slice-dag-and-auto-merge-f9-1.md
- Retrieved: 2026-12-20
- Locator: Experiment (line 194), Result (lines 196-209), and Unresolved limits (line 213)
- Fragment: On `5bb9611` (base `13bdde24`), `test_slice_http_api_routes_and_isolation` passed but a wrapper around the real `specs.delete_remote_branch` counted zero calls. With the revised test on `28467db` (test blob `5701b566`), the same probe counted one call for S1. ... Unresolved limits: (1) if `origin/main` advances with a conflicting change before Round 9 finishes and `loop.resolve_merge()` runs again, `resolve_merge()` in `tool/main/loop.py` still does not ask for a `done-report`
- Applicability: Proves that Cycle 1 fixed the S1 remote-branch deletion coverage gap on base `13bdde24`, yet omitted a pre-report `git fetch origin main` + `git merge-tree` check from its Experiment, allowing `resolve_merge()` to fire immediately after `860affc1`.
- Counterevidence: Cycle 1's `Result` accurately confirmed the local test improvement on `28467db`, which Round 9's static inspection confirmed is intact at `8a9d90b`.
- Validation: Confirmed when Cycle 2's Experiment checks `git merge-tree --write-tree HEAD origin/main` before committing `## Result` and emitting `done-report`.

### S4 — Review loop merge preview, conflict resolution, final repair, and step dispatch

- URL: tool/main/loop.py
- Retrieved: 2026-12-20
- Locator: merge_preview() 826-838, resolve_merge() 854-903, repair() 1202-1212, allowed() 1345-1360, repair_final() 1407-1421, stepped() 1711-1850, corrected() 2038 & 2059-2070
- Fragment: merge_preview: git fetch origin +refs/heads/{base}:refs/remotes/origin/{base} ... git merge-tree --write-tree head tip ... ok: result.returncode == 0. stepped (1714-1716): preview = review_read(spec, merge_preview, path, head, base); if not preview['ok']: return resolve_merge(...). resolve_merge (891-896): ... Preserve both intended behaviors ... The server will run checks and request a fresh review. (No `done-report` requested.) allowed (1345-1360): checks merge_preview before and after finalized(), calling resolve_merge() on conflict and repair_final() on final gate failure.
- Applicability: Shows the exact server code path that intercepted `860affc1` before Round 9 and created `8a9d90b` without a `done-report`, and proves that `resolve_merge()` fires only when `git merge-tree --write-tree` exits 1.
- Counterevidence: Editing `tool/main/loop.py` inside this PR worktree does not alter the currently running main server (`Keep the running main app untouched`), so this PR cannot rely on a `loop.py` change to guard Round 10.
- Validation: Confirmed when `git merge-tree --write-tree HEAD origin/main` exits 0 on the final commit before `done-report`, preventing `resolve_merge()` from running before Round 10.

### S5 — Review contract renderer exact-head report binding

- URL: tool/main/review_contract.py
- Retrieved: 2026-12-20
- Locator: render(), lines 447-460
- Fragment: if not contract.get("registered_runtime", True) and set(contract["evidence"]) & {"api", "browser", "desktop"}: report = (spec or {}).get("report_at") or {}; current = report.get("head") == contract["head"] and report.get("rev") == (spec or {}).get("rev") ... Missing, stale or insufficient evidence must not receive an allow verdict; identify the concrete evidence gap. ... json.dumps((spec or {}).get("report") or [] if current else [], ...)
- Applicability: Direct mechanism that turned `860affc1 != 8a9d90b` into `Supplied runtime evidence = []` in Round 9 and forced an F9 denial.
- Counterevidence: This strict check is intentional and protected by `tool/test_review_evidence_policy.py:191-200` (`test_stale_implementation_report_is_not_presented_as_current_evidence`).
- Validation: Confirmed when `spec['report_at']['head'] == contract['head']` at Round 10 so `render()` includes the current-head `done-report`.

### S6 — Spec completion report identity capture

- URL: tool/main/specs.py
- Retrieved: 2026-12-20
- Locator: report_identity(), reported() lines 1456-1467 and _check() lines 1814-1824
- Fragment: def report_identity(path: Path, run, spec: dict) -> dict: """Capture only while the reporting turn holds the checkout.""" return {"head": sh(["git", "rev-parse", "HEAD"], path).stdout.strip(), "rev": spec["rev"], "turn": getattr(run, "turn", None)} ... report = next((b for b in blocks(final)[1] if b["name"] == "done-report"), None); if report is not None: ... spec = reported(path, run, spec, report)
- Applicability: Confirms that `report_at['head']` is stamped with `git rev-parse HEAD` at the moment the work turn finishes with a `done-report` block, so any commit after that turn invalidates `report_at`.
- Counterevidence: If the turn commits `## Result` first and makes no further commits before returning `done-report`, `report_at['head']` matches the pushed `HEAD` exactly.
- Validation: Confirmed by verifying `git status` is clean and no commits occur after running `test_slice_http_api_routes_and_isolation` and emitting `done-report`.

### S7 — Recovery page commit, Result requirement, and cycle-2 exhaustion

- URL: tool/main/recovery.py
- Retrieved: 2026-12-20
- Locator: prepared() lines 224-228, research() lines 460-474, unrecorded() lines 497-508
- Fragment: spent = {k: state[k] for k in new if state[k]["cycles_started"] >= CYCLES}; if spent: halt(lp, spent, "exhausted", ...) ... planning.committed(path, [rel], f"docs: research {key} before fixing it again (cycle {s['active']['cycle']})") ... if "## Result" not in shown.stdout or PENDING in body or not body.strip(): return f"리서치 페이지 `{page}` 의 Result 에 관찰한 결과를 적지 않았다"
- Applicability: Shows why Cycle 2's fix turn MUST commit `## Result` strictly after `page_commit` before running the final `done-report` test, and why a failure to hold in Round 10 will exhaust recovery cycles and halt the loop.
- Counterevidence: Committing `## Result` alone is a docs-only commit that does not modify Python behavior, yet it still advances `HEAD`, so `done-report` MUST be measured on the post-`## Result` `HEAD`.
- Validation: Confirmed when `HEAD` after committing `## Result` is strictly after `page_commit`, contains non-pending `## Result`, and matches the `HEAD` reported in `done-report`.

### S8 — Test cleanup follow-up turn in repair loops

- URL: tool/main/sweep.py
- Retrieved: 2026-12-20
- Locator: owed() lines 41-56 and held() lines 68-112
- Fragment: return bool(done.returncode) or any(not (n.endswith(".md") or n.startswith((".wiki/", "docs/"))) for n in done.stdout.split("\0") if n) ... for last in (False, True): missing = answer is not None and unreported(path, before, report(answer)); if not missing: break ... answer = turn(OWED)
- Applicability: If the Cycle 2 fix turn merges `origin/main` or edits any non-doc file and omits `test-cleanup`, `sweep.held()` sends an extra `OWED` turn whose commits or response could desync `done-report` or `disposition`; always emitting a valid `test-cleanup` block avoids that extra turn.
- Counterevidence: If only `docs/research/...` is modified since `8a9d90b`, `owed()` returns `False`, so `test-cleanup` is harmless and protective either way.
- Validation: Confirmed by emitting a valid `test-cleanup` block alongside `done-report` and `disposition` in the single final turn.

### S9 — Isolated HTTP API route and real-Git slice reconciliation test

- URL: tool/test_oneshot_slice.py
- Retrieved: 2026-12-20
- Locator: test_slice_http_api_routes_and_isolation(), lines 1220-1374
- Fragment: assert git(origin, "rev-parse", f"refs/heads/{oneshot.BRANCH}") == head1; view_resp = client.get("/api/oneshot/spec/budget"); assert view_resp.status_code == 200; assert not git(origin, "branch", "--list", oneshot.BRANCH); assert git(origin, "rev-parse", "main") == head1 ... assert 202 not in nums and 203 in nums; taken = client.post("/api/loops", json={"prs": [202]}) ... assert loop.settings()["auto_merge"] is False
- Applicability: Verifies that the test code at `8a9d90b` already covers every route required by F9 — including R1 `StrictBool`, real linked-worktree remote branch deletion on `origin` via `GET /api/oneshot/spec/budget`, `/resume`, `@in_lane` measure routes, `/conflict`, `/api/prs`, and `/api/loops` — so no code rewrite is needed unless runtime execution against the `210dc698` merge reveals a regression.
- Counterevidence: Static inspection alone does not satisfy `evidence:api`; the test must actually be executed on the final reviewed `HEAD` and its exact assertions recorded in `done-report`.
- Validation: Confirmed by executing `python -m pytest -v tool/test_oneshot_slice.py::test_slice_http_api_routes_and_isolation` on the final clean commit and observing pass.

### S10 — Repository round vs local final verification gates

- URL: verification.toml
- Retrieved: 2026-12-20
- Locator: lines 1-6
- Fragment: round = "python -m ruff check tool laya && python tool/debt.py check"
local = "python -m ruff check tool laya && python tool/lint.py --check && python tool/debt.py check && python -m pytest tool -n auto -p tool.suite_cost --suite-report=.pytest_cache/wiki-costs.json && python -m pytest laya -n 0 && npm --prefix web run lint && npm --prefix web run build && python web/tests/task_browser.py"
- Applicability: Explains why `tool/lint.py --check` and `pytest` failures only surface after review approval during `finalized()`, where a failure triggers `repair_final()` without `done-report`.
- Counterevidence: Running the full `local` command during a repair turn is disallowed by `craft/verify-narrow-then-wide`; targeted pre-checks of `ruff`, `tool/lint.py --check`, `tool/debt.py check`, and affected test modules are sufficient to prevent foreseeable `finalized()` failures.
- Validation: Confirmed when targeted pre-checks pass before committing `## Result` and `finalized()` passes after Round 10 allows without triggering `repair_final()`.

## Claims

- C1 (source; S1): Testing a merged commit combining source and target branches verifies integration against the latest target branch, but merged-results verification cannot run when target-branch changes conflict with the source branch.
- C2 (source; S1): A merged commit incorporates changes from both the source and target branches, expanding the effective code under test beyond the source branch's own earlier diff.
- C3 (source; S2): Updating a pull request branch to resolve incompatibilities with commits already merged to main triggers a new round of verification checks that must finish before merging.
- C4 (source; S3): Cycle 1's fix closed the S1 remote-branch deletion coverage gap on `28467db` against base `13bdde24`, but its Experiment never required fetching `origin/main` or checking `git merge-tree` before emitting `done-report`.
- C5 (source; S4): `loop.merge_preview()` runs `git fetch origin main` and `git merge-tree --write-tree head origin/main`; `stepped()` and `allowed()` invoke `resolve_merge()` only when `merge-tree` reports a conflict (`ok=False`).
- C6 (source; S4): In `tool/main/loop.py`, `resolve_merge()` and `repair()`/`repair_final()` never request a current-head `done-report`, and `stepped()` dispatches the next review round without checking `spec['report_at']['head'] == head`.
- C7 (source; S5): `review_contract.render()` renders `spec['report']` only when `spec['report_at']['head'] == contract['head']` and `rev` matches; otherwise it supplies `[]` and forbids an allow verdict.
- C8 (source; S6): `spec['report']` and `spec['report_at']` are recorded only when a work turn outputs a `done-report` block, stamping `git rev-parse HEAD` at turn completion.
- C9 (source; S7): Recovery commits the research page at `page_commit`, requires `## Result` to be committed at `HEAD`, and halts the loop as `exhausted` if the issue recurs after cycle 2 of 2.
- C10 (source; S8): When a repair turn commits non-doc changes without a valid `test-cleanup` block, `sweep.held()` dispatches an extra `OWED` follow-up turn.
- C11 (interpretation; S1, S2, S3, S4, S5, S6): Round 9 repeated F9 because Cycle 1's fix emitted `done-report` at `860affc1` on stale base `13bdde24` without first checking `git merge-tree --write-tree HEAD origin/main`, so `stepped()` immediately detected the conflict with `origin/main` (`210dc698`), ran `resolve_merge()` to create `8a9d90b` without a `done-report`, and caused `review_contract.render()` to emit `Supplied runtime evidence = []`.
- C12 (interpretation; S4, S5, S6): Patching `tool/main/loop.py` inside the `oneshot-slice-dag-and-auto-merge` worktree cannot protect Round 10 because the running main server executes `main`'s `loop.py` and must remain untouched; preventing another stale `report_at` in Round 10 requires preventing `resolve_merge()` and `repair_final()` from firing after the final `done-report`.
- C13 (interpretation; S4, S7, S8, S10): Closing F9 deterministically on cycle 2 of 2 requires ordering every commit-producing step before the final API run: fetch `origin/main` and resolve any `merge-tree` conflict first, pre-check affected `finalized()` targets (`ruff`, `tool/lint.py --check`, `tool/debt.py check`, targeted `oneshot_*`/`prerequisite_review`/`loop` tests), commit `## Result` strictly after `page_commit` and re-confirm clean `git status` and `merge-tree`, then execute `test_slice_http_api_routes_and_isolation` on that exact final `HEAD` and emit `done-report`, `test-cleanup`, and `disposition` in the same final turn.
- C14 (source; S9): `tool/test_oneshot_slice.py:1220-1374` already exercises all required HTTP routes and real Git linked-worktree remote branch deletion on `origin`; no further test code edits are needed unless running it on `8a9d90b` (or a newer `origin/main` merge) exposes a regression.
- C15 (source; S10): `verification.toml` runs only `ruff` and `debt.py` during review rounds and defers `tool/lint.py --check` and `pytest` to `local` final verification (`finalized()`).

## Core theory

In commit-bound verification pipelines (such as GitLab merged-results pipelines and GitHub merge queues), verification evidence is only valid for the exact integrated tree that merges the PR branch with the current target branch. When the target branch moves with conflicting changes, automated merged-result verification cannot run until the conflict is resolved, and every conflict-resolution merge creates a new commit combining both branches' changes that invalidates earlier commit-bound check results and requires a fresh verification run. Furthermore, in a self-hosted control plane where a live server running `main` orchestrates verification of a PR branch, changes to orchestration code inside the PR branch do not govern that PR's own review rounds; the PR branch must satisfy the running control plane's pre-verification integration invariant before attaching its final attestation.

## Applicability

Applies directly to `tool/main/loop.py:826-903, 1202-1212, 1345-1360, 1407-1421, 1711-1850, 2038, 2059-2070`, `tool/main/review_contract.py:447-460`, `tool/main/specs.py:1456-1467, 1814-1824`, `tool/main/recovery.py:224-228, 460-474, 497-508`, `tool/main/sweep.py:41-56, 68-112`, `verification.toml:5-6`, and `tool/test_oneshot_slice.py:1220-1374`. Because `loop.merge_preview()` triggers `resolve_merge()` only when `git merge-tree --write-tree head origin/main` returns exit code 1 (an actual conflict, not a clean advance of `origin/main`), and `allowed()` triggers `repair_final()` only when `finalized()` fails, verifying `merge-tree` cleanliness against freshly fetched `origin/main` and pre-checking affected `local` gate targets before the final commit + API test + `done-report` directly prevents the running server from creating another un-reported commit before Round 10 or during `finalized()`. Static inspection in Round 9 already confirmed `tool/test_oneshot_slice.py:1220-1374` has no code defects on `8a9d90b`, so the only remaining gap is executing that test on the final conflict-free post-`## Result` commit and delivering its `done-report` intact to Round 10.

## Hypothesis

F9 recurred in Round 9 despite Cycle 1 fixing the test coverage gap because of two coupled conditions: (1) Cycle 1's fix turn ran its final API test and emitted `done-report` at `860affc1` against a stale merge base (`13bdde24`) without first running the same `git fetch origin main` + `git merge-tree --write-tree HEAD origin/main` conflict check that `loop.merge_preview()` (`tool/main/loop.py:826-838`) runs immediately before Round 9; and (2) the currently running main server executes `main`'s `tool/main/loop.py`, where `resolve_merge()` (`loop.py:854-903`) and `repair_final()` (`loop.py:1407-1421`) advance `HEAD` without requesting `done-report` and `stepped()` (`loop.py:1711-1850`) dispatches the review round even when `spec['report_at']['head'] != head`, causing `review_contract.render()` (`review_contract.py:447-460`) to emit `[]`. Because the running main app must remain untouched (`no restart`), patching `tool/main/loop.py` inside this task worktree cannot prevent `resolve_merge()` or `repair_final()` in the running server during Round 10; instead, this PR's Cycle 2 fix turn must eliminate every server-triggered post-report commit by integrating any conflicting `origin/main` tip first, pre-checking all `finalized()` gates touched by `8a9d90b` and its `210dc698` merge, committing `## Result` (and any needed repair) strictly before the final API run, and only then executing `test_slice_http_api_routes_and_isolation` on that exact clean, conflict-free `HEAD` and emitting `done-report` + `test-cleanup` + `disposition` in the same turn.

## Counterevidence

- Round 9's diff between `860affc1` and `8a9d90b` was not merely a metadata bump: merging `210dc698` brought real changes into five production modules (`oneshot_build.py:502-507`, `oneshot_kept.py:451-490`, `oneshot_screens.py:501-536`, `oneshot_smoke.py:20`, `oneshot_stuck.py:53-112`) that touch `/api/oneshot/spec/{repo}` view helpers (`oneshot_kept.shown`, `oneshot_stuck.proposal`) and smoke handling, so re-running isolated API and module checks on the merged tree is genuinely needed rather than a pure bureaucratic formality.
- Even if the fix turn fetches `origin/main` and confirms `git merge-tree --write-tree HEAD origin/main` exits 0 right before emitting `done-report`, a brand-new conflicting PR landing on `origin/main` in the window between the fix turn's push and `loop.stepped()`/`loop.allowed()` could still trigger `resolve_merge()` in the running server.
- In Round 1 (`4d8e904`) and Round 2 (`fd5af52`), F9 was caused by real missing/mocked HTTP API tests, and in Round 8 (`5bb9611`) `test_slice_http_api_routes_and_isolation` had a genuine coverage gap on `_remote_deleted`; only Rounds 6 and 9 (and the second half of Round 2 and Round 8) were pure post-report `HEAD` invalidation.

## Alternatives

- Edit `tool/main/loop.py` inside this PR so `resolve_merge()`, `repair()`, and `repair_final()` ask for a `done-report` and `stepped()` checks `report_at['head'] == head` before dispatching review. Not chosen first because: (a) the running main app runs `main`'s `loop.py` and the task specification explicitly forbids restarting or touching the running main app, so editing `loop.py` in this worktree cannot protect Round 10 of this PR; and (b) modifying general Review Loop orchestration is outside `oneshot-slice-dag-and-auto-merge`'s declared goal and belongs in a dedicated Review Loop follow-up task after this PR merges.
- Answer `not-reproduced` on `8a9d90b` without committing `## Result` or checking `origin/main`. Not chosen because `recovery.unrecorded()` (`tool/main/recovery.py:497-508`) rejects any fix turn that leaves `## Result` pending in `HEAD`, so a new commit after `page_commit` is mandatory; running `test_slice_http_api_routes_and_isolation` before that commit would again leave `report_at['head']` stale or untested at the final `HEAD`.
- Run the entire `verification.toml` `local` command (`pytest tool`, `pytest laya`, `npm lint/build`, `task_browser.py`) inside the repair turn before `done-report`. Not chosen because `craft/verify-narrow-then-wide` forbids running the full suite on a repair turn and wastes time during which `origin/main` can drift further and create another merge conflict; run only targeted checks covering `oneshot_*`, `loop.py` `pruned`, `test_prerequisite_review.py`, `ruff`, `tool/lint.py --check`, and `tool/debt.py check`.

## Experiment

In the Cycle 2 fix turn (after the server commits `docs/research/review-oneshot-slice-dag-and-auto-merge-f9-2.md` at `page_commit` on top of `8a9d90b`): (1) Run `git fetch origin +refs/heads/main:refs/remotes/origin/main` and `git merge-tree --write-tree HEAD origin/main`; if exit code is 1 (conflict with a newer `origin/main` beyond `210dc698`), merge `origin/main` cleanly now before any test reporting so the running server's `loop.merge_preview()` will not invoke `resolve_merge()` after `done-report`. (2) Run targeted pre-checks for every changed/merged surface and `finalized()` trap without widening to the full suite: `python -m ruff check tool laya`, `python tool/lint.py --check`, `python tool/debt.py check`, `python -m pytest tool/test_oneshot_slice.py tool/test_oneshot_build.py tool/test_oneshot_stuck.py tool/test_oneshot_smoke.py tool/test_oneshot_screens.py tool/test_prerequisite_review.py::test_every_server_push_of_commits_goes_through_the_evidence_check tool/test_loop.py -k pruned` (fix any merge regression if one appears). (3) Record the observed pre-commit test/merge-tree results in `## Result` of `docs/research/review-oneshot-slice-dag-and-auto-merge-f9-2.md`, commit `## Result` (and any repair) so `HEAD` is strictly after `page_commit`, confirm `git status` is clean, and re-run `git fetch origin +refs/heads/main:refs/remotes/origin/main` and `git merge-tree --write-tree HEAD origin/main` to confirm exit code 0 on the final commit. (4) ONLY AFTER that final commit (making zero further commits afterward), run `python -m pytest -v tool/test_oneshot_slice.py::test_slice_http_api_routes_and_isolation` on that exact `HEAD` and capture `git rev-parse HEAD`, `git merge-base origin/main HEAD`, Python/pytest version, command, and expected/observed HTTP route assertions (`POST /api/oneshot/spec/budget/r1` 400/422/200 `StrictBool`, `GET /api/oneshot/spec/budget` 200 real linked-worktree remote branch deletion on `origin` + S5 unlock + S2 start, `POST /api/oneshot/spec/budget/resume` 200, `@in_lane` measure endpoints 200/409, `POST /api/oneshot/spec/budget/conflict` 200, `GET /api/prs` + `POST /api/loops` slice-PR exclusion and `auto_merge is False`). (5) Push that exact `HEAD` and end the same turn with `done-report` (recording the final `HEAD`, `merge-base`, environment, command, and assertions), `test-cleanup`, and `disposition` (`action: "fixed"`). Confirmation: `loop.merge_preview()` returns `ok=True` without running `resolve_merge()`, Round 10 receives a non-empty `Current-head implementation report` bound to `contract['head']`, Round 10 allows, and `finalized()` passes without spawning `repair_final()`.

## Result

Git history corrects the draft's chronology. Replaying the merge preview
of `860affc1` against `210dc698` returned 1 with conflicts in
`tool/main/oneshot_needs.py` and `web/tests/oneshot_browser.py`.
`f4149cf1` merged those parents. Its single-parent successor `8a9d90be`
repaired the structural gate. Both commits postdate the previous report.

At `bdd2f97f` (merge base `210dc698`), fetching main and running
`git merge-tree --write-tree HEAD origin/main` against `a7004e5f` returned 0.
`test_slice_http_api_routes_and_isolation` passed in the seven-module
precheck on Windows 11 with Python 3.13.9 and pytest 8.3.5. FastAPI
rejected missing and non-boolean R1 choices with 400 and 422. Both boolean
choices returned 200. After the simulated GitHub merge, GET returned 200,
removed the real S1 branch from the temporary bare origin, preserved main
at the merged commit and opened the split alongside S2. Resume, measurement
and conflict requests stayed in S2. The ordinary PR list excluded the slice.

The additional build, push, cleanup, merge and evidence checks passed
90 cases. These included `test_every_server_push_of_commits_goes_through_the_evidence_check`
and `test_the_remote_branch_goes_only_while_it_stands_on_the_merged_commit`.
The screen tests live in `test_oneshot_front.py` and `test_oneshot_ui_reuse.py`.
The unqualified lint check reported 19 host hook wiring differences.
`python tool/lint.py --check --no-wiring` found no worktree issues.
The F10 result records three Windows cleanup failures in the first batch.
The next live review and final verification remain unobserved.

## Unresolved limits

Because this is cycle 2 of 2 (`recovery.py:224-228`), a third F9 recurrence would halt the loop as `exhausted` and require owner intervention. Two external race risks remain outside this PR's worktree control until `tool/main/loop.py` is updated in a separate Review Loop task on `main`: (1) if another PR merges into `origin/main` with a textual conflict against this branch during the short window between the fix turn's `merge-tree` check and `loop.stepped()`/`loop.allowed()`, the running server's `resolve_merge()` will still create a merge commit without requesting `done-report`; and (2) an unrelated failure outside the targeted `oneshot_*`/`loop`/`lint`/`debt` checks during `finalized()` (such as `laya` or `web/tests/task_browser.py`) could still trigger the running server's `repair_final()` without requesting `done-report`.
