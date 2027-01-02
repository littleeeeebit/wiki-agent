"""Run the same outer controller used by OneShot with real evidence shapes."""
import json
import threading
from types import SimpleNamespace

from main import oneshot_rrsi as search, oneshot_slice
from test_main import no_machine_settings  # noqa: F401
from test_oneshot_spec import world  # noqa: F401


def trial(o, head, ok=True, tokens=100, stage="build", review_only=False, checks=None, text="", files=(), summary=""):
    decision = search.plan(o, stage, o.get("built_head"), 3)
    o.update(inflight={"experiment": decision}, review_head=head if review_only else None)
    if ok:
        o["built_head"] = head
    run = SimpleNamespace(passed=ok, author_calls=[], trial_head=head, checks=checks or {}, halt=threading.Event(),
                          touched_files=files, trial_summary=summary, stop_detail="" if ok else "same gate failure")
    o.update(search.complete(o, run, {"text": text, "meta": {"tokens": {"in": tokens, "out": 2}}}, 1.0))
    return decision


def test_first_startup_recovery_survives_smoke_rejection_only_once(tmp_path, monkeypatch):
    from contextlib import contextmanager, nullcontext
    from main import oneshot_measure as measure, oneshot_serve_check as serve

    o = {"stage": "build", "tests_head": "pins"}
    spec = {"repo": "demo", "oneshot": o}
    plan = {"serve": {"command": "start", "health": "http://localhost", "seconds": 10}, "inputs": []}

    @contextmanager
    def launch(*args, **kwargs):
        if not starts:
            raise ValueError("startup failed")
        yield

    monkeypatch.setattr(measure, "planned", lambda *_: plan)
    monkeypatch.setattr(measure.exclusions, "verify", lambda *_: None)
    monkeypatch.setattr(measure.oneshot_spec, "spec_of", lambda _: spec)
    monkeypatch.setattr(measure, "env_of", lambda *a, **kw: ({}, {}))
    monkeypatch.setattr(measure.oneshot_owner_data, "also", lambda *_: None)
    monkeypatch.setattr(serve, "head_of", lambda *_: head)
    monkeypatch.setattr(serve.gpu_profile, "product", lambda *a, **kw: "offline")
    monkeypatch.setattr(serve.pause, "launched", lambda *a, **kw: nullcontext())
    monkeypatch.setattr(serve.gpu_profile, "watch", lambda *a, **kw: nullcontext(SimpleNamespace()))
    monkeypatch.setattr(measure.product, "started", launch)
    monkeypatch.setattr(serve, "verify_auto", lambda *_: None)
    monkeypatch.setattr(measure.specs, "dirty", lambda _: False)
    monkeypatch.setattr(measure.specs, "note", lambda *_: None)

    for head, starts in (("first", False), ("fixed", True), ("regressed", False), ("repeat", True)):
        o["inflight"] = {"experiment": search.plan(o, "build", "base", 4)}
        run = SimpleNamespace(halt=threading.Event(), author_calls=[], trial_head=head, patch_sig=head)
        run.stop_detail = measure.check_startup(tmp_path, run, spec, plan, False)
        if not run.stop_detail:
            run.smoke_failure = {"stage": "render", "cause": "missing output"}
            run.stop_detail = "smoke failed"
        o.update(search.complete(o, run, {}, 1))
        state = o["rrsi"]
        item = state["history"][-1]
        assert item["verdict"] == "rejected" and item["evaluation"]["level"] == 0
        assert item["progress"] == (head == "fixed")
        assert bool(state["circuit_breaker"]["consecutive_no_progress"]) == (head != "fixed")
        assert bool(search.check_pruned_repeat(o, head, [], "other")) == (head != "fixed")
    assert state["history"][1]["smoke_failure"]["stage"] == "render"


def test_startup_blocker_precedes_the_previous_heads_measurement_targets():
    o = {"fix": "measure"}
    trial(o, "measured")
    record = {"head": "measured", "mode": "auto", "status": "failed",
              "metrics": [{"id": "load", "ok": True}, {"id": "latency", "ok": False}]}
    o["measures"] = [record]
    o.update(search.update({"oneshot": o}, {"measures": [record]}))
    assert search.plan(o, "build", "measured", 4)["targets"] == ["latency"]

    for head, startup in (("regular", ("regular", "launch", False)), ("dev", ("dev", "", False)),
                          ("different", ("dev", "", False))):
        o["inflight"] = {"experiment": search.plan(o, "build", "measured", 4)}
        run = SimpleNamespace(author_calls=[], halt=threading.Event(), trial_head=head,
                              startup=startup, stop_detail="rejected")
        o.update(search.complete(o, run, {}, 1))
        payload = _parse_rrsi_block(search.context(o, search.plan(o, "build", head, 4)))
        assert payload["targets"] == (["latency"] if head == "different" else ["startup"])
        for base in ("moved", ""):
            assert search.plan(o, "build", base, 4)["targets"] == ["latency"]
        assert ("startup" in payload["criteria"]["required"]) == (head == "regular")
        assert payload["reference"]["head"] == "measured" and "measure.load" in payload["reference"]["unobserved"]
        assert not payload["progress"]


def test_host_criteria_keep_startup_and_smoke_proof_across_repairs():
    o = {"tests_head": "pins"}
    stages = ("prepare", "render", "export")

    def attempt(head, passed, failed, contract="fixed"):
        o["inflight"] = {"experiment": search.plan(o, "build", "base", 4)}
        run = SimpleNamespace(author_calls=[], halt=threading.Event(), trial_head=head, patch_sig=head,
                              stop_detail="rejected", startup=(head, "launch", True),
                              smoke_observation=(head, contract, stages, passed, failed))
        o.update(search.complete(o, run, {}, 1))
        return o["rrsi"]["history"][-1]

    first = attempt("a", (), "prepare")
    assert first["criteria"]["required"]["smoke"]["unobserved"] == ["render", "export"]
    recovered = attempt("b", ("prepare",), "render")
    assert recovered["progress"] and recovered["criteria"]["value"] == 0
    assert not search.check_pruned_repeat(o, "b", [], "new")
    payload = _parse_rrsi_block(search.context(o, search.plan(o, "build", "", 4)))
    assert payload["criteria"]["required"]["smoke"]["failed"] == ["render"]
    assert payload["progress"] == 1
    assert not attempt("c", (), "prepare")["progress"]
    assert not attempt("d", ("prepare",), "render")["progress"]
    assert not attempt("e", ("prepare", "render"), "export", contract="changed")["progress"]


def test_changed_smoke_comparison_cannot_reclaim_a_suite_recovery():
    o = {"tests_head": "pins"}
    stages = ("load", "render")

    def attempt(head, comparison=None, complete=False):
        o["inflight"] = {"experiment": search.plan(o, "build", "base", 6)}
        checks = search.junit_result([("suite", "case", "file", "passed" if comparison else "failure")], "full")
        run = SimpleNamespace(author_calls=[], halt=threading.Event(), trial_head=head, checks=checks,
                              passed=complete, stop_detail="" if complete else "rejected")
        if comparison:
            run.startup = (head, "launch", True)
            run.smoke_observation = (head, comparison, stages, stages if complete else stages[:1],
                                     "" if complete else "render")
        if complete:
            o["built_head"] = head
        preview = search.retry_progress(o, run, head)
        o.update(search.complete(o, run, {}, 1))
        decision = search.plan(o, "build", head, 6)
        payload = _parse_rrsi_block(search.context(o, decision))
        assert payload["progress"] == o["rrsi"]["history"][-1]["progress"] == preview
        return payload

    assert not attempt("A")["progress"]
    assert attempt("B", "X")["progress"]
    assert attempt("early")["reference"]["head"] == "B"
    changed = attempt("C", "Y")
    assert not changed["progress"] and changed["reference"]["head"] == "C"
    assert attempt("D", "Y", complete=True)["progress"]


