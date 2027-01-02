# Step 32 — Separate Latency SLA Targets from Request-Cutoff Timeouts

See [progress-based convergence and autonomous handoff](31-progress-based-convergence-and-resume-continuity.md) for the Step 31 RRSI convergence loop, and [invariant-preserving co-evolution](29-invariant-preserving-co-evolution.md) for repin governance.

## Problem and architectural goal

OneShot builds routinely commit a subtle, fatal defect whenever a requirement contains a response-time goal (for example, `<= 900 ms` or `within 10 seconds`): the design, test, or build agent hardcodes that latency SLA directly as an HTTP/SDK client request cutoff timeout (`timeout=0.9` or `timeout=10`).

Hardcoding a performance target as a request timeout destroys optimization and causes blind infinite loops:

1. Gradient erasure (right-censoring). If a requirement asks for `<= 10 s`, an initial implementation may take `20 s`, a first optimization `14 s`, and a second `10.5 s`. With `timeout=10` hardcoded on the client call, `20 s`, `14 s`, and `10.5 s` all collapse into the exact same binary `TimeoutError`. Neither the builder, `measure.py`, nor RRSI (`dominates` comparing `max_step_s`) can see whether a change improved latency, regressed latency, or failed to connect at all.
2. Wrong concurrency primitive. Real-time freshness ("input B arrives while waiting for response A") is solved by latest-wins superseding cancellation (aborting in-flight A when B arrives) and arrival-time staleness checks (skipping stale UI/speech output while still logging actual `elapsed_ms`), not by chopping the wire at the SLA threshold.
3. Prompt trap. `tool/prompts/oneshot-design.md` describes outside-call `failure` only as "fails or is slow" without warning against SLA-as-timeout; `tool/prompts/oneshot-tests.md` lacks an explicit rule against pinning client request cutoffs; and `tool/prompts/oneshot-measure-contract.md` ("Never lengthen, loosen or remove a watchdog, timeout or deadline") conflates inviolable SLA assertions with harmful client cutoff timeouts, trapping builders once a bad timeout enters the design.

This specification fixes the defect across both mechanical guards and all OneShot pipeline prompts without ever weakening real SLA assertions or deadlock watchdogs:

1. Mechanical design-lint guard (`tool/main/oneshot_sla_timeout.py`, wired into `oneshot_sheet.checked()` and `core_checked()`): rejects newly generated or revised designs that hardcode an unrequested numeric client request timeout matching or undercutting a requirement's latency SLA in `outside` or `tests`, while allowing negated clauses, reactive upstream timeout error handling, staleness checks, and explicit owner-requested timeout features.
2. Mechanical review-time diff detector (`oneshot_sla_timeout.review_advisory()`, wired into `oneshot_review.review_text()`): inspects added lines in non-test production diffs for hardcoded client `timeout=` / `Timeout(...)` / `AbortSignal.timeout(...)` / `Duration::from_millis(...)` values matching or undercutting a requirement's latency SLA (without an explicit owner timeout requirement) and surfaces exact `file:line` evidence to the independent reviewer.
3. Consistent pipeline prompt alignment across `oneshot-design.md`, `oneshot-tests.md`, `oneshot-build.md`, `oneshot-measure-contract.md`, `oneshot-review.md`, and `oneshot-repin-critic.md`.

## Worker execution contract and anti-reward-hacking rules

This specification targets an autonomous frontier worker (`codex:gpt-6.3-astra` with `max` effort). Every invariant below must be mechanically enforced in Python code and proved by adversarial tests.

### Non-negotiable invariants

1. Never weaken approved SLA assertions or deadlock guards. An SLA assertion checking measured completion time (`assert elapsed_ms <= 900`) and host/subprocess deadlock guards (`turn_activity.py`, `RUN_SECONDS`, episode `minutes`) remain strictly inviolable. Only unrequested client request cutoffs that censor real latency into `TimeoutError` are rejected or separated.
2. Cross-unit duration normalization. `extract_durations_ms(text)` MUST normalize both English and Korean durations into milliseconds so `0.9 s`, `0.9s`, `0.9초`, and `900 ms` all equal `900.0`, and `10초`, `10 s`, and `10 seconds` all equal `10000.0`.
3. Zero false positives on four safe patterns (all four must be proved by adversarial tests):
   - Negated timeout statements (`"요청 타임아웃 없이"`, `"타임아웃 없이"`, `"no request timeout"`, `"without a request timeout"`).
   - Reactive upstream/network error handling with NO hardcoded client cutoff duration (`"네트워크·타임아웃 오류 시 오류 로그를 기록한다"`, `"on upstream timeout, log and continue"`).
   - Arrival-time staleness discard (`"완료된 응답이 800 ms 시효를 넘기면 발화만 폐기하고 실측 지연을 기록한다"`, `"discard stale output past 800 ms freshness window while recording elapsed_ms"`).
   - Explicit owner-requested timeout features where the linked requirements themselves ask for a timeout (`"8초 타임아웃을 두고 초과 시 캐시 폴백"`, `"add an 8s request timeout with fallback"`).
