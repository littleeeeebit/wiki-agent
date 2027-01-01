"""Adversarial convergence tests with local records, Git, simulated agents and a deterministic clock."""

import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from agent import Event
from main import oneshot, oneshot_build as build, oneshot_convergence as clock, oneshot_convergence_pause as pause
from main import oneshot_convergence_progress as progress, oneshot_escalate as escalate, oneshot_measure as measure
from main import oneshot_research as research, oneshot_review as review, oneshot_spec as records
from main import oneshot_stuck as stuck, oneshot_tell as tell
from oneshot_fixtures import git, o, spec, write
from test_main import no_machine_settings  # noqa: F401
from test_oneshot_convergence import memory, record
from test_oneshot_convergence_pause import ticks  # noqa: F401
from test_oneshot_review import P1
from test_oneshot_spec import GLOSSARY, world  # noqa: F401
from test_oneshot_tell import at, changed_reqs

MODELS = {"spec": {"model": "author", "effort": "high"}, "build": {"model": "builder", "effort": "high"}}


def test_active_production_turn_never_hard_kills_mid_turn_while_still_flushing_excluded_pauses(world, ticks, monkeypatch):  # noqa: F811
    at("build", models=MODELS, attempts=1, working="build", **clock.reset_budget())
    chat = SimpleNamespace(id="test", parent_id=None, repo=str(world), stop=Mock())
    monkeypatch.setattr(oneshot, "heartbeat", Mock())
    monkeypatch.setattr(build.work, "session", Mock(return_value=chat))
    monkeypatch.setattr(build.work.Run, "finish", Mock())
    monkeypatch.setattr(build, "sendable", Mock(return_value=True))
    monkeypatch.setattr(build, "_turn_guard", Mock(return_value=None))
    monkeypatch.setattr(build.provision, "prepare_worktree", Mock())
    monkeypatch.setattr(build.provision, "requested", Mock())
    monkeypatch.setattr(build.rrsi, "complete", Mock(return_value={}))
    monkeypatch.setattr(build.rrsi, "plan", Mock(return_value={}))
    begin = Mock()
    monkeypatch.setattr(build, "_begin_turn", begin)
    build.send("budget", "build", "repair", held=Mock())
    turn, release = begin.call_args.args[-2:]
    assert turn.budget["enforce_deadline"] is False
    deadline = pause.TurnDeadline

    def observing(budget, **kwargs):
        kwargs.update(clock=ticks.time, wall_clock=ticks.time, timer_factory=Mock(), gpu_probe=lambda *a, **kw: (False, ""))
        return deadline(budget, **kwargs)

    def stream(text):
        yield Event("tool", "pytest -q", {"tool": "commandExecution"})
        ticks.advance(9)
        yield Event("delta", "checked")
        ticks.advance(7200)
        turn.deadline._on_timer(turn.deadline._timer, True)
        yield Event("done", "committed")

    monkeypatch.setattr(pause, "TurnDeadline", observing)
    turn._reply, turn.sender, turn.checked, turn._charge = stream, -1, True, Mock(return_value={})
    try:
        assert list(turn.reply("repair"))[-1].text == "committed"
        assert not turn.deadline._enforce and turn.deadline.excluded_s == 9
        assert not turn.halt.is_set()
        chat.stop.assert_not_called()
    finally:
        release()
        turn.finish()
    assert o()["slice_paused_s"] == 9 and clock.budget(o())["elapsed_s"] == 7200


def test_default_elapsed_time_alone_triggers_soft_directive_but_never_exhausts(ticks):  # noqa: F811
    state = clock.reset_budget()
    ticks.advance(7200)
    assert clock.budget(state)["elapsed_s"] == 7200
    assert "smallest diff" in clock.directive(state) and "No refactors" in clock.directive(state)
    assert not clock.exhausted(state) and not clock.exhausted(dict(state, hard_budget_s=None))
    assert clock.exhausted(dict(state, hard_budget_s=3300)) and clock.exhausted(dict(state, enforce_wall_clock=True))
    assert "No refactors" in clock.directive({"stalled_cycles": 2})
    assert "No refactors" in clock.directive({"no_progress_turns": 4})


def _commit(tree, value):
    write(tree, "change.txt", value)
    git(tree, "add", "change.txt")
    git(tree, "commit", "-m", "repair")
    return git(tree, "rev-parse", "HEAD")


def _checked(tree, state, cases):
    state.update(turn_head=git(tree, "rev-parse", "HEAD"), fix="review")
    head = _commit(tree, str(cases))
    run = SimpleNamespace(halt=threading.Event(), checks={"cohort": "suite", "red": cases})
    state.update(build._retry_counts(state, run, "build", "suite failed", head, False, False))


