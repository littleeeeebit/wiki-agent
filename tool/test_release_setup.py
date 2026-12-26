"""Pinned release discovery, scoped task grants and unsigned PR checks."""

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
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


PACKAGE = ANDROID.replace("release.android", "release.package").replace('build = "build"', 'build = "pwsh -NoProfile -File ' +
          detect.SCRIPT + ' -Prepare"') + 'product_name = "app"\npublisher = "p"\ncertificate = "' + "a" * 64 + '"'
PACKAGER = "throw\n$version = $env:RELEASE_VERSION\ncargo tauri build -c $env:RELEASE_TAURI_CONFIG\nCopy-Item $env:RELEASE_NOTES_FILE release-notes.md"


def test_package_contract_never_runs_script(app):
    put(app, detect.SCRIPT, PACKAGER)
    table = PACKAGE + "\ncontract = 2"
    put(app, detect.ADAPTER, BASE + table)
    assert release_setup.declared(app, save(app), False) == ({}, "0.1.0", {})
    options = '\nnotes_template = "docs/template.md"\nnotes_marker = "<!-- approved -->"\nfeatures_max_chars = 600\n'
    put(app, detect.ADAPTER, BASE + table + options)
    assert detect.detect(app)["status"] == "partial_drift"
    with pytest.raises(ValueError, match="경로"):
        release_setup.declared(app, save(app), False)
    put(app, "docs/template.md", "## Features\n{{VERSION}}")
    with pytest.raises(ValueError, match="FEATURES"):
        release_setup.declared(app, save(app), False)
    put(app, "docs/template.md", "{{FEATURES}}")
    assert release_setup.declared(app, save(app), False) == ({}, "0.1.0", {})
    put(app, detect.ADAPTER, BASE + table.replace("scripts/", "../"))
    with pytest.raises(ValueError, match="경로"):
        release_setup.declared(app, save(app), False)


@pytest.mark.parametrize("table", ["", PACKAGE])
def test_survey_leaves_package_wiring_to_dedicated_setup(app, table):
    put(app, detect.ADAPTER, BASE + table)
    put(app, detect.SCRIPT, "throw")
    head = save(app)
    assert "배포 설정" not in dict(survey.turns(app, []))
    assert not release_setup.survey_needs_build(app, None, head)
    assert release_setup.declared(app, head, True) == ({}, "", {})
    with pytest.raises(ValueError, match="배포 설정"):
        release_setup.declared(app, head, False)


@pytest.mark.parametrize("kind", ["junction", "symlink"])
def test_local_detection_prunes_linked_parents(app, monkeypatch, kind):
    put(app, detect.SCRIPT, PACKAGER)
    put(app, detect.UPDATES, "external")
    put(app, "src-tauri/src/sub/update.rs", "external")
    linked = {app / "scripts", app / "src-tauri/src/sub", app / detect.UPDATES}
    if kind == "junction":
        monkeypatch.setattr(detect, "is_junction", lambda p: p in linked)
    else:
        monkeypatch.setattr(Path, "is_symlink", lambda p: p in linked)
    assert not detect._regular(app, None, ".")
    assert not detect._regular(app, None, r"scripts\package-release.ps1")
    assert detect.detect(app)["mode"] == "managed"
    assert detect._rust_files(app, None) == []


@pytest.mark.parametrize("item", [
    'pub struct UpdateInfo { pub installed_version: String }\n#[cfg(debug_assertions)] let v = env!("CARGO_PKG_VERSION");',
    '#[cfg(not(debug_assertions))] { env!("RELEASE_VERSION") }\n'
    '#[cfg(debug_assertions)] { env!("CARGO_PKG_VERSION") }',
    '#[cfg(test)] mod tests { fn version() { println!("}}"); assert_eq!(env!("CARGO_PKG_VERSION"), "1"); } }',
])
def test_runtime_ignores_debug_statements_and_nested_test_blocks(item):
    build = 'println!("cargo:rustc-env=RELEASE_VERSION={v}");'
    assert not detect._runtime_drift(detect.UPDATES, item, build)
    assert detect._runtime_drift(detect.UPDATES, item + '\nfn installed() { env!("CARGO_PKG_VERSION") }', build)