def test_metric_gain_cannot_replace_a_missing_or_lost_success():
    o = {}
    _measured(o, "first", "a", 4)
    assert not _measured(o, "swap", "bc", 3)["progress"]
    assert not _measured(o, "restore", "a", 2)["progress"]
    trial(o, "shorter")
    record = {"head": "shorter", "status": "failed", "mode": "auto",
              "timing_limits": {"fast": 4, "slow": 10}, "metrics": [{"id": "b", "ok": True}, {"id": "c"}]}
    item = search.update({"oneshot": o}, {"measures": [record]})["rrsi"]["history"][-1]
    assert not item["progress"] and item["criteria"]["required"]["measure"]["unobserved"] == ["c"]


def test_partial_repairs_keep_one_reference_and_offer_only_relevant_donors():
    o = {}
    ids = [str(i) for i in range(1, 11)]

    def attempt(head, passed):
        trial(o, head)
        record = {"head": head, "status": "failed", "mode": "auto", "criteria_ids": ids,
                  "criteria_contract": "same", "metrics": [{"id": i, "ok": int(i) in passed} for i in ids]}
        o.setdefault("measures", []).append(record)
        o.update(search.update({"oneshot": o}, {"measures": o["measures"]}))
        decision = search.plan(o, "build", head, 4)
        return _parse_rrsi_block(search.context(o, decision))

    attempt("A", {1, 5, 6})
    b = attempt("B", {6, 7, 8, 9, 10})
    assert b["reference"]["head"] == "A" and b["reference"]["example"]["head"] == "B"
    assert b["reference"]["lost"] == ["measure.1", "measure.5"] and not b["progress"]
    c = attempt("C", {2, 4})
    assert c["reference"]["head"] == "A" and c["reference"]["example"]["head"] == "C"
    assert c["reference"]["example"]["target"] == "measure.2"
    d = attempt("D", {1, 5, 6, 7})
    assert d["progress"] and d["reference"]["head"] == "D" and not d["criteria"]["value"]
    assert not attempt("E", {1, 5, 6})["progress"]
    assert not attempt("F", {1, 5, 6, 7})["progress"]
    assert attempt("G", {1, 5, 6, 7, 8})["progress"]
    assert attempt("H", {1, 5, 6, 8})["reference"]["head"] == "G"
    assert not o["rrsi"].get("selected")


def test_complementary_metric_example_survives_an_expanded_shared_test_cohort():
    o = {}
    original = [f"case{i}" for i in range(263)]
    expanded = ["added", *original, "extra"]

    def suite(names, failed=None):
        return search.junit_result([("suite", name, "test", "failure" if name == failed else "passed")
                                    for name in names], "full")

    def attempt(head, names, bits):
        trial(o, head, checks=suite(names))
        record = {"head": head, "status": "failed", "mode": "auto", "criteria_contract": "same",
                  "metrics": [{"id": str(i), "ok": bit == "1"} for i, bit in enumerate(bits, 1)]}
        o.setdefault("measures", []).append(record)
        o.update(search.update({"oneshot": o}, {"measures": o["measures"]}))

    attempt("base", original, "1110")
    trial(o, "first-expanded", False, checks=suite(expanded, original[0]))
    attempt("swap", expanded, "1011")
    item = o["rrsi"]["history"][-1]
    assert "case_ids" not in item["checks"] and item["verdict"] == "rejected" and not item["progress"]
    decision = search.plan(o, "build", "swap", 4)
    ref = _parse_rrsi_block(search.context(o, decision))["reference"]
    assert decision["incumbent"] == ref["head"] == "base" and ref["lost"] == ["measure.2"]
    assert ref["example"] == {"head": "swap", "target": "measure.4", "gains": ["measure.4"],
                              "conflicts": ["measure.2"]}


def test_interrupted_measurement_targets_the_episode_until_a_real_zero_fails(tmp_path, monkeypatch):
    from main import oneshot_measure as measure

    monkeypatch.setattr(measure.oneshot_spec, "store", lambda _: SimpleNamespace(folder=tmp_path))
    monkeypatch.setattr(measure.chapters, "repair_note", lambda *_: "")
    monkeypatch.setattr(measure.oneshot_build, "build_text", lambda _: "")
    o = {"fix": "measure"}
    spec = {"repo": "demo", "oneshot": o}
    for head, value in (("cut", None), ("zero", 0)):
        trial(o, head)
        record = {"head": head, "status": "failed", "code": None, "mode": "auto", "error": "Task failed [masked]",
                  "episode": "play", "episodes": [{"id": "play"}], "criteria_ids": ["load", "frames", "audio"],
                  "criteria_contract": "same", "metrics": [{"id": "load", "ok": True},
                      {"id": "frames", "value": value, "ok": False}, {"id": "audio", "value": None, "ok": False}]}
        o.setdefault("measures", []).append(record)
        o.update(search.update(spec, {"measures": o["measures"]}))
        item = o["rrsi"]["history"][-1]
        ev = item["evaluation"]
        assert item["verdict"] == "rejected" and ev["verified"] == ["load"]
        assert ev["failed"] == ([] if value is None else ["frames"])
        assert ev["unobserved"] == (["frames", "audio"] if value is None else ["audio"])
        assert len(measure.failed_metrics(record)) == 2
        text = measure.fixing(spec)
        assert "Task failed [masked]" in text and "stopped in `play`" in text and '"value": null' not in text
        if value is None:
            assert not item.get("failed_hypotheses") and "Unobserved required metrics (still unresolved): frames, audio" in text
            # Older saves classified every unmet row as a failure. Project those without rewriting history.
            ev["failed"] = ["frames", "audio"]
            item["failed_hypotheses"] = [{"area": "measure", "why": "Failed metrics: frames, audio"}]
        else:
            assert item["failed_hypotheses"][0]["why"] == "Failed metrics: frames" and '"value": 0' in text
        payload = _parse_rrsi_block(search.context(o, search.plan(o, "build", head, 4)))
        assert payload["targets"] == (["episode.play"] if value is None else ["frames"])
        assert payload["recent"][-1].get("failed", []) == ([] if value is None else ["frames"])
        assert "Failed metrics: frames, audio" not in str(payload)
    assert o["rrsi"]["history"][0]["evaluation"]["failed"] == ["frames", "audio"]


def test_first_failed_measurement_keeps_suite_recovery_and_protects_its_violation_set():
    o = {}
    ids = ["read", "parse", "render", "latency"]

    def suite(last):
        return search.junit_result([("suite", "one", "test", "passed"), ("suite", "two", "test", last)], "full")

    trial(o, "A", False, checks=suite("failure"))
    for head, scenario in (("B", "load"), ("C", "render")):
        trial(o, head, checks=suite("passed"))
        record = {"head": head, "status": "failed", "code": 1, "mode": "auto",
                  "criteria_contract": "same", "criteria_ids": ids,
                  "metrics": [{"id": key, "ok": key != "latency" or head == "C"} for key in ids],
                  "violations": [{"kind": "latency", "scenario": scenario}]}
        o.setdefault("measures", []).append(record)
        o.update(search.update({"oneshot": o}, {"measures": o["measures"]}))
        item = o["rrsi"]["history"][-1]
        decision = search.plan(o, "build", head, 4)
        payload = _parse_rrsi_block(search.context(o, decision))
        assert item["verdict"] == "rejected" and item["violation_ids"] and not payload["criteria"]["value"]
        assert search.measured_score(record) is None
        assert payload["progress"] == (head == "B")
        assert decision["incumbent"] == payload["reference"]["head"] == "B"
        assert not decision.get("incumbent_stalled")
        if head == "B":
            assert payload["criteria"]["required"]["measure"]["failed"] == ["latency"]
            assert "measure.render" in payload["reference"]["preserve"]