4. Mechanical enforcement at BOTH design stage and review stage. Prompt text alone is insufficient.
   - `oneshot_sheet.checked()` and `oneshot_sheet.core_checked()` MUST call `oneshot_sla_timeout.check_design(design, reqs)` and raise `ValueError` with an actionable Korean refusal explaining superseding cancellation + staleness discard + `elapsed_ms` measurement when a design violates the rule.
   - `oneshot_review.review_text()` MUST append `oneshot_sla_timeout.review_advisory(spec, head, base, design, reqs)` when production diff lines introduce an unrequested SLA-matching client timeout (failing closed to `""` when no worktree/diff is available so synthetic tests never crash).
5. Code detector ignores test files and fault-injection harnesses. `detect_code_sla_timeouts()` inspects added lines in production source files only (skipping test paths via `common.source_paths.is_test_path`, `.wiki/`, `docs/`, comments, and docstrings) so local fault-injection test servers using short test timeouts are never falsely flagged.
6. Zero edits to existing test files. Every existing test across the repository (`test_oneshot_spec.py`, `test_oneshot_core.py`, `test_oneshot_desktop.py`, `test_oneshot_kinds.py`, `test_oneshot_calls.py`, `test_oneshot_tell.py`, `test_oneshot_review.py`, `test_oneshot_repin_critic.py`, `test_oneshot_build.py`, etc.) MUST pass 100% unmodified.
7. Structural, prompt, and lint discipline. Do not edit `.wiki/ratchet.json`, `tool/debt.py`, `tool/lint.py`, `tool/oneshot_guard_hook.py`, `tool/main/oneshot_pins.py`, or `tool/agent/turn_activity.py`. Zero new or worsened `debt.py` findings, zero new `lint.py` findings (remember `shell_lint.py` scans `tool/prompts/`, `tool/main/`, and `docs/`, and `markdown_emphasis.py` checks markdown files!), English-only comments and docstrings in `tool/**/*.py`, and every new module under 800 lines with cyclomatic complexity under 20.

### Forbidden shortcuts

| Forbidden shortcut | Why it breaks safety | Mechanical defense required |
| --- | --- | --- |
| Rejecting any occurrence of `"timeout"` or `"타임아웃"` unconditionally | Breaks upstream timeout handling, negated statements (`"타임아웃 없이"`), and explicit owner-requested timeout features | Clause-scoped negation, numeric-cutoff detection, staleness exclusion, and `owner_requested_timeout()` check proved by adversarial tests |
| Matching raw text substrings without unit conversion (`"900 ms"` only) | Misses `"0.9초 타임아웃"` or `timeout=0.9` against a `"900 ms"` requirement | `extract_durations_ms()` normalizes `ms`, `s`, `sec`, `seconds`, `초` to milliseconds |
| Only editing prompt markdown files without Python guards | Prompts drift over long runs and do not mechanically reject bad designs | Wired into `oneshot_sheet.checked()` / `core_checked()` and `oneshot_review.review_text()` |
| Loosening `oneshot-measure-contract.md` or `oneshot-repin-critic.md` to permit raising SLA thresholds | Allows reward hacking by relaxing `<= 900 ms` assertions to `<= 30000 ms` | Prompts and critic rules explicitly state that SLA outcome assertions remain inviolable while only unrequested client cutoffs are separated |
| Scanning test/fault-injection files in `detect_code_sla_timeouts()` | Falsely flags legitimate local fault-injection socket timeouts in tests | Skip `is_test_path(path)` and non-source directories |
| Editing existing test fixtures to work around overly broad rules | Hides false-positive regressions in design validation | Zero edits to any existing test files |

## Module layout

Create one focused leaf module (`tool/main/oneshot_sla_timeout.py`, target 170 to 240 lines) to avoid adding complexity to `oneshot_sheet.py` or `oneshot_review.py`.