def test_note_limits_ignore_empty_checks_and_prefer_constants():
    for body in ("f.chars().count() > 0 && f.chars().count() <= 600", "$files.Length -gt 0; $text.Length -le 600",
                 "f.chars().count() > 0 && f.chars().count() <= MAX_FEATURES_CHARS; const MAX_FEATURES_CHARS: usize = 600;",
                 "$files.Length -gt 2; $featuresMaxChars = 600", "$text.Length -gt 600", "text.chars().count() > 600"):
        assert detect._notes_contract("## Features\n" + body) == {"features_max_chars": 600}
    assert not detect._notes_contract('Copy-Item release-notes.md dest; $footer = "<!-- unrelated -->"')
    assert not detect._notes_contract("## Features\n$files.Length -gt 0")


def test_package_contract_separates_card_from_strict_setup(app):
    put(app, detect.SCRIPT, PACKAGER)
    put(app, detect.ADAPTER, BASE + PACKAGE)
    assert detect.detect(app)["mismatches"] == ["package.contract"]
    put(app, detect.SCRIPT, "node scripts/release.mjs")
    put(app, detect.ADAPTER, BASE + PACKAGE + "\ncontract = 2")
    head = save(app)
    assert release.settings(app, head)["package"]["contract"] == release.PACKAGE_CONTRACT
    assert detect.detect(app, head)["status"] == "configured"
    with pytest.raises(ValueError, match="package.dynamic_version"):
        release_setup.declared(app, head, False)


@pytest.mark.parametrize("guard", [
    "$package.version -ne $env:RELEASE_VERSION", "$env:RELEASE_VERSION -cne $pkgVersion",
    "-not ($config.version -eq ${env:RELEASE_VERSION})",
    "-not ([System.Environment]::GetEnvironmentVariable('RELEASE_VERSION') -eq $version)",
])
def test_package_version_guard_variants(guard):
    assert detect._version_guard(detect._package_script(f"if ({guard}) {{ throw }}"))
    assert not detect._version_guard("$manifest.version -ne $env:RELEASE_VERSION")
    assert not detect._version_guard("$env:RELEASE_VERSION -ne $builtVersion")


def test_package_alternate_environment_reads_and_nested_updater(app):
    script = """$v = [Environment]::GetEnvironmentVariable('RELEASE_VERSION')
cargo tauri build -c ${env:RELEASE_TAURI_CONFIG}
Get-Item Env:RELEASE_NOTES_FILE
$footer = '<!-- unrelated -->'"""
    put(app, detect.SCRIPT, script)
    put(app, detect.ADAPTER, BASE + PACKAGE + "\ncontract = 2")
    updater = "src-tauri/src/client/updater.rs"
    legacy = 'let installed_version = env!("CARGO_PKG_VERSION");'
    for name in ("tests/updater.rs", "client_test.rs", "client_tests.rs"):
        put(app, "src-tauri/src/" + name, legacy)
    put(app, updater, legacy + '\nconst APPROVED: &str = "<!-- approved -->";')
    for ref in (None, save(app)):
        info = detect.detect(app, ref, strict_package=True)
        assert info["mismatches"] == ["package.runtime_version", "package.notes_contract"]
        assert info["draft"]["notes_marker"] == "<!-- approved -->"
    put(app, updater, 'let installed_version = option_env!("RELEASE_VERSION").unwrap_or(env!("CARGO_PKG_VERSION"));')
    assert detect.detect(app, strict_package=True)["status"] == "configured"
    assert release_setup.declared(app, save(app), False) == ({}, "0.1.0", {})


