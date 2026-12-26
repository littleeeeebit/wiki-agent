"""Check slot routing, actual turn costs, and stopped-run model changes."""

import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import HTTPException

from main import channels, oneshot_switch, query, refactor, ui_improve as ui, ui_mockups, ui_roles, ui_sessions
from test_main import _repo, client, no_machine_settings  # noqa: F401

MAIN = {"model": "codex:planner", "effort": "high"}
FAST = {"model": "agy:helper", "effort": ""}
ROLES = {"main": MAIN, "fast": FAST}


def test_roles_without_app_bootstrap():
    script = """
import sys
from main import ui_roles
assert "main.app" not in sys.modules
roles = ui_roles.validate_roles(ui_roles.Role(model="primary"), None)
assert roles == {"main": {"model": "primary", "effort": ""}}
"""
    subprocess.run([sys.executable, "-c", script], cwd=Path(__file__).parent, check=True)


@pytest.mark.parametrize("phase", ["profile", "identity", "identity:verify", "critique", "preview:repair",
                                    "build 1", "variant 1.1"])
def test_repository_turns_keep_project_settings(phase, tmp_path, monkeypatch):
    run = {"roles": {"main": {"model": "opus"}, "fast": {"model": "deepseek-flash"}}}
    turn = Mock(side_effect=["invalid", refactor.Stop("host")])
    monkeypatch.setattr(refactor, "turn", turn)
    write = phase.startswith(("build", "variant"))
    with pytest.raises(refactor.Stop, match="host"):
        ui.asked(SimpleNamespace(), run, phase, "", "tag", dict, where=tmp_path, write=write)
    assert len(turn.call_args_list) == 2
    assert all(not c.kwargs["isolated"] and c.kwargs["write"] == write for c in turn.call_args_list)


@pytest.mark.parametrize("phase", ["studio:keystone", "compose", "revise", "variants"])
def test_mockup_isolation_follows_each_attempt(phase, tmp_path, monkeypatch):
    run = {"roles": {"main": MAIN, "fast": {"model": "sonnet"}}, "candidates": {}, "screens": []}
    w = SimpleNamespace(repo=tmp_path, rid="test")
    turn = Mock(side_effect=["invalid", refactor.Stop("host")])
    monkeypatch.setattr(refactor, "turn", turn)
    monkeypatch.setattr(ui_mockups, "_prior_composition", lambda *_: "")
    item = {"id": 1}
    if phase in ("revise", "variants"):
        item.update(state=phase, mockups={"Home": "path"}, request={"deep": True})
        monkeypatch.setattr(ui_mockups, "read_mockups", lambda _: {"Home": "<html/>"})
        phase = ""
    with pytest.raises(refactor.Stop, match="host"):
        ui_mockups.generated(w, run, item, [{"name": "Home"}], "", tmp_path, phase=phase)
    calls = [(c.kwargs["role_slot"], c.kwargs["isolated"]) for c in turn.call_args_list]
    first = ("fast", True) if phase == "compose" or item.get("state") == "variants" else ("main", False)
    assert calls == [first, ("fast", True)]


def test_slots_and_single_model_fallback():
    for stage in ("profile", "critique", "critique:consistency", "identity", "identity:review",
                  "studio:keystone", "studio:polish", "legacy_built"):
        assert ui_roles.slot_for(stage) == "main"
    for stage in ("studio:fanout", "studio:gate-repair", "identity:verify", "compose", "compose:consistency-repair",
                  "sync_system", "variants", "asked():repair", "revise", "preview:repair"):
        assert ui_roles.slot_for(stage) == "fast"
    for flags in ({"deep": True}, {"take": True}, {"targets": 2}):
        assert ui_roles.slot_for("revise", **flags) == "main"
    for flags in ({"attempts": 1}, {"fault": "bundle"}):
        assert ui_roles.slot_for("preview:repair", **flags) == "main"
    for run in ({"role": MAIN}, {"role": MAIN, "oneshot": {"id": "test"}}, {"roles": {"main": MAIN, "fast": {}}}):
        assert ui_roles.roles_of(run) == {"main": MAIN, "fast": None}
        assert ui_roles.resolve(run, "fast") == ("main", MAIN)


def test_repair_and_refinement_use_their_own_effort(tmp_path, monkeypatch):
    run = {"role": MAIN, "roles": ROLES, "id": "test", "spent": {"seconds": 0, "calls": 0, "tokens": 0},
           "screens": [], "candidates": {}}
    w = ui.Worker(tmp_path, run)
    turn = Mock(side_effect=["bad", "fixed", "spread"])
    monkeypatch.setattr(refactor, "turn", turn)
    def shape(text):
        if text == "bad":
            raise ValueError("invalid")
        return text
    for phase in ("identity", "studio:fanout"):
        ui.asked(w, run, phase, "task", "tag", shape, where=tmp_path, whole=True)
    calls = [c.kwargs for c in turn.call_args_list]
    assert [c["role_slot"] for c in calls] == ["main", "fast", "fast"]
    assert all(c["effort"] == "" and c["role"] == FAST and not c["isolated"] for c in calls[1:])
    monkeypatch.setattr(ui_mockups, "read_mockups", lambda _: {"Home": "<html/>"})
    monkeypatch.setattr(ui, "asked", lambda *a, **kw: kw)
    for state in ("revise", "variants"):
        item = {"id": 1, "state": state, "mockups": {"Home": "path"}}
        opts = ui_mockups.generated(w, run, item, [{"name": "Home"}], "", tmp_path)
        assert opts["slot"] == "fast" and opts["effort"] == "" and opts["isolate"]


