# Review research — F9, cycle 1

Draft research before the fix of review round 8 of PR #624, written 2026-12-20. It is not a verified fact or a shared rule: the review reads it with the fix.

## Problem

Finding F9 (recurring across rounds 1, 2, 6, and 8) tracks the composed review contract's mandatory `evidence:api` obligation for `oneshot-slice-dag-and-auto-merge`: actual isolated HTTP API requests and expected/observed assertions bound to the exact reviewed commit HEAD, merge base, and environment. After Round 1's missing FastAPI `TestClient` suite was added and Round 2's Git stand-ins were replaced with real Git, F9 kept returning whenever a subsequent branch mutation — a base-merge conflict resolution (`2a358c9` in Round 2, `6ac9930` in Round 6) or a post-approval final-gate repair (`5bb9611` in Round 8) — advanced `HEAD` past the last `done-report` without capturing a new `done-report`, causing `review_contract.render()` to hand the read-only reviewer an empty `Supplied runtime evidence` list (`[]`). Additionally, `test_slice_http_api_routes_and_isolation` does not actually execute `specs.delete_remote_branch` / `_remote_deleted` (the `5bb9611` change) during `GET /api/oneshot/spec/budget` because S1's `refs/heads/oneshot-initial` branch is never created in that test.

Trigger: recurrence, rounds 1, 2, 6, 8.

- [P1] [P1] tool/main/oneshot_build.py:1430 — Missing current-head isolated API evidence after `5bb9611` changes to `specs.delete_remote_branch`, `loop.py`, and `oneshot_build.py`

## Failed fixes

- Round 1 (4d8e904) -> fd5af52 -> Round 2 (2a358c9): Added `test_slice_http_api_routes_and_isolation` at `fd5af52`, but (a) replaced real `git push`/`fetch`/`worktree` commands with AppContainer stand-ins instead of running real Git, and (b) a subsequent base update to `9d0dd37d` plus `tool/main/runtime.py` changes advanced the branch to `2a358c9` without capturing a current-head `done-report`, leaving `Supplied runtime evidence` empty (`[]`) and the Round 1 disposition bound to stale commit `fd5af52`.
- Round 2 (2a358c9) -> 66c1149 -> Rounds 3-5: Rewrote `test_slice_http_api_routes_and_isolation` to run real Git against a bare origin and supplied a current-head `done-report`, which cleared F9 for Rounds 3-5. However, this held only until `main` advanced from `9d0dd37d` to `13bdde24` and `loop.resolve_merge()` merged `main` into the branch at `6ac9930`: `resolve_merge()` asks only for conflict resolution and commit, never for a current-head `done-report`, so Round 6 received `Supplied runtime evidence = []` and empty disposition.
- Round 6 (6ac9930) -> Round 7 (6ac9930): Answered `not-reproduced` and emitted a current-head `done-report` for `6ac9930`, which satisfied Round 7 (`6ac9930`). However, when `loop.allowed()` ran `finalized()` (the full local gate in `verification.toml`), `tool/test_prerequisite_review.py:418-425` (`test_every_server_push_of_commits_goes_through_the_evidence_check`) requires remote-branch deletion pushes in `tool/main/*.py` to use the exact literal `--force-with-lease=refs/heads/{branch}:{approved}`, triggering `loop.repair_final()` to extract `specs.delete_remote_branch` at `5bb9611` — again through a prompt (`loop.repair()`) that never requests a `done-report` — leaving Round 8 with `Supplied runtime evidence = []` and empty disposition.

## Sources

### S1 — Pull request merge queue is now generally available! - GitHub Changelog

- URL: https://blog.github.com/changelog/2023-07-12-pull-request-merge-queue-is-now-generally-available/
- Retrieved: 2026-12-20
- Locator: Opening paragraphs and Updates
- Fragment: Before merge queue, developers would often need to update their pull request branches prior to merging to ensure their changes wouldn't break the main branch because of incompatibilities with pull requests already merged. Each of these updates caused a new round of continuous integration (CI) checks that would have to finish before the developer could attempt to merge. Merge queue automates this process by ensuring each pull request queued for merging is tested with any other pull requests queued ahead of it.
- Applicability: Explains why advancing the merge base (`9d0dd37d` in Round 2 and `13bdde24` in Round 6) invalidates prior API test evidence and requires re-verifying against the updated base commit.
- Counterevidence: GitHub merge queue automates re-running CI on a temporary merge group; in a local review loop without a registered automated API runner, the worker (or loop orchestration) must explicitly re-run and re-report API checks after a base update.
- Validation: Confirmed when API checks are executed on the final post-merge HEAD and base `13bdde24` (or current `merge-base origin/main HEAD`) and recorded in `done-report`.

