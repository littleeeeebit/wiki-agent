"""Deterministic probes, routing and hook checks without a subscription request."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from unittest.mock import Mock
import wave

import pytest
from fastapi.testclient import TestClient

from agent import ChatSession, Event, antigravity_cli, astra_guard as ag, chat_busy, chat_local, chat_session, guard
import astra_guard_hook
from common.settings import saved
from main import app, channels, loop

real_probe = ag._probe
real_watcher = guard._watcher


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(guard, "home", tmp_path)
    monkeypatch.setattr(guard, "state", tmp_path / "astra-guard.json")
    monkeypatch.setattr(guard, "config", tmp_path / "astra-guard-settings.json")
    monkeypatch.setattr(guard, "_watcher", Mock(return_value=33))
    monkeypatch.setattr(ag, "_probe", Mock(return_value=None))
    monkeypatch.delenv("WIKI_ASTRA_PROBE", raising=False)
    monkeypatch.delenv("WIKI_AGENT_MODEL", raising=False)
    yield
    assert guard._active == 0


@pytest.mark.parametrize("message", [
    {"method": "item/agentMessage/delta", "params": {"delta": "Got"}},
    {"method": "turn/completed", "params": {"turn": {"status": "completed", "error": None}}},
])
def test_ephemeral_probe(monkeypatch, message):
    server = Mock()
    server.request.side_effect = [{"thread": {"id": "temp"}}, {"turn": {"status": "inProgress"}}]
    with_server = Mock(return_value=nullcontext(server))
    monkeypatch.setattr(ag, "CodexServer", with_server)

    def receive(_):
        path = Path(server.request.call_args.args[1]["input"][0]["path"])
        with wave.open(str(path)) as audio:
            assert audio.getparams()[:4] == (1, 2, 16000, 1600)
            assert audio.readframes(1600) == bytes(3200)
        return message
    server.receive.side_effect = receive
    real_probe(lambda: False)
    server.receive.assert_called_once()
    thread = server.request.call_args_list[0].args[1]
    assert thread["ephemeral"] and thread["sandbox"] == "read-only"
    params = server.request.call_args.args[1]
    assert params["effort"] == "low" and params["model"] == "gpt-6.3-astra"
    assert params["input"][1] == {"type": "text", "text": "Reply with exactly: ok"}
    path = Path(params["input"][0]["path"])
    assert params["input"][0]["type"] == "localAudio" and not path.parent.exists()
    assert Path(thread["cwd"]) == Path(with_server.call_args.kwargs["cwd"]) != path.parent


def test_probe_drops_parent_hooks_and_waits_before_cleanup(monkeypatch):
    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", "parent")
    monkeypatch.setenv("ORCA_CLI_COMMAND", "parent-cli")
    monkeypatch.setattr(chat_local, "cli_command", lambda _: ["codex"])
    messages = [
        {"id": 1, "result": {}}, {"id": 2, "result": {"thread": {"id": "temp"}}},
        {"id": 3, "result": {"turn": {"status": "inProgress"}}},
        {"method": "item/agentMessage/delta", "params": {"delta": "ok"}},
    ]
    child = Mock(stdout=io.StringIO("".join(json.dumps(m) + "\n" for m in messages)))
    spawn = Mock(return_value=child)
    monkeypatch.setattr(chat_local.subprocess, "Popen", spawn)

    def wait(timeout):
        child.terminate.assert_called_once()
        turn = json.loads(child.stdin.write.call_args.args[0])
        assert Path(turn["params"]["input"][0]["path"]).exists()

    child.wait.side_effect = wait
    real_probe(lambda: False)
    child.wait.assert_called_once()
    assert spawn.call_args.args[0] == ["codex", "app-server", "-c", "features.hooks=false"]
    env = spawn.call_args.kwargs["env"]
    assert env["WIKI_ASTRA_PROBE"] == "1" and not any(k.upper().startswith("ORCA_") for k in env)
    assert os.environ["ORCA_TERMINAL_HANDLE"] == "parent"


@pytest.mark.parametrize("message", [
    {"error": {"message": "Audio input is not supported"}},
    {"method": "error", "params": {"error": {"message": "AUDIO INPUT IS NOT SUPPORTED"}}},
    {"method": "turn/completed", "params": {"turn": {"status": "failed", "error": "unsupported audio"}}},
])
def test_capability_failure_does_not_retry(message):
    server = Mock()
    server.receive.return_value = message
    ag._probe.side_effect = lambda _: ag._response(server)
    state = guard.ensure_ready()
    assert state["status"] == "degraded_luna"
    assert state["next_probe_at"] == state["checked_at"] + 180
    assert guard.ensure_ready() == state
    assert ag._probe.call_count == 1


def test_single_flight_and_expiry(monkeypatch):
    clock = Mock(return_value=1000)
    monkeypatch.setattr(ag.time, "time", clock)
    with ThreadPoolExecutor(4) as pool:
        states = list(pool.map(lambda _: guard.ensure_ready(), range(4)))
    assert all(s["expires_at"] == 1300 and s["status"] == "healthy" for s in states)
    assert ag._probe.call_count == 1
    clock.return_value = 1300
    guard.ensure_ready()
    assert ag._probe.call_count == 2


def test_ambiguous_failure_retries_once(monkeypatch):
    sleep = Mock()
    monkeypatch.setattr(ag.time, "sleep", sleep)
    ag._probe.side_effect = [TimeoutError(), RuntimeError("503")]
    assert guard.ensure_ready()["status"] == "degraded_unverified"
    assert ag._probe.call_count == 2 and sum(c.args[0] for c in sleep.call_args_list) == pytest.approx(3)


@pytest.mark.parametrize("mode,model", [("wait", ""), ("fallback", ""), ("fallback", "absent")])
def test_wait_until_scheduled_check(tmp_path, monkeypatch, mode, model):
    guard.save(dict(mode=mode, fallback_model=model))
    clock = Mock(return_value=1000)
    monkeypatch.setattr(ag.time, "time", clock)
    ag._probe.side_effect = [RuntimeError("Audio input is not supported"), None]
    chat = ChatSession(tmp_path, model=ag.ASTRA)
    chat.fallback_available = lambda *_: False
    chat._say = Mock(return_value=iter([Event("done", "ok")]))
    stream = chat.say("request")
    assert "3분" in next(stream).text
    chat._say.assert_not_called()
    clock.return_value += 180
    assert list(stream)[-1].text == "ok"
    assert chat._say.call_args.args[0] == "request" and ag._probe.call_count == 2


def test_astra_preserves_errors_and_results_with_pending_dsh_followups(tmp_path, monkeypatch):
    chat = ChatSession(tmp_path, model=ag.ASTRA)
    pending = chat_session.DshFollowups()
    pending.enqueue("queued for DeepSeek")
    monkeypatch.setattr(chat_session, "DshFollowups", lambda: pending)
    error = RuntimeError("Astra transport failed")
    chat._say = Mock(side_effect=[error, [Event("done", "ok")]])
    with pytest.raises(RuntimeError) as raised:
        list(chat.say("one"))
    assert raised.value is error
    assert list(chat.say("two"))[-1].kind == "done"
    assert pending.queued == ["queued for DeepSeek"]


def test_antigravity_fallback_uses_onboarding_path_without_path_lookup(tmp_path, monkeypatch):
    binary = tmp_path / "agy.exe"
    binary.touch()
    monkeypatch.setattr(antigravity_cli, "DATA", tmp_path)
    monkeypatch.setattr(antigravity_cli.shutil, "which", lambda _: None)
    monkeypatch.setattr(guard, "catalog", lambda model, effort: model == "agy:example" and not effort)
    assert not ChatSession.fallback_available("agy:example", "")
    saved(tmp_path / "onboarding.json", {"agy_path": str(binary)})
    assert ChatSession.fallback_available("agy:example", "")
    assert not ChatSession.fallback_available("agy:unlisted", "")


def test_watch_and_restore_after_capacity(tmp_path, monkeypatch):
    guard.save(dict(mode="fallback", fallback_model="sonnet", fallback_effort="medium"))
    clock = Mock(return_value=1000)
    monkeypatch.setattr(ag.time, "time", clock)
    ag._probe.side_effect = [None, RuntimeError("Audio input is not supported"), None]
    chat = ChatSession(tmp_path, model=ag.ASTRA, effort="high")
    chat.fallback_available = lambda *_: True
    chat._say = Mock(side_effect=[[Event("done", "alpha")], [Event("error", "at capacity")],
                                  [Event("done", "beta")], [Event("done", "gamma")]])
    list(chat.say("one"))
    chat.session_id = "astra-thread"
    events = list(chat.say("two"))
    assert not any(e.meta.get("tool") == "busy" for e in events)
    assert events[-1].meta == dict(actual_model="sonnet", fallback_from=ag.ASTRA)
    assert chat.session_id is None and chat.effort == "medium"
    assert loop.reviewer(chat)["model"] == loop.reviewer(chat)["actual_model"] == "sonnet"
    assert "alpha" in chat._say.call_args.args[0] and chat._say.call_args.args[0].endswith("two")
    assert guard.status()["watcher_pid"] == 33
    clock.return_value += 180
    guard.watch()
    chat.session_id = "other-thread"
    chat.reconfigure(ag.ASTRA, "high")
    events = list(chat.say("three"))
    assert (chat.model, chat.effort, chat.session_id) == (ag.ASTRA, "high", None)
    assert "beta" in chat._say.call_args.args[0] and "자동 복귀" in events[0].text
    assert "actual_model" not in events[-1].meta and guard.status()["watcher_pid"] == 0


def test_healthy_capacity_keeps_backoff_and_cliff_rechecks(tmp_path, monkeypatch):
    monkeypatch.setattr(chat_busy, "WAITS", (0,))
    chat = ChatSession(tmp_path, model=ag.ASTRA, effort="xhigh")
    error = chat_busy.codex_error({"message": "Retry", "codexErrorInfo": "serverOverloaded"})
    chat._say = Mock(side_effect=[[Event("error", error)],
                                  [Event("done", "ok", {"tokens": {"out": 500, "reasoning": 39}})]])
    assert [e.meta.get("tool") for e in chat.say("one")] == ["busy", None]
    assert ag._probe.call_count == 3
    assert not ag.cliff("low", {"out": 500, "reasoning": 0})
    assert not ag.cliff("high", {"out": 500, "reasoning": 40})


def test_slots_cancel_close_and_change_limit(tmp_path):
    first, second = [ChatSession(tmp_path, model="codex:other") for _ in range(2)]
    for chat in (first, second):
        chat._say = lambda *_: iter([Event("delta", "started")])
    held = first.say("one")
    assert next(held).kind == "delta"
    halt = threading.Event()
    blocked = second.say("two", halt)
    assert next(blocked).kind == "tool"
    halt.set()
    assert list(blocked)[-1].meta["unsent"]
    guard.save({"max_codex_concurrent": 2})
    assert list(second.say("three"))[0].kind == "delta"
    held.close()
    ag._probe.assert_not_called()


def test_end_during_recovery(tmp_path):
    ag._probe.side_effect = RuntimeError("Audio input is not supported")
    chat = ChatSession(tmp_path, model=ag.ASTRA)
    stream = chat.say("one")
    assert next(stream).kind == "tool"
    chat.end()
    assert list(stream)[-1].kind == "error"


def test_hook_shortcuts_and_watcher(tmp_path, monkeypatch):
    verdict = astra_guard_hook.verdict
    payload = {"model": ag.ASTRA}
    monkeypatch.setenv("WIKI_ASTRA_PROBE", "1")
    assert not verdict(payload)
    monkeypatch.delenv("WIKI_ASTRA_PROBE")
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    (tmp_path / "config.toml").write_text('model = "gpt-6.3-astra"', encoding="utf-8")
    assert not verdict({"model": "other"})
    guard.save({"enabled": False})
    assert not verdict({})
    ag._probe.assert_not_called()
    guard.save({"enabled": True})
    assert not verdict({}) and not verdict(payload) and ag._probe.call_count == 1
    monkeypatch.setattr(guard, "_watcher", real_watcher)
    spawn = Mock(return_value=Mock(pid=42))
    monkeypatch.setattr(ag.subprocess, "Popen", spawn)
    ag._probe.side_effect = RuntimeError("Audio input is not supported")
    guard.ensure_ready(force=True)
    assert verdict(payload)["decision"] == "block"
    spawn.assert_called_once()
    assert spawn.call_args.args[0][-1] == "--watch" and guard.status()["watcher_pid"] == 42


def test_only_one_watcher_survives_across_processes(tmp_path):
    saved(guard.state, dict(status="degraded_unverified", next_probe_at=time.time() + 180))
    cmd = [sys.executable, str(Path(astra_guard_hook.__file__)), "--watch"]
    env = {**os.environ, "WIKI_DATA_HOME": str(tmp_path)}
    with subprocess.Popen(cmd, env=env, **ag.background_options()) as child:
        try:
            deadline = time.monotonic() + 15
            while lock := ag._lock(tmp_path / "astra-guard-watch.lock"):
                lock.close()
                assert child.poll() is None and time.monotonic() < deadline
                time.sleep(0.1)
            subprocess.run(cmd, env=env, check=True, timeout=15, **ag.background_options())
            assert child.poll() is None
            saved(guard.state, dict(status="healthy"))
            assert child.wait(10) == 0
        finally:
            if child.poll() is None:
                child.terminate()


def test_global_dispatch_without_adapter(tmp_path):
    saved(guard.state, dict(status="degraded_unverified", next_probe_at=10**10, watcher_pid=1, watcher_started=10**10))
    result = subprocess.run([sys.executable, str(Path(__file__).with_name("hook.py")), "codex", "astra_guard_hook.py"],
                            cwd=tmp_path, env={**os.environ, "WIKI_DATA_HOME": str(tmp_path)},
                            input=json.dumps({"model": ag.ASTRA}), capture_output=True, encoding="utf-8", timeout=20)
    assert result.returncode == 0 and not result.stderr
    assert json.loads(result.stdout)["decision"] == "block"


def test_machine_settings_and_manual_probe():
    web = TestClient(app.app, base_url="http://127.0.0.1:8787")
    base = "/api/astra-guard/"
    url = base + "settings"
    assert web.get(url).json() == ag.DEFAULTS
    for key, value in [("enabled", 1), ("mode", "other"), ("max_codex_concurrent", "2"),
                       ("max_codex_concurrent", True), ("max_codex_concurrent", 0), ("max_codex_concurrent", 11)]:
        assert web.post(url, json=ag.DEFAULTS | {key: value}).status_code == 422
    for model in (ag.ASTRA, "unlisted"):
        assert web.post(url, json=ag.DEFAULTS | dict(fallback_model=model)).status_code == 400
    chosen = ag.DEFAULTS | dict(mode="fallback", fallback_model="sonnet", max_codex_concurrent=3)
    assert web.post(url, json=chosen).json() == chosen == web.get(url).json()
    assert web.get(base + "status").json()["status"] == "unchecked"
    for _ in range(2):
        assert web.post(base + "probe").json()["status"] == "healthy"
    assert ag._probe.call_count == 2


def test_unavailable_codex_catalog_does_not_hold_the_turn(monkeypatch):
    model = "codex:other"
    monkeypatch.setattr(channels, "codex_models_seen", lambda: ([], "", True))
    assert not channels.fallback_seen(model, "high")
    models = [dict(id=model, efforts=[dict(id="high")])]
    monkeypatch.setattr(channels, "codex_models_seen", lambda: (models, "", False))
    assert channels.fallback_seen(model, "high") and not channels.fallback_seen(model, "ultra")
