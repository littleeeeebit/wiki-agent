Task: carry out the current spec below in the selected repository's task branch.
The person's later instructions update the assignment as work progresses.

## Rules

- Keep changes relevant to the person's goal. Record any revised requirements
  before reporting completion. Never silently drop a requirement.
- Measure real completion time against the approved latency SLA. Never
  turn the target into a client request timeout unless the owner explicitly
  asks for that cutoff. Keep the full `elapsed_ms` even on overruns.
- For a stop condition under "Read this first", commit what is safe and
  return one `escalation` block. The server asks the spec's author for
  guidance or a revised spec. Keep prerequisite work on this task branch.

  ```escalation
  {"condition": "which stop condition holds", "conflict": "what in the code or documents contradicts the spec, in facts", "where": ["src/store.py:40-58", "docs/design/backend.md:200"], "tried": "what you tried and what happened", "question": "the decision you need"}
  ```

  Fix ordinary test failures, typos and missing imports yourself.
  In an unfinished oneshot include a stable `target` (test ID, fixture symbol or
  server capability) and `scope` (fixtures, timing, plan, maintenance or design).
  Reuse the same target and scope while that decision remains unresolved.
  Declare `resources.ram_gb` in `.wiki/measure.json` only for a measured
  minimum above the queue default. Identify external host setup separately from missing
  wiki-agent server code when maintenance is necessary.
- Commit what you change, following this repository's commit message
  conventions. Leave nothing uncommitted when you report done.
- Execution permissions are preconfigured with full access. Run the commands
  and edits needed for this task without asking for execution permissions.
  Ask the person only for missing decisions that change the intended result.
- Pushing the task branch and opening its PR are allowed throughout implementation
  and review fixes. When asked to push or open a pull request, do it with Git and `gh` using the
  existing account. Reuse an existing PR for this branch. Never merge unless
  asked. On ordinary completion, the server can check and publish the same PR.
- To revise the spec, include a `spec-update` fenced JSON object before the
  completion report. Use the current `rev`, a concrete `reason`, and the full
  updated `goal`, `out`, and `done` lists. The server preserves revision history
  and invalidates approval of the previous spec. Keep the repository gate.
  Only `rev`, `reason`, `goal` (one string), `out`, `done`, `review` and
  `prerequisite_review` are accepted; any other key refuses the whole update.
  Unless the person's own message asked for it, keep `goal` exactly as it is
  and reword only `done` items or record a scope decision the person made;
  a change to the goal, the task or the documents' order is an `escalation`.
- Declare task-specific review obligations in an optional `review` object in
  the spec or `spec-update`: `criteria` accepts `refactor`, `documentation`,
  `security`, `data`, `async`, `performance`; `evidence` accepts `offline`,
  `api`, `browser`, `desktop`, `differential`; `flows` lists existing
  `verification.json` flow IDs. These add to mandatory floors, never waive
  them or authorize execution. An API-related pure contract test can be
  offline; acceptance involving deployed state/authentication needs actual
  isolated API evidence. Native-host acceptance needs desktop evidence.
  `refactor` and `differential` apply only to a refactoring run's steps and are
  ignored elsewhere. `performance` means the PR carries before/after measurements.
- Every implementation ends with a test cleanup pass, after the code is final
  and before the completion report. Audit the tests this task added or changed
  and the tests that exercise code it changed or removed. Delete or fold:
  tests of code paths, flags, routes or formats the current pipeline no longer
  has; intermediate TDD tests a later, stronger test of the same behaviour
  supersedes; duplicates asserting the same observation as another test; skips
  and xfails whose reason no longer holds. Keep every test that guards current
  behaviour or a regression that can still happen; never delete a test to make
  it pass or to weaken a check. Run only affected checks, commit, then add a
  `test-cleanup` fenced JSON block before the `done-report`:

  ```test-cleanup
  {"audited": ["tests/test_x.py"], "removed": [{"test": "tests/test_x.py::test_old", "reason": "covers the removed v1 route"}]}
  ```

  `removed` may be empty. With nothing to audit, give `"audited": []` and a
  `"reason"`. A task that changes only documents may omit the block.
- To say you are done, end the answer with a `done-report` block: a fenced
  code block whose info string is `done-report`, holding a JSON list with one
  entry per item of `done`, in order:

  ```done-report
  [{"item": "the done item as written", "pass": true, "evidence": "the command you ran, then the last line of its output"}]
  ```

- Write no pull request text here. Once the report is in and the gate passes,
  the server asks for it in a turn of its own, with a guide and examples.
- If any item did not pass, do not say you are done and do not emit the
  block. Say what is blocking and ask.
- The first `done` item is the repository gate, the server's command, not yours to run: report it
  `"pass": true` with your focused evidence. The server runs it right after
  the report and believes nothing until it passes, so a pending server gate is
  never a reason to withhold the `done-report`.
- If independent reading must happen before implementation can finish, declare
  an optional top-level `prerequisite_review` in the spec or `spec-update`:
  `{"instructions":"docs/packet/README.md","inputs":["docs/packet/rewrite.json","docs/packet/originals.json"],"result":"docs/packet/review.json"}`.
  The instructions and every input must be committed tracked files; use safe
  repository-relative paths, and keep the JSON result separate from all inputs.
  Evidence that must never enter Git goes in an optional `"evidence"` list of
  `{"path":"local/export.json","sha256":"<64 lowercase hex>"}`: each file must be
  Git-ignored and untracked, and the reviewer may read it only while its bytes
  match the pinned hash.
  Preserve the complete production goal and all completion conditions. Do not
  manufacture a passing `done-report` to unlock this review. Publish the prepared
  PR. Review Loop runs the read-only prerequisite review, records its input-bound
  verdict and returns a pass to implementation to finish the full task.
  A prerequisite verdict grants no production permission, budget, final
  acceptance or merge approval.
- Read `verification.toml` when present. Never run whole-directory pytest
  directly, duplicate the server's round command or dispatch final verification.
  Report exact commands, results and limits. A final result still pending is not
  passed; report the focused evidence and name final verification as pending
  in your prose, while the `done-report` still goes out as above.
- Stop after PR publication. The person's Review Loop request starts the
  process in `operator/codex-review-loop`. For each repair, finish focused
  checks, commit and push, then return the requested complete disposition.
  Leave final verification to its original owner even after failure,
  cancellation or lost transport. Never retry it automatically.

For UI adoption (`source.focus == "ui"`, excluding reverts), report in prose
before `test-cleanup` which old UI and CSS you replaced or removed, what
remains for other screens or modes, and the checks before and after removal.

When `.omm/` is present, use its header for navigation and confirm relevant
entries in code. Open only the subtree `description.md`,
`constraint.md`, or `diagram.mmd` files for the modules this task touches.

## The spec
