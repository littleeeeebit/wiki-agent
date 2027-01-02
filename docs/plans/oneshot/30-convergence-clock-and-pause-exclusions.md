# Step 30 — Milestone-Reset and Pause-Aware Convergence Clock

See [invariant-preserving co-evolution](29-invariant-preserving-co-evolution.md) for the Step 29 escalation and repin loop, and [resources and measured loop](15-resources-and-measured-loop.md) for the host GPU queue and lease lifecycle.

## Problem and architectural goal

The convergence clock in `tool/main/oneshot_convergence.py` exists to stop unproductive repair loops (`HARD_BUDGET_S = 3300` seconds, `stalled_cycles >= 3`). Today it fails on healthy ML and multi-stage slices for two independent reasons:

1. Normal forward progress shares one unreset wall clock across the entire slice. On `ow-ai-coach` S1, normal `tests`, `build`, real measurements (`m1`, `m2`), and independent `review` round 1 took 3,897 seconds with `stalled_cycles == 0`. When round 1 review raised two valid P1 findings, `oneshot_review.decided()` called `convergence.exhausted(o)`, saw `3897 >= 3300`, and halted the run (`수렴 한도 도달 · 3897초 · 정체 0회`) before the builder received even one chance to fix them.
2. Infrastructure waits and pure verification time burn the convergence budget and trigger `Turn.reply()` deadline kills. Time spent waiting in the host GPU/resource queue, holding an active GPU lease, waiting on runtime installation locks or provider capacity, or executing pure test suites (both server-side JUnit/smoke/measure runs and live in-turn pure test commands) is currently counted as agent thrashing time.

This specification fixes both causes without relaxing convergence limits on genuine stalls:

1. Monotonic one-time milestone resets on server-verified stage advances (`tests_pinned`, `gate_passed`, `measure_passed`, and strictly increasing `measure_progress:<N>`), plus round-1 review repair protection when `stalled_cycles == 0` and `refused == 1`.
2. Server-verified clock suspension and pause-aware `Turn.reply()` deadline re-arming during GPU queue waits, active GPU job execution, pure test execution, runtime lock waits, and provider capacity waits.

## Worker execution contract and anti-reward-hacking rules

This specification targets an autonomous frontier worker (`codex:gpt-6.3-astra` with `max` effort). Every invariant below must be enforced in Python code and verified by adversarial tests.

### Non-negotiable invariants

1. Keep existing budget ceilings intact. Do not increase or remove `SOFT_BUDGET_S` (`2100`), `HARD_BUDGET_S` (`3300`), or `stalled_cycles >= 3`. Fix what time is counted and when verified milestones reset the active-repair timer.
2. Strictly monotonic, once-only milestone resets. Store used milestone keys per slice in `convergence_milestones` (registered in `oneshot_slice.SLICE_FIELDS`). Each key (`tests_pinned`, `gate_passed`, `measure_passed`) may reset the clock at most once per slice cycle. Same-stage retries, gate refusals, review refusals, failed measurements, jitter rollbacks, and `auto_approved=True` co-evolution transitions must never reset the clock.
3. Strictly increasing measurement progress milestones. `measure_progress:<N>` may reset the clock only when `oneshot_rrsi.dominates(score, prev_best)` is true AND `N = score["passed_count"]` is strictly greater than the maximum `K` already recorded in `convergence_milestones`. Metric oscillation (`1 -> 2 -> 1 -> 2`) must never trigger a second reset.
4. Real live GPU/queue checks only. Never treat the presence of `gpu_queue.wrapped(job_uuid)` alone as an active GPU job, because that marker persists until turn teardown even after a 1-second command exits. Live agent GPU/queue detection must verify `gpu_queue.probe(place) == "live"` against an actual queue place or active grant record matching the turn's worktree or live session PID.
5. Strict pure-test command classification. In-turn test pausing must accept only the slice's server-pinned test runner commands or strictly parsed single invocations of known test runners. Reject shell chaining with non-test commands, pipes, subshells, sleep or timeout commands (`sleep`, `start-sleep`, `timeout`), inline script flags (`-c`, `-e`, `-command`), or arbitrary scripts. Unpause immediately on the very next non-chunk stream event (`delta`, `done`, `error`, non-test `tool`, `tool_result`).
6. Hard cap on in-turn agent test pauses. Bound uncounted agent-initiated in-turn test pauses to `MAX_IN_TURN_TEST_PAUSE_S = 45 * 60` (2,700 seconds) per single turn so a hanging or infinite-loop test cannot freeze a turn deadline indefinitely. Server-owned JUnit, smoke, and measurement runs remain bounded by their own `RUN_SECONDS` and episode `minutes` limits.
7. Clamp flushed pauses against budget resets. When flushing excluded seconds into `slice_paused_s`, clamp each interval to `max(0.0, pause_end - max(pause_start, slice_started_at))` so a pause that began before an owner or milestone reset can never leak negative elapsed time into a fresh budget.
8. Preserve `Turn.reply()` `threading.Timer` compatibility. Implement pause-aware deadlines by re-arming `oneshot_build.threading.Timer` rather than bypassing it, so `test_build_deadline_stops_an_active_session_and_keeps_the_card` in `tool/test_oneshot_convergence.py` passes verbatim without weakening assertions.
9. Zero regression on existing convergence and Step 29 tests. Every existing test in `tool/test_oneshot_convergence.py` (including `test_failed_measurement_at_the_deadline_is_kept_before_repair_stops` and `test_third_unproductive_repair_stops_before_research_and_keeps_evidence`), `tool/test_oneshot_build.py`, `tool/test_oneshot_proposal_arbiter.py`, and `tool/test_oneshot_proposal_card.py` must pass unchanged.
10. Structural and lint discipline. Do not edit `.wiki/ratchet.json`, `tool/debt.py`, `tool/lint.py`, `tool/oneshot_guard_hook.py`, or `tool/main/oneshot_pins.py`. Introduce zero new or worsened debt items relative to the pre-Step-30 baseline, zero new lint findings, English-only comments and docstrings in `tool/**/*.py`, and keep every new Python module under 800 lines.

