# Step 31 — Progress-Based Convergence, Autonomous Agent Handoff, and Resume Continuity

See [milestone-reset and pause-aware convergence clock](30-convergence-clock-and-pause-exclusions.md) for the Step 30 pause registry and milestone resets, and [invariant-preserving co-evolution](29-invariant-preserving-co-evolution.md) for escalation arbitration.

## Problem and architectural goal

Step 30 fixed wall-clock contamination from infrastructure waits and stage handoffs, but three structural failure modes remain whenever a hard slice runs long, stalls, or is resumed by the owner:

1. Wall-clock hard kills punish slow genuine progress and can create infinite timer-boundary loops. If an active repair turn takes 31 minutes with 30 minutes left on a wall-clock cap, `Turn.reply()` kills the worker mid-turn (`self.chat.stop(self.halt)`) before it commits, and clicking resume restarts the turn from zero only to hit the same wall again. Genuine hangs and deadlocks are already bounded by `tool/agent/turn_activity.py` (`acp_prompt_timeout`) and server subprocess `RUN_SECONDS` / episode `minutes` limits.
2. Flat `stalled_cycles >= 3` falsely penalizes real progress ("bug peeling", where each turn fixes one failing test and uncovers another) and halts before RRSI finishes its rescue ladder.
3. Parking technical convergence stalls on the human owner violates RRSI. A non-code owner cannot act on a raw technical stop card (`Failed checks: test_cv... / 스모크 실패: llm_provider_health`). Consistent with `tool/main/oneshot_escalate.py` ("A repair the server's checks keep refusing never parks the run") and Step 29, technical stalls must hand off autonomously to higher-tier agents (Tier 1 independent Deep Research, then Tier 2 independent Design Author) instead of parking on the user — stopping for the user ONLY after all autonomous agent tiers are exhausted or a genuine human product/credential decision is required.
4. Manual resume feels like going backwards. `oneshot_spec.resume_run()` clears `stopped` before calling `oneshot_build.resume()`, and `oneshot_build.resume()` wipes `last_gate_failure` and resends the initial stage prompt (`build_text` / `tests_text`) without the continuation header that automatic restarts receive.

This specification solves all four problems together:

1. Remove default mid-turn and turn-boundary wall-clock kills on active work; keep `elapsed_s`, Step 30 pause accounting, and `SOFT_BUDGET_S` minimal-convergence guidance for telemetry and pacing, while honoring wall-clock hard caps only when a slice explicitly opts in (`hard_budget_s` set on the slice record or `enforce_wall_clock=True`).
2. Replace flat 3-strike counting with a three-channel, server-verified progress tracker (`no_commit_stalls`, `stalled_cycles`, `no_progress_turns`) plus normalized failure-signature oscillation detection (`recent_failure_sigs`).
3. Route convergence exhaustion through an autonomous RRSI Agent Handoff Ladder (`oneshot_convergence.handoff()`): Tier 1 Deep Research (`oneshot_escalate.stuck` -> `oneshot_research`, `auto=True`) -> Tier 2 Design Author (`oneshot_stuck.reconsider` -> `queue_review(..., automatic=True)`), resetting builder progress counters cleanly upon handoff completion while enforcing strict outer caps (`MAX_CONVERGENCE_RESEARCH = 2`, `MAX_AUTO_REVIEWS = 2`) so infinite agent loops are impossible.
4. Preserve masked prior-stop and gate-failure context across manual resume and prepend a Git-grounded continuation header so resumed turns finish only the unresolved blocker(s).

## Worker execution contract and anti-reward-hacking rules

This specification targets an autonomous frontier worker (`codex:gpt-6.3-astra` with `max` effort). Every safeguard below must be enforced mechanically in Python code and proved by adversarial tests.

### Non-negotiable invariants

1. Never create unbounded loops — lock BOTH inner builder caps and outer agent-handoff caps. Define these exact constants in `tool/main/oneshot_convergence_progress.py` (re-exported by `oneshot_convergence.py`):
   - `NO_COMMIT_STALL_LIMIT = 3` (3 consecutive zero-commit builder stalls trigger handoff/escalation immediately)
   - `MAX_STALLED_CYCLES = 5` (5 true repeated or oscillating builder stalls trigger handoff/escalation)
   - `MAX_NO_PROGRESS_TURNS = 8` (8 builder cycles with zero server-verified net progress trigger handoff/escalation even if every error message looks brand new)
   - `FAILURE_WINDOW = 16`
   - `MAX_CONVERGENCE_RESEARCH = 2` (maximum automatic convergence-triggered deep-research handoffs per slice)
   - Keep `oneshot_convergence.MAX_AUTO_REVIEWS = 2` unchanged (maximum automatic design-author reviews without measurement/owner input).