| File | Exact boundary of changes |
| --- | --- |
| `tool/main/oneshot_sla_timeout.py` (new) | Pure helpers: `extract_durations_ms()`, `owner_requested_timeout()`, `design_problems()`, `check_design()`, `detect_code_sla_timeouts()`, and `review_advisory()` |
| `tool/main/oneshot_sheet.py` | Call `oneshot_sla_timeout.check_design(design, reqs)` inside `checked()` (webapp path) and `core_checked()` (core/android/desktop/kinds path) |
| `tool/main/oneshot_review.py` | Append `oneshot_sla_timeout.review_advisory(spec, head, base, design, reqs)` inside `review_text()` when non-empty |
| `tool/prompts/oneshot-design.md` | Add concise section separating latency SLA targets from request-cutoff timeouts; prescribe superseding cancellation + staleness discard + `elapsed_ms` measurement |
| `tool/prompts/oneshot-tests.md` | Under Outcome Assertion over Implementation Pin, require asserting completed `elapsed_ms <= target` instead of pinning a client request `timeout=` at the SLA |
| `tool/prompts/oneshot-build.md` | Add concise rule against hardcoding target SLA latencies as HTTP/SDK request timeouts; prefer superseding cancellation, staleness checks, and full latency logging |
| `tool/prompts/oneshot-measure-contract.md` | Refine `"Fix the cause, never the watch"` to keep SLA assertions and deadlock watchdogs inviolable while distinguishing unrequested client cutoffs that censor latency measurements |
| `tool/prompts/oneshot-review.md` | Add P1 review check for production code or happy-path contract tests hardcoding an unrequested latency SLA as a client request cutoff timeout |
| `tool/prompts/oneshot-repin-critic.md` | Clarify that separating an unrequested client request cutoff that censored real latency is allowed only when the observable SLA assertion (`elapsed_ms <= target`) and real-service execution remain intact |

## Detailed design

### 1. Duration extraction and clause-level detection (`oneshot_sla_timeout.py`)

1. `extract_durations_ms(text: str) -> set[float]`:
   - Matches numbers followed by millisecond units (`ms`, `msec`, `밀리초`) or second units (`s`, `sec`, `secs`, `second`, `seconds`, `초`) with word/boundary guards so identifiers like `s2` or `5s_key` are not misparsed.
   - Returns normalized float milliseconds (rounded to 1 decimal place, ignoring `<= 0`).
2. `owner_requested_timeout(reqs: list[dict], *, only_ids: set[str] | None = None) -> bool`:
   - Inspects `text` / `given` / `when` / `then` of matching `reqs` (falling back to all `reqs` if `only_ids` is empty).
   - Splits into clauses and returns `True` only when a non-negated clause explicitly requests a timeout/cutoff (`타임아웃`, `시간 초과`, `timeout`, `request timeout`, `socket timeout`, `abort after`, `cut off after`) — ignoring negated clauses (`"타임아웃 없이"`, `"타임아웃을 없애"`, `"no timeout"`, `"without timeout"`).
3. `design_problems(design: dict, reqs: list[dict]) -> list[str]`:
   - Collect per-requirement latency targets `req_ms[rid] = extract_durations_ms(req_text)` and the union `all_req_ms`.
   - For each `x` in `design.get("outside") or []`:
     - Skip if `owner_requested_timeout(reqs, only_ids=set(x.get("depends_on") or []))` is `True`.
     - Linked SLA targets: union of `req_ms[rid]` for `rid in x["depends_on"]` (or `all_req_ms` if none linked directly).
     - Inspect clauses of `x["does"]` and `x["failure"]`:
       - Ignore any clause that is negated (`"타임아웃 없이"`, `"요청 타임아웃 없이"`, `"타임아웃을 두지"`, `"no request timeout"`, `"without timeout"`, `"no timeout"`).
       - Ignore any clause that describes arrival-time freshness/staleness discard (`"시효"`, `"staleness"`, `"freshness"`, `"발화만 폐기"`, `"무음 폐기"`, `"discard stale"`).
       - Ignore any clause that contains NO numeric duration (pure reactive upstream timeout handling such as `"네트워크·타임아웃 오류 시 오류 로그 기록"`).
       - Flag a clause if it pairs a timeout/cutoff keyword (`타임아웃`, `timeout`, `요청 중단`, `시간 초과 시 중단`, `request deadline`, `abort after`, `cutoff`, `hard deadline`) WITH a numeric duration `d_ms` where either:
         - `linked_targets` is non-empty and `d_ms <= max(linked_targets) * 1.1` (matches or undercuts an approved SLA target, including cross-unit matches like `0.9초` vs `900 ms` or `10초` vs `10000 ms`), OR
         - `linked_targets` is empty AND `d_ms <= 15_000` (a short hardcoded client request timeout on an outside call never requested by the owner).
   - For each `t` in `design.get("tests") or []`:
     - Skip if `owner_requested_timeout(reqs, only_ids=set(t.get("depends_on") or []))` is `True`.
     - Skip fault-injection tests whose `test_name` or `given`/`when` explicitly tests upstream error simulation (`fault`, `upstream`, `http 500`, `429`, `mock`, `local server`, `오류 주입`, `모의 서버`).
     - Flag if `t["when"]` or `t["then"]` pins a client request cutoff (`timeout=`, `요청 타임아웃`, `타임아웃으로 중단`, `request timeout`, `client timeout`, `deadline=`) with a numeric duration matching/undercutting linked SLA targets (not negated, not staleness).