def test_bug_peeling_distinct_failing_tests_does_not_increment_stalled_cycles(world):  # noqa: F811
    state = {}
    for i, name in enumerate(("test_a", "test_b", "test_c"), 1):
        _checked(world, state, [name])
        assert state["stalled_cycles"] == 0 and state["no_progress_turns"] == i
        assert len(set(state["recent_failure_sigs"])) == i and not clock.exhausted(state)


def test_strict_failure_count_drop_resets_no_progress_turns_and_stalls(world):  # noqa: F811
    state = {}
    _checked(world, state, [1, 2, 3])
    assert state["no_progress_turns"] == 1 and state["best_failure_count"] == 3
    for cases in ([1, 2], [2]):
        state.update(stalled_cycles=2, no_progress_turns=6, convergence_shift_used=True)
        _checked(world, state, cases)
        assert state["stalled_cycles"] == state["no_progress_turns"] == 0
        assert state["best_failure_count"] == len(cases) and not state["convergence_shift_used"]
        assert len(state["recent_failure_sigs"]) == 1


def test_novelty_drift_random_new_errors_stops_at_max_no_progress_turns():
    state = {}
    assert clock.MAX_NO_PROGRESS_TURNS == 8 and clock.FAILURE_WINDOW == 16
    for i in range(1, 9):
        state.update(progress.record_outcome(state, kind="build", why=f"NameError: sym_{i}"))
        assert state["stalled_cycles"] == 0 and state["no_progress_turns"] == i
        assert clock.exhausted(state) == (i == 8)
    assert len(progress.record_outcome({"recent_failure_sigs": list(range(16))}, kind="build")["recent_failure_sigs"]) == 16


def test_retry_uses_the_same_proven_reference_before_saving_a_rejected_build():
    state = {"tests_head": "pins"}
    for head, red, stalls in (("a", [1, 2, 3], 0), ("b", [0, 3], 1), ("c", [2, 3], 0),
                              ("d", [1, 2, 3], 1), ("e", [2, 3], 2)):
        state["inflight"] = {"experiment": build.rrsi.plan(state, "build", "base", 4)}
        run = SimpleNamespace(halt=threading.Event(), author_calls=[], trial_head=head, stop_detail="failed",
                              checks={"suite": "full", "count": 4, "cohort": "fixed", "red": red})
        state.update(build._retry_counts(state, run, "build", run.stop_detail, head, False, False))
        state.update(build.rrsi.complete(state, run, {}, 1))
        assert state["stalled_cycles"] == stalls
        assert state["rrsi"]["history"][-1]["progress"] == (head == "c")


def test_oscillation_ab_ab_is_caught_by_signature_window_and_stops():
    state = {}
    assert clock.MAX_STALLED_CYCLES == 5
    for i, error in enumerate("ABABABA", 1):
        state.update(progress.record_outcome(state, kind="build", why="err_" + error))
        assert state["stalled_cycles"] == max(0, i - 2) and state["no_progress_turns"] == i
        assert clock.exhausted(state) == (i == 7)
    a = {"verdict": "refuse", "findings": [P1]}
    b = {"verdict": "refuse", "findings": [P1, dict(P1, area="other", breaks=["R2"])]}
    state = {"reviews": [a]}
    state.update(review._review_stalls(state, b))
    state["reviews"].append(b)
    state.update(review._review_stalls(state, a))
    assert state["stalled_cycles"] == state["no_progress_turns"] == 2
    state["reviews"].append(a)
    state.update(review._review_stalls(state, dict(a, findings=[dict(P1, area="new")])))
    assert state["stalled_cycles"] == state["no_progress_turns"] == 3
    assert state["recent_failure_sigs"][-1] == state["recent_failure_sigs"][0]


def test_timing_jitter_in_same_error_normalizes_to_identical_signature():
    first, second = ("test_cv failed: 25.14 ms > 25.0 ms", "test_cv failed: 26.87 ms > 25.0 ms")
    signature = progress.failure_signature
    assert signature("build", why=first) == signature("build", why=second)
    assert signature("build", why=first + " /tmp/run-xyz/a") == signature("build", why=second + r" C:\Temp\run-abc\b")
    assert signature("build", why=first, failed_ids=["A", "B/C"]) == signature("build", why="new", failed_ids=[r"b\c", "a", "A"])
    state = progress.record_outcome({}, kind="build", why=first)
    state.update(progress.record_outcome(state, kind="build", why=second))
    assert state["stalled_cycles"] == 1 and state["no_progress_turns"] == 2


