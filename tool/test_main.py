"""Main flows: query stages, worktrees, approvals, translation and screen access."""

import atexit
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from unittest.mock import patch

from fastapi.testclient import TestClient
import pytest

from agent import chat_local, chat_session
from main import app as main_app
from main import channels as chat_channels
from main import query as chat
from main import specs, work
from agent.chat_session import ChatSession, Event
from common import errorlog


class Screen(TestClient):
    """Name the server's project unless a test names another."""

    def request(self, method, url, **kwargs):
        from urllib.parse import quote

        headers = dict(kwargs.pop("headers", None) or {})
        headers.setdefault("X-Project", quote(chat.project()))
        return super().request(method, url, headers=headers, **kwargs)


def client() -> TestClient:
    return Screen(main_app.app, base_url="http://127.0.0.1:8787")


@pytest.mark.parametrize("hooks", [[], [{"kind": "hook", "text": "Stop hook", "meta": {}}]])
def test_progress_record_preserves_lines_without_duplicating_the_final_answer(hooks):
    events = [{"kind": kind, "text": text, "meta": meta} for kind, text, meta in [
        ("progress", "Checking.\nSecond line.", {}),
        ("tool", "git status\ngit diff", {"tool": "commandExecution"}),
        ("progress", "Finished.", {}), ("done", "Finished.", {}),
        ("tool", "Final gate", {})]]
    events[3:3] = hooks
    assert work.steps(events) == [
        {"kind": "progress", "text": "Checking.\nSecond line."},
        {"kind": "tool", "text": "git status\ngit diff", "command": True},
        *[{"kind": row["kind"], "text": row["text"]} for row in hooks],
        {"kind": "tool", "text": "Final gate"}]
    assert len(work.steps(events[:-1])) == 2 + len(hooks)


def test_tool_results_keep_raw_output_out_of_the_automatic_translation_overlay():
    assert work.steps([{"kind": "tool", "text": "Raw command output", "meta": {"tool": "tool_result"}}]) == [
        {"kind": "tool", "text": "Raw command output", "command": True}]


@pytest.fixture(autouse=True)
def no_machine_settings(tmp_path):
    from main import runtime
    import threading

    with patch.object(chat.chat_attachments.app_paths, "RAW", tmp_path / "raw"), patch.object(chat_channels, "LOCAL", {"model": "claude:default"}), patch.object(chat, "LOGS", tmp_path), \
         patch.multiple(chat, _project=None, _config={}), \
         patch.object(chat, "_sessions", {}), patch.object(chat, "_busy", {}), patch.object(chat, "_used", {}), \
         patch.object(main_app, "SWITCH", tmp_path / "main.json"), \
         patch.object(work, "LOGS", tmp_path / "work"), \
         patch.object(work, "_sessions", {}), patch.object(work, "_busy", {}), \
         patch.object(work, "_runs", {}), patch.object(work, "_turns", {}), \
         patch.object(specs, "SPECS", tmp_path / "raw/specs"), \
         patch.object(runtime, "stopping", threading.Event()), \
         patch.object(errorlog, "FILE", tmp_path / "errors.jsonl"), \
         patch.object(chat_session, "claude_usage", return_value=[]):
        try:
            yield
        finally:
            with errorlog._lock:
                if errorlog._logger:
                    for handler in errorlog._logger.handlers:
                        handler.close()
                    errorlog._logger = None


def test_explanation_isolated():
    calls = []
    source = '설치 13건 통과. 자동 실행은 미확인. `docs/setup.md:8`'

    class Rewrite:
        def __init__(self, repo, **kwargs):
            calls.append((Path(repo), kwargs))

        def say(self, text, halt=None):
            assert json.loads(text) == {"source_answer": source}
            yield Event("done", "설정 검사 13개는 통과했습니다. 자동으로 실행되는지는 아직 모릅니다.")

        def close(self):
            calls.append("closed")

    with patch.object(chat_session, "ChatSession", Rewrite):
        assert list(chat_session.explain(source, "codex:test-model", "low"))[-1].kind == "done"
    repo, kwargs = calls[0]
    assert kwargs["isolated"] and kwargs["tools"] == ""
    assert kwargs["model"] == "codex:test-model" and kwargs["effort"] == "low"
    assert not repo.exists() and calls[-1] == "closed"
    assert "Task: faithfully explain" in kwargs["system"]
    assert "Task: answer from verifiable" not in kwargs["system"]
    assert all(c.preamble not in kwargs["system"] for c in chat_channels.CHANNELS)
    assert kwargs["system"].isascii() and chat_channels.ANSWER_PROMPT.isascii()
    assert all(c.preamble.isascii() for c in chat_channels.CHANNELS)


def test_stream_persists_both_and_keeps_original_on_rewrite_failure(tmp_path):
    class Original:
        def say(self, text, halt=None):
            # Codex may send a finished response with no character deltas.
            yield Event("done", "정확한 원문 13건", {"session_id": "answer-session", "error": False})

    def rewrite(source, model, effort, halt=None):
        assert source == "정확한 원문 13건"
        yield Event("delta", "쉬운 ")
        yield Event("done", "쉬운 설명 13건")

    with patch.object(chat, "LOGS", tmp_path), patch.object(chat, "session", return_value=Original()), \
         patch.object(chat, "hits_for", return_value=[]), patch.object(chat, "explain", rewrite):
        web = client()
        response = web.post("/api/say/wiki", json={"text": "검사 결과?"})
        events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
        assert [e["kind"] for e in events if e["kind"] != "step"] == ["done", "call", "simple_start",
                                                                      "simple_delta", "simple_done", "call"]
        # The host's answer turn and its explanation, each one call; the CLI reported no cost, so unknown.
        calls = [e for e in events if e["kind"] == "call"]
        assert [c["purpose"] for c in calls] == [["draft"], ["explain"]]
        assert all(c["cost_known"] is False and c["cost_usd"] is None for c in calls)
        assert [e["seq"] for e in events] == list(range(len(events))), "a run's events are numbered in order"
        saved = web.get("/api/log/wiki").json()[-1]
        assert saved["text"] == "정확한 원문 13건" and saved["simple_text"] == "쉬운 설명 13건"
        assert saved["session_id"] == "answer-session"
        assert not chat._busy
        with patch.object(chat, "explain", return_value=iter([Event("error", "설명 호출 실패")])):
            response = web.post("/api/say/wiki", json={"text": "다시?"})
            assert '"kind": "simple_error"' in response.text
            saved = web.get("/api/log/wiki").json()[-1]
            assert saved["text"] == "정확한 원문 13건" and not saved["simple_text"]
            assert "설명 호출 실패" in saved["simple_error"]
            assert not saved.get("error")
        assert not chat._busy


@pytest.mark.parametrize("kind", ["done", "error"])
def test_failed_original_never_rewritten(tmp_path, kind):
    class Failed:
        def say(self, text, halt=None):
            yield Event("delta", "미완성")
            yield Event(kind, "모델 오류", {"error": True, "model": "gpt-6.2-sol", "tokens": {"in": 7, "out": 2}})

    with patch.object(chat, "LOGS", tmp_path), patch.object(chat, "session", return_value=Failed()), \
         patch.object(chat, "hits_for", return_value=[]), patch.object(chat, "explain") as rewrite:
        response = client().post("/api/say/wiki", json={"text": "질문"})
        assert '"kind": "error"' in response.text
        rewrite.assert_not_called()
        saved = chat.recall("wiki")[-1]
        assert saved["text"] == "미완성" and saved["error"] == "모델 오류"
        events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
        call, = (event for event in events if event["kind"] == "call")
        assert call["outcome"] == "failed" and call["model_profile_id"] == "codex-gpt62-sol"
        assert call["token_usage"] == {"input": 7, "output": 2}


def test_jev_dossier_reaches_answering_session_after_user_is_saved(monkeypatch):
    """Active retrieval informs an ordinary answer, even with missing evidence."""

    monkeypatch.setenv("WIKI_JEV", "on")
    sent = []
    dossier = {"status": "partial", "trace_id": "t1", "question_en": "Find the decision", "direct": False,
               "restrictions": [], "requirements": [{"id": "r0", "text": "Find the decision"}], "missing": ["r0"],
               "evidence": [], "conflicts": [], "untrusted": [], "trace": []}

    def prepare(text, repo, state, cfg, run=None, audiences=None):
        assert chat.recall("wiki")[-1]["text"] == text and cfg.mode == "active"
        # The scope the screen chose reaches retrieval (reliability PR 3).
        assert audiences == ["jev"]
        return dossier

    class Original:
        def say(self, text, halt=None):
            sent.append(text)
            yield Event("done", "Answer", {"session_id": "jev-test"})

    with patch.object(chat, "prepare", prepare), patch.object(chat, "session", return_value=Original()), \
         patch.object(chat, "hits_for", return_value=[]), \
         patch.object(chat, "explain", return_value=iter([Event("done", "Simple answer")])):
        web = client()
        assert web.post("/api/say/wiki", json={"text": "Find the decision", "audiences": ["ops"]}).status_code == 422
        assert web.post("/api/say/wiki", json={"text": "Find the decision", "audiences": []}).status_code == 422
        response = web.post("/api/say/wiki", json={"text": "Find the decision", "audiences": ["jev"]})
        assert response.status_code == 200
        assert sent[0].startswith("Find the decision\n\n") and "## Judgment" in sent[0]
        assert '"question_en": "Find the decision"' in sent[0]
        assert '"kind": "delta"' not in response.text and '"text": "Answer"' in response.text
        rows = chat.recall("wiki", include_context=True)
        assert next(r for r in rows if r["role"] == "retrieval")["dossier"] == dossier
        assert [r["text"] for r in rows if r["role"] == "user"] == ["Find the decision"]
        answer = next(r for r in rows if r["role"] == "assistant")
        assert answer["verification"]["status"] == "unverified" and answer["text"] == "Answer"


@pytest.mark.parametrize("mode", ["shadow", "off"])
def test_jev_shadow_records_beside_the_turn_and_off_does_nothing(monkeypatch, tmp_path, mode):
    """Shadow: the dossier is recorded, and the answering session never sees it.
    Off: no decision at all. The mode comes from the settings file."""

    envfile = tmp_path / "jev.env"
    envfile.write_text(f"TYPESAFE_API_KEY=k\nWIKI_JEV_MODE={mode}\n", encoding="utf-8")
    monkeypatch.setenv("JEV_ENV", str(envfile))
    sent, asked = [], []
    dossier = {"status": "supported", "evidence": [{"path": "docs/a.md", "line": 7}], "trace": []}

    def prepare(text, repo, state, cfg, audiences=None):
        asked.append(cfg.mode)
        return dossier

    class Original:
        def say(self, text, halt=None):
            sent.append(text)
            yield Event("done", "Answer", {"session_id": "jev-shadow"})

    with patch.object(chat, "prepare", prepare), patch.object(chat, "session", return_value=Original()), \
         patch.object(chat, "hits_for", return_value=[]), \
         patch.object(chat, "explain", return_value=iter([Event("done", "Simple answer")])):
        assert client().post("/api/say/wiki", json={"text": "Find the decision"}).status_code == 200
        assert sent == ["Find the decision"], "the answering session saw a dossier"
        if mode == "off":
            time.sleep(0.2)
            assert asked == []
            return
        until(lambda: any(r["role"] == "retrieval" for r in chat.recall("wiki", include_context=True)))
        row = next(r for r in chat.recall("wiki", include_context=True) if r["role"] == "retrieval")
        assert asked == ["shadow"] and row["shadow"] is True and row["dossier"] == dossier


def test_jev_status_and_probe_endpoints_never_show_the_key(monkeypatch, tmp_path):
    envfile = tmp_path / "jev.env"
    envfile.write_text("TYPESAFE_API_KEY=endpoint-secret\n", encoding="utf-8")
    monkeypatch.setenv("JEV_ENV", str(envfile))
    web = client()
    status = web.get("/api/jev")
    assert status.json()["health"] == "configured" and status.json()["mode"] == "shadow"
    import decision

    probed = []
    monkeypatch.setattr(decision, "probe", lambda cfg: probed.append(cfg.key) or {"health": "reachable"})
    assert web.post("/api/jev/probe").json() == {"health": "reachable"}
    assert probed == ["endpoint-secret"], "the probe did not use the file's key"
    assert "endpoint-secret" not in status.text


# A Codex `app-server`: a resume it cannot do, a read session's thread, and
# two turns in one process, each reporting two model calls' usage.
APP_SERVER = '''import json, sys
read = lambda: json.loads(sys.stdin.readline())
say = lambda m: print(json.dumps(m), flush=True)
m = read(); say({"id": m["id"], "result": {}})
read()
m = read()
if m["method"] == "thread/resume":
    say({"id": m["id"], "error": {"code": -32600, "message": "no rollout found for thread id " + m["params"]["threadId"]}})
    m = read()
p = m["params"]
assert m["method"] == "thread/start", m
assert (p["sandbox"], p["approvalPolicy"]) == ("read-only", "never"), p
assert p["developerInstructions"].startswith("Find evidence.\\n"), p
assert "This session runs inside wiki-agent." in p["developerInstructions"], p
say({"id": m["id"], "result": {"thread": {"id": "th-1"}}})
while True:
    m = read(); assert m["params"]["effort"] == "low"; say({"id": m["id"], "result": {"turn": {}}})
    for last in ({"inputTokens": 100, "cachedInputTokens": 60, "outputTokens": 5, "reasoningOutputTokens": 2},
                 {"inputTokens": 120, "cachedInputTokens": 100, "outputTokens": 7, "reasoningOutputTokens": 0}):
        say({"method": "thread/tokenUsage/updated", "params": {"threadId": "th-1", "turnId": "t",
             "tokenUsage": {"last": last, "total": {**last, "inputTokens": 99999}}}})
    say({"method": "item/completed", "params": {"item": {"type": "agentMessage", "text": "최종 답변"}}})
    say({"method": "turn/completed", "params": {"turn": {"status": "completed"}}})
'''