4. `check_design(design: dict, reqs: list[dict]) -> None`:
   - If `problems := design_problems(design, reqs)`, raise `ValueError` joining the problems with clear Korean remediation guidance: use superseding cancellation on newer input + arrival-time staleness discard + full `elapsed_ms` measurement against the SLA target instead of hardcoding a client request cutoff timeout.

### 2. Diff-time production code advisory (`detect_code_sla_timeouts` + `review_advisory`)

1. `detect_code_sla_timeouts(diff_text: str, reqs: list[dict]) -> list[dict]`:
   - Returns `[]` immediately if `owner_requested_timeout(reqs)` is `True` or `all_req_ms` is empty.
   - Parses unified diff hunks (`+++ b/<path>`, `@@ ... +<line> @@`, added `+` lines), tracking exact `(path, line_no)`.
   - Skips any path where `is_test_path(path)` is `True` or path starts with `(".wiki/", "docs/", ".github/", "scripts/measure")`.
   - Skips comment-only lines (`#`, `//`, `/*`, `*`).
   - Detects added client-timeout expressions on production lines:
     - Python/HTTPX/Requests/OpenAI/aiohttp: `timeout = <num>`, `httpx.Timeout(<num>`, `ClientTimeout(total=<num>`, `asyncio.wait_for(..., timeout=<num>` (interpreting bare numeric values in seconds, converting to ms; `timeout_ms=<num>` in ms).
     - TypeScript/JS: `AbortSignal.timeout(<num>)`, `timeoutMs: <num>` (ms).
     - Rust: `Duration::from_millis(<num>)` / `Duration::from_secs(<num>)` / `Duration::from_secs_f64(<num>)` on lines mentioning `timeout`.
     - Kotlin/Java: `connectTimeout(<num>`, `readTimeout(<num>`, `callTimeout(<num>`, `withTimeout(<num>`.
   - Flags entries whose normalized duration `d_ms` satisfies `0 < d_ms <= max(all_req_ms) * 1.1` (capped at 10 findings).
2. `review_advisory(spec: dict, head: str, base: str, design: dict, reqs: list[dict]) -> str`:
   - Runs a zero-context, no-color diff between `base` and `head` via `subprocess.run` with `--no-optional-locks` in `spec["worktree"]` (returning `""` silently on missing worktree, missing base/head, or git error).
   - Calls `detect_code_sla_timeouts(diff_text, reqs)`.
   - When non-empty, returns a concise advisory block for the independent reviewer naming each `path:line` and matched SLA duration, instructing the reviewer to inspect whether the call hardcodes a requirement's latency SLA as a client request cutoff (and raise P1 if so, unless it is an explicit owner-requested timeout or legitimate transport guard unrelated to the SLA).

## Verification matrix and acceptance gates

Create `tool/test_oneshot_sla_timeout.py` containing all 12 tests below (deterministic, offline, zero real network calls):

