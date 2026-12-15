"""Pinned release discovery, scoped task grants and unsigned PR checks."""

import json
import threading
from types import SimpleNamespace

import pytest

import guard_grant
from main import adapter_file, connect, loop, release, release_detect as detect, release_setup, specs, survey
from test_release_api import git

BASE = 'agents = ["codex"]\n[slots]\ngate_cmd = "check"\n[guard]\nenabled = true\n'
ANDROID = """[release]
version_source = "src-tauri/tauri.conf.json"
[release.android]
application_id = "ai.littlebit.realtime_screen_translator"
build = "build"
artifact = "app.apk"
abi = "arm64-v8a"
"""
DESKTOP = """[release.desktop]
product_name = "realtime-screen-translator"
publisher = "littlebit"
build = "build"
artifact = "setup.exe"
exe = "app.exe"
"""


def put(path, name, text):
    file = path / name
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(text, encoding="utf-8")


def save(path):
    git(path, "add", ".")
    git(path, "commit", "-qm", "fixture")
    return git(path, "rev-parse", "HEAD")


@pytest.fixture
def app(tmp_path, monkeypatch):
    git(tmp_path, "init", "-q", "-b", "main")
    git(tmp_path, "config", "user.name", "test")
    git(tmp_path, "config", "user.email", "test@example.com")
    monkeypatch.setattr(release, "WORK", tmp_path.parent / (tmp_path.name + "-builds"))
    put(tmp_path, detect.ADAPTER, BASE)
    put(tmp_path, detect.CONF, json.dumps({"productName": "realtime-screen-translator", "version": "0.1.0",
        "identifier": "ai.littlebit.realtime-screen-translator", "bundle": {"active": True, "targets": "all"}}))
    put(tmp_path, detect.CARGO, '[package]\nname = "realtime-screen-translator"\nversion = "0.1.0"')
    put(tmp_path, detect.GRADLE[0], '    applicationId = "ai.littlebit.realtime_screen_translator"')
    return tmp_path


def test_pinned_translator_and_drift(app):
    sha = save(app)
    info = detect.detect(app, sha)
    assert info["kinds"] == ["android", "desktop"] and info["status"] == "unconfigured_detectable"
    assert info["draft"]["application_id"] == "ai.littlebit.realtime_screen_translator"
    put(app, detect.ADAPTER, BASE + ANDROID.replace("realtime_", "other_").replace(detect.CONF, "gone.json"))
    drift = detect.detect(app)
    assert drift["missing_kinds"] == ["desktop"] and drift["status"] == "partial_drift"
    assert drift["mismatches"] == ["android.application_id", "version_source"]
    put(app, detect.ADAPTER, BASE + ANDROID + DESKTOP)
    assert detect.detect(app)["status"] == "configured"
    assert detect.detect(app, sha) == info
    put(app, detect.ADAPTER, BASE + ANDROID + DESKTOP.replace("translator", "renamed"))
    assert detect.detect(app)["mismatches"] == ["desktop.product_name"]


def test_targets_and_packager_precedence(app):
    put(app, detect.CONF, '{"bundle":{"active":false}}')
    assert detect.detect(app)["kinds"] == ["android"]
    (app / detect.GRADLE[0]).unlink()
    assert detect.detect(app)["status"] == "not_applicable"
    put(app, detect.CONF, '{"bundle":{"targets":["nsis"]}}')
    assert detect.detect(app)["kinds"] == ["desktop"]
    put(app, detect.SCRIPT, "throw")
    assert detect.detect(app)["mode"] == "package"


def test_package_contract_never_runs_script(app):
    put(app, detect.SCRIPT, "throw")
    table = ANDROID.replace("release.android", "release.package").replace('build = "build"', 'build = "pwsh ' +
            detect.SCRIPT + '"') + 'product_name = "app"\npublisher = "p"\ncertificate = "' + "a" * 64 + '"'
    put(app, detect.ADAPTER, BASE + table)
    assert release_setup.declared(app, save(app), False) == ({}, "0.1.0", {})
    put(app, detect.ADAPTER, BASE + table.replace("scripts/", "../"))
    with pytest.raises(ValueError, match="경로"):
        release_setup.declared(app, save(app), False)