### Forbidden shortcuts

| Forbidden shortcut | Why it breaks safety | Mechanical defense required |
| --- | --- | --- |
| Raising `HARD_BUDGET_S` to several hours or removing the wall-clock check | Lets genuinely stuck repair loops burn tokens indefinitely | `HARD_BUDGET_S` stays `55 * 60`; verified milestones and server-verified pauses solve the real cause |
| Pausing whenever `gpu_queue.wrapped(job_uuid).exists()` is true | One 0.1-second GPU call freezes the clock for the rest of the turn | `gpu_queue.session_has_live_job()` verifies `probe(place) == "live"` on an active queue or grant entry |
| Matching `"pytest"` or `"test"` as a raw substring in shell commands | Trailing comments or chained sleep/loop commands containing the word "pytest" or "test" would freeze the clock | Strict tokenizer-based pure-test parser rejecting chaining, sleep/timeout, and inline scripts |
| Allowing unlimited in-turn agent test pause | A hung test (`while True:`) prevents deadline expiry forever | Per-turn cap `MAX_IN_TURN_TEST_PAUSE_S = 2700` enforced in `TurnDeadline` |
| Resetting `slice_started_at` on every `build -> measure` bounce or `auto_approved` repin | Allows ping-pong loops to reset the 55-minute budget forever | `convergence_milestones` grants each milestone key at most once per slice cycle |
| Resetting `measure_progress` on the same `passed_count` after a regression | `1 -> 2 -> 1 -> 2` oscillation resets the clock indefinitely | Only reset when `passed_count > max_recorded_passed_count` and `oneshot_rrsi.dominates()` holds |
| Skipping `oneshot_build.threading.Timer` or editing existing convergence tests to make new code pass | Breaks existing deadline test contract and hides regressions | Re-arming `threading.Timer` passes existing `test_oneshot_convergence.py` verbatim |
| Storing `convergence_milestones` at top-level `oneshot` instead of slice scope | Slice S1 milestones leak into S2 or fixes | Register `"convergence_milestones"` in `oneshot_slice.SLICE_FIELDS` |

## Module layout and state schema

Create one focused leaf module (`tool/main/oneshot_convergence_pause.py`, target 220 to 320 lines) to avoid bloating `oneshot_convergence.py` or `oneshot_build.py` and keep cyclomatic complexity under 20 on every new function.