def test_a_codex_focus_keeps_one_app_server_and_the_explanation_stays_isolated(tmp_path):
    commands = []
    real_popen = subprocess.Popen
    explaining = '''import json,sys
text = sys.stdin.read()
for event in [
    {"type":"thread.started","thread_id":"owned-session"},
    {"type":"item.completed","item":{"type":"agent_message","text":"쉬운 설명"}},
    {"type":"turn.completed","usage":{"input_tokens":12,"output_tokens":7}}
]: print(json.dumps(event), flush=True)
'''

    def spawn(command, **kwargs):
        commands.append(command)
        fixture = APP_SERVER if "app-server" in command else explaining
        return real_popen([sys.executable, "-X", "utf8", "-c", fixture], **kwargs)

    with patch.object(chat_session.subprocess, "Popen", spawn), \
         patch.object(chat_session, "cli_command", side_effect=lambda name: [name]):
        session = ChatSession(tmp_path, model="codex:test-model", system="Find evidence.", effort="low")
        try:
            for _ in range(2):
                events = list(session.say("질문"))
                assert events[-1].text == "최종 답변"
                # The sum of each call's `last`, never the thread's running total.
                assert events[-1].meta["tokens"] == {"in": 220, "out": 12, "cache_read": 160, "reasoning": 2}
                assert session.alive
            assert len(commands) == 1   # one process, two turns, with native skill overrides
            assert commands[0][:6] == ["codex", "app-server", "--disable", "default_mode_request_user_input",
                                       "--disable", "multi_agent"]
        finally:
            session.close()

        # A thread it cannot resume starts afresh, and says so once.
        lost = ChatSession(tmp_path, model="codex:test-model", system="Find evidence.", effort="low",
                           resume="exec-thread")
        try:
            kinds = [(e.kind, e.text) for e in lost.say("질문")]
            assert kinds[0][0] == "context" and "exec-thread" in kinds[0][1]
            assert lost.session_id == "th-1"
            assert [e.kind for e in lost.say("질문")][0] != "context"
        finally:
            lost.close()

        list(chat_session.explain("설치 성공, 자동 실행 미확인.", "codex:test-model", "low"))
        isolated = commands[-1]
        assert isolated[:2] == ["codex", "exec"]
        assert "--ignore-user-config" in isolated and "--ephemeral" in isolated
        assert isolated[isolated.index("--effort") + 1] == "low"
        assert isolated[isolated.index("--web-search") + 1] == "disabled"
        assert isolated[isolated.index("--service-tier") + 1] == "default"
        assert {"--no-subagents", "--no-read-memories", "multi_agent", "multi_agent_v2"} <= set(isolated)
        assert not any(arg.startswith(("model_reasoning_effort=", "web_search=", "service_tier=")) for arg in isolated)
        assert "resume" not in isolated and "shell_tool" in isolated
        assert "Task: answer from verifiable" not in " ".join(isolated)
        assert isolated[isolated.index("--model") + 1] == "test-model"


def test_provider_switch_and_config_validation(tmp_path):
    web = client()
    models = [{"id": "codex:test-model", "default_effort": "low",
               "efforts": [{"id": e} for e in ("", "low", "high", "max")]},
              {"id": "codex:gpt-5.6-sol", "default_effort": "high", "efforts": [{"id": "high"}]},
              {"id": "codex:another-model", "default_effort": "high",
               "efforts": [{"id": e} for e in ("", "low", "high")]}]
    with patch.object(chat_channels, "repo_for", return_value=tmp_path), \
         patch.object(chat_channels, "codex_models", return_value=models), \
         patch.object(chat, "_config", {}), patch.object(chat, "_sessions", {}):
        # A switch carries no model of its own: one sent with it is neither checked nor set.
        assert web.post("/api/config/wiki", json={"repo": "sample", "model": "codex"}).status_code == 200
        assert web.post("/api/config/wiki", json={"repo": "sample", "model": "codex"}).status_code == 400
        assert web.post("/api/config/wiki", json={"repo": "sample", "model": "codex:missing"}).status_code == 400
        from main import onboarding
        with patch.object(onboarding, "selected", return_value=["agy"]), \
             patch.object(chat_channels.antigravity_cli, "models", return_value=[{"id": "agy:gemini-fixture"}]):
            pick = {"repo": "sample", "model": "agy:gemini-fixture"}
            assert web.post("/api/config/wiki", json=pick).json()["model"] == pick["model"]
            assert web.post("/api/config/wiki", json={**pick, "effort": "high"}).status_code == 400
            assert web.post("/api/config/wiki", json={**pick, "model": "agy:missing"}).status_code == 400
        assert web.post("/api/config/wiki", json={"repo": "sample", "model": "codex:another-model", "effort": "max"}).status_code == 400
        response = web.post("/api/config/wiki", json={"repo": "sample", "model": "codex:test-model", "effort": "max"})
        assert response.status_code == 200 and not response.json()["kept"] and not response.json()["switched"]
        response = web.post("/api/config/wiki", json={"repo": "sample", "model": "codex:another-model"})
        assert response.json()["kept"] and response.json()["effort"] == "high"
        response = web.post("/api/config/wiki", json={"repo": "sample", "model": "codex:gpt-5.6-sol", "effort": "high"})
        assert response.status_code == 200 and not response.json()["kept"]
        # A Claude name typed by hand goes through; a shell-shaped one does not.
        assert web.post("/api/config/wiki", json={"repo": "sample", "model": "claude-opus-5-5"}).status_code == 200
        assert web.post("/api/config/wiki", json={"repo": "sample", "model": "opus; rm -rf"}).status_code == 400
        with patch.object(chat, "_busy", {chat.session_key("wiki"): object()}):
            assert web.post("/api/reset/wiki", json={"keep": "delete"}).status_code == 409


def test_focus_model_survives_restart_per_project(tmp_path):
    repos = {name: tmp_path / name for name in ("a", "b")}
    web = client()
    with patch.object(chat_channels, "repo_for", side_effect=repos.get):
        web.post("/api/config/next", json={"repo": "a"}).raise_for_status()
        web.post("/api/config/next", json={"repo": "a", "model": "opus", "effort": "high"}).raise_for_status()
        chat._config.clear()   # a restart
        assert (chat.config("next", "a")["model"], chat.config("next", "a")["effort"]) == ("opus", "high")
        assert chat.config("next", "b")["model"] == "claude:default", "another project keeps its own default"
        assert chat.config("retro", "a")["model"] == "claude:default", "another focus keeps its own default"
        # A saved Codex model no longer listed falls back instead of failing the focus.
        chat.chosen("a", "next", {"model": "codex:gone", "effort": "low"})
        chat._config.clear()
        with patch.object(chat_channels, "codex_models", return_value=[]):
            assert chat.config("next", "a")["model"] == "claude:default"


def test_focus_pick_is_the_persons_and_lands_whole(tmp_path):
    from fastapi import HTTPException

    models = [{"id": "codex:test", "default_effort": "low", "efforts": [{"id": "low"}]}]
    web = client()
    with patch.object(chat_channels, "repo_for", side_effect={"a": tmp_path / "a"}.get), \
         patch.object(chat_channels, "codex_models", return_value=models):
        web.post("/api/config/refactor", json={"repo": "a"}).raise_for_status()
        web.post("/api/config/refactor", json={"repo": "a", "model": "opus", "effort": "high"}).raise_for_status()
        # Another mode releases a survey's pin to the person's own pick; the survey model is never saved as one.
        chat.refactor_mode("a", "preserve", 0, {"model": "sonnet", "effort": "low"})
        chat._config.clear()
        assert chat.config("refactor", "a")["model"] == "sonnet"
        web.post("/api/config/refactor", json={"repo": "a", "refactor_mode": "simplify"}).raise_for_status()
        assert chat.config("refactor", "a")["model"] == chat.chosen("a")["refactor"]["model"] == "opus"
        # A Codex list that cannot be read keeps nothing, so the pick is read again once it can.
        chat.chosen("a", "next", {"model": "codex:test", "effort": "low"})
        with patch.object(chat_channels, "codex_models", side_effect=RuntimeError("down")), \
             pytest.raises(HTTPException):
            chat.config("next", "a")
        assert chat.config("next", "a")["model"] == "codex:test"
        # A pick that cannot be saved changes nothing, so a retry still sees the provider change.
        with patch.object(chat, "chosen", side_effect=OSError("disk")), pytest.raises(OSError):
            web.post("/api/config/next", json={"repo": "a", "model": "opus", "effort": "high"})
        assert chat.config("next", "a")["model"] == "codex:test"
        # A setting written while a first read waited on the Codex list is not overwritten by that read.
        chat._config.clear()

        def racing():
            chat._config[("a", "next")] = {"repo": "a", "model": "haiku", "effort": "low"}
            return models
        with patch.object(chat_channels, "codex_models", side_effect=racing):
            assert chat.config("next", "a")["model"] == "haiku"


def test_a_survey_pin_lets_go_to_a_checked_pick_and_only_once_written(tmp_path):
    models = [{"id": "codex:test", "default_effort": "low", "efforts": [{"id": "low"}]}]
    sonnet = {"repo": "a", "model": "sonnet", "effort": "low"}
    web = client()

    def pinned(pick):
        chat._config.clear()
        chat.chosen("a", "refactor", pick)
        chat.refactor_mode("a", "preserve", 0, {"model": "sonnet", "effort": "low"})
    with patch.object(chat_channels, "repo_for", side_effect={"a": tmp_path / "a", "b": tmp_path / "b"}.get):
        web.post("/api/config/refactor", json={"repo": "a"}).raise_for_status()
        # The pin overrides an unused Codex pick, so an unreadable Codex list does not hold up the read.
        pinned({"model": "codex:test", "effort": "low"})
        with patch.object(chat_channels, "codex_models", side_effect=RuntimeError("down")):
            assert chat.config("refactor", "a")["model"] == "sonnet"
        # Released by a mode-only request (no model), a saved Codex model the list no longer has falls back,
        # as a cold read does.
        with patch.object(chat_channels, "codex_models", return_value=[{**models[0], "id": "codex:other"}]):
            web.post("/api/config/refactor", json={"repo": "a", "refactor_mode": "simplify"}).raise_for_status()
        assert chat.config("refactor", "a")["model"] != "codex:test"
        # The same mode-only request again, after the first released the pin, still saves nothing.
        pinned({"model": "opus", "effort": "high"})
        for _ in range(2):
            web.post("/api/config/refactor", json={"repo": "a", "refactor_mode": "simplify"}).raise_for_status()
        assert chat.config("refactor", "a")["model"] == chat.chosen("a")["refactor"]["model"] == "opus"
        # A model the person chose with the new mode is theirs, even the survey's own: applied and saved.
        pinned({"model": "opus", "effort": "high"})
        web.post("/api/config/refactor", json={**sonnet, "refactor_mode": "simplify"}).raise_for_status()
        assert chat.config("refactor", "a")["model"] == chat.chosen("a")["refactor"]["model"] == "sonnet"
        # A failed mode write publishes nothing and takes back the pick written with it.
        pinned({"model": "opus", "effort": "high"})
        with patch.object(chat, "refactor_mode", side_effect=[chat.refactor_mode("a"), OSError("disk")]), \
             pytest.raises(OSError):
            web.post("/api/config/refactor", json={**sonnet, "model": "haiku", "refactor_mode": "simplify"})
        assert chat.config("refactor", "a").get("refactor_pinned") and chat.chosen("a")["refactor"]["model"] == "opus"
        # A switch that carries a new mode releases the destination's pin to the destination's own pick, and
        # one that fails on it leaves the default project where it was.
        web.post("/api/config/refactor", json={"repo": "b"}).raise_for_status()
        pinned({"model": "codex:test", "effort": "low"})
        with patch.object(chat_channels, "codex_models", side_effect=RuntimeError("down")):
            assert web.post("/api/config/refactor", json={"repo": "a", "refactor_mode": "rework"}).status_code == 503
        assert chat.project() == "b" and chat.config("refactor", "a").get("refactor_pinned")
        # A project file that cannot be written takes back the destination's mode with it.
        (chat.LOGS / "project.tmp").mkdir()
        with patch.object(chat_channels, "codex_models", return_value=models), pytest.raises(OSError):
            web.post("/api/config/refactor", json={"repo": "a", "refactor_mode": "rework"})
        assert chat.refactor_mode("a")["survey"] and chat.project() == "b"
        (chat.LOGS / "project.tmp").rmdir()
        with patch.object(chat_channels, "codex_models", return_value=models):
            web.post("/api/config/refactor", json={"repo": "a", "refactor_mode": "rework"}).raise_for_status()
            assert (chat.project(), chat.config("refactor", "a")["model"]) == ("a", "codex:test")

        # The Codex list is read outside the lock that also admits work turns.
        def listed():
            free = []

            def take():
                free.append(chat._lock.acquire(timeout=0))
                if free[-1]:
                    chat._lock.release()
            t = threading.Thread(target=take)
            t.start()
            t.join()
            assert free == [True]
            return models
        with patch.object(chat_channels, "codex_models", side_effect=listed):
            web.post("/api/config/next", json={"repo": "a", "model": "codex:test", "effort": "low"}).raise_for_status()
            # A cold switch resolves the destination's saved Codex pick with the lock free too.
            web.post("/api/config/next", json={"repo": "b"}).raise_for_status()
            chat._config.clear()
            web.post("/api/config/next", json={"repo": "a"}).raise_for_status()
        # A pick another window saved while a release looked up the old one is looked up again.
        pinned({"model": "opus", "effort": "high"})
        real = chat.picked

        def superseded(name, cid, pick=None):
            if not superseded.done:
                superseded.done = True
                chat.chosen(name, cid, {"model": "haiku", "effort": "low"})
                return {"model": "opus", "effort": "high"}
            return real(name, cid, pick)
        superseded.done = False
        with patch.object(chat, "picked", side_effect=superseded):
            web.post("/api/config/refactor", json={"repo": "a", "refactor_mode": "simplify"}).raise_for_status()
        assert chat.config("refactor", "a")["model"] == "haiku"
        # A pick a failing request wrote and then took back never reaches the release that saw it meanwhile.
        pinned({"model": "opus", "effort": "high"})

        def undone(name, cid, pick=None):
            chat.chosen(name, cid, {"model": "haiku", "effort": "low"})
            try:
                return real(name, cid, pick)
            finally:
                chat.chosen(name, cid, {"model": "opus", "effort": "high"})
        with patch.object(chat, "picked", side_effect=undone):
            web.post("/api/config/refactor", json={"repo": "a", "refactor_mode": "simplify"}).raise_for_status()
        assert chat.config("refactor", "a")["model"] == "opus"


