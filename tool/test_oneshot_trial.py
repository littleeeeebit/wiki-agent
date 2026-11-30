"""The build's trial measurement (`oneshot_trial`, plan 15b): asked with `measure-request`, run by the server."""

import contextlib
import threading
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from main import oneshot_trial as trial

REQUEST = "Built the dub path.\n\n```measure-request\n```\n"


def test_the_block_is_read_only_as_a_fenced_block():
    assert trial.requested(REQUEST)
    assert trial.requested("```measure-request\n\n```")
    assert not trial.requested("I will send `measure-request` later.")
    assert not trial.requested("```done-report\n{}\n```")


@pytest.fixture
def plan():
    found = {"plan": {"app": {"run": {"program": "app.exe"}}, "measure": {"command": "node m.mjs {out}"}},
             "dirty": ""}

    def planned(path, spec, head):
        if isinstance(found["plan"], Exception):
            raise found["plan"]
        return found["plan"]

    with patch.object(trial.measured, "planned", planned), \
            patch.object(trial.specs, "status", lambda path: SimpleNamespace(stdout=found["dirty"])):
        yield found


def test_a_request_is_taken_only_in_a_build_turn_of_a_pc_app_on_a_clean_tree(plan, tmp_path):
    assert trial.refused(tmp_path, {}, "build") == ""
    assert "빌드 턴에서만" in trial.refused(tmp_path, {}, "tests")
    plan["plan"] = ValueError("`.wiki/measure.json` 가 없다")
    assert "실측 계획이 없다" in trial.refused(tmp_path, {}, "build")
    plan["plan"] = {"serve": {"command": "x"}, "measure": {"command": "m {out}"}}
    assert "`serve`" in trial.refused(tmp_path, {}, "build")
    plan["plan"] = {"app": {"run": {}}, "measure": {"command": "m {out}"}}
    plan["dirty"] = " M src/a.rs\n?? log.txt"
    why = trial.refused(tmp_path, {}, "build")
    assert "src/a.rs" in why and "log.txt" in why


@pytest.fixture
def record(monkeypatch):
    """One run's record, as `oneshot_spec` keeps it."""

    o = {"trials": []}
    stops = []

    def saved(repo, oneshot=None, **_):
        o.update(oneshot or {})
        return {"oneshot": o}

    monkeypatch.setattr(trial.oneshot_spec, "spec_of", lambda repo: {"repo": repo, "oneshot": o})
    monkeypatch.setattr(trial.oneshot_spec, "saved", saved)
    monkeypatch.setattr(trial.oneshot_spec, "store", lambda repo: SimpleNamespace(
        key=f"test-trial-{repo}", stop=lambda reason, detail, **_: stops.append((reason, detail))))
    yield o, stops
    trial.oneshot._workers.pop("test-trial-r", None)


def test_an_accepted_request_records_its_commit_closes_the_cli_and_starts_the_trial(record, tmp_path):
    o, _ = record
    closed, started = [], []
    trial.work._sessions[str(tmp_path)] = SimpleNamespace(close=lambda: closed.append(True))
    with patch.object(trial, "trial", lambda repo, n: started.append((repo, n))):
        go = trial.accepted("r", tmp_path, "abc123")
        assert not o["trials"] and not closed   # nothing is recorded or ends before the turn lets the tree go
        assert go()
        assert o["trials"][0]["head"] == "abc123" and o["trials"][0]["status"] == "queued"
        assert o["trial_head"] == "abc123" and o["working"] == "trial"
        trial.oneshot._workers["test-trial-r"].join(5)   # the run's worker: shutdown joins it
    assert closed == [True] and started == [("r", 1)]
    assert str(tmp_path) not in trial.work._sessions   # the next turn starts the CLI again, resuming


def test_a_worker_that_cannot_start_settles_its_trial(record, tmp_path):
    o, stops = record

    class Refused:
        def __init__(self, **_):
            pass

        def start(self):
            raise RuntimeError("can't start new thread")

    with patch.object(trial.threading, "Thread", Refused), pytest.raises(RuntimeError):
        trial.accepted("r", tmp_path, "abc123")()
    assert o["trials"][0]["status"] == "failed" and o["working"] is None and stops


