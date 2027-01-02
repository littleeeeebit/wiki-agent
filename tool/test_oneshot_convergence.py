"""Offline convergence decisions with a simulated clock and isolated temporary Git repositories."""
import json
import threading
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from main import oneshot, oneshot_build as build, oneshot_convergence as sla, oneshot_measure as measure
from main import oneshot_rrsi as rrsi, oneshot_slice as lanes, oneshot_spec as records
from oneshot_fixtures import git, write
from test_main import no_machine_settings  # noqa: F401
from test_oneshot_measure import at_measure, given  # noqa: F401


def test_active_clock_excludes_idle_time_and_isolates_slice_telemetry(monkeypatch):
    o = sla.clock({}, {"working": "tests"}, now=100)
    o.update(sla.clock(o, {"working": None}, now=2199))
    assert sla.budget(o, 5000) == dict(elapsed_s=2099, soft_budget_s=2100, hard_budget_s=3300, stalled_cycles=0)
    assert not sla.directive(o)
    o.update(sla.clock(o, {"working": "build"}, now=5000))
    monkeypatch.setattr(sla, "time", SimpleNamespace(time=lambda: 5001))
    assert "smallest diff" in sla.directive(o) and "No refactors" in sla.directive(o) and not sla.exhausted(o)
    assert not lanes.split({**o, "stalled_cycles": 2})[1]
    rows = [{"id": "a", **o}, {"id": "b", "stalled_cycles": 5}]
    telemetry = rrsi.telemetry({"slices": rows})["convergence"]["by_lane"]["slices"]
    assert telemetry["a"]["elapsed_s"] == 2100 and telemetry["b"]["elapsed_s"] == 0
    assert sla.exhausted(rows[1]) and not sla.exhausted({**o, "stalled_cycles": 4})
    assert sla.exhausted({**o, "no_progress_turns": 8})
    monkeypatch.setattr(sla, "time", SimpleNamespace(time=lambda: 6202))
    o.update(stalled_cycles=0, no_progress_turns=0)
    assert sla.budget(o)["elapsed_s"] == 3301 and not sla.exhausted(o)
    assert sla.exhausted({**o, "hard_budget_s": 3300})


@pytest.mark.parametrize("reason", ["budget", "disk", "infra_degraded", "measure-input"])
def test_a_stop_alone_pauses_the_slice_until_work_actually_resumes(monkeypatch, reason):
    row = {"id": "s", "stage": "measure", "working": "measure", "slice_started_at": 100, "stalled_cycles": 2}
    spec = {"repo": "test", "oneshot": {"stage": "measure", "slices": [row], "active_slice": "s"}}
    monkeypatch.setattr(records.specs, "load", lambda *_: spec)
    monkeypatch.setattr(records.specs, "save", lambda *_: None)
    now = [2000]
    monkeypatch.setattr(sla, "time", SimpleNamespace(time=lambda: now[0]))
    with lanes.at("s"):
        store = records.store("test")
        store.put(stopped={"reason": reason})
        now[0] += 25 * 60
        assert sla.budget(store.get())["elapsed_s"] == 1900
        store.put(working=None)
        store.put(stopped=None)
        now[0] += 60
        store.put(working="measure")
        store.put(working="review")
        assert store.get()["slice_paused_s"] == 1560
        assert sla.budget(store.get(), now[0] + 10)["elapsed_s"] == 1910
        assert store.get()["stalled_cycles"] == 2 and "slice_paused_s" not in spec["oneshot"]


def test_legacy_stop_keeps_its_timestamp_through_approval_and_resume():
    o = {"slice_started_at": 100, "stopped": {"reason": "budget", "at": 200}}
    assert sla.budget(o, now=1700)["elapsed_s"] == 100
    o.update(sla.clock(o, {"stopped": None}, now=1700), stopped=None)
    o.update(sla.clock(o, {"working": "measure"}, now=1710))
    assert sla.budget(o, now=1720)["elapsed_s"] == 110


def test_only_repairs_and_refused_turns_arm_the_build_deadline():
    from main.oneshot_answers import composed

    for stage in ("tests", "build"):
        assert not build._repair_turn({"stalled_cycles": 3}, stage, "first turn", "")
        assert build._repair_turn({"attempts": 1}, stage, "retry", "")
        assert build._repair_turn({}, stage, composed("refused", None), "")
    for fix in ("measure", "review"):
        assert build._repair_turn({"fix": fix}, "build", "repair", "")
        assert not build._repair_turn({"fix": fix}, "build", "", "approved")