def test_project_shared_sessions_and_records_isolated(tmp_path):
    repos = {name: tmp_path / name for name in ("a", "b")}
    for repo in repos.values():
        (repo / ".git").mkdir(parents=True)
    web = client()
    with patch.object(chat_channels, "repo_for", side_effect=repos.get):
        web.post("/api/config/next", json={"repo": "a"}).raise_for_status()
        assert {c["repo"] for c in web.get("/api/channels").json()} == {"a"}
        a = chat.session("retro")
        a.session_id = "a-context"
        chat.remember("retro", "assistant", "a 회고", session_id="a-context", provider="claude")
        web.post("/api/config/next", json={"repo": "b"}).raise_for_status()
        assert web.get("/api/log/retro").json() == []
        assert chat.session("retro") is not a
        chat.remember("retro", "assistant", "b 회고")
        web.post("/api/config/wiki", json={"repo": "a"}).raise_for_status()
        assert {c["repo"] for c in web.get("/api/channels").json()} == {"a"}
        assert chat.session("retro") is a and a.session_id == "a-context"
        assert [r["text"] for r in web.get("/api/log/retro").json()] == ["a 회고"]
        # Another focus answering in `a` does not hold this window in it.
        with patch.object(chat, "_busy", {chat.session_key("next"): object()}):
            web.post("/api/config/wiki", json={"repo": "b"}).raise_for_status()
        web.post("/api/config/wiki", json={"repo": "a"}).raise_for_status()
        assert chat.project() == "a"
        chat._project = None
        assert chat.project() == "a", "서버 재시작 때 프로젝트 선택을 복원해야 한다"
        chat._sessions.clear()
        assert chat.session("retro").session_id == "a-context"
        web.post("/api/reset/retro", json={"keep": "delete"}).raise_for_status()
        assert chat.session("retro") is not a
        assert chat.session("retro").session_id is None
        # Cleared is gone from the screen, and deleted is gone from the record;
        # another project's rows stay.
        assert web.get("/api/log/retro").json() == []
        assert "a 회고" not in (tmp_path / "retro.jsonl").read_text(encoding="utf-8")
        assert "b 회고" in (tmp_path / "retro.jsonl").read_text(encoding="utf-8")


def test_a_cleared_conversation_kept_as_memory_leaves_the_pair(tmp_path):
    repo = tmp_path / "a"
    (repo / ".git").mkdir(parents=True)
    said = []

    def oneshot(prompt, payload, model, effort):
        said.append((prompt, payload))
        yield Event("done", json.dumps({
            "title": "Chose the rail button", "summary": "Asked where to make a worktree.",
            "decisions": [{"what": "a rail button", "why": "keeps the spec path"}],
            "facts": [], "preferences": [], "open": ["measure it"], "references": [], "keywords": ["작업트리"]}))

    web = client()
    with patch.object(chat_channels, "repo_for", return_value=repo), \
         patch("main.memory.oneshot", oneshot):
        web.post("/api/config/next", json={"repo": "a"}).raise_for_status()
        chat.remember("next", "user", "작업트리 어디서 만들지?")
        chat.remember("next", "assistant", "레일 버튼으로.")
        kept = web.post("/api/reset/next", json={"keep": "memory"}).json()
        assert web.get("/api/log/next").json() == []
        # Nothing said since: nothing to keep, nothing written.
        assert web.post("/api/reset/next", json={"keep": "memory"}).json() == {"ok": True}

    raw, page = repo / kept["raw"], repo / kept["memory"]
    assert raw.name.endswith("-next.raw.md") and page.name == raw.name.replace(".raw.md", ".md")
    assert "작업트리 어디서 만들지?" in raw.read_text(encoding="utf-8")
    text = page.read_text(encoding="utf-8")
    assert "# Chose the rail button" in text and "- a rail button — keeps the spec path" in text
    assert "## Open" in text and "## Facts" not in text
    assert said[0][0] == "chat-memory.md" and [t["role"] for t in said[0][1]["transcript"]] == ["user", "assistant"]