def test_its_end_waits_as_the_runs_note_for_the_next_build_turn_with_the_programs_write_time(record):
    o, _ = record
    o["trials"] = [{"n": 1, "head": "abcdef1234567", "status": "running"}]
    o["trial_carry"] = {"due": {"head": "h", "turn": "t1"}, "more": "Findings still open: F1"}
    sent = []
    with patch.object(trial.oneshot_build, "send", lambda repo, stage, text: sent.append((stage, text))):
        then = trial.ended("r", 1, {"status": "failed", "gate_started": 1000.0, "program_written": 900.0,
                                    "metrics": [{"id": "ko", "value": 0.2, "ok": False, "person": False}],
                                    "tail": "speech heard: 7 s"})
        text = o["trial_note"]   # saved before any send: a diverted or cut handoff leaves it for the next build turn
        then()
    assert "trial measurement 1" in text and "failed" in text
    assert "did not rebuild it" in text and "ko=0.2" in text and "speech heard" in text
    stage, carried = sent[0]
    assert stage == "build" and carried.refusal == {"head": "h", "turn": "t1"} and "F1" in carried
    assert o["trials"][0]["status"] == "failed"


def test_the_trial_launches_on_its_own_desktop_and_its_note_names_the_programs_log_copies(record, tmp_path,
                                                                                          monkeypatch):
    o, _ = record
    monkeypatch.setattr(trial.oneshot_logs.tempfile, "gettempdir", lambda: str(tmp_path / "temp"))
    data, modes = tmp_path / "measure-app" / "data", []
    data.mkdir(parents=True)

    @contextlib.contextmanager
    def nothing(*a, **k):
        yield None

    @contextlib.contextmanager
    def started(spec, plan, tree, env, halt, log, hide, mode, *a, **k):
        modes.append(mode)
        (data / "app.log").write_text("this run\n", encoding="utf-8")   # what the program wrote while measured
        yield None

    plan = {"app": {"run": {"program": "app.exe"}}, "measure": {"command": "m {out}", "minutes": 1}, "clips": False}
    with patch.multiple(trial, apart=lambda *a: "", seeded=lambda spec: "", linked=lambda *a, **k: "",
                        folder=lambda spec: data.parent), \
            patch.multiple(trial.measured, planned=lambda *a: plan, env_of=lambda *a: ({}, {}), fresh=lambda *a: "",
                           report_of=lambda *a: {"metrics": [], "error": "metric failed"}, kept_from=lambda *a: "",
                           clips_of=lambda *a: []), \
            patch.multiple(trial.oneshot_build, run_as=lambda c, o, t: c, toolchain=lambda spec: None,
                           judged=lambda *a: {"ok": True, "head": "abcdef1234567"}), \
            patch.object(trial.oneshot_desktop, "built", lambda *a: ""), \
            patch.object(trial.gpu_queue, "launched", nothing), patch.object(trial.product, "started", started), \
            patch.object(trial.specs, "gate", lambda *a, **k: (1, "", None)):
        fields = trial.measuring("r", SimpleNamespace(folder=tmp_path / "records"), {"repo": "r", "oneshot": o},
                                 tmp_path, {"gate": "g"}, {"n": 4, "head": "abcdef1234567"}, threading.Event(), {})
    assert modes == ["auto"]   # the server's own launch: on a desktop of its own, muted (`running`)
    copy = trial.oneshot_logs.root("r") / "trial-4" / "app.log"
    assert fields["status"] == "failed" and copy.read_text(encoding="utf-8") == "this run\n"
    o["trials"] = [{"n": 4, "head": "abcdef1234567", "status": "running"}]
    with patch.object(trial.oneshot_build, "send", lambda *a: None):
        trial.ended("r", 4, fields)
    assert str(copy) in o["trial_note"] and "removed when this turn ends" in o["trial_note"]


