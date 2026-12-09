import io
import json

import pytest

from agent.antigravity_acp import Session
from agent.chat_session import ChatSession


def test_managed_boundary_stays_compact_and_precedes_large_instructions(tmp_path):
    chat = ChatSession(tmp_path, tools="Read", model="agy:gemini-example", system="x" * 53000)
    try:
        boundary = chat._agy_boundary("wiki_reads_abc")
        assert len(boundary.encode("utf-8")) < 24000
        assert chat._agy_instructions("wiki_reads_abc").startswith(boundary + "\n\n")
    finally:
        chat.close()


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
