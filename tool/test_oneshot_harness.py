"""Model-tier adaptive dynamic harness + anti-whack-a-mole review + convergence telemetry tests."""

import json
import threading
from types import SimpleNamespace

from main import oneshot_build, oneshot_harness, oneshot_rrsi as search
from test_main import no_machine_settings  # noqa: F401


def _parse_rrsi(prompt: str) -> dict:
    body = prompt.split("```rrsi-context\n", 1)[1].split("\n```", 1)[0]
    return json.loads(body)


def test_model_tier_classification_across_frontier_standard_and_compact_models():
    # Frontier models
    assert oneshot_harness.classify("codex:gpt-6.3-astra", "max") == "frontier"
    assert oneshot_harness.classify("codex:gpt-6.3-astra", "high") == "frontier"
    assert oneshot_harness.classify("agy:gemini-4-neon-xhigh", "") == "frontier"
    assert oneshot_harness.classify("agy:gemini-4-helium-xhigh", "") == "frontier"
    assert oneshot_harness.classify("claude-opus-4-6", "high") == "frontier"
    # Standard mid-tier models
    assert oneshot_harness.classify("agy:gemini-4-neon-high", "") == "standard"
    assert oneshot_harness.classify("codex:gpt-6.3-astra", "medium") == "standard"
    assert oneshot_harness.classify("claude-sonnet-4-6", "") == "standard"
    assert oneshot_harness.classify("gpt-6-luna", "medium") == "standard"
    # Compact lightweight / low-effort models
    assert oneshot_harness.classify("gemini-3-flash", "") == "compact"
    assert oneshot_harness.classify("gpt-5.4-mini", "high") == "compact"
    assert oneshot_harness.classify("claude-haiku-4", "") == "compact"
    assert oneshot_harness.classify("codex:gpt-6.3-astra", "low") == "compact"
    # Legacy unconfigured fallback
    assert oneshot_harness.classify("", "") == "default"


def test_frontier_harness_uncuffs_targets_holistically_while_compact_keeps_tight_scaffolding():
    brief = {
        "brief": {
            "schema": "defect-brief/1",
            "affected_requirements": ["R6", "R7", "R15", "R16"],
            "suspected_boundaries": [
                {"module": "M5", "files": ["Relay.kt"], "why": "regional lookup"},
                {"module": "M9", "files": ["Recommender.kt"], "why": "held filter"},
                {"module": "M8", "files": ["Search.kt"], "why": "origin match"},
                {"module": "M7", "files": ["Router.kt"], "why": "audience routing"},
            ],
        }
    }
    base_state = {
        "active_slice": "F4",
        "fix": "measure",
        "defects_pending": [{"text": "4개 모듈 복합 결함", "defect": True}],
        "last_defect_brief": brief,
        "modules": ["M5", "M7", "M8", "M9"],
    }

    # Frontier model (codex:gpt-6.3-astra max): NEVER truncates targets to 1-2 even after 2 stalls!
    frontier_o = {**base_state, "models": {"build": {"model": "codex:gpt-6.3-astra", "effort": "max"}}}
    prev = "base0"
    for h in ("h1", "h2"):
        dec = search.plan(frontier_o, "build", prev, 3)
        frontier_o["inflight"] = {"experiment": dec}
        run = SimpleNamespace(passed=False, author_calls=[], trial_head=h, checks={}, halt=threading.Event(),
                              stop_detail="gate fail")
        frontier_o.update(search.complete(frontier_o, run, {"meta": {"tokens": {"in": 100, "out": 5}}}, 2.0))
        prev = h
    f_plan = search.plan(frontier_o, "build", "h2", 3)
    assert f_plan["harness_tier"] == "frontier" and f_plan["holistic_scope"] is True
    assert set(["M5", "M7", "M8", "M9", "R6", "R7", "R15", "R16"]) <= set(f_plan["targets"])
    assert f_plan["budget"] >= len(f_plan["targets"])
    f_prompt = search.context(frontier_o, f_plan)
    f_block = _parse_rrsi(f_prompt)
    assert f_block["harness_tier"] == "frontier"
    assert f_block["execution_policy"] == "holistic_root_cause_single_pass"
    assert "Frontier holistic mode" in f_prompt

    # Compact lightweight model (gemini-3-flash): keeps tight 3 -> 2 -> 1 scaffolding + step-by-step guide.
    compact_o = {
        "active_slice": "F4",
        "modules": ["M5", "M7", "M8"],
        "models": {"build": {"model": "gemini-3-flash", "effort": ""}},
    }
    budgets = []
    prev_c = "base0"
    for h in ("c1", "c2", "c3"):
        dec = search.plan(compact_o, "build", prev_c, 3)
        budgets.append(dec["budget"])
        compact_o["inflight"] = {"experiment": dec}
        run = SimpleNamespace(passed=False, author_calls=[], trial_head=h, checks={}, halt=threading.Event(),
                              stop_detail="gate fail")
        compact_o.update(search.complete(compact_o, run, {"meta": {"tokens": {"in": 50, "out": 2}}}, 1.0))
        prev_c = h
    assert budgets == [3, 2, 1]
    c_prompt = search.context(compact_o, dec)
    assert "Compact guided mode: Step 1" in c_prompt
    assert _parse_rrsi(c_prompt)["harness_tier"] == "compact"