def test_the_view_serves_only_the_running_launch_and_only_on_this_pc(record, monkeypatch):
    from fastapi import HTTPException

    from main import oneshot_measure as measured

    o, _ = record
    frames = []
    watch = SimpleNamespace(view=lambda: frames[-1] if frames else None)
    here = SimpleNamespace(headers={"host": "127.0.0.1:19856"})
    tunnel = SimpleNamespace(headers={"host": "127.0.0.1:19856", "cf-connecting-ip": "203.0.113.9"})
    monkeypatch.setattr(measured.oneshot_spec, "spec_of", lambda repo: {"repo": repo, "oneshot": o})
    monkeypatch.setitem(trial.RUNNING, "r", {"n": 2, "head": "b", "halt": object()})
    monkeypatch.setitem(measured.product.WATCHING, "r", watch)

    def code(kind, n, request=here):
        try:
            return measured.frame("r", kind, n, request).status_code
        except HTTPException as exc:
            return exc.status_code

    assert code("trial", 2) == 204   # running, no frame yet
    frames.append(b"\x89PNG")
    response = measured.frame("r", "trial", 2, here)
    assert response.body == b"\x89PNG" and response.media_type == "image/png"
    assert code("trial", 2, tunnel) == 403   # never through the paired mobile tunnel
    assert code("trial", 1) == 404 and code("measure", 2) == 404   # another launch than the one running
    trial.RUNNING["r"] = {"n": 3, "head": "c", "halt": object()}   # replaced by the next trial
    assert code("trial", 2) == 404
    trial.RUNNING.pop("r")   # ended or stopped
    assert code("trial", 3) == 404
    halt = object()   # the server's own measurement, running now
    monkeypatch.setitem(measured.HALTS, "r", halt)
    monkeypatch.setitem(measured.RUNNING, "r", {"n": 5, "halt": halt, "mode": "auto"})
    o["working"] = "measure"
    assert code("measure", 5) == 200 and code("measure", 4) == 404
    measured.RUNNING["r"] = {"n": 5, "halt": halt, "mode": "owner"}   # the owner's round runs on their own desktop
    assert code("measure", 5) == 404
    measured.product.WATCHING.pop("r")   # the launch ended: its watch went with it
    measured.RUNNING["r"] = {"n": 5, "halt": halt, "mode": "auto"}
    assert code("measure", 5) == 404


def test_a_restart_after_the_result_and_before_its_turn_stops_the_run_for_resume(record):
    o, stops = record
    o.update(trial_note="The server ran trial measurement 1: passed.", working=None, stopped=None)
    trial.interrupted("r", o)
    assert stops[-1][0] == "restart"


def test_a_server_going_down_during_dispatch_starts_no_worker(record, tmp_path):
    o, stops = record
    with patch.object(trial.runtime.stopping, "is_set", lambda: True), \
            patch.object(trial, "trial", lambda repo, n: pytest.fail("started")):
        assert trial.accepted("r", tmp_path, "abc")()
    assert o["trials"][0]["status"] == "interrupted" and stops[-1][0] == "restart"
    assert "test-trial-r" not in trial.oneshot._workers


def test_a_wrong_input_goes_into_the_note_with_no_question(record):
    o, stops = record
    o["trials"] = [{"n": 1, "head": "abcdef1234567", "status": "running"}]
    sent = []
    with patch.object(trial.oneshot_build, "send", lambda repo, stage, text: sent.append(text)):
        trial.ended("r", 1, {"status": "input", "input_error": {"asked": "VKD_VIDEO_URL"}})()
    assert sent and "VKD_VIDEO_URL" in o["trial_note"] and not stops


def test_a_stopped_trial_leaves_the_run_stopped_and_a_restart_marks_it_interrupted(record):
    o, stops = record
    o["trials"] = [{"n": 1, "head": "a" * 12, "status": "running"}]
    assert trial.ended("r", 1, {"status": "stopped"}) is None
    assert stops and "시험 실측 1" in stops[-1][1]
    o["trials"] = [{"n": 2, "head": "b" * 12, "status": "queued"}]
    trial.interrupted("r", o)
    assert o["trials"][0]["status"] == "interrupted" and stops[-1][0] == "restart"


def test_a_moved_tree_ends_the_trial_superseded(record):
    o, _ = record
    o["trials"] = [{"n": 1, "head": "a" * 12, "status": "running"}]
    sent = []
    with patch.object(trial.oneshot_build, "send", lambda repo, stage, text: sent.append(text)):
        trial.later("r", 1, {"status": "superseded", "error": "HEAD moved"})()()
    assert o["trials"][0]["status"] == "superseded" and sent and "superseded" in o["trial_note"]


def test_the_card_shows_the_running_trial_and_the_finished_ones():
    trial.RUNNING["r"] = {"n": 2, "head": "b", "halt": object()}
    try:
        shown = trial.view({"trials": [{"n": 1, "status": "failed"}, {"n": 2, "status": "running"}]}, "r")
    finally:
        trial.RUNNING.pop("r")
    assert shown["running"] == {"n": 2, "head": "b"}
    assert [t["n"] for t in shown["trials"]] == [2, 1]


