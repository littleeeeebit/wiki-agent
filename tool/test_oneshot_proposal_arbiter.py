"""An independent, conservative reviewer between handoff and the test writer."""

import json
import time
from unittest.mock import patch

from main import handoff, oneshot_answers, oneshot_build as build, oneshot_convergence as convergence
from main import oneshot_measure, oneshot_proposal_arbiter as arbiter, oneshot_slice, oneshot_spec, oneshot_tell as tell
from oneshot_fixtures import git, o, spec, write
from test_handoff import ESCALATION, Run, block
from test_main import no_machine_settings  # noqa: F401
from test_oneshot_spec import world  # noqa: F401
from test_oneshot_tell import at

MODELS = {"spec": {"model": "opus"}, "evaluator": {"model": "codex:gpt-6.3-astra", "effort": "high"}}
ENTRY = {"escalation": {**ESCALATION, "target": "T5", "conflict": "INT8 kernel unavailable"},
         "responder": MODELS["spec"], "preflight": {"failed": ["T5", "T6"], "unavailable": [], "passed": []}}


def proposal(*ids, scope="fixtures"):
    return {"scope": scope, "reason": "INT8 kernel unavailable", "changes": [
        {"id": i, "before": "dynamic INT8", "after": f"supported precision for {i}"} for i in ids or ["T5"]],
        "impact": {"verification": "Check the real model", "next_stage": "tests", "remaining_risks": "latency"}}


def verdict(**more):
    return {"decision": "auto_apply", "apply_change_ids": ["T5"], "invariants_preserved": dict.fromkeys(arbiter.FLAGS, True),
            "rationale": "Keep inference and the same latency bound.", "guidance_text": "", "forbidden_pattern": "",
            "tradeoff_summary": "", "options": [], **more}


def reply(data):
    return "```oneshot-proposal-arbiter\n" + json.dumps(data) + "\n```"


def judge(tree, value=None, *, entry=ENTRY, current=None, secret=lambda text: False):
    return arbiter.adjudicate(tree, Run(), current or spec(), entry, value or proposal(), author="opus",
                              excerpts=lambda: "", excluded=lambda text: False, secret=secret)


def apply(tree, data, value=None):
    with patch.object(arbiter, "_ask", return_value=reply(data)) as reviewer:
        run = Run()
        run.author_calls = []
        then = handoff.applied(tree, tree, run, spec(), [], {**ENTRY, "ts": time.time()},
                               block("spec-update", value or proposal()))
        assert reviewer.call_count == len(run.author_calls) == 1
        assert run.checked and callable(then)
        return then


def manifest(digest="b" * 64):
    return json.dumps({"oneshot": [{"need": "N3", "tests": ["T5"], "model": {
        "repo": "org/model", "revision": "a" * 40, "file": "real.onnx", "bytes": 5, "sha256": digest}}]})


def seed(tree, **more):
    write(tree, "setup-manifest.json", manifest())
    git(tree, "add", "setup-manifest.json")
    git(tree, "commit", "-m", "pin INT8")
    at("build", working="build", models=MODELS, tests_head=git(tree, "rev-parse", "HEAD"),
       contract=["test_budget.py"], **more)


def test_fixtures_proposal_preserving_invariants_auto_applies_without_stopping_owner(world):  # noqa: F811
    seed(world)
    with patch.object(tell, "start") as start:
        then = apply(world, verdict())
        start.assert_not_called()
        then()
        start.assert_called_once()
    assert not o().get("stopped")
    assert o()["co_evolution_budget"]["by_target"]["T5"]["count"] == 1
    assert o()["auto_repin_context"]["arbiter_provider"] == "codex"
    assert o()["rrsi"]["forbidden_paths"][-1]["artifact_digests"] == ["b" * 64]
    assert spec()["escalations"][-1]["answer"]["kind"] == "auto_applied"
    assert o()["tell_pending"][0]["auto_approved"]
    with patch.object(build, "tests_text", return_value="run tests"):
        assert tell.rewritten("budget") == ("tests", "run tests")
    assert o()["stage"] == "tests" and o()["auto_repin_context"]["targets"] == ["T5"]


def test_arbiter_timeout_parse_error_or_exception_fails_closed_to_owner(world):  # noqa: F811
    at("build", models=MODELS)
    for raw in ("bad", reply({}), reply({"decision": "auto_apply"}), TimeoutError(), RuntimeError()):
        with patch.object(arbiter, "_ask", return_value=raw, side_effect=raw if isinstance(raw, Exception) else None):
            assert judge(world) == {"decision": "escalate_owner", "reason_code": "arbiter_unavailable"}
    with patch.object(arbiter, "_ask", return_value=reply(verdict())) as ask:
        with patch.object(arbiter, "TIMEOUT", 0):
            assert judge(world)["decision"] == "escalate_owner"
        assert judge(world, secret=lambda text: True)["decision"] == "escalate_owner"
        at("build", models={})
        assert judge(world)["decision"] == "escalate_owner"
        ask.assert_not_called()


def test_arbiter_contradictory_booleans_refused_and_failed_closed(world):  # noqa: F811
    at("build", models=MODELS)
    data = verdict()
    data["invariants_preserved"]["no_threshold_relaxation"] = False
    with patch.object(arbiter, "_ask", return_value=reply(data)) as ask:
        assert judge(world)["decision"] == "escalate_owner"
        assert ask.call_count == 2