def test_metric_gain_with_a_swapped_violation_keeps_both_references():
    o = {}
    for head, scenario in (("first", "load"), ("mixed", "render")):
        trial(o, head)
        record = {"head": head, "status": "failed", "mode": "auto",
                  "metrics": [{"id": "one", "ok": True}, {"id": "two", "ok": head == "mixed"}],
                  "violations": [{"kind": "latency", "scenario": scenario, "detail": "private diagnostic"}]}
        o.setdefault("measures", []).append(record)
        o.update(search.update({"oneshot": o}, {"measures": o["measures"]}))
    first, mixed = map(search.measured_score, o["measures"])
    assert not search.dominates(mixed, first) and not search._advances(mixed, first)
    assert search._parent(o)["head"] == "first"
    assert search.plan(o, "build", "mixed", 4)["incumbent"] == "first"
    assert not o["rrsi"]["history"][-1]["progress"]
    assert "private diagnostic" not in str(o["rrsi"]) + str(mixed)


def test_measured_pareto_requires_strict_progress_without_losing_a_required_metric():
    best = {"passed_metrics": ["a"], "violations": 1, "max_step_s": 3}
    assert search.dominates(best, None) and not search.dominates(best, best)
    assert search.dominates({**best, "passed_metrics": ["a", "b"]}, best)
    assert search.dominates({**best, "violations": 0}, best)
    assert not search.dominates({**best, "passed_metrics": ["b", "c"], "max_step_s": 1}, best)
    assert not search.dominates({**best, "passed_metrics": ["a", "b"], "violations": 2}, best)
    assert not search.dominates({**best, "violations": 0, "max_step_s": 4}, best)


def test_stalls_try_different_hypotheses_on_reduced_budgets_without_leaking_to_other_lanes():
    o = {"active_slice": "S1", "modules": ["M1", "M2", "M3"]}
    first, second, third = [trial(o, f"h{i}", ok=False) for i in range(3)]
    assert [x["budget"] for x in [first, second, third]] == [3, 2, 1]
    assert len({first["method"], second["method"], third["method"]}) == 3 and third["explore"]
    assert not third["incumbent"] and "same gate failure" not in str(o["rrsi"])
    assert search.plan({**o, "active_slice": "S2"}, "build", "", 3)["round"] == 1
    assert oneshot_slice.split({"rrsi": o["rrsi"]})[1] == {}


def test_new_measure_repair_targets_active_gap_without_replaying_initial_pin():
    o = {"active_slice": "S1", "tests_head": "pin", "modules": ["M1"],
         "models": {"build": {"model": "codex:gpt-6.3-astra", "effort": "max"}},
         "rrsi": {"history": [{"stage": "tests", "scope": "tests", "head": "pin",
                               "evaluation": {"failed": ["initial_red"]}}]}}
    assert trial(o, "built")["targets"] == ["initial_red"]
    brief = {"measure_gap": {"metric_id": "coverage"}, "suspected_boundaries": [{"module": "M2"}],
             "affected_requirements": ["R2"]}
    word = {"defect": True, "slice": "S1", "text": "missed flow", "ts": 2, "brief": brief}
    o.update(fix="measure", measures=[{"head": "built", "status": "passed", "ts": 1}],
             told=[word], last_defect_brief={"ts": 3, "brief": brief, "raw": [word["text"]]})

    def targets(state):
        decision = search.plan(state, "build", "built", 3)
        payload = _parse_rrsi_block(search.context(state, decision))
        assert decision["round"] == 1 and decision["targets"] == payload["targets"]
        assert "criteria" not in payload
        return decision["targets"]

    assert targets(o) == ["coverage", "M2", "R2"]
    assert targets({**o, "models": {}})[0] == "coverage"
    assert targets({**o, "active_slice": "S2"}) == ["M1"]
    o["measures"].append({"head": "built", "status": "passed", "ts": 4})
    assert targets(o) == ["M1"]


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
    prompt = search.context(o, after)
    assert first == after and "only the reported blocker" in prompt
    assert "correct only the report" in prompt and "Resubmission repeats the full gate" in prompt
    assert "shared production boundary" in prompt and "evidence the prerequisite changed" in prompt
    assert o["rrsi"]["history"][-1]["tokens"] == 102
    o.update(fix="review", reviews=[{"verdict": "refuse", "findings": [
        {"area": "storage", "severity": "P1", "breaks": ["R9"]}]}])
    assert search.plan(o, "build", "candidate", 3)["targets"] == ["R9"]


def test_changed_junit_roster_keeps_proven_head_and_aligns_losses():
    from copy import deepcopy

    o = {"tests_head": "pins"}
    original = [f"private-{i:03}" for i in range(258)]
    expanded = ["added", "another", *original]

    def attempt(state, head, names, failures=(), skip=(), steps=0, accepted=False):
        checks = search.junit_result([("suite", name, "path", "failure" if name in failures else
                                       "skipped" if name in skip else "passed") for name in reversed(names)], "full")
        state["inflight"] = {"experiment": search.plan(state, "build", "base", 6)}
        run = SimpleNamespace(author_calls=[], halt=threading.Event(), trial_head=head, checks=checks,
                              passed=accepted, stop_detail="" if accepted else "rejected")
        if steps:
            run.startup = (head, "launch", True)
            stages = ("load", "render", "export")
            run.smoke_observation = (head, "fixed", stages, stages[:steps], "" if accepted else stages[steps])
        if accepted:
            state["built_head"] = head
        preview = search.retry_progress(state, run, head)
        state.update(search.complete(state, run, {}, 1))
        item = state["rrsi"]["history"][-1]
        if not accepted:
            assert item["progress"] == preview
        prompt = search.context(state, search.plan(state, "build", head, 6))
        assert "private-" not in json.dumps(item) and checks["case_ids"][0] not in prompt
        return _parse_rrsi_block(prompt)

    attempt(o, "proven", original, steps=1)
    legacy = deepcopy(o)
    legacy["rrsi"]["history"][0]["checks"].pop("case_ids")
    broken = attempt(o, "broken", expanded, original[3:6])
    ref = broken["reference"]
    assert not broken["progress"] and ref["head"] == "proven"
    assert broken["criteria"]["required"]["tests.full"]["failed"] == [5, 6, 7]
    assert ref["lost"] == ["tests.full.3", "tests.full.4", "tests.full.5", "tests.full"]
    assert ref["unobserved"] == ["startup", "smoke.load"]
    omitted = attempt(o, "missing", expanded[:-1], skip=original[:1], steps=2)
    assert not omitted["progress"] and omitted["reference"]["unobserved"] == [
        "tests.full.0", "tests.full.257", "tests.full"]
    same = attempt(o, "expanded", expanded, steps=1)
    assert not same["progress"] and same["reference"]["head"] == "expanded"
    assert attempt(o, "repaired", expanded, steps=2)["progress"]
    unknown = attempt(legacy, "unknown", expanded, original[3:6])
    ref = unknown["reference"]
    assert not unknown["progress"] and ref["head"] == "proven" and "unmapped" in ref["roster"]
    assert ref["lost"] == ["tests.full"] and unknown["criteria"]["required"]["tests.full"]["failed"] == [5, 6, 7]
    final = attempt(legacy, "complete", expanded, steps=3, accepted=True)
    assert not final["progress"] and final["reference"]["head"] == "complete"


def test_rejected_build_front_uses_real_commits_for_binary_progress_and_guidance(world):  # noqa: F811
    from main import oneshot_build as build, oneshot_spec
    from test_oneshot_front_build import Run, edit

    store = oneshot_spec.store("budget")
    store.put(stage="build-front", working="build-front", front_head=build.head(world))

    def attempt(label, failures):
        decision = search.plan(store.get(), "build-front", build.head(world), 3)
        store.put(inflight={"experiment": decision})
        head = edit(world, "desktop/Reader.kt", label)
        run = Run()
        run.author_calls = []
        run.checks = search.junit_result([("suite", f"{i:03}", "file", "failure" if i in failures else "passed")
                                          for i in range(622)], "full")
        record = oneshot_spec.spec_of("budget")
        assert build.judged_turn(world, run, record, "", "build-front", {}, f"gate failure {label}")
        store.put(**search.complete(store.get(), run, {}, 1))
        state = store.get()
        item = state["rrsi"]["history"][-1]
        assert item["verdict"] == "rejected" and item["head"] == head
        assert item["summary"] == "edit screen" and item["audit"]["patch_sig"]
        assert item["audit"]["touched_files"] == ["desktop/Reader.kt"]
        required = item["criteria"]["required"]
        assert item["criteria"]["value"] == required["gate"]["value"] == required["tests.full"]["value"] == 0
        assert required["tests.full"]["count"] == 622 and required["tests.full"]["failed"] == list(failures)
        return head[:12], _parse_rrsi_block(search.context(state, search.plan(state, "build-front", head, 3)))

    first, initial = attempt("initial", range(616, 622))
    assert initial["reference"]["head"] == first and not initial["progress"]
    better, improved = attempt("repair", [621])
    assert improved["reference"]["head"] == better and improved["progress"] == 1
    other, mixed = attempt("alternative", [0])
    assert not mixed["progress"] and mixed["reference"]["head"] == better
    assert mixed["reference"]["example"]["head"] == other and mixed["reference"]["lost"] == ["tests.full.0"]