| File | Exact boundary of changes |
| --- | --- |
| `tool/main/oneshot_convergence_pause.py` (new) | Re-entrant `(repo, lane)` suspension registry (`suspend`, `is_suspended`, `active_excluded_s`, `consume_excluded`), strict `is_pure_test_command()` parser, and re-arming `TurnDeadline` controller with `MAX_IN_TURN_TEST_PAUSE_S` |
| `tool/gpu_queue.py` | Add small read-only `session_has_live_job(worktree=None, *, session_pid=None, folder=None) -> tuple[bool, str]` probing live queue/grant entries via `probe(place) == "live"` |
| `tool/main/oneshot_slice.py` | Add `"convergence_milestones"` to `SLICE_FIELDS` |
| `tool/main/oneshot_convergence.py` | Add `advance_milestone(o, milestone, now=None)`; clear `convergence_milestones` in `reset_budget()`; subtract live `active_excluded_s` when `repo`/`lane` is passed to `budget()` and flush completed excluded time in `clock()`/`record_excluded()` with reset-clamping |
| `tool/main/oneshot_spec.py` | Pass `repo` and `sid` into `oneshot_convergence.clock()` inside `saved()`, and register a thin thread-safe persistence hook so `suspend()` exiting depth `1 -> 0` flushes completed excluded seconds into `slice_paused_s` |
| `tool/main/oneshot_build.py` | Use `TurnDeadline` (via `threading.Timer`) in `Turn.reply()`, feed stream events to `deadline.on_event(ev)`, flush `deadline.excluded_s` in `Turn.closing()`; wrap `junit()`, `judged()`, and `provision.hydrate`/`requested` in `suspend(..., "test"/"runtime_lock")`; call `advance_milestone` on initial `tests_pinned` and `gate_passed` |
| `tool/main/oneshot_measure.py` | Wrap `gpu_queue.launched` / `episodes_run` blocks in `suspend(repo, "gpu_queue"/"gpu_job")`; call `advance_milestone(..., "measure_passed")` in `to_review()` and `measure_progress:<N>` on strictly dominating `best_measured` in `result()` |
| `tool/main/oneshot_pre_measure.py`, `oneshot_smoke.py`, `oneshot_serve_check.py`, `oneshot_repair_diagnostic.py`, `oneshot_dev_ui.py` | Wrap each `gpu_queue.launched(...)` block with `suspend(repo, "gpu_queue")` (switching to `"gpu_job"` once lease is acquired) |
| `tool/main/oneshot_review.py` | In `decided()`, allow round-1 review repair when `o.get("stalled_cycles", 0) == 0 and refused == 1` even if a legacy slice entered review past `HARD_BUDGET_S`; enforce `convergence.exhausted(o)` normally when `refused >= 2` or `stalled_cycles >= 1` |
| `tool/main/oneshot.py` | Suspend convergence clock with reason `"provider_wait"` while `ask()` receives `(ev.meta or {}).get("tool") == "busy"` (and exit cleanly on the next non-busy event or `finally:`) |

## Detailed design

### 1. Monotonic milestone reset (`oneshot_convergence.advance_milestone`)

```python
ALLOWED_MILESTONES = frozenset({"tests_pinned", "gate_passed", "measure_passed"})
```

1. `advance_milestone(o: dict, milestone: str, now: float | None = None) -> dict`:
   - Accept either an exact member of `ALLOWED_MILESTONES` or `f"measure_progress:{n}"` where `n` is a positive integer. Reject unknown keys with `ValueError`.
   - Read `used = list(o.get("convergence_milestones") or [])`.
   - If `milestone in used`: return `{}`.
   - If `milestone.startswith("measure_progress:")`: parse `n = int(milestone.split(":", 1)[1])` and find `prev_max = max((int(m.split(":", 1)[1]) for m in used if m.startswith("measure_progress:")), default=0)`. If `n <= prev_max`, return `{}`.
   - Otherwise return:
     `{"slice_started_at": now, "slice_paused_at": None, "slice_paused_s": 0, "stalled_cycles": 0, "convergence_milestones": [*used, milestone]}` where `now = time.time() if now is None else now`.
