"""Structural build handoffs through the real work queue with an offline worker."""

import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from common.budget import Cancelled
from main import decisions, specs, work
from test_main import client, no_machine_settings, settled, until  # noqa: F401
from test_specs import FAIL, Remote, Worker, _adapter, _git, fresh_workers, made, repo, report, spec_block, started  # noqa: F401


def test_second_failure_opens_one_fresh_debugger_on_existing_tree(repo, tmp_path, monkeypatch):  # noqa: F811
    remote, web = Remote(), client()
    monkeypatch.setattr(decisions, "LOGS", tmp_path / "actions")
    monkeypatch.setattr(work, "ChatSession", Worker)
    monkeypatch.setattr(specs, "sh", remote)
    monkeypatch.setattr(specs, "selected", lambda *_: {"selection": "mapped", "commands": [FAIL], "reason": "fixture"})
    _adapter(repo, FAIL)
    def fix(path, halt):
        (path / "a.txt").write_text("coordinator fix", encoding="utf-8")
        _git(path, "commit", "-am", "fix: attempt repair")
        return report(True, True)

    Worker.replies = [report(True, True), fix, report(True, True)]
    sid = made(repo, spec_block())[0]["id"]
    path = started(web, sid)
    first = specs.load(repo.name, sid)["gate"]
    assert first["attempts"] == 1 and len(Worker.made) == 1
    marker = Path(path) / "a.txt"
    response = web.post("/api/work/say", json={"path": path, "model": "claude:default", "text": "private retry"})
    assert response.is_success
    until(lambda: not work._turns)
    run = settled(path)
    main, debugger = Worker.made
    assert run.chat is main is work._sessions[path] and main.alive and not debugger.alive
    assert debugger.write and debugger.parent_id == main.id and debugger.path == Path(path)
    assert len(debugger.heard) == 1 and "private retry" not in debugger.heard[0] + debugger.system
    diagnostic = json.loads(debugger.heard[0].splitlines()[-1])
    assert diagnostic["attempts"] == 2 and diagnostic["failed_command"] == FAIL
    last_gate = specs.load(repo.name, sid)["gate"]
    assert diagnostic["head"] == last_gate["head"] != first["head"]
    assert diagnostic["code"] == first["code"] and diagnostic["tail"]
    assert last_gate["attempts"] == 3 and marker.read_text(encoding="utf-8") == "coordinator fix"
    last = work.recall(Path(path))[-1]
    assert last["leaf"] == "fresh_debugger" and "session_id" not in last
    assert decisions.task_summary((repo.name, sid))["host"]["calls"] == 3
    assert not remote.pushes()


def test_stop_reaches_active_leaf_and_coordinator_is_restored(tmp_path, monkeypatch):
    main, child = Mock(id="owner", leaf_depth=0), Mock(id="leaf")
    parent = work.Run(main)
    run = work.LeafRun(parent, tmp_path, "fresh_debugger", "debug", write=True)
    monkeypatch.setattr(run, "_open", lambda _: child)
    monkeypatch.setitem(work._runs, str(tmp_path), run)
    child.say.return_value = iter(["partial"])
    stream = run.reply("fix")
    assert next(stream) == "partial" and run.chat is child
    work.stop(work.Stop(path=str(tmp_path), turn=run.turn))
    with pytest.raises(Cancelled):
        next(stream)
    assert parent.halt.is_set() and run.chat is main
    child.stop.assert_called_once_with(parent.halt)
    child.close.assert_called_once()
    main.stop.assert_not_called()
    main.close.assert_not_called()