def test_refused_tests_capture_the_commit_but_never_substitute_the_base(world, monkeypatch):  # noqa: F811
    from main import oneshot_build as build, oneshot_spec
    from test_oneshot_front_build import Run, edit

    store = oneshot_spec.store("budget")
    decision = search.plan(store.get(), "tests", build.head(world), 3)
    store.put(stage="tests", working="tests", inflight={"experiment": decision})
    head = edit(world, "test_contract.py", "def test_contract(): assert False")
    run = Run()
    assert build.judged_turn(world, run, oneshot_spec.spec_of("budget"), "", "tests", {}, "failed")
    assert run.trial_head == head and run.touched_files == ["test_contract.py"]

    def unread(path):
        raise OSError("unreadable HEAD")

    monkeypatch.setattr(build, "head", unread)
    run = Run()
    assert build.judged_turn(world, run, oneshot_spec.spec_of("budget"), "", "tests", {}, "failed")
    assert run.trial_head == "" and store.get()["attempts"] == 2


def test_sliced_build_front_accepts_only_the_front_built_head():
    o = {"slices": [{"id": "S1", "status": "merged"}], "built_head": None, "front_head": "design"}
    o["inflight"] = {"experiment": search.plan(o, "build-front", "design", 3)}
    o["front_built_head"] = "b" * 40
    run = SimpleNamespace(passed=True, author_calls=[], halt=threading.Event(),
                          checks=search.junit_result([("suite", "case", "file", "passed")], "full"))
    item = search.complete(o, run, {}, 1)["rrsi"]["history"][-1]
    assert item["verdict"] == "accepted" and item["head"] == o["front_built_head"]
    assert item["criteria"]["value"] == 1
    assert item["criteria"]["required"]["gate"]["value"] == item["criteria"]["required"]["tests.full"]["value"] == 1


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


def test_review_streaks_require_one_common_blocker_in_the_same_measurement_cycle():
    def refusal(ts, area="route", path="router.kt", **fields):
        return {"verdict": "refuse", "ts": ts, "findings": [
            {"area": area, "location": f"{path}:{ts}", "severity": "P1", **fields}]}

    def count(*reviews, **fields):
        return search.telemetry({"reviews": reviews, **fields})["convergence"]["review_whack_a_mole_streaks"]

    a, b, c = refusal(1), refusal(3), refusal(4)
    assert count(a, {"verdict": "approve", "ts": 2}, b, c) == 0
    assert count(a, b, c, measures=[{"status": "passed", "ts": 2}]) == 0
    assert count(a, b, c, measures=[{"manual": True, "ts": 2}]) == 1
    assert count(a, b, c, rulings={"route": {"keep": "build"}}) == 0
    assert count(a, refusal(2, later={"what": "UI"}), c) == 0
    assert count(a, refusal(2, device={"kind": "android"}), c) == 0
    assert count(a, refusal(2, area="second"), refusal(3, area="third"), c) == 1
    assert count(a, b, refusal(4, path="other.kt")) == 1
    assert count(a, refusal(2, area="second"), refusal(3, area="second", path="other.kt")) == 0


def test_convergence_keeps_failed_scopes_and_isolates_the_displayed_fix_from_its_slice():
    from main import oneshot_review

    active = {"id": "F1", "slice": "S1", "resume_slice": "S2"}
    trial(active, "pass")
    active["tests_head"] = "new"
    trial(active, "fail", ok=False)
    trial(active, "pending", review_only=True)
    other = {"id": "S1"}
    trial(other, "other")
    spec = {"oneshot": {"slices": [other, {"id": "S2"}], "fixes": [active], "active_slice": "F1"}}
    conv = oneshot_review._rrsi_telemetry_view(spec)["rrsi_telemetry"]["convergence"]
    assert conv["active_slice"] == "F1" and conv["scopes_total"] == conv["scopes_evaluated"] == 2
    assert conv["first_try_gate_rate"] == 1 and conv["first_try_over_evaluated"] == 0.5
    assert conv["by_lane"]["fixes"]["F1"]["first_try_over_evaluated"] == 0.5
    assert conv["by_lane"]["slices"]["S1"]["first_try_over_evaluated"] == 1
    assert conv["by_lane"]["slices"]["S2"]["first_try_over_evaluated"] is None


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


def test_measurement_and_rrsi_judge_the_same_metrics_without_discarding_observations():
    from main.oneshot_measure_episodes import failed_metrics, judged_metrics

    o = {"tests_head": "pins", "design": {"tests": []}}
    trial(o, "a")
    rows = [{"id": "lookup", "ok": True, "person": False},
            {"id": "embedding_api_probe", "ok": False, "informational": True},
            {"id": "wifi", "ok": False, "person": True}]
    rec = {"head": "a", "tests_head": "pins", "mode": "auto", "metrics": rows}
    rec["status"] = "passed" if all(m["ok"] for m in judged_metrics(rec, "auto")) else "failed"

    def assessed(**changes):
        return search.update({"oneshot": o}, {"measures": [{**rec, **changes}]})["rrsi"]["history"][-1]

    assert rec["status"] == "passed" and not failed_metrics(rec)
    assert assessed()["evaluation"] == {"level": 2, "evidence": "measure", "failed": [], "verified": ["lookup"]}
    assert len(rec["metrics"]) == 3 and rows[1]["ok"] is False
    assert assessed(mode="owner", status="owner")["evaluation"]["failed"] == ["wifi"]
    assert assessed(mode="owner", status="owner", metrics=rows[:2], owner={"approve": True})["evaluation"]["level"] == 2
    assert assessed(owner={"approve": False})["verdict"] == "rejected"
    assert assessed(metrics=[{"id": "lookup", "ok": False}])["evaluation"]["failed"] == ["lookup"]
    assert assessed(metrics=[{"id": "lookup"}])["verdict"] == "rejected"
    assert assessed(status="failed")["verdict"] == "rejected"
    assert assessed(violations=["recall_collapse"])["verdict"] == "rejected"
    o["design"]["tests"] = [{"test_name": "lookup", "after_measure": {
        "file": "Test.kt", "classname": "Test", "episode": "core"}}]
    assert assessed()["verdict"] == "rejected"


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


def test_disputed_refusal_does_not_poison_an_approved_measured_candidate():
    o = {"tests_head": "pins", "design": {"tests": []}}
    spec = {"oneshot": o}
    trial(o, "h")
    o["measures"] = [{"status": "owner", "mode": "owner", "head": "h", "owner": {"approve": True}}]
    o.update(search.update(spec, {"measures": o["measures"]}))
    refusal = {"head": "h", "verdict": "refuse", "findings": [{"severity": "P1", "area": "filter", "breaks": ["R1"]}]}
    o.update(search.update(spec, {"reviews": [refusal], "stage": "conflict"}))
    assert not o["rrsi"]["selected"] and o["rrsi"]["history"][-1]["evaluation"]["level"] == 2
    assert search.update(spec, {"reviews": [refusal], "stage": "build"})["rrsi"]["history"][-1]["verdict"] == "rejected"
    o.update(search.update(spec, {"reviews": [refusal, {"head": "h", "verdict": "approve"}]}))
    assert o["rrsi"]["selected"] == "h"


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