def test_design_scope_auto_apply_requires_strict_cross_provider_and_blocks_original_req_edits(world):  # noqa: F811
    at("build", models={"evaluator": {"model": "sonnet"}})
    with patch.object(arbiter, "_ask", return_value=reply(verdict())) as ask:
        assert judge(world, proposal(scope="design"))["decision"] == "escalate_owner"
        at("build", models=MODELS)
        current = {**spec(), "requirements": [{"id": "R1", "source": {"kind": "original"}}]}
        assert judge(world, proposal("R1", scope="design"), current=current)["decision"] == "escalate_owner"
        ask.assert_not_called()
        assert judge(world, proposal(scope="design"))["decision"] == "auto_apply"


def test_reject_to_build_routes_guidance_and_records_forbidden_path(world):  # noqa: F811
    seed(world)
    value = proposal()
    value["changes"][0]["after"] = "allow latency <= 200"
    data = verdict(decision="reject_to_build", apply_change_ids=[], forbidden_pattern="relaxing latency",
                   guidance_text="Keep the original latency and fix the kernel.")
    with patch.object(build, "send") as send:
        apply(world, data, value)()
        assert send.call_args.args[:2] == ("budget", "build")
        assert data["guidance_text"] in send.call_args.args[2]
    assert spec()["escalations"][-1]["answer"]["arbiter"]["decision"] == "reject_to_build"
    assert o()["rrsi"]["forbidden_paths"][-1]["failed_because"] == data["forbidden_pattern"]
    assert not o().get("tell_pending")


def test_split_and_apply_executes_strict_subset_only(world):  # noqa: F811
    seed(world)
    both = proposal("T5", "T6")
    for ids in ([], ["T5", "T6"], ["T99"], ["T5", "T5"]):
        with patch.object(arbiter, "_ask", return_value=reply(verdict(decision="split_and_apply", apply_change_ids=ids))):
            assert judge(world, both)["decision"] == "escalate_owner"
    apply(world, verdict(decision="split_and_apply"), both)
    assert "T6" not in o()["tell_pending"][0]["text"]
    assert o()["auto_repin_context"]["targets"] == ["T5"]
    assert spec()["escalations"][-1]["answer"]["deferred_change_ids"] == ["T6"]


def test_co_evolution_budget_circuit_breaker_trips_on_second_same_target_repin(world):  # noqa: F811
    seed(world)
    apply(world, verdict())
    oneshot_spec.saved("budget", oneshot={"tell_pending": [], "working": "build", "attempts": 0})
    with patch.object(arbiter, "_ask") as ask:
        assert judge(world) == {"decision": "escalate_owner", "reason_code": "budget_exhausted"}
        ask.assert_not_called()


def test_co_evolution_budget_isolated_per_slice_and_resets_only_on_owner_or_dominating_measure(world):  # noqa: F811
    seed(world)
    apply(world, verdict())
    first = o()
    both = {"oneshot": {"design_head": first["design_head"], "slices": [
        {"id": "S1", "co_evolution_budget": first["co_evolution_budget"]}, {"id": "S2"}]}}
    assert arbiter._spent(oneshot_slice.view(both, "S1"), ["T5"])
    assert not arbiter._spent(oneshot_slice.view(both, "S2"), ["T5"])
    old = {"head": "a", "criteria_contract": "same", "passed_metrics": ["A"], "violations": 1, "max_step_s": 4}
    current = {**first, "best_measured": old, "attempts": 2}
    assert "co_evolution_budget" not in oneshot_measure._measured_best(current, old, old)[2]
    fewer = {**old, "head": "b", "violations": 0}
    assert "co_evolution_budget" not in oneshot_measure._measured_best(current, old, fewer)[2]
    gain = {**fewer, "passed_metrics": ["A", "B"]}
    assert oneshot_measure._measured_best(current, old, gain)[2]["co_evolution_budget"] is None


def test_owner_proposal_apply_resets_convergence_clock_but_auto_approved_co_evolution_does_not(world):  # noqa: F811
    start = time.time() - 5722
    seed(world, slice_started_at=start, stalled_cycles=1)
    apply(world, verdict())
    with patch.object(build, "tests_text", return_value="tests"):
        tell.rewritten("budget")
        assert o()["slice_started_at"] == start
        with patch.object(tell, "start"):
            tell.take("budget", "Fix the fixture", contract=True, fixtures_only=True)
        tell.rewritten("budget")
    assert convergence.budget(o())["elapsed_s"] < 60 and not o()["stalled_cycles"]
    assert not o().get("co_evolution_budget") and not o().get("auto_repin_context")


def test_fresh_tests_repin_first_refusal_is_not_killed_by_stale_convergence_budget(world):  # noqa: F811
    at("tests", working="tests", attempts=0, stalled_cycles=0, slice_started_at=time.time() - 5722, hard_budget_s=60)

    def refuse():
        return build._refuse_and_retry("budget", Run(), spec(), "tests", "missing import", "block", "", {}, oneshot_answers)

    with patch.object(build, "send") as send:
        refuse()()
        assert "missing import" in send.call_args.args[2] and not o().get("stopped")
        assert refuse() is None and o()["stopped"]["reason"] == "convergence"


def test_maintenance_and_pin_check_proposals_preserve_legacy_behavior(world):  # noqa: F811
    at("build", models=MODELS)
    with patch.object(arbiter, "_ask") as ask:
        assert judge(world, proposal(scope="maintenance")) is None
        assert judge(world, entry={**ENTRY, "source": "pin-check"}) is None
        ask.assert_not_called()
