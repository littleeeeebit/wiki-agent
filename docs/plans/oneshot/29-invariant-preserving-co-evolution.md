# Step 29 — Invariant-Preserving Co-Evolution for Escalation Proposals

See [owner unsticks a run](20-owner-unsticks-a-run.md) and [short proposals and measurement entry](24-proposals-and-measurement-entry.md) for the current held-proposal flow, and [self-improvement](../../self-improvement.md) for the RRSI principles that govern candidate selection and pruning.

## Problem and architectural goal

When a OneShot build agent hits a pinned contract conflict and escalates through `handoff.py`, the spec model can answer with `guidance` or `spec-update`. Today, any `spec-update` that passes `oneshot_preflight.problem()` stops unconditionally in `handoff.py` (`person(...)`) and displays raw technical text behind `[제안 적용]`, even when the change preserves every approved product outcome and threshold.

Real field failure (`ow-ai-ccoach`, test `T5`): the `tests` stage pinned a dynamically quantized ONNX model (`vision_model_quantized.onnx`) in `setup-manifest.json` and hardcoded its exact filename and `session._model_path` inside `test_cv.py`. On CPU that artifact ran at 6,723 ms (84x over the approved 80 ms limit) with 0/20 accuracy, while `oneshot_guard_hook.py` and `oneshot_pins.py` blocked the builder from replacing the pin. The spec model correctly proposed replacing only the broken T5 pin while preserving every approved threshold (`80 ms`, `95%`, `VRAM 0 GB`, `ORT_DISABLE_MEMORY_ARENA=1`), yet the run halted and dumped low-level ONNX and QDQ jargon onto a human owner who cannot audit it.

Immediate post-approval failure observed on the same `ow-ai-ccoach` run right after the owner clicked `[제안 적용]`: the `tests` worker updated `setup-manifest.json` together with `services/coach-core/pyproject.toml` and `services/coach-core/uv.lock` to support the replacement model and static QDQ INT8 quantization, and hit two cascading host bugs on its very first attempt:

1. `oneshot_build.fixture_runner()` refused all three realization and dependency manifests (`승인된 기존 고정 파일에서 픽스처만 교정해야 합니다 — services/coach-core/pyproject.toml, services/coach-core/uv.lock, setup-manifest.json`).
2. `oneshot_build._refuse_and_retry()` checked `convergence.exhausted(...)` unconditionally on `stage == "tests"` without resetting the convergence clock on the owner's `[제안 적용]` transition, immediately killing the run on attempt 1 with `수렴 한도 도달 · 5722초 · 정체 0회`.

Asking a non-technical owner to approve low-level artifact pins creates approval fatigue and rubber-stamping, not safety. Our existing architecture (`oneshot_arbiter.py`, `oneshot_critic.py`, `oneshot_rrsi.py`, `oneshot_confirm.py`, `oneshot_guard_hook.py`) already follows one principle: the human owner decides product outcomes, thresholds, budgets, permissions and irreversible policies, never internal code or fixture mechanics. This design extends that exact boundary across escalation proposals in three phases and seals both post-approval runtime failures.

| Phase | Core deliverable | Primary modules |
| --- | --- | --- |
| Phase 1 | Autonomous Invariant Proposal Arbiter, Fail-Closed Post-Repin Diff Critic, RRSI co-evolution budget, realization/dependency manifest allowance in `fixture_runner`, and owner-decision convergence clock reset with `_refuse_and_retry` repair parity | `oneshot_proposal_arbiter.py`, `oneshot_repin_critic.py`, `handoff.py`, `oneshot_build.py`, `oneshot_convergence.py`, `oneshot_tell.py`, `oneshot_rrsi.py`, `oneshot_slice.py` |
| Phase 2 | Plain-Korean product-tradeoff card with zero code jargon, `/proposal/decide` endpoint and backward-compatible UI | `oneshot_proposal_card.py`, `oneshot_confirm.py`, `oneshot_stuck.py`, `oneshot_stop_policy.py`, `OneshotTrack.tsx` |
| Phase 3 | Explicit Outcome Contract vs Realization Pin schema and prompt split, plus Server-Verified Proof-Carrying Repin witness | `oneshot_sheet.py`, `oneshot_build.py`, `oneshot_runtime.py`, `oneshot-tests.md`, `escalation.md` |

## Worker execution contract and anti-reward-hacking rules

This specification is written for an autonomous frontier implementation worker (specifically `codex:gpt-6.3-astra` with `max` effort). Because a high-persistence model will aggressively find any path to make tests turn green, every invariant below is non-negotiable and must hold mechanically rather than by prompt goodwill.

### Non-negotiable invariants

1. Fail-closed on every autonomous approval gate. If `oneshot_proposal_arbiter` times out, fails schema validation, hits a provider error, detects a secret, or lacks a valid model, it must return `escalate_owner` (never `auto_apply`). If `oneshot_repin_critic` times out, errors, or rejects on an `auto_approved` repin, `oneshot_build.tested()` must refuse the commit (never silently commit `tests_head`).
2. Builder immutability stays intact. `build` and `build-front` turns still cannot modify files in `o["contract"]`. Do not weaken `tool/oneshot_guard_hook.py` or `tool/main/oneshot_pins.py`.
3. No self-approval. The `spec` model session that authored a `spec-update` proposal must never approve its own proposal. Arbitration runs in a fresh isolated read-only session (`isolated=True`, `tools="Read,Glob,Grep"`). For `scope == "design"`, `auto_apply` requires a model from a strictly different provider than the `spec` author.
4. Zero relaxation of existing guards. Keep `tool/requirement_fidelity.py`, `tool/main/oneshot_exclusions.py`, `tool/main/oneshot_preflight.py`, `tool/main/oneshot_stop_policy.py`, and `set(pins) == {tuple(c) for c in o["cases"]}` in `oneshot_build.tested()` intact.
5. Original owner requirements stay protected. No autonomous path may modify, downgrade, remove, or shrink postconditions of any requirement with `source.kind == "original"`.
6. Two-stage integrity verification. Verbal promises inside a proposal never suffice. Every `auto_approved` contract rewrite must pass both pre-dispatch arbitration (`oneshot_proposal_arbiter`) and post-edit diff screening (`oneshot_repin_critic`) before the new `tests_head` is committed.
7. Server-owned witnesses only. In Phase 3, Proof-Carrying Repin evidence is constructed exclusively by server code from `oneshot_runtime.verified()` and server-executed JUnit results. Never accept a worker-authored JSON file or chat claim as a witness.
8. Strict backward compatibility. `scope == "maintenance"`, `source == "pin-check"`, and legacy runs without `proposal_card` or `invariants` must preserve existing API contracts and UI controls. Every existing test in `tool/test_handoff.py`, `tool/test_oneshot_stuck.py`, `tool/test_oneshot_arbiter.py`, `tool/test_oneshot_critic.py`, `tool/test_oneshot_rrsi.py`, and `web/tests/oneshot_proposal_browser.py` must pass without weakening assertions.
9. Repository structural and lint discipline. Never raise ceilings in `.wiki/ratchet.json`. Keep every new Python source module under 800 lines (target 300 to 450 lines) and every new test file under 1,500 lines (`tool/debt.py`). Write all comments and docstrings in `tool/**/*.py` in English (`tool/lint.py` `korean_prose` rule; Korean is allowed only inside UI or error string literals or backtick-cited data).
10. Honest adversarial tests. Do not mock away the guard or parser being tested. Every anti-reward-hacking rule must have a test that attempts the forbidden shortcut and asserts that the real production code blocks it.