def record(head, n, passed, total=("x", "y")):
    return {"head": head, "n": n, "mode": "auto", "status": "passed" if set(total) == set(passed) else "failed",
            "folder": f"run-{n}", "metrics": [{"id": m, "ok": m in passed, "value": m in passed} for m in total]}


def test_build_deadline_stops_an_active_session_and_keeps_the_card(monkeypatch):
    turn = object.__new__(build.Turn)
    turn.budget = {"elapsed_s": 3299, "hard_budget_s": 3300}
    turn.halt, turn.stage, turn.chat = threading.Event(), "build", Mock()
    turn.chat.say.return_value = []
    timer = Mock()
    def schedule(delay, expire):
        assert delay == 1
        timer.start.side_effect = expire
        return timer
    monkeypatch.setattr(build.threading, "Timer", schedule)
    assert not list(turn.reply("build"))
    turn.chat.stop.assert_called_once_with(turn.halt)
    timer.cancel.assert_called_once()
    assert turn.halt.is_set()
    fields = turn.end_fields({"stage": "measure", "working": "build"}, "timeout")
    assert fields["working"] is None and fields["stopped"]["reason"] == "convergence"


def memory(tmp_path, o):
    return oneshot.Store("test", lambda: o, lambda **f: o.update(f) or o, "stage", tmp_path, lambda _: True)


@pytest.mark.parametrize("elapsed, stalls, approved", [(3300, 0, True), (0, 3, True), (3299, 0, False)])
def test_unmeasured_build_keeps_its_verdict_at_the_limit(at_measure, monkeypatch, elapsed, stalls, approved):  # noqa: F811
    given()
    store = records.store("budget")
    head = store.get()["built_head"]
    prior = {**record(store.get()["tests_head"], 1, ["x", "y"]), "status": "owner", "mode": "owner",
             "owner": {"approve": True}}
    now = [100 + elapsed]
    monkeypatch.setattr(sla, "time", SimpleNamespace(time=lambda: now[0]))
    original = measure.oneshot_measure_episodes.episodes_run

    def run(*args, **kwargs):
        now[0] += 5
        return original(*args, **kwargs)

    monkeypatch.setattr(measure.oneshot_measure_episodes, "episodes_run", run)
    store.put(working="measure", stopped=None, slice_started_at=100, slice_paused_at=None,
              slice_paused_s=0, stalled_cycles=stalls, measures=[prior] if approved else [])
    begin = Mock()
    monkeypatch.setattr(build.review_module(), "begin", begin)
    measure.measure("budget")
    current = store.get()
    assert current["measures"][-1]["head"] == head and current["measures"][-1]["status"] == "passed"
    assert not current.get("stopped")
    if approved:
        assert current["working"] == "review"
        begin.assert_called_once_with("budget")
    else:
        assert current["working"] is None and current["stage"] == "measure"
        begin.assert_not_called()


def test_failed_measurement_at_the_deadline_is_kept_before_repair_stops(tmp_path, monkeypatch):
    o = {"stage": "measure", "built_head": "new", "working": "measure", "slice_started_at": 100}
    monkeypatch.setattr(sla, "time", SimpleNamespace(time=lambda: 3400))
    repair = Mock()
    monkeypatch.setattr(measure, "repair", repair)
    failed = {**record("new", 1, ["x"]), "error": "missing output"}
    store = memory(tmp_path, o)
    assert sla.budget(o)["elapsed_s"] == 3300 and not sla.budget(o)["stalled_cycles"]
    assert measure.result("test", store, failed) is repair.return_value
    repair.assert_called_once()
    assert repair.call_args.args[1]["measures"] == [failed] and not o.get("stopped")
    for limit in ({"stalled_cycles": 5}, {"hard_budget_s": 3300}):
        exhausted = {**o, **limit}
        assert measure.result("test", memory(tmp_path, exhausted), failed) is None
        assert exhausted["fix"] == "measure" and exhausted["measures"] == [failed] and exhausted["working"] is None
        assert exhausted["stopped"]["reason"] == "convergence" and exhausted["stopped"]["card"]["elapsed_s"] == 3300
    repair.assert_called_once()


