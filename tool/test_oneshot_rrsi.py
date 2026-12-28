"""Run the same outer controller used by OneShot with real evidence shapes."""
import threading
from types import SimpleNamespace

from main import oneshot_rrsi as search, oneshot_slice
from test_main import no_machine_settings  # noqa: F401


def trial(o, head, ok=True, tokens=100, stage="build", review_only=False, checks=None):
    decision = search.plan(o, stage, o.get("built_head"), 3)
    o.update(inflight={"experiment": decision}, review_head=head if review_only else None)
    if ok:
        o["built_head"] = head
    run = SimpleNamespace(passed=ok, author_calls=[], trial_head=head, checks=checks or {}, halt=threading.Event(),
                          stop_detail="" if ok else "same gate failure")
    o.update(search.complete(o, run, {"meta": {"tokens": {"in": tokens, "out": 2}}}, 1.0))
    return decision


def test_stalls_try_different_hypotheses_on_reduced_budgets_without_leaking_to_other_lanes():
    o = {"active_slice": "S1", "modules": ["M1", "M2", "M3"]}
    first, second, third = [trial(o, f"h{i}", ok=False) for i in range(3)]
    assert [x["budget"] for x in [first, second, third]] == [3, 2, 1]
    assert len({first["method"], second["method"], third["method"]}) == 3 and third["explore"]
    assert not third["incumbent"] and "same gate failure" not in str(o["rrsi"])
    assert search.plan({**o, "active_slice": "S2"}, "build", "", 3)["round"] == 1
    assert oneshot_slice.split({"rrsi": o["rrsi"]})[1] == {}


def test_rewrite_compares_only_repairs_of_the_same_reviewed_candidate():
    o = {"tests_head": "pins"}
    trial(o, "draft", ok=False, stage="tests")
    o["fake_fix"] = {"head": "reviewed", "items": [{"breaks": ["T1"]}, {"breaks": ["T2"]}]}
    first = trial(o, "repair", ok=False, stage="tests")
    assert first["round"] == 1 and first["targets"] == ["T1", "T2"]
    assert "draft" not in search.context(o, first)
    assert search.plan(o, "tests", "repair", 3)["round"] == 2


def test_rejected_report_on_an_unchanged_candidate_does_not_spend_search_budget():
    o = {"built_head": "candidate"}
    first = trial(o, "candidate", ok=False)
    after = search.plan(o, "build", "candidate", 3)
    assert first == after and "only the reported blocker" in search.context(o, after)
    assert o["rrsi"]["history"][-1]["tokens"] == 102
    o.update(fix="review", reviews=[{"verdict": "refuse", "findings": [
        {"area": "storage", "severity": "P1", "breaks": ["R9"]}]}])
    assert search.plan(o, "build", "candidate", 3)["targets"] == ["R9"]


def test_continue_only_a_strict_improvement_on_the_same_cases():
    def results(*outcomes):
        return search.junit_result([("suite", str(i), "test", value) for i, value in enumerate(outcomes)], "full")
    o = {}
    trial(o, "a", False, checks=results("failure", "failure", "passed"))
    retry = trial(o, "b", False, checks=results("passed", "failure", "passed"))
    assert search.plan(o, "build", "", 3)["method"] == retry["method"]
    trial(o, "c", False, checks=results("skipped", "failure", "passed"))
    assert search.plan(o, "build", "", 3)["explore"]
    trial(o, "d", checks=results("passed", "passed", "passed"))
    trial(o, "less", tokens=1, checks=results("passed"))
    assert search.plan(o, "build", "", 3)["incumbent"] == "d"


def test_only_an_equally_verified_cheaper_candidate_displaces_a_checkpoint():
    o = {"tests_head": "pins"}
    trial(o, "costly", tokens=300)
    trial(o, "cheap", tokens=50)
    trial(o, "unknown", tokens=None)
    trial(o, "rejected", False, 3)
    trial(o, "quick", tokens=10, review_only=True)
    next_plan = search.plan(o, "build", "", 3)
    assert next_plan["incumbent"] == "cheap"
    assert search.plan({**o, "tests_head": "new"}, "build", "", 3)["incumbent"] == ""
    assert not o["rrsi"].get("selected")


def test_same_head_measurement_and_independent_review_are_both_required_for_selection():
    o = {"design": {"tests": []}, "tests_head": "pins"}
    spec = {"oneshot": o}
    trial(o, "a")
    approved = {"reviews": [{"head": "a", "verdict": "approve"}]}
    assert not search.update(spec, approved)
    record = {"status": "passed", "head": "a", "mode": "auto", "tests_head": "pins",
              "metrics": [{"id": "user_goal", "ok": True}], "owner": {"approve": True}}
    assert not search.update(spec, {"measures": [{**record, "manual": True}]})
    assert not search.update(spec, {"measures": [{**record, "head": "stale"}]})
    o["measures"] = [record]
    o.update(search.update(spec, {"measures": o["measures"]}))
    assert not o["rrsi"].get("selected")
    o.update(search.update(spec, approved))
    assert o["rrsi"]["selected"] == "a"
    failed = {**record, "status": "failed", "metrics": [{"id": "user_goal", "ok": False}]}
    o.update(search.update(spec, {"measures": [failed]}))
    assert not o["rrsi"]["selected"] and not search.update(spec, approved)
    assert search.plan(o, "build", "a", 3)["explore"]


