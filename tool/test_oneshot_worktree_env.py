"""Oneshot preflight against real local Git trees and offline package-manager doubles."""

import hashlib
import io
import json
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from common import process
from main import (oneshot, oneshot_build as build, oneshot_contract, oneshot_pins, oneshot_slice, oneshot_spec,
                  oneshot_worktree_env as provision, work)
from main import oneshot_runtime as runtime
from oneshot_fixtures import git, o, spec, write
from test_main import no_machine_settings  # noqa: F401
from test_oneshot_build import SEND
from test_oneshot_slice import slice_checkout, sliced, unlock_screen_lane  # noqa: F401
from test_oneshot_spec import world  # noqa: F401

REPO = "budget"
ADAPTER = ".wiki/adapter.toml"
PYTHON = "worker/.venv"
NODE = "node_modules"
MARKER = ".wiki-env-lock.sha256"


def commit(tree):
    git(tree, "add", "-A")
    git(tree, "commit", "-qm", "Locked project")
    return git(tree, "rev-parse", "HEAD")


def project(tree):
    files = {".gitignore": ".venv/\nnode_modules/\n", "worker/pyproject.toml": "[project]",
             "worker/uv.lock": "locked", "setup-manifest.json": "{}", "package.json": "{}",
             "package-lock.json": '{"lockfileVersion": 3}'}
    for name, content in files.items():
        write(tree, name, content)
    commit(tree)
    return {tree / name: (tree / name).read_bytes() for name in files}


@pytest.fixture
def packages(monkeypatch):
    calls = []

    def run(args, **options):
        if args[0] == "git":
            return subprocess.run(args, **options)
        cwd = options["cwd"]
        assert not oneshot._lock._is_owned()
        assert process.background_options().items() <= options.items()
        calls.append((cwd, args))
        if "--offline" in args:
            return subprocess.CompletedProcess(args, 1, "", "cache miss")
        if args[0] == "uv":
            assert Path(options["env"]["UV_PROJECT_ENVIRONMENT"]) == cwd / ".venv"
            write(cwd, ".venv/Scripts/python.exe", "python")
            write(cwd, ".venv/Lib/site-packages/project.py", "installed")
        else:
            assert args[0] == "npm"
            write(cwd, "node_modules/.package-lock.json", "{}")
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(provision, "subprocess", SimpleNamespace(run=run, DEVNULL=subprocess.DEVNULL))
    monkeypatch.setattr(provision, "shutil", SimpleNamespace(which=lambda name: name))
    return calls


def test_concurrent_requests_install_only_the_active_environment(world, packages):  # noqa: F811
    project(world)
    design = dict(modules=[dict(id="M1", calls=["X1"]), dict(id="M2", calls=["X2"])],
                  tests=[dict(id="T1", depends_on=["M1"]), dict(id="T2", depends_on=["M2"])],
                  outside=[dict(id="X"+i, needs=[dict(id="N"+i, kind="tool")]) for i in ("1", "2")])
    current = dict(design=design, active_slice="S1", slices=[
        dict(id="S1", modules=["M1"]), dict(id="S2", modules=["M2"], depends_on=["S1"])])
    rows = [dict(need="N1", tests=["T1"], environment=PYTHON), dict(need="N2", tests=["T2"], environment=NODE),
            dict(need="N1", tests=["T2"], model={})]
    write(world, "setup-manifest.json", json.dumps(dict(oneshot=rows)))
    provision.hydrate(world)
    assert not packages
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(lambda _: provision.requested(world, current), range(2)))
    provision.requested(world, current)
    assert [cwd for cwd, args in packages] == [world / "worker"] * 2  # one offline miss, one sync
    assert runtime.paths(world, current) == {"N1": [str(world / PYTHON)]}
    assert not (world / NODE).exists()
    current["active_slice"] = "S2"
    rows.pop()
    write(world, "setup-manifest.json", json.dumps(dict(oneshot=rows)))
    provision.requested(world, current)
    assert (world / NODE / MARKER).exists()


