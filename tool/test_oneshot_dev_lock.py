"""Step 28. Release verifier and the mandatory workbench contract."""

import json
import shutil
from types import SimpleNamespace

import pytest

from main import oneshot_dev_lock as lock, oneshot_measure as measure, oneshot_screens as screens
from main.oneshot_serve_check import skeleton
from oneshot_fixtures import git, write
from test_oneshot_measure import plan_only  # noqa: F401


def test_dev_ui_only_reads_legacy_git_commits_once(tmp_path, oneshot_base, monkeypatch):
    base, identity = oneshot_base
    for key, value in identity.items():
        monkeypatch.setenv(key, value)
    tree = shutil.copytree(base, tmp_path / "project")
    before = git(tree, "rev-parse", "HEAD")
    write(tree, ".wiki/measure.json", '{"dev_ui":{"mode":"embedded"}}')
    git(tree, "add", ".wiki/measure.json")
    git(tree, "commit", "-qm", "Enable developer screen")
    head = git(tree, "rev-parse", "HEAD")
    calls = []
    committed = lock.committed

    def read(path, rev, name):
        calls.append(rev)
        return committed(path, rev, name)

    monkeypatch.setattr(lock, "committed", read)
    o = dict(built_head=head, dev_ui=False)
    spec = dict(worktree=str(tree), oneshot=o)
    assert not lock.has_dev_ui(spec)
    o["slices"] = [dict(built_head=head, dev_ui=False), {}]
    assert not lock.has_dev_ui(spec)
    o["slices"][0]["dev_ui"] = True
    assert lock.has_dev_ui(spec)
    assert not lock.has_dev_ui(dict(worktree=str(tmp_path), oneshot=dict(built_head=head)))
    for invalid in ("HEAD", head[:12], "g" * 40, 42):
        assert not lock.has_dev_ui(dict(worktree=str(tree), oneshot=dict(built_head=invalid)))
    assert not calls
    del o["slices"][0]["dev_ui"]
    assert lock.has_dev_ui(spec)
    del o["dev_ui"]
    assert lock.has_dev_ui(spec)
    o["built_head"] = before
    assert not lock.has_dev_ui(spec)
    assert not lock.has_dev_ui(spec)
    assert calls == [head, before]


def test_release_lock(monkeypatch):
    vault = {}
    monkeypatch.setattr(lock.credential_store, "secret_read", vault.get)
    monkeypatch.setattr(lock.credential_store, "secret_write", vault.__setitem__)
    monkeypatch.setattr(lock.credential_store, "secret_delete", vault.pop)
    spec = dict(repo="demo", oneshot=dict(dev_ui=True))
    with pytest.raises(ValueError, match="PIN"):
        lock.release_env(spec)
    with pytest.raises(ValueError):
        lock.set_pin("demo", "x")
    pin, hide = "test-only-long-pin", {}
    lock.set_pin("demo", pin)
    assert lock.status(spec) == dict(required=True, configured=True)
    value = lock.release_env(spec, hide)[lock.ENV]
    assert pin in hide and pin not in value + json.dumps(spec)
    assert value != lock.lock_hash("demo")
    assert lock.verify_pin(pin, value) and not lock.verify_pin(pin + "!", value)
    assert not lock.verify_pin(pin, "invalid")
    lock.clear_pin("demo")
    assert not lock.has_pin("demo")


def test_active_vs_historical(plan_only):  # noqa: F811
    path, plan, spec = plan_only
    assert measure.checked(plan, spec, path)["dev_ui"]
    plan.pop("dev_ui")
    plan.pop("chapters")
    with pytest.raises(ValueError, match="chapters"):
        measure.checked(plan, spec, path)
    spec["oneshot"]["stage"] = "done"
    assert "dev_ui" not in measure.checked(plan, spec, path)


def test_desktop_skeleton(plan_only):  # noqa: F811
    path, plan, _ = plan_only
    state = dict(ready=True, tasks=[], dev_ui=dict(ready=True, skeleton=dict(stages=True, artifacts=True)))
    plan["app"] = plan.pop("serve")
    plan["dev_ui"]["mode"] = "embedded"
    halt = SimpleNamespace(data=path)
    file = path / "oneshot-state.json"
    file.write_text(json.dumps(state), encoding="utf8")
    with pytest.raises(ValueError, match="feedback"):
        skeleton(plan, halt)
    state["dev_ui"]["skeleton"]["feedback"] = True
    file.write_text(json.dumps(state), encoding="utf8")
    skeleton(plan, halt)


def test_desktop_skeleton_waits_only_while_starting(plan_only, monkeypatch):  # noqa: F811
    from main import oneshot_serve_check as check

    path, plan, _ = plan_only
    plan["app"] = plan.pop("serve")
    plan["dev_ui"]["mode"] = "embedded"
    halt = SimpleNamespace(data=path)
    state = dict(ready=True, tasks=[], dev_ui=dict(ready=False))
    file = path / "oneshot-state.json"
    file.write_text(json.dumps(state), encoding="utf8")

    def mounted(delay):
        assert 0 < delay <= .2 and not state["dev_ui"]["ready"]
        state["dev_ui"].update(ready=True, skeleton=dict(stages=True, artifacts=True, feedback=True))
        file.write_text(json.dumps(state), encoding="utf8")

    monkeypatch.setattr(check.time, "sleep", mounted)
    skeleton(plan, halt)
    assert state["dev_ui"]["ready"]
    halt.finished = lambda: True
    with pytest.raises(ValueError, match="프로그램이 끝났다"):
        skeleton(plan, halt)
    halt.is_set = lambda: True
    with pytest.raises(ValueError, match="사람이 멈췄다"):
        skeleton(plan, halt)
    monkeypatch.setattr(check, "SKELETON_WAIT", 0)
    file.unlink()
    with pytest.raises(ValueError, match="dev_ui.ready"):
        skeleton(plan, SimpleNamespace(data=path))