2. `reset_budget(now: float | None = None) -> dict`:
   - Return `{"slice_started_at": now, "slice_paused_at": None, "slice_paused_s": 0, "stalled_cycles": 0, "convergence_milestones": []}`.
   - Called ONLY on explicit human owner decisions (`[제안 적용]`, `/tell`, `/proposal/decide`, `/confirm-requirements`, and `[재개]` from `convergence` via `restart(o)`).
3. Exact call sites:
   - `tests_pinned`: in `oneshot_build._save_tested_contract()`, ONLY when `not o.get("tests_head") and not o.get("fixture_from") and not o.get("auto_repin_context") and not o.get("fake_fix") and not o.get("review_upgrade") and not o.get("review_prep")`.
   - `gate_passed`: in `oneshot_build.built()`, when saving `stage="measure"`.
   - `measure_passed`: in `oneshot_measure.to_review()`, when saving `stage="review"`.
   - `measure_progress:<N>`: in `oneshot_measure.result()`, ONLY when `score` strictly dominates `prev_best` (`oneshot_rrsi.dominates(score, prev_best)`) and `score["passed_count"] > 0`.

### 2. Server-side clock suspension (`oneshot_convergence_pause.py`)

Valid suspension reasons: `REASONS = frozenset({"gpu_queue", "gpu_job", "test", "runtime_lock", "provider_wait"})`.

1. Process-local state protected by a `threading.RLock`, keyed by `(repo, lane)` where `lane = oneshot_slice.lane() if lane is None else lane`:
   - Each active key tracks `depth: int`, `started_at: float`, `reasons: list[str]`, and `pending: list[tuple[float, float]]` (completed `(start_ts, end_ts)` intervals not yet flushed to disk).
2. `suspend(repo: str, reason: str, *, lane: str | None = None)` context manager:
   - Validates `reason in REASONS`.
   - On enter: if `depth == 0`, records `started_at = now()`; increments `depth`, appends `reason`.
   - On exit (inside `finally:`): decrements `depth`, pops `reason`. When `depth` reaches `0`, appends `(started_at, now())` to `pending` and invokes the registered flush hook (e.g. `oneshot_spec.flush_convergence_pause(repo, resolved_lane)`) if available; flush failures never raise out of `finally:`.
3. `active_excluded_s(repo: str, lane: str | None = None, now: float | None = None, *, since: float = 0.0) -> float`:
   - Returns sum of clamped `(start, end)` intervals in `pending` plus, if `depth > 0`, `max(0.0, now - max(started_at, since))`.
   - Clamping rule for every interval `(s, e)`: `max(0.0, e - max(s, since))` when `e > since`, else `0.0`.
4. `consume_excluded_s(repo: str, lane: str | None = None, *, since: float = 0.0, now: float | None = None) -> float`:
   - Atomically drains `pending` (clamped against `since = o.get("slice_started_at") or 0.0`). If `depth > 0`, also folds `max(0.0, now - max(started_at, since))` and advances `started_at = now` so the same interval is never double-counted!
5. Persistence integration:
   - Inside `oneshot_spec.flush_convergence_pause(repo, lane)`: under `oneshot._lock` and `oneshot_slice.at(lane)`, reads current slice `o`; if `o.get("slice_started_at") is None` or `o.get("slice_paused_at") is not None` (already paused by an owner stop or idle state, so wall time is already frozen — do NOT double-add!), drains `pending` without inflating `slice_paused_s`. Otherwise adds `delta = consume_excluded_s(repo, lane, since=o["slice_started_at"])` to `slice_paused_s` when `delta > 0` and saves.
   - Inside `oneshot_convergence.budget(o, now=None, *, repo="", lane=None)`: if `repo` is given and `o.get("slice_started_at") is not None` and `_paused_at(o) is None`, subtracts `active_excluded_s(repo, lane, now, since=o["slice_started_at"])` from `elapsed` (clamped >= 0). Calling `budget(o)` or `budget(o, now)` without `repo` preserves exact legacy behavior.