def test_no_commit_stalls_still_stop_at_three():
    assert clock.NO_COMMIT_STALL_LIMIT == 3
    state = {"best_failure_count": 10}
    for i in range(1, 4):
        state.update(progress.record_outcome(state, kind="build", why=str(i), head_moved=False, failure_count=10-i))
        assert state["no_commit_stalls"] == state["stalled_cycles"] == state["no_progress_turns"] == i
        assert clock.exhausted(state) == (i == 3)


def test_circuit_breaker_shift_resets_stalled_cycles_at_most_once_per_progress_epoch():
    state = {}
    for i, expected in enumerate((0, 1, 0, 1, 2), 1):
        state.update(progress.record_outcome(state, kind="build", why="same", shift=i in (3, 5)))
        assert state["stalled_cycles"] == expected and state["no_progress_turns"] == i
        assert state["convergence_shift_used"] == (i >= 3)
    state.update(clock.advance_milestone(state, "tests_pinned", now=42))
    assert progress.clear_progress().items() <= state.items()


def test_only_new_preserved_metric_passes_advance_measurement(tmp_path, monkeypatch):
    plan = {"inputs": [{"kind": "secret", "env": "PRIVATE"}],
            "episodes": [{"id": "ep1", "metrics": ["x"]}, {"id": "ep2", "metrics": ["y", "z"]}],
            "metrics": [{"id": mid, "pass": {"op": "==", "value": True}} for mid in "xyz"]}
    state = {"stage": "measure", "working": "measure"}
    spec = {"worktree": str(tmp_path), "oneshot": state}
    contract = measure._measurement_criteria(spec, plan, "auto", {"PRIVATE": "hidden"})
    assert contract["criteria_ids"] == list("xyz") and "hidden" not in str(contract)

    def failed(i, episode, passed, observed):
        return dict(record(str(i), i, passed, observed), error="same failure", episode=episode, **contract)

    state["measures"] = [failed(1, "ep1", "x", "xyz")]
    store = memory(tmp_path, state)
    monkeypatch.setattr(records, "spec_of", lambda repo: spec)
    monkeypatch.setattr(measure, "repair", lambda repo, fields: store.put(**fields))
    for i, (episode, passed, observed, stalls, best) in enumerate((
            ("ep2", "x", "xyz", 1, "1"), ("ep1", "y", "yz", 2, "1"),
            ("ep2", "xy", "xyz", 0, "4"), ("ep1", "x", "xz", 1, "4"),
            ("ep2", "xy", "xyz", 2, "4")), 2):
        state.update(built_head=str(i), build_repair={"kind": "measure", "head": str(i)})
        measure.result("test", store, failed(i, episode, passed, observed))
        assert state["stalled_cycles"] == state["no_progress_turns"] == stalls
        assert state["best_measured"]["head"] == best and state["best_measured"]["total_metrics"] == 3


def _exhausted(**extra):
    return {**clock.reset_budget(), "stalled_cycles": 5, "no_progress_turns": 7,
            "convergence_shift_used": True, "best_failure_count": 2, "recent_failure_sigs": ["old"],
            "convergence_milestones": ["gate_passed"], "models": MODELS, **extra}


def test_interrupted_measure_repair_keeps_only_its_own_investigation(world, monkeypatch):  # noqa: F811
    base = build.head(world)
    finding = {"ts": 1, "state": "done", "rounds": [{"word": "inspect export private-value"}],
               "auto": {"kind": "measure", "stage": "build", "why": "incorrect total"}}
    at("measure", working="research", auto_research=finding, built_head=base, models=MODELS,
       measures=[{"head": base, "n": 1, "status": "failed"}])
    monkeypatch.setattr(build, "resume_mask", lambda _: {"private-value": "[N1]"})
    monkeypatch.setattr(measure, "fixing", lambda _: "repair")
    monkeypatch.setattr(build, "sendable", Mock(return_value=True))
    monkeypatch.setattr(build.work, "session", Mock(return_value=SimpleNamespace(id="test", parent_id=None, repo=str(world))))
    monkeypatch.setattr(build, "_turn_guard", Mock())
    monkeypatch.setattr(build.provision, "prepare_worktree", Mock())
    monkeypatch.setattr(build.provision, "requested", Mock())
    monkeypatch.setattr(oneshot, "heartbeat", Mock())
    begin = Mock()
    monkeypatch.setattr(build, "_begin_turn", begin)
    escalate.resumed("budget")
    _, store, _, _, initial, _, turn, release = begin.call_args.args
    try:
        turn.halt.set()
        store.put(inflight=None, working=None, **build.rrsi.complete(store.get(), turn, {}, 1))
    finally:
        release()
        turn.unsent()
    send = Mock()
    monkeypatch.setattr(build, "send", send)
    build.resume("budget", automatic=True)
    assert initial.count("inspect export [N1]") == send.call_args.args[2].count("inspect export [N1]") == 1
    store.put(told=[{"text": "different request", "ts": 2}])
    build.resume("budget", handoff={"reason": "restart"})
    assert "inspect export" not in send.call_args.args[2]