def test_debug_placement():
    feature = {"id": "dev-debug", "class": "rarely", "name": "debug", "why": "advanced", "parts": ["dev-debug"]}
    for bad in ("every", "sometimes", "never"):
        with pytest.raises(ValueError, match="rarely"):
            screens.features([{**feature, "class": bad}], ["dev-debug"], "parts")
    assert screens.features([feature], ["dev-debug"], "parts")[0]["class"] == "rarely"
    row = dict(id="S1", purpose="고급 설정", primary=False, reached="one-click", features=["dev-debug"])
    with pytest.raises(ValueError, match="S1"):
        screens.debug_screen([row], {"dev-debug": "rarely"})
    screens.debug_screen([{**row, "id": "S2"}], {"dev-debug": "rarely"})


def test_owner_pin_api_and_release_environment(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from main import oneshot_dev_ui as ui, oneshot_pr, release, release_desktop

    vault = {}
    monkeypatch.setattr(lock.credential_store, "secret_read", vault.get)
    monkeypatch.setattr(lock.credential_store, "secret_write", vault.__setitem__)
    monkeypatch.setattr(lock.credential_store, "secret_delete", vault.pop)
    spec = {"repo": "demo", "oneshot": {"dev_ui": True}}
    monkeypatch.setattr(ui.oneshot_spec, "spec_of", lambda repo: spec)
    app = FastAPI()
    app.include_router(ui.router)
    endpoint = "/api/oneshot/spec/demo/dev-lock"
    src = tmp_path / "src"
    (src / ".wiki").mkdir(parents=True)
    (src / ".wiki/measure.json").write_text(json.dumps({"dev_ui": {"mode": "embedded"}}), encoding="utf8")
    table = {"artifact": "setup.exe", "build": "package"}
    with pytest.raises(ValueError, match="PIN"):
        oneshot_pr.require_lock(spec)
    with pytest.raises(ValueError, match="PIN"):
        release_desktop.package_table(src, "demo", table)
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 8123)) as client:
        pin = "example-local-only"
        assert client.post(endpoint, json={"pin": pin}, headers={"x-forwarded-host": "example.org"}).status_code == 403
        assert client.post(endpoint, json={"pin": pin}).json() == {"configured": True}
        oneshot_pr.require_lock(spec)
        prepared = release_desktop.package_table(src, "demo", table)
        assert client.delete(endpoint).json() == {"configured": False}
        assert pin not in json.dumps([spec, prepared])
    seen = {}

    def gate(command, path, halt, env, hide, **kwargs):
        seen.update(env)
        assert env[lock.ENV] in hide
        (path / "setup.exe").write_bytes(b"installer")
        return 0, "", ""

    monkeypatch.setattr(release.specs, "gate", gate)
    monkeypatch.setattr(release, "environment", lambda kit: {"ONESHOT_DEV_UI": "1", "ONESHOT_FEEDBACK_TOKEN": "old"})
    release.build(src, prepared, "0.1.1", {}, None, read=lambda path: None)
    assert lock.verify_pin(pin, seen[lock.ENV])
    assert pin not in json.dumps(seen) and "ONESHOT_DEV_UI" not in seen and "ONESHOT_FEEDBACK_TOKEN" not in seen


def test_package_build_requires_pin_and_only_forwards_the_masked_hash(tmp_path, monkeypatch):
    import threading
    from main import release, release_package

    src = tmp_path / "src"
    (src / ".wiki").mkdir(parents=True)
    (src / ".wiki/measure.json").write_text('{"dev_ui":{"mode":"embedded"}}', encoding="utf8")
    vault, calls = {}, []
    monkeypatch.setattr(lock.credential_store, "secret_read", vault.get)
    monkeypatch.setattr(lock.credential_store, "secret_write", vault.__setitem__)
    monkeypatch.setattr(release, "environment", lambda kit: {
        lock.ENV: "untrusted", "oneshot_dev_ui": "1", "ONESHOT_FEEDBACK_TOKEN": "old", "ONESHOT_FEEDBACK_URL": "old"})
    monkeypatch.setattr(release.specs, "gate", lambda *a, **kw: calls.append(kw) or (0, "", ""))
    args = (src, tmp_path, {"build": "package"}, {}, "0.1.15", "both", threading.Event(), "")
    with pytest.raises(ValueError, match="PIN"):
        release_package._build(*args)
    assert not calls
    pin = "sample-local-pin"
    lock.set_pin(tmp_path.name, pin)
    release_package._build(*args)
    call, = calls
    env = {k.upper(): v for k, v in call["env"].items() if k.upper().startswith("ONESHOT_")}
    assert set(env) == {lock.ENV} and lock.verify_pin(pin, env[lock.ENV])
    assert env[lock.ENV] in call["hide"] and pin not in str(call)