def _parse_rrsi_block(prompt: str) -> dict:
    body = prompt.split("```rrsi-context\n", 1)[1].split("\n```", 1)[0]
    return json.loads(body)


def _measured(o, head, passed, seconds, **kwargs):
    trial(o, head, **kwargs)
    record = {"head": head, "status": "failed", "mode": "auto", "timings": {"fast": 1, "slow": seconds},
              "timing_limits": {"fast": 4, "slow": 10},
              "metrics": [{"id": k, "ok": k in passed} for k in ("a", "b", "c")]}
    o.setdefault("measures", []).append(record)
    o.update(search.update({"oneshot": o}, {"measures": o["measures"]}))
    return o["rrsi"]["history"][-1]


def test_measure_archive_retains_both_extremes_and_never_selects_a_release():
    o = {"rrsi": {"history": []}, "fix": "measure"}
    a = _measured(o, "fast", "a", 3)
    assert a["score"] == {"passed_count": 1, "violation_count": 0, "max_step_s": 3,
                          "worst_latency_ratio": 0.3, "tokens_total": 102}
    _measured(o, "coverage", "ab", 8)
    _measured(o, "worse", "a", 9)
    state = o["rrsi"]
    assert {s["head"] for s in state["pareto_front"]} == {"fast", "coverage"}
    decision = search.plan(o, "build", "worse", 3)
    assert decision["incumbent"] in {"fast", "coverage"} and not state["selected"]
    assert search.plan({**o, "tests_head": "repinned"}, "build", "worse", 3)["incumbent"] == ""
    assert search.measured_score({**o["measures"][0], "timing_limits": {}})["worst_latency_ratio"] is None
    assert search.measured_score({**o["measures"][0], "partial": True}) is None
    assert search.update({"oneshot": o}, {"measures": o["measures"]})["rrsi"] == state


def test_bounded_front_and_lexicase_ignore_missing_cases_and_never_impute_zero():
    front = []
    for i in range(1, 8):
        front = search.pareto_front(front, {"head": str(i), "passed_count": i, "worst_latency_ratio": i / 10})
    assert len(front) == 4 and {"1", "7"} <= {s["head"] for s in front}
    assert search.epsilon_lexicase_select([]) is None
    absent = [{"head": "missing"}, {"head": "null", "tokens_total": None}]
    assert search.epsilon_lexicase_select(absent) in absent
    known = {"head": "measured", "tokens_total": 500}
    assert search.epsilon_lexicase_select([*absent, known]) == known
    rows = [{"head": str(i), "tokens_total": i} for i in (100, 101, 400)]
    for seed in range(12):
        assert search.epsilon_lexicase_select(rows, mad_epsilon=False, seed=seed) == rows[0]
        assert search.epsilon_lexicase_select(rows, seed=seed) == search.epsilon_lexicase_select(rows[::-1], seed=seed)
    assert {search.epsilon_lexicase_select(rows, seed=i)["head"] for i in range(12)} == {"100", "101"}


def test_reflection_is_optional_and_scored_only_against_observed_results():
    o = {"fix": "measure"}
    _measured(o, "first", "a", 6, tokens=98)
    fields = {"corrective": "restore b", "preservative": "keep a", "transfer": "all inputs",
              "predicted_affected": ["b", "c", "missing"]}
    report = "```done-report\n" + json.dumps([{"item": "check", "pass": True, **fields}]) + "\n```"
    item = _measured(o, "next", "b", 6, tokens=148, text=report)
    assert all(item[k] == v for k, v in fields.items())
    assert item["scoreboard"] == {"verified": ["b"], "failed": ["c"], "unobserved": ["missing"], "regressed": ["a"]}
    assert item["delta_tokens_rel"] == 0.5 and not item["cost_bloated"]
    assert not item["progress"]  # The gain on b does not compensate for losing a.
    trial(o, "valid", text='```done-report\n[{"item":"check","pass":true,"transfer":3}]\n```')
    assert o["rrsi"]["history"][-1]["verdict"] == "accepted"
    assert "transfer" not in o["rrsi"]["history"][-1]


def test_cost_and_three_failed_rounds_advise_simplification_and_recover_on_progress():
    o = {"rrsi": {"history": []}}
    def fail(head, tokens=98):
        trial(o, head, False, tokens, files=("one.py", "one.py"))
        return o["rrsi"]["circuit_breaker"]
    assert fail("a")["state"] == "CLOSED" and not o["rrsi"]["prune_set"]
    assert fail("b", 123)["state"] == "CLOSED" and not o["rrsi"]["history"][-1]["cost_bloated"]
    assert o["rrsi"]["prune_set"] == ["one.py"]
    opened = fail("c", 198)
    assert opened["state"] == "OPEN" and opened["consecutive_no_progress"] == opened["consecutive_same_error"] == 3
    assert o["rrsi"]["history"][-1]["cost_bloated"]
    dec = search.plan(o, "build", "c", 3)
    assert (dec["mode"], dec["method"]) == ("shift", "simplify")
    prompt = search.context(o, dec)
    assert _parse_rrsi_block(prompt)["prune_set"] == ["one.py"]
    assert all(k in prompt for k in ("corrective", "preservative", "transfer", "remove dead workarounds"))
    assert fail("d")["state"] == "HALF_OPEN" and not o.get("stopped")
    trial(o, "e")
    cb = o["rrsi"]["circuit_breaker"]
    assert cb["state"] == "CLOSED" and cb["consecutive_same_error"] == cb["consecutive_no_progress"] == 0
    assert not o["rrsi"]["prune_set"] and not o.get("stopped")


def test_measure_gain_clears_the_prune_set_and_duplicate_saves_never_charge_twice():
    o = {}
    for head in ("base", "one", "two", "three"):
        _measured(o, head, "a", 6, files=("cache.py",))
        o.update(search.update({"oneshot": o}, {"measures": o["measures"]}))
    assert o["rrsi"]["circuit_breaker"]["state"] == "OPEN"
    assert o["rrsi"]["prune_set"] == ["cache.py"]
    _measured(o, "better", "ab", 6, files=("cache.py",))
    assert o["rrsi"]["circuit_breaker"]["state"] == "CLOSED" and not o["rrsi"]["prune_set"]


def test_cost_guides_the_method_before_opening_and_pruning_uses_only_three_rounds():
    o = {}
    trial(o, "a", False, tokens=98, files=["old.py"])
    trial(o, "b", False, tokens=124, files=["old.py"])
    assert o["rrsi"]["history"][-1]["delta_tokens_rel"] == 0.26
    assert search.plan(o, "build", "b", 3)["method"] == "simplify"
    for head in ("c", "d"):
        trial(o, head, False, tokens=None, files=["recent.py"])
    assert o["rrsi"]["prune_set"] == ["recent.py"]
    last = o["rrsi"]["history"][-1]
    assert last["delta_tokens_rel"] is None and not last["cost_bloated"]
    assert "prune_set" not in search.plan({**o, "active_slice": "other"}, "build", "d", 3)


def test_noisy_measurement_never_selects_or_blacklists_the_trial():
    o = {}
    trial(o, "head")
    record = {"head": "head", "status": "failed", "metrics": [{"id": "step", "ok": False}], "rrsi_noise": True}
    state = search.update({"oneshot": o}, {"measures": [record]})["rrsi"]
    assert state["history"][-1]["verdict"] == "pending"
    assert not state.get("forbidden_paths") and not state.get("selected")


def test_speculative_metric_gain_allows_jitter_but_never_loses_a_verified_metric():
    best = {"passed_metrics": ["a"], "violations": 0, "max_step_s": 10, "tokens_total": 100}
    better = {**best, "passed_metrics": ["a", "b"], "max_step_s": 12}
    assert search._advances(better, best) and not search.dominates(better, best)
    assert not search._advances({**better, "max_step_s": 12.1}, best)
    assert not search._advances({**better, "passed_metrics": ["b"]}, best)
    assert not search._advances({**best, "tokens_total": 85}, best)
    assert search._advances({**best, "tokens_total": 84}, best)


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
    block = _parse_rrsi_block(search.context(o, next_plan))
    assert block["schema"] == "rrsi-context/2"
    assert block["recent"][-1]["sum"] == "Ground card summaries independently"
    assert block["recent"][-1]["failed"] == ["R24", "M9"]