@pytest.mark.usefixtures("world")
def test_convergence_exhaustion_hands_off_to_tier1_research_instead_of_parking_on_owner(monkeypatch):
    at("build", **_exhausted(working="build", attempts=1, last_gate_failure={"matched": "bad export"},
                             retold=[{"words": ["earlier"]}], rrsi={"rollbacks": [{"regressed_metrics": ["m1"]}]}))
    store = records.store("budget")
    begin = Mock(side_effect=lambda repo, check, auto: check(store.get()))
    monkeypatch.setattr(research, "begin", begin)
    build.send("budget", "build", "repair", held=Mock())
    begin.assert_called_once()
    assert begin.call_args.kwargs["auto"] is True
    state = o()
    assert state["working"] == "research" and not state.get("stopped")
    assert state["convergence_research_runs"] == 1 and state["escalated"] == [escalate.key("bad export")]
    auto = state["auto_research"]
    assert "m1" in auto["direction"] and "bad export" in auto["direction"]
    store.put(auto_research={**auto, "state": "done", "rounds": [{"word": "check serializer"}]})
    send = Mock()
    monkeypatch.setattr(build, "send", send)
    monkeypatch.setattr(build, "build_text", lambda spec: "repair")
    escalate.resumed("budget")
    assert "check serializer" in send.call_args.args[2] and o()["attempts"] == 0
    assert progress.clear_progress().items() <= o().items()
    for field in ("escalated", "convergence_research_runs", "convergence_milestones", "retold"):
        assert o()[field] == state[field]


@pytest.mark.usefixtures("world")
def test_repeated_convergence_after_research_hands_off_to_tier2_design_author_automatically(monkeypatch):
    why = f"[P1] {P1['location']} {P1['reason']}"
    key = escalate.key(why)
    found = {"verdict": "refuse", "head": "refused", "findings": [P1]}
    at("review", **_exhausted(working="review", refused=1, reviews=[found], stalled_cycles=4,
                              recent_failure_sigs=[], escalated=[key], convergence_research_runs=1,
                              auto_research={"state": "done", "rounds": [{"word": "diagnosis"}]}))
    store = records.store("budget")
    queue = Mock(wraps=stuck.queue_review)
    monkeypatch.setattr(stuck, "queue_review", queue)
    monkeypatch.setattr(tell, "start", lambda store: store.put(working="retell", stopped=None))
    assert review.decided("budget", store, spec(), found) is None
    queue.assert_called_once()
    assert queue.call_args.kwargs == {"automatic": True}
    word = o()["tell_pending"][0]
    assert "diagnosis" in word["text"] and o()["working"] == "retell" and not o()["stopped"]
    monkeypatch.setattr(oneshot, "turned", Mock(return_value=(o()["design"], changed_reqs(), GLOSSARY, [])))
    monkeypatch.setattr(records, "design_committed", Mock(return_value="revision"))
    monkeypatch.setattr(build, "tests_text", lambda spec: "rebuild")
    assert tell.rewritten("budget") == ("tests", "rebuild")
    state = o()
    assert progress.clear_progress().items() <= state.items()
    assert state["retold"][-1]["review_key"] == word["review_key"] and clock.automatic_reviews(state) == 1
    assert state["convergence_research_runs"] == 1 and state["escalated"] == [key]
    assert state["convergence_milestones"] == ["gate_passed"]


