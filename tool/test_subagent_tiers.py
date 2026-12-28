"""Leaf lifetime and role boundaries, with no provider processes."""

import threading
from unittest.mock import Mock

import pytest

import agent
import improvement_host
from agent import chat_session, model_profiles
from common import codex_cli
from common.budget import Cancelled
from main import subagent_tiers as tiers, ui_roles, work
from test_main import _repo


def test_closed_roles_and_ui_fallback():
    assert {role: list(leaves) for role, leaves in tiers.CATALOG.items()} == {
        "spec": ["scout", "intake_extract", "deep_researcher"],
        "build": ["mechanical_finisher", "fresh_debugger"],
        "review": ["facet_screener", "domain_auditor"],
        "ui": ["fast", "main"],
        "refactor": ["local", "structural"],
    }
    assert ui_roles.tier_for(ui_roles.slot_for("revise")) == tiers.T1
    slot, role = ui_roles.resolve({"role": {"model": "opus"}}, "fast")
    assert ui_roles.tier_for(slot) == tiers.T2 and role == {"model": "opus"}
    create = Mock()
    with pytest.raises(KeyError, match="scout"), tiers.turn("build", "scout", create, "", threading.Event()):
        pass
    create.assert_not_called()


def test_depth_one_even_after_exception_or_across_contexts():
    halt, child = threading.Event(), Mock()
    factory = Mock(return_value=child)
    with pytest.raises(RuntimeError, match="stream broke"):
        with tiers.turn("spec", "scout", factory, "find", halt) as (chat, _):
            assert chat.leaf_depth == 1
            with pytest.raises(ValueError, match="depth 1"), tiers.turn("spec", "scout", factory, "", halt):
                pass
            raise RuntimeError("stream broke")
    child.close.assert_called_once()
    with pytest.raises(ValueError, match="depth 1"), tiers.turn("spec", "scout", factory, "", halt, parent=child):
        pass
    factory.assert_called_once()
    halt.set()
    with pytest.raises(Cancelled), tiers.turn("spec", "scout", factory, "", halt):
        pass
    factory.assert_called_once()


@pytest.fixture
def codex_root(tmp_path, monkeypatch):
    monkeypatch.setattr(chat_session, "cli_command", lambda _: ["codex"])
    monkeypatch.setattr(chat_session, "skill_config", lambda *_: None)
    return _repo(tmp_path)


@pytest.mark.parametrize("role,name,write,bypass", [
    ("build", "mechanical_finisher", True, False),
    ("build", "fresh_debugger", True, True),
    ("build", "mechanical_finisher", False, False),
    ("refactor", "local", True, True),
    ("refactor", "structural", True, True),
])
def test_codex_leaves_disable_native_delegation(codex_root, role, name, write, bypass):
    main = agent.ChatSession(codex_root, model="codex:offline", write=True, bypass=bypass, effort="low")
    features = {"multi_agent", "multi_agent_v2"}
    assert features.isdisjoint(main._codex_command())

    def create(leaf):
        if role == "build":
            return work.LeafRun(work.Run(main), codex_root, name, "assignment", write=write)._open(leaf)
        return agent.ChatSession(codex_root, model=main.model, write=write, bypass=bypass, isolated=True)

    with tiers.turn(role, name, create, "task", threading.Event()) as (child, _):
        command = child._codex_command()
        assert command[1] == ("exec" if role == "refactor" else "app-server")
        assert child.write == write and child.bypass == bypass
        assert features <= {option for flag, option in zip(command, command[1:]) if flag == "--disable"}
        assert ("--no-subagents" in command) == child.isolated


@pytest.mark.parametrize("feature", ["multi_agent", "multi_agent_v2"])
@pytest.mark.parametrize("isolated", [False, True])
def test_codex_leaf_refuses_always_on_delegation(codex_root, monkeypatch, feature, isolated):
    # The app server cannot use exec's flag, even when exec supports it.
    flags = frozenset() if isolated else frozenset({"--no-subagents"})
    caps = codex_cli.Capabilities({feature: ("removed", True)}, flags)
    monkeypatch.setattr(codex_cli, "capabilities", lambda _: caps)
    child = agent.ChatSession(codex_root, model="codex:offline", write=True, bypass=True, isolated=isolated)
    with tiers.turn("build", "fresh_debugger", lambda _: child, "task", threading.Event()):
        with pytest.raises(ValueError, match=feature):
            child._codex_command()