2. Autonomous RRSI Agent Handoff before parking on the human. Whenever `convergence.exhausted(o)` triggers at `oneshot_build._refuse_and_retry()`, `oneshot_build.send()` (after `_finish_budget` finds no promotable best build), `oneshot_measure.result()`, or `oneshot_review.decided()` (excluding `fix_merge` conflict merges and explicit `hard_budget_s` opt-in stops):
   - Call `oneshot_convergence.handoff(repo, store, o, kind=..., stage=..., why=..., stop=...)`.
   - Tier 1 (Independent Deep Research): if `convergence_research_runs < MAX_CONVERGENCE_RESEARCH`, `oneshot_escalate.key(why)` is not already in `o["escalated"]`, and a real spec/model slot is available for `oneshot_research`, increment `convergence_research_runs`, keep `escalated` updated, and dispatch `oneshot_escalate.stuck(...)` (`auto=True`) with the failure reason and RRSI evidence instead of setting `stopped.reason = "convergence"`.
   - Tier 2 (Independent Design Author): if Tier 1 is already used for this failure key or `convergence_research_runs >= MAX_CONVERGENCE_RESEARCH`, and `automatic_reviews(o) < MAX_AUTO_REVIEWS` with an unseen `review_key` and a real spec/design model available, invoke `oneshot_stuck.reconsider(..., automatic=True)` which immediately queues automatic design reconsideration (`queue_review(..., automatic=True)`) instead of parking for the human on round 1!
   - Tier 3 (Final Safety Stop): ONLY when both Tier 1 and Tier 2 are exhausted (or no agent model / spec slot exists, or the handoff itself fails) may the server stop for the owner (`design_input` when design review cap is reached, or `convergence` with the full Root-Cause Escalation Card).
3. Clean counter hygiene on agent handoff completion (no reset loopholes!).
   - When Tier 1 Deep Research finishes (`oneshot_escalate.resumed()`) and dispatches the builder with the research answer, reset ONLY builder progress counters (`clear_progress()`, plus `attempts=0`) so the builder gets a clean window to execute the research diagnosis — NEVER clear `escalated`, `convergence_research_runs`, `convergence_milestones`, or `retold`!
   - When Tier 2 Design Author finishes an automatic review (`oneshot_tell.rewritten()`), reset ONLY builder progress counters (`clear_progress()`) so the new design gets a clean build window — NEVER clear `retold` or `convergence_research_runs`!
   - Explicit human owner decisions (`reset_budget()`) remain the only action that resets `convergence_research_runs = 0` and `convergence_milestones = []`.
4. Server-verified progress only. `no_progress_turns` may reset to `0` ONLY on server-verified progress:
   - a verified stage milestone (`advance_milestone`),
   - strictly fewer failing check cases (`0 < failure_count < best_failure_count`) with a new commit,
   - a strictly dominating measurement score (`oneshot_rrsi.dominates`) or advancing strictly further along the declared episode list after passing the previously failing episode,
   - strictly fewer review `(P0, P1)` blockers without revisiting an earlier finding signature, or
   - an explicit human owner decision (`reset_budget`).
   Novel error text alone, trivial commits, or model self-reports must NEVER reset `no_progress_turns`.
