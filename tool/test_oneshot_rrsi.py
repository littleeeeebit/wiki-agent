"""Run the same outer controller used by OneShot with real evidence shapes."""
import threading
from types import SimpleNamespace

from main import oneshot_rrsi as search, oneshot_slice
from test_main import no_machine_settings  # noqa: F401


def trial(o, head, ok=True, tokens=100, stage="build", review_only=False):
    decision = search.plan(o, stage, o.get("built_head"), 3)
    o.update(inflight={"experiment": decision}, review_head=head if review_only else None)
    if ok:
        o["built_head"] = head
    run = SimpleNamespace(passed=ok, author_calls=[], trial_head=head, halt=threading.Event(),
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