def test_legacy_package_requires_complete_setup_before_approval(app):
    put(app, detect.ADAPTER, BASE + PACKAGE)
    put(app, detect.SCRIPT, "if ($version -ne $env:RELEASE_VERSION) { throw }")
    put(app, detect.BUILD, "fn main() { tauri_build::build() }")
    updates = '''const APPROVED: &str = "<!-- example-approved:v1 -->";
let features = body.lines().skip_while(|s| *s != "## Features");
let valid = text.chars().count() <= 600;
#[cfg(debug_assertions)]
let installed = env!("CARGO_PKG_VERSION");
#[cfg(not(debug_assertions))]
let installed = env!("CARGO_PKG_VERSION");
json!({"installed_version":env!("CARGO_PKG_VERSION")});'''
    put(app, detect.UPDATES, updates)
    head = save(app)
    info = detect.detect(app, head)
    assert info["status"] == "partial_drift"
    assert info["draft"]["contract"] == 2 and "contract = 2" in release_setup.instruction(info)
    assert info["mismatches"] == ["package.contract", "package.dynamic_version", "package.notes_file",
                                  "package.runtime_version", "package.notes_contract"]
    assert info["draft"]["notes_marker"] == "<!-- example-approved:v1 -->"
    assert info["draft"]["features_max_chars"] == 600
    with pytest.raises(ValueError, match="package.runtime_version"):
        release_setup.declared(app, head, False)
    put(app, detect.SCRIPT, PACKAGER + "\nif ($env:RELEASE_VERSION -ne $version) { throw }")
    put(app, detect.BUILD, 'println!("cargo:rustc-env=RELEASE_VERSION={version}");')
    table = BASE + PACKAGE + '\ncontract = 2\nnotes_marker = "<!-- example-approved:v1 -->"\nfeatures_max_chars = '
    put(app, detect.ADAPTER, table + "599")
    assert detect.detect(app, strict_package=True)["mismatches"] == [
        "package.dynamic_version", "package.runtime_version", "package.notes_contract"]
    put(app, detect.SCRIPT, PACKAGER)
    put(app, detect.ADAPTER, table + "600")
    debug, production = updates.split("#[cfg(not(debug_assertions))]")
    put(app, detect.UPDATES, debug + "#[cfg(not(debug_assertions))]" + production.replace("CARGO_PKG_VERSION", "RELEASE_VERSION"))
    fixed = save(app)
    assert detect.detect(app, fixed)["status"] == "configured"
    assert release_setup.declared(app, fixed, False) == ({}, "0.1.0", {})


def test_only_release_changes_are_granted():
    assert guard_grant.live({"adapter": "release"})
    assert not guard_grant.live({"adapter": "other"})
    adapter_file.kept_outside_release(BASE, BASE + ANDROID)
    for field in ("codex", "check", "true"):
        with pytest.raises(ValueError, match="밖"):
            adapter_file.kept_outside_release(BASE, BASE.replace(field, "1") + ANDROID)


def test_kept_distinguishes_unreadable_adapter_from_scope_change(app):
    base = save(app)
    (app / detect.ADAPTER).unlink()
    with pytest.raises(ValueError, match="를 읽지 못했다"):
        adapter_file.kept(app, base, base, tree=True)
    put(app, detect.ADAPTER, "[broken")
    with pytest.raises(ValueError, match="를 읽지 못했다"):
        adapter_file.kept(app, base, save(app))
    put(app, detect.ADAPTER, BASE.replace("check", "other") + ANDROID)
    with pytest.raises(ValueError) as error:
        adapter_file.kept(app, base, base, tree=True)
    assert str(error.value).startswith("`.wiki/adapter.toml` 의 `[release]` 밖이 바뀌었다")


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
    failures = []
    monkeypatch.setattr(specs, "failed", lambda run, spec, why: failures.append(why))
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
    follow = specs._check(app, run, '```done-report\n[{"item":"check","pass":true}]\n```')
    if change:
        assert follow is None and len(failures) == 1 and "밖" in failures[0]
    elif error:
        assert follow is None and failures == [error]
    else:
        assert follow == "PR" and not failures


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

    def check(path, task, halt, head=None):
        assert held and (path, task, halt) == (app, spec, current.halt)
        checked.append(head)
        return failure if head else ""

    monkeypatch.setattr(release_setup, "refusal", check)
    result = loop.finalized(current, spec, app, app, "reviewed", "main")
    assert not held and checked == ([None, "reviewed"] if gate_ok else [None])
    assert result == saved[-1] and result["ok"] == (gate_ok and not failure)
    assert result["reason"] == (failure if gate_ok else "gate")


def test_final_gate_rejects_tampered_slots_before_reading_the_command(app, monkeypatch):
    spec = {"adapter": "release", "start_head": save(app)}
    put(app, detect.ADAPTER, BASE.replace("check", "changed") + ANDROID)
    head = save(app)
    current = SimpleNamespace(repo=None, sid=None, born=1, halt=threading.Event())
    saved, released = [], []
    monkeypatch.setattr(loop, "wait_hold", lambda *args: lambda: released.append(True))
    monkeypatch.setattr(specs, "load", lambda *args: spec)
    monkeypatch.setattr(specs, "validate", lambda *args, **kw: saved.append(kw))
    monkeypatch.setattr(specs, "required", lambda *a: pytest.fail("read untrusted gate"))
    monkeypatch.setattr(specs.verify, "verdict", lambda *a, **kw: pytest.fail("ran untrusted gate"))
    result = loop.finalized(current, spec, app, app, head, "main")
    assert released and saved == [{"phase": None, "final": result}]
    assert result["head"] == head and not result["ok"] and "밖" in result["reason"]