### S2 — Status checks - GitHub Enterprise Server 3.23 Docs

- URL: https://docs.github.com/en/enterprise-server@3.23/pull-requests/reference/status-checks
- Retrieved: 2026-12-20
- Locator: Introduction, Check statuses and conclusions, and Retention of checks
- Fragment: Status checks show whether commits meet the conditions set for a repository. ... Anyone with write permissions to a repository can set the state for any status check in the repository. ... A job that is skipped will report its status as "Success". It will not prevent a pull request from merging, even if it is a required check. ... stale: The check run was marked stale by GitHub because it took too long. ... To merge a pull request with checks that are both required and archived, you must rerun the checks.
- Applicability: Establishes both why commit-bound checks must be rerun when stale/missing and the exception that a bare pass flag or skipped check (like `verification.toml`'s lint-only `round` command) cannot prove runtime API assertions.
- Counterevidence: GitHub status checks are commit-level external signals, whereas wiki-agent's local `evidence:api` obligation uses `done-report` claims plus read-only inspection of the diff and test code.
- Validation: Confirmed when `done-report` supplies concrete executed command, exact HEAD/base, and expected/observed HTTP assertions rather than relying on the lint-only round gate.

### S3 — SLSA • Provenance (v1.2)

- URL: https://slsa.dev/spec/v1.2/provenance
- Retrieved: 2026-12-20
- Locator: Provenance overview
- Fragment: In SLSA 'provenance' refers to verifiable information that can be used to track an artifact back, through all the moving parts in a complex supply chain, to where it came from. It's the verifiable information about software artifacts describing where, when, and how something was produced. ... Build provenance - tracks the output of a build process back to the source code used to produce that output. Source provenance - tracks the creation of source code revisions and the change management processes that were in place during their creation.
- Applicability: Grounds why `review_contract.py` binds supplied runtime evidence to exact source revision (`head`, `rev`) and forbids reusing evidence from an earlier commit after source mutations.
- Counterevidence: SLSA provenance describes cryptographically verifiable supply-chain metadata, whereas local `done-report` entries in wiki-agent are untrusted worker claims (`Current-head implementation report (untrusted claims)`) evaluated alongside the source diff.
- Validation: Confirmed when the reported command, commit SHA, merge base, and assertions match the exact reviewed HEAD in Round 9.

### S4 — Verification Summary Attestations — Macaron documentation

- URL: https://oracle.github.io/macaron/pages/vsa.html
- Retrieved: 2026-12-20
- Locator: Use cases, Schema, and Example
- Fragment: Enabling delegated verification: This allows software consumers to make use of verification results from another party. ... subject: array of ResourceDescriptor objects. Subjects of the VSA. Each entry is a software component being verified by Macaron. If the software component is also an artifact, a SHA256 digest is also recorded. ... verifiedLevels: Indicates the highest level of each SLSA track verified for the software component (and not its dependencies), or "FAILED" if policy verification failed. ... This VSA communicates that the subject software component "pkg:github.com/slsa-framework/slsa-verifier@7e1e47d7d793930ab0082c15c2b971fdb53a3c95" passed the following policy
- Applicability: Illustrates delegated verification bound to an exact commit SHA (`@<sha>`) and policy, and notes the explicit scope limit that verification applies only to that exact subject revision.
- Counterevidence: A VSA is signed by an independent verifier tool, whereas wiki-agent's local `done-report` is emitted by the implementing session and audited by the read-only reviewer.
- Validation: Confirmed when `spec['report_at']['head']` matches `contract['head']` and the read-only reviewer receives the non-empty report bound to that commit.

### S5 — Review contract renderer — exact-head report binding

- URL: tool/main/review_contract.py
- Retrieved: 2026-12-20
- Locator: render(), lines 447-460
- Fragment: if not contract.get("registered_runtime", True) and set(contract["evidence"]) & {"api", "browser", "desktop"}:
    report = (spec or {}).get("report_at") or {}
    current = report.get("head") == contract["head"] and report.get("rev") == (spec or {}).get("rev")
    ... Missing, stale or insufficient evidence must not receive an allow verdict; identify the concrete evidence gap. ... "Current-head implementation report (untrusted claims):" if current else "No current-head implementation report is available; older claims do not establish current behavior.", json.dumps((spec or {}).get("report") or [] if current else [], ...)
- Applicability: Direct code path that produced `Supplied runtime evidence = []` in Rounds 2, 6, and 8 whenever `report_at['head'] != contract['head']`.
- Counterevidence: This strict check is intentional and tested by `tool/test_review_evidence_policy.py:191-200` (`test_stale_implementation_report_is_not_presented_as_current_evidence`); relaxing it would weaken evidence integrity.
- Validation: Confirmed when `report_at['head'] == contract['head']` at Round 9 and `render()` populates the non-empty report block.

### S6 — Spec report identity capture on turn completion

- URL: tool/main/specs.py
- Retrieved: 2026-12-20
- Locator: report_identity(), reported(), and _check(), lines 1456-1467 and 1814-1824
- Fragment: def report_identity(path: Path, run, spec: dict) -> dict:
    """Capture only while the reporting turn holds the checkout."""
    return {"head": sh(["git", "rev-parse", "HEAD"], path).stdout.strip(), "rev": spec["rev"], "turn": getattr(run, "turn", None)}
...
report = next((b for b in blocks(final)[1] if b["name"] == "done-report"), None)
if report is not None:
    ... spec = reported(path, run, spec, report)
- Applicability: Shows `spec['report']` and `spec['report_at']` are updated exclusively when a work turn outputs a `done-report` block, stamping `HEAD` at turn completion.
- Counterevidence: If a turn emits `done-report` before committing, or if any later turn commits without emitting `done-report`, `report_at['head']` stays behind `HEAD`.
- Validation: Confirmed when the fix turn commits everything first and emits `done-report` in the same final turn on a clean tree.

### S7 — Review loop repair, conflict resolution, and final-gate repair prompts

- URL: tool/main/loop.py
- Retrieved: 2026-12-20
- Locator: fixing() lines 380-382, resolve_merge() lines 891-903, repair() lines 1202-1212, repair_final() lines 1407-1421, corrected() lines 2059-2070
- Fragment: fixing: "For required runtime evidence, include a current-head `done-report` before the disposition."
resolve_merge: "The server tested PR head ... They conflict. ... Preserve both intended behaviors ... The server will run checks and request a fresh review."
repair: "The server ran the gate `{cmd}` in this worktree and it failed: ... Fix it, commit, and push the task branch."
corrected: checks disposition, evidence string, HEAD not in unfixed, and recovery.unrecorded(path, researched) — does not check spec['report_at']['head'] == HEAD.
- Applicability: Explains why Rounds 2 and 6 (`resolve_merge`) and Round 8 (`repair_final` -> `repair`) all advanced `HEAD` with empty disposition and without refreshing `done-report`.
- Counterevidence: Changing `loop.py` is outside `oneshot-slice-dag-and-auto-merge`'s scope, so this PR's fix turn must satisfy the invariant directly (pre-checking final-gate tests and emitting `done-report` after the final commit).
- Validation: Confirmed by inspecting `loop.py` and verifying that preventing a `repair_final()` failure avoids another un-reported commit.

### S8 — Repository verification configuration

- URL: verification.toml
- Retrieved: 2026-12-20
- Locator: lines 1-6
- Fragment: round = "python -m ruff check tool laya && python tool/debt.py check"
local = "python -m ruff check tool laya && python tool/lint.py --check && python tool/debt.py check && python -m pytest tool -n auto -p tool.suite_cost --suite-report=.pytest_cache/wiki-costs.json && python -m pytest laya -n 0 && npm --prefix web run lint && npm --prefix web run build && python web/tests/task_browser.py"
- Applicability: Explains both why `Already run` during review rounds shows only `ruff` + `debt.py` (never `pytest` API tests) and why `tool/test_prerequisite_review.py` only failed later during `finalized()` (`local`) after Round 7 allowed.
- Counterevidence: Running the full `local` suite during a repair turn is forbidden by `craft/verify-narrow-then-wide`; only targeted checks covering the changed behavior and shared contract tests should be run before `done-report`.
- Validation: Confirmed by running targeted `ruff`, `debt.py`, `test_prerequisite_review.py::test_every_server_push_of_commits_goes_through_the_evidence_check`, `test_loop.py -k pruned`, and `test_oneshot_slice.py` before committing/reporting.

### S9 — Server push guard test that triggered commit 5bb9611

- URL: tool/test_prerequisite_review.py
- Retrieved: 2026-12-20
- Locator: test_every_server_push_of_commits_goes_through_the_evidence_check(), lines 418-425
- Fragment: def test_every_server_push_of_commits_goes_through_the_evidence_check():
    """A new push that skips `prerequisite_review.push` fails here; deleting a remote branch uploads nothing."""
    ...
    if re.search(r"""["']push["']""", line) and "stash" not in line and "prerequisite_review.push(" not in line and "--force-with-lease=refs/heads/{branch}:{approved}" not in line
- Applicability: Explains the exact origin of `5bb9611` (`specs.delete_remote_branch` in `tool/main/specs.py:685-690`): `finalized()` after Round 7 failed on this static check, causing `repair_final()` to refactor remote-branch deletion without emitting a `done-report`.
- Counterevidence: The refactor in `5bb9611` is already committed and matches the allowlisted literal `--force-with-lease=refs/heads/{branch}:{approved}`.
- Validation: Confirmed by running `pytest tool/test_prerequisite_review.py::test_every_server_push_of_commits_goes_through_the_evidence_check` on the final commit.

### S10 — Slice HTTP API isolation test setup

- URL: tool/test_oneshot_slice.py
- Retrieved: 2026-12-20
- Locator: test_slice_http_api_routes_and_isolation(), lines 1222-1293
- Fragment: repo = tmp_path / "budget"; shutil.copytree(world, repo); specs.update("budget", oneshot.BRANCH, worktree=str(repo)) ... subprocess.run(["git", "branch", "-m", "main"], cwd=repo, ...) ... # S1 tree is `repo` itself; give S1 a linked worktree branch so reconcile checks it cleanly. ... s1_tree = Path(oneshot_slice.find(spec(), "S1")["worktree"]) ... view_resp = client.get("/api/oneshot/spec/budget")
- Applicability: Shows that despite the comment on line 1256, `test_slice_http_api_routes_and_isolation` leaves S1 pointing at `repo` on branch `main` and never creates/pushes `refs/heads/oneshot-initial`, so `GET /api/oneshot/spec/budget` reconciliation skips `_remote_deleted` / `specs.delete_remote_branch`.
- Counterevidence: Lines 400-412 (`test_slices_merge_in_order_and_the_walking_skeleton_unlocks_the_screen_lane`) do exercise remote branch deletion on S2 directly via `merge_worker`, just not through the HTTP `GET /api/oneshot/spec/budget` route.
- Validation: Confirmed when `test_slice_http_api_routes_and_isolation` creates a real S1 linked worktree branch pushed to `origin` and asserts `git(origin, 'branch', '--list', oneshot.BRANCH) == ''` after `GET /api/oneshot/spec/budget`.

### S11 — Slice reconciliation branch cleanup and remote deletion

- URL: tool/main/oneshot_build.py
- Retrieved: 2026-12-20
- Locator: _drop_branch() and _remote_deleted(), lines 1578-1604
- Fragment: def _drop_branch(repo_path: Path, s: dict, commit: str) -> list[str]:
    branch = s.get("branch") or ""
    if not branch: return []
    head = specs.sh(["git", "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"], repo_path, 30)
    if head.returncode: return []
    ...
    return notes + _remote_deleted(repo_path, branch, s.get("head") or "", commit)
def _remote_deleted(...): ... done = specs.delete_remote_branch(repo_path, branch, head)
- Applicability: Proves that when `refs/heads/oneshot-initial` does not exist in `test_slice_http_api_routes_and_isolation`, `_drop_branch` returns `[]` at line 1584 before ever calling `_remote_deleted` or `specs.delete_remote_branch`.
- Counterevidence: When a real slice branch exists locally and on `origin` with a matching tree, `_drop_branch` deletes both local and remote branches via `specs.delete_remote_branch`.
- Validation: Confirmed when `GET /api/oneshot/spec/budget` in `test_slice_http_api_routes_and_isolation` deletes both the local and remote S1 branch on the bare `origin` and leaves no cleanup errors.

## Claims

- C1 (source; S1): Updating a pull request branch to incorporate newer base commits invalidates earlier check results and requires a new verification run against the updated base.
- C2 (source; S2): Commit status checks must be rerun when stale or archived, and a skipped or minimal check cannot substitute for required behavioral verification.
- C3 (source; S3): Provenance binds verification claims to the exact source revision and process that produced them.
- C4 (source; S4): Delegated verification summaries apply only to the exact attested subject commit/revision and policy, not to later unverified revisions.
- C5 (source; S5): `review_contract.render()` supplies `spec['report']` only when `spec['report_at']['head'] == contract['head']` and `rev` matches; otherwise it renders `[]` and instructs the reviewer not to allow merge.
- C6 (source; S6): `spec['report']` and `spec['report_at']` are recorded only when a work turn emits a `done-report` block, stamping `HEAD` at the end of that turn.
- C7 (source; S7): In `tool/main/loop.py`, `resolve_merge()` and `repair()` (used by `shipped()` and `repair_final()`) do not request a `done-report`, and `corrected()` does not validate `report_at['head'] == HEAD`.
- C8 (source; S8): `verification.toml` configures `round` to run only `ruff` and `debt.py`, deferring `pytest` (including `test_oneshot_slice.py` and `test_prerequisite_review.py`) to `local` final verification.
- C9 (interpretation; S5, S6, S7, S8): The repeated `Supplied runtime evidence = []` refusals in Rounds 2, 6, and 8 occurred because post-report commits (`resolve_merge` at `2a358c9` and `6ac9930`, and `repair_final` at `5bb9611`) advanced `HEAD` past `report_at['head']` without re-emitting a `done-report`, while `round` checks never run API tests.
- C10 (interpretation; S7, S8, S9): Commit `5bb9611` was triggered when `finalized()` after Round 7 ran `tool/test_prerequisite_review.py::test_every_server_push_of_commits_goes_through_the_evidence_check` and `repair_final()` extracted `specs.delete_remote_branch` without refreshing `done-report`.
- C11 (interpretation; S10, S11): In `tool/test_oneshot_slice.py:1247-1293`, `test_slice_http_api_routes_and_isolation` never creates or pushes `refs/heads/oneshot-initial`, so `_drop_branch()` (`tool/main/oneshot_build.py:1582-1584`) exits early and `GET /api/oneshot/spec/budget` never actually exercises `specs.delete_remote_branch` until the test gives S1 a real linked branch pushed to `origin`.

## Core theory

In commit-bound verification and provenance systems (GitHub required status checks, merge queues, SLSA provenance, and in-toto/VSA verification summaries), verification evidence is bound to an exact subject revision (commit SHA and base/integration state) and is invalidated whenever a new commit or base update changes the subject. Delegated verifiers (such as a read-only reviewer) cannot trust stale attestations from earlier commits or unverified self-reports when the subject has moved; conversely, any pipeline step that mutates the subject revision (conflict resolution, final-gate repair, cleanup commit) must re-run and re-attach verification evidence after the last mutation, or the downstream verifier is forced to reject the revision as unverified.

## Applicability

Applies directly to `tool/main/review_contract.py:447-460`, `tool/main/specs.py:1456-1467, 1814-1824`, `tool/main/loop.py:361-388, 854-903, 1202-1212, 1407-1421, 2047-2114`, and `verification.toml:5-6`. Here `review_contract.render()` enforces strict commit-SHA provenance (`report_at['head'] == contract['head']`) on `Supplied runtime evidence`, which is right in principle, while `oneshot-slice-dag-and-auto-merge` has `review.evidence: ['api', 'offline']` with `registered_runtime=False` and a `round` gate that skips `pytest`. Every post-report commit (`2a358c9`, `6ac9930`, `5bb9611`) silently invalidated `report_at['head']` and left the next review round with `[]`. Separately, `tool/test_oneshot_slice.py:1247-1293` must actually reach `tool/main/oneshot_build.py:1578-1604` (`_drop_branch` -> `_remote_deleted` -> `specs.delete_remote_branch`) during `GET /api/oneshot/spec/budget` so the API evidence on the final commit genuinely verifies the `5bb9611` cleanup path.

## Hypothesis

F9 recurs in Rounds 2, 6, and 8 because of an asymmetric evidence-binding lifecycle between the review consumer and post-report commit producers, compounded by a local coverage gap in `test_slice_http_api_routes_and_isolation`. First, because `wiki-agent` is a local task with no registered `verification.json` catalog (`registered_runtime=False`) and `verification.toml`'s `round` command runs only `ruff` and `debt.py` (never `pytest`), `spec['report']` gated by `spec['report_at']['head'] == contract['head']` in `tool/main/review_contract.py:447-460` is the sole mechanism supplying `evidence:api` to the read-only reviewer. Yet `spec['report_at']` is only written when a turn emits a `done-report` (`tool/main/specs.py:1814-1824`), while every loop path that commits after a report — `resolve_merge()` (`tool/main/loop.py:854-903`), `repair()` via `shipped()`/`repair_final()` (`tool/main/loop.py:1202-1212, 1270, 1407-1421`), post-approval `rereview()` (`tool/main/specs.py:1828-1833`), and follow-up `sweep.held()` commits (`tool/main/sweep.py:68-99`) — advances `HEAD` without requesting or validating a current-head `done-report` (and `corrected()` at `tool/main/loop.py:2059-2070` never checks `report_at['head'] == HEAD`). Second, in `tool/test_oneshot_slice.py:1247-1293`, `test_slice_http_api_routes_and_isolation` renames `repo` to `main` (line 1250) and leaves S1's worktree as `repo` without creating or pushing `refs/heads/oneshot-initial`, so `_drop_branch()` (`tool/main/oneshot_build.py:1582-1584`) exits early and `GET /api/oneshot/spec/budget` never actually exercises `specs.delete_remote_branch` (`5bb9611`). Therefore, an in-scope fix for this PR must: (1) make `test_slice_http_api_routes_and_isolation` exercise S1 on a real linked branch pushed to `origin` (or assert real remote-branch deletion through `GET /api/oneshot/spec/budget` reconciliation) so `5bb9611`'s `specs.delete_remote_branch` / `_remote_deleted` path is covered at the HTTP boundary; (2) complete all commits first (including `## Result` in the research page, any `test-cleanup`, and pre-checks of `ruff`, `debt.py`, `test_prerequisite_review.py`, `test_loop.py::test_pruned*`, and `test_oneshot*.py` so `finalized()` does not fail and trigger another `repair_final()` commit); and (3) run the isolated HTTP API test on that exact final clean HEAD and emit `done-report` + `test-cleanup` + `disposition` in the same final turn so `report_at['head']` equals the reviewed HEAD.

## Counterevidence

- In Round 1 (4d8e904) and Round 2 (fd5af52), F9 was NOT caused solely by stale `report_at`: Round 1 genuinely lacked any FastAPI `TestClient` tests, and fd5af52 genuinely substituted AppContainer stand-ins for real Git commands.
- `tool/test_oneshot_slice.py:400-412` (`test_slices_merge_in_order_and_the_walking_skeleton_unlocks_the_screen_lane`) already runs real Git remote-branch deletion (`specs.delete_remote_branch`) on S2 against a bare origin, and `tool/test_loop.py:3159-3161` tests `loop.pruned`; so the `5bb9611` code itself is covered by direct Python tests even though `test_slice_http_api_routes_and_isolation` skips `_remote_deleted`.
- Modifying `tool/main/loop.py` to enforce `done-report` on `resolve_merge()`, `repair_final()`, and `corrected()` would prevent future tasks from hitting this loop-level trap, but changing general Review Loop orchestration in `tool/main/loop.py` is outside the `oneshot-slice-dag-and-auto-merge` spec goal (and touches `loop.py`, which carries the PR #75 non-regression boundary).

## Alternatives

- Edit `tool/main/loop.py` (`resolve_merge`, `repair`, `corrected`, `rereview`) inside this PR to require and validate a current-head `done-report` whenever `review.evidence` includes `api`/`browser`/`desktop`. Not chosen first because it expands `oneshot-slice-dag-and-auto-merge` beyond its declared goal into general Review Loop orchestration (`tool/main/loop.py`) and risks widening review scope; it should be tracked as a separate `review-routing` / Review Loop follow-up task.
- Simply rerun `pytest tool/test_oneshot_slice.py::test_slice_http_api_routes_and_isolation` on `5bb9611` and answer `not-reproduced` with a `done-report`. Not chosen first because: (a) recovery requires editing and committing `## Result` in the research page (`recovery.py:497-508`), which itself creates a new commit after `5bb9611` (`unfixed` at `loop.py:2038`), so evidence MUST be recorded on the post-commit HEAD; (b) `test_slice_http_api_routes_and_isolation` currently exits `_drop_branch` early without hitting `specs.delete_remote_branch` (`oneshot_build.py:1582-1584`); and (c) without pre-checking the full gate's likely failure points, `finalized()` could trigger yet another `repair_final()` commit after Round 9.
- Add a root `verification.json` catalog and local verification setup for `wiki-agent`. Not chosen first because `review_contract.select()` only enables `registered_runtime` when `verification.cloud(spec)` is true (`review_contract.py:239-241, 275`), and adding a repository-wide verification manifest is wholly out of scope for `oneshot-slice-dag-and-auto-merge`.

## Experiment

In the fix turn for `oneshot-slice-dag-and-auto-merge`: (1) update `test_slice_http_api_routes_and_isolation` (`tool/test_oneshot_slice.py:1247-1293`) so S1 runs on a real linked worktree branch (`oneshot-initial`) pushed to the bare `origin`, and assert after `GET /api/oneshot/spec/budget` that the remote branch was deleted on `origin` via `specs.delete_remote_branch` (while preserving all existing R1, `/resume`, `@in_lane` measure, `/conflict`, `/api/prs`, and `/api/loops` assertions); (2) write `## Result` into the research page, audit tests (`test-cleanup`), and verify `python -m ruff check tool laya`, `python tool/debt.py check`, `pytest tool/test_prerequisite_review.py::test_every_server_push_of_commits_goes_through_the_evidence_check`, `pytest tool/test_loop.py -k pruned`, and `pytest tool/test_oneshot_slice.py` all pass so `finalized()` will not fail and spawn a post-review `repair_final()` commit; (3) commit all changes cleanly and verify `git status` is clean; (4) ONLY AFTER that final commit, run `python -m pytest -v tool/test_oneshot_slice.py::test_slice_http_api_routes_and_isolation` (and affected `5bb9611` tests) against that exact `HEAD` and merge base (`git merge-base origin/main HEAD`), then emit a complete `done-report` (containing the exact final `HEAD` SHA, merge base SHA, command, Python/pytest environment, and expected/observed HTTP route assertions), `test-cleanup`, and `disposition` in the same final turn. Confirmation: in Round 9, `review_contract.render()` displays the non-empty current-head `done-report` matching `contract['head']`, `GET /api/oneshot/spec/budget` proves `specs.delete_remote_branch` over real Git + HTTP `TestClient`, and `finalized()` passes without spawning a new commit.

## Result

On `5bb9611` (base `13bdde24`), `test_slice_http_api_routes_and_isolation` passed
but a wrapper around the real `specs.delete_remote_branch` counted zero calls.
With the revised test on `28467db` (test blob `5701b566`), the same probe counted
one call for S1. The bare origin held the approved S1 head before
`GET /api/oneshot/spec/budget`. After HTTP 200 the S1 ref was gone, main still
pointed at that head, the screen was at split and S2 was active. Returning
success without deleting the ref made the new absence assertion fail.

The pre-commit run passed 57 cases including the slice file,
`test_the_remote_branch_goes_only_while_it_stands_on_the_merged_commit`,
`test_every_server_push_of_commits_goes_through_the_evidence_check` and the
report handoff tests. The next live review and final verification remain open.

## Unresolved limits

Two external factors remain outside this PR's direct control: (1) if `origin/main` advances with a conflicting change before Round 9 finishes and `loop.resolve_merge()` runs again, `resolve_merge()` in `tool/main/loop.py` still does not ask for a `done-report` unless fixed in a separate Review Loop task (the worker would need to include a current-head `done-report` proactively if another merge-conflict or final-gate repair turn is dispatched); (2) an unexpected unrelated failure in the full `local` gate (such as `laya` or `web/tests/task_browser.py`) during `finalized()` could still trigger `repair_final()`, which likewise omits `done-report` from its prompt.