5. Volatile timing normalization and oscillation detection. Normalize failure signatures with `oneshot_escalate.key()` plus sorted failing check/metric/finding IDs and episode ID so jittered timings (`25.1 ms` vs `25.9 ms`) or temporary paths produce the exact same signature. Store the last `FAILURE_WINDOW = 16` normalized signatures since last progress in `recent_failure_sigs` (registered in `oneshot_slice.SLICE_FIELDS`). Revisiting any signature in `recent_failure_sigs` (`A -> B -> A`) MUST increment `stalled_cycles` and `no_progress_turns`.
6. Cap circuit-breaker shift resets to once per progress epoch. When `rrsi.shift_due(...)` resets `stalled_cycles` to `0` so simplification can run, set `convergence_shift_used = True` (in `SLICE_FIELDS`) and STILL increment `no_progress_turns`. A second `shift_due` before real verified progress MUST NOT reset `stalled_cycles` again.
7. Keep Step 30 pause accounting and deadlock guards intact. Do NOT delete `oneshot_convergence_pause.py`, `TurnDeadline`, `tool/agent/turn_activity.py`, `RUN_SECONDS`, or episode `minutes` limits. In production `oneshot_build.send()`, arm `TurnDeadline` with `enforce_deadline=False` (unless the slice explicitly sets `hard_budget_s` or `enforce_wall_clock=True`) so it continues tracking and persisting `excluded_s` without killing active turns mid-flight.
8. Preserve `budget(o)` 4-key return contract. `oneshot_convergence.budget(o, ...)` must keep returning exactly `{"elapsed_s", "soft_budget_s", "hard_budget_s", "stalled_cycles"}` so telemetry, UI, and existing callers remain compatible. Expose extended counters through `progress_budget(o, ...)` and `escalation(o)` card fields.
9. Secret-safe manual resume with same-HEAD retries. Snapshot `resume_handoff` in `oneshot_spec.resume_run()` before clearing `stopped`. In `oneshot_build.resume()`, capture `prior_gate_failure` before saving the retry state. Include the gate evidence in the continuation header, redact and mask each string via `errorlog.redact` and `masked(..., hide)`, cap the header at 800 characters, and keep it out of `o["told"]`. Clear the stored zero-edit guard on ordinary manual resume so an external fix can unblock the same HEAD. Preserve a detailed `full_gate` failure until the gate passes.
10. Strict test edit whitelist. Only the exact 5 existing policy tests listed in the verification section below may be updated to reflect the new Step 31 policy (with the exact replacement assertions specified). Do NOT edit or weaken any other existing test (including `test_build_deadline_stops_an_active_session_and_keeps_the_card`, `test_oneshot_build.py`, `test_oneshot_proposal_arbiter.py`, and all other tests in `test_oneshot_convergence.py` and `test_oneshot_convergence_pause.py`).
11. Structural and lint discipline. Do not edit `.wiki/ratchet.json`, `tool/debt.py`, `tool/lint.py`, `tool/oneshot_guard_hook.py`, `tool/main/oneshot_pins.py`, or `tool/agent/turn_activity.py`. Zero new or worsened `debt.py` violations relative to pre-Step-31 baseline, zero new `lint.py` findings, English-only comments and docstrings in `tool/**/*.py`, and every new module under 800 lines with cyclomatic complexity under 20.

### Forbidden shortcuts

| Forbidden shortcut | Why it breaks safety | Mechanical defense required |
| --- | --- | --- |
| Returning `False` unconditionally from `exhausted(o)` or allowing infinite agent handoffs | Lets genuinely impossible tasks burn tokens forever | Inner caps (`3` no-commit, `5` true stalls, `8` no-progress) + outer caps (`MAX_CONVERGENCE_RESEARCH = 2`, `MAX_AUTO_REVIEWS = 2`) |
| Parking raw technical stalls directly on the user while Tier 1 Research or Tier 2 Design Author is available | User cannot act on technical failure jargon; violates RRSI | `convergence.handoff()` routes to Research first, then Design Author (`automatic=True`), stopping for owner only when outer caps are reached or no agent slot exists |
| Resetting `convergence_research_runs`, `escalated`, or `retold` after automatic research or design review | Creates an infinite `build -> research -> build` or `build -> design -> build` loop | Automatic handoff completion calls `clear_progress()` ONLY; outer handoff counters reset ONLY on explicit human `reset_budget()` |
| Resetting `no_progress_turns` on every commit or new error string | Random edits causing `NameError` 1..50 would run forever | `no_progress_turns` resets ONLY on server-verified failure-count drop, metric dominance, milestone, or owner reset |
| Comparing raw unnormalized error text in `recent_failure_sigs` | Timing jitter (`25.1 ms` vs `25.9 ms`) disguises identical stalls as new failures | Normalize via `oneshot_escalate.key()` + sorted failing IDs + episode |
| Ignoring `recent_failure_sigs` history and checking only previous error | `A -> B -> A -> B` oscillation keeps `stalled_cycles` at `0` forever | Bounded sliding window (`FAILURE_WINDOW = 16`) counts any revisit as a true stall |
| Letting `shift_due` reset `stalled_cycles` repeatedly | Repeated breaker opens bypass `MAX_STALLED_CYCLES` | `convergence_shift_used` allows at most one shift reset per verified progress epoch and never resets `no_progress_turns` |
| Deleting `TurnDeadline` or `oneshot_convergence_pause.py` | Breaks Step 30 pause-aware active-time telemetry and tests | Keep `TurnDeadline` with `enforce_deadline=False` for observe-only pause accounting |
| Editing `tool/agent/turn_activity.py` or `RUN_SECONDS` | Leaves real hung processes unkillable | Deadlock and subprocess timeouts stay untouched |
| Dumping raw unmasked `stopped["detail"]` or `last_gate_failure` into resume prompts | Risks leaking owner secrets into model prompts | Redact and mask all continuation header fields and cap length at 800 chars |