def test_a_delete_takes_the_rows_by_place_and_an_append_waits_for_it(tmp_path):
    from main import memory

    repo = tmp_path / "a"
    (repo / ".git").mkdir(parents=True)
    def oneshot(*_args):
        yield Event("done", json.dumps({"title": "t", "summary": "s"}))

    web = client()
    with patch.object(chat_channels, "repo_for", return_value=repo), patch.object(chat.time, "time", return_value=1.0), \
         patch("main.memory.oneshot", oneshot):
        web.post("/api/config/next", json={"repo": "a"}).raise_for_status()
        # Identical rows, one in an earlier conversation and one in this.
        chat.remember("next", "result", "PR 올림")
        web.post("/api/reset/next", json={"keep": "memory"}).raise_for_status()
        chat.remember("next", "result", "PR 올림")
        web.post("/api/reset/next", json={"keep": "delete"}).raise_for_status()
    rows = [json.loads(line) for line in (tmp_path / "next.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [r["role"] for r in rows] == ["result", "context", "context"]

    # A spec's result is written from a loop's thread holding nothing else;
    # it waits for a clear instead of landing between its read and write.
    with memory._writing:
        late = threading.Thread(target=chat.remember, args=("next", "result", "늦은 결과"), kwargs={"repo": repo})
        late.start()
        late.join(0.2)
        assert late.is_alive()
    late.join()
    assert "늦은 결과" in (tmp_path / "next.jsonl").read_text(encoding="utf-8")


def test_two_clears_in_one_second_keep_two_pairs_and_an_unwritable_folder_is_a_fault(tmp_path):
    from main import memory

    repo = tmp_path / "a"
    (repo / ".git").mkdir(parents=True)

    def oneshot(prompt, payload, model, effort):
        text = payload["transcript"][0]["text"]
        yield Event("done", json.dumps({"title": text, "summary": text}))

    web = client()
    with patch.object(chat_channels, "repo_for", return_value=repo), patch("main.memory.oneshot", oneshot), \
         patch.object(memory.time, "strftime", return_value="2026-09-26-120000"):
        web.post("/api/config/next", json={"repo": "a"}).raise_for_status()
        kept = []
        for said in ("첫째", "둘째"):
            chat.remember("next", "user", said)
            kept.append(web.post("/api/reset/next", json={"keep": "memory"}).json())
        assert kept[0]["raw"] != kept[1]["raw"] and kept[0]["memory"] != kept[1]["memory"]
        assert ["첫째" in (repo / k["raw"]).read_text(encoding="utf-8") for k in kept] == [True, False]
        assert "# 둘째" in (repo / kept[1]["memory"]).read_text(encoding="utf-8")

        # A folder that cannot be made: said, not a 500; the rows stay on record.
        (repo / ".wiki/memory").rename(repo / ".wiki/moved")
        (repo / ".wiki/memory").write_text("", encoding="utf-8")
        chat.remember("next", "user", "셋째")
        failed = web.post("/api/reset/next", json={"keep": "memory"})
    assert failed.status_code == 200 and "raw/" in failed.json()["fault"]
    assert "셋째" in (tmp_path / "next.jsonl").read_text(encoding="utf-8")


def test_an_effort_the_review_or_survey_model_does_not_take_is_refused(tmp_path):
    from main import loop

    codex = [{"id": "codex:gpt", "is_default": True, "efforts": [{"id": ""}, {"id": "high"}]}]
    web = client()
    with patch.object(chat_channels, "repo_for", return_value=tmp_path), \
         patch.object(chat_channels, "codex_models", return_value=codex), \
         patch.object(loop, "_file", return_value=tmp_path / "loop.json"):
        body = {"rounds": 3, "concurrent": 1, "review_model": "", "review_effort": "banana"}
        assert web.post("/api/loop/settings", json=body).status_code == 400
        assert web.post("/api/loop/settings", json={**body, "review_effort": "max"}).status_code == 400
        assert web.post("/api/loop/settings", json={**body, "review_effort": "high"}).json()["review_effort"] == "high"
        survey = {"survey": False, "survey_tokens": 100000, "survey_minutes": 10, "survey_model": "opus"}
        assert web.post("/api/connect/settings", json={**survey, "survey_effort": "banana"}).status_code == 400
        assert web.post("/api/connect/settings", json={**survey, "survey_effort": "max"}).json()["survey_effort"] == "max"


def test_gemini_only_review_settings_save_with_inherited_effort(tmp_path):
    from main import loop, onboarding

    model = "agy:fixture"
    web = client()
    with patch.object(onboarding, "selected", return_value=["agy"]), \
         patch.object(chat_channels, "agy_models", return_value=[{"id": model}]), \
         patch.object(loop, "_file", return_value=tmp_path / "loop.json"):
        old = web.get("/api/loop/settings").json()
        assert old["review_model"] == "" and old["review_effort"] == "high"
        new = web.post("/api/loop/settings", json={**old, "rounds": 5})
        assert new.status_code == 200 and new.json()["review_effort"] == ""
        assert web.get("/api/loop/settings").json()["rounds"] == 5
        assert web.post("/api/loop/settings", json={**old, "review_model": model}).status_code == 400


def test_a_memory_the_model_got_wrong_keeps_the_transcript(tmp_path):
    repo = tmp_path / "a"
    (repo / ".git").mkdir(parents=True)

    def oneshot(*_args):
        yield Event("done", "not json")

    web = client()
    with patch.object(chat_channels, "repo_for", return_value=repo), \
         patch("main.memory.oneshot", oneshot):
        web.post("/api/config/next", json={"repo": "a"}).raise_for_status()
        chat.remember("next", "user", "질문")
        failed = web.post("/api/reset/next", json={"keep": "memory"})
        assert web.get("/api/log/next").json() == []
    assert failed.status_code == 200 and ".raw.md" in failed.json()["fault"]
    assert [p.name.endswith(".raw.md") for p in (repo / ".wiki/memory").iterdir()] == [True]


def test_a_focus_is_told_how_to_search_its_own_repository(tmp_path):
    repos = {name: tmp_path / name for name in ("a", "b c")}
    for repo in repos.values():
        (repo / ".git").mkdir(parents=True)
    web = client()
    with patch.object(chat_channels, "repo_for", side_effect=repos.get):
        web.post("/api/config/next", json={"repo": "a"}).raise_for_status()
        system = chat.session("retro").system
        assert system.startswith(chat_channels.ANSWER_PROMPT.strip())
        assert "the search command first" in system
        search = (chat_channels.WIKI / "tool/search").as_posix()
        assert f"'{search}' --project '{repos['a'].resolve().as_posix()}' '<query>'" in system, system
        web.post("/api/config/next", json={"repo": "b c"}).raise_for_status()
        spaced = chat.session("retro").system
        assert f"--project '{repos['b c'].resolve().as_posix()}'" in spaced


def test_the_search_command_runs_as_printed_in_both_shells(tmp_path):
    """Each line of the note, pasted into its shell, reaches Python with the
    path intact: a space, `&`, `$` and a quote in the repository's path. A
    quoted Python needs `&` in PowerShell (review round 1); a bare or double-
    quoted `&` or `$` was read by the shell (round 2). The query goes in as
    the note says to write it: `$QUOKKAHOME` and a quote stay text (round 3);
    expanded, the variable is empty and nothing is found."""

    import os
    import shutil

    repo = tmp_path / "R&D $Ops it's"
    (repo / "docs").mkdir(parents=True)
    (repo / "docs" / "deploy.md").write_text("# Deploy\n\n## Order\n\nset $QUOKKAHOME first.\n",
                                             encoding="utf-8")
    query = {"In Bash": "it'\\''s $QUOKKAHOME", "In PowerShell": "it''s $QUOKKAHOME"}
    note = chat.search_note(repo)
    lines = {line.split(":", 1)[0]: line.split(": ", 1)[1].replace("[--k 8]", "--k 1")
             for line in note.splitlines() if line.startswith("In ")}
    # Claude's Bash on Windows is Git Bash; a bare `bash` there may be WSL's.
    bash = shutil.which("bash")
    if sys.platform == "win32" and shutil.which("git"):
        found = Path(shutil.which("git")).resolve().parents[1] / "bin" / "bash.exe"
        bash = str(found) if found.exists() else None
    shells = {"In Bash": [bash, "-c"], "In PowerShell": [shutil.which("pwsh"), "-NoProfile", "-Command"]}
    ran = 0
    for label, shell in shells.items():
        if not shell[0]:
            continue
        done = subprocess.run([*shell, lines[label].replace("<query>", query[label])],
                              capture_output=True, text=True, encoding="utf-8", errors="replace",
                              env=dict(os.environ, WIKI_SEARCH="off"), timeout=120)
        assert "## docs/deploy.md:3" in done.stdout, (label, lines[label], done.stdout, done.stderr)
        ran += 1
    if not ran:
        pytest.skip("neither bash nor pwsh on this machine")


def test_legacy_records_remain_visible(tmp_path):
    (tmp_path / "retro.jsonl").write_text(
        json.dumps({"role": "assistant", "text": "소속 모름"}) + "\n", encoding="utf-8")
    web = client()
    assert web.get("/api/log/retro").json() == []
    assert web.get("/api/log/retro?legacy=true").json()[0]["text"] == "소속 모름"
    import chat_post
    (tmp_path / ".git").mkdir()
    with patch.object(chat_post, "LOGS", tmp_path), patch.object(chat_channels, "repo_for", return_value=tmp_path):
        chat_post.post("retro", "프로젝트 회고", project=tmp_path)
        assert web.get("/api/log/retro").json()[0]["text"] == "프로젝트 회고"


def test_model_discovery_and_failure_reporting():
    real_popen = subprocess.Popen
    fixture = '''import json,sys
for line in sys.stdin:
    req = json.loads(line)
    if req.get("method") == "initialize":
        print(json.dumps({"id":req["id"],"result":{}}), flush=True)
    elif req.get("method") == "model/list":
        cursor = req["params"].get("cursor")
        model = {"model":"second" if cursor else "first", "displayName":"Example model",
                 "serviceTiers": [] if cursor else [{"id":"priority", "name":"Fast", "description":"Priority"}],
                 "defaultReasoningEffort":"medium",
                 "supportedReasoningEfforts":[{"reasoningEffort":"medium"},{"reasoningEffort":"ultra"}]}
        print(json.dumps({"method":"notice"}), flush=True)
        print(json.dumps({"id":req["id"],"result":{"data":[model],"nextCursor":None if cursor else "page2"}}), flush=True)
'''

    def spawn(command, **kwargs):
        assert command == ["codex", "app-server"]
        return real_popen([sys.executable, "-X", "utf8", "-c", fixture], **kwargs)

    chat_channels.codex_models.cache_clear()
    try:
        with patch.object(chat_local.subprocess, "Popen", spawn), \
             patch.object(chat_local, "cli_command", side_effect=lambda name: [name]):
            models = chat_channels.codex_models()
            assert [m["id"] for m in models] == ["codex:first", "codex:second"]
            assert models[0]["efforts"][-1]["id"] == "ultra"
            assert models[0]["supports_fast"] and not models[1]["supports_fast"]
    finally:
        chat_channels.codex_models.cache_clear()

    # The options never wait on Codex: the first read says pending, the background fetch's failure comes next.
    gate, fetches = threading.Event(), []

    def offline():
        fetches.append(1)
        gate.wait(10)
        raise RuntimeError("offline")

    chat_channels.codex_models.cache_clear()
    try:
        with patch.object(chat_channels, "codex_models", side_effect=offline):
            web = client()
            first = web.get("/api/options").json()
            assert first["models"] == chat_channels.MODELS and first["codex_pending"] and not first["codex_error"]
            gate.set()
            for _ in range(100):
                if not (now := web.get("/api/options").json())["codex_pending"]:
                    break
                time.sleep(0.05)
            assert "offline" in now["codex_error"] and fetches == [1], "실패는 바로 다시 받지 않는다"
    finally:
        chat_channels.codex_models.cache_clear()


# -- translation -------------------------------------------------------------


def test_translate_api_guards_its_own_budget():
    """One cache and one bill, shared with the hooks.

    A screen that posts a whole document burns what the hooks were going to
    spend, and nothing downstream of here would notice.
    """

    web = client()
    assert web.post(
        "/api/translate", json={"texts": ["x"], "direction": "ko->ko"}
    ).status_code == 400
    assert web.post(
        "/api/translate", json={"texts": ["x"] * (main_app.TRANSLATE_MAX + 1)}
    ).status_code == 413
    assert web.post(
        "/api/translate", json={"texts": ["x" * (main_app.TRANSLATE_CHARS + 1)]}
    ).status_code == 413


# -- the door ----------------------------------------------------------------


def test_only_this_screen_gets_in():
    """This server approves writes. Another site's page reaches 127.0.0.1 too.

    A cross-site `fetch` carries its own `Origin`, and a rebinding attack
    carries its own domain in `Host`. Both are refused before any route runs.
    """

    web = client()
    assert web.get("/api/switch").status_code == 200
    assert web.post("/api/switch", json={"translate": True},
                    headers={"Origin": "http://127.0.0.1:8787"}).status_code == 200
    assert web.post("/api/switch", json={"translate": False},
                    headers={"Origin": "https://example.com"}).status_code == 403
    rebound = TestClient(main_app.app, base_url="http://example.com:8787")
    assert rebound.get("/api/switch").status_code == 403
    assert web.get("/api/switch").json()["translate"] is True


def test_translation_off_sends_nothing():
    """Off is no request at all, and it is checked where the request would leave."""

    web = client()
    web.post("/api/switch", json={"translate": False}).raise_for_status()
    with patch.object(main_app.translate, "translate", side_effect=AssertionError("요청이 나갔다")):
        answer = web.post("/api/translate", json={"texts": ["Hello"]}).json()
    assert answer == {"texts": ["Hello"], "off": True}
    assert web.get("/api/switch").json()["translate"] is False


def test_maintenance_inherits_the_main_overlay_without_sharing_loop_settings(tmp_path, monkeypatch):
    from common.paths import onboarding_file

    clone = tmp_path / "maintenance"
    clone.mkdir()
    (clone / "maintenance.json").write_text(json.dumps({"main": ".."}), encoding="utf-8")
    monkeypatch.delenv("WIKI_DATA_HOME", raising=False)
    main = tmp_path / "raw/chat/main.json"
    main.parent.mkdir(parents=True)
    main.write_text('{"translation_mode":"partial","rounds":7}', encoding="utf-8")
    local = clone / "raw/chat/main.json"
    local.parent.mkdir(parents=True)
    local.write_text('{"translation_mode":"full","rounds":2}', encoding="utf-8")
    monkeypatch.setattr(main_app, "SWITCH", onboarding_file(clone, packaged=False).parent / "raw/chat/main.json")
    web = client()
    assert web.get("/api/switch").json()["mode"] == "partial"
    web.post("/api/switch", json={"mode": "off"}).raise_for_status()
    monkeypatch.setattr(main_app, "SWITCH", main)
    assert web.get("/api/switch").json()["mode"] == "off"
    assert [json.loads(p.read_text(encoding="utf-8"))["rounds"] for p in (main, local)] == [7, 2]


@pytest.mark.parametrize("mode", ["off", "full", "partial"])
def test_translation_modes_persist_and_preserve_loop_settings(mode):
    from main import loop as main_loop

    main_loop.store(rounds=7, auto_merge=True)
    web = client()
    result = web.post("/api/switch", json={"mode": mode})
    result.raise_for_status()
    assert web.get("/api/switch").json()["mode"] == mode
    assert result.json()["translate"] == (mode != "off")
    assert main_loop.settings()["rounds"] == 7
    assert main_loop.settings()["auto_merge"] is False
    assert web.post("/api/switch", json={"mode": "unknown"}).status_code == 422


# -- the work pane -----------------------------------------------------------


_TEMPLATE: list[Path] = []


def fixture_run(args, **options):
    """Real Git reads in the disposable PR fixtures need no per-command Windows console host."""
    if sys.platform == "win32" and options.get("creationflags") == subprocess.CREATE_NO_WINDOW:
        match args:
            case (["git", "--no-optional-locks", *command]
                  | ["git", "-c", "core.quotepath=off", *command] | ["git", *command]):
                reads = {"rev-parse", "merge-base", "ls-tree", "ls-files", "status", "diff",
                         "show", "show-ref", "log", "merge-tree"}
                branch = command[:2] in (["branch", "--show-current"], ["branch", "--list"])
                if branch or (command and command[0] in reads):
                    options["creationflags"] = subprocess.DETACHED_PROCESS
    return subprocess.run(args, **options)


def copy_project(template, tmp_path, name):
    origin, repo = tmp_path / "origin.git", tmp_path / name
    shutil.copytree(template / "origin.git", origin)
    shutil.copytree(template / name, repo)
    config = repo / ".git/config"
    text = config.read_text(encoding="utf-8").replace((template / "origin.git").as_posix(), origin.as_posix())
    assert origin.as_posix() in text, "a push must never reach the template's origin"
    config.write_text(text, encoding="utf-8")
    return repo, origin


def _repo(tmp_path: Path) -> Path:
    """`tmp_path/proj`: a repository with one commit on `main`. Built once
    per process and copied, since the build is six git processes."""

    if not _TEMPLATE:
        top = Path(tempfile.mkdtemp(prefix="repo-template-"))
        atexit.register(shutil.rmtree, top, True)
        built = top / "proj"
        built.mkdir()
        for args in (["init", "-q", "-b", "main"], ["config", "user.email", "t@t"], ["config", "user.name", "t"]):
            subprocess.run(["git", "-C", str(built), *args], check=True)
        (built / "a.txt").write_text("a\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(built), "add", "."], check=True)
        subprocess.run(["git", "-C", str(built), "commit", "-qm", "a"], check=True)
        _TEMPLATE.append(built)
    repo = tmp_path / "proj"
    shutil.copytree(_TEMPLATE[0], repo)
    return repo


def _made(task: str = "t1") -> str:
    """A worktree of the selected project, as a spec's `[시작]` makes one —
    the screen has no way of its own to make one any more."""

    from workspace import create

    return str(create(chat.current_repo(), task, linked=True))


class Agent:
    """A write session that asks once and finishes."""

    made: list = []

    def __init__(self, path, model="", effort="", write=False, system="", bypass=False, read_roots=()):
        assert write
        self.id, self.session_id, self.alive, self.parent_id = uuid.uuid4().hex, None, True, None
        self.bypass, self.read_roots = bypass, read_roots
        self.model, self.is_codex = model, model.startswith("codex:")
        self.pending, self.rules = {"r1"}, []
        Agent.made.append(self)

    def say(self, text, halt=None):
        yield Event("approval", "Write · b.txt", {"id": "r1", "tool": "Write", "input": {}}, self.id)
        yield Event("done", "했다", {"session_id": "cli-1", "error": False}, self.id)

    def answer(self, rid, allow, scope="once", answers=None):
        if rid not in self.pending:
            return False
        self.pending.discard(rid)
        if scope == "session":
            self.rules.append({"kind": "file", "tool": "Write"})
        return True

    def clear_rules(self):
        self.rules = []

    def reconfigure(self, model, effort):
        pass

    def close(self):
        self.alive = False


class Slow(Agent):
    """Asks, then waits until let go or stopped: a turn that outlives its response."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.go, self.stopped = threading.Event(), False

    def say(self, text, halt=None):
        self.alive = True
        yield Event("tool", "Read · a.txt", {}, self.id)
        yield Event("approval", "Write · b.txt", {"id": "r1", "tool": "Write", "input": {}}, self.id)
        self.go.wait(10)
        self.go.clear()
        if self.stopped:
            self.stopped = False
            yield Event("error", "프로세스가 닫혔다.", {}, self.id)
            return
        yield Event("done", "했다", {"session_id": "cli-1", "error": False}, self.id)

    def stop(self, halt):
        self.stopped, self.alive = True, False
        self.go.set()


class Answering:
    """A focus's session that answers once `go` is set (at once without one)."""

    def __init__(self, go: threading.Event | None = None):
        self.go = go

    def say(self, text, halt=None):
        if self.go is not None:
            self.go.wait(10)
        yield Event("done", "답", {"session_id": "answering"})


def settled(path: str):
    """The path's run once its turn has ended."""

    run = work._runs[path]
    with run.wake:
        assert run.wake.wait_for(lambda: run.done, 90)
    return run


def parse(stream: str) -> list[dict]:
    return [json.loads(line[6:]) for line in stream.splitlines() if line.startswith("data: ")]


def test_work_opens_only_its_own_worktrees(tmp_path):
    """A path from the screen is opened only when `workspace` listed it."""

    repo = _repo(tmp_path)
    web = client()
    with patch.object(chat_channels, "repo_for", side_effect=lambda name: repo if name == "proj" else None), \
         patch.object(chat, "_project", "proj"):
        path = _made()
        assert [r["name"] for r in web.get("/api/worktrees").json()["rows"]] == ["main", "t1"]
        for other in (str(tmp_path / "elsewhere"),):
            assert web.post("/api/work/say", json={"model": "claude:default", "path": other, "text": "x"}).status_code == 404
            assert web.get("/api/work/log", params={"path": other}).status_code == 404
            assert web.get("/api/file", params={"repo": other, "path": "a.txt"}).status_code == 404
        assert web.get("/api/file", params={"repo": path, "path": "a.txt"}).json()["lines"] == ["a"]
        assert web.get("/api/file", params={"repo": path, "path": "../proj/a.txt"}).status_code == 404
        assert "지웠다" in web.post("/api/worktrees/remove", json={"path": path}).json()["text"]
        assert web.get("/api/worktrees").json()["rows"][0]["primary"]


def test_a_cite_finds_its_file_the_ways_answers_write_it(tmp_path):
    """From the root, as a hub page, or by a tail one file ends with. A tail
    several files end with is refused with their names, not guessed."""

    repo, hub = _repo(tmp_path), tmp_path / "hub"
    for rel in ("docs/plans/7-verify.md", "a/x.md", "b/x.md"):
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(rel + "\n", encoding="utf-8")
    (hub / "craft").mkdir(parents=True)
    (hub / "craft/rule.md").write_text("rule\n", encoding="utf-8")
    web = client()
    with patch.object(chat_channels, "repo_for", side_effect=lambda name: repo if name == "proj" else None), \
         patch.object(chat_channels, "WIKI", hub):
        def got(path):
            return web.get("/api/file", params={"repo": "proj", "path": path})

        assert got("a.txt").json()["lines"] == ["a"]
        assert got("craft/rule.md").json()["lines"] == ["rule"]
        found = got("7-verify.md").json()   # not yet committed: a file the agent just wrote
        assert (found["path"], found["lines"]) == ("docs/plans/7-verify.md", ["docs/plans/7-verify.md"])
        assert got("plans/7-verify.md").json()["path"] == "docs/plans/7-verify.md"
        many = got("x.md")
        assert many.status_code == 404 and "a/x.md" in many.json()["detail"] and "b/x.md" in many.json()["detail"]
        assert got("verify.md").status_code == 404   # a tail is whole names, not letters
        # Touched most recently wins: commit by commit, then what is not committed yet.
        for rel in ("a/x.md", "b/x.md"):
            subprocess.run(["git", "-C", str(repo), "add", rel], check=True)
            subprocess.run(["git", "-C", str(repo), "commit", "-qm", rel], check=True)
        assert got("x.md").json()["path"] == "b/x.md"
        (repo / "a/x.md").write_text("changed\n", encoding="utf-8")
        assert got("x.md").json()["path"] == "a/x.md"
        (tmp_path / "secret.txt").write_text("s\n", encoding="utf-8")
        assert got("../secret.txt").status_code == 404   # above both the checkout and the hub


def test_an_approval_goes_only_to_the_session_that_asked(tmp_path):
    """Answered with the asking session's id, once. A reset makes a new id."""

    repo = _repo(tmp_path)
    web = client()
    with patch.object(chat_channels, "repo_for", side_effect=lambda name: repo if name == "proj" else None), \
         patch.object(chat, "_project", "proj"), patch.object(work, "ChatSession", Agent):
        path = _made()
        stream = web.post("/api/work/say", json={"model": "claude:default", "path": path, "text": "b.txt 를 써라"}).text
        assert web.get("/api/specs").json()["worker"] == {"model": "claude:default", "effort": "", "fast": False}
        events = [json.loads(line[6:]) for line in stream.splitlines() if line.startswith("data: ")]
        assert [e["kind"] for e in events] == ["approval", "done"]
        asked = events[0]
        assert asked["session_id"] == Agent.made[-1].id and asked["meta"]["id"] == "r1"

        wrong = {"path": path, "session_id": "someone-else", "id": "r1", "allow": True}
        assert web.post("/api/work/answer", json=wrong).status_code == 409
        right = {**wrong, "session_id": asked["session_id"]}
        assert web.post("/api/work/answer", json=right).status_code == 200
        assert web.post("/api/work/answer", json=right).status_code == 409

        log = web.get("/api/work/log", params={"path": path}).json()
        assert [r["role"] for r in log["rows"]] == ["user", "assistant"]
        assert log["session_id"] == asked["session_id"]

        # A new process resumes the CLI's conversation from the record.
        work._sessions.clear()
        web.post("/api/work/say", json={"model": "claude:default", "path": path, "text": "다음"}).raise_for_status()
        assert Agent.made[-1].session_id == "cli-1"

        web.post("/api/work/reset", json={"path": path, "keep": "delete"}).raise_for_status()
        assert web.get("/api/work/log", params={"path": path}).json()["rows"] == []
        assert web.post("/api/work/answer", json=right).status_code == 409


def test_the_shell_s_pipe_neither_blocks_the_server_nor_outlives_it(tmp_path):
    """Started as the Tauri shell starts it: stdin is a pipe the shell holds.

    Reading that pipe in a thread once blocked every `CreateProcess` on
    Windows — `/api/switch` answered and every route that runs `git` hung.
    Closing the pipe must bring the server down.
    """

    import socket
    import urllib.request

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    main_dir = Path(__file__).resolve().parent / "main"
    launcher = tmp_path / "app.py"
    launcher.write_text(
        "import runpy, sys\nfrom pathlib import Path\n"
        "entry = Path(sys.argv[1])\nscratch = Path(__file__).parent\n"
        "sys.path.insert(0, str(entry.parent))\nfrom main import app, specs, query, work\n"
        "specs.SPECS = scratch / 'specs'\nquery.LOGS = scratch / 'chat'\n"
        "work.LOGS = scratch / 'work'\napp.SWITCH = scratch / 'main.json'\n"
        # Once a `dump` file appears, every thread's stack goes to the log: what a server that will not exit waits on.
        "import faulthandler, threading, time\nthreading.Thread(daemon=True, target=lambda: (any(time.sleep(0.2) or "
        "(scratch / 'dump').exists() for _ in iter(int, 1)), faulthandler.dump_traceback(file=sys.stderr))).start()\n"
        "sys.argv = [str(entry), *sys.argv[2:]]\nrunpy.run_path(str(entry), run_name='__main__')\n",
        encoding="utf-8")
    log = tmp_path / "server.log"
    output = log.open("w", encoding="utf-8")
    server = subprocess.Popen([sys.executable, str(launcher), str(main_dir), "--port", str(port), "--exit-with-stdin"],
                              stdin=subprocess.PIPE, stdout=output, stderr=output)
    try:
        deadline = time.monotonic() + 30
        while True:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/switch", timeout=1):
                    break
            except OSError:
                assert server.poll() is None and time.monotonic() < deadline, log.read_text(encoding="utf-8")
                time.sleep(0.2)
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/channels", timeout=20) as reply:
            assert json.loads(reply.read())
        server.stdin.close()
        try:    # loaded CI runners passed 20 s with an empty log (runs 41557814228, 42701080213): 60 s, then stacks
            assert server.wait(timeout=60) == 0, log.read_text(encoding="utf-8")
        except subprocess.TimeoutExpired:
            (tmp_path / "dump").touch()
            time.sleep(3)
            pytest.fail("the server outlived its closed stdin:\n" + log.read_text(encoding="utf-8"))
    finally:
        server.kill()
        server.wait(timeout=10)
        output.close()


def test_a_body_that_never_starts_holds_nothing(tmp_path):
    """The client can leave right after the headers, and the body never runs.

    A hold taken before the body had no `finally` to release it: that
    worktree, or that focus, answered 409 to everything until a restart.
    """

    repo = _repo(tmp_path)
    web = client()
    with patch.object(chat_channels, "repo_for", side_effect=lambda name: repo if name == "proj" else None), \
         patch.object(chat, "_project", "proj"), patch.object(work, "ChatSession", Agent), \
         patch.object(chat, "session", return_value=Answering()), patch.object(chat, "hits_for", return_value=[]), \
         patch.object(chat, "explain", return_value=iter([Event("done", "쉬운")])):
        path = _made()
        work.say(work.Order(model="claude:default", path=path, text="x"))
        chat.say("wiki", chat.Say(text="x"))
        settled(path)   # a work turn runs on without its body, and lets go when it ends
        until(lambda: not chat._busy)   # so does a question (stage 9 of `docs/plans/jev/`)
        assert not work._busy and not chat._busy
        assert web.post("/api/work/say", json={"model": "claude:default", "path": path, "text": "y"}).status_code == 200


def test_a_new_task_under_an_old_name_starts_fresh(tmp_path):
    """Removing `t1` and making `t1` again gives the same path. The old
    conversation and the old CLI session must not come with it."""

    repo = _repo(tmp_path)
    web = client()
    with patch.object(chat_channels, "repo_for", side_effect=lambda name: repo if name == "proj" else None), \
         patch.object(chat, "_project", "proj"), patch.object(work, "ChatSession", Agent):
        path = _made()
        web.post("/api/work/say", json={"model": "claude:default", "path": path, "text": "old"}).raise_for_status()
        web.post("/api/worktrees/remove", json={"path": path}).raise_for_status()
        again = _made()
        assert again == path
        assert web.get("/api/work/log", params={"path": again}).json()["rows"] == []
        web.post("/api/work/say", json={"model": "claude:default", "path": again, "text": "new"}).raise_for_status()
        assert Agent.made[-1].session_id is None


def test_a_forced_delete_stops_the_running_turn_and_drops_its_changes(tmp_path):
    """A person's right-click delete: refused plain while a turn runs, done
    when forced — the turn stopped and let go first, uncommitted work gone."""

    repo = _repo(tmp_path)
    web = client()
    with patch.object(chat_channels, "repo_for", side_effect=lambda name: repo if name == "proj" else None), \
         patch.object(chat, "_project", "proj"), patch.object(work, "ChatSession", Slow):
        path = _made()
        (Path(path) / "wip.txt").write_text("x", encoding="utf-8")
        waiting = work.say(work.Order(model="claude:default", path=path, text="x"))
        assert web.post("/api/worktrees/remove", json={"path": path}).status_code == 409
        text = web.post("/api/worktrees/remove", json={"path": path, "force": True}).json()["text"]
        assert "지웠다" in text and not Path(path).exists()
        assert not work._busy and path not in work._runs
        del waiting


def test_a_forced_delete_of_another_projects_worktree_stops_nothing(tmp_path):
    """Checked against the selected project before anything halts: a path
    from elsewhere is a 404, and its turn runs on."""

    for name in ("a", "b"):
        (tmp_path / name).mkdir()
    repos = {name: _repo(tmp_path / name) for name in ("a", "b")}
    web = client()
    with patch.object(chat_channels, "repo_for", side_effect=repos.get), \
         patch.object(work, "ChatSession", Slow):
        web.post("/api/config/wiki", json={"repo": "a"}).raise_for_status()
        path = _made()
        waiting = work.say(work.Order(model="claude:default", path=path, text="x"))
        web.post("/api/config/wiki", json={"repo": "b"}).raise_for_status()
        assert web.post("/api/worktrees/remove", json={"path": path, "force": True}).status_code == 404
        assert not work._runs[path].done and Path(path).exists()
        Agent.made[-1].go.set()
        settled(path)
        del waiting


def test_a_forced_delete_stays_with_the_project_it_checked(tmp_path):
    """A switch right after the path is checked: the loop stopped and the
    worktree removed are the checked project's, not the one selected now."""

    from main import loop

    for name in ("a", "b"):
        (tmp_path / name).mkdir()
    repos = {"a": _repo(tmp_path / "a"), "b": _repo(tmp_path / "b").rename(tmp_path / "b" / "other")}
    web = client()
    halted, real = [], work.ours

    def switching(path, repo=None):
        found = real(path, repo)
        chat._project = "b"   # the switch lands here
        return found

    task, load = {"id": "t1", "repo": "proj", "state": "리뷰 R1"}, specs.load
    with patch.object(chat_channels, "repo_for", side_effect=repos.get), \
         patch.object(specs, "owner", lambda path: task), \
         patch.object(specs, "load", lambda repo, sid: task if (repo, sid) == ("proj", "t1") else load(repo, sid)), \
         patch.object(loop, "halt_loop", lambda repo, sid: halted.append((repo, sid))):
        web.post("/api/config/wiki", json={"repo": "a"}).raise_for_status()
        path = _made()
        with patch.object(work, "ours", switching):
            done = web.post("/api/worktrees/remove", json={"path": path, "force": True})
    assert done.status_code == 200 and "지웠다" in done.json()["text"]
    assert halted == [("proj", "t1")] and not Path(path).exists()


def test_a_switch_waits_for_neither_a_short_request_nor_a_turn(tmp_path):
    """A switch leaves requests bound to their own X-Project and turns to their sessions."""

    repos = {name: tmp_path / name for name in ("a", "b")}
    for repo in repos.values():
        (repo / ".git").mkdir(parents=True)
    web = client()
    with patch.object(chat_channels, "repo_for", side_effect=repos.get):
        web.post("/api/config/wiki", json={"repo": "a"}).raise_for_status()
        path = str(repos["a"] / "x")
        for kind in ("short", "turn"):
            held = chat.Held(kind)
            with patch.object(work, "_busy", {path: held}):
                web.post("/api/config/wiki", json={"repo": "b"}).raise_for_status()
                assert chat.project() == "b" and work._busy.get(path) is held
                web.post("/api/config/wiki", json={"repo": "a", "effort": "high"}).raise_for_status()
                assert chat.project() == "a" and work._busy.get(path) is held


def test_an_accepted_instruction_holds_its_worktree_before_its_body_starts(tmp_path):
    """Between accepting a request and the first byte of its body, the project
    switched away and the worktree could be removed. Held from acceptance.
    Neither a work turn nor a question (stage 9) is its body: each holds
    until it ends, and a switch in the window does not wait for either."""

    import gc

    for name in ("a", "b"):
        (tmp_path / name).mkdir()
    repos = {name: _repo(tmp_path / name) for name in ("a", "b")}
    web = client()
    answering = Answering(threading.Event())
    with patch.object(chat_channels, "repo_for", side_effect=repos.get), \
         patch.object(work, "ChatSession", Slow), patch.object(chat, "session", return_value=answering), \
         patch.object(chat, "hits_for", return_value=[]), \
         patch.object(chat, "explain", return_value=iter([Event("done", "쉬운")])):
        web.post("/api/config/wiki", json={"repo": "a"}).raise_for_status()
        path = _made()
        waiting = work.say(work.Order(model="claude:default", path=path, text="x"))
        assert work._busy[path].kind == "turn", "도는 턴은 전환을 막지 않는다"
        assert web.post("/api/worktrees/remove", json={"path": path}).status_code == 409
        assert web.post("/api/work/reset", json={"path": path, "keep": "delete"}).status_code == 409
        asking = chat.say("next", chat.Say(text="x"))
        web.post("/api/config/wiki", json={"repo": "b"}).raise_for_status()
        del waiting, asking
        gc.collect()
        assert (str(repos["a"]), "next") in chat._busy, "a question is not its response: it runs on"
        answering.go.set()
        until(lambda: not chat._busy)
        # The work turn is not its body: it holds until it ends.
        assert path in work._busy
        Agent.made[-1].go.set()
        settled(path)
        assert not work._busy
        web.post("/api/config/wiki", json={"repo": "b"}).raise_for_status()


def test_a_late_release_does_not_free_the_next_hold():
    """The body's `finally` and its collection both release. The second one
    can come after a new request took the key, and must leave it held."""

    import threading

    busy, lock = {}, threading.Lock()
    first = chat.hold(busy, lock, "k", "busy")
    first()
    second = chat.hold(busy, lock, "k", "busy")
    first()
    assert "k" in busy
    second()
    assert not busy


def test_a_collected_body_releases_even_inside_the_lock():
    """The release rides on garbage collection, and collection runs wherever
    an allocation triggers it — including inside `with _lock:` on the same
    thread. With a plain lock that release waited on itself: a flaky hang in
    `configure` that only showed up under a mutation run."""

    import gc

    released = []

    def collect_inside_the_lock():
        for module in (chat, work):
            release = chat.hold(module._busy, module._lock, "k", "busy")
            events = (chunk for chunk in ("",))
            response = chat.held(events, release)
            with module._lock:
                del response, events
                gc.collect()
            released.append("k" not in module._busy)

    worker = threading.Thread(target=collect_inside_the_lock, daemon=True)
    worker.start()
    worker.join(timeout=10)
    assert not worker.is_alive(), "해제가 자기 잠금을 기다린다"
    assert released == [True, True]


def test_a_focus_whose_settings_fail_is_not_left_held():
    """`config` answers 503 when Codex cannot list its models. Raised after
    the hold, nothing was left to release it and the focus stayed busy."""

    from fastapi import HTTPException

    with patch.object(chat, "config", side_effect=HTTPException(503, "Codex 모델 목록 없음")):
        with pytest.raises(HTTPException):
            chat.say("wiki", chat.Say(text="질문"))
    assert not chat._busy


def _two_projects(tmp_path):
    for name in ("a", "b"):
        (tmp_path / name).mkdir()
    return {name: _repo(tmp_path / name) for name in ("a", "b")}


def test_a_removal_holds_its_worktree_until_it_is_done(tmp_path):
    """Checked and let go, a new instruction was accepted while the worktree
    was being deleted under it."""

    import threading

    repos = _two_projects(tmp_path)
    web = client()
    gate, real = threading.Event(), work.remove

    def slow(*args, **kwargs):
        gate.wait(10)
        return real(*args, **kwargs)

    with (patch.object(chat_channels, "repo_for", side_effect=repos.get),
          patch.object(work, "ChatSession", Agent), patch.object(work, "remove", slow)):
        web.post("/api/config/wiki", json={"repo": "a"}).raise_for_status()
        path = _made()
        removing = threading.Thread(target=lambda: work.clear(work.Removal(path=path)))
        removing.start()
        try:
            for _ in range(100):
                if path in work._busy:
                    break
                threading.Event().wait(0.05)
            assert web.post("/api/work/say", json={"model": "claude:default", "path": path, "text": "x"}).status_code == 409
            assert web.post("/api/work/reset", json={"path": path, "keep": "delete"}).status_code == 409
        finally:
            gate.set()
            removing.join(10)
        assert not work._busy


def test_an_instruction_keeps_the_repository_it_was_held_in(tmp_path):
    """A switch no longer waits for a turn. The repository is taken with the
    hold, so a switch landing between the hold and the path check does not
    send the check to the new project's list — that was a 404 for a turn
    accepted a moment before."""

    import threading

    repos = _two_projects(tmp_path)
    web = client()
    gate, real, checked = threading.Event(), work.ours, []

    def slow(path, repo=None):
        gate.wait(10)
        checked.append(repo)
        return real(path, repo)

    with (patch.object(chat_channels, "repo_for", side_effect=repos.get),
          patch.object(work, "ChatSession", Agent), patch.object(work, "ours", slow)):
        web.post("/api/config/wiki", json={"repo": "a"}).raise_for_status()
        path = _made()
        sending = threading.Thread(target=lambda: work.say(work.Order(model="claude:default", path=path, text="x")))
        sending.start()
        try:
            for _ in range(100):
                if path in work._busy:
                    break
                threading.Event().wait(0.05)
            web.post("/api/config/wiki", json={"repo": "b"}).raise_for_status()
        finally:
            gate.set()
            sending.join(10)
        settled(path)
        assert checked == [repos["a"]]
        assert [r["role"] for r in work.recall(Path(path))] == ["user", "assistant"]
        # A new instruction to the old project's worktree is refused now.
        assert web.post("/api/work/say", json={"model": "claude:default", "path": path, "text": "y"}).status_code == 404


def test_a_failed_switch_leaves_the_project_where_it_was(tmp_path):
    """The new project's settings can fail (Codex cannot list its models).
    The selection had already moved by then, on the server and on disk."""

    from fastapi import HTTPException

    repos = _two_projects(tmp_path)
    web = client()
    real = chat.config

    def failing(cid, name=None):
        if (name or chat.project()) == "b":
            # While the new project is being tried, every reader still sees
            # the old one — a listing once got `b` here from a switch that
            # then failed.
            listed = work.listing()
            assert chat.project() == "a" and listed["repo"] == str(repos["a"]) and listed["project"] == "a"
            raise HTTPException(503, "Codex 모델 목록 없음")
        return real(cid, name)

    with (patch.object(chat_channels, "repo_for", side_effect=repos.get),
          patch.object(chat, "config", failing)):
        web.post("/api/config/wiki", json={"repo": "a"}).raise_for_status()
        assert web.post("/api/config/wiki", json={"repo": "b"}).status_code == 503
        assert chat.project() == "a"
        chat._project = None
        assert chat.project() == "a", "디스크의 선택도 그대로여야 한다"


def test_a_switch_answers_with_the_project_and_the_list_names_its_own(tmp_path):
    """The screen follows the switch from its answer, and drops a list that is
    not of the project it shows. If the next request failed, the picker stayed
    on the old project while the server answered for the new one."""

    repos = _two_projects(tmp_path)
    web = client()
    with patch.object(chat_channels, "repo_for", side_effect=repos.get):
        web.post("/api/config/wiki", json={"repo": "a"}).raise_for_status()
        assert web.post("/api/config/wiki", json={"repo": "b"}).json()["repo"] == "b"
        assert web.get("/api/worktrees").json()["project"] == "b"


def test_a_write_that_names_no_project_is_refused():
    """Phase 6, review 11: a question sent before the first channel list came back
    carried no project, and the check that stops a stale screen let it
    through into whichever project the server was on."""

    bare = TestClient(main_app.app, base_url="http://127.0.0.1:8787")
    with patch.object(chat, "session", side_effect=AssertionError("reached a session")):
        assert bare.post("/api/say/wiki", json={"text": "묻는다"}).status_code == 400
    assert bare.post("/api/switch", json={"mode": "off"}).status_code == 200
    assert bare.get("/api/switch").json()["translate"] is False
    assert bare.get("/api/log/wiki").json() == []


def test_a_model_change_in_one_window_moves_no_other(tmp_path):
    """The model change travels on the same route as the switch. A screen
    still showing A once changed its focus's model and moved the server back
    to A without a word. Now it changes A's model only, and the next new
    window still opens on B."""

    repos = _two_projects(tmp_path)
    web = client()
    with patch.object(chat_channels, "repo_for", side_effect=repos.get):
        web.post("/api/config/wiki", json={"repo": "a"}).raise_for_status()
        web.post("/api/config/wiki", json={"repo": "b"}).raise_for_status()   # the other window
        changed = web.post("/api/config/wiki", json={"repo": "a", "model": "haiku", "effort": ""},
                           headers={"X-Project": "a"})
        assert changed.status_code == 200 and not changed.json()["switched"] and chat.project() == "b"
        assert chat.config("wiki", "a")["model"] == "haiku" != chat.config("wiki", "b")["model"]
        assert web.post("/api/config/wiki", json={"repo": "a"}, headers={"X-Project": "b"}).status_code == 200
        assert chat.project() == "a"


def test_a_turn_outlives_its_response(tmp_path):
    """Dropped unread, the response takes nothing with it. The turn ends when
    the CLI does, and only then is it on record and the worktree let go."""

    import gc

    repo = _repo(tmp_path)
    web = client()
    with patch.object(chat_channels, "repo_for", side_effect=lambda name: repo if name == "proj" else None), \
         patch.object(chat, "_project", "proj"), patch.object(work, "ChatSession", Slow):
        path = _made()
        work.say(work.Order(model="claude:default", path=path, text="x"))
        gc.collect()
        assert path in work._busy
        Agent.made[-1].go.set()
        settled(path)
        assert not work._busy
        rows = web.get("/api/work/log", params={"path": path}).json()["rows"]
        assert [(r["role"], r["text"]) for r in rows] == [("user", "x"), ("assistant", "했다")]


def test_a_screen_reattaches_after_the_last_event_it_saw(tmp_path):
    """`after=k` gives k+1 to the end, whether the turn still runs or has
    ended. Two screens on one turn see the same events in the same order."""

    repo = _repo(tmp_path)
    web = client()
    with patch.object(chat_channels, "repo_for", side_effect=lambda name: repo if name == "proj" else None), \
         patch.object(chat, "_project", "proj"), patch.object(work, "ChatSession", Slow):
        path = _made()
        work.say(work.Order(model="claude:default", path=path, text="x"))
        running = web.get("/api/work/log", params={"path": path}).json()["running"]
        assert running["session_id"] == Agent.made[-1].id and running["seq"] == 1

        seen: dict[str, list] = {}

        def watch(name, after):
            params = {"path": path, "turn": running["turn"], "after": after}
            seen[name] = parse(web.get("/api/work/events", params=params).text)

        screens = [threading.Thread(target=watch, args=(name, after))
                   for name, after in (("first", -1), ("second", -1), ("late", 0))]
        for screen in screens:
            screen.start()
        Agent.made[-1].go.set()
        for screen in screens:
            screen.join(10)

        assert [e["kind"] for e in seen["first"]] == ["tool", "approval", "done"]
        assert [e["seq"] for e in seen["first"]] == [0, 1, 2]
        assert {e["turn"] for e in seen["first"]} == {running["turn"]}
        # When each came, from the server: a reattach still knows how long the last step has run.
        stamps = [e["ts"] for e in seen["first"]]
        assert stamps == sorted(stamps) and time.time() - 60 < stamps[0] <= time.time()
        assert seen["second"] == seen["first"] and seen["late"] == seen["first"][1:]
        ended = web.get("/api/work/events", params={"path": path, "turn": running["turn"], "after": 1})
        assert parse(ended.text) == seen["first"][2:]
        assert web.get("/api/work/log", params={"path": path}).json()["running"] is None
        other = {"path": path, "turn": "another", "after": -1}
        assert web.get("/api/work/events", params=other).status_code == 410


def test_a_stopped_turn_ends_and_the_next_goes_on_in_the_same_session(tmp_path):
    repo = _repo(tmp_path)
    web = client()
    with patch.object(chat_channels, "repo_for", side_effect=lambda name: repo if name == "proj" else None), \
         patch.object(chat, "_project", "proj"), patch.object(work, "ChatSession", Slow):
        path = _made()
        work.say(work.Order(model="claude:default", path=path, text="x"))
        agent = Agent.made[-1]
        turn = web.get("/api/work/log", params={"path": path}).json()["running"]["turn"]
        assert web.post("/api/work/stop", json={"path": path, "turn": "another"}).status_code == 409
        web.post("/api/work/stop", json={"path": path, "turn": turn}).raise_for_status()
        run = settled(path)
        assert (run.events[-1]["kind"], run.events[-1]["text"]) == ("error", "사람이 멈춤")
        assert not work._busy and not agent.alive
        assert web.get("/api/work/log", params={"path": path}).json()["rows"][-1]["error"] == "사람이 멈춤"

        work.say(work.Order(model="claude:default", path=path, text="이어서"))
        assert Agent.made[-1] is agent and work._runs[path].session_id == agent.id
        agent.go.set()
        settled(path)


def _gated(then_first=None):
    """A spec gate that notes itself and waits to be let go; on the first
    turn it may hand back a turn to start next, as `specs.check` does."""

    entered, go, calls = threading.Event(), threading.Event(), []

    def check(path, run, final):
        calls.append(run.turn)
        specs.note(run, "게이트 · python -m pytest tool")
        entered.set()
        go.wait(10)
        return then_first(path, run) if then_first and len(calls) == 1 else None

    return check, entered, go


def _said(web, path, count, wait=10.0):
    """The record's instructions, once `count` turns have ended."""

    deadline = time.monotonic() + wait
    while True:
        log = web.get("/api/work/log", params={"path": path}).json()
        if sum(r["role"] == "assistant" for r in log["rows"]) >= count and log["running"] is None:
            return [r["text"] for r in log["rows"] if r["role"] == "user"], log
        assert time.monotonic() < deadline, log
        time.sleep(0.05)


def test_restart_during_gate_recovers_answer_and_queue_without_dispatch(tmp_path):
    repo = _repo(tmp_path)
    check, entered, go = _gated()
    snapshot = tmp_path / "snapshot"
    with patch.object(chat_channels, "repo_for", side_effect=lambda name: repo if name == "proj" else None), \
         patch.object(chat, "_project", "proj"), patch.object(work, "ChatSession", Agent), \
         patch.object(specs, "check", check):
        path = _made()
        work.say(work.Order(model="claude:default", path=path, text="첫째"))
        try:
            assert entered.wait(120)
            run = work._runs[path]
            work.queue(work.Queued(model="claude:default", path=path, turn=run.turn, text="둘째"))
            assert len(work.recall(Path(path))) == 1
            shutil.copytree(work.LOGS, snapshot)
            work.unqueue(work.Where(path=path))
        finally:
            go.set()
        settled(path)
        assert not list(work.LOGS.glob("*/*.queued")) and not list(work.LOGS.glob("*/*.pending"))
        with patch.object(work, "LOGS", snapshot), patch.object(work, "begin", side_effect=AssertionError):
            work.recover()
            work.recover()
            user, answer, waiting = work.recall(Path(path))
            assert user["turn"] == answer["turn"] == run.turn
            assert answer["interrupted"] and answer["text"] == "했다" and answer["session_id"] == "cli-1"
            assert answer["steps"][answer["answered"]]["text"].startswith("게이트")
            assert waiting["interrupted"] and "둘째" in waiting["error"] and not work._queued


def test_cut_stream_preserves_masked_progress_approval_and_partial_utf8(tmp_path):
    path = tmp_path / "repo" / "tree"
    agent = Agent(path, model="claude:default", write=True)
    agent.hide = {"private-value": "[N1]"}
    agent.session_id = "provider-thread"
    run = work.Run(agent)
    log = work.record(path)
    run.journal = work.work_journal.Journal(log, path, run.turn, provider="claude")
    run.put({"kind": "delta", "text": "앞", "meta": {}})
    run.put({"kind": "progress", "text": "앞 private-value", "meta": {}})
    run.put({"kind": "approval", "text": "쓰기", "meta": {"tool": "Write", "input": "raw-file", "id": "a"}})
    run.put({"kind": "answered", "text": "", "meta": {"id": "a", "by": "person", "allow": True}})
    run.put({"kind": "delta", "text": "진행 중", "meta": {}})
    run.journal.close()
    file = run.journal.file
    before = file.read_bytes()
    assert b"private-value" not in before and b"raw-file" not in before
    file.write_bytes(before + b'{"kind":"delta","text":"\xec')
    log.write_bytes(b'{"text":"\xec')
    work.recover()
    # Another crash between publishing the transcript and removing its journal.
    file.write_bytes(before)
    work.recover()
    answer, = work.recall(path)
    assert answer["text"] == "진행 중" and answer["interrupted"]
    assert work.resumable([answer], "claude", agent.model) == "provider-thread"
    assert work.resumable([answer], "codex") is None
    assert answer["steps"][0]["text"] == "앞 [N1]" and answer["steps"][1]["answer"] == "allow"
    assert not file.exists()
    assert work.memory.clear(log, lambda row: True, {"role": "context", "text": work.memory.CLEARED,
                                                    "ts": time.time(), "path": str(path)}, True) == [answer]
    assert not work.recall(path)


@pytest.mark.parametrize("finished", [False, True])
def test_restart_after_provider_switch_resumes_only_the_actual_thread(tmp_path, finished):
    path = tmp_path / "repo" / "tree"
    agent = Agent(path, model="codex:gpt-6.3-astra", write=True)
    run = work.Run(agent)
    run.journal = work.work_journal.Journal(work.record(path), path, run.turn, provider="codex")
    # Even identical thread IDs across providers refer to different conversations.
    agent.session_id = "thread"
    run.put({"kind": "tool", "text": "시작", "meta": {}})
    agent.model, agent.is_codex = "sonnet", False
    run.put({"kind": "delta", "text": "답변", "meta": {"actual_model": agent.model}})
    if finished:
        run.put({"kind": "done", "text": "답변",
                 "meta": {"session_id": agent.session_id, "actual_model": agent.model}})
        run.put({"kind": "tool", "text": "검증", "meta": {}})
    run.journal.close()
    work.recover()
    answer, = work.recall(path)
    assert answer["provider"] == "claude"
    assert work.resumable([answer], "claude", agent.model) == agent.session_id
    assert work.resumable([answer], "codex") is None


def test_restart_during_queue_dispatch_keeps_the_instruction_once(tmp_path):
    path = tmp_path / "repo" / "tree"
    log = work.record(path)
    for sent in (False, True):
        turn = uuid.uuid4().hex
        work.work_journal.Journal(log, path, turn, queued="대기").close()
        work.work_journal.Journal(log, path, turn).close()
        if sent:
            work.remember(path, "user", "대기", turn=turn)
        work.recover()
        work.recover()
        rows = [row for row in work.recall(path) if row["turn"] == turn]
        assert [r["role"] for r in rows] == (["user", "assistant"] if sent else ["assistant"])
        assert ("대기" in rows[-1]["error"]) is not sent


def test_pending_recovery_respects_clear_and_rejects_invalid_target(tmp_path):
    path = tmp_path / "repo" / "tree"
    log = work.record(path)
    journal = work.work_journal.Journal(log, path, uuid.uuid4().hex)
    journal.close()
    work.remember(path, "user", "지운 대화", turn=journal.file.stem)
    work.memory.clear(log, lambda row: True, {"role": "context", "text": work.memory.CLEARED,
                                            "ts": time.time(), "path": str(path)}, False)
    bad = journal.file.with_name("bad.pending")
    bad.write_text(json.dumps({"log": "../outside.jsonl", "turn": "bad"}), encoding="utf-8")
    work.recover()
    assert not journal.file.exists() and not work.recall(path)
    assert bad.exists() and not (work.LOGS / "outside.jsonl").exists()


def test_an_instruction_written_during_the_gate_goes_once_the_worktree_is_let_go(tmp_path):
    """After the answer the agent reads nothing more, so it is not steered: the
    server keeps it and starts it when the gate's run ends. The record keeps
    where the answer stood, so a reload shows the gate after it."""

    repo = _repo(tmp_path)
    web = client()
    check, entered, go = _gated()
    with patch.object(chat_channels, "repo_for", side_effect=lambda name: repo if name == "proj" else None), \
         patch.object(chat, "_project", "proj"), patch.object(work, "ChatSession", Agent), \
         patch.object(specs, "check", check):
        path = _made()
        work.say(work.Order(model="claude:default", path=path, text="첫째"))
        assert entered.wait(120)
        turn = web.get("/api/work/log", params={"path": path}).json()["running"]["turn"]
        other = {"path": path, "turn": "another", "text": "x"}
        assert web.post("/api/work/queue", json={**other, "model": "claude:default"}).status_code == 409
        web.post("/api/work/queue", json={"model": "claude:default", "path": path, "turn": turn, "text": "둘째"}).raise_for_status()
        # The first was told it would go: a second is refused, not put in its place.
        assert web.post("/api/work/queue", json={"model": "claude:default", "path": path, "turn": turn, "text": "딴것"}).status_code == 409
        assert web.get("/api/work/log", params={"path": path}).json()["queued"] == "둘째"
        go.set()
        said, log = _said(web, path, 2)
        assert said == ["첫째", "둘째"] and log["queued"] is None
        # Already sent: a cancel must not say it took it back.
        assert web.post("/api/work/unqueue", json={"path": path}).status_code == 409
        first = [r for r in log["rows"] if r["role"] == "assistant"][0]
        assert [s["kind"] for s in first["steps"]] == ["approval", "tool"] and first["answered"] == 1
        done = {"path": path, "turn": turn, "text": "셋째"}
        assert web.post("/api/work/queue", json={**done, "model": "claude:default"}).status_code in (409, 410)


def test_a_turn_the_server_starts_after_the_gate_goes_before_the_waiting_one(tmp_path):
    """The plan row's turn, handed back by the gate, takes the worktree first;
    the instruction that waited goes after it, not into a 409."""

    repo = _repo(tmp_path)
    web = client()

    def plan_row(path, run):
        def then():
            release = chat.hold(work._busy, work._lock, str(path), "", kind="turn")
            work.begin(path, run.chat, "계획 행", release)
        return then

    check, entered, go = _gated(plan_row)
    with patch.object(chat_channels, "repo_for", side_effect=lambda name: repo if name == "proj" else None), \
         patch.object(chat, "_project", "proj"), patch.object(work, "ChatSession", Agent), \
         patch.object(specs, "check", check):
        path = _made()
        work.say(work.Order(model="claude:default", path=path, text="첫째"))
        assert entered.wait(120)
        turn = web.get("/api/work/log", params={"path": path}).json()["running"]["turn"]
        web.post("/api/work/queue", json={"model": "claude:default", "path": path, "turn": turn, "text": "둘째"}).raise_for_status()
        go.set()
        assert _said(web, path, 3)[0] == ["첫째", "계획 행", "둘째"]


def test_a_waiting_instruction_is_taken_only_in_the_selected_project(tmp_path):
    """A turn left in another project after a switch is read and stopped, not given more work."""

    repos = _two_projects(tmp_path)
    web = client()
    check, entered, go = _gated()
    with patch.object(chat_channels, "repo_for", side_effect=repos.get), \
         patch.object(work, "ChatSession", Agent), patch.object(specs, "check", check):
        web.post("/api/config/wiki", json={"repo": "a"}).raise_for_status()
        path = _made()
        work.say(work.Order(model="claude:default", path=path, text="첫째"))
        assert entered.wait(120)
        turn = web.get("/api/work/log", params={"path": path}).json()["running"]["turn"]
        web.post("/api/config/wiki", json={"repo": "b"}).raise_for_status()
        assert web.post("/api/work/queue", json={"model": "claude:default", "path": path, "turn": turn, "text": "둘째"}).status_code == 404
        go.set()
        assert _said(web, path, 1)[0] == ["첫째"]


def test_a_waiting_instruction_that_cannot_start_is_on_record(tmp_path):
    """Its turn starts on a thread nobody's request waits on: a failure there
    is written down with the instruction, and screens are told to read again."""

    repo = _repo(tmp_path)
    web = client()
    check, entered, go = _gated()
    with patch.object(chat_channels, "repo_for", side_effect=lambda name: repo if name == "proj" else None), \
         patch.object(chat, "_project", "proj"), patch.object(work, "ChatSession", Agent), \
         patch.object(specs, "check", check):
        path = _made()
        work.say(work.Order(model="claude:default", path=path, text="첫째"))
        assert entered.wait(120)
        turn = web.get("/api/work/log", params={"path": path}).json()["running"]["turn"]
        web.post("/api/work/queue", json={"model": "claude:default", "path": path, "turn": turn, "text": "둘째"}).raise_for_status()
        told = len(work.feed.events)
        with patch.object(work, "session", side_effect=RuntimeError("CLI 가 없다")):
            go.set()
            said, log = _said(web, path, 2)
        assert said == ["첫째"] and log["queued"] is None and not work._busy
        assert "CLI 가 없다" in log["rows"][-1]["error"] and "둘째" in log["rows"][-1]["error"]
        assert any(e["kind"] == "turn" and e["path"] == path for e in work.feed.events[told:])


def test_a_turn_whose_thread_cannot_start_is_ended(tmp_path):
    """Nothing else would end it: it would read as running, and a screen
    that attaches would wait on a stream that never closes."""

    class Unstartable:
        def __init__(self, *args, **kwargs):
            pass

        def start(self):
            raise RuntimeError("스레드가 없다")

    repo = _repo(tmp_path)
    web = client()
    with patch.object(chat_channels, "repo_for", side_effect=lambda name: repo if name == "proj" else None), \
         patch.object(chat, "_project", "proj"), patch.object(work, "ChatSession", Agent):
        path = _made()
        chat_ = work.session(Path(path), "claude:default", "")
        released = []
        with patch.object(work.threading, "Thread", Unstartable), pytest.raises(RuntimeError):
            work.begin(Path(path), chat_, "첫째", lambda: released.append(1))
        run = work._runs[path]
        assert run.done and run.events[-1]["kind"] == "error"
        assert web.get("/api/work/log", params={"path": path}).json()["running"] is None


class Answered(Agent):
    """Stopped during the gate: the agent has already answered."""

    def stop(self, halt=None):
        pass


def test_a_stop_drops_the_waiting_instruction(tmp_path):
    repo = _repo(tmp_path)
    web = client()
    check, entered, go = _gated()
    with patch.object(chat_channels, "repo_for", side_effect=lambda name: repo if name == "proj" else None), \
         patch.object(chat, "_project", "proj"), patch.object(work, "ChatSession", Answered), \
         patch.object(specs, "check", check):
        path = _made()
        work.say(work.Order(model="claude:default", path=path, text="첫째"))
        assert entered.wait(120)
        turn = web.get("/api/work/log", params={"path": path}).json()["running"]["turn"]
        web.post("/api/work/queue", json={"model": "claude:default", "path": path, "turn": turn, "text": "둘째"}).raise_for_status()
        web.post("/api/work/stop", json={"path": path, "turn": turn}).raise_for_status()
        assert not list(work.LOGS.glob("*/*.queued"))
        go.set()
        settled(path)
        said, log = _said(web, path, 1)
        assert said == ["첫째"] and log["queued"] is None and not work._busy
        # Its run ended: nothing would send it.
        late = {"path": path, "turn": turn, "text": "셋째"}
        assert web.post("/api/work/queue", json={**late, "model": "claude:default"}).status_code == 409


def test_a_turn_is_reachable_after_the_project_moves(tmp_path):
    """Its session was made for a path `ours` took. A path with no session is 404."""

    repos = _two_projects(tmp_path)
    web = client()
    with patch.object(chat_channels, "repo_for", side_effect=repos.get), \
         patch.object(work, "ChatSession", Agent):
        web.post("/api/config/wiki", json={"repo": "a"}).raise_for_status()
        path = _made()
        said = parse(web.post("/api/work/say", json={"model": "claude:default", "path": path, "text": "x"}).text)
        web.post("/api/config/wiki", json={"repo": "b"}).raise_for_status()
        again = web.get("/api/work/events", params={"path": path, "turn": said[0]["turn"]})
        assert again.status_code == 200 and parse(again.text) == said
        nowhere = {"path": str(tmp_path / "nowhere"), "turn": said[0]["turn"]}
        assert web.get("/api/work/events", params=nowhere).status_code == 404
        assert web.post("/api/work/stop", json=nowhere).status_code == 404


class Asker(Slow):
    """Two writes asked of a person, one outside the worktree refused unasked,
    and one still waiting when the turn is stopped."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.pending, self.heard = {"r1", "r2", "r4"}, threading.Event()

    def say(self, text, halt=None):
        self.alive = True
        yield Event("tool", "Read · a.txt", {}, self.id)
        for rid in ("r1", "r2"):
            yield Event("approval", f"Write · {rid}.txt", {"id": rid, "tool": "Write", "input": {"content": "x"}}, self.id)
            self.heard.wait(10)
            self.heard.clear()
        yield Event("approval", "Edit · ../elsewhere.txt",
                    {"id": "r3", "tool": "Edit", "input": {}, "answer": "deny", "by": "outside"}, self.id)
        yield Event("approval", "Bash · pytest -q", {"id": "r4", "tool": "Bash", "input": {}}, self.id)
        self.go.wait(10)
        yield Event("error", "프로세스가 닫혔다.", {}, self.id)

    def answer(self, rid, allow, scope="once", answers=None):
        ok = super().answer(rid, allow, scope)
        self.heard.set()
        return ok


def until(test) -> None:
    import time

    for _ in range(2400):   # 120 s, like the loop helpers, for a busy host
        if test():
            return
        time.sleep(0.05)
    raise AssertionError("기다린 일이 오지 않았다")


def asked(path: str, rid: str) -> bool:
    return any(e["kind"] == "approval" and e["meta"]["id"] == rid for e in list(work._runs[path].events))


def test_the_record_keeps_every_approval_and_who_answered_it(tmp_path):
    repo = _repo(tmp_path)
    web = client()
    with patch.object(chat_channels, "repo_for", side_effect=lambda name: repo if name == "proj" else None), \
         patch.object(chat, "_project", "proj"), patch.object(work, "ChatSession", Asker):
        path = _made()
        work.say(work.Order(model="claude:default", path=path, text="x"))
        agent = Agent.made[-1]

        def answer(rid, allow):
            web.post("/api/work/answer", json={"path": path, "session_id": agent.id,
                                               "id": rid, "allow": allow}).raise_for_status()

        until(lambda: asked(path, "r1"))
        answer("r1", True)
        until(lambda: asked(path, "r2"))
        answer("r2", False)
        until(lambda: asked(path, "r4"))
        web.post("/api/work/stop", json={"path": path, "turn": work._runs[path].turn}).raise_for_status()
        run = settled(path)

        assert [e["meta"] for e in run.events if e["kind"] == "answered"] == [
            {"id": "r1", "allow": True, "by": "person"}, {"id": "r2", "allow": False, "by": "person"}]
        row = web.get("/api/work/log", params={"path": path}).json()["rows"][-1]
        assert row["steps"] == [
            {"kind": "tool", "text": "Read · a.txt"},
            {"kind": "approval", "tool": "Write", "text": "Write · r1.txt", "answer": "allow", "by": "person"},
            {"kind": "approval", "tool": "Write", "text": "Write · r2.txt", "answer": "deny", "by": "person"},
            {"kind": "approval", "tool": "Edit", "text": "Edit · ../elsewhere.txt", "answer": "deny", "by": "outside"},
            {"kind": "approval", "tool": "Bash", "text": "Bash · pytest -q", "answer": "none", "by": "person"},
        ]
        assert "tools" not in row

        # A row from before `steps` reads the same way.
        work.remember(Path(path), "assistant", "옛 답", tools=["Read · a.txt"])
        old = web.get("/api/work/log", params={"path": path}).json()["rows"][-1]
        assert old["steps"] == [{"kind": "tool", "text": "Read · a.txt"}] and "tools" not in old


def test_a_session_rule_is_shown_and_cleared_by_its_own_session(tmp_path):
    repo = _repo(tmp_path)
    web = client()
    with patch.object(chat_channels, "repo_for", side_effect=lambda name: repo if name == "proj" else None), \
         patch.object(chat, "_project", "proj"), patch.object(work, "ChatSession", Slow):
        path = _made()
        work.say(work.Order(model="claude:default", path=path, text="x"))
        agent = Agent.made[-1]
        until(lambda: asked(path, "r1"))
        ask = {"path": path, "session_id": agent.id, "id": "r1", "allow": True}
        assert web.post("/api/work/answer", json={**ask, "scope": "forever"}).status_code == 422
        web.post("/api/work/answer", json={**ask, "scope": "session"}).raise_for_status()
        agent.go.set()
        settled(path)

        assert web.get("/api/work/log", params={"path": path}).json()["rules"] == [{"kind": "file", "tool": "Write"}]
        clear = {"path": path, "session_id": "another"}
        assert web.post("/api/work/rules/clear", json=clear).status_code == 409
        web.post("/api/work/rules/clear", json={**clear, "session_id": agent.id}).raise_for_status()
        assert web.get("/api/work/log", params={"path": path}).json()["rules"] == []


class Starting(Agent):
    """Stopped while its process starts: the start breaks, not the turn."""

    started = threading.Event()

    def say(self, text, halt=None):
        Starting.started.set()
        halt.wait(10)
        raise RuntimeError("Codex 가 닫혔다: thread/resume")
        yield

    def stop(self, halt):
        pass   # no process yet to kill


def test_a_stop_during_start_up_is_recorded_as_a_stop(tmp_path):
    repo = _repo(tmp_path)
    web = client()
    with patch.object(chat_channels, "repo_for", side_effect=lambda name: repo if name == "proj" else None), \
         patch.object(chat, "_project", "proj"), patch.object(work, "ChatSession", Starting):
        path = _made()
        work.say(work.Order(model="claude:default", path=path, text="x"))
        assert Starting.started.wait(10)
        web.post("/api/work/stop", json={"path": path, "turn": work._runs[path].turn}).raise_for_status()
        run = settled(path)
        assert (run.events[-1]["kind"], run.events[-1]["text"]) == ("error", "사람이 멈춤")
        assert web.get("/api/work/log", params={"path": path}).json()["rows"][-1]["error"] == "사람이 멈춤"


# -- the map ------------------------------------------------------------------


def _documented(repo: Path, name: str) -> None:
    """A repository with two linked documents, a knowledge page, a module page
    and a committed `.wiki/graph.json` of the kind `sync` writes."""

    (repo / "docs").mkdir()
    (repo / "docs" / "a.md").write_text("# A\n\nSee [b](b.md).\n", encoding="utf-8")
    (repo / "docs" / "b.md").write_text("# B\n", encoding="utf-8")
    (repo / ".wiki" / "modules").mkdir(parents=True)
    (repo / ".wiki" / f"{name}-rule.md").write_text(
        f"---\nscope: {name}\nseverity: landmine\ntriggers: [\"x\"]\nreads: [docs/a.md]\n---\n# {name} rule\n",
        encoding="utf-8")
    (repo / ".wiki" / "modules" / "core.md").write_text("# core\n\n`docs/b.md`\n", encoding="utf-8")
    (repo / ".wiki" / "graph.json").write_text("{}\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-qm", "docs"], check=True)


def test_the_map_of_a_repository_writes_nothing_into_it(tmp_path):
    """The server builds the map in memory. `repo_graph.write` would have
    written the original checkout's `.wiki/graph.json`."""

    repos = _two_projects(tmp_path)
    _documented(repos["a"], "a")
    web = client()

    def status() -> str:
        return subprocess.run(["git", "-C", str(repos["a"]), "status", "--porcelain", "--ignored"],
                              capture_output=True, text=True, check=True).stdout

    before, stamp = status(), (repos["a"] / ".wiki" / "graph.json").stat().st_mtime_ns
    with patch.object(chat_channels, "repo_for", side_effect=repos.get):
        data = web.get("/api/graph", params={"repo": "a"}).json()
        assert web.get("/api/graph", params={"repo": "nope"}).status_code == 404
    assert status() == before and (repos["a"] / ".wiki" / "graph.json").stat().st_mtime_ns == stamp

    mine = {n["id"]: n for n in data["layers"]["repo"]["nodes"]}
    assert {"docs/a.md", "docs/b.md", ".wiki/a-rule.md", ".wiki/modules/core.md"} <= set(mine)
    assert mine[".wiki/a-rule.md"]["injected"] and not mine[".wiki/modules/core.md"]["injected"]
    edges = {(e["a"], e["b"]) for e in data["layers"]["repo"]["edges"]}
    assert {("docs/a.md", "docs/b.md"), (".wiki/a-rule.md", "docs/a.md"),
            (".wiki/modules/core.md", "docs/b.md")} <= edges
    assert data["metrics"]["pages"] == len(mine) and data["metrics"]["orphans"] == 0


def test_the_map_lists_documents_added_after_the_corpus_was_written(tmp_path):
    """`corpus.json` is refreshed by hooks, not by edits; a document written
    since then is still on the map, and still counts toward the orphans."""

    import corpus
    import repo_graph

    repo = tmp_path / "r"
    (repo / "docs").mkdir(parents=True)
    (repo / "docs" / "a.md").write_text("# A\n", encoding="utf-8")
    (repo / ".wiki").mkdir()
    (repo / ".wiki" / "corpus.json").write_text(
        json.dumps({"docs": corpus.collect(repo, corpus.DEFAULT_ROOTS)}), encoding="utf-8")
    (repo / "docs" / "new.md").write_text("# New\n\nSee [a](a.md).\n", encoding="utf-8")

    data = repo_graph.picture(repo)
    assert "docs/new.md" in {n["id"] for n in data["nodes"]}
    assert {"a": "docs/new.md", "b": "docs/a.md", "kind": "link"} in data["edges"]
    assert "docs/new.md" in data["orphans"]


def test_the_hub_layer_carries_no_other_repository_s_pages(tmp_path):
    repos = _two_projects(tmp_path)
    for name in ("a", "b"):
        _documented(repos[name], name)
    web = client()
    with patch.object(chat_channels, "repo_for", side_effect=repos.get):
        data = web.get("/api/graph", params={"repo": "a"}).json()
    hub = data["layers"]["hub"]["nodes"]
    assert hub and all(n["scope"] in ("operator", "craft") for n in hub)
    assert all(set(n["status"]) == {repos["a"].name} for n in hub)
    assert not any("b-rule" in n["id"] for n in data["layers"]["repo"]["nodes"])