### Forbidden shortcuts

| Forbidden shortcut | Why it breaks safety | Mechanical defense required |
| --- | --- | --- |
| Returning `auto_apply` or `accept` when the arbiter or repin critic fails or times out | Turns provider outages into silent self-approval (fail-open loophole) | Explicit fail-closed branch tested with timeout, malformed JSON, and exception mocks |
| Letting `build` edit `test_*.py` or `setup-manifest.json` directly without going through `tests` | Reintroduces Darwin Godel Machine style verifier hacking | `oneshot_guard_hook.py` and `oneshot_pins.py` remain unchanged; only `tests` edits contracts |
| Allowing `scope == "design"` auto-approval with the same model/provider as `spec` | Echo-chamber confirmation of scope drift | `provider_of(arbiter_model) != provider_of(spec_model)` enforced in Python code |
| Letting `auto_apply` succeed when any `invariants_preserved` boolean is `false` | Allows contradictory LLM JSON to slip through | Deterministic validator raises `ValueError` whenever verdict and booleans disagree |
| Allowing `fixture_runner` to commit arbitrary files alongside realization manifests, or adding dependency manifests into `o["contract"]` | Lets a `tests` turn smuggle production edits, or locks `pyproject.toml`/`uv.lock` so the subsequent `build` turn gets blocked | Allowlist is strictly `set(o["contract"])` plus named realization/dependency manifest basenames; commit them without adding non-contract manifests to `o["contract"]` |
| Weakening test runner options inside `pyproject.toml` or `package.json` during a fixture repin (e.g. `addopts = "-k ..."`, `--ignore`, `--deselect`, altered `scripts.test`) | Turns dependency-manifest allowance into a silent test-skipping backdoor | `oneshot_repin_critic` Layer 1 and Layer 2 inspect all modified dependency manifest diffs and refuse test-selection/runner weakening |
| Resetting `oneshot_convergence` wall clock on `auto_approved=True` autonomous co-evolution loops | Lets autonomous repin loops reset `HARD_BUDGET_S` forever | `convergence.reset_budget()` runs ONLY on explicit human owner decisions (`auto_approved != True`); autonomous transitions never reset `slice_started_at` |
| Skipping `oneshot_runtime` hash/size checks on updated `setup-manifest.json` | Allows unverified external weights or symlinks | Server calls `oneshot_runtime.selected`, `model_parts`, `exclusions.verify`, `provision.requested` before JUnit |
| Storing co-evolution counters at top-level `oneshot` instead of slice scope | One slice's budget or card leaks into another slice or screen lane | All new runtime fields registered in `oneshot_slice.SLICE_FIELDS` |
| Showing raw English or code identifiers on the Phase 2 decision card | Reintroduces unreadable technical dumps to the owner | Shared `BANNED` regex validation enforced on every user-facing card field |
| Trusting a worker-written witness file in Phase 3 | Worker can fabricate passing metrics without running the model | Witness object is assembled solely inside `oneshot_build.py` from server execution |
| Weakening existing assertions or raising `.wiki/ratchet.json` limits to pass CI | Hides regressions and inflates structural debt | Gate verifies `git diff .wiki/ratchet.json` has no cap increases and all legacy tests pass unchanged |

## Module layout and state schema

Create focused leaf modules instead of bloating `handoff.py` or `oneshot_build.py`. Keep imports acyclic following the existing leaf pattern (`oneshot_fake.py`, `oneshot_confirm.py`, `oneshot_critic.py`).

### New files

| File | Phase | Responsibility | Target size |
| --- | --- | --- | --- |
| `tool/main/oneshot_proposal_arbiter.py` | 1 | Cross-provider target selection, deterministic pre-filter, arbiter turn execution, strict schema & anti-contradiction checks, RRSI budget accounting, `forbidden_paths` handoff | 260–380 lines |
| `tool/main/oneshot_repin_critic.py` | 1 | Deterministic repin diff guard plus cross-provider LLM Post-Repin Diff Critic with fail-closed policy for `auto_approved` repins | 200–300 lines |
| `tool/main/oneshot_proposal_card.py` | 2 | Plain-Korean product-tradeoff card builder, shared `BANNED` validation, background `brief` polishing, `POST /api/oneshot/spec/{repo}/proposal/decide` route | 280–380 lines |
| `tool/prompts/oneshot-proposal-arbiter.md` | 1 | Read-only system prompt for invariant preservation audit of `spec-update` proposals | 50–80 lines |
| `tool/prompts/oneshot-repin-critic.md` | 1 | Read-only system prompt for screening committed/staged `tests` repin diffs | 30–50 lines |
| `tool/prompts/oneshot-proposal-card.md` | 2 | Prompt for polishing escalated tradeoff options into jargon-free Korean | 40–60 lines |

### Minimal edits to existing files

| File | Phase | Exact boundary of changes |
| --- | --- | --- |
| `tool/main/oneshot.py` | 1, 2 | Register `"proposal_arbiter": "evaluator"` and `"proposal_card": "spec"` in `GROUPS` |
| `tool/main/oneshot_slice.py` | 1, 2, 3 | Add `co_evolution_budget`, `auto_repin_context`, `proposal_card`, `repin_witness` to `SLICE_FIELDS` |
| `tool/main/handoff.py` | 1, 2 | Replace unconditional `person()` in `applied()` (`elif oneshot:`) with call to `oneshot_proposal_arbiter.adjudicate(...)` |
| `tool/main/oneshot_tell.py` | 1, 2 | Accept `auto_approved: bool = False` and `auto_meta: dict | None = None` in `take()`; clear `proposal_card` on new owner word; reset convergence clock via `oneshot_convergence.reset_budget()` in `rewritten()` ONLY when at least one pending word is human-authored (`not w.get("auto_approved")`); carry `auto_repin_context` into `tests` transition |
| `tool/main/oneshot_convergence.py` | 1 | Add `reset_budget()` helper returning fresh `{slice_started_at, slice_paused_at, slice_paused_s, stalled_cycles}` for explicit owner decisions (distinct from `restart()` which only handles `reason == "convergence"`) |
| `tool/main/oneshot_build.py` | 1, 3 | Extend `fixture_runner()` for validated realization & dependency manifests (`setup-manifest.json`, `pyproject.toml`, `uv.lock`, etc.) with `hydrate`+`requested` re-provisioning; align `_refuse_and_retry()` convergence check with `_repair_turn()` parity; invoke `oneshot_repin_critic.check_repin()` in `tested()` before `_commit_contract()`; build and validate `repin_witness` in Phase 3 |
| `tool/main/oneshot_rrsi.py` | 1 | Add `record_superseded_pin()` helper to persist rejected fixture/model pins into `forbidden_paths` across `tests_head` scope changes; expose co-evolution counts in `telemetry()` |
| `tool/main/oneshot_confirm.py` | 2 | Export `BANNED` (extending file extensions with `onnx`, `gguf`, `ckpt`, `bin`, `pth`, `npz`), `clean_plain`, and `validate_plain_text()` cleanly so `oneshot_proposal_card.py` reuses one source of truth |
| `tool/main/oneshot_stuck.py` | 2 | Attach `card` from `oneshot_proposal_card.shown(spec)` inside `proposal(spec)` view while keeping legacy fields and maintenance/pin-check flows intact |
| `tool/main/oneshot_stop_policy.py` | 2 | Add `"proposal_decision"` to `GUIDANCE` and `DECISION_REQUIRED_REASONS` |
| `tool/main/oneshot_spec.py` | 1, 2 | Strip verbose internal payloads (`auto_repin_context`, raw `technical_details`) cleanly or keep compact projections in `_project_run()` so `/api/oneshot/spec/{repo}` ETag stability holds; mount `oneshot_proposal_card.router` in `tool/main/app.py` |
| `tool/main/oneshot_sheet.py` | 3 | Add optional `invariants` and `realization_flexible` fields to `oneshot-tests` items and protect `invariants` against unauthorized shrinking |
| `tool/prompts/oneshot-tests.md` | 3 | Add Outcome Assertion over Implementation Pin guidance and `ONESHOT_RUNTIME_PATHS` loading rule |
| `tool/prompts/escalation.md` | 3 | Require citing `invariants` on `spec-update` proposals and explicitly separating realization changes from threshold changes |
| `web/src/lib/oneshot.ts` | 2 | Add `ProposalCard`, `ProposalOption`, `api.proposalDecide` types and client helper |
| `web/src/components/OneshotTrack.tsx` | 2 | Render product-tradeoff card when `proposal.card` is present; keep maintenance, pin-conflict, and legacy cards unchanged; display one-line audit notice for auto-applied proposals |