def test_assigned_test_inherits_only_merged_dependency_tools(tmp_path, monkeypatch):
    design = dict(modules=[dict(id="M1", calls=["X1"]), dict(id="M2"), dict(id="M3"),
                           dict(id="M4", calls=["X4"]), dict(id="M5", calls=["X5"])],
                  tests=[dict(id="T1", depends_on=["M1", "M3", "M5"])],
                  outside=[dict(id="X1", needs=[dict(id="N1", kind="tool", what="runtime"),
                                                dict(id="N2", kind="secret", env="TOKEN")]),
                           dict(id="X4", needs=[dict(id="N4", kind="tool", what="unrelated")]),
                           dict(id="X5", needs=[dict(id="N5", kind="tool", what="future")])])
    current = dict(design=design, active_slice="S3", slices=[
        dict(id="S1", modules=["M1", "M4"], status="merged"),
        dict(id="S2", modules=["M2"], status="merged", depends_on=["S1"]),
        dict(id="S3", modules=["M3"], tests=["T1"], depends_on=["S2", "S5"]),
        dict(id="S5", modules=["M5"], status="queued")])
    rows = [dict(need="N1", tests=["T0", "T1"], environment=PYTHON),
            dict(need="N1", tests=["T1"], model={"file": "cached.bin"}),
            dict(need="N1", tests=["T0"], environment=NODE),
            *(dict(need=n, tests=["T1"], environment=NODE) for n in ("N2", "N4", "N5"))]
    write(tmp_path, "setup-manifest.json", json.dumps(dict(oneshot=rows)))
    (tmp_path / PYTHON).mkdir(parents=True)
    write(tmp_path, "cached.bin", "cached")

    def cached(item, fetch):
        assert not fetch
        return tmp_path / item["file"]

    monkeypatch.setattr(runtime, "model_file", cached)
    assert runtime.selected(tmp_path, current) == (rows[:2], True)
    run_spec = dict(oneshot=current, worktree=str(tmp_path))
    env = build.oneshot_needs.runtime_env(run_spec)
    assert set(json.loads(env["ONESHOT_RUNTIME_TOOLS"])) == {"N1"}
    assert json.loads(env["ONESHOT_RUNTIME_PATHS"]) == {"N1": [str(tmp_path / PYTHON), str(tmp_path / "cached.bin")]}
    assert not oneshot_slice.part(run_spec)[0].get("outside")


def test_shared_tool_paths_include_only_pinned_regression_and_active_assets(tmp_path, monkeypatch):
    design = dict(modules=[dict(id="M1"), dict(id="M2", calls=["X1"]), dict(id="M3")],
                  tests=[dict(id="T1", test_name="old"), dict(id="T2", test_name="current"),
                         dict(id="T3", test_name="future"), dict(id="T4", test_name="unpinned")],
                  outside=[dict(id="X1", needs=[dict(id="N1", kind="tool")])])
    current = dict(design=design, active_slice="S2", slices=[
        dict(id="S1", modules=["M1"], tests=["T1", "T4"], status="merged", cases=[["suite", "OLD[one]", ""]]),
        dict(id="S2", modules=["M2"], tests=["T2"], depends_on=["S1"]),
        dict(id="S3", modules=["M3"], tests=["T3"], cases=[["suite", "future", ""]])])
    rows = [dict(need="N1", tests=["T1", "T2"], environment=PYTHON),
            *(dict(need="N1", tests=[tid], model={"file": tid}) for tid in ("T1", "T2", "T3", "T4")),
            dict(need="N2", tests=["T1"], environment=NODE)]
    write(tmp_path, "setup-manifest.json", json.dumps(dict(oneshot=rows)))
    (tmp_path / PYTHON).mkdir(parents=True)
    for name in ("T1", "T2"):
        write(tmp_path, name, "cached")

    def cached(item, fetch):
        assert not fetch
        return tmp_path / item["file"]

    monkeypatch.setattr(runtime, "model_file", cached)
    assert runtime.selected(tmp_path, current) == (rows[:3], True)
    assert runtime.paths(tmp_path, current) == {"N1": [str(tmp_path / p) for p in (PYTHON, "T1", "T2")]}