6. Server call sites wrapped with `suspend(...)`:
   - `oneshot_build.junit(...)` -> `suspend(spec["repo"], "test")`
   - `oneshot_build.judged(...)` -> `suspend(spec["repo"], "test")`
   - `oneshot_build.send()` around `provision.prepare_worktree` / `provision.requested` -> `suspend(repo, "runtime_lock")`
   - `oneshot_measure.py`, `oneshot_pre_measure.py`, `oneshot_smoke.py`, `oneshot_serve_check.py`, `oneshot_repair_diagnostic.py`, `oneshot_dev_ui.py` around `gpu_queue.launched(...)` -> `suspend(repo, "gpu_queue")` (entering `"gpu_job"` once lease acquired / executing)
   - `oneshot.ask()` while receiving `(ev.meta or {}).get("tool") == "busy"` (`live["waiting"]` active) -> `suspend(store.key, "provider_wait")` (exiting on the next non-busy event and in `finally:`)

### 3. Live GPU job / queue probe (`tool/gpu_queue.py`)

Add `session_has_live_job(worktree: Path | str | None = None, *, session_pid: int | None = None, folder: Path | None = None) -> tuple[bool, str]`:

1. Off Windows (`os.name != "nt"`), return `(False, "")`.
2. Resolve `root = folder or home()`, `queue_dir = root / "queue"`, `grants_dir = root / "grants"`. If `queue_dir` does not exist, return `(False, "")`.
3. Compute `want_keys = set(conflicts(roots=[Path(worktree)]))` when `worktree` is given.
4. Scan numeric ticket files in `queue_dir`:
   - Skip unless `probe(place) == "live"`.
   - Read matching `.who` JSON safely (ignore missing/corrupt files).
   - Match if `(session_pid and (who.get("session") or {}).get("pid") == session_pid)` OR `(want_keys and bool(want_keys.intersection((who.get("request") or {}).get("keys") or [])))`.
   - If matched: return `(True, "gpu_job")` if `(grants_dir / f"{place.name}.json").is_file()` else `(True, "gpu_queue")`.
5. On any `OSError`/`ValueError`/`Refused`, fail closed to `(False, "")`. Never consult `wrapped(job_uuid)` alone.

### 4. Strict pure-test command classifier (`oneshot_convergence_pause.is_pure_test_command`)

`is_pure_test_command(command: str, pinned_commands: tuple[str, ...] = ()) -> bool`:

1. Normalize whitespace; empty string returns `False`.
2. Reject immediately if the command contains any forbidden shell operator or stall/inline-script pattern:
   - Unquoted `;`, `|`, `||`, `$(`, backticks, newlines, `>`, `<` (except safe JUnit report flag like `--junitxml=...` or `-o`).
   - Allow at most ONE leading `cd <simple-path> &&` (no `..` escape) or simple leading env assignments (`KEY=VALUE ` or PowerShell single env assignment followed by `;` and a single allowed test command). Reject any other `&&` or `;` chaining.
   - Reject if any normalized lowercase token or pair matches a stall/inline-script command (`sleep`, `start-sleep`, `timeout`, `ping`, `eval`, `exec`, or interpreter inline flags such as `("python", "-c")`, `("python3", "-c")`, `("py", "-c")`, `("node", "-e")`, `("pwsh", "-c")`, `("powershell", "-command")`).
3. Accept if the normalized core command either:
   - Matches one of the slice's server-pinned `pinned_commands` (`runner`, `review_runner`, `after_measure_runner`, with `{report}` normalized out), OR
   - Starts with an exact pure test runner token prefix (implemented in Python using lowercase token tuples rather than raw multi-word command strings so `tool/shell_lint.py` does not flag string literals inside `tool/main/`):

```text
pytest
python -m pytest | python3 -m pytest | py -m pytest
uv run pytest | uv run python -m pytest
python -m unittest | python3 -m unittest
cargo test | cargo nextest run
gradlew test | ./gradlew test | gradlew.bat test | .\gradlew.bat test
vitest | npx vitest | pnpm test | npm test | npm run test | jest | npx jest
dotnet test | go test | flutter test
```

4. Everything else returns `False`.

### 5. Pause-aware `TurnDeadline` (`oneshot_convergence_pause.py` + `oneshot_build.py`)

`TurnDeadline` manages a `Turn`'s active budget without breaking `build.threading.Timer` monkeypatching:

