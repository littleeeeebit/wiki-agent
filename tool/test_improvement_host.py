"""Native role boundary, without CLI processes or subscription usage."""

import json

import pytest

import agent
import improvement_host


@pytest.mark.parametrize("stage", ["propose", "critic"])
def test_uncapped_native_roles_are_refused_without_opening_any_session(monkeypatch, tmp_path, stage):
    def unexpected_session(*args, **kwargs):
        pytest.fail("Unsupported native hosts must not load ambient instructions or persist a session")

    monkeypatch.setattr(agent, "ChatSession", unexpected_session)
    result = improvement_host.run({"stage": stage, "root": str(tmp_path),
                                   "limits": {"seconds": 1, "calls": 1, "tokens": 1}}, "fixed-role-v1", "high")
    assert "cannot enforce hard call/token ceilings" in result["error"]
    assert result["usage"] == {"calls": 0, "tokens": 0}
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("counts", [None, {"in": 3}, {"in": True, "out": 1}, {"in": 2, "out": -1}])
def test_native_never_uses_model_reported_or_partial_counts(monkeypatch, tmp_path, counts):
    monkeypatch.setenv("WIKI_IMPROVEMENT_CACHE", str(tmp_path))
    closed = []

    class Session:
        def __init__(self, folder, **options):
            assert options["isolated"] and options["tools"] == "" and not options.get("resume")
            self.folder = folder

        def say(self, text, halt):
            yield agent.Event("done", json.dumps({"usage": {"calls": 0, "tokens": 0}}), {"tokens": counts})

        def close(self):
            closed.append(self.folder)

    monkeypatch.setattr(agent, "ChatSession", Session)
    result = improvement_host.native("review", {}, "agy:test", "", 5)
    assert result["usage"] == {"calls": 1, "tokens": None} and "error" in result
    assert len(closed) == 1 and not closed[0].exists()


def test_api_backed_model_is_refused_before_session(monkeypatch):
    monkeypatch.setattr(agent, "ChatSession", lambda *a, **kw: pytest.fail("unexpected session"))
    with pytest.raises(ValueError, match="native"):
        improvement_host.native("", {}, agent.deepseek.MODEL, "", 5)


@pytest.mark.parametrize("case", ["proposal", "focused", "critic", "malformed", "nonfinite", "missing", "model_change", "quota"])
def test_overlay_roles_use_one_ordinary_turn_with_closed_inputs(tmp_path, monkeypatch, case):
    calls = []
    monkeypatch.setenv("WIKI_ROOT", "never")
    monkeypatch.setenv("GOOGLE_API_KEY", "never")

    def say(chat, text, halt, *_args):
        calls.append(chat.repo)
        assert chat.isolated and not chat.tools and not chat.session_id and not chat.overlay_id
        assert not list(chat.repo.iterdir()) and not {"GOOGLE_API_KEY", "WIKI_ROOT"}.intersection(chat._env)
        keys = {"current", "hypothesis", "text"} if case == "critic" else {"current", "history"}
        if case == "focused":
            keys.add("focus")
            assert json.loads(text)["focus"] == "limit repetition"
        assert set(json.loads(text)) == keys and "sealed" not in text
        answer = {"verdict": "accept", "reasons": []} if case == "critic" else {"text": "Body", "hypothesis": "Why"}
        if case == "malformed":
            answer["patch"] = "undeclared change"
        if case == "nonfinite":
            answer["text"] = float("nan")
        yield agent.Event("done", json.dumps(answer), {
            "tokens": None if case == "missing" else {"in": 24, "out": 7},
            "model": "wrong" if case == "model_change" else chat.model, "quota_exhausted": case == "quota"})

    monkeypatch.setattr(agent.ChatSession, "_say", say)
    model = "codex:gpt-6.2-sol"
    request = dict(stage="critic" if case == "critic" else "propose", model=model, effort="high", profile="cli",
                   domain="opt-01", limits=dict(seconds=2, calls=1, tokens=30), soft_cap=True, current="Seed",
                   history=[], hypothesis="Reason", text="Proposal", tasks=["sealed"], files={"sealed": "hidden"})
    if case in ("focused", "critic"):
        request.update(domain="opt-02", focus="limit repetition")
    result = improvement_host.run(request, model, "high", "cli")
    assert len(calls) == 1 and not calls[0].exists()
    assert result["usage"] == {"calls": 1, "tokens": None if case == "missing" else 31}
    if case in ("quota", "model_change", "missing"):
        assert result["error"] in ("host", "quota")
    elif case in ("malformed", "nonfinite"):
        assert set(result) == {"usage"}
    else:
        assert result.get("verdict") == "accept" or result.get("text") == "Body"


signal_cases = pytest.mark.parametrize("order,kind,known,before", [
    ("timer", "error", False, True), ("terminal", "done", True, False),
    ("none", "error", True, False), ("tie", "done", False, None), ("timer", "absent", False, None),
])


@signal_cases
def test_opt03_role_observes_only_bounded_signals(monkeypatch, order, kind, known, before):
    check_role_signals(monkeypatch, order, kind, known, before, "opt-03")


@signal_cases
def test_opt04_role_observes_only_bounded_signals(monkeypatch, order, kind, known, before):
    check_role_signals(monkeypatch, order, kind, known, before, "opt-04")


def check_role_signals(monkeypatch, order, kind, known, before, domain):
    callbacks, stopped = [], []
    marks = iter([10, 10 if order == "tie" else 20])

    class Timer:
        def __init__(self, seconds, expire):
            assert seconds == 120
            callbacks.append(expire)

        def start(self):
            if order in {"timer", "tie"}:
                callbacks[0]()

        def cancel(self):
            pass

    model = "codex:gpt-6.2-sol"
    secret = "private text"

    def say(chat, text, halt):
        assert not chat.tools and chat.isolated and not chat.session_id
        assert json.loads(text) == {"current": "Seed", "hypothesis": "Why", "text": "Body"}
        if kind != "absent":
            yield agent.Event(kind, json.dumps({"verdict": "reject", "reasons": [secret]}),
                              {"tokens": {"in": 30, "out": 1}, "usage_unknown": not known,
                               "model": model, "model_profile_id": "", "tool_calls": 0,
                               "quota_exhausted": order == "timer", "stderr": secret})
        if order == "terminal":
            callbacks[0]()

    monkeypatch.setattr(improvement_host.threading, "Timer", Timer)
    monkeypatch.setattr(improvement_host.time, "monotonic_ns", lambda: next(marks))
    monkeypatch.setattr(agent.ChatSession, "say", say)
    monkeypatch.setattr(agent.ChatSession, "stop", lambda chat, halt: stopped.append(halt.is_set()))
    request = dict(stage="critic", model=model, effort="high", profile="cli", domain=domain,
                   limits=dict(seconds=120, calls=1, tokens=16000), soft_cap=True, current="Seed",
                   history=[secret], hypothesis="Why", text="Body", concerns=["scope", "protocol"])
    result = improvement_host.run(request, model, "high", "cli")
    assert stopped == ([] if order == "none" else [True])
    assert result["diagnostics"] == dict(timer_before_terminal=before, terminal=kind, usage_available=known,
                                         quota=None if kind == "absent" else order == "timer")
    assert result["usage"] == {"calls": 1, "tokens": 31 if known else None}
    assert ("error" in result) == (not known or kind == "error")
    assert secret not in json.dumps(result) and "verdict" not in result