@pytest.mark.parametrize("unit, before, after", [("s", 4, 6), ("ms", 30000, 33000), ("tokens", 100, 115)])
def test_jitter_keeps_the_failed_contract_for_repair_without_rollback_or_stop(tmp_path, monkeypatch, unit, before, after):
    old, new = record("old", 1, ["x"]), record("new", 2, [])
    for run, value in ((old, before), (new, after)):
        run["metrics"] = [{"id": "x", "unit": unit, "value": value, "ok": value <= before,
                           "pass": {"op": "<=", "value": before}}]
    old["status"] = "passed"
    o = {"built_head": "new", "measures": [old], "build_repair": {"kind": "measure", "head": "new"},
         "stalled_cycles": 2, "measure_fails": 3}
    store = memory(tmp_path, o)
    monkeypatch.setattr(measure, "repair", lambda repo, fields: store.put(**fields) and "repair")
    restore = Mock()
    monkeypatch.setattr(measure, "_restore_best", restore)
    assert measure.result("test", store, new) == "repair"
    restore.assert_not_called()
    assert o["built_head"] == "new" and o["best_measured"]["head"] == "old"
    assert new["status"] == "failed" and new["rrsi_noise"] and not new["metrics"][0]["ok"]
    assert o["stalled_cycles"] == 3 and o["measure_fails"] == 1 and not o.get("stopped")
    new["metrics"][0]["value"] += 1
    assert measure._verified_losses(old, new, o["best_measured"]) == (["x"], False)


def test_only_a_measured_latency_overrun_is_treated_as_jitter():
    old = {**record("old", 1, ["x", "y"]), "timings": {"load.step": 18}}
    new = {**old, "status": "failed", "episode": "load", "timings": {"load.step": 19.5}, "timing_limits": {"load.step": 19},
           "violations": [{"kind": "latency", "scenario": "step"}]}
    assert measure._verified_losses(old, new, rrsi.measured_score(old)) == ([], True)
    already_slow = {**old, "timings": {"load.step": 19.1}}
    assert measure._verified_losses(already_slow, new, rrsi.measured_score(already_slow)) == ([], False)
    new["violations"].append("contract")
    assert measure._verified_losses(old, new, rrsi.measured_score(old)) == ([], False)


def test_open_breaker_reaches_simplification_despite_the_old_three_strike_counter(tmp_path, monkeypatch):
    o = {"stage": "measure", "built_head": "new", "fix": "measure", "measures": [record("old", 1, ["x"])],
         "build_repair": {"kind": "measure", "head": "new"}, "stalled_cycles": 2, "attempts": 2,
         "turn_head": "old", "measure_fails": 2}
    cb = {"scope": rrsi.scope(o, "build"), "state": "CLOSED", "consecutive_no_progress": 2}
    o["rrsi"] = {"circuit_breaker": cb}
    run = SimpleNamespace(halt=threading.Event())
    assert build._retry_counts(o, run, "build", "failed", "new", False, False)["stalled_cycles"] == 0
    cb.update(state="OPEN", consecutive_no_progress=3)
    store = memory(tmp_path, o)
    monkeypatch.setattr(measure, "repair", lambda repo, fields: store.put(**fields) and "repair")
    retry = record("new", 2, ["x"])
    retry["metrics"][1]["pass"] = {"op": "==", "value": True}
    assert measure.result("test", store, retry) == "repair"
    assert rrsi.plan(o, "build", "new", 3)["method"] == "simplify" and not o.get("stopped")
    assert not sla.exhausted({**o, "slice_started_at": 1})
    assert sla.exhausted({**o, "stalled_cycles": 5})
    assert sla.exhausted({**o, "no_progress_turns": 8})


def test_third_unproductive_repair_stops_before_research_and_keeps_evidence(tmp_path, monkeypatch):
    o = {"stage": "measure", "measures": [record("base", 1, ["x"])], "working": "measure",
         "rrsi": {"rollbacks": [{"regressed_metrics": ["z"]}], "history": [{"failed_hypotheses": [{"why": "bad cache"}]}]}}
    store = memory(tmp_path, o)
    monkeypatch.setattr(measure, "repair", lambda repo, fields: store.put(**fields) and "repair")
    monkeypatch.setattr(build.review_module(), "cap", lambda: 3)
    for i in range(1, 6):
        o.update(built_head=str(i), build_repair={"kind": "measure", "head": str(i)})
        failed = {**record(str(i), i + 1, ["x"]), "error": "same failure"}
        assert measure.result("test", store, failed) == ("repair" if i < 5 else None)
        assert o["stalled_cycles"] == i
    assert o["working"] is None and o["stopped"]["reason"] == "convergence"
    card = o["stopped"]["card"]
    assert "bad cache" in card["failed_hypotheses"] and card["regressed_invariants"] == ["z", "y"]
    assert card["artifacts"][-1] == "measure/run-6/report.json" and card["next_decision"]