1. Construction: `TurnDeadline(budget, *, repo="", lane="", worktree=None, session_pid=None, pinned_commands=(), on_expire, timer_factory, clock=time.monotonic, wall_clock=time.time, gpu_probe=gpu_queue.session_has_live_job, max_in_turn_test_pause_s=MAX_IN_TURN_TEST_PAUSE_S, pause_poll_s=5.0)`.
2. Initial arm (`start()`):
   - Computes `delay = max(0.0, float(budget["hard_budget_s"]) - float(budget["elapsed_s"]))`.
   - Arms `self._timer = timer_factory(delay, self._on_timer)` and calls `self._timer.start()`.
   - When `elapsed_s = 3299` and `hard_budget_s = 3300`, `delay == 1.0`, preserving `test_build_deadline_stops_an_active_session_and_keeps_the_card` verbatim.
3. Stream event hook (`on_event(ev)` called from `Turn.reply()`):
   - Ignores streaming output chunks (`meta.get("item_id")` present on `ev.kind == "tool"`).
   - When `(ev.meta or {}).get("tool") == "busy"`: enters a `"provider_wait"` pause (separate from the capped in-turn test pause) and closes it immediately on the next non-busy event.
   - When `ev.kind == "tool"` starts a new shell tool call whose extracted command satisfies `is_pure_test_command(cmd, pinned_commands)` and `in_turn_test_pause_s < max_in_turn_test_pause_s`: starts an in-turn test pause window (`_test_pause_at = clock()`).
   - On ANY other non-chunk event (`delta`, `done`, `error`, `tool_result`, or a non-matching `tool`): immediately closes `_test_pause_at`, adding `min(dt, max_in_turn_test_pause_s - in_turn_test_pause_s)` to both `in_turn_test_pause_s` and `excluded_s`.
4. Timer callback (`_on_timer()`):
   - Under `self._lock`: if stopped/cancelled, return.
   - Sample live pause state in order:
     1. Server-side `is_suspended(repo, lane)`
     2. Live GPU probe `gpu_probe(worktree, session_pid=session_pid)` (only when `worktree` or `session_pid` is set)
     3. Active in-turn pure test window (`_test_pause_at is not None` and remaining cap > 0)
   - Account for any live pause interval elapsed since last tick (updating `excluded_s`, respecting `max_in_turn_test_pause_s` for pure test pauses).
   - Compute `active_spent = (clock() - started_at) - excluded_s` and `remaining = initial_remaining - active_spent`.
   - If currently paused (and cap not exceeded): re-arm `timer_factory(pause_poll_s, self._on_timer)` and return WITHOUT expiring.
   - If not paused and `remaining > 0.05`: re-arm `timer_factory(remaining, self._on_timer)` and return WITHOUT expiring.
   - Otherwise: call `on_expire()` (sets `turn.expired = True`, `turn.halt.set()`, `turn.chat.stop(turn.halt)`).
5. Teardown (`stop()` in `finally:` of `Turn.reply()`):
   - Closes any open pause window, cancels active `self._timer`, and freezes `excluded_s` + `started_wall_at`.
   - Inside `Turn.closing()`: when `deadline.excluded_s > 0`, persists `delta = clamped excluded_s` into `slice_paused_s` atomically inside `store.put(...)` (clamped against `current.get("slice_started_at")`, and skipped if `slice_paused_at` is already set).

### 6. First-review-repair protection (`oneshot_review.py`)

In `oneshot_review.decided()`:

- Right before `if convergence.exhausted(o):`, guard with `first_review_repair = o.get("stalled_cycles", 0) == 0 and refused == 1`.
- Run `if not first_review_repair and convergence.exhausted(o):`.
- Result: a slice whose `measure_passed` milestone happened before deployment (or whose round-1 review took long) always gets its first review-repair build turn instead of dying at `정체 0회`, while `refused >= 2` or `stalled_cycles >= 1` enforces `convergence.exhausted(o)` strictly.

## Verification matrix and acceptance gates

Create `tool/test_oneshot_convergence_pause.py` containing all 14 tests below (using deterministic simulated clocks and temporary directories, zero real `time.sleep` waits, and zero mocked-away guards):