def test_a_trial_uses_its_own_folder_never_the_measurements():
    spec = {"repo": "r"}
    with patch.object(trial.product, "folder", lambda spec: __import__("pathlib").Path("X/measure-app")):
        assert trial.folder(spec).as_posix() == "X/measure-app/trial"


def test_the_first_trial_copies_the_measurements_runtime_and_never_its_other_data(tmp_path):
    root = tmp_path / "measure-app"
    (root / "data/runtime/downloads/models").mkdir(parents=True)
    (root / "data/runtime/setup.sqlite3").write_bytes(b"done")
    (root / "data/runtime/downloads/models/m.bin").write_bytes(b"weights")
    (root / "data/settings.sqlite3").write_bytes(b"owner settings")
    with patch.object(trial.product, "folder", lambda spec: root):
        assert trial.seeded({"repo": "r"}) == ""
        (root / "data/runtime/setup.sqlite3").unlink()
        assert trial.seeded({"repo": "r"}) == ""   # kept from one trial to the next, never copied again
        (root / "data/runtime/setup.sqlite3").write_bytes(b"done")
    assert (root / "trial/data/runtime/downloads/models/m.bin").read_bytes() == b"weights"
    assert not (root / "trial/data/settings.sqlite3").exists() and not (root / "trial/data/runtime.part").exists()
    assert (root / "data/runtime/downloads/models/m.bin").read_bytes() == b"weights"   # the original only read


def test_no_runtime_to_copy_stops_the_trial_before_any_download(tmp_path):
    with patch.object(trial.product, "folder", lambda spec: tmp_path / "measure-app"):
        assert "내려받지 않는다" in trial.seeded({"repo": "r"})
    assert not (tmp_path / "measure-app/trial").exists()


def test_the_watchs_verdict_fails_any_end_and_a_stop_keeps_saying_it():
    assert trial.watched({"status": "passed"}, "") == {"status": "passed"}
    seen = trial.watched({"status": "superseded", "error": "moved"}, "`settings.json` changed")
    assert seen["status"] == "failed" and "moved" in seen["error"] and "settings.json" in seen["error"]
    assert trial.watched({"status": "stopped"}, "x")["status"] == "stopped"


def test_a_stop_reaches_only_the_trial_the_card_showed_and_never_a_handed_off_one(record):
    o, _ = record
    flagged = []
    halt = SimpleNamespace(flag=lambda: flagged.append(1), settled=lambda: None, is_set=lambda: bool(flagged))
    trial.RUNNING["r"] = {"n": 2, "halt": halt}
    try:
        with patch.object(trial.oneshot_spec, "view", lambda spec: {}):
            trial.stop("r", 1)
            assert not flagged
            o["trials"] = [{"n": 2, "head": "b" * 12, "status": "running"}]
            sent = []
            with patch.object(trial.oneshot_build, "send", lambda *a: sent.append(a)):
                trial.ended("r", 2, {"status": "passed"}, halt)()
            trial.stop("r", 2)   # handed off: the build turn is the run's to stop
        assert sent and not flagged and "r" not in trial.RUNNING
    finally:
        trial.RUNNING.pop("r", None)


def test_a_worker_gone_before_its_end_settles_the_trial_and_stops_the_run(record):
    o, stops = record
    o["trials"], o["working"] = [{"n": 1, "head": "a" * 12, "status": "queued"}], "trial"
    trial.unsettled("r", 1, "작업트리를 다른 턴이 쓰고 있었다")
    assert o["trials"][0]["status"] == "failed" and o["working"] is None and stops[-1][0] == "block"
    assert "작업트리" in o["trial_note"]
    trial.unsettled("r", 1, "again")   # an ended trial is left as it ended
    assert o["trials"][0]["error"] == "작업트리를 다른 턴이 쓰고 있었다"


def test_a_stop_pressed_before_the_end_is_saved_wins_over_the_result(record):
    o, stops = record
    o["trials"] = [{"n": 1, "head": "a" * 12, "status": "running"}]
    halt = SimpleNamespace(is_set=lambda: True)
    assert trial.ended("r", 1, {"status": "passed"}, halt) is None
    assert o["trials"][0]["status"] == "stopped" and stops and o["trial_note"]