@pytest.mark.parametrize("block", ["", "owner", "gate", "partial", "refused", "dirty", "pending", "evidence", "pins"])
def test_hard_budget_only_promotes_a_fully_verified_best_into_review(tmp_path, monkeypatch, block):
    auto = record("abc", 1, ["x", "y"])
    last = {**auto, "n": 2, "mode": "owner", "status": "owner", "tests_head": "old" if block == "pins" else "current",
            "owner": {"approve": block != "owner"}, "partial": block == "partial"}
    row = {"id": "s", "head": "abc", "gate": {"head": "abc", "passed": block != "gate"},
           "regression": {"head": "abc", "ok": True}, "smoke": {"head": "abc"}}
    o = {"stage": "build", "slices": [row], "active_slice": "s", "built_head": "abc", "stalled_cycles": 3,
         "measures": [auto, last], "best_measured": rrsi.measured_score(auto), "tests_head": "current",
         "reviews": [{"verdict": "refuse", "head": "abc"}] if block == "refused" else [],
         "defects_pending": ["problem"] if block == "pending" else []}
    spec = {"repo": "test", "oneshot": o}
    monkeypatch.setattr(build, "head", lambda _: "abc")
    monkeypatch.setattr(build.specs, "dirty", lambda _: block == "dirty")
    monkeypatch.setattr(build, "pinned", lambda *_: "")
    monkeypatch.setattr(measure, "pre_problem", lambda *_: "missing" if block == "evidence" else "")
    monkeypatch.setattr(records, "spec_of", lambda _: spec)
    monkeypatch.setattr(records, "saved", lambda repo, oneshot: o.update(oneshot))
    start = Mock()
    monkeypatch.setattr(build.review_module(), "begin", start)
    then = build._finish_budget(tmp_path, spec, memory(tmp_path, o), o)
    if block:
        assert not then and o["stopped"]["reason"] == "convergence"
    else:
        assert o["stage"] == "review" and o["working"] == "review" and not o.get("stopped")
        then()
        start.assert_called_once_with("test")


IDEAS = {"A": {"layer": "parser", "mechanism": "normalize"}, "B": {"layer": "query", "mechanism": "join"}}


def test_parallel_requires_a_first_stalled_frontier_repair_and_distinct_mechanisms():
    o = {"models": {"build": {"model": "opus"}}, "built_head": "abc", "fix": "measure",
         "stalled_cycles": 1, "measures": [record("abc", 1, ["x"])]}
    assert rrsi.parallel(o) and rrsi.orthogonal(IDEAS)
    for override in ({"rrsi_parallel_k": 1}, {"stalled_cycles": 2}, {"fix": "review"}, {"models": {}}, {"attempts": 1}):
        assert not rrsi.parallel({**o, **override})
    for key in ("layer", "mechanism"):
        assert not rrsi.orthogonal({**IDEAS, "B": {**IDEAS["B"], key: " " + IDEAS["A"][key].upper()}})


def test_probes_do_not_inherit_another_runs_stage_cache_or_owner_decisions(tmp_path, monkeypatch):
    episodes = measure.oneshot_measure_episodes
    monkeypatch.setitem(episodes.RUNNING, "test", {"stage_cache": {"root": tmp_path}})
    owner = {"id": "failed", "metrics": ["y"], "evaluation": {"gate": "owner"}}
    plan = {"episodes": [owner]}
    o = {"measures": [record("abc", 1, ["x"])]}
    assert not build.oneshot_measure_scope.speculative_episodes({"oneshot": o}, plan)
    env = episodes.episode_env("test", plan, owner, {}, tmp_path, "abc", live={})
    assert "ONESHOT_STAGE_CACHE_DIR" not in env


def test_parallel_selection_never_trades_invariants_for_patch_size():
    def trial(head, passed, size):
        return {"score": rrsi.measured_score(record(head, 1, passed)), "lines": size, "patch_sig": head}
    old = trial("old", [], 0)["score"]
    a, b = trial("a", ["x"], 4), trial("b", ["y"], 1)
    assert not rrsi._winner([a, b], old)
    assert rrsi._winner([a, trial("c", ["x"], 5)], old) == a
    assert not rrsi._winner([a, trial("c", ["x"], 4)], old)
    assert not rrsi._winner([a, b], trial("old", ["x", "y"], 10)["score"])