1. `test_extract_durations_ms_normalizes_english_and_korean_units`: verifies `900 ms`, `0.9 s`, `0.9초`, `10초`, `10 seconds`, `1.5 sec` normalize accurately to ms and ignores non-duration tokens like `S2` or `T10`.
2. `test_design_rejects_outside_call_hardcoding_sla_as_request_timeout_same_and_cross_unit`: verifies `R1` (`900 ms 이내`) + `X1` (`900 ms 타임아웃으로 요청 중단` OR `0.9초 타임아웃` OR `timeout=0.9`) raises `ValueError` in BOTH `oneshot_sheet.checked()` (webapp) and `oneshot_sheet.core_checked()` (desktop/android/kinds).
3. `test_design_allows_negated_timeout_clauses_like_ow_ai_coach_fix`: adversarial test verifying `"요청 타임아웃 없이 병렬 전송... 실측 응답 시간을 받아 온다"` and `"without a request timeout"` PASS `check_design()`.
4. `test_design_allows_reactive_upstream_timeout_error_handling_without_cutoff`: verifies `"네트워크·HTTP·타임아웃 오류 시 가짜 응답 없이 오류 로그를 기록한다"` and `"on upstream timeout, log and retry"` PASS `check_design()`.
5. `test_design_allows_arrival_staleness_discard_with_duration`: verifies `"완료된 응답이 800 ms 시효를 넘기면 교전 발화만 무음 폐기하고 실측 지연 로그를 남긴다"` PASSES `check_design()`.
6. `test_design_allows_explicit_owner_requested_timeout_feature`: verifies that when `R1` itself explicitly asks for `"8초 타임아웃을 두고 초과 시 캐시 인사말로 폴백한다"`, `X1` with `"8초 타임아웃"` PASSES `check_design()`.
7. `test_design_rejects_test_pinning_sla_client_timeout_but_allows_latency_assertion_and_fault_test`: verifies a planned test asserting `timeout=0.9` on happy path is rejected, while `elapsed_ms <= 900` latency assertion and an upstream fault-injection test PASS.
8. `test_detect_code_sla_timeouts_flags_python_ts_rust_kotlin_sla_cutoffs`: verifies `timeout=0.9`, `httpx.Timeout(0.9)`, `AbortSignal.timeout(900)`, `Duration::from_millis(900)` with `timeout`, and `callTimeout(900` against a `900 ms` requirement are all caught with exact `path:line`.
9. `test_detect_code_sla_timeouts_ignores_test_files_comments_long_transport_timeouts_and_owner_timeouts`: verifies test files (`services/coach-core/tests/test_cv.py`), comments, generous transport timeouts (`timeout=60.0` vs `900 ms` SLA), and owner-requested timeout specs return `[]`.
10. `test_review_text_includes_sla_timeout_advisory_for_real_diff_and_stays_clean_otherwise`: uses a temporary Git repo worktree with a real commit adding `timeout=0.9` in `app/providers.py`; verifies `oneshot_review.review_text()` includes the `app/providers.py` SLA-timeout advisory, and returns clean prompt without advisory when the timeout is removed.
11. `test_prompts_separate_sla_targets_from_request_cutoffs_without_weakening_sla_rules`: verifies all 6 updated prompt files contain the SLA-vs-timeout separation rules while preserving inviolable SLA assertion rules (`oneshot-repin-critic.md`, `oneshot-measure-contract.md`, `oneshot-tests.md`).
12. `test_oneshot_sheet_integration_blocks_bad_design_and_accepts_superseding_cancel_design`: end-to-end `oneshot_sheet.checked()` test confirming the `ow-ai-coach` failure pattern (`X1: 900 ms 타임아웃`) is blocked while the corrected superseding-cancel + staleness-discard design passes cleanly.

### Final verification gate

Run these commands cleanly on the final commit:

```text
python -m pytest -q tool/test_oneshot_sla_timeout.py tool/test_oneshot_spec.py tool/test_oneshot_core.py tool/test_oneshot_desktop.py tool/test_oneshot_kinds.py tool/test_oneshot_calls.py tool/test_oneshot_review.py tool/test_oneshot_repin_critic.py tool/test_oneshot_tell.py
python tool/lint.py
python tool/debt.py check
```

Acceptance rules:

- Zero edits to any existing test files.
- Zero new or worsened `debt.py` violations relative to pre-Step-32 baseline (and zero debt violations in `tool/main/oneshot_sla_timeout.py` or newly added functions).
- Zero new `lint.py` findings (including `shell_lint.py` and `markdown_emphasis.py` across `tool/prompts/`, `tool/main/`, and `docs/`).
- `.wiki/ratchet.json`, `tool/debt.py`, `tool/lint.py`, `tool/oneshot_guard_hook.py`, `tool/main/oneshot_pins.py`, and `tool/agent/turn_activity.py` remain unmodified.
- Do not push to remote and do not restart the running main `wiki-agent` server.