def test_only_release_changes_are_granted():
    assert guard_grant.live({"adapter": "release"})
    assert not guard_grant.live({"adapter": "other"})
    adapter_file.kept_outside_release(BASE, BASE + ANDROID)
    for field in ("codex", "check", "true"):
        with pytest.raises(ValueError, match="밖"):
            adapter_file.kept_outside_release(BASE, BASE.replace(field, "1") + ANDROID)


def test_survey_and_connection(app, monkeypatch):
    monkeypatch.setattr(connect, "record", lambda name: {})
    first = save(app)
    assert any("배포 설정 필요" in note for note in connect.status(app, {})["notes"])
    assert [name for name, _ in survey.turns(app, [])][-2:] == ["adapter 슬롯", "배포 설정"]
    put(app, "unrelated.py", "pass")
    put(app, detect.GRADLE[0], 'versionName = System.getenv("RELEASE_VERSION")')
    put(app, detect.ADAPTER, BASE + ANDROID + DESKTOP)
    assert survey.settle(app, first, first) == ["unrelated.py"]
    assert "RELEASE_VERSION" in (app / detect.GRADLE[0]).read_text(encoding="utf-8")


@pytest.mark.parametrize("surveying", [True, False])
def test_unsigned_check_rejects_bad_bytes_and_cleans_up(app, monkeypatch, surveying):
    (app / detect.CARGO).unlink()
    spec = {"survey": {"first": save(app)}} if surveying else {
        "source": {"focus": "release-setup"}, "adapter": "release", "start_head": save(app)}
    put(app, detect.ADAPTER, BASE + ANDROID)
    head = save(app)
    versions = []
    monkeypatch.setattr(release, "tools", lambda cfg: {"aapt2": "tool"})
    monkeypatch.setattr(release, "build", lambda src, table, later, *a, **kw: versions.append(later) or "apk")
    badge = "package: name='ai.littlebit.realtime_screen_translator' versionCode='1' versionName='0.1.1'\nnative-code: 'arm64-v8a'"
    monkeypatch.setattr(release, "run", lambda *args: badge)
    monkeypatch.setattr(release, "environment", lambda kit: {})
    assert "versionCode" in release_setup.refusal(app, spec, threading.Event(), head)
    badge = badge.replace("versionCode='1'", "versionCode='1001'")
    assert not release_setup.refusal(app, spec, threading.Event(), head)
    assert not list(release.WORK.rglob("src"))
    assert versions == ["0.1.1", "0.1.1"]


@pytest.mark.parametrize("change, error", [(True, ""), (False, "build failed"), (False, "")])
def test_server_checks_the_adapter_and_build_before_pr(app, monkeypatch, change, error):
    spec = {"repo": app.name, "id": "setup", "state": "작업 중", "start_head": save(app),
            "adapter": "release", "done": ["check"], "rev": 1}
    spec["source"] = {"focus": "release-setup"}
    put(app, detect.ADAPTER, BASE.replace("check", "changed") if change else BASE + ANDROID + DESKTOP)
    head = save(app)
    monkeypatch.setattr(specs, "owner", lambda path: spec)
    monkeypatch.setattr(specs.channels, "repo_for", lambda name: app)
    monkeypatch.setattr(specs, "reported", lambda *a: spec)
    monkeypatch.setattr(specs.sweep, "owed", lambda *a: False)
    monkeypatch.setattr(specs, "failed", lambda run, spec, why: why)
    monkeypatch.setattr(specs, "for_round", lambda *a: {"commands": ["changed"], "selection": "mapped"})
    monkeypatch.setattr(specs, "update", lambda *a, **kw: spec)
    monkeypatch.setattr(specs, "validate", lambda *a, **kw: spec)
    def judge(*args):
        assert not change
        return {"ok": True, "head": head, "ts": 1}

    monkeypatch.setattr(specs, "judge", judge)
    monkeypatch.setattr(specs, "note", lambda *a: None)
    monkeypatch.setattr(specs, "extra_check", lambda *a: (True, ""))
    monkeypatch.setattr(specs, "load", lambda *a: spec)
    monkeypatch.setattr(specs, "pr_turn", lambda *a: "PR")
    monkeypatch.setattr(release_setup.release_verify, "verify", lambda *a: error)
    run = SimpleNamespace(chat=None, halt=threading.Event())
    why = specs._check(app, run, '```done-report\n[{"item":"check","pass":true}]\n```')
    if change:
        assert "밖" in why
    else:
        assert why == (error or "PR")