def test_existing_npm_install_without_our_marker_is_preserved(world, packages):  # noqa: F811
    project(world)
    entry = {"node_modules/example": {"version": "1.0.0"}}
    write(world, "package-lock.json", json.dumps({"packages": {"": {}, **entry}}))
    write(world, "node_modules/.package-lock.json", json.dumps({"packages": entry}))
    assert not provision.matching_npm(world / NODE)
    write(world, "node_modules/example/package.json", '{"version":"1.0.0"}')
    provision.hydrate(world)
    assert (world / NODE / MARKER).exists() and all(cwd != world for cwd, _ in packages)


def test_invalid_request_can_be_repaired_without_global_install(world, packages):  # noqa: F811
    project(world)
    write(world, "setup-manifest.json", '{"oneshot":[{"need":"N1","tests":["T1"],"environment":"../.venv"}]}')
    provision.hydrate(world)
    assert not packages and not runtime.paths(world, {})
    with pytest.raises(ValueError, match="작업트리"):
        provision.requested(world, {})


def test_digest_reuse_resume_and_corrupt_download(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("HF_HOME", str(tmp_path / "hf"))
    monkeypatch.setenv("ONESHOT_MODEL_ROOTS", str(tmp_path / "existing"))
    monkeypatch.setattr(runtime.disk_guard, "MIN_FREE_BYTES", 0)
    digest = hashlib.sha256(b"model").hexdigest()
    item = dict(repo="org/name", revision="a"*40, file="weights.safetensors", bytes=5, sha256=digest)
    existing = tmp_path / "existing" / "renamed.bin"
    existing.parent.mkdir()
    existing.write_bytes(b"model")
    with patch.object(runtime, "download", side_effect=AssertionError("matching bytes must be reused")):
        assert runtime.model_file(item, True) == existing
    # A same-size rewrite can land in the same filesystem clock tick on Windows.
    original, stat = existing.stat(), Path.stat
    existing.write_bytes(b"wrong")
    monkeypatch.setattr(Path, "stat", lambda path, *a, **kw: original if path == existing else stat(path, *a, **kw))
    dest = tmp_path / "wiki-agent-models" / digest
    dest.parent.mkdir()
    partial = dest.with_suffix(".part")
    partial.write_bytes(b"mo")

    def reply(data):
        response = io.BytesIO(data)
        response.status = 206
        response.headers = {"Content-Range": "bytes 2-4/5"}
        return response

    with patch.object(runtime, "build_opener") as opener:
        request = opener.return_value.open
        request.side_effect = [reply(b"del"), reply(b"bad")]
        with ThreadPoolExecutor(2) as pool:
            assert list(pool.map(lambda _: runtime.model_file(item, True), range(2))) == [dest, dest]
        assert request.call_count == 1 and request.call_args.args[0].get_header("Range") == "bytes=2-"
        assert dest.read_bytes() == b"model" and not partial.exists()
        dest.unlink()
        partial.write_bytes(b"mo")
        with pytest.raises(ValueError, match="SHA-256"):
            runtime.model_file(item, True)
        assert not dest.exists() and not partial.exists()


def test_missing_stale_and_skeleton_environments_use_frozen_fallback(world, packages):  # noqa: F811
    tree = world
    original = project(tree)
    provision.hydrate(tree)
    npm = ["npm", "ci", "--no-audit", "--no-fund"]
    uv = ["uv", "sync", "--frozen", "--no-progress"]
    assert packages == [(tree, [*npm[:2], "--offline", *npm[2:]]), (tree, npm),
                        (tree / "worker", [*uv[:3], "--offline", uv[-1]]), (tree / "worker", uv)]
    for env, lock in ((PYTHON, "worker/uv.lock"), (NODE, "package-lock.json")):
        assert (tree / env / MARKER).read_bytes().strip() == hashlib.sha256(original[tree / lock]).hexdigest().encode()
    packages.clear()
    provision.hydrate(tree)
    assert not packages
    (tree / PYTHON / "Scripts/python.exe").unlink()
    (tree / PYTHON / "Lib/site-packages/project.py").unlink()
    write(tree, PYTHON + "/Lib/site-packages/_virtualenv.py", "skeleton")
    (tree / NODE / ".package-lock.json").unlink()
    provision.hydrate(tree)
    assert len(packages) == 4
    assert all(path.read_bytes() == content for path, content in original.items())
    assert not git(tree, "status", "--porcelain")
    write(tree, "worker/uv.lock", "updated")
    provision.hydrate(tree)
    assert len(packages) == 6 and packages[-1] == (tree / "worker", uv)


def test_discovery_prunes_generated_directories_and_requires_pairs(tmp_path):
    ignored = (".git", ".venv", "venv", "node_modules", "target", "dist", "build", "artifacts", "__pycache__",
               ".gradle", ".next", ".nuxt", ".svelte-kit", ".pytest_cache")
    for folder in (*ignored, "nested/project"):
        for name in ("pyproject.toml", "uv.lock", "package.json", "package-lock.json"):
            write(tmp_path, f"{folder}/{name}", "")
    write(tmp_path, "uv.lock", "")
    write(tmp_path, "nested/package.json", "{}")
    assert {env.relative_to(tmp_path).as_posix() for env, _ in provision.environments(provision.snapshot(tmp_path))} == {
        "nested/project/.venv", "nested/project/node_modules"}


@pytest.mark.parametrize("changed", ["setup-manifest.json", "worker/uv.lock", "unrelated.txt"])
def test_sync_drift_stops_before_fallback_even_for_an_already_dirty_file(world, changed):  # noqa: F811
    project(world)
    if changed != "unrelated.txt":
        write(world, changed, '{"local": true}' if changed == "setup-manifest.json" else "local")

    def mutate(*args):
        write(world, changed, "changed")
        return subprocess.CompletedProcess([], 1, "", "cache miss")

    with patch.object(provision, "sync", side_effect=mutate) as sync, pytest.raises(ValueError, match="Git"):
        provision.hydrate(world)
    sync.assert_called_once()
    assert not (world / NODE / MARKER).exists()


def test_install_requires_an_ignored_target_and_a_usable_runtime(world):  # noqa: F811
    write(world, "pyproject.toml", "[project]")
    write(world, "uv.lock", "locked")
    write(world, ".gitignore", "!.venv/\n")
    commit(world)
    with patch.object(provision, "sync", return_value=subprocess.CompletedProcess([], 0)) as sync:
        with pytest.raises(ValueError, match=".venv"):
            provision.hydrate(world)
        sync.assert_not_called()
        write(world, ".gitignore", ".venv/\n")
        write(world, ".venv/Scripts/python.exe", "python")
        with pytest.raises(ValueError, match=".venv"):
            provision.hydrate(world)
        sync.assert_called_once_with(world / ".venv", True)
    assert not (world / ".venv" / MARKER).exists()


def sent_build():
    with patch.object(work, "session"), patch.object(work, "begin") as begin, \
            patch.object(build.oneshot_owner_data, "begin", return_value="build"):
        SEND(REPO, "build", "build")
        begin.assert_called_once()
        release, turn = begin.call_args.args[-2:]
        try:
            return oneshot_spec.store(REPO).get()
        finally:
            turn.unsent()
            release()


@pytest.mark.parametrize("stage", ["build-front", "pr"])
def test_remeasure_keeps_the_frontend_gate_and_return_head(world, packages, stage):  # noqa: F811
    write(world, ADAPTER, '[slots]\ngate_cmd = "combined checks"')
    project(world)
    head = git(world, "rev-parse", "HEAD")
    oneshot_spec.saved(REPO, oneshot={"stage": "build", "gate": "backend checks",
                                     "evidence_return": {"stage": stage, "head": head}})
    current = sent_build()
    assert current["turn_head"] == git(world, "rev-parse", "HEAD") == head
    assert not git(world, "status", "--porcelain") and len(packages) == 4
    assert oneshot_contract.evidence_return(current, {"head": current["turn_head"], "findings": []})["stage"] == stage


@pytest.mark.parametrize("present", [True, False])
@pytest.mark.parametrize("fault", ["hash-object", "add", "commit"])
def test_failed_adapter_repair_restores_only_its_changes_and_retries(world, present, fault):  # noqa: F811
    path = world / ADAPTER
    original = b'[slots]\r\ngate_cmd = ""\r\n'
    if present:
        write(world, ADAPTER, "")
        path.write_bytes(original)
        commit(world)
    write(world, "notes.txt", "staged")
    git(world, "add", "notes.txt")
    write(world, "notes.txt", "unstaged")
    head = git(world, "rev-parse", "HEAD")
    index = git(world, "write-tree")
    real_git = provision.git

    def fail(tree, *args):
        if args[0] == fault:
            raise ValueError(fault)
        return real_git(tree, *args)

    oneshot_spec.saved(REPO, oneshot={"stage": "build", "gate": "pytest"})
    with patch.object(provision, "git", fail), patch.object(work, "session") as session:
        build.send(REPO, "build", "build")
        session.assert_not_called()
    assert fault in o()["stopped"]["detail"] and str(world) not in work._busy
    assert (path.read_bytes() == original if present else not path.exists())
    assert git(world, "write-tree") == index and git(world, "rev-parse", "HEAD") == head
    assert (world / "notes.txt").read_bytes() == b"unstaged"
    assert sent_build()["turn_head"] == git(world, "rev-parse", "HEAD") != head
    assert git(world, "diff", "--name-only", head, "HEAD") == ADAPTER


@pytest.mark.parametrize("interruption", ["edited", "committed"])
def test_failed_commit_does_not_revert_later_changes(world, interruption):  # noqa: F811
    write(world, ADAPTER, '[slots]\ngate_cmd = ""')
    head = commit(world)
    real_git = provision.git

    def interrupt(tree, *args):
        if args[0] != "commit":
            return real_git(tree, *args)
        if interruption == "edited":
            write(tree, ADAPTER, "local")
            real_git(tree, "add", "--", ADAPTER)
        else:
            real_git(tree, *args)
        raise ValueError(interruption)

    with patch.object(provision, "git", interrupt), pytest.raises(ValueError, match=interruption):
        provision.reconcile(world, "pytest", build.connect.adapter_text, commit=True)
    if interruption == "edited":
        assert git(world, "show", ":" + ADAPTER) == "local" and (world / ADAPTER).read_bytes() == b"local"
    else:
        assert git(world, "rev-parse", "HEAD") != head and not git(world, "status", "--porcelain")


def test_build_repairs_only_the_adapter_before_capturing_the_turn_head(sliced):  # noqa: F811
    tree = sliced.tree
    write(tree, "test_core.py", "def test_core(): pass")
    write(tree, ADAPTER, "")
    old = b'[slots]\r\ngate_cmd = ""\r\nlive_cmd = "serve"\r\n\r\n[release]\r\nname = "core"\r\n'
    (tree / ADAPTER).write_bytes(old)
    pins = commit(tree)
    oneshot_spec.saved(REPO, oneshot={"rescue": {"core": "S1"}})
    write(tree, "staged.py", "staged")
    git(tree, "add", "staged.py")
    write(tree, "staged.py", "unstaged")
    write(tree, "notes.txt", "mine")
    before = git(tree, "status", "--porcelain")
    with oneshot_slice.at("S1"):
        oneshot_spec.saved(REPO, oneshot={"stage": "build", "gate": "pytest", "contract": ["test_core.py"],
                                         "tests_head": pins, "built_head": pins})
        current = sent_build()
    assert current["turn_head"] == git(tree, "rev-parse", "HEAD") != pins
    assert git(tree, "show", "--format=", "--name-only", "HEAD") == ADAPTER
    assert (tree / ADAPTER).read_bytes() == old.replace(b'""', b'"pytest"')
    assert git(tree, "status", "--porcelain") == before
    assert git(tree, "show", ":staged.py") == "staged"
    assert (tree / "staged.py").read_bytes() == b"unstaged" and (tree / "notes.txt").read_bytes() == b"mine"
    assert current["tests_head"] == pins and not list(oneshot_pins.differences(tree, current))


@pytest.mark.parametrize("edit", ["broken", "staged", "unstaged"])
def test_refuse_unreadable_or_locally_edited_adapter(world, edit):  # noqa: F811
    write(world, ADAPTER, "[slots" if edit == "broken" else '[slots]\ngate_cmd = ""')
    head = commit(world)
    if edit != "broken":
        write(world, ADAPTER, '[slots]\ngate_cmd = "local"')
        if edit == "staged":
            git(world, "add", ADAPTER)
    original = (world / ADAPTER).read_bytes()
    with patch.object(work, "begin") as begin:
        oneshot_spec.saved(REPO, oneshot={"stage": "build", "gate": "pytest"})
        build.send(REPO, "build", "build")
        begin.assert_not_called()
    assert ADAPTER in o()["stopped"]["detail"] and str(world) not in work._busy
    assert git(world, "rev-parse", "HEAD") == head and (world / ADAPTER).read_bytes() == original


@pytest.mark.parametrize("stage", ["tests", "build", "build-front", "pr"])
def test_failed_sync_blocks_before_session_and_releases_the_tree(world, stage):  # noqa: F811
    write(world, ADAPTER, '[slots]\ngate_cmd = ""')
    project(world)
    oneshot_spec.saved(REPO, oneshot={"stage": stage, "working": stage, "gate": "pytest"})
    original = (world / ADAPTER).read_bytes()
    marker = world / NODE / MARKER
    write(world, NODE + "/" + MARKER, hashlib.sha256((world / "package-lock.json").read_bytes()).hexdigest())

    def failed(env, offline):
        assert str(world) in work._busy and not oneshot._lock._is_owned()
        return subprocess.CompletedProcess([], 1, "", "cache miss" if offline else "sync failed")

    with patch.object(work, "session") as session, patch.object(work, "begin") as begin, \
            patch.object(provision, "sync", side_effect=failed):
        build.send(REPO, stage, "turn")
        session.assert_not_called()
        begin.assert_not_called()
    state = o()
    assert not state["working"] and not state.get("inflight") and str(world) not in work._busy
    assert state["stopped"]["reason"] == "block" and "sync failed" in state["stopped"]["detail"]
    assert not marker.exists()
    if stage != "build":
        assert (world / ADAPTER).read_bytes() == original


def test_merge_hydrates_screen_and_cut_slice_before_handoff(sliced, packages):  # noqa: F811
    project(sliced.tree)
    unlock_screen_lane(sliced, 42)
    screen = Path(spec()["worktree"])
    second = Path(oneshot_slice.find(spec(), "S2")["worktree"])
    assert screen != second and len(packages) == 8
    for tree in (screen, second):
        assert (tree / PYTHON / MARKER).is_file() and (tree / NODE / MARKER).is_file()
        assert not git(tree, "status", "--porcelain")


def test_setup_failure_stops_each_new_lane_at_its_first_stage(sliced, packages):  # noqa: F811
    project(sliced.tree)
    failed = subprocess.CompletedProcess([], 1, "", "invalid manifest")
    with patch.object(provision, "sync", return_value=failed) as sync, patch.object(oneshot_spec, "handoff") as handoff:
        unlock_screen_lane(sliced, 43)
        handoff.assert_not_called()
        assert sync.call_count == 2
    second = oneshot_slice.find(spec(), "S2")
    for record, stage in ((o(), "split"), (second, "tests")):
        assert record["stopped"]["reason"] == "block" and "invalid manifest" in record["stopped"]["detail"]
        assert record["stage"] == record["stopped"]["state"] == stage and not record.get("working")
    assert build.screen_sync(REPO)
    assert (Path(spec()["worktree"]) / PYTHON / MARKER).is_file()
