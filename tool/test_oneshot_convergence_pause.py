"""Convergence boundaries and clock ownership with fake time and isolated records."""

import json
import os
import threading
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import Mock

import gpu_queue
import pytest
from agent import Event
from main import oneshot, oneshot_build as build, oneshot_convergence as clock, oneshot_convergence_pause as pause
from main import oneshot_measure as measure, oneshot_pre_measure as pre, oneshot_review as review
from main import oneshot_serve_check as serve, oneshot_slice as lanes, oneshot_smoke as smoke, oneshot_spec as records
from test_main import no_machine_settings  # noqa: F401
from test_oneshot_convergence import record
from test_oneshot_review import P1, reviewed, verdict, world  # noqa: F401


class Clock:
    now = 100.0

    def time(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


@pytest.fixture
def ticks(monkeypatch):
    fake = Clock()
    monkeypatch.setattr(clock, "time", fake)
    monkeypatch.setattr(pause, "time", fake)
    return fake


@pytest.fixture
def state(ticks, monkeypatch, tmp_path):
    spec = {"repo": "sample", "oneshot": {"working": "build", "stage": "build", **clock.reset_budget()}}
    monkeypatch.setattr(records.specs, "load", lambda *_: spec)
    monkeypatch.setattr(records.specs, "save", lambda *_: None)
    monkeypatch.setattr(oneshot, "folder", lambda *a, **kw: tmp_path)
    return spec


def test_milestone_resets_once_per_stage_boundary_and_blocks_repeat_resets(ticks):
    o = {"slice_started_at": 1, "slice_paused_s": 9, "slice_paused_at": 6, "stalled_cycles": 2}
    used = []
    for name in ("tests_pinned", "gate_passed", "measure_passed"):
        used.append(name)
        ticks.advance(5)
        o.update(clock.advance_milestone(o, name))
        assert o == {"slice_started_at": ticks.now, "slice_paused_at": None, "slice_paused_s": 0,
                     "stalled_cycles": 0, "convergence_milestones": used}
        assert all(clock.advance_milestone(o, k) == {} for k in used)
    assert not lanes.split(o)[1]
    for key in ("retry", "measure_progress:0", "measure_progress:-1", "measure_progress:2.5"):
        with pytest.raises(ValueError):
            clock.advance_milestone(o, key)


def test_measure_progress_milestone_requires_strictly_increasing_passed_count_and_blocks_oscillation(ticks, state):
    store = records.store("sample")
    for i, count in enumerate((1, 2, 1, 2), 1):
        ticks.advance(10)
        current = record(str(i), i, "xy"[:count], "xy"[:count])
        measure.result("sample", store, current)
        assert store.get()["slice_started_at"] == 100 + min(i, 2) * 10
    o = store.get()
    assert o["convergence_milestones"] == ["measure_progress:1", "measure_progress:2"]
    assert clock.advance_milestone(o, "measure_progress:1") == {}
    assert clock.advance_milestone({"convergence_milestones": ["measure_progress:3"]}, "measure_progress:2") == {}
    # A larger but incomparable set loses an established metric.
    measure.result("sample", store, record("other", 5, "xyz"[1:] + "a", "yza"))
    assert store.get()["convergence_milestones"] == o["convergence_milestones"]


def test_retries_refusals_and_auto_repin_never_reset_milestones_while_owner_decision_clears_them(state, ticks):
    old = {"slice_started_at": 23, "convergence_milestones": ["gate_passed"]}
    runner = {"contract": [], "config": [], "command": "pytest", "review_command": "", "root": ""}
    state["oneshot"].update(stage="tests", working="tests", design={"tests": []})
    build._save_tested_contract(state, state["oneshot"], runner, "gate", "first", [])
    assert state["oneshot"]["convergence_milestones"] == ["tests_pinned"]
    for key in ("fixture_from", "auto_repin_context", "tests_head", "review_prep", "review_upgrade", "fake_fix"):
        state["oneshot"] = {"stage": "tests", "working": "tests", "design": {"tests": []},
                            key: {"auto_approved": True}, **old}
        build._save_tested_contract(state, state["oneshot"], runner, "gate", "new", [])
        assert old.items() <= state["oneshot"].items()
    o = state["oneshot"]
    o.update(clock.clock(o, {"working": "build"}))
    o.update(build._retry_counts(o, SimpleNamespace(halt=threading.Event()), "build", "gate failed", "new", False, False))
    assert old.items() <= o.items()
    assert clock.restart(o) == {}
    assert clock.restart({**o, "stopped": {"reason": "convergence"}}) == clock.reset_budget()
    assert clock.reset_budget()["convergence_milestones"] == []


def test_first_review_refusal_with_zero_stalls_gets_one_repair_attempt_while_second_refusal_stops(reviewed, ticks, monkeypatch):  # noqa: F811
    _, head, sent = reviewed
    monkeypatch.setattr(review, "cap", lambda: 3)
    store = records.store("budget")
    store.put(hard_budget_s=3300, **clock.reset_budget())
    ticks.advance(3897)
    found = {"verdict": "refuse", "head": head, "findings": [P1]}
    review.decided("budget", store, records.spec_of("budget"), found)()
    assert store.get()["refused"] == 1 and store.get()["fix"] == "review" and len(sent) == 1
    assert not build._repair_turn(store.get(), "build", sent[0][2], "")
    assert build._repair_turn(store.get(), "build", "retry", "")
    assert clock.budget(store.get())["elapsed_s"] == 3897
    store.put(stage="review", working="review")
    assert review.decided("budget", store, records.spec_of("budget"), found) is None
    assert store.get()["refused"] == 2 and store.get()["stopped"]["reason"] == "convergence"
    assert store.get()["slice_started_at"] == 100 and len(sent) == 1

    # A capacity wait updated the record after the reviewer had already read its input.
    def answer(*args, **kwargs):
        with pause.suspend("budget", "provider_wait"):
            ticks.advance(30)
        return verdict(head, "refuse", P1), {"cost_usd": 0.1}, False

    monkeypatch.setattr(oneshot, "ask", answer)
    store.put(stage="review", working="review", reviews=[], refused=1, stopped=None, **clock.reset_budget())
    ticks.advance(3290)
    review.review("budget")
    assert store.get()["refused"] == 2 and len(sent) == 2
    assert clock.budget(store.get())["elapsed_s"] == 3290

    store.put(stage="review", working="review", reviews=[found], refused=1, stopped=None, hard_budget_s=None,
              **clock.reset_budget())
    ticks.advance(3897)
    review.decided("budget", store, records.spec_of("budget"), found)()
    assert store.get()["refused"] == 2 and len(sent) == 3 and not store.get().get("stopped")
    assert clock.budget(store.get())["elapsed_s"] == 3897


def test_server_suspend_excludes_gpu_queue_gpu_job_and_pure_test_time_and_persists_to_slice_paused_s(state, ticks):
    row = {"id": "s1", **state["oneshot"]}
    state["oneshot"] = {"slices": [row], "active_slice": "s1", "stage": "build"}
    ticks.advance(10)
    with lanes.at("s1"):
        store = records.store("sample")
        with pause.suspend("sample", "gpu_queue"):
            ticks.advance(20)
            with pause.suspend("sample", "gpu_job"), pause.suspend("sample", "test"):
                ticks.advance(40)
                assert clock.budget(store.get(), repo="sample", lane="s1")["elapsed_s"] == 10
                assert not pause.is_suspended("sample", "s2")
                assert clock.budget(store.get())["elapsed_s"] == 70
            store.put(working="measure")
            assert store.get()["slice_paused_s"] == 60
            ticks.advance(5)
        assert store.get()["slice_paused_s"] == 65
        assert not pause.active_excluded_s("sample")
        assert "slice_paused_s" not in state["oneshot"]
        with pytest.raises(ValueError):
            with pause.suspend("sample", "thinking"):
                pytest.fail("unexpected pause")


def test_pause_flush_clamps_to_latest_slice_started_at_after_reset(state, ticks):
    store = records.store("sample")
    with pause.suspend("sample", "runtime_lock"):
        ticks.advance(40)
        store.put(**clock.advance_milestone(store.get(), "gate_passed"))
        ticks.advance(5)
    assert store.get()["slice_paused_s"] == 5
    ticks.advance(3)
    with pause.suspend("sample", "test"):
        ticks.advance(2)
        store.put(working=None)
        ticks.advance(50)
    assert store.get()["slice_paused_s"] == 7
    store.put(working="build")
    assert clock.budget(store.get())["elapsed_s"] == 3
    assert not pause.consume_excluded_s("sample")


def test_junit_and_gpu_queue_launched_callers_suspend_and_resume_on_exception(state, tmp_path, ticks, monkeypatch):
    halt, run = threading.Event(), Mock()
    o = state["oneshot"]
    o["built_head"] = "head"
    state["worktree"] = str(tmp_path)
    seen = []

    def interrupted(*args, **kwargs):
        assert pause.is_suspended("sample")
        ticks.advance(2)
        raise RuntimeError("interrupted")

    @contextmanager
    def queued(label, *args, **kwargs):
        assert pause.is_suspended("sample")
        seen.append(label)
        ticks.advance(3)
        if label == "pre-measure":
            interrupted()
        yield None

    disk = Mock()
    disk.close.return_value = {"state": "clean"}
    monkeypatch.setattr(build.oneshot_runtime, "disk_watch", lambda *a, **kw: disk)
    monkeypatch.setattr(build.oneshot_owner_data, "measured", lambda *_: disk)
    monkeypatch.setattr(build, "_tests_gate_env", interrupted)
    monkeypatch.setattr(build.exclusions, "verify", interrupted)
    monkeypatch.setattr(build.specs, "note", lambda *_: None)
    monkeypatch.setattr(measure, "env_of", lambda *_: ({}, {}))
    monkeypatch.setattr(measure.oneshot_budget_view, "problem", lambda *_: "")
    monkeypatch.setattr(measure, "_measure_request", lambda *a, **kw: None)
    monkeypatch.setattr(measure.product, "started", interrupted)
    monkeypatch.setattr(smoke.gpu_profile, "watch", interrupted)
    monkeypatch.setattr(gpu_queue, "launched", queued)
    for invoke in (
        lambda: build.junit(tmp_path, run, state, "pytest"),
        lambda: build.judged(tmp_path, run, state, ["pytest"], {}),
        lambda: measure.speculative_score(state, {"inputs": [], "episodes": []}, tmp_path, halt),
        lambda: smoke._run_step(tmp_path, run, o, {}, {}, halt, "test", "pytest", tmp_path / "out",
                                {}, 1, ("sample", "smoke", "head", {}), None),
        lambda: serve._check_mode(state, {}, tmp_path, {}, halt, None, {}, "auto", phase="serve",
                                  resources={}, fingerprint="key", product=measure.product, specs=build.specs, run=run),
        lambda: pre.execute(tmp_path, o, tmp_path, {"command": "pytest", "id": "one"}, halt, {}, {}, {}, "sample"),
    ):
        with pytest.raises(RuntimeError, match="interrupted"):
            invoke()
        assert not pause.is_suspended("sample")
    assert seen == ["RRSI", "smoke", "serve_check", "pre-measure"]
    assert state["oneshot"]["slice_paused_s"] == 24


class Timers:
    def __init__(self, ticks, **kw):
        self.ticks, self.queue, self.expired = ticks, [], []
        self.deadline = pause.TurnDeadline(
            {"hard_budget_s": 3300, "elapsed_s": 3290}, clock=ticks.time, wall_clock=ticks.time,
            on_expire=lambda: self.expired.append(ticks.now), timer_factory=self.timer, **kw)
        self.deadline.start()

    def timer(self, delay, callback):
        item = (self.ticks.now + delay, callback)
        return SimpleNamespace(start=lambda: self.queue.append(item),
                               cancel=lambda: self.queue.remove(item) if item in self.queue else None)

    def fire(self, at):
        due, fire = self.queue.pop(0)
        assert due == at
        self.ticks.now = due
        fire()


def test_turn_deadline_rearms_during_server_suspension_and_live_gpu_job_then_expires_after(ticks, state):
    live = [False]
    timers = Timers(ticks, repo="sample", worktree="tree", gpu_probe=lambda *a, **kw: (live[0], "gpu_job"))
    deadline = timers.deadline
    try:
        ticks.advance(5)
        with pause.suspend("sample", "gpu_queue"):
            timers.fire(110)
            live[0] = True
        timers.fire(115)
        assert not timers.expired
        live[0] = False
        timers.fire(120)
        assert timers.expired == [120] and deadline.excluded_s == 10
        assert deadline.paused_fields(state["oneshot"]) == {"slice_paused_s": 10}
    finally:
        deadline.stop()

    # Poll during a shell call, even if the whole job ends before the original hard deadline.
    live[0] = True
    timers = Timers(ticks, repo="sample", worktree="tree", gpu_probe=lambda *a, **kw: (live[0], "gpu_queue"),
                    pause_poll_s=2)
    deadline = timers.deadline
    try:
        deadline.on_event(Event("tool", "compile", {"tool": "commandExecution"}))
        timers.fire(122)
        timers.fire(124)
        live[0] = False
        timers.fire(126)
        deadline.on_event(Event("delta"))
        timers.fire(128)
        timers.fire(134)
        assert deadline.excluded_s == 4 and timers.expired == [134]
    finally:
        deadline.stop()


def test_gpu_live_job_probe_ignores_stale_wrapped_marker_file(ticks, tmp_path, monkeypatch):
    monkeypatch.setattr(gpu_queue, "home", lambda: tmp_path)
    marker = gpu_queue.wrapped("stale")
    marker.parent.mkdir()
    marker.touch()
    tree = tmp_path / "tree"
    place = tmp_path / "queue" / "1"
    place.parent.mkdir()
    place.touch()
    who = place.with_suffix(".who")
    who.write_text(json.dumps({"session": {"pid": 17}, "request": {"keys": gpu_queue.conflicts(roots=[tree])}}),
                   encoding="utf-8")
    assert gpu_queue.session_has_live_job(tree, session_pid=17) == (False, "")
    timers = Timers(ticks, worktree=tree, session_pid=17)
    timers.fire(110)
    timers.deadline.stop()
    assert timers.expired == [110]
    if os.name != "nt":
        return
    handle = gpu_queue.K.CreateFileW(str(place), 0x80000000, 0, None, 3, 0x80, None)
    assert handle and handle != gpu_queue.BAD
    try:
        assert gpu_queue.session_has_live_job(tree) == (True, "gpu_queue")
        assert gpu_queue.session_has_live_job(tmp_path / "other") == (False, "")
        who.write_text(json.dumps({"session": {"pid": 17}, "request": {"keys": gpu_queue.conflicts(roots=[tree / "src"])}}),
                       encoding="utf-8")
        assert gpu_queue.session_has_live_job(tree) == (True, "gpu_queue")
        (tmp_path / "grants").mkdir()
        (tmp_path / "grants" / "1.json").touch()
        assert gpu_queue.session_has_live_job(session_pid=17) == (True, "gpu_job")
        who.write_text("!", encoding="utf-8")
        assert gpu_queue.session_has_live_job(tree) == (False, "")
    finally:
        gpu_queue.K.CloseHandle(handle)
    assert gpu_queue.session_has_live_job(tree) == (False, "")


def test_pure_test_command_classifier_allows_real_runners_and_rejects_sleep_and_chaining():
    pinned = ("suite --output={report}", "sleep 100", "echo x && pytest")
    for s in ("pytest -q tests", "python -m pytest --junitxml=out.xml", "python3 -m unittest", "py -m pytest",
              "uv run pytest", "uv run python -m pytest", "cargo test", "cargo nextest run", "gradlew test",
              "./gradlew test", r".\gradlew.bat test", "vitest", "npx vitest", "npx jest", "jest", "npm run test",
              "npm test", "pnpm test", "dotnet test", "go test ./...", "flutter test", "cd service && pytest",
              "MODE=ci pytest", "$env:MODE='ci'; pytest", "suite --output=artifacts/result.xml"):
        assert pause.is_pure_test_command(s, pinned), s
    for s in ("", "   ", "pytest && sleep 60", "pytest; echo ok", "pytest | cat", "pytest || ping localhost",
              "sleep 100", "echo pytest", "start-sleep 60", "timeout 20 pytest", "python -c 'import time'",
              "node -e test", "pwsh -command pytest", "cd .. && pytest", "cd src && pytest && npm test",
              "echo x && pytest", "pytest $(id)", "pytest\nsleep", "pytest -c config", "pytest > out",
              "pytest `something`", "pytest # comment", "python suite.py", "suite --output=X extra", "pytestx",
              "pytest -e foo", "$env:A=1; pytest; ping", "cd tmp/../x && pytest", "pytest &"):
        assert not pause.is_pure_test_command(s, pinned), s


def test_in_turn_test_pause_enforces_hard_cap_against_hung_test(ticks):
    timers = Timers(ticks)
    deadline = timers.deadline
    deadline.on_event(Event("tool", "pytest", {"tool": "commandExecution"}))
    assert pause.MAX_IN_TURN_TEST_PAUSE_S == 2700
    for at in range(110, 2800, 5):
        timers.fire(at)
        assert not timers.expired
    timers.fire(2800)
    timers.fire(2810)
    deadline.stop()
    assert deadline.excluded_s == deadline.in_turn_test_pause_s == 2700 and timers.expired == [2810]


def test_in_turn_test_pause_ends_immediately_on_next_non_chunk_event(ticks):
    timers = Timers(ticks, max_in_turn_test_pause_s=9)
    d = timers.deadline
    for event in (Event("delta"), Event("tool", "", {"tool": "tool_result", "item_id": "final"}),
                  Event("tool", "git status", {"tool": "Bash"}), Event("error"), Event("done")):
        d.on_event(Event("tool", "Bash · $ pytest", {"tool": "Bash"}))
        ticks.advance(1)
        d.on_event(Event("tool", "output", {"item_id": "chunk"}))
        ticks.advance(1)
        d.on_event(event)
        assert d._test_pause_at is None
        ticks.advance(1)
    d.stop()
    assert d.in_turn_test_pause_s == d.excluded_s == 9


def test_turn_closing_flushes_in_turn_excluded_seconds_into_slice_paused_s(state, ticks, monkeypatch):
    store = records.store("sample")
    monkeypatch.setattr(build.work.Run, "finish", lambda self: None)
    for stopped in (False, True):
        turn = object.__new__(build.Turn)
        turn.repo, turn.lane, turn.token, turn.sender = "sample", "", "me", -1
        turn.stage, turn.checked, turn.events, turn.ended = "tests", True, [], threading.Event()
        turn._settled, turn.started_at, turn.verify_head = True, ticks.now, "head"
        store.put(inflight={"turn": turn.token}, working="tests", **clock.reset_budget())
        d = turn.deadline = Timers(ticks, repo="sample").deadline
        d.on_event(Event("tool", "pytest", {"tool": "commandExecution"}))
        ticks.advance(5)
        store.put(**clock.reset_budget())
        ticks.advance(4)
        d.stop()
        if stopped:
            store.put(working=None)
        turn.closing()
        assert d.excluded_s == 9
        assert store.get()["slice_paused_s"] == (0 if stopped else 4)


def test_provider_capacity_wait_suspends_and_resumes_cleanly(state, ticks, monkeypatch):
    chat = Mock(is_codex=True)
    monkeypatch.setattr(oneshot, "ChatSession", lambda *a, **kw: chat)
    monkeypatch.setattr(oneshot, "role_config", lambda *_: {"model": "codex:fixture", "effort": ""})
    store = records.store("sample")
    busy = Event("tool", "waiting", {"tool": "busy"})

    def stream(*args, **kwargs):
        yield busy
        ticks.advance(4)
        assert pause.is_suspended("sample")
        yield busy
        ticks.advance(2)
        if failed:
            raise RuntimeError("offline")
        yield Event("delta", "yes")
        assert not pause.is_suspended("sample")
        yield Event("done", "yes")

    chat.say.side_effect = stream
    for failed in (False, True):
        if failed:
            with pytest.raises(RuntimeError, match="offline"):
                oneshot.ask(store, "review", "system", "ask")
        else:
            assert oneshot.ask(store, "review", "system", "ask")[0] == "yes"
        assert not pause.is_suspended("sample")
    assert store.get()["slice_paused_s"] == 12
    timers = Timers(ticks, max_in_turn_test_pause_s=1)
    d = timers.deadline
    d.on_event(busy)
    timers.fire(122)
    d.on_event(Event("delta"))
    timers.fire(127)
    timers.fire(132)
    d.stop()
    assert timers.expired == [132] and d.excluded_s == 10 and not d.in_turn_test_pause_s
