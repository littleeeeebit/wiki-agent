"""Work model selection across new requests and stored tasks."""

from unittest.mock import Mock

import pytest

from main import channels as chat_channels, query as chat, specs, survey, work
from test_main import client, no_machine_settings  # noqa: F401 — autouse fixture


def test_missing_worker_never_starts(tmp_path):
    with pytest.raises(ValueError, match="작업 모델"):
        work.session(tmp_path, "  ", "")
    for path in ("say", "queue"):
        assert client().post(f"/api/work/{path}", json={"path": str(tmp_path), "turn": "t", "text": "x"}).status_code == 400


def test_unconfigured_focus_requires_a_pick_without_claude(monkeypatch):
    from main import onboarding

    monkeypatch.setattr(chat_channels, "LOCAL", {"model": ""})
    monkeypatch.setattr(onboarding, "selected_safe", lambda: ["codex"])
    assert chat.picked("proj", "next", {"model": ""})["model"] == ""
    with pytest.raises(chat.HTTPException) as rejected:
        chat.requested("", "")
    assert rejected.value.status_code == 400
    monkeypatch.setattr(onboarding, "selected_safe", lambda: ["claude"])
    assert chat.picked("proj", "next") == chat.requested("claude:default", "")


def test_legacy_worker_uses_only_its_repository_or_halts(tmp_path, monkeypatch):
    spec = {"repo": "old", "id": "task", "history": [{"ts": 1}], "state": "작업 중",
            "refactor": {"roles": {"worker": {}}}, "cell": {"model": ""}}
    cell = {"model": "codex:gpt-6.3-astra", "effort": "medium", "fast": True}
    specs.save(spec)
    monkeypatch.setattr(specs, "owner", lambda path: specs.load("old", "task"))
    monkeypatch.setattr(specs, "system", lambda path: "")
    monkeypatch.setattr(work, "ChatSession", lambda path, **kwargs: Mock(**kwargs))
    work.work_model("other", cell)
    assert survey.turn(tmp_path, spec, "resume", None) == ("halted", 0, work.NO_MODEL)
    assert not work._busy and not work._sessions
    work.work_model("old", cell)
    session = work.spec_session(tmp_path, spec)
    assert (session.model, session.effort, session.fast) == ("codex:gpt-6.3-astra", "medium", True)
    assert specs.load("old", "task")["cell"] == cell
    work.close_all()