@pytest.mark.usefixtures("world")
def test_outer_handoff_caps_prevent_infinite_agent_loops(monkeypatch):
    assert clock.MAX_CONVERGENCE_RESEARCH == clock.MAX_AUTO_REVIEWS == 2
    entries = [{"review_key": str(i), "ts": i, "changed": []} for i in (1, 2)]
    at("measure", **_exhausted(retold=entries, working="measure", convergence_research_runs=2))
    store = records.store("budget")
    begin, queue = Mock(), Mock()
    monkeypatch.setattr(research, "begin", begin)
    monkeypatch.setattr(stuck, "queue_review", queue)
    failed = {**record("new", 1, ["x"]), "error": "same failure"}
    assert measure.result("budget", store, failed) is None
    assert o()["working"] is None and o()["stopped"]["reason"] == "convergence"
    card = o()["stopped"]["card"]
    assert card["convergence_research_runs"] == 2 and card["no_progress_turns"] == 7
    assert card["stalled_cycles"] == 5 and "same failure" in card["failed_hypotheses"]
    store.put(convergence_research_runs=1, escalated=[escalate.key("same failure")])
    assert not clock.handoff("budget", store, o(), kind="measure", stage="build", why="same failure", stop="measure")
    assert stuck.reconsider("budget", store, "measure", "repeated", "same failure", automatic=True)
    assert o()["stopped"]["reason"] == "design_input"
    for limit in ({"hard_budget_s": 0}, {"fix_merge": True}):
        assert not clock.handoff("budget", store, {**o(), **limit}, kind="check", stage="build", why="new", stop="gate")
    begin.assert_not_called()
    queue.assert_not_called()


def test_manual_resume_preserves_last_gate_failure_and_prepends_grounded_continuation_header(world, monkeypatch):  # noqa: F811
    base = git(world, "rev-parse", "HEAD")
    head = _commit(world, "keep")
    write(world, "dirty.txt", "in progress")
    gate = {"detail": "check failed: local-private", "failed_tests": ["test_export"], "head": head}
    card = {"failed_hypotheses": ["bad cache local-private"], "regressed_invariants": ["metric"],
            "artifacts": ["report.json"]}
    stop = {"reason": "convergence", "state": "build", "detail": "Bearer fake-credential " + "x" * 900, "card": card}
    at("build", base=base, tests_head=base, gate="pytest", contract=["test_export.py"],
       last_gate_failure=gate, stopped=stop, told=[], fix="full_gate", **_exhausted())
    send, forget = Mock(), Mock()
    monkeypatch.setattr(build, "send", send)
    monkeypatch.setattr(build.work, "forget", forget)
    monkeypatch.setattr(build, "resume_mask", lambda spec: {"local-private": "[N1]"})
    records.resume("budget")
    text = send.call_args.args[2]
    header = text.split("\n\n", 1)[0]
    assert len(header) <= 800 and text.startswith("Continue build")
    for value in (head, "1 commit since base", "dirty.txt", "convergence", "bad cache [N1]", "metric",
                  "report.json", "test_export", "check failed: [N1]"):
        assert value in header
    assert "local-private" not in text and "fake-credential" not in text
    assert o()["last_gate_failure"] == gate and o()["told"] == [] and not o()["stopped"]
    assert progress.clear_progress().items() <= o().items() and o()["convergence_research_runs"] == 0
    forget.assert_not_called()

    _check_same_head_retry(world, monkeypatch, head, stop, send)


def _check_same_head_retry(tree, monkeypatch, head, stop, send):
    # An external fix can unblock a normal gate on the exact same checkout.
    store = records.store("budget")
    store.put(fix=None, working=None, stopped=stop, turn_head=head)
    records.resume("budget")
    assert send.call_count == 2 and o()["last_gate_failure"] is None
    resumed = send.call_args.args[2]
    header = resumed.split("\n\n", 1)[0]
    assert "test_export" in header and "check failed: [N1]" in header and len(header) <= 800
    assert "local-private" not in resumed and "fake-credential" not in resumed and o()["told"] == []
    check = Mock(return_value={"ok": True, "head": head})
    monkeypatch.setattr(build, "_judge_full", check)
    monkeypatch.setattr(build, "build_gate_env", lambda *_: {})
    verdict, _, _, reason = build._run_build_gate(tree, Mock(), spec(), "pytest", {"inputs": []}, "")
    assert verdict["ok"] and not reason
    check.assert_called_once()


def test_manual_resume_keeps_clean_initial_prompt_on_fresh_tree_and_resets_progress_counters(world, monkeypatch):  # noqa: F811
    state = _exhausted(stopped={"reason": "convergence"}, convergence_research_runs=2, no_commit_stalls=3)
    state.update(clock.restart(state))
    assert progress.clear_progress().items() <= state.items()
    assert state["convergence_research_runs"] == 0 and state["convergence_milestones"] == []
    head = git(world, "rev-parse", "HEAD")
    at("build", base=head, tests_head=head, gate="pytest", contract=["test_export.py"], working="build")
    assert progress.resume_handoff(o()) is None
    assert progress.continuation_header(world, spec(), o(), "build") == ""
    send = Mock()
    monkeypatch.setattr(build, "send", send)
    expected = build.STAGES["build"][2](spec())
    build.resume("budget")
    send.assert_called_once_with("budget", "build", expected)