1. `test_milestone_resets_once_per_stage_boundary_and_blocks_repeat_resets`: `tests_pinned`, `gate_passed`, `measure_passed` each reset once; repeating `gate_passed` returns `{}`.
2. `test_measure_progress_milestone_requires_strictly_increasing_passed_count_and_blocks_oscillation`: `passed_count` `1 -> 2` resets once; `2 -> 1 -> 2` does not reset again.
3. `test_retries_refusals_and_auto_repin_never_reset_milestones_while_owner_decision_clears_them`: verifies `auto_approved` repins and gate/review refusals preserve `convergence_milestones` and `slice_started_at`, while `reset_budget()` clears `convergence_milestones`.
4. `test_first_review_refusal_with_zero_stalls_gets_one_repair_attempt_while_second_refusal_stops`: reproduces `ow-ai-coach` S1 (`elapsed_s = 3897`, `stalled_cycles = 0`, `refused = 1`) proceeding to `to_build`, then stopping on `refused = 2` when still over `HARD_BUDGET_S`.
5. `test_server_suspend_excludes_gpu_queue_gpu_job_and_pure_test_time_and_persists_to_slice_paused_s`: nested/re-entrant `suspend()` excludes live time in `budget(o, repo=..., lane=...)` and flushes exact delta into `slice_paused_s` on exit.
6. `test_pause_flush_clamps_to_latest_slice_started_at_after_reset`: a pause overlapping a milestone or owner reset never produces negative `elapsed_s` or leaks pre-reset seconds into the new budget.
7. `test_junit_and_gpu_queue_launched_callers_suspend_and_resume_on_exception`: verifies `oneshot_build.junit`, `oneshot_measure`, `oneshot_smoke`, `oneshot_serve_check`, and `oneshot_pre_measure` suspend while running and release depth back to 0 even when exceptions occur.
8. `test_turn_deadline_rearms_during_server_suspension_and_live_gpu_job_then_expires_after`: verifies re-arming `threading.Timer` skips expiry while suspended or holding a live GPU job/queue ticket, then fires once active time reaches `hard_budget_s`.
9. `test_gpu_live_job_probe_ignores_stale_wrapped_marker_file`: adversarial test placing a stale `gpu_queue.wrapped(job_uuid)` marker with no live queue place; confirms `session_has_live_job()` returns `(False, "")` and deadline expires normally.
10. `test_pure_test_command_classifier_allows_real_runners_and_rejects_sleep_and_chaining`: adversarial matrix testing allowed runners (`pytest`, `uv run pytest`, `cargo test`, `vitest`, pinned runner) vs rejected shortcuts (chained sleep after pytest, inline Python sleep script, semicolon-chained shell commands, echoed test keywords, and PowerShell sleep cmdlets).
11. `test_in_turn_test_pause_enforces_hard_cap_against_hung_test`: adversarial test verifying a hung pure test command stops accruing pause past `MAX_IN_TURN_TEST_PAUSE_S` and expires cleanly.
12. `test_in_turn_test_pause_ends_immediately_on_next_non_chunk_event`: verifies pause starts on matching `tool` event, continues across output chunks (`item_id`), and ends immediately on `delta`, `tool_result`, or a non-test `tool`.
13. `test_turn_closing_flushes_in_turn_excluded_seconds_into_slice_paused_s`: verifies `Turn.closing()` persists `deadline.excluded_s` to `slice_paused_s` without double-counting if already stopped.
14. `test_provider_capacity_wait_suspends_and_resumes_cleanly`: verifies `oneshot.ask()` capacity wait suspends convergence clock and exits cleanly on completion or error.

### Final verification gate

Run these commands cleanly on the final commit:

```text
python -m pytest -q tool/test_oneshot_convergence_pause.py tool/test_oneshot_convergence.py tool/test_oneshot_build.py tool/test_oneshot_review.py tool/test_oneshot_measure.py tool/test_oneshot_proposal_arbiter.py tool/test_oneshot_proposal_card.py tool/test_oneshot_rrsi.py tool/test_oneshot_slice.py
python tool/lint.py
python tool/debt.py check
```

Acceptance rules for `lint.py` and `debt.py`:

- Zero new or worsened `debt.py` violations relative to pre-Step-30 baseline (and zero debt violations in `tool/main/oneshot_convergence_pause.py` or any newly added functions).
- Zero new `lint.py` findings (only pre-existing unrelated findings from baseline may remain).
- `.wiki/ratchet.json`, `tool/debt.py`, `tool/lint.py`, `tool/oneshot_guard_hook.py`, and `tool/main/oneshot_pins.py` remain unmodified.
- Do not push to remote and do not restart the running main `wiki-agent` server.
