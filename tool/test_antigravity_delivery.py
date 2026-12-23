from pathlib import Path
import io
import json

import pytest

from agent.antigravity_acp import PromptTimeout, Session
from agent.chat_session import ChatSession


def test_prompt_timeout_is_distinct_from_session_setup():
    import queue
    import time
    session = Session([io.BytesIO(), io.BytesIO(), io.BytesIO()])
    session.id = "open"
    with pytest.raises(PromptTimeout, match="session/prompt"):
        session.prompt("continue", timeout=0)
    for reader in session.readers:
        reader.join()
    session.messages = queue.Queue()
    with pytest.raises(TimeoutError, match="session/new") as exc:
        session._call("session/new", {}, time.monotonic() + 0.02)
    assert not isinstance(exc.value, PromptTimeout)


def test_managed_boundary_stays_compact_and_precedes_large_instructions(tmp_path):
    chat = ChatSession(tmp_path, tools="Read", model="agy:gemini-example", system="x" * 53000)
    try:
        boundary = chat._agy_boundary("wiki_reads_abc")
        assert len(boundary.encode("utf-8")) < 24000
        assert chat._agy_instructions("wiki_reads_abc").startswith(boundary + "\n\n")
    finally:
        chat.close()
    plain = ChatSession(tmp_path, tools="Read", model="agy:gemini-example", system="")
    try:
        plain.system = ""
        assert plain._agy_instructions("wiki_reads_abc") == plain._agy_boundary("wiki_reads_abc")
    finally:
        plain.close()


def test_antigravity_worker_writes_compact_boundary_without_managed_sentinel(tmp_path, monkeypatch):
    from contextlib import contextmanager
    from agent import antigravity_acp, antigravity_worker

    recorded = {}

    @contextmanager
    def fake_launch_inputs(repo, *, check_wiring=True, instructions="", resume_id=None, on_close=None):
        recorded["launch_instructions"] = instructions
        runtime = tmp_path / "runtime"
        profile = tmp_path / "profile" / ".gemini" / "antigravity-cli" / "settings.json"
        (runtime / ".agents").mkdir(parents=True, exist_ok=True)
        (profile.parent.parent / "config").mkdir(parents=True, exist_ok=True)
        profile.parent.mkdir(parents=True, exist_ok=True)
        (runtime / ".agents" / "hooks.json").write_text("{}", encoding="utf-8")
        (profile.parent.parent / "config" / "hooks.json").write_text("{}", encoding="utf-8")
        (profile.parent.parent / "config" / "mcp_config.json").write_text("{}", encoding="utf-8")
        (runtime / ".agents" / "mcp_config.json").write_text("{}", encoding="utf-8")
        profile.write_text(json.dumps(antigravity_worker.PRIVATE_SETTINGS), encoding="utf-8")
        guard = runtime / "guard.exe"
        guard.write_bytes(b"")
        binary = tmp_path / "agy.exe"
        binary.write_bytes(b"")
        class Win:
            @contextmanager
            def handle(self, *args, **kwargs):
                yield None
        class Leases:
            win = Win()
            def traversal_inputs(self, *args):
                return []
            def acquire(self, *args, **kwargs):
                return "lease"
            def release(self, *args, **kwargs):
                pass
        yield Leases(), "tok", "sid", "job_name", "job", binary, runtime, {}, profile, guard

    @contextmanager
    def fake_worker_session(*args, **kwargs):
        yield (io.BytesIO(), io.BytesIO(), io.BytesIO())

    class FakeSession:
        def __init__(self, streams):
            pass
        def open(self, runtime, endpoint, model, *, resume=None, images=False, instructions=""):
            recorded["open_instructions"] = instructions
            recorded["agents_md"] = (Path(runtime) / "AGENTS.md").read_text(encoding="utf-8")

    monkeypatch.setattr(antigravity_worker, "launch_inputs", fake_launch_inputs)
    monkeypatch.setattr(antigravity_worker, "guard_wiring", lambda argv: {"ok": argv[0]})
    monkeypatch.setattr(antigravity_worker, "worker_session", fake_worker_session)
    monkeypatch.setattr(antigravity_acp, "Session", FakeSession)

    policy_file = tmp_path / "policy.json"
    policy_file.write_text("{}", encoding="utf-8")
    chat = ChatSession(tmp_path, tools="Read", model="agy:gemini-example", system="FULL_SYSTEM")
    monkeypatch.setattr(chat, "_bind_antigravity", lambda runtime, check_wiring=True, resume_id=None: type("P", (), {
        "server": "srv", "env": {}, "bound": True, "path": policy_file,
        "listed": type("E", (), {"wait": lambda self, t: True})(),
        "listen": lambda self: {"url": "http://127.0.0.1:1234"},
        "close": lambda self: None,
    })())
    try:
        with chat._antigravity_worker(check_wiring=False, instructions="__managed__"):
            pass
    finally:
        chat.close()
    assert recorded["launch_instructions"] == ""
    assert "__managed__" not in recorded["agents_md"]
    assert "[Managed Execution Boundary]" in recorded["agents_md"]
    assert "FULL_SYSTEM" not in recorded["agents_md"]
    assert "FULL_SYSTEM" in recorded["open_instructions"]


@pytest.mark.parametrize("supported", [True, False])
@pytest.mark.parametrize("resume", [None, "sess-1"])
def test_acp_delivers_oversized_instructions_without_rule_file_truncation(tmp_path, supported, resume):
    instructions = "[Managed Execution Boundary]\n" + "x" * 21000 + "\n" + "y" * 32000 + "TAIL"
    capabilities = {"loadSession": True, "promptCapabilities": {},
                    "_meta": {"antigravity": {"systemPrompt": {"append": supported}}}}
    models = {"currentModelId": "gemini", "availableModels": [{"modelId": "gemini"}]}
    records = [{"jsonrpc": "2.0", "id": 1, "result": {"protocolVersion": 1, "agentCapabilities": capabilities}},
               {"jsonrpc": "2.0", "id": 2, "result": {"sessionId": "sess-1", "models": models}},
               {"jsonrpc": "2.0", "id": 3, "result": {"stopReason": "end_turn"}},
               {"jsonrpc": "2.0", "id": 4, "result": {"stopReason": "end_turn"}}]
    writer = io.BytesIO()
    session = Session([writer, io.BytesIO(b"".join(json.dumps(r).encode() + b"\n" for r in records)), io.BytesIO()])
    session.open(tmp_path, {}, "gemini", resume=resume, instructions=instructions)
    session.prompt("first")
    session.prompt("second")
    sent = [json.loads(line) for line in writer.getvalue().splitlines()]
    setup, first, second = sent[1:]
    assert setup["method"] == ("session/load" if resume else "session/new")
    if supported:
        assert setup["params"]["_meta"]["antigravity"]["systemPrompt"]["append"] == instructions
        assert first["params"]["prompt"][-1]["text"] == "first"
    else:
        assert "_meta" not in setup["params"]
        assert first["params"]["prompt"][-1]["text"] == instructions + "\n\nfirst"
    assert second["params"]["prompt"][-1]["text"] == "second"