## Module layout and state schema

Create one focused leaf module (`tool/main/oneshot_convergence_progress.py`, target 220 to 320 lines) to keep `oneshot_convergence.py`, `oneshot_build.py`, and `oneshot_escalate.py` clean and low-complexity.

| File | Exact boundary of changes |
| --- | --- |
| `tool/main/oneshot_convergence_progress.py` (new) | Constants (`NO_COMMIT_STALL_LIMIT = 3`, `MAX_STALLED_CYCLES = 5`, `MAX_NO_PROGRESS_TURNS = 8`, `FAILURE_WINDOW = 16`, `MAX_CONVERGENCE_RESEARCH = 2`), `failure_signature()`, `record_outcome()`, `clear_progress()`, `handoff_tier()`, `resume_handoff()`, and Git-grounded `continuation_header()` |
| `tool/main/oneshot_slice.py` | Add `"no_commit_stalls"`, `"no_progress_turns"`, `"recent_failure_sigs"`, `"best_failure_count"`, `"convergence_shift_used"`, `"convergence_research_runs"` to `SLICE_FIELDS` |
| `tool/main/oneshot_convergence.py` | Re-export progress constants; include `clear_progress()` in `_window()` and `convergence_research_runs: 0` in `reset_budget()`; add `progress_budget()` and `handoff()`; update `exhausted()` to progress-based rules (with opt-in wall-clock override when `hard_budget_s` or `enforce_wall_clock` is explicitly set); keep `budget()` 4-key contract unchanged; update `directive()` and `escalation()` summary/card |
| `tool/main/oneshot_convergence_pause.py` | Add `enforce_deadline` flag on `TurnDeadline` (defaulting from `budget.get("enforce_deadline", True)` when `budget` is given) so `enforce_deadline=False` tracks and flushes pauses without ever firing `on_expire()` |
| `tool/main/oneshot_escalate.py` | In `resumed()`, clear builder progress counters (`clear_progress()`) when sending the post-research build turn so stale stall counters never immediately kill the research-guided repair (preserving `escalated` and `convergence_research_runs`) |
| `tool/main/oneshot_stuck.py` | Add `automatic: bool = False` option to `reconsider()` so Tier 2 convergence handoffs immediately invoke `queue_review(..., automatic=True)` even on round 1 while strictly enforcing `automatic_reviews(o) < MAX_AUTO_REVIEWS` and `key not in reviewed` |
| `tool/main/oneshot_tell.py` | In `rewritten()`, when an automatic convergence design review (`review_key`) completes without parking on the owner, reset builder progress counters (`clear_progress()`) without clearing `retold` or `convergence_research_runs` |
| `tool/main/oneshot_build.py` | In `send()`, pass `"enforce_deadline": bool(o.get("hard_budget_s") is not None or o.get("enforce_wall_clock"))` in `turn.budget`, and route convergence exhaustion in `send()`/`_finish_budget()` and `_refuse_and_retry()` through `convergence.handoff()` before stopping; wire `_retry_counts()` to `record_outcome()`; snapshot `prior_gate_failure` before unlocking same-HEAD retries and prepend `continuation_header()` using that evidence and `handoff` |
| `tool/main/oneshot_spec.py` | In `resume_run()`, snapshot masked `handoff = progress.resume_handoff(o, hide)` before clearing `stopped` and pass `handoff` through `_dispatch_resume()` to `oneshot_build.resume()` |
| `tool/main/oneshot_measure.py` | Wire `result()` failure tracking to `record_outcome()` (with episode-order progression detection) and route convergence exhaustion through `convergence.handoff()` before stopping |
| `tool/main/oneshot_review.py` | Wire `_review_stalls()` to `record_outcome()` using normalized blocking `(severity, location, area)` signatures and route convergence exhaustion in `decided()` through `convergence.handoff()` before stopping |

## Detailed design

### 1. Failure signature and progress tracking (`oneshot_convergence_progress.py`)

```python
NO_COMMIT_STALL_LIMIT = 3
MAX_STALLED_CYCLES = 5
MAX_NO_PROGRESS_TURNS = 8
FAILURE_WINDOW = 16
MAX_CONVERGENCE_RESEARCH = 2
```