def test_provisional_review_and_server_replay_charge_one_candidate_and_only_approve_matching_evidence():
    o = {"active_slice": "S1", "tests_head": "pins", "design": {"tests": []}, "built_head": "before",
         "slices": [{"id": "S1", "tests_head": "pins", "gate": {"head": "a", "passed": True},
                     "regression": {"head": "a", "ok": True}, "smoke": {"head": "a", "stages": []}}]}
    row = o["slices"][0]
    spec = {"oneshot": o}
    trial(o, "a", review_only=True)
    assert o["rrsi"]["history"][0]["verdict"] == "pending"
    o.update(review_head=None, built_head="a", inflight={})
    row["head"] = "a"
    check = SimpleNamespace(verify_head="a", passed=True, halt=threading.Event())
    o.update(search.complete(o, check, {}, 3))
    item, = o["rrsi"]["history"]
    assert item["seconds"] == 4 and item["tokens"] == 102 and item["verdict"] == "accepted"
    record = {"n": 2, "head": "a", "status": "owner", "mode": "owner", "owner": {"approve": True}}
    o.update(search.update(spec, {"measures": [record]}))
    o["measures"] = [record]
    row["rrsi"] = o["rrsi"]
    assert search.release_problem(spec, row)
    o.update(search.update(spec, {"reviews": [{"head": "a", "verdict": "approve"}]}))
    row["rrsi"] = o["rrsi"]
    assert not search.release_problem(spec, row)
    assert not search.update(spec, {"measures": [{**record, "comment_error": "offline"}]})
    o["design_head"] = "different"
    assert search.release_problem(spec, row)


def test_preliminary_rejection_is_evidence_for_exploration_not_a_final_winner():
    o = {"tests_head": "pins"}
    trial(o, "p", review_only=True)
    o.update(search.update({"oneshot": o}, {"reviews": [{
        "head": "p", "verdict": "refuse",
        "findings": [{"severity": "P1", "location": "core/Router.kt:12", "breaks": ["R16"]}],
    }]}))
    last = o["rrsi"]["history"][-1]
    assert last["verdict"] == "rejected"
    assert last["issue"] and last["evaluation"]["failed"] == ["R16"]
    assert search.plan(o, "build", "p", 3)["explore"]


def test_imported_revision_includes_changed_interfaces_without_assigning_future_tests():
    from main import oneshot_review as review
    row = {"id": "F2", "modules": ["M1"], "requirements": ["R1"]}
    o = {"active_slice": "F2", "fixes": [row], "revision": {"checkpoint": "a"},
         "retold": [{"changed": ["M2", "T2"]}],
         "design": {"modules": [{"id": "M1", "depends_on": ["R1"]}, {"id": "M2", "depends_on": ["R2"]}],
                    "tests": [{"id": "T2", "depends_on": ["M2"]}]}}
    spec = {"oneshot": o, "requirements": [{"id": "R1"}, {"id": "R2"}]}
    before = oneshot_slice.part(spec)[0].get("tests", [])
    design, reqs, _ = review._review_part(spec)
    assert "M2" in {m["id"] for m in design["modules"]} and "R2" in search.evaluation_prompt(reqs)
    assert design.get("tests", []) == before and row["modules"] == ["M1"]


def test_tests_stage_rrsi_forbids_weakening_assertions_even_on_simplify():
    o = {"tests_head": "pins", "fake_fix": {"head": "reviewed", "items": [{"breaks": ["T9"]}]}}
    for _ in range(2):
        trial(o, "repair", ok=False, stage="tests")
    third = search.plan(o, "tests", "repair", 3)
    assert third["method"] == "simplify"
    prompt = search.context(o, third)
    assert "Measure a smaller solution" not in prompt
    assert "Never weaken contract assertions" in prompt and "UNKNOWN/error fallbacks" in prompt


def test_rrsi_recent_trials_surface_hypothesis_summary_and_review_failure_anchors():
    o = {"tests_head": "pins"}
    decision = search.plan(o, "build", "base0", 3)
    o.update(inflight={"experiment": decision}, review_head="cand1")
    run = SimpleNamespace(passed=True, author_calls=[], trial_head="cand1",
                          trial_summary="Ground card summaries independently",
                          checks={}, halt=threading.Event(), stop_detail="")
    o.update(search.complete(o, run, {"meta": {"tokens": {"in": 100, "out": 5}}}, 2.0))
    o.update(search.update({"oneshot": o}, {"reviews": [{
        "head": "cand1", "verdict": "refuse",
        "findings": [{"severity": "P1", "location": "CardProse.kt:44", "breaks": ["R24", "M9"]}],
    }]}))
    next_plan = search.plan(o, "build", "cand1", 3)
    prompt = search.context(o, next_plan)
    assert "(Ground card summaries independently)" in prompt
    assert "failed=['R24', 'M9']" in prompt