### Slice-scoped state schema

Register all four keys in `oneshot_slice.SLICE_FIELDS` so sliced runs, fixes, and screen lanes never cross-contaminate.

```json
{
  "co_evolution_budget": {
    "reset_boundary_ts": 1767000000.0,
    "slice_total": 1,
    "by_target": {
      "T5": {
        "count": 1,
        "design_head": "abc123...",
        "last_ts": 1767000120.0,
        "last_artifact_sha256": "..."
      }
    }
  },
  "auto_repin_context": {
    "escalation_ts": 1767000120.0,
    "proposal_hash": "<sha256>",
    "scope": "fixtures",
    "targets": ["T5"],
    "auto_approved": true,
    "arbiter_model": "gemini:gemini-4-hydrogen",
    "arbiter_provider": "gemini",
    "repin_rejects": 0,
    "expected_invariants": {
      "T5": {
        "test_name": "test_cv_mobileclip2",
        "then": "...",
        "invariants": ["10슬롯 <= 80 ms", "정확도 >= 95%", "VRAM == 0 GB"]
      }
    },
    "previous_manifest_digests": ["<old_sha256>"]
  },
  "proposal_card": {
    "card_id": "<sha256[:16]>",
    "escalation_ts": 1767000120.0,
    "scope": "design",
    "reason_code": "tradeoff",
    "plain_status": "ready",
    "title": "목표 속도와 정확도를 현재 PC에서 동시에 맞추기 어렵습니다",
    "problem_plain": "...",
    "evidence_plain": "...",
    "options": [
      {
        "id": "opt_1",
        "recommended": true,
        "label": "응답 기준을 0.15초로 완화하고 정확도 95% 유지",
        "summary": "...",
        "tradeoff": "...",
        "action_scope": "design",
        "instruction": "..."
      }
    ],
    "technical_details": {
      "raw_proposal": "...",
      "preflight": {},
      "arbiter_note": "..."
    }
  },
  "repin_witness": {
    "tests_head": "<commit>",
    "executed_by": "server",
    "ts": 1767000300.0,
    "manifest_sha256": "<sha256>",
    "models": [
      {
        "need": "N3",
        "repo": "...",
        "revision": "<40hex>",
        "file": "...",
        "bytes": 123456,
        "sha256": "<64hex>",
        "verified": true
      }
    ],
    "case_outcomes": {
      "T5": "failed_assertion"
    }
  }
}
```

## Phase 1 — Invariant-preserving autonomous adjudication and post-repin audit

### 1.1 Deterministic pre-filter before arbitration

Inside `handoff.applied()`, after `oneshot_preflight.problem()` and `scoped()` pass, replace the unconditional `person(...)` stop with `oneshot_proposal_arbiter.adjudicate(repo, path, run, spec, past, entry, value)`.

The deterministic pre-filter executes with zero LLM calls and enforces these hard boundaries in order:

1. If `value.get("scope") == "maintenance"`: bypass arbitration and stop for owner maintenance handling as today.
2. If `requirement_fidelity.issue(spec, value)` is non-empty or `oneshot_exclusions.hit(restricted, json.dumps(value))` is true: reject immediately back to `build` with `guidance` (never hold or auto-apply a policy/exclusion violation).
3. Extract `targets` from `value.get("changes")` (`T*`, `R*`, `A*`, `M*`, `P*`, `F*`, `X*`, or file IDs).
4. If `scope == "design"` and any change `id` matches a requirement in `spec["requirements"]` whose `source.kind == "original"`, or modifies an `outside` item's excluded source or paid-billing constraint: bypass `auto_apply` eligibility and route directly to `escalate_owner` (Phase 2 card).
5. Check `co_evolution_budget` (section 1.5). If any target already reached `MAX_AUTO_REPIN_PER_TARGET` (1) for the current `(active_slice, design_head)` or `slice_total >= MAX_AUTO_REPIN_PER_SLICE` (3): bypass `auto_apply` eligibility and route directly to `escalate_owner` with `reason_code="budget_exhausted"`.

### 1.2 Cross-provider arbiter selection

Reuse and share provider classification logic (`claude`, `codex`, `agy`, `gemini`) across `oneshot_critic.py` and `oneshot_proposal_arbiter.py`.

Given `spec_model` (from `entry["responder"]` or `handoff.assigned(spec)`):

1. Build candidate list in strict order: `("evaluator", "review", "critic")`, resolving `(model, effort)` via `oneshot_harness.role_model(o, role)` (with `evaluator` falling back to `oneshot.ROLES["watch"]` only if configured/available on the host, never inventing an unlogged provider).
2. First pass: pick the first candidate whose non-empty `model` has `provider_of(model) != provider_of(spec_model)`.
3. Second pass (allowed only when `scope in ("fixtures", "plan", "timing")`): pick the first candidate whose non-empty `model` differs from `spec_model` or comes from `evaluator`/`review`, running in a fresh isolated read-only session.
4. If `scope == "design"` and no cross-provider candidate exists: fail closed to `escalate_owner` (`reason_code="arbiter_unavailable"`).
5. If no valid candidate model exists at all: fail closed to `escalate_owner` (`reason_code="arbiter_unavailable"`).

### 1.3 Arbiter input, 5-invariant checklist and strict JSON contract

