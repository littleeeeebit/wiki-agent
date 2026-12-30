"""Structural build handoffs through the real work queue with an offline worker."""

import asyncio
import json
from pathlib import Path
import shutil
import threading
from unittest.mock import Mock

import pytest

from agent import Event
from common.budget import Cancelled
from main import decisions, specs, work
from test_main import client, no_machine_settings, parse, settled, until  # noqa: F401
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
    calls = [r["call"] for r in decisions._rows((repo.name, sid)) if r["schema_version"] == decisions.HOST_USAGE]
    assert [c["subagent_leaf"] for c in calls] == [None, None, "fresh_debugger"]
    assert all(c["false_done_flag"] and c["reasoning_tier"] == "T2" for c in calls)
    assert "private retry" not in json.dumps(calls)
    assert not remote.pushes()


@pytest.mark.parametrize("name,write", [("mechanical_finisher", True), ("mechanical_finisher", False),
                                        ("fresh_debugger", True)])
def test_live_leaf_attachment_keeps_the_asking_session(repo, monkeypatch, name, write):  # noqa: F811
    path, web = str(repo), client()
    main = work.ChatSession(repo, model="opus", write=True)
    work._sessions[path] = main
    run = work.LeafRun(work.Run(main), repo, name, "assignment", write=write)
    opened, answered = threading.Event(), threading.Event()
    replies = []
    open_child = run._open

    def opening(leaf):
        assert opened.wait(10)
        return open_child(leaf)

    async def attach(turn):
        seen = []
        async for chunk in work.events(path, turn).body_iterator:
            seen.extend(parse(chunk))
            if seen and seen[-1]["kind"] == "approval":
                break
        return seen

    def provider(self, *_):
        # ChatSession.say stamps the real child and parent IDs on these events.
        yield Event("progress", "Checking")
        yield Event("approval", "Continue?", {"id": "q1", "tool": "Read"})
        assert answered.wait(10)
        yield Event("done", "Finished")

    def answer(self, request, allow, *_):
        replies.append((self, request, allow))
        answered.set()
        return True

    monkeypatch.setattr(work.ChatSession, "_guarded", provider)
    monkeypatch.setattr(work.ChatSession, "answer", answer)
    monkeypatch.setattr(run, "_open", opening)
    monkeypatch.setattr(work, "feed", work.Feed())
    monkeypatch.setattr(specs, "check", lambda path, run, text: specs.note(run, "Checked"))
    work.begin(repo, main, "start", lambda: None, run)
    try:
        early = web.get("/api/work/log", params={"path": path}).json()["running"]
        old = {"path": path, "id": "q1", "allow": True, "session_id": main.id}
        assert web.post("/api/work/answer", json=old).status_code == 409
        opened.set()
        first = asyncio.run(attach(early["turn"]))
        assert [e["kind"] for e in first] == ["progress", "approval"]
        log = web.get("/api/work/log", params={"path": path}).json()
        child, running = run.chat, log["running"]
        owner = running["session_id"]
        assert {e["session_id"] for e in first} == {owner}
        assert child.id == owner
        assert early["session_id"] == owner != main.id == log["session_id"]
        assert [e["session_id"] for e in work.feed.events if e["kind"] == "turn"] == [owner]
        body = {"path": path, "id": first[-1]["meta"]["id"], "allow": True, "session_id": owner}
        assert web.post("/api/work/answer", json={**body, "session_id": main.id}).status_code == 409
        assert web.post("/api/work/answer", json=body).is_success
        assert replies == [(child, "q1", True)]
    finally:
        opened.set()
        answered.set()
        settled(path)
    params = {"path": path, "turn": running["turn"], "after": first[-1]["seq"]}
    rest = parse(web.get("/api/work/events", params=params).text)
    assert [e["kind"] for e in rest] == ["answered", "done", "tool"]
    assert rest[1]["meta"]["model_profile_id"] == "claude"
    assert rest[1]["meta"]["subagent_leaf"] == name
    assert rest[1]["meta"]["reasoning_tier"] == ("T1" if name == "mechanical_finisher" else "T2")
    assert {(e["session_id"], e["parent_id"]) for e in first + rest} == {(owner, main.id)}
    assert run.chat is main and web.post("/api/work/answer", json=body).status_code == 409


def test_restart_during_leaf_keeps_progress_but_resumes_only_the_coordinator(repo, tmp_path, monkeypatch):  # noqa: F811
    main = work.ChatSession(repo, model="opus", write=True)
    main.session_id = "coordinator-thread"
    work.remember(repo, "assistant", "Starting", session_id=main.session_id, model=main.model, provider="claude")
    run = work.LeafRun(work.Run(main), repo, "fresh_debugger", "debug", write=True)

    def provider(self, *_):
        self.session_id = "disposable-thread"
        yield Event("delta", "Working")
        shutil.copytree(work.LOGS, tmp_path / "stream")
        yield Event("done", "Finished", {"session_id": self.session_id, "tokens": {"in": 7}})

    def check(path, run, text):
        specs.note(run, "Checked")
        shutil.copytree(work.LOGS, tmp_path / "gate")

    monkeypatch.setattr(work.ChatSession, "_guarded", provider)
    monkeypatch.setattr(specs, "check", check)
    work.begin(repo, main, "start", lambda: None, run)
    until(lambda: not work._turns)
    assert run.done and not run.journal.file.exists()
    for stage, text in (("stream", "Working"), ("gate", "Finished")):
        monkeypatch.setattr(work, "LOGS", tmp_path / stage)
        assert b"disposable-thread" not in next(work.LOGS.glob("*/*.pending")).read_bytes()
        work.recover()
        rows = work.recall(repo)
        answer = rows[-1]
        assert answer["interrupted"] and answer["text"] == text and answer["turn"] == run.turn
        assert work.resumable(rows, "claude", main.model) == main.session_id
        assert answer["leaf"] == run.leaf and "session_id" not in answer
        if stage == "gate":
            assert answer["tokens"] == {"in": 7} and answer["steps"][answer["answered"]]["text"] == "Checked"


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