def test_escalation_stop_with_stale_review_head_records_blocked_not_pending():
    o = {"tests_head": "pins", "review_head": "old_reviewed", "stopped": {"reason": "block", "detail": "pin"}}
    decision = search.plan(o, "build", "old_reviewed", 3)
    o["inflight"] = {"experiment": decision}
    run = SimpleNamespace(passed=False, author_calls=[], trial_head="", checks={},
                          halt=threading.Event(), stop_detail="")
    o.update(search.complete(o, run, {"meta": {"tokens": {"in": 50, "out": 2}}}, 1.0))
    item = o["rrsi"]["history"][-1]
    assert item["verdict"] == "blocked" and item["head"] == ""


def test_measure_strict_subset_improvement_keeps_method_without_stall_shift():
    o = {"tests_head": "pins", "rrsi": {"history": [
        {"scope": search.scope({"tests_head": "pins"}, "build"), "stage": "build", "round": 1,
         "method": "boundary", "targets": ["m1", "m2"], "verdict": "rejected", "head": "h1",
         "edits": [{"component": "boundary"}], "gain": 1,
         "evaluation": {"level": 1, "evidence": "measure", "failed": ["m1", "m2", "m3"], "verified": ["m4"]}},
        {"scope": search.scope({"tests_head": "pins"}, "build"), "stage": "build", "round": 2,
         "method": "simplify", "targets": ["m1"], "verdict": "rejected", "head": "h2",
         "edits": [{"component": "simplify"}], "gain": 0,
         "evaluation": {"level": 1, "evidence": "measure", "failed": ["m3"], "verified": ["m1", "m2", "m4"]}},
    ]}}
    decision = search.plan(o, "build", "h2", 4)
    assert decision["explore"] is False
    assert decision["method"] == "simplify"
    # Regression on an already-verified metric is not an improvement even if count matches.
    o["rrsi"]["history"][-1]["evaluation"] = {
        "level": 1, "evidence": "measure", "failed": ["m4"], "verified": ["m1", "m2", "m3"]
    }
    regressed = search.plan(o, "build", "h2", 4)
    assert regressed["explore"] is True


def test_rrsi_scope_survives_diagnosis_annotation_and_records_hypothesis_memory_and_hotspots():
    told = {"ts": 100, "text": "Fix chaekbada", "defect": True}
    o = {"tests_head": "pins", "told": [dict(told)]}
    before_scope = search.scope(o, "build")
    # Post-hoc diagnosis and steering metadata must NOT mutate scope mid-cycle.
    o["told"][0]["diagnosis"] = {"root_cause": "search"}
    o["told"][0]["into_turn"] = True
    assert search.scope(o, "build") == before_scope
    # A brand new owner defect still creates a fresh scope.
    assert search.scope({**o, "told": [*o["told"], {"ts": 200, "text": "Another defect", "defect": True}]}, "build") != before_scope

    # Seed a verified incumbent followed by two rejected attempts on the same hotspot file.
    trial(o, "good0", ok=True, tokens=80)
    for idx, (head, summary, reason) in enumerate([
        ("bad1", "Split OR tokens on middle dot", "1-char fragment matched unrelated titles"),
        ("bad2", "Add regex stopword list", "Regex guard still dropped valid nonfiction"),
    ], 1):
        dec = search.plan(o, "build", head, 4)
        o.update(inflight={"experiment": dec}, review_head=head)
        run = SimpleNamespace(passed=True, author_calls=[], trial_head=head, trial_summary=summary,
                              checks={}, halt=threading.Event(), stop_detail="")
        o.update(search.complete(o, run, {"meta": {"tokens": {"in": 100, "out": 5}}}, 2.0))
        o.update(search.update({"oneshot": o}, {"reviews": [{
            "head": head, "verdict": "refuse",
            "findings": [{"severity": "P1", "area": f"topic-filter-{idx}",
                          "location": "core/HybridDeepSearchEngine.kt:604", "reason": reason, "breaks": ["R16"]}],
        }]}))
    next_dec = search.plan(o, "build", "bad2", 4)
    assert next_dec["hotspots"] == {"core/HybridDeepSearchEngine.kt": 2}
    assert len(next_dec["pruned_hypotheses"]) == 2
    assert next_dec["incumbent"] == "good0" and next_dec["incumbent_stalled"] is True
    prompt = search.context(o, next_dec)
    assert "Failed approaches already rejected" in prompt
    assert "Split OR tokens on middle dot" in prompt and "Add regex stopword list" in prompt
    assert "Hotspot stall shift: `core/HybridDeepSearchEngine.kt` (2x)" in prompt
    assert "Verified incumbent `good0`" in prompt