def test_escalation_stop_with_stale_review_head_records_blocked_not_pending():
    o = {"tests_head": "pins", "review_head": "old_reviewed", "stopped": {"reason": "block", "detail": "pin"}}
    decision = search.plan(o, "build", "old_reviewed", 3)
    o["inflight"] = {"experiment": decision}
    run = SimpleNamespace(passed=False, author_calls=[], trial_head="", checks={},
                          halt=threading.Event(), stop_detail="")
    o.update(search.complete(o, run, {"meta": {"tokens": {"in": 50, "out": 2}}}, 1.0))
    item = o["rrsi"]["history"][-1]
    assert item["verdict"] == "blocked" and item["head"] == ""


def test_partial_recovery_resets_stalls_but_keeps_failed_patch_memory():
    o = {"tests_head": "pins"}

    def attempt(head, recovered, tokens):
        o["inflight"] = {"experiment": search.plan(o, "build", "base", 6)}
        checks = search.junit_result([("suite", "case", "file", "passed" if recovered else "failure")], "full")
        run = SimpleNamespace(author_calls=[], halt=threading.Event(), trial_head=head, checks=checks,
                              patch_sig=head, stop_detail="rejected")
        if recovered:
            run.startup = (head, "launch", True)
            run.smoke_observation = (head, "fixed", ("load", "export"), ("load",), "export")
        o.update(search.complete(o, run, {"meta": {"tokens": {"in": tokens, "out": 2}}}, 1))
        return search.plan(o, "build", head, 6)

    attempt("old", False, 100)
    attempt("broken", False, 100)
    next_dec = attempt("fixed", True, 100)
    assert o["rrsi"]["circuit_breaker"]["consecutive_no_progress"] == 0
    assert next_dec["incumbent"] == "fixed" and not next_dec.get("incumbent_stalled")
    assert _parse_rrsi_block(search.context(o, next_dec))["mode"] != "shift"
    assert search.check_pruned_repeat(o, "old", [], "other")
    assert not attempt("tie", True, 50).get("incumbent_stalled")
    stalled = attempt("cheaper", True, 25)
    assert stalled["incumbent"] == "cheaper" and stalled["incumbent_stalled"]
    assert _parse_rrsi_block(search.context(o, stalled))["mode"] == "shift"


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


def test_outcome_memory_distinguishes_a_repeated_miss_from_a_proven_loss():
    o = {"tests_head": "pins"}
    o["inflight"] = {"experiment": search.plan(o, "build", "base", 5)}
    run = SimpleNamespace(author_calls=[], halt=threading.Event(), trial_head="early", patch_sig="timer",
                          trial_summary="Adjust timer", failed_cases=["unrelated_check"], stop_detail="rejected")
    o.update(search.complete(o, run, {}, 1))
    for head in ("reference", "equal", "repeat", "lost"):
        trial(o, head, summary="Queue input earlier" if head == "repeat" else "")
        record = {"head": head, "status": "failed", "mode": "auto", "criteria_contract": "same",
                  "metrics": [{"id": "load", "ok": head != "lost"}, {"id": "latency", "ok": False}]}
        o.setdefault("measures", []).append(record)
        o.update(search.update({"oneshot": o}, {"measures": o["measures"]}))

    o["fix"] = "measure"
    history = o["rrsi"]["history"]
    history.insert(-1, {"scope": history[-1]["scope"], "verdict": "blocked", "head": "blocked"})
    history.append({"scope": history[-1]["scope"], "verdict": "interrupted", "head": "stopped"})
    decision = search.plan(o, "build", "lost", 5)
    assert decision["incumbent"] == "reference" and decision["incumbent_stalled"]
    prompt = search.context(o, decision)
    block = _parse_rrsi_block(prompt)
    assert [r["head"] for r in block["recent"]] == ["reference", "equal", "repeat", "lost"]
    recent = next(r for r in block["recent"] if r["head"] == "repeat")
    assert recent["untrusted_change"] == "Queue input earlier" and recent["failed"] == ["latency"]
    assert "earliest eligible event" in prompt and "limiting step" in prompt and "Adjust timer" not in prompt
    current = block["forbidden_paths"]
    assert "Queue input earlier" not in str(current)
    by_head = {h: p for p in current for h in p["rejected_heads"]}
    assert by_head["early"]["reason"] == "no_progress" and "unrelated_check" in by_head["early"]["failed_because"]
    assert by_head["equal"]["reason"] == "repeated_failure" and by_head["repeat"]["count"] == 2
    assert by_head["lost"]["reason"] == "regression_vs_incumbent" and "load" in by_head["lost"]["failed_because"]
    o["told"] = [{"ts": 1, "text": "New repair", "defect": True}]
    persisted = _parse_rrsi_block(search.context(o, search.plan(o, "build", "lost", 5)))["forbidden_paths"]
    assert "unrelated_check" in str(persisted) and "Adjust timer" not in str(current + persisted)
    assert all("identical" in entry["rule"] for entry in current + persisted)
    assert search.check_pruned_repeat(o, "timer", [], "another")
    assert o["rrsi"]["history"][0]["summary"] == "Adjust timer"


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
    for idx, (head, summary, reason, sig) in enumerate([
        ("bad1", "Split OR tokens on middle dot", "1-char fragment matched unrelated titles", "sig_bad_1"),
        ("bad2", "Add regex stopword list", "Regex guard still dropped valid nonfiction", "sig_bad_2"),
    ], 1):
        dec = search.plan(o, "build", head, 4)
        o.update(inflight={"experiment": dec}, review_head=head)
        run = SimpleNamespace(passed=True, author_calls=[], trial_head=head, trial_summary=summary,
                              patch_sig=sig, touched_files=["core/HybridDeepSearchEngine.kt"],
                              checks={}, halt=threading.Event(), stop_detail="")
        o.update(search.complete(o, run, {"meta": {"tokens": {"in": 100, "out": 5}}}, 2.0))
        o.update(search.update({"oneshot": o}, {"reviews": [{
            "head": head, "verdict": "refuse",
            "findings": [{"severity": "P1", "area": f"topic-filter-{idx}",
                          "location": "core/HybridDeepSearchEngine.kt:604", "reason": reason, "breaks": ["R16"]}],
        }]}))
    next_dec = search.plan(o, "build", "bad2", 4)
    assert next_dec["mode"] == "shift"
    assert next_dec["hotspots"] == [{"file": "core/HybridDeepSearchEngine.kt", "failures": 2, "action": "shift_upstream_or_replace"}]
    assert len(next_dec["pruned_hypotheses"]) == 2
    assert all(p["reason"] == "regression_vs_incumbent" for p in next_dec["pruned_hypotheses"])
    assert next_dec["incumbent"] == "good0" and next_dec["incumbent_stalled"] is True

    # Context emits compact machine-readable JSON schema (easy even for lightweight models).
    block = _parse_rrsi_block(search.context(o, next_dec))
    assert block["schema"] == "rrsi-context/2" and block["mode"] == "shift"
    assert [p["id"] for p in block["forbidden_paths"]] == ["P1", "P2"]
    assert block["forbidden_paths"][0]["tried"] == "Split OR tokens on middle dot"
    assert block["forbidden_paths"][1]["tried"] == "Add regex stopword list"
    assert "patch_sigs" not in block["forbidden_paths"][0]
    assert block["hotspots"][0]["file"] == "core/HybridDeepSearchEngine.kt"
    assert block["incumbent"]["head"] == "good0"

    # Server-side guard mechanically blocks exact re-application of a pruned patch fingerprint.
    repeat_err = search.check_pruned_repeat(o, "sig_bad_1", ["core/HybridDeepSearchEngine.kt"], "bad3")
    assert "RRSI 가지치기 위반" in repeat_err and "sig_bad_1" in repeat_err and "bad1" in repeat_err
    assert search.check_pruned_repeat(o, "sig_fresh_new", ["core/HybridDeepSearchEngine.kt"], "bad3") == ""

    # Reviewer also receives the compact forbidden/pruned list.
    rev_pruned = search.review_pruned_text(o)
    assert '"id":"P1"' in rev_pruned and '"id":"P2"' in rev_pruned

    # Telemetry confirms RRSI activated on every trial and tracked zero unblocked repeats.
    tel = search.telemetry(o)
    assert tel["schema"] == "rrsi-context/2"
    assert tel["activated_trials"] == tel["scope_trials"] == 3
    assert len(tel["active_pruned"]) == 2 and tel["unblocked_patch_repeats"] == 0
    assert tel["block_disjoint"] is True
    assert tel["level_trajectory"] == [1, 0, 0]


