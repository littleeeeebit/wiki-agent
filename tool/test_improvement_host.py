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