@pytest.mark.parametrize("broken", [b"{", b"\xff"])
def test_survey_removes_malformed_version_and_preserves_valid_release(app, broken):
    first = save(app)
    put(app, detect.ADAPTER, BASE + ANDROID + DESKTOP)
    (app / "version.json").write_bytes(broken)
    assert survey.settle(app, first, first) == ["version.json"]
    assert not (app / "version.json").exists()
    assert git(app, "show", "HEAD:" + detect.ADAPTER) == (BASE + ANDROID + DESKTOP).strip()
    assert not git(app, "status", "--porcelain")


def test_survey_restores_adapter_to_the_slot_turn_and_commits_the_reversion(app):
    first = save(app)
    slots = BASE.replace("check", "confirmed")
    put(app, detect.ADAPTER, slots)
    before = save(app)
    put(app, detect.ADAPTER, BASE + ANDROID)
    assert survey.settle(app, first, before) == [detect.ADAPTER]
    assert git(app, "show", "HEAD:" + detect.ADAPTER) == slots.strip()
    assert not git(app, "status", "--porcelain")


@pytest.mark.parametrize("initial, changed, builds", [
    (ANDROID + DESKTOP, False, False), (ANDROID + DESKTOP, True, True), (ANDROID, False, True), ("", False, True),
])
def test_survey_builds_only_for_initial_need_or_release_changes(app, monkeypatch, initial, changed, builds):
    put(app, detect.ADAPTER, BASE + initial)
    spec = {"survey": {"first": save(app)}}
    table = ANDROID + DESKTOP
    if changed:
        table = table.replace("setup.exe", "new.exe")
    put(app, detect.ADAPTER, BASE.replace("check", "confirmed") + table)
    head = save(app)
    calls = []
    monkeypatch.setattr(release_setup.release_verify, "verify", lambda path, at, *a: calls.append(at) or "")
    assert release_setup.refusal(app, spec, threading.Event(), head) == ""
    assert calls == ([head] if builds else [])


@pytest.mark.parametrize("gate_ok, failure", [(True, "bad installer"), (True, ""), (False, "not run")])
def test_final_gate_rechecks_the_reviewed_head_under_hold(app, monkeypatch, gate_ok, failure):
    current = SimpleNamespace(repo=None, sid=None, born=1, halt=threading.Event())
    spec = {"source": {"focus": "release-setup"}}
    held, saved = [], []
    monkeypatch.setattr(loop, "wait_hold", lambda *args: held.append("held") or held.pop)
    monkeypatch.setattr(loop.maintenance, "set_aside", lambda *args: None)
    monkeypatch.setattr(specs, "load", lambda *args: spec)
    monkeypatch.setattr(specs, "validate", lambda *args, **kw: saved.append(kw["final"]))
    for name in ("required", "local_required", "digest", "current_merge_base"):
        monkeypatch.setattr(specs, name, lambda *args: "base")
    monkeypatch.setattr(specs.verify, "verdict", lambda *args, **kw: {
        "ok": gate_ok, "head": "reviewed", "verification": {"base_oid": "base"}, "reason": "gate", "tail": ""})
    checked = []

    def check(path, task, halt, head):
        assert held and (path, task, halt) == (app, spec, current.halt)
        checked.append(head)
        return failure

    monkeypatch.setattr(release_setup, "refusal", check)
    result = loop.finalized(current, spec, app, app, "reviewed", "main")
    assert not held and checked == (["reviewed"] if gate_ok else [])
    assert result == saved[-1] and result["ok"] == (gate_ok and not failure)
    assert result["reason"] == (failure if gate_ok else "gate")