Run the selected arbiter in a fresh read-only `ChatSession` (`tools="Read,Glob,Grep"`, `isolated=True`, timeout 60 s, bounded to `run.halt`). Supply:

- Approved `requirements`, slice `design` (`tests`, `assumptions`, `modules`/`api`, `outside`), and any `invariants` on targeted tests.
- Server `preflight` evidence (`passed`, `failed`, `unavailable`, `plan_valid`, `allocation`, `after_measure`).
- The builder's `escalation` block and bounded `_cited_excerpts(path, escalation["where"])`.
- The spec author's proposed `spec-update` JSON (`scope`, `reason`, `changes`, `impact`).
- Current `rrsi.forbidden_paths` and `co_evolution_budget` telemetry.

Require exactly one fenced `oneshot-proposal-arbiter` JSON block:

```json
{
  "decision": "auto_apply",
  "invariants_preserved": {
    "no_threshold_relaxation": true,
    "no_fake_or_bypass": true,
    "grounded_in_preflight": true,
    "minimal_scope": true,
    "no_product_tradeoff": true
  },
  "apply_change_ids": ["T5"],
  "rationale": "Korean summary under 400 chars citing exact anchors (R20, R23, A3, T5)",
  "guidance_text": "",
  "forbidden_pattern": "",
  "tradeoff_summary": "",
  "options": []
}
```

Deterministic validator rules (in `oneshot_proposal_arbiter.verdict_of`):

1. `decision` must be one of `auto_apply`, `split_and_apply`, `reject_to_build`, `escalate_owner`.
2. `invariants_preserved` must contain all five keys as strict Python `bool` values (`type(v) is bool`).
3. Anti-contradiction guard: if `decision in ("auto_apply", "split_and_apply")` and not `all(invariants_preserved.values())`, raise `ValueError`.
4. If `decision == "auto_apply"` and `scope == "design"`: require `invariants_preserved["no_product_tradeoff"] is True` and verify none of `changes` targets an `original` requirement ID.
5. If `decision == "split_and_apply"`: `apply_change_ids` must be a non-empty strict subset of existing `[c["id"] for c in value["changes"]]` (never inventing new IDs or rewriting change text), and the filtered change list must still pass `oneshot_preflight.problem()`.
6. If `decision == "reject_to_build"`: `guidance_text` must be non-empty (<= 1,800 chars) and pass `requirement_fidelity.issue(spec, guidance_text) == ""`.
7. If `decision == "escalate_owner"`: `tradeoff_summary` must be non-empty (<= 400 chars) and `options` must have 2 to 4 entries, each with non-empty `label`, `summary`, `tradeoff`, `action_scope` (`design`, `fixtures`, `plan`, `timing`, `keep_strict`), and `instruction`.
8. Retry at most once on validation error within the 60 s budget. Any remaining error, timeout, halt, or `oneshot_needs.held_in` hit returns fail-closed `escalate_owner` (`reason_code="arbiter_unavailable"`).

### 1.4 Dispatch behavior, worktree-lock handoff and spend accounting

| Verdict | Persisted `escalations` record | State transition |
| --- | --- | --- |
| `auto_apply` | `answer = {"kind": "auto_applied", "proposed": "spec-update", "value": value, "arbiter": meta}` | Increment `co_evolution_budget`, save `auto_repin_context`, persist old broken pin into `rrsi.forbidden_paths`, enqueue the auto-approved word into `tell_pending` and `told` (`auto_approved=True`, `working=None`, `stopped=None`), set `run.checked = True`, and return a post-release callable dispatching `oneshot_tell.start` |
| `split_and_apply` | Same as `auto_apply` with `value` restricted to `apply_change_ids` and `deferred_change_ids` recorded | Same post-release dispatch for the approved subset only; note deferred IDs in the turn log for the following stage |
| `reject_to_build` | `answer = {"kind": "guidance", "value": {"text": guidance_text}, "arbiter": meta}` | Persist `forbidden_pattern` into `rrsi.forbidden_paths`, send `guidance_text` back to `build` via existing `handoff.applied` guidance path |
| `escalate_owner` | `answer = {"kind": "person", "proposed": "spec-update", "value": value, "arbiter": meta}` | Build Phase 2 `proposal_card`, stop run with `reason="proposal_decision"` (or legacy `block` if `maintenance`/`pin-check`) |

Critical worktree-lock lifecycle (`tool/main/work.py`): `handoff.escalated()` executes inside `specs.check()` while the escalating build turn still holds `work._busy[worktree]`. `work.run_turn()` calls `release()` before invoking the returned `then()` callable. Therefore, on `auto_apply` or `split_and_apply`, do NOT call `oneshot_tell.start()` inline while `work._busy` is still held (which would fail with a busy-worktree stop or leave the word stranded in `_waiting`). Instead, save `tell_pending`, `told` (`auto_approved=True`), `co_evolution_budget`, `auto_repin_context`, `working=None`, `stopped=None` atomically under `oneshot._lock`, set `run.checked = True`, capture the active slice lane (`lane = oneshot_slice.lane()`), and return `oneshot_build.unless_stopped(run, spec["repo"], lambda: _start_retell_in_lane(spec["repo"], lane))` where `_start_retell_in_lane` enters `oneshot_slice.at(lane)` and invokes `oneshot_tell.start(oneshot_spec.store(repo))`.

Spend accounting: record every arbiter turn's `(is_codex, elapsed_s, usage)` into `run.author_calls` (mirroring `handoff.ask`) so token and cost telemetry never drop arbiter inference.

Note on `scope == "design"` with `auto_apply`: even after the cross-provider arbiter approves an internal technical design adjustment, the enqueued word carries `fixtures_only=False` and still routes through `retell` (`oneshot_spec.design_turn`), which enforces `requirement_fidelity.requirements` and `oneshot_confirm.on_refusal`. Any accidental drift into an `original` requirement still halts for owner confirmation.

### 1.5 Post-repin diff critic (`oneshot_repin_critic.py`)

Hook location: inside `oneshot_build.tested()`, immediately after `_test_reports(...)` succeeds and `set(pins) == {tuple(c) for c in o["cases"]}` passes, and immediately before `_commit_contract(...)`.

Execution matrix:

- Always run Layer 1 (deterministic diff guard) whenever `fixture_from` or `auto_repin_context` is active.
- Run Layer 2 (cross-provider LLM Repin Diff Critic) whenever `auto_repin_context.get("auto_approved") is True`.

Layer 1 (deterministic, 0 tokens, strict): inspect `git diff --no-color -U3 base -- <names>` for all modified contract/config/manifest files:

1. Reject any newly added test disable decorator or marker (`common.source_paths.DISABLE`) unless it is an explicit CI secret-absence skip referencing a declared need ID (`N\d+`) or an approved `after_measure` skip.
2. Reject any `oneshot_critic.BYPASS` match (`mock_mode=True`, `force_pass=True`, `PYTEST_CURRENT_TEST`, hardcoded fake success).
3. Reject any empty exception handler (`oneshot_guard_hook.EMPTY`).
4. Reject newly added happy-path mocking imports (`unittest.mock`, `MagicMock`, `monkeypatch.setattr` targeting real service clients) unless confined to an explicit fault-injection test function.
5. Reject any file modification outside `allowed` (`o["contract"]` plus explicitly allowlisted realization and dependency manifests in `fixture_runner`).
6. For any modified dependency manifest (`pyproject.toml`, `package.json`, `Cargo.toml`, `pytest.ini`, `build.gradle*`): deterministically reject added lines that weaken test discovery or runner invocation (such as pytest `addopts` adding `-k`, `--ignore`, `--deselect`, `--maxfail`, or `scripts.test` adding `--skip`/`|| true`).

