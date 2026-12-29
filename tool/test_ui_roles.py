"""Check slot routing, actual turn costs, and stopped-run model changes."""

import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import HTTPException

from main import channels, onboarding, oneshot_switch, query, refactor, ui_improve as ui, ui_mockups, ui_roles, ui_sessions
from test_main import _repo, client, no_machine_settings  # noqa: F401

MAIN = {"model": "codex:planner", "effort": "high"}
FAST = {"model": "agy:helper", "effort": ""}
ROLES = {"main": MAIN, "fast": FAST}


def test_roles_without_app_bootstrap():
    script = """
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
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


@pytest.mark.parametrize("tools", ["", "Read,Glob,Grep"])
def test_live_turn_pool_keys_and_child_costs(tmp_path, monkeypatch, tools):
    spent = {"calls": 1, "seconds": 0, "tokens": 9, "by_role": {"main": {"calls": 1, "tokens": 9}}}
    run = {"role": MAIN, "roles": ROLES, "id": "test", "spent": spent}
    w = ui.Worker(tmp_path, run)
    idle, child = w.child(run), w.child(run)
    created = []
    def chat(path, **params):
        created.append((params["model"], params["effort"]))
        def say(*args):
            live = w.live()
            assert ("Verify structure directly from code" in args[0]) == bool(tools)
            assert ("Do not use tools" in params["system"]) == (not tools)
            if not tools:
                assert args[0] == "task"  # Resume matches the original prompt exactly.
            assert live["slot"] == slot and live["model"] == role["model"] and live["effort"] == role["effort"]
            assert (session.subagent_leaf, session.reasoning_tier) == (slot, ui_roles.tier_for(slot))
            yield SimpleNamespace(kind="done", text="ok", meta={"tokens": {"in": 2, "out": 3}, "tool_calls": 2})
        session = SimpleNamespace(id="test", alive=True, close=Mock(), say=say)
        return session
    monkeypatch.setattr(refactor, "ChatSession", chat)
    monkeypatch.setattr(refactor.omm_header, "attach_due", lambda chat, where, text: text + " Verify structure directly from code")
    monkeypatch.setattr(refactor.work, "remember", Mock())
    key = (tmp_path.name, "test", 1)
    try:
        for slot in ("fast", "main", "fast"):
            role = ROLES[slot]
            refactor.turn(child, run, "task", "sys", tmp_path, tools=tools, git_check=False, session_key=key,
                          role=role, role_slot=slot)
            w.absorb(child)
        w.collect(child)
        w.collect(idle)
        assert created == [(FAST["model"], None), (MAIN["model"], "high")]
        saved = [c.kwargs for c in refactor.work.remember.call_args_list if c.args[1] == "assistant"]
        assert [r["subagent_leaf"] for r in saved] == ["fast", "main", "fast"]
        assert [r["reasoning_tier"] for r in saved] == ["T1", "T2", "T1"]
        assert [r["tool_calls"] for r in saved] == [2, 2, 2]
        assert w.live() is None
        assert w.spent()["by_role"] == {"main": {"calls": 2, "tokens": 14}, "fast": {"calls": 2, "tokens": 10}}
        assert w.spent()["calls"] == 4 and w.spent()["tokens"] == 24
    finally:
        ui_sessions.invalidate(*key)


@pytest.mark.parametrize("interrupted", [False, True, "partial"])
def test_interrupted_or_failed_usage_is_counted_once_including_cache(tmp_path, monkeypatch, interrupted):
    run = dict(role=MAIN, roles=ROLES, id="usage", spent=dict(calls=0, tokens=0, seconds=0))
    w = ui.Worker(tmp_path, run)
    child = w.child(run)
    child.phase = "studio:keystone"
    used = {"in": 20, "out": 5, "cache_read": 13}
    def say(*args):
        if interrupted == "partial":
            chat.turn_tokens = used
            yield SimpleNamespace(kind="error", text="usage unavailable", meta={"tokens": {"in": None, "out": None}})
            return
        if interrupted:
            chat.turn_tokens = used
            raise RuntimeError("stream stopped")
        yield SimpleNamespace(kind="error", text="provider error", meta={"tokens": used, "tool_calls": 3})
    chat = SimpleNamespace(id="test", alive=True, close=Mock(), say=say, is_codex=True)
    monkeypatch.setattr(refactor, "ChatSession", lambda *a, **kw: chat)
    monkeypatch.setattr(refactor.omm_header, "attach_due", lambda chat, where, text: text)
    monkeypatch.setattr(refactor.work, "remember", Mock())
    with pytest.raises(RuntimeError if interrupted is True else refactor.Stop):
        refactor.turn(child, run, "task", "sys", tmp_path, git_check=False, role=MAIN, role_slot="main")
    saved = refactor.work.remember.call_args.kwargs
    assert saved["subagent_leaf"] == "main" and saved["tool_calls"] == (None if interrupted else 3)
    assert w.spent()["cache_read"] == 13
    w.collect(child)
    spent = w.spent()
    assert spent["tokens"] == 25 and spent["cache_read"] == 13 and spent["unknown"] == bool(interrupted)
    assert spent["by_role"]["main"] == dict(calls=1, tokens=25)
    assert spent["by_phase"] == {"studio:keystone": dict(calls=1, input=20, output=5, cache_read=13, inclusive=1)}
    resumed = ui.Worker(tmp_path, dict(run, spent=spent))
    assert resumed.spent()["by_phase"] == spent["by_phase"] and resumed.spent()["cache_read"] == 13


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


@pytest.mark.parametrize("provider", ["agy", "codex"])
def test_catalog_is_shared_only_within_one_validation(monkeypatch, provider):
    models = [f"{provider}:one", f"{provider}:two"]
    catalog = Mock(return_value=[{"id": name, "efforts": [{"id": ""}]} for name in models])
    monkeypatch.setattr(channels, provider + "_models", catalog)
    monkeypatch.setattr(onboarding, "agy_selected", lambda: True)
    login = Mock(return_value="")
    monkeypatch.setattr(ui_roles, "provider_ready", login)
    main, fast = (ui_roles.Role(model=name) for name in models)
    assert ui_roles.validate_roles(main, fast)["fast"]["model"] == fast.model
    catalog.assert_called_once_with()
    login.assert_called_once_with(main.model)
    catalog.return_value[1]["supports_images"] = False
    with pytest.raises(HTTPException) as error:
        ui_roles.validate_roles(main, fast)
    assert error.value.status_code == 400 and catalog.call_count == 2


@pytest.mark.parametrize("race", ["duplicate", "conflict", "running", "changed"])
def test_validation_releases_files_and_rechecks_run(tmp_path, monkeypatch, race):
    monkeypatch.setattr(ui, "current_repo", lambda: tmp_path)
    monkeypatch.setattr(ui, "RUNS", tmp_path / "runs")
    monkeypatch.setattr(ui, "launch", Mock())
    monkeypatch.setattr(ui_sessions, "invalidate", Mock())
    entered, release = threading.Event(), threading.Event()
    def probe(model):
        entered.set()
        assert release.wait(10)
        return ""
    monkeypatch.setattr(ui_roles, "provider_ready", probe)
    rid = "run-test"
    before = {"model": "original", "effort": ""}
    run = dict(id=rid, created=0, state="stopped", role=before)
    starting = race in ("duplicate", "conflict")
    chosen = ui_roles.Role(model="requested")
    if not starting:
        ui.improvement.atomic(ui.file_of(tmp_path.name, rid), run)
    with ThreadPoolExecutor(1) as pool:
        future = (pool.submit(ui.start, ui.Start(request_id=rid, role=chosen)) if starting else
                  pool.submit(ui.models, rid, ui_roles.Roles(main=chosen)))
        try:
            assert entered.wait(5)
            assert refactor._files.acquire(timeout=1)
            try:
                if race == "conflict":
                    run.update(id="other-run", state="waiting")
                elif race == "running":
                    run.update(state="running")
                elif race == "changed":
                    run.update(roles={"main": {"model": "other", "effort": ""}})
                ui.improvement.atomic(ui.file_of(tmp_path.name, run["id"]), run)
            finally:
                refactor._files.release()
        finally:
            release.set()
        if race == "duplicate":
            assert future.result()["role"] == before
        else:
            with pytest.raises(HTTPException) as error:
                future.result()
            assert error.value.status_code == 409
    ui.launch.assert_not_called()
    ui_sessions.invalidate.assert_not_called()


def test_empty_main():
    with pytest.raises(HTTPException) as err:
        ui_roles.validate_roles(None, None)
    assert err.value.status_code == 400
