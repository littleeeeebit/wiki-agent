"""A failed tool call is recoverable; only terminal errors fail a host turn."""

import subprocess
import threading
from types import SimpleNamespace

import pytest

import agent
import improvement_host
from agent.chat_events import Event
from main import maintenance, refactor, runtime, work
from test_loop import Reviewer, Worker, allow, deny, fixed, looped, pr_spec
from test_loop import no_machine_settings as no_machine_settings
from test_loop import template as template
from test_loop import world as world


def test_a_repair_turn_recovers_from_a_failed_tool_call(request, monkeypatch):
    spec = pr_spec(request.getfixturevalue("world"), "repair-tool-recovered", 7)
    finding = "[P1] a.txt:1 — wrong path"
    say = Worker.say

    def recovered(worker, text, halt=None):
        yield Event("tool", "Run mcp_wiki_reads_abc_pr_diff", {"tool": "other", "error": True}, worker.id)
        yield from say(worker, text, halt)

    monkeypatch.setattr(Worker, "say", recovered)
    Reviewer.replies = [deny(finding), allow]
    Worker.replies = [fixed((finding, "fixed"))]
    assert looped(spec["id"])["state"] == "머지 가능"


@pytest.mark.parametrize("host", ["refactor", "maintenance", "improvement"])
@pytest.mark.parametrize("terminal", [
    Event("done", "Hypothesis: recovered", {"error": False, "tokens": {"in": 3, "out": 2}}),
    Event("done", "Model error", {"error": True}),
    Event("error", "Failed"),
], ids=["recovered", "failed-done", "error"])
def test_host_turn_distinguishes_tool_errors_from_terminal_errors(tmp_path, monkeypatch, host, terminal):
    def git(*args):
        return subprocess.run(["git", "-C", str(tmp_path), *args], check=True, capture_output=True)

    git("init", "-q")
    git("-c", "user.name=Test", "-c", "user.email=test@example.test", "commit", "--allow-empty", "-qm", "base")
    closed, remembered = [], []
    tool_error = Event("tool", "Run mcp_wiki_reads_abc_pr_diff", {"tool": "other", "error": True})

    def say(*args):
        yield tool_error
        if host == "improvement":
            (tmp_path / "candidate.txt").write_text("candidate\n", encoding="utf-8")
        yield terminal

    chat = SimpleNamespace(id="host-turn", is_codex=False, model="agy:test", repo=tmp_path,
                           say=say, close=lambda: closed.append(True), stop=lambda *_: None)
    monkeypatch.setattr(refactor, "ChatSession", lambda *args, **kwargs: chat)
    monkeypatch.setattr(agent, "ChatSession", lambda *args, **kwargs: chat)
    monkeypatch.setattr(work, "session", lambda *args, **kwargs: chat)
    monkeypatch.setattr(work, "remember", lambda *args, **kwargs: remembered.append(kwargs))
    monkeypatch.setattr(work, "feed", work.Feed())
    monkeypatch.setattr(work, "_runs", {})
    monkeypatch.setattr(work.errorlog, "record", lambda *args, **kwargs: None)
    monkeypatch.setattr(runtime, "stopping", threading.Event())
    failed = terminal.kind == "error" or terminal.meta.get("error", False)

    if host == "refactor":
        run = {"id": "turn-errors", "role": {"model": "agy:test", "effort": ""},
               "spent": {"seconds": 0, "calls": 0, "tokens": 0}}
        worker = refactor.Worker(tmp_path, run)
        if failed:
            with pytest.raises(refactor.Stop) as caught:
                refactor.turn(worker, run, "Read the repository", "Read only", tmp_path)
            assert (caught.value.reason, caught.value.detail) == ("host", terminal.text)
        else:
            assert refactor.turn(worker, run, "Read the repository", "Read only", tmp_path) == terminal.text
            assert worker.budget.used["tokens"] == 5
        assert worker.active is None
    elif host == "maintenance":
        spec = {"cell": {"model": chat.model}}
        if failed:
            with pytest.raises(ValueError, match=terminal.text):
                maintenance.repair(tmp_path, spec, [("lint", "Fix the document")])
        else:
            assert maintenance.repair(tmp_path, spec, [("lint", "Fix the document")]) is None
    else:
        result = improvement_host.propose({"root": str(tmp_path), "limits": {"seconds": None}},
                                          {"goal": "Simplify", "tier": "L1", "files": [], "tests": []},
                                          "agy:test", "")
        if failed:
            assert result["error"] == terminal.text
        else:
            assert "error" not in result
            assert result["edits"] == [{"component": "step", "hypothesis": "recovered", "paths": ["candidate.txt"]}]
            assert "candidate" in result["patch"]
            assert result["usage"] == {"calls": 1, "tokens": 5}
        assert not (tmp_path / "candidate.txt").exists()

    assert closed == ([] if host == "maintenance" else [True])
    if host != "improvement":
        assert remembered[-1]["error"] == (terminal.text if failed else "")
        active = work._runs[str(tmp_path)]
        assert active.done
        assert active.events[0]["meta"] == tool_error.meta
        assert work.feed.events[-2]["title"] == ("에이전트 실행 실패" if failed else "에이전트 실행 완료")