def test_frontier_review_prep_unifies_contract_fixes_with_active_defect_brief():
    o = {
        "revision": {"slices": ["S1"], "base": "abc"},
        "review_prep": {"failed": ["T14", "T30", "T32"]},
        "defects_pending": [{"text": "어린이 추리동화도 안 나와요", "defect": True}],
        "models": {"build": {"model": "codex:gpt-6.3-astra", "effort": "max"}},
    }
    frontier_text = oneshot_build.scoped_turn("tests", o, "BASE", None)
    assert "Frontier holistic authorization" in frontier_text
    assert "T14, T30, T32" in frontier_text

    compact_o = {**o, "models": {"build": {"model": "gemini-3-flash", "effort": ""}}}
    compact_text = oneshot_build.scoped_turn("tests", compact_o, "BASE", None)
    assert "Frontier holistic authorization" not in compact_text


def test_evaluation_prompt_prevents_whack_a_mole_while_preserving_strict_quality():
    probe = search.evaluation_prompt([{"id": "R7"}, {"id": "R15"}], is_probe=True, review_round=2, harness_tier="frontier")
    assert "Exhaustive single-round reporting" in probe
    assert "P0/P1 uncompromising" in probe
    assert "contrived synthetic punctuation/wording micro-puzzles" in probe
    assert "4–10 targeted reads" in probe
    assert "review round 2" in probe

    full = search.evaluation_prompt([{"id": "R7"}], is_probe=False, review_round=1)
    assert "4–10 targeted reads" not in full
    assert "Exhaustive single-round reporting" in full


def test_telemetry_exposes_harness_profile_and_convergence_metrics():
    o = {
        "models": {"build": {"model": "codex:gpt-6.3-astra", "effort": "max"}},
        "reviews": [
            {"verdict": "refuse", "findings": [{"severity": "P1", "area": "nonfiction-prose"}]},
            {"verdict": "refuse", "findings": [{"severity": "P1", "area": "nonfiction-prose"}]},
            {"verdict": "refuse", "findings": [{"severity": "P1", "area": "nonfiction-prose"}]},
        ],
        "rrsi": {
            "history": [
                {"scope": "s_old", "stage": "build", "verdict": "rejected", "seconds": 120.0,
                 "evaluation": {"level": 0}},
                {"scope": "s_old", "stage": "build", "verdict": "rejected", "seconds": 130.0,
                 "evaluation": {"level": 0}},
                {"scope": "s_old", "stage": "build", "verdict": "accepted", "seconds": 200.0,
                 "evaluation": {"level": 2}},
                {"scope": "s_new", "stage": "build", "verdict": "accepted", "seconds": 180.0,
                 "evaluation": {"level": 2}},
            ]
        },
    }
    tel = search.telemetry(o)
    assert tel["harness"]["tier"] == "frontier" and tel["harness"]["holistic_targets"] is True
    conv = tel["convergence"]
    assert conv["scopes_total"] == 2
    assert conv["scopes_passed_measure"] == 2
    assert conv["avg_trials_to_gate"] == 2.0
    assert conv["first_try_gate_rate"] == 0.5
    assert conv["review_whack_a_mole_streaks"] == 1


def test_gate_failure_does_not_misclassify_code_defect_from_passing_fault_injection_tail():
    from main import oneshot_gate_failure

    failures = [{
        "classname": "librarybook.contract.T15NonfictionTest",
        "name": "test_nonfiction_book_recording_and_recommendation_format",
        "kind": "error",
        "message": "librarybook.core.NoVerifiedCandidateLeft: 요청하신 조건에 맞는 책을 확인하지 못했습니다.",
        "detail": "librarybook.core.NoVerifiedCandidateLeft\n\tat librarybook.core.PreferenceEnforcedRecommender.recommend",
    }]
    # Unrelated passing fault-injection test printed HTTP 503 / rate_limit in stdout tail.
    noisy_tail = "Simulated test passed: HTTP 503 Service Unavailable rate_limit verified\nBUILD FAILED"
    analysis = oneshot_gate_failure.classify(failures, noisy_tail, "게이트 실패")
    assert analysis["category"] == "code_defect"