def test_a_stop_pressed_after_the_save_starts_no_build_turn(record):
    o, stops = record
    o["trials"] = [{"n": 1, "head": "a" * 12, "status": "running"}]
    pressed = {"now": False}
    halt = SimpleNamespace(is_set=lambda: pressed["now"])
    sent = []
    with patch.object(trial.oneshot_build, "send", lambda *a: sent.append(a)):
        then = trial.ended("r", 1, {"status": "passed"}, halt)
        pressed["now"] = True
        then()
    assert not sent and stops and o["trials"][0]["status"] == "passed"


def test_a_trial_folder_that_reaches_the_measurements_is_refused(tmp_path):
    root = tmp_path / "measure-app"
    (root / "app").mkdir(parents=True)
    (root / "data").mkdir()
    with patch.object(trial.product, "folder", lambda spec: root):
        assert trial.apart({"repo": "r"}) == ""
        with patch.object(trial, "folder", lambda spec: root / "data" / "inner"):
            assert "겹친다" in trial.apart({"repo": "r"})


def test_a_newer_turns_session_is_left_open(record, tmp_path):
    closed = []
    asking, newer = SimpleNamespace(close=lambda: closed.append("asking")), SimpleNamespace(
        close=lambda: closed.append("newer"))
    trial.work._sessions[str(tmp_path)] = newer
    try:
        with patch.object(trial, "trial", lambda repo, n: None):
            trial.accepted("r", tmp_path, "abc", asking)()
        assert not closed and trial.work._sessions[str(tmp_path)] is newer
    finally:
        trial.work._sessions.pop(str(tmp_path), None)


def test_a_build_turn_closes_with_the_request():
    import re

    from main import oneshot_build

    block = oneshot_build.CLOSES["build"]
    assert re.compile(rf"^```(?:done-report|disposition|{block})[ \t]*\r?$", re.M).search(REQUEST)


def test_an_end_saves_the_trial_and_its_waiting_note_in_one_write(record):
    o, _ = record
    o["trials"], o["working"] = [{"n": 1, "head": "a" * 12, "status": "running"}], "trial"
    writes = []
    real = trial.oneshot_spec.saved

    def saved(repo, oneshot=None, **k):
        writes.append(oneshot)
        return real(repo, oneshot, **k)

    with patch.object(trial.oneshot_spec, "saved", saved):
        trial.ended("r", 1, {"status": "passed"})
    assert len(writes) == 1 and writes[0]["trials"][0]["status"] == "passed" and writes[0]["trial_note"]
    assert writes[0]["working"] is None


def test_the_watchs_verdict_is_masked_with_the_gates_secrets_before_the_launchs_are_known():
    box = {"hide": {"s3cret-token": "[N1]", "cret": "[M1]"}}   # one read, labelled against them all
    assert "s3" not in trial.hidden("wrote C:/x/s3cret-token.txt", box)
    assert trial.hidden("x", {}) == "x"   # before the secrets are read there is nothing to mask


def test_a_build_turn_cut_after_taking_the_note_gives_it_back_at_start(record):
    o, stops = record
    o.update(inflight={"turn": "t", "trial_note": "The server ran trial measurement 1: passed."}, working="build")
    trial.interrupted("r", o)
    assert o["trial_note"] == "The server ran trial measurement 1: passed."


def test_a_turn_cleared_before_it_delivered_gives_the_note_back_in_the_same_save():
    took = {"inflight": {"turn": "t", "trial_note": "N"}}
    assert trial.oneshot_build.back(took) == {"trial_note": "N"}
    assert trial.oneshot_build.back({**took, "trial_note": "newer"}) == {}   # a newer note is never overwritten
    assert trial.oneshot_build.back({"inflight": {"turn": "t"}}) == {}


def test_a_folder_the_scan_cannot_read_is_never_taken_for_clean(tmp_path):
    (tmp_path / "data").mkdir()

    def walk(root, onerror=None):
        onerror(PermissionError(13, "denied", str(root / "x")))
        return iter(())

    with patch.object(trial.os, "walk", walk):
        assert "끝까지 살피지 못했다" in trial.linked(tmp_path / "data", "d", hard=True)


def test_a_file_the_trial_data_shares_by_hard_link_is_refused(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    (data / "settings.sqlite3").write_bytes(b"x")
    assert trial.linked(data, "d", hard=True) == ""
    __import__("os").link(data / "settings.sqlite3", tmp_path / "elsewhere.sqlite3")
    assert "settings.sqlite3" in trial.linked(data, "d", hard=True)
    assert trial.linked(data, "d") == ""