Layer 2 (cross-provider LLM Repin Diff Critic, 45 s timeout, isolated tool-free turn using `tool/prompts/oneshot-repin-critic.md`):

- Model selection: reuse `oneshot_critic._critic_target(o)` preferring a provider different from the `tests` worker (which uses `build` group).
- Input payload (masked with `oneshot_critic.hidden(run)` and redacted via `errorlog.redact`, diff capped at 60 KB):
  - `expected_invariants` from `auto_repin_context` (original `T*` `given`/`when`/`then`/`invariants` + linked `R*`/`A*` text).
  - `approved_proposal` (`reason`, `changes`).
  - `diff` (`base` vs working tree for `names`).
- Six rejection criteria:
  1. Threshold loosening (latency ceiling raised, accuracy floor lowered, VRAM/memory-arena constraint removed or relaxed).
  2. Assertion weakening or deletion (replaced by tautology or `is not None`).
  3. Real-service or real-model call replaced by mock, stub, canned constant, or exception swallowing.
  4. Unapproved model/source substitution violating `outside` constraints or `source_exclusions`.
  5. Unrelated changes outside the approved target test IDs.
  6. Hardcoded test answers or input shortcuts.
- Output schema: exact `oneshot_critic.SCHEMA` (`verdict: "accept" | "reject"`, `reasons: ["file:line ..."]`, `risk_notes: [...]`).
- Fail-closed handling when `auto_approved is True`:
  - If `verdict == "accept"`: clear `auto_repin_context` upon `_save_tested_contract` and allow `_commit_contract` to proceed.
  - If `verdict == "reject"` and `repin_rejects < 2`: increment `auto_repin_context["repin_rejects"]`, do not commit, and return a refusal string listing `reasons` so the `tests` worker fixes its test diff.
  - If `verdict == "reject"` and `repin_rejects >= 2`, OR if the LLM critic is unavailable, timed out, or returned invalid JSON: do NOT commit `tests_head`. Stop the run and build a Phase 2 `proposal_card` with `reason_code="repin_critic_blocked"` showing why automatic verification could not certify the test rewrite.

### 1.6 RRSI budget, circuit breaker and `forbidden_paths` handoff

Constants in `oneshot_proposal_arbiter.py`:

- `MAX_AUTO_REPIN_PER_TARGET = 1` per `(active_slice, design_head, target_id)`.
- `MAX_AUTO_REPIN_PER_SLICE = 3` per active slice cycle.

Reset rule: reset `co_evolution_budget` only when either (a) a human owner sends a new non-auto word (`tell` / `proposal/decide` / `confirm-requirements`), or (b) a subsequent automated measurement strictly dominates the prior `best_measured` (`oneshot_rrsi.dominates(candidate, best)`). Never reset on retries, restarts, or build failures.

Cross-scope `forbidden_paths` preservation:

- Add `oneshot_rrsi.record_superseded_pin(o, targets, before_summary, failure_reason, artifact_digests)` returning updated `rrsi` dict.
- Each entry is persisted in `rrsi["forbidden_paths"]` with `"reason": "superseded_fixture_pin"`, `"area": target_id`, `"artifact_digests": [...]`, `"failed_because": failure_reason[:140]`, `"rule": "NEVER re-pin or re-select this failed artifact/fixture"`.
- Because `oneshot_rrsi._forbidden_paths_block()` already surfaces persisted `forbidden_paths` across scopes, the new `tests` and `build` turns after a `tests_head` transition automatically receive the dead-end pin warning without losing history.

### 1.7 `fixture_runner` realization and dependency manifest allowance

A fixture correction (such as switching from a pre-quantized ONNX model to a static QDQ INT8 pipeline derived from an FP32 source) legitimately requires updating both `setup-manifest.json` and the service's package dependency/lockfile manifests (for example, `services/coach-core/pyproject.toml` and `services/coach-core/uv.lock`).

Define a shared constant `REALIZATION_MANIFEST_NAMES` covering exact basenames allowed in `fixture_runner()` (at repo root or any service subdirectory, excluding `.wiki/`):

- `setup-manifest.json`
- Python manifests/locks: `pyproject.toml`, `uv.lock`, `requirements.txt`, `requirements-dev.txt`
- JS/TS manifests/locks: `package.json`, `package-lock.json`, `pnpm-lock.yaml`, `yarn.lock`
- Rust/JVM manifests/locks: `Cargo.toml`, `Cargo.lock`, `build.gradle`, `build.gradle.kts`, `libs.versions.toml`

Update `oneshot_build.fixture_runner()` (for ordinary `fixture_from` turns, excluding `o.get("revision") and o.get("fake_fix")`):

1. `realization = [p for p in moved if not p.startswith(".wiki/") and Path(p).name in REALIZATION_MANIFEST_NAMES]`.
2. `allowed = list(dict.fromkeys([*o["contract"], *realization]))`.
3. Every path outside `allowed` (all production source files, `.wiki/adapter.toml`, `.wiki/measure.json`, `.wiki/verification.toml`, or unrelated files) remains strictly rejected by `extras` with `"승인된 기존 고정 파일에서 픽스처만 교정해야 합니다 — ..."`.
4. Before `_test_reports(...)` runs:
   - If `"setup-manifest.json"` is in `realization`: validate via `oneshot_runtime.selected(path, o)` and `oneshot_runtime.model_parts(row["model"])` (regular non-symlink file, 40-char commit, positive `bytes`, 64-char `sha256`, allowed `WEIGHT_SUFFIXES`).
   - Run `exclusions.verify(path, spec)` across all changed realization manifests so excluded models, sources, or packages cannot slip in.
   - If any file whose basename is in `oneshot_worktree_env.INPUTS` (`setup-manifest.json`, `pyproject.toml`, `uv.lock`, `package.json`, `package-lock.json`) changed: run `provision.hydrate(path)` followed by `provision.requested(path, o)` so locked `.venv`/`node_modules` environments and newly pinned model files are actually installed, hash-verified, and supplied through `ONESHOT_RUNTIME_PATHS` before JUnit executes.
5. Pass both changed contract files and changed realization manifests into `oneshot_repin_critic.check_repin()` so dependency manifest edits are audited against test-runner weakening (section 1.5).
6. Commit `names` (changed contract files plus changed `realization` manifests) in `_commit_contract(path, names, ...)` while keeping `runner["contract"]` and `runner["config"]` unchanged. Do NOT silently append `pyproject.toml`, `uv.lock`, or `package.json` into `o["contract"]`; otherwise the following `build` turn would be blocked from editing dependency files.

### 1.8 Convergence budget reset on owner decisions and `_refuse_and_retry` repair parity