def test_live_turn_pool_keys_and_child_costs(tmp_path, monkeypatch):
    spent = {"calls": 1, "seconds": 0, "tokens": 9, "by_role": {"main": {"calls": 1, "tokens": 9}}}
    run = {"role": MAIN, "roles": ROLES, "id": "test", "spent": spent}
    w = ui.Worker(tmp_path, run)
    idle, child = w.child(run), w.child(run)
    created = []
    def chat(path, **params):
        created.append((params["model"], params["effort"]))
        def say(*args):
            live = w.live()
            assert live["slot"] == slot and live["model"] == role["model"] and live["effort"] == role["effort"]
            yield SimpleNamespace(kind="done", text="ok", meta={"tokens": {"in": 2, "out": 3}})
        return SimpleNamespace(id="test", alive=True, close=Mock(), say=say)
    monkeypatch.setattr(refactor, "ChatSession", chat)
    monkeypatch.setattr(refactor.omm_header, "attach_due", lambda chat, where, text: text)
    monkeypatch.setattr(refactor.work, "remember", Mock())
    key = (tmp_path.name, "test", 1)
    try:
        for slot in ("fast", "main", "fast"):
            role = ROLES[slot]
            refactor.turn(child, run, "task", "sys", tmp_path, git_check=False, session_key=key,
                          role=role, role_slot=slot)
            w.absorb(child)
        w.collect(child)
        w.collect(idle)
        assert created == [(FAST["model"], None), (MAIN["model"], "high")]
        assert w.live() is None
        assert w.spent()["by_role"] == {"main": {"calls": 2, "tokens": 14}, "fast": {"calls": 2, "tokens": 10}}
        assert w.spent()["calls"] == 4 and w.spent()["tokens"] == 24
    finally:
        ui_sessions.invalidate(*key)


def test_role_validation_and_switching(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    monkeypatch.setattr(ui, "current_repo", lambda: repo)
    monkeypatch.setattr(query, "current_repo", lambda: repo)
    monkeypatch.setattr(ui, "RUNS", tmp_path / "runs")
    monkeypatch.setattr(ui, "launch", Mock())
    monkeypatch.setattr(ui_sessions, "invalidate", Mock())
    monkeypatch.setattr(oneshot_switch, "provider_ready", lambda model: "login" if model == "offline" else "")
    monkeypatch.setattr(channels, "MODELS", [{"id": "text", "supports_images": False}])
    web = client()
    path, rid = "/api/ui/runs", "roles-test"
    main, fast = {"model": "primary", "effort": "high"}, {"model": "secondary", "effort": "low"}
    for bad, status in (({"effort": "low"}, 400), ({"model": "text"}, 400), ({"model": "offline"}, 409),
                        ({"model": "other", "effort": "bad"}, 400)):
        assert web.post(path, json={"request_id": rid, "roles": {"main": main, "fast": bad}}).status_code == status
    legacy = web.post(path, json={"request_id": "legacy-run", "role": main}).json()
    assert legacy["roles"] == {"main": main} and legacy["role"] == main
    roles = {"main": main, "fast": fast}
    started = web.post(path, json={"request_id": rid, "role": fast, "roles": roles}).json()
    assert started["role"] == main and started["roles"] == roles
    url = f"{path}/{rid}/models"
    assert web.post(url, json=roles).status_code == 400
    changed = {"main": fast}
    for fields in ({"state": "running"}, {"state": "stopped", "oneshot": True},
                   {"oneshot": None, "candidates": {"adopted": {"id": 1}}}):
        ui.update(repo.name, rid, **fields)
        assert web.post(url, json=changed).status_code == 409
    ui.update(repo.name, rid, candidates={})
    with monkeypatch.context() as m:
        m.setitem(ui._workers, (repo.name, rid), object())
        assert web.post(url, json=changed).status_code == 409
    ui_sessions.invalidate.assert_not_called()
    for n, state in enumerate(("stopped", "waiting", "done"), 1):
        ui.update(repo.name, rid, state=state)
        saved = web.post(url, json=changed).json()
        assert saved["state"] == state and saved["role"] == changed["main"] and saved["roles"] == changed
        assert len(saved["role_changes"]) == n
        entry = saved["role_changes"][-1]
        assert entry["from"] == roles and entry["to"] == changed and entry["ts"]
        roles, changed = changed, roles
    assert ui.launch.call_count == 2
    assert ui_sessions.invalidate.call_count == 3


def test_empty_main():
    with pytest.raises(HTTPException) as err:
        ui_roles.validate_roles(None, None)
    assert err.value.status_code == 400