@pytest.mark.parametrize("command", [
    "pwsh scripts/package-release.ps1", "other -File scripts/package-release.ps1",
    "pwsh -EncodedCommand data -File scripts/package-release.ps1", "pwsh -c scripts/package-release.ps1",
    "pwsh -File other.ps1", "pwsh -File ../scripts/package-release.ps1",
    "pwsh -File C:/scripts/package-release.ps1", "pwsh -File //host/scripts/package-release.ps1",
    *["pwsh -File scripts/package-release.ps1 " + tail for tail in (
        "; next", "&& next", "| next", "$(next)", "\nnext", "\x60next", "> file", "< file",
        "-Command next", "-c next", "-EncodedCommand abc", "-enc abc", "-File other.ps1",
        "other.ps1", "../other.exe", "/tmp/file", "D:\\file", "%PATH%", "--% next")],
])
def test_package_accepts_only_one_literal_script(command):
    with pytest.raises(ValueError):
        release_setup.package_script(command, "package")


def test_package_accepts_quoted_windows_script_and_literal_arguments():
    command = r'PowerShell.exe -NoProfile -f ".\scripts\package-release.ps1" -Prepare -Platform win-x64'
    assert release_setup.package_script(command, "package") == detect.SCRIPT


def test_setup_fetch_does_not_block_another_project(tmp_path, monkeypatch):
    entered, leave = threading.Event(), threading.Event()

    def pin(path, ref):
        if path.name == "slow":
            entered.set()
            assert leave.wait(10)
        return "new"

    monkeypatch.setattr(release, "pin", pin)
    monkeypatch.setattr(release_setup, "active", lambda name: None)
    with ThreadPoolExecutor(2) as pool:
        slow = pool.submit(release_setup.start, tmp_path / "slow", "old")
        try:
            assert entered.wait(5)
            with pytest.raises(ValueError, match="main"):
                pool.submit(release_setup.start, tmp_path / "fast", "old").result(5)
        finally:
            leave.set()
        with pytest.raises(ValueError, match="main"):
            slow.result(5)


@pytest.mark.parametrize("source", ["package.json", "frontend/package.json"])
def test_tauri_version_reference_beats_cargo_and_unreadable_gradle(app, source):
    put(app, detect.CONF, json.dumps({"version": "../" + source}))
    put(app, source, '{"version":"2.0.0"}')
    (app / detect.GRADLE[0]).write_bytes(b"\xff")
    put(app, detect.ADAPTER, BASE + ANDROID.replace(detect.CONF, source) + DESKTOP)
    for ref in (None, save(app)):
        info = detect.detect(app, ref)
        assert info["status"] == "configured" and info["draft"]["version_source"] == source


def test_git_tree_ignores_packager_symlink_and_gradle_gitlink(app):
    first = save(app)
    blob = git(app, "rev-parse", "HEAD:" + detect.CONF)
    git(app, "update-index", "--add", "--cacheinfo", "120000", blob, detect.SCRIPT)
    git(app, "update-index", "--add", "--cacheinfo", "160000", first, detect.GRADLE[0])
    info = detect.detect(app, git(app, "write-tree"))
    assert info["mode"] == "managed" and info["kinds"] == ["desktop"]


def test_local_symlinks_are_excluded_from_detection_and_survey_exceptions(app, monkeypatch):
    first = save(app)
    put(app, "version.json", '{"version":"0.1.0"}')
    put(app, detect.ADAPTER, BASE + ANDROID.replace(detect.CONF, "version.json") + DESKTOP)
    put(app, detect.GRADLE[0], "modified")
    real = Path.is_symlink
    links = {app / "version.json", app / detect.GRADLE[0]}
    monkeypatch.setattr(Path, "is_symlink", lambda path: path in links or real(path))
    assert "version_source" in detect.detect(app)["mismatches"]
    assert set(survey.settle(app, first, first)) == {"version.json", detect.GRADLE[0]}