def test_pruning_never_drops_an_improving_step():
    def results(*outcomes):
        return search.junit_result([("suite", str(i), "test", value) for i, value in enumerate(outcomes)], "full")
    o = {"tests_head": "pins"}
    trial(o, "h1", ok=False, checks=results("failure", "failure", "passed"))
    o["rrsi"]["history"][-1]["failed_hypotheses"] = [{"file": "a.kt", "area": "x", "why": "2 tests failed"}]
    trial(o, "h2", ok=False, checks=results("passed", "failure", "passed"))
    o["rrsi"]["history"][-1]["failed_hypotheses"] = [{"file": "a.kt", "area": "y", "why": "1 test failed"}]
    dec = search.plan(o, "build", "h2", 4)
    # h2 strictly improved over h1 (2 red -> 1 red), so h2 must NOT be pruned.
    pruned_heads = [h for p in dec.get("pruned_hypotheses", []) for h in p.get("rejected_heads", [])]
    assert "h1" in pruned_heads and "h2" not in pruned_heads


def test_smoke_failure_targets_the_observed_stage_without_banning_the_startup_repair():
    title = "Repair the startup pipe"
    old = {"tried": title, "failed_because": title, "file": "private/path.py", "area": "build",
           "rejected_heads": ["old"], "patch_sigs": ["previous"]}
    o = {"tests_head": "pins", "rrsi": {"forbidden_paths": [old]}}
    o["inflight"] = {"experiment": search.plan(o, "build", "base", 4)}
    run = SimpleNamespace(author_calls=[], halt=threading.Event(), trial_head="new", trial_summary=title,
                          patch_sig="patch", touched_files=["private/path.py"], stop_detail="private output",
                          startup=("new", "launch", True), smoke_failure={"stage": "finish", "cause": "private output"},
                          smoke_observation=("new", "same", ("prepare", "finish"), ("prepare",), "finish"))
    o.update(search.complete(o, run, {}, 1))
    decision = search.plan(o, "build", "new", 4)
    payload = _parse_rrsi_block(search.context(o, decision))
    assert payload["targets"] == ["smoke.finish"] and "level" not in payload["incumbent"]
    assert payload["criteria"]["required"]["startup"]["value"] == 1
    assert payload["criteria"]["required"]["smoke"]["failed"] == ["finish"]
    assert title not in str(payload) and "private" not in str(payload)
    assert old in o["rrsi"]["forbidden_paths"]
    assert search.check_pruned_repeat(o, "patch", [], "repeat")
    old_guard = search.check_pruned_repeat(o, "previous", [], "repeat")
    assert old_guard and title not in old_guard
    assert not search.check_pruned_repeat(o, "fresh", ["private/path.py"], "other")