@pytest.fixture
def repo(tmp_path):
    path = tmp_path / "slice"
    path.mkdir()
    git(path, "init", "-q", "-b", "slice")
    git(path, "config", "user.name", "Tester")
    git(path, "config", "user.email", "t@example.com")
    write(path, "app.py", "base\n")
    git(path, "add", "-A")
    git(path, "commit", "-qm", "base")
    return path


@pytest.mark.parametrize("outcome", ["crash", "cancel", "setup"])
def test_parallel_worktree_cleanup_on_exception_or_cancellation(repo, tmp_path, outcome, monkeypatch):
    before = git(repo, "worktree", "list", "--porcelain")
    stop = threading.Event()
    if outcome == "setup":
        real = rrsi._git
        def fail_second(path, *args):
            if args[:2] == ("worktree", "add") and args[3].endswith("B"):
                raise ValueError("setup")
            return real(path, *args)
        monkeypatch.setattr(rrsi, "_git", fail_second)

    def run(*args):
        if outcome == "crash":
            raise RuntimeError("crash")
        stop.set()

    with pytest.raises((ValueError, RuntimeError), match=outcome) if outcome != "cancel" else nullcontext():
        assert not rrsi.speculate(repo, tmp_path, {"built_head": git(repo, "rev-parse", "HEAD")},
                                  lambda _: IDEAS, run, None, stop.is_set)
    assert git(repo, "worktree", "list", "--porcelain") == before
    assert not list(tmp_path.glob("rrsi-*"))


@pytest.mark.parametrize("desktop", [False, True])
@pytest.mark.parametrize("declared", [False, True])
def test_stalled_turn_runs_two_patches_and_fast_forwards_only_the_measured_winner(repo, tmp_path, monkeypatch, desktop, declared):
    base = git(repo, "rev-parse", "HEAD")
    write(repo, "retained.txt", "independent change")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "other work")
    current = git(repo, "rev-parse", "HEAD")
    o = {"stage": "measure", "working": "build", "fix": "measure", "built_head": current, "branch": "slice",
         "models": {"build": {"model": "opus"}}, "stalled_cycles": 1, "inflight": {"turn": "turn"},
         "measures": [record(base, 1, ["x"]), record(current, 2, ["x"])], "review_runner": "quick"}
    spec = {"repo": "test", "worktree": str(repo), "oneshot": o}
    plan = {"inputs": [], "metrics": [{"id": m} for m in ("x", "y", "z")],
            "episodes": [{"id": "prior", "metrics": ["x"], "tier": "replay"},
                         {"id": "failed", "metrics": ["y"]}, {"id": "unrelated", "metrics": ["z"]}]}
    if declared:
        for prior in o["measures"]:
            prior.update(measure._measurement_criteria(spec, plan, "auto", {}))
    o["best_measured"] = rrsi.measured_score(o["measures"][0])
    store = memory(tmp_path, o)
    monkeypatch.setattr(records, "store", lambda _: store)
    monkeypatch.setattr(records, "spec_of", lambda _: spec)
    monkeypatch.setattr(build.measure_plan, "planned", lambda *_: plan)
    monkeypatch.setattr(build, "_repair_scope", lambda _: (current, set(), set()))
    monkeypatch.setattr(build, "pinned", lambda *_: "")
    monkeypatch.setattr(build, "reported", lambda *_: "")
    monkeypatch.setattr(build.provision, "hydrate", lambda *_: None)
    monkeypatch.setattr(build.provision, "requested", lambda *_: None)
    monkeypatch.setattr(measure, "env_of", lambda *_: ({}, {}))
    monkeypatch.setattr(measure, "reads", lambda *_: set())
    monkeypatch.setattr(measure, "_measure_request", lambda *a, **kw: object())
    monkeypatch.setattr(measure.oneshot_budget_view, "problem", lambda *_: "")
    monkeypatch.setattr(measure.oneshot_runtime, "disk_watch", lambda *a, **kw: Mock(close=lambda: {}))
    monkeypatch.setattr(measure.gpu_queue, "launched", lambda *a, **kw: nullcontext())
    monkeypatch.setattr(measure.product, "started", lambda *a, **kw: nullcontext())
    barrier = threading.Barrier(2, timeout=30)
    gates, probes = {}, {}
    packages = {}
    if desktop:
        plan["app"] = {"build": "package"}

        def package(tree, run, trial, commands, env, *, review, expect):
            assert commands == ["package"] and review and expect == gates[tree.name]
            packages[tree.name] = expect
            return {"ok": True}

        monkeypatch.setattr(build, "judged", package)

    def ask(store, role, system, text, where, **kwargs):
        assert git(where, "rev-parse", "HEAD") == base
        if "Diagnose" in system:
            return json.dumps(IDEAS), {}, False
        label = where.name
        assert IDEAS[label]["mechanism"] in system and IDEAS[label]["layer"] in system
        barrier.wait()
        diff = f"diff --git a/app.py b/app.py\n--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-base\n+{label}\n"
        return f"```diff\n{diff}```\nreport {label}", {"cost_usd": 0.1}, False

    def gate(tree, run, spec, plan):
        barrier.wait()
        assert (tree / "retained.txt").exists()
        gates[tree.name] = git(tree, "rev-parse", "HEAD")
        return gates[tree.name], [], ""

    def episodes(repo, plan, o, tree, raw, env, halt, hide, mode, record, *, live, **kwargs):
        assert [e["id"] for e in plan["episodes"]] == ["prior", "failed"]
        if declared:
            assert record["criteria_ids"] == ["x", "y", "z"]
        assert o["built_head"] == gates[tree.name] and not live and mode == "auto"
        if desktop:
            assert packages[tree.name] == o["built_head"]
        probes[tree.name] = live
        barrier.wait()
        return 0, "", "", ["prior", "failed"]

    def read(raw, *_):
        success = raw.parent.name == "B-probe"
        return {"metrics": record("test", 0, ["x", "y"] if success else ["x"])["metrics"]}

    monkeypatch.setattr(oneshot, "ask", ask)
    monkeypatch.setattr(build, "_offline_build", gate)
    monkeypatch.setattr(measure.oneshot_measure_episodes, "episodes_run", episodes)
    monkeypatch.setattr(measure, "report_of", read)
    turn = object.__new__(build.Turn)
    turn.repo, turn.halt, turn.token, turn.lane = "test", threading.Event(), "turn", ""
    turn.chat, turn.parallel, turn.put = SimpleNamespace(id="chat", parent_id=None), rrsi.parallel(o), Mock()
    event, = list(turn.reply("failed measurement"))
    assert event.kind == "done" and event.text == "report B" and set(turn.parallel_calls) == {"diagnosis", "A"}
    assert probes["A"] is not probes["B"] and (repo / "app.py").read_text(encoding="utf-8").strip() == "B"
    assert git(repo, "rev-parse", "HEAD") == gates["B"] and git(repo, "rev-parse", "HEAD^") == current
    assert git(repo, "worktree", "list", "--porcelain").count("worktree ") == 1 and not list(tmp_path.glob("rrsi-*"))
    rejected, = o["rrsi"]["forbidden_paths"]
    assert rejected["rejected_heads"] == [gates["A"][:10]] and "y" in rejected["failed_because"]
    assert rejected["patch_sigs"] and rejected["area"] == "parser"
    assert o["built_head"] == current and len(o["measures"]) == 2 and not o["rrsi"].get("selected")