def test_deadline_stops_one_turn_and_joins_before_close():
    halt, stopped = threading.Event(), threading.Event()
    child = Mock()
    child.stop.side_effect = lambda event: stopped.set()
    with pytest.raises(Cancelled):
        with tiers.turn("review", "domain_auditor", lambda _: child, "trace", halt, seconds=.2):
            assert stopped.wait(5)
    child.say.assert_called_once_with("trace", halt)
    child.stop.assert_called_once_with(halt)
    child.close.assert_called_once()
    assert halt.is_set()


def test_configured_effort_survives_an_unavailable_model_catalog(monkeypatch):
    role = {"model": "codex:offline", "effort": "high"}
    monkeypatch.setattr(work.query.channels, "codex_models_seen", lambda: ([], "unavailable", False))
    leaf = tiers.CATALOG["build"]["mechanical_finisher"]
    assert tiers.effort(leaf, role, work.query.channels.known_efforts) == "high"


def test_only_consecutive_failures_of_the_same_invariant_count():
    failed = {"ok": False, "code": 1, "cmd": "unit && lint", "failed_command": "unit",
              "tail": "FAILED test_a.py::test_one - detail", "attempts": 1}
    assert tiers.attempts(failed, {**failed, "tail": "FAILED test_a.py::test_one - changed"}) == 2
    for change in ({"failed_command": "lint"}, {"name": "extra"}, {"tail": "FAILED test_a.py::test_two"}):
        assert tiers.attempts(failed, {**failed, **change}) == 1
    for code in (0, None):
        stopped = {**failed, "code": code, "ok": code == 0}
        assert tiers.attempts(failed, stopped) == 0 and tiers.attempts(stopped, failed) == 1


@pytest.mark.parametrize("model", ["opus", "codex:gpt-6.1-terra"])
def test_leaf_uses_provider_overlay_and_leaves_coordinator_intact(tmp_path, monkeypatch, model):
    if model.startswith("codex:"):
        monkeypatch.setattr(work.query.channels, "known_efforts", lambda _: {"low", "high"})
    main = work.ChatSession(tmp_path, model=model, effort="high", tools="Read", system="private context")
    original = main.system
    parent = work.Run(main)
    run = work.LeafRun(parent, tmp_path, "mechanical_finisher", "summary", write=False)
    closed = []

    def say(child, text, halt):
        assert child is run.chat and child.id != main.id and child.parent_id == main.id
        assert child.session_id is None and halt is parent.halt
        assert child.model == main.model and child.effort == "low"
        assert child.resolved_instructions().count(model_profiles.resolve(model).text) == 1
        assert "private context" not in child.resolved_instructions()
        yield agent.Event("done", text)

    monkeypatch.setattr(work.ChatSession, "say", say)
    monkeypatch.setattr(work.ChatSession, "close", lambda self: closed.append(self))
    assert [event.text for event in run.reply("summarize")] == ["summarize"]
    assert len(closed) == 1 and closed[0] is not main and run.chat is main
    assert (main.effort, main.tools, main.system) == ("high", "Read", original)


@pytest.mark.parametrize("level,expected", [("L0", "low"), ("L1", "low"), ("L2", "high"), ("L3", "high")])
def test_native_refactor_proposal_keeps_pin_and_uses_tier(tmp_path, monkeypatch, level, expected):
    child = Mock()
    child.say.return_value = [agent.Event("done", "Hypothesis: tidy", {"tokens": {"in": 2, "out": 1}})]
    create = Mock(return_value=child)
    monkeypatch.setattr(agent, "ChatSession", create)
    monkeypatch.setattr(improvement_host, "git", lambda *_: "head")
    monkeypatch.setattr(improvement_host, "captured", lambda *_: ("patch", ["a.py"]))
    req = {"stage": "propose", "profile": "refactor", "root": str(tmp_path), "limits": {"seconds": 5}}
    spec = {"tier": level, "goal": "simplify", "files": ["a.py"], "tests": ["test_a.py"]}
    result = improvement_host.run(req, "opus", "high", "refactor", spec)
    assert result["usage"] == {"calls": 1, "tokens": 3}
    assert result["telemetry"]["reasoning_tier"] == ("T1" if expected == "low" else "T2")
    assert result["telemetry"]["subagent_leaf"] == tiers.REFACTOR[level]
    assert result["telemetry"]["out_of_scope_churn"] == 0
    assert create.call_args.kwargs["model"] == "opus" and create.call_args.kwargs["effort"] == expected
    child.close.assert_called_once()