1. `failure_signature(kind: str, *, why: str = "", failed_ids=(), episode: str = "", head_moved: bool = True) -> str`:
   - Normalize `why` line-by-line via `oneshot_escalate.key()` (stripping volatile numbers, durations, hex hashes, and temp paths).
   - Normalize `failed_ids` as sorted unique lowercased strings (normalizing `\` to `/`).
   - Build a canonical JSON tuple `[kind, episode, bool(head_moved), ids, normalized_why]` (when `ids` is non-empty, omit volatile `why` body from the primary digest so changing log lines around the same failing test/metric hash identically) and return `f"{kind}:{sha256[:16]}"`.
2. `record_outcome(o: dict, *, kind: str, why: str = "", failed_ids=(), failure_count: int | None = None, episode: str = "", head_moved: bool = True, improved: bool = False, shift: bool = False) -> dict`:
   - Read current counters from `o`: `stalled`, `no_commit`, `no_progress`, `sigs`, `best_count`, `shift_used`.
   - Compute `sig = failure_signature(...)`.
   - Strictly verified forward progress: `strict_drop = head_moved and failure_count is not None and failure_count > 0 and best_count is not None and failure_count < best_count`, `advanced = bool(improved or strict_drop)`.
   - Branch 1 (`advanced`): reset `stalled_cycles=0`, `no_commit_stalls=0`, `no_progress_turns=0`, `recent_failure_sigs=[sig]`, `best_failure_count=failure_count`, `convergence_shift_used=False`.
   - Branch 2 (`not head_moved` — zero-commit turn): increment `stalled_cycles`, `no_commit_stalls`, `no_progress_turns`; append `sig` to bounded window.
   - Branch 3 (`sig in sigs` — repeated or oscillating failure):
     - Update `best_count = min(best_count, failure_count)` when both non-None (or initialize).
     - If `shift and not shift_used`: reset `stalled_cycles=0`, set `convergence_shift_used=True`, set `no_commit_stalls=0`, increment `no_progress_turns += 1`.
     - Else: increment `stalled_cycles += 1`, set `no_commit_stalls=0`, increment `no_progress_turns += 1`.
   - Branch 4 (`head_moved` and `sig not in sigs` — bug peeling to an unseen failure):
     - Set `stalled_cycles=0`, `no_commit_stalls=0`, increment `no_progress_turns += 1`, append `sig` to bounded window, initialize `best_failure_count` if `None`.

### 2. Autonomous RRSI Agent Handoff (`oneshot_convergence.handoff`)

`handoff(repo: str, store, o: dict, *, kind: str, stage: str, why: str, stop: str) -> bool`:

1. Preconditions for autonomous handoff (if any precondition is false, return `False` so caller performs the normal stop):
   - `o.get("fix_merge")` is falsy (merge conflicts use the dedicated `fix-merge` flow).
   - Not an explicit opt-in wall-clock stop (`not ((o.get("hard_budget_s") is not None or o.get("enforce_wall_clock")) and budget(o)["elapsed_s"] >= budget(o)["hard_budget_s"])`).
   - A real spec for `repo` can be loaded via `oneshot_spec.spec_of(repo)` AND has configured higher-tier models (`models.get("spec")` or `models.get("evaluator")` or `models.get("build")`). Standalone offline unit tests using synthetic in-memory `Store("test", ...)` without a configured spec/model gracefully return `False` and preserve clean stop behavior!
2. Compute `reason_key = oneshot_escalate.key(why or kind)` and check tier eligibility via `progress.handoff_tier(o, reason_key, auto_reviews=automatic_reviews(o), max_auto_reviews=MAX_AUTO_REVIEWS)`:
   - Returns `"research"` if `int(o.get("convergence_research_runs") or 0) < MAX_CONVERGENCE_RESEARCH` and `reason_key not in (o.get("escalated") or [])` and not `(o.get("auto_research") or {}).get("state") in ("dossier", "searching", "critiquing")`.
   - Else returns `"design"` if `automatic_reviews(o) < MAX_AUTO_REVIEWS` and not `o.get("tell_pending")`.
   - Else returns `"owner"` (all autonomous agent tiers exhausted).
3. Execute selected tier:
   - `"research"` (Tier 1):
     - Build rich handoff `detail` combining `why` and `escalation(o, why)["detail"]` (failed hypotheses, regressed invariants, artifacts).
     - Persist `convergence_research_runs = int(o.get("convergence_research_runs") or 0) + 1` on the store, then call `oneshot_escalate.stuck(repo, store, kind, stage, detail, stop)`.
     - If `stuck()` returns `True`, return `True` (run continues autonomously in `working="research"`, never parked on the owner!).
   - `"design"` (Tier 2):
     - Build rich handoff `detail` combining `why`, `escalation(o, why)["detail"]`, and the latest auto-research answer if present.
     - Call `oneshot_stuck.reconsider(repo, store, stop, detail, reason_key, automatic=True)`.
     - Inside `reconsider(..., automatic=True)`: when `key not in reviewed and automatic_reviews(o) < MAX_AUTO_REVIEWS`, immediately queue `queue_review(oneshot_spec.spec_of(repo), key, automatic=True)` even when `reviewed` is empty (so round 1 design reconsideration starts automatically without waiting for a button click!), and return `True`. If `key in reviewed` or `automatic_reviews(o) >= MAX_AUTO_REVIEWS`, `reconsider()` records the final `design_input` stop cleanly and returns `True` (stop already saved).
   - `"owner"` (Tier 3): return `False` so the caller saves the final `convergence` Root-Cause Escalation Card stop.

### 3. Progress-based `exhausted(o)` and `TurnDeadline` observe-only mode

1. `oneshot_convergence.exhausted(o)`:
   - Return `True` if ANY of the following hold:
     - `int(o.get("no_commit_stalls") or 0) >= NO_COMMIT_STALL_LIMIT` (`3`)
     - `int(o.get("stalled_cycles") or 0) >= MAX_STALLED_CYCLES` (`5`)
     - `int(o.get("no_progress_turns") or 0) >= MAX_NO_PROGRESS_TURNS` (`8`)
     - `(o.get("hard_budget_s") is not None or o.get("enforce_wall_clock")) and budget(o)["elapsed_s"] >= budget(o)["hard_budget_s"]`
   - Otherwise return `False`.
2. `oneshot_convergence.directive(o)`:
   - Return minimal-convergence guidance (`"smallest diff"`, `"No refactors"`) when `b["elapsed_s"] >= b["soft_budget_s"]` OR `b["stalled_cycles"] >= 2` OR `int(o.get("no_progress_turns") or 0) >= 4`.
3. `oneshot_convergence_pause.TurnDeadline`:
   - Accept optional `enforce_deadline: bool | None = None`. Resolve `self._enforce = bool(budget.get("enforce_deadline", True)) if enforce_deadline is None and budget else bool(enforce_deadline)`.
   - When `self._enforce` is `False`: set `self._remaining = None` so `start()` does not arm a kill timer and `_on_timer()` never calls `self._expire()`, while `on_event()`, GPU watching, `_tick()`, and `paused_fields()` still record accurate excluded seconds.
   - When `self._enforce` is `True` and `budget` is given: preserve exact Step 30 re-arming `threading.Timer` deadline behavior verbatim.
4. `oneshot_build.send()`:
   - On repairing turns, set `enforce = bool(o.get("hard_budget_s") is not None or o.get("enforce_wall_clock"))` and assign `turn.budget = {**convergence.budget(store.get(), repo=repo, lane=turn.lane), "enforce_deadline": enforce}`.

### 4. Manual resume continuity (`oneshot_spec.py` + `oneshot_build.py` + `oneshot_convergence_progress.py`)

1. `resume_handoff(o: dict, hide: dict | None = None) -> dict | None`:
   - Read `stop = o.get("stopped") or {}`. If empty, return `None`.
   - Extract `reason`, redacted+masked `detail` (`<= 400` chars), and from `card`: `failed_hypotheses` (up to 5 masked strings), `regressed_invariants` (up to 10 strings), `artifacts` (up to 5 strings). Never mutate `o["told"]`.
2. `oneshot_spec.resume_run()`:
   - Before clearing `stopped`, snapshot masked `handoff = progress.resume_handoff(o, hide)` and pass `handoff=handoff` through `_dispatch_resume()` into `oneshot_build.resume()`.
3. `oneshot_build.resume(repo, *, maintenance="", automatic=False, handoff=None)`:
   - Capture `prior_gate_failure = o_now.get("last_gate_failure")` before saving `clear`. On manual resume clear the stored `last_gate_failure` if `o_now.get("fix") != "full_gate"` or the failure lacks `detail`. The zero-edit guard otherwise blocks a retry after an API key correction or a transient outage. Keep a detailed `full_gate` repair locked until a successful gate. Automatic restarts leave the stored guard intact.
   - Keep `work.forget(tree)` exclusively for `maintenance`.
   - For test and build turns, when `not automatic` and `not maintenance`, compute `header = progress.continuation_header(path, spec, spec["oneshot"], stage, handoff, hide, prior_gate_failure=prior_gate_failure)` grounded in live `HEAD`, commit count since base, up to 10 dirty paths, `handoff`, and the saved gate evidence (redacted+masked, `<= 800` chars; `""` on a completely clean fresh start), and prepend `header + "\n\n"` to `text`. The README publication turn keeps its existing prompt.

### 5. Episode-progress detection in `oneshot_measure.result()`

- When `previous` failed on `episode_a` and current `record` failed on `episode_b` (`episode_a != episode_b`), inspect the declared episode order from the current slice's measure plan (when available): if `index(episode_b) > index(episode_a)`, treat `passed_earlier_episode = True` as verified forward progress (`improved = True`) for `record_outcome()`.
- If `episode_b` is earlier than or equal to `episode_a`, or already seen in `recent_failure_sigs`, treat as stall/oscillation normally.

## Verification matrix and acceptance gates

### Exact allowed updates to existing policy tests (strict whitelist)

Only these 5 existing tests encode the superseded wall-clock-kill / 3-strike policy and must be updated cleanly:

1. `tool/test_oneshot_convergence.py::test_active_clock_excludes_idle_time_and_isolates_slice_telemetry`:
   - Keep the exact `sla.budget(o, 5000)` 4-key check and `directive(o)` check intact.
   - Update exhaustion checks to assert: `stalled_cycles=5` exhausts, `stalled_cycles=4` does not, `no_progress_turns=8` exhausts, `elapsed_s=3301` with `stalled_cycles=0, no_progress_turns=0` does NOT exhaust by default, and explicit `hard_budget_s=3300` on `o` DOES exhaust at `elapsed_s=3301`.
2. `tool/test_oneshot_convergence.py::test_failed_measurement_at_the_deadline_is_kept_before_repair_stops`:
   - Verify BOTH that default `elapsed_s=3300` with `stalled_cycles=0` continues to `repair`, AND that exhausted convergence (`stalled_cycles=5` or explicit `hard_budget_s=3300` with no agent handoff slot) preserves the failed measurement before stopping with `convergence`.
3. `tool/test_oneshot_convergence.py::test_open_breaker_reaches_simplification_despite_the_old_three_strike_counter`:
   - Keep the open-breaker simplification assertion intact; replace line 197 with verifying that `slice_started_at=1` alone does not exhaust while `stalled_cycles=5` and `no_progress_turns=8` do.
4. `tool/test_oneshot_convergence.py::test_third_unproductive_repair_stops_before_research_and_keeps_evidence`:
   - Update loop to `range(1, 6)` (`MAX_STALLED_CYCLES = 5`): repair continues for `i < 5`, and when no autonomous agent slot is configured on the synthetic in-memory store it stops at `i == 5` with `convergence` and the complete Root-Cause Escalation Card.
5. `tool/test_oneshot_convergence_pause.py::test_first_review_refusal_with_zero_stalls_gets_one_repair_attempt_while_second_refusal_stops`:
   - Keep the round-1 zero-stall repair check at `3897s` intact; verify that on an explicit `hard_budget_s=3300` opt-in slice, round-2 refusal still stops with `convergence` (while without `hard_budget_s`, wall-clock alone does not prematurely kill round 2).

All other existing tests across the entire repository MUST pass completely UNMODIFIED.

### New adversarial and unit tests (`tool/test_oneshot_convergence_progress.py`)

Create `tool/test_oneshot_convergence_progress.py` containing all 15 tests below (deterministic clocks, temporary Git repos, zero real sleeps):

1. `test_active_production_turn_never_hard_kills_mid_turn_while_still_flushing_excluded_pauses`: verifies `oneshot_build.send()` arms `TurnDeadline` with `enforce_deadline=False`, a turn running past `HARD_BUDGET_S` finishes normally without calling `chat.stop`, and `Turn.closing()` still flushes pause exclusions into `slice_paused_s`.
2. `test_default_elapsed_time_alone_triggers_soft_directive_but_never_exhausts`: verifies `elapsed_s = 7200` with `stalled_cycles = 0, no_progress_turns = 0` returns minimal-convergence `directive(o)` and `exhausted(o) is False`, while explicit `hard_budget_s = 3300` on `o` still exhausts.
3. `test_bug_peeling_distinct_failing_tests_does_not_increment_stalled_cycles`: verifies fixing `test_a` -> uncovering unseen `test_b` -> uncovering unseen `test_c` with real commits keeps `stalled_cycles == 0` while incrementing `no_progress_turns`.
4. `test_strict_failure_count_drop_resets_no_progress_turns_and_stalls`: verifies dropping failing tests from `3 -> 2 -> 1` resets `no_progress_turns` and `stalled_cycles` to `0`.
5. `test_novelty_drift_random_new_errors_stops_at_max_no_progress_turns`: adversarial test feeding 8 brand-new unseen error strings (`NameError: sym_1 .. sym_8`) with commits and no failure-count drop; asserts `stalled_cycles == 0` yet `exhausted(o)` triggers strictly at `no_progress_turns == 8`.
6. `test_oscillation_ab_ab_is_caught_by_signature_window_and_stops`: adversarial test alternating `err_A -> err_B -> err_A -> err_B ...`; asserts revisiting signatures increments `stalled_cycles` and triggers `exhausted(o)` cleanly.
7. `test_timing_jitter_in_same_error_normalizes_to_identical_signature`: adversarial test feeding `test_cv failed: 25.14 ms > 25.0 ms` then `test_cv failed: 26.87 ms > 25.0 ms`; asserts identical `failure_signature` and `stalled_cycles` increments.
8. `test_no_commit_stalls_still_stop_at_three`: verifies 3 consecutive zero-commit turns (`head_moved=False`) hit `NO_COMMIT_STALL_LIMIT = 3` and exhaust immediately.
9. `test_circuit_breaker_shift_resets_stalled_cycles_at_most_once_per_progress_epoch`: adversarial test triggering `shift=True` twice without verified progress; asserts first shift resets `stalled_cycles` to `0` (while still incrementing `no_progress_turns`), and second shift does NOT reset `stalled_cycles`.
10. `test_measure_episode_progression_counts_as_progress_while_regression_counts_as_stall`: verifies moving from failing `ep1` to failing `ep2` (later in plan) resets stalls, while falling back from `ep2` to `ep1` counts as a stall.
11. `test_convergence_exhaustion_hands_off_to_tier1_research_instead_of_parking_on_owner`: verifies that on a real configured spec/model in `build`, `measure`, or `review`, hitting `MAX_STALLED_CYCLES` dispatches `oneshot_escalate.stuck` (`auto_research`) and increments `convergence_research_runs` instead of setting `stopped.reason = "convergence"`, and `oneshot_escalate.resumed()` clears builder progress counters (`clear_progress()`) while preserving `escalated` and `convergence_research_runs`.
12. `test_repeated_convergence_after_research_hands_off_to_tier2_design_author_automatically`: verifies that when the same failure recurs after Tier 1 research (or `convergence_research_runs == MAX_CONVERGENCE_RESEARCH`), `convergence.handoff()` invokes `oneshot_stuck.reconsider(..., automatic=True)` which immediately calls `queue_review(..., automatic=True)` even on round 1 (without waiting for manual click), and `oneshot_tell.rewritten()` clears builder progress counters without clearing `retold`.
13. `test_outer_handoff_caps_prevent_infinite_agent_loops`: adversarial test proving that once BOTH Tier 1 (`convergence_research_runs == 2` or key already escalated) AND Tier 2 (`automatic_reviews(o) == MAX_AUTO_REVIEWS`) are exhausted, the run terminates cleanly (`design_input` / `convergence` card) instead of looping forever.
14. `test_manual_resume_preserves_last_gate_failure_and_prepends_grounded_continuation_header`: verifies that the resumed prompt contains current `HEAD`, commit count, dirty files, masked stop history and masked gate evidence. Ordinary manual resume clears the stored zero-edit guard and permits the same HEAD to run again. Detailed `full_gate` repairs retain the evidence. Neither path writes to `told` or exposes secrets.
15. `test_manual_resume_keeps_clean_initial_prompt_on_fresh_tree_and_resets_progress_counters`: verifies `restart(o)` clears `stalled_cycles`, `no_commit_stalls`, `no_progress_turns`, `recent_failure_sigs`, `best_failure_count`, `convergence_shift_used`, and `convergence_research_runs`, and a completely fresh tree with no prior stop gets no spurious continuation header.

### Final verification gate

Run these commands cleanly on the final commit:

```text
python -m pytest -q tool/test_oneshot_convergence_progress.py tool/test_oneshot_convergence.py tool/test_oneshot_convergence_pause.py tool/test_oneshot_build.py tool/test_oneshot_review.py tool/test_oneshot_measure.py tool/test_oneshot_proposal_arbiter.py tool/test_oneshot_proposal_card.py tool/test_oneshot_rrsi.py tool/test_oneshot_slice.py tool/test_oneshot_harness.py tool/test_oneshot_tell.py
python tool/lint.py
python tool/debt.py check
```

Acceptance rules:

- Zero new or worsened `debt.py` violations relative to pre-Step-31 baseline (and zero debt violations in `tool/main/oneshot_convergence_progress.py` or newly added functions).
- Zero new `lint.py` findings.
- `.wiki/ratchet.json`, `tool/debt.py`, `tool/lint.py`, `tool/oneshot_guard_hook.py`, `tool/main/oneshot_pins.py`, and `tool/agent/turn_activity.py` remain unmodified.
- Do not push to remote and do not restart the running main `wiki-agent` server.