@pytest.mark.parametrize("needs_full_build", [False, True])
def test_speculation_setup_failure_returns_to_the_normal_builder(tmp_path, monkeypatch, needs_full_build):
    from agent.chat_events import Event

    o = {"built_head": "abc", "measures": [record("abc", 1, ["x"])]}
    plan = {"inputs": [], "episodes": [{"id": "failed", "metrics": ["y"]}]}
    if needs_full_build:
        plan["app"] = {"run": {"folder": "dist"}}
        o.update(runner="tests {report}", gate="tests " + build.REPORT)
    monkeypatch.setattr(records, "store", lambda _: memory(tmp_path, o))
    monkeypatch.setattr(records, "spec_of", lambda _: {"oneshot": o, "worktree": str(tmp_path)})
    monkeypatch.setattr(build.measure_plan, "planned", lambda *_: plan)
    monkeypatch.setattr(build, "_repair_scope", lambda _: ("abc", set(), set()))
    monkeypatch.setattr(measure, "reads", lambda *_: set())
    monkeypatch.setattr(rrsi, "speculate", Mock(side_effect=OSError("worktree setup")))
    turn = object.__new__(build.Turn)
    turn.repo, turn.halt, turn.lane = "test", threading.Event(), ""
    turn.stage, turn.parallel, turn.put = "build", True, Mock()
    turn.chat = SimpleNamespace(id="chat", parent_id=None, say=lambda text, halt: [Event("done", text)])
    event, = list(turn.reply("ordinary repair"))
    assert event.text == "ordinary repair" and rrsi.speculate.called == (not needs_full_build)