def test_patch_fingerprint_blocks_exact_oscillation_in_real_git_repo(tmp_path):
    from oneshot_fixtures import git, write

    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "config", "user.email", "t@example.com")
    git(repo, "config", "user.name", "Tester")
    write(repo, "app.py", "def f(x):\n    return x\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "base")

    # Commit 1: bad regex patch
    write(repo, "app.py", "def f(x):\n    return x + 1\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "bad patch 1")
    h1 = git(repo, "rev-parse", "HEAD").strip()
    sig1, files1 = search.patch_fingerprint(repo, h1)
    assert sig1 and files1 == ["app.py"]

    # Commit 2: revert to base
    write(repo, "app.py", "def f(x):\n    return x\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "revert")

    # Commit 3: re-apply exact same bad patch (with trivial extra spaces)
    write(repo, "app.py", "def f(x):\n    return   x + 1  \n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "bad patch repeat")
    h3 = git(repo, "rev-parse", "HEAD").strip()
    sig3, files3 = search.patch_fingerprint(repo, h3)
    assert sig3 == sig1 and files3 == ["app.py"]

    # Commit 4: genuinely different structural fix
    write(repo, "app.py", "def f(x):\n    return max(0, x)\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "structural fix")
    h4 = git(repo, "rev-parse", "HEAD").strip()
    sig4, _ = search.patch_fingerprint(repo, h4)
    assert sig4 and sig4 != sig1

    o = {"tests_head": "pins", "rrsi": {"history": [{
        "scope": search.scope({"tests_head": "pins"}, "build"),
        "stage": "build", "round": 1, "head": h1, "verdict": "rejected",
        "summary": "bad patch 1", "audit": {"patch_sig": sig1},
        "failed_hypotheses": [{"file": "app.py", "area": "calc", "why": "off by one"}],
    }]}}
    assert "RRSI 가지치기 위반" in search.check_pruned_repeat(o, sig3, files3, h3)
    assert search.check_pruned_repeat(o, sig4, ["app.py"], h4) == ""


def test_verify_head_reconciles_legacy_pending_scope_after_upgrade():
    o = {
        "tests_head": "pins",
        "built_head": "cand9",
        "review_head": None,
        "rrsi": {
            "history": [{
                "scope": "legacy_pre_upgrade_scope",
                "stage": "build",
                "round": 1,
                "method": "reuse",
                "targets": ["R1"],
                "head": "cand9",
                "verdict": "pending",
                "seconds": 10.0,
                "tokens": 200,
                "edits": [{"component": "reuse"}],
            }]
        },
    }
    check = SimpleNamespace(verify_head="cand9", passed=True, checks={}, halt=threading.Event())
    out = search.complete(o, check, {}, 5.0)
    updated = out["rrsi"]["history"][-1]
    assert updated["scope"] == search.scope(o, "build")
    assert updated["verdict"] == "accepted" and updated["evaluation"]["level"] == 1


def test_rrsi_context_scopes_arbiter_rules_to_active_areas_and_caps_length():
    o = {
        "tests_head": "pins",
        "fix": "review",
        "reviews": [{"verdict": "refuse", "head": "h2", "findings": [
            {"severity": "P1", "area": "active area", "location": "a.kt:1", "reason": "broken", "breaks": ["R1"]}
        ]}],
        "rulings": {
            "stale area": {
                "area": "stale area", "by": "arbiter", "arbiter_round": 2,
                "verification": ["stale check " + "x" * 400], "alternatives": ["stale alt " + "y" * 400],
            },
            "active area": {
                "area": "active area", "by": "arbiter", "arbiter_round": 2,
                "verification": ["active check " + "z" * 400], "alternatives": ["active alt " + "w" * 400],
            },
        },
    }
    dec = search.plan(o, "build", "h2", 3)
    block = _parse_rrsi_block(search.context(o, dec))
    areas = [r["area"] for r in block["arbiter_rules"]]
    assert areas == ["active area"]
    assert len(block["arbiter_rules"][0]["checks"][0]) <= 160
    assert len(block["arbiter_rules"][0]["alternatives"][0]) <= 180

    # A brand-new post-measurement owner defect turn with no active refusal/pruned areas
    # must NOT be bloated with stale pre-measurement arbiter_rules; settled contracts move to
    # compact 1-line `resolved_invariants`, strictly disjoint from `arbiter_rules` and `forbidden_paths`.
    fresh = {
        "tests_head": "pins",
        "fix": "measure",
        "measures": [{"n": 10, "status": "passed", "metrics": [{"id": "m1", "ok": True}]}],
        "rulings": o["rulings"],
    }
    fresh_dec = search.plan(fresh, "build", "h3", 3)
    fresh_block = _parse_rrsi_block(search.context(fresh, fresh_dec))
    assert "arbiter_rules" not in fresh_block
    assert {r["area"] for r in fresh_block["resolved_invariants"]} == {"stale area", "active area"}
    assert all(r["status"] == "resolved" for r in fresh_block["resolved_invariants"])
    assert len(search.context(fresh, fresh_dec).encode("utf-8")) < 1200


def test_two_block_disjoint_memory_separates_resolved_invariants_and_cross_cycle_forbidden_paths():
    # Cycle 1: an approach fails and is pruned into cross-cycle `forbidden_paths`, then a verified
    # milestone passes measurement (level=2) and an arbiter ruling settles the contract.
    o = {
        "tests_head": "pins",
        "told": [{"ts": 100, "text": "Fix topic filter", "defect": True}],
        "rulings": {
            "nonfiction-prose": {
                "area": "nonfiction-prose",
                "by": "arbiter",
                "arbiter_round": 1,
                "note": "Keep sentence-bounded token checks without regex blacklists. Extra details omitted.",
            },
            "active-defect-area": {
                "area": "active-defect-area",
                "by": "arbiter",
                "arbiter_round": 2,
                "verification": ["Must pass timeout recovery test"],
            },
        },
    }
    dec1 = search.plan(o, "build", "base0", 3)
    o.update(inflight={"experiment": dec1}, review_head="dead1")
    run1 = SimpleNamespace(passed=True, author_calls=[], trial_head="dead1",
                           trial_summary="Add regex blacklist", patch_sig="sig_dead_regex",
                           touched_files=["core/Filter.kt"], checks={}, halt=threading.Event(), stop_detail="")
    o.update(search.complete(o, run1, {"meta": {"tokens": {"in": 50, "out": 5}}}, 1.0))
    o.update(search.update({"oneshot": o}, {"reviews": [{
        "head": "dead1", "verdict": "refuse",
        "findings": [{"severity": "P1", "area": "nonfiction-prose", "location": "core/Filter.kt:10",
                      "reason": "Regex blacklist dropped valid nonfiction", "breaks": ["R16"]}],
    }]}))
    # Winning milestone passes gate + measurement (level=2).
    o.update(review_head=None)
    dec2 = search.plan(o, "build", "dead1", 3)
    o.update(inflight={"experiment": dec2}, built_head="win2")
    run2 = SimpleNamespace(passed=True, author_calls=[], trial_head="win2",
                           trial_summary="Sentence-bounded token checks", patch_sig="sig_win_2",
                           touched_files=["core/Filter.kt"], checks={}, halt=threading.Event(), stop_detail="")
    o.update(search.complete(o, run2, {"meta": {"tokens": {"in": 60, "out": 5}}}, 1.0))
    o.update(search.update({"oneshot": o}, {"measures": [{
        "n": 10, "head": "win2", "status": "passed", "tests_head": "pins",
        "metrics": [{"id": "m1", "ok": True}],
    }]}))

    # Cycle 2: a brand-new owner defect shifts `scope`, while `active-defect-area` is currently under review.
    o["told"].append({"ts": 200, "text": "Fix Chaekbada timeout", "defect": True})
    o.update(fix="review", reviews=[{"verdict": "refuse", "head": "h3", "findings": [
        {"severity": "P1", "area": "active-defect-area", "location": "core/Relay.kt:20",
         "reason": "Timeout aborts all portals", "breaks": ["R6"]}
    ]}])
    dec3 = search.plan(o, "build", "win2", 3)
    block = _parse_rrsi_block(search.context(o, dec3))

    # Block A (`resolved_invariants`) holds settled contracts + level>=2 milestone, NEVER active areas.
    res_areas = {r["area"] for r in block["resolved_invariants"] if r.get("area")}
    res_heads = {r["head"] for r in block["resolved_invariants"] if r.get("head")}
    assert "nonfiction-prose" in res_areas and "active-defect-area" not in res_areas
    assert "win2" in res_heads and "dead1" not in res_heads

    # Block B (`forbidden_paths`) persists cross-cycle dead-ends, NEVER overlapping resolved heads.
    forb_heads = {h for f in block["forbidden_paths"] for h in (f.get("rejected_heads") or ())}
    assert "dead1" in forb_heads and not (res_heads & forb_heads)

    # Cross-cycle repeat guard mechanically blocks re-applying `sig_dead_regex` even in the new scope!
    cross_err = search.check_pruned_repeat(o, "sig_dead_regex", ["core/Filter.kt"], "bad_repeat_cycle2")
    assert "교차 사이클 금지 경로" in cross_err and "sig_dead_regex" in cross_err
    assert search.check_pruned_repeat(o, "sig_brand_new", ["core/Relay.kt"], "ok_cycle2") == ""

    # Telemetry reports real computed `block_disjoint=True` and exposes both blocks.
    tel = search.telemetry(o)
    assert tel["block_disjoint"] is True
    assert tel["persisted_forbidden_count"] >= 1
    assert any(r.get("head") == "win2" for r in tel["resolved_invariants"])
    assert any("dead1" in (f.get("rejected_heads") or ()) for f in tel["forbidden_paths"])

    # Prefer concrete `verification[0]` over boilerplate `note`, and backfill legacy history without `forbidden_paths`.
    legacy = {
        "tests_head": "pins",
        "told": [{"ts": 300, "text": "New defect", "defect": True}],
        "rulings": {
            "nonfiction-prose": {
                "area": "nonfiction-prose",
                "by": "arbiter",
                "note": "리뷰어의 P1 지적은 객관적으로 타당합니다.",
                "verification": ["문장 경계 밖 단서가 소설 배제를 우회하지 않는다"],
            }
        },
        "rrsi": {
            "history": [{
                "scope": "old_scope",
                "stage": "build",
                "head": "dead_legacy_1",
                "verdict": "rejected",
                "summary": "regex hack",
                "failed_hypotheses": [{"file": "Filter.kt", "area": "nonfiction-prose", "why": "dropped valid books"}],
            }]
        },
    }
    legacy_tel = search.telemetry(legacy)
    assert legacy_tel["block_disjoint"] is True
    assert legacy_tel["resolved_invariants"][0]["keep"] == "문장 경계 밖 단서가 소설 배제를 우회하지 않는다"
    assert any("dead_legac" in (f.get("rejected_heads") or ()) for f in legacy_tel["forbidden_paths"])


def test_tests_stage_review_prep_pin_is_never_falsely_pruned_or_persisted_to_forbidden_paths():
    o = {"tests_head": "old_pins"}
    dec = search.plan(o, "tests", "base0", 3)
    # Server froze the newly updated red contract tests and entered `review_prep` to authorize production edits.
    o.update(inflight={"experiment": dec}, review_prep={"failed": ["T14", "T30", "T32"]})
    run = SimpleNamespace(passed=False, author_calls=[], trial_head="pin_commit_1",
                          trial_summary="Pin confirmed holdings contracts", patch_sig="sig_pin_1",
                          touched_files=["T32.kt"], checks={}, halt=threading.Event(),
                          stop_detail="review_prep authorized")
    o.update(search.complete(o, run, {"meta": {"tokens": {"in": 100, "out": 5}}}, 5.0))
    assert o["rrsi"]["history"][-1].get("pinned_tests") is True
    assert not o["rrsi"].get("forbidden_paths")
    next_dec = search.plan(o, "tests", "pin_commit_1", 3)
    assert not next_dec.get("pruned_hypotheses")
    # Also ensure any pre-existing `area == "tests"` forbidden entry is filtered out of build context.
    o["rrsi"]["forbidden_paths"] = [{"area": "tests", "rejected_heads": ["pin_commit_1"], "failed_because": "red TDD"}]
    assert search.telemetry(o)["forbidden_paths"] == []