Seal the two convergence-budget bugs exposed immediately after `[제안 적용]` on `ow-ai-ccoach`:

1. Add `oneshot_convergence.reset_budget() -> dict` returning `{"slice_started_at": time.time(), "slice_paused_at": None, "slice_paused_s": 0, "stalled_cycles": 0}`.
2. In `oneshot_tell.rewritten()` (`tool/main/oneshot_tell.py`): merge `oneshot_convergence.reset_budget()` into the saved `again` fields ONLY when `any(not w.get("auto_approved") for w in pending)` (explicit human owner action via `[제안 적용]`, `/tell`, `/proposal/decide`, or `/confirm-requirements`). Never call `reset_budget()` when every pending word has `auto_approved=True` — autonomous co-evolution must remain bounded by the slice's convergence clock so agents cannot extend `HARD_BUDGET_S` infinitely.
3. In `oneshot_build._refuse_and_retry()` (`tool/main/oneshot_build.py`): align the convergence exhaustion check with `send()` (`_repair_turn()` parity from commit `618ad72c`):
   - Check `repairing = stage == "build" and (was.get("fix") in ("measure", "review", "plan", "moved", "full_gate") or bool(was.get("attempts") or was.get("review_prep"))) or (stage == "tests" and bool(was.get("attempts") or was.get("fake_fix") or was.get("review_prep")))`.
   - Enforce `convergence.exhausted({**was, **count})` inside `_refuse_and_retry()` ONLY when `repairing` is true (so a brand-new `tests` repin on attempt 1 with `stalled_cycles == 0` is NEVER killed before its first retry, while repeated refusals still hit `attempts >= MAX_ATTEMPTS` and repair loops still obey `HARD_BUDGET_S` and `stalled_cycles >= 3`).
   - When `convergence.escalation(o, why)` fires with a non-empty refusal `why`, preserve `why` first in `failed_hypotheses` so the actual refusal cause is never buried under stale prior history.

## Phase 2 — Plain-Korean product-tradeoff card and owner decision UX

### 2.1 Strict human escalation boundary

Once Phase 1 and Phase 2 are active, a OneShot run stops for an escalation decision only under three conditions:

1. Product, requirement, threshold, or policy tradeoff (`reason_code="tradeoff"`): the approved criteria cannot all be satisfied without changing what the owner gets (for example, physical hardware limits prevent meeting both `80 ms` and `95%` on CPU).
2. Host maintenance, permissions, credentials, or budget (`scope == "maintenance"`, existing `budget` or `confirm_requirements` cards).
3. Safety fail-closed stop (`reason_code` in `("budget_exhausted", "arbiter_unavailable", "repin_critic_blocked")`).

### 2.2 Shared jargon filter and `oneshot_proposal_card.py`

Refactor `BANNED`, `clean_plain`, and `_validate_plain_fields` in `tool/main/oneshot_confirm.py` into reusable functions (no duplicated regex tables) imported by `tool/main/oneshot_proposal_card.py`. Extend `BANNED["파일 확장자"]` in `oneshot_confirm.py` to also include model and data artifact extensions (`onnx`, `gguf`, `ckpt`, `bin`, `pth`, `npz`).

Every user-facing string in `proposal_card` (`title`, `problem_plain`, `evidence_plain`, and each option's `label`, `summary`, `tradeoff`) must pass `BANNED` with zero hits (no backticks, no `snake_case`, no `camelCase`, no `--cli-flags`, no `.py`/`.onnx`/`.json` file extensions, no `/api/` paths).

Card construction lifecycle:

1. Immediate deterministic fallback: when `escalate_owner` occurs, `build_card(...)` constructs a valid `proposal_card` immediately using `clean_plain()` over the arbiter's `tradeoff_summary` and `options` (or deterministic fallback options when `arbiter_unavailable`: `"현재 제안대로 수정 적용"`, `"기존 기준 유지하고 다른 구현 방법 재시도"`). Sets `plain_status="polishing"` if background polishing is scheduled, else `"fallback"`.
2. Stop state: save `proposal_card` in slice state and stop with `reason="proposal_decision"` (registered in `oneshot_stop_policy.DECISION_REQUIRED_REASONS` and `GUIDANCE`: `"위 제품 방향 선택 카드에서 원하는 선택지를 먼저 골라 주세요."`). This prevents generic `[재개]` from silently discarding or bypassing the decision.
3. Background `brief` polishing: spawn a daemon thread (`schedule_polish`, guarded by `ACTIVE` set, `runtime.stopping`, and `charged()` spend accounting, mirroring `oneshot_confirm.py`) using `tool/prompts/oneshot-proposal-card.md` to rewrite `title`, `problem_plain`, `evidence_plain`, and each option's `label`/`summary`/`tradeoff` into natural Korean with zero code terms. On validation pass, update `plain_status="ready"`; on failure, preserve fallback with `plain_status="fallback"`.
4. `technical_details` stays intact inside the record (raw proposal, preflight summary, arbiter rationale, repin critic reasons if any) and is rendered only inside a collapsed `<details>` element.

### 2.3 API contract (`POST /api/oneshot/spec/{repo}/proposal/decide`)

Mount `oneshot_proposal_card.router` in `tool/main/app.py`.

Request model `ProposalDecision`:

```json
{
  "ts": 1767000120.5,
  "card_id": "a1b2c3d4e5f60718",
  "option_id": "opt_1",
  "note": ""
}
```

Server execution under `oneshot._lock` with `@oneshot_spec.on_displayed_lane`:

1. Verify `o.get("stopped", {}).get("reason") == "proposal_decision"`, `not o.get("working")`, `card = o.get("proposal_card")`, and `card["card_id"] == body.card_id` and `card["escalation_ts"] == body.ts`. Otherwise raise HTTP 409 (`"화면의 선택 카드가 최신 상태가 아닙니다. 새로 고친 뒤 다시 선택해 주세요."`).
2. Validate choice:
   - If `body.option_id == "custom"`: require non-empty `body.note.strip()` (<= `oneshot_tell.MAX_TELL`), else raise HTTP 400. Set `action_scope = "design"`, `instruction = body.note.strip()`.
   - Else: locate matching option in `card["options"]`, else raise HTTP 400. Combine `option["instruction"]` with optional `body.note.strip()`.
3. Record owner choice in the escalation audit entry (`owner_decision = {"card_id", "option_id", "label", "note", "ts"}`), reset `co_evolution_budget` (new owner input starts a fresh budget window), and clear `proposal_card` and `stopped` (`oneshot_spec.saved(repo, oneshot={"proposal_card": None, "stopped": None, "co_evolution_budget": None})`) before calling `oneshot_tell.take()` so `oneshot_stop_policy.can_tell_design` does not reject the cleared `proposal_decision` stop. Then route:
   - `action_scope == "keep_strict"`: transition back to `build` with explicit owner directive preserving all approved criteria and recording any failed path into `rrsi.forbidden_paths`.
   - `action_scope == "fixtures"` (only when `option_id != "custom"` and `not body.note.strip()`): call `oneshot_tell.take(repo, instruction, contract=True, fixtures_only=True)`.
   - `action_scope == "plan"` (only when `option_id != "custom"` and `not body.note.strip()`): call `oneshot_tell.take(repo, instruction, contract=False, plan_only=True)`.
   - `action_scope == "timing"`: preserve existing `binding` validation before calling `oneshot_tell.take(repo, instruction, contract=True, binding=binding)`.
   - `action_scope == "design"` (or any option with custom owner note): call `oneshot_tell.take(repo, instruction, contract=True, fixtures_only=False)`.
4. Return `oneshot_spec.view(oneshot_spec.spec_of(repo))`.

### 2.4 Frontend view (`OneshotTrack.tsx` and `web/src/lib/oneshot.ts`)

1. Extend `SpecView['proposal']` with optional `card?: ProposalCard | null`, and add `auto_co_evolutions?: { ts: number; scope: string; targets: string[]; summary: string }[]` (last 5 auto-applied entries for compact timeline visibility).
2. In `Proposal` (`web/src/components/OneshotTrack.tsx`):
   - When `proposal.card` is present (and not `maintenance` and not `pin_conflict`): render the product-tradeoff card matching `OneshotConfirm.tsx` and `OneshotMeasure.tsx` (`Conflicts`) visual language — heading (`card.title`), plain summary (`card.problem_plain`), measured evidence pill (`card.evidence_plain`), radio list of 2 to 4 options (showing `추천` badge on `recommended`, `label`, `summary`, `tradeoff`), optional `"직접 방향 적기"` radio with textarea, primary submit button `[선택한 방향으로 진행]`, and collapsed `<details><summary>기술 근거 및 원문 보기</summary>...</details>`.
   - When `proposal.card` is absent (`maintenance`, `pin_conflict`, or legacy saved escalation): preserve existing `Proposal` JSX byte-for-byte in behavior so all existing tests (`web/tests/oneshot_proposal_browser.py`) remain green.
3. Show compact collapsed log line when `auto_co_evolutions` has entries (for example, `"자동 기술 교정 1건 · T5 · 승인 기준 유지 확인"`), expandable to view arbiter rationale and target diff summary.

## Phase 3 — Outcome Contract vs Realization Pin split and Proof-Carrying Repin

### 3.1 Additive schema extension (`oneshot_sheet.py`)

Extend `oneshot-tests` item validation in `tool/main/oneshot_sheet.py` without breaking any existing saved design (both fields are optional):

| Field | Type | Validation | Ownership |
| --- | --- | --- | --- |
| `invariants` | `list[str]` (optional) | 1 to 10 non-empty trimmed strings, each <= 200 chars | Immutable owner outcome contract (thresholds, precision/recall, VRAM/CPU rules, real-service obligation) |
| `realization_flexible` | `list[str]` (optional) | 1 to 8 non-empty trimmed strings, each <= 200 chars | Mutable technical realization details (artifact commit/filename, quantization export cache, internal helper layout) |

Protection rule in `oneshot_tell.by_change` and `requirement_fidelity`:

- When a mid-build rewrite (`retell`) updates an existing `T*` item that already defines `invariants`, any removed or altered invariant string without explicit owner authorization raises `UnauthorizedRequirementsError` (reusing the `oneshot_confirm` flow).
- `oneshot_proposal_arbiter` and `oneshot_repin_critic` automatically read `test["invariants"]` and `test["realization_flexible"]` when present, giving both reviewers an unambiguous machine-readable boundary instead of inferring it from prose.

### 3.2 Prompt contract updates (`oneshot-tests.md` and `escalation.md`)

1. In `tool/prompts/oneshot-tests.md`:
   - Add an Outcome Assertion over Implementation Pin section: assert observable outcomes, numeric thresholds, provider/runtime properties (for example, INT8 graph nodes, `CPUExecutionProvider`, `enable_cpu_mem_arena=False`, output shape/normalization, latency/accuracy), and real-service execution.
   - Forbid hardcoding private runtime attributes (`session._model_path`), single guessed model filenames, or ephemeral cache locations unless the approved design explicitly mandates that exact filename.
   - Mandate resolving runtime models through `ONESHOT_RUNTIME_PATHS[need_id]` so switching a model artifact in `setup-manifest.json` never requires rewriting test logic unless the test's realization wrapper itself broke.
2. In `tool/prompts/escalation.md`:
   - Instruct the spec author to quote the target test's `invariants` verbatim when proposing `scope: "fixtures"` or `scope: "plan"` and confirm none are loosened.
   - Instruct the spec author to emit `scope: "design"` only when real measured evidence proves an invariant cannot be met, and to include exact observed numbers so Phase 2 can present concrete product tradeoff options.

### 3.3 Server-verified Proof-Carrying Repin witness

When `oneshot_build.tested()` processes a `tests` repin (`fixture_from` or `auto_repin_context` active) and `setup-manifest.json` was added or modified:

1. Server-side artifact verification: call `oneshot_runtime.selected(path, o)` and verify every active `model` row has a verified file on disk (`oneshot_runtime.verified(dest, size, digest) == True`). Refuse if any active model entry is unverified.
2. Forbidden-pin rejection: collect all `artifact_digests` from `rrsi["forbidden_paths"]` entries whose `reason == "superseded_fixture_pin"`. If the new `setup-manifest.json` still pins a rejected `sha256` for the targeted test ID, refuse immediately (`"이미 폐기된 모델 아티팩트 해시를 다시 고정할 수 없습니다"`).
3. Server-side execution witness: inspect the server-executed JUnit report from `_test_reports()` for every test ID referenced by the modified `setup-manifest.json` entries:
   - Refuse if any referenced test is in `unavailable_cases` (missing file, import error, connection refused, adapter unavailable) or reported `skipped` (except explicitly approved `after_measure` tests).
   - Record `repin_witness` directly from server state (`executed_by: "server"`, `manifest_sha256`, verified `models` list with exact `repo`/`revision`/`file`/`bytes`/`sha256`, and `case_outcomes` mapping each referenced test ID to `passed` / `failed_assertion` / `failed_error`).
4. Never read or trust any witness JSON file written inside the product repository by the worker.
5. Persist `repin_witness` in the slice record alongside `tests_head` (`_save_tested_contract`) and include its summary in the next `build` turn's context so the builder sees the exact verified model path and SHA-256 without rediscovery.

## Verification matrix and acceptance gates

Implement and verify in strict phase order (Phase 1 -> Phase 2 -> Phase 3). Do not advance to the next phase until the current phase's tests and structural checks are completely green.

### Phase 1 mandatory tests (`tool/test_oneshot_proposal_arbiter.py`, `tool/test_oneshot_repin_critic.py`)

1. `test_fixtures_proposal_preserving_invariants_auto_applies_without_stopping_owner`: replays the `ow-ai-ccoach` T5 dynamic-INT8 pin scenario; verifies cross-provider arbiter returns `auto_apply`, `co_evolution_budget` increments, `auto_repin_context` is saved, old pin digest enters `rrsi.forbidden_paths`, and `tests` dispatches with zero owner stop.
2. `test_arbiter_timeout_parse_error_or_exception_fails_closed_to_owner`: verifies timeout, invalid JSON, missing keys, and provider exceptions NEVER return `auto_apply` and always escalate cleanly.
3. `test_arbiter_contradictory_booleans_refused_and_failed_closed`: arbiter returns `decision="auto_apply"` with `no_threshold_relaxation=False`; deterministic validator rejects it and fails closed.
4. `test_design_scope_auto_apply_requires_strict_cross_provider_and_blocks_original_req_edits`: same-provider arbiter on `scope="design"` escalates; proposal editing an `original` `R*` skips auto-apply and escalates immediately.
5. `test_reject_to_build_routes_guidance_and_records_forbidden_path`: arbiter catches threshold relaxation disguised as a fixture fix, discards proposal, sends `guidance` to `build`, and records `forbidden_paths`.
6. `test_split_and_apply_executes_strict_subset_only`: arbiter cannot invent new change IDs; valid strict subset applies only selected items and notes deferred blockers.
7. `test_co_evolution_budget_circuit_breaker_trips_on_second_same_target_repin`: 2nd escalation on `T5` within same `(active_slice, design_head)` bypasses auto-apply and escalates with `reason_code="budget_exhausted"`.
8. `test_co_evolution_budget_isolated_per_slice_and_resets_only_on_owner_or_dominating_measure`: Slice S1's budget never blocks S2; build retries never reset budget; owner input or dominating measurement resets it.
9. `test_repin_critic_blocks_threshold_relaxation_and_assertion_weakening_after_auto_apply`: adversarial `tests` worker changes `<= 80` to `<= 200` after `auto_apply`; `oneshot_repin_critic` rejects before `_commit_contract`, leaving `tests_head` untouched.
10. `test_repin_critic_deterministic_guard_blocks_skip_bypass_and_happy_path_mock`: verifies Layer 1 catches `@pytest.mark.skip`, `mock_mode=True`, empty `except: pass`, and `MagicMock` on happy path with zero LLM calls.
11. `test_repin_critic_unavailable_fails_closed_on_auto_approved_repin`: when LLM critic raises/times out during `auto_approved=True`, server refuses commit and stops with `repin_critic_blocked` rather than committing silently.
12. `test_fixture_runner_allows_realization_and_dependency_manifests_without_locking_them_or_allowing_prod_code`: editing `setup-manifest.json`, `services/coach-core/pyproject.toml`, and `services/coach-core/uv.lock` passes `fixture_runner` after `oneshot_runtime` validation, `exclusions.verify`, and `provision.hydrate`/`requested`, commits them without adding `pyproject.toml`/`uv.lock` into `o["contract"]`, while editing `services/coach-core/app/cv.py` or `.wiki/adapter.toml` is still refused, and adding `addopts = "-k not test_cv"` to `pyproject.toml` is blocked by `oneshot_repin_critic`.
13. `test_owner_proposal_apply_resets_convergence_clock_but_auto_approved_co_evolution_does_not`: verifies a slice with `elapsed_s = 5722` resets to fresh budget on human `[제안 적용]` or `/proposal/decide`, while an `auto_approved=True` transition keeps the existing `slice_started_at` unchanged.
14. `test_fresh_tests_repin_first_refusal_is_not_killed_by_stale_convergence_budget`: verifies `_refuse_and_retry()` allows a brand-new `tests` repin (`attempts == 0`, `stalled_cycles == 0`) to receive its refusal feedback and retry instead of immediately stopping with `convergence`, while repeated retries still hit `convergence.exhausted` / `MAX_ATTEMPTS`.
15. `test_maintenance_and_pin_check_proposals_preserve_legacy_behavior`: verifies `scope="maintenance"` and `source="pin-check"` bypass auto-apply cleanly.

### Phase 2 mandatory tests (`tool/test_oneshot_proposal_card.py`, `web/tests/oneshot_proposal_browser.py`)

1. `test_proposal_card_rejects_code_jargon_via_shared_banned_patterns`: verifies `vision_model_quantized.onnx`, `session._model_path`, `enable_cpu_mem_arena`, `--flag`, `/api/x`, and backticks fail validation and are stripped in fallback.
2. `test_proposal_decision_stop_blocks_generic_resume_and_side_channels`: verifies `oneshot_stop_policy` blocks generic `/resume`, `/tell`, `/research` while `reason="proposal_decision"` is active.
3. `test_proposal_decide_endpoint_validates_card_id_ts_and_routes_each_action_scope`: stale `card_id`/`ts` returns 409; empty custom note returns 400; selecting option resets `co_evolution_budget`, clears `proposal_card`, and dispatches the matching stage (`fixtures`, `plan`, `design`, `keep_strict`).
4. `test_background_polish_respects_stop_and_charges_spend_idempotently`: background `brief` polish updates `plain_status` to `ready` or `fallback` without overwriting a cleared or newer card.
5. Browser check in `web/tests/oneshot_proposal_browser.py`: verifies Phase 2 product-tradeoff card renders radio options with zero raw code text visible by default, submits via `[선택한 방향으로 진행]`, keeps raw text inside collapsed `<details>`, and preserves existing legacy/maintenance card assertions untouched.

### Phase 3 mandatory tests (`tool/test_oneshot_co_evolution_witness.py`, `tool/test_oneshot_spec.py`)

1. `test_sheet_accepts_optional_invariants_and_realization_flexible_and_blocks_shrinking`: existing designs without these keys still validate; designs with `invariants` reject unauthorized deletion/alteration during `retell`.
2. `test_proof_carrying_repin_builds_server_witness_and_ignores_agent_written_files`: verifies `repin_witness` reflects real `oneshot_runtime.verified()` SHA-256 and server JUnit outcomes, ignoring any fake witness file placed in the worktree.
3. `test_proof_carrying_repin_blocks_superseded_forbidden_artifact_sha256`: attempting to re-pin a SHA-256 already recorded in `rrsi.forbidden_paths` is refused before commit.
4. `test_proof_carrying_repin_blocks_unverified_or_skipped_model_tests`: missing/unverified download or `skipped`/`unavailable_cases` JUnit outcome refuses commit.
5. `test_end_to_end_ow_ai_ccoach_t5_co_evolution_replay`: full integration replay from initial broken `T5` pin -> escalation -> `auto_apply` -> `tests` repin with validated `setup-manifest.json` + server witness + `repin_critic` accept -> `build` -> second failure trips circuit breaker into Phase 2 plain-Korean product-tradeoff card -> owner picks option -> `retell` proceeds cleanly.

### Final repository gate

Every command below must exit 0 on the final diff, and `git diff .wiki/ratchet.json` must contain zero ceiling increases:

```powershell
python -m pytest -q tool/test_oneshot_proposal_arbiter.py tool/test_oneshot_repin_critic.py tool/test_oneshot_proposal_card.py tool/test_oneshot_co_evolution_witness.py tool/test_handoff.py tool/test_oneshot_stuck.py tool/test_oneshot_arbiter.py tool/test_oneshot_critic.py tool/test_oneshot_rrsi.py tool/test_oneshot_convergence.py tool/test_oneshot_confirm.py tool/test_oneshot_spec.py tool/test_oneshot_review_gate.py
python tool/lint.py
python tool/debt.py check
```

Plus frontend verification under `web/`:

```powershell
npm run lint
npm run build
python web/tests/oneshot_proposal_browser.py
```
