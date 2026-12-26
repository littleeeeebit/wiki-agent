"""Disk lifecycle regressions using disposable local Git worktrees."""

import os
import subprocess
import time
from contextlib import ExitStack

import pytest

from common import build_cache, worktree_home
from common.file_lock import locked
from main import oneshot_worktree_env as provision
from main import loop, oneshot_build as build, oneshot_measure, oneshot_spec, oneshot_storage as storage, specs
from oneshot_fixtures import git, write
from test_worktrees import create, repo  # noqa: F401


@pytest.mark.parametrize("swap", [True, False])
def test_partial_git_removal_requires_same_directory(repo, monkeypatch, swap):  # noqa: F811
    tree = create(repo, "slice")
    real = specs.sh

    def partial(cmd, *args):
        if cmd[1:3] == ["worktree", "remove"]:
            (tree / ".git").unlink()
            if swap:
                tree.rename(tree.with_name("old"))
            write(tree, "residue", "untouched")
            return subprocess.CompletedProcess(cmd, 1, "", "Filename too long")
        return real(cmd, *args)

    monkeypatch.setattr(specs, "sh", partial)
    assert bool(build._drop_worktree(repo, {"worktree": str(tree)})) == swap
    assert (tree / "residue").exists() == swap


@pytest.mark.parametrize("key", ["slices", "fixes"])
def test_retry_merged_once(repo, monkeypatch, key):  # noqa: F811
    tree = create(repo, "slice")
    write(tree, ".wiki/decisions/2026-12-23-002-s2.md", "record")
    head = git(tree, "rev-parse", "HEAD")
    row = dict(id="s", status="merged", merge={"commit": head}, branch="slice", head=head,
               worktree=str(tree), cleanup=["locked"], resume_slice="s1" if key == "fixes" else "")
    data = {"oneshot": {key: [row]}}
    calls = []
    monkeypatch.setattr(oneshot_spec, "raw", lambda name: data)
    monkeypatch.setattr(oneshot_spec, "saved", lambda name, oneshot: data.update(oneshot=oneshot))
    monkeypatch.setattr(specs.channels, "repo_for", lambda name: repo)
    monkeypatch.setattr(build, "_forward", lambda *a: calls.append(a) or [])
    monkeypatch.setattr(build.oneshot, "WORK", None)
    monkeypatch.setattr(build.oneshot, "RUNS", repo.parent / "runs")
    root = build.oneshot.folder("spec-alias-s")
    write(root, "measure-app/data/input", "private")
    assert oneshot_measure.RUNNING is storage.RUNNING
    monkeypatch.setitem(storage.RUNNING, "alias", {"ended": False})
    build.reconcile("alias")
    assert (root / "measure-app/data/input").exists()
    storage.RUNNING["alias"]["ended"] = True
    build.reconcile("alias")
    build.reconcile("alias")
    assert not (root / "measure-app/data").exists()
    assert not tree.exists() and not git(repo, "branch", "--list", "slice")
    assert not data["oneshot"][key][0]["cleanup"] and len(calls) == 2


def test_unregistered_shell_settles_without_deleting_other_files(repo):  # noqa: F811
    tree = worktree_home(repo) / "retired"
    write(tree, "keep", "source")
    assert "못했다" in loop.cleared(repo, tree)
    (tree / "keep").unlink()
    for _ in range(2):
        assert "이미 없다" in loop.cleared(repo, tree)
        assert not tree.exists()


def test_rescue_only_ignored_caches(repo):  # noqa: F811
    tree = create(repo, "old")
    write(tree, ".gitignore", "cache/\nother/\n")
    write(tree, "cache/pyvenv.cfg", "")
    write(tree, "source/pyvenv.cfg", "")
    write(tree, "other/.package-lock.json", "")
    write(tree, "other/source.py", "tracked")
    git(tree, "add", "-f", "other/source.py")
    storage.retire_caches(specs, repo, tree)
    assert not (tree / "cache").exists()
    assert (tree / "source/pyvenv.cfg").exists() and (tree / "other/source.py").exists()

def test_cargo_handoff_is_exclusive_and_ignores_busy_targets(repo, monkeypatch):  # noqa: F811
    monkeypatch.setattr(storage, "CARGO", repo.parent / "pool")
    write(repo, "pkg/Cargo.lock", "")
    write(repo, ".gitignore", "target/\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "lock")
    first, second, third = (create(repo, name) for name in ("first", "second", "third"))
    profile = first / "pkg/target/debug"
    write(profile, ".cargo-lock", "")
    write(profile, "fresh.exe", "kept")
    with ExitStack() as stack:
        assert build_cache.held(stack, profile)
        assert build._drop_worktree(repo, {"worktree": str(first)})
        assert profile.is_dir()
    assert not build._drop_worktree(repo, {"worktree": str(first)})
    storage.handoff(specs, repo, second)
    storage.handoff(specs, repo, third)
    assert (second / "pkg/target/debug/fresh.exe").read_text() == "kept"
    assert not (third / "pkg/target").exists() and not git(second, "status", "--porcelain")


@pytest.mark.skipif(os.name != "nt", reason="Cargo pruning requires Windows handle pins")
def test_cargo_superseded_and_secondary_artifacts(tmp_path, monkeypatch):
    monkeypatch.setenv("WIKI_CARGO_DEPS_CAP", "1")
    main = tmp_path / "target/debug"
    nested = main / "more/debug"
    write(nested, "CACHEDIR.TAG", "")
    for profile in (main, nested):
        write(profile, ".cargo-lock", "")
        for key, age in (("aaaaaaaa", 9000), ("bbbbbbbb", 8000)):
            stamp = time.time() - age
            for name in (f"deps/libunit-{key}.rlib", f".fingerprint/unit-{key}/record", f"build/unit-{key}/out"):
                write(profile, name, "cache")
                os.utime(profile / name, (stamp, stamp))
    for leaf in ("app.exe", "app.dll", "app.pdb", "app.d", "deps/fresh-cccccccc.dll"):
        write(main, leaf, "current")
    with ExitStack() as stack:
        assert build_cache.held(stack, nested)
        build_cache.pruned(tmp_path)
        assert (nested / "deps/libunit-aaaaaaaa.rlib").exists()
    build_cache.pruned(tmp_path)
    assert not (nested / "deps/libunit-bbbbbbbb.rlib").exists()
    assert not (main / "deps/libunit-aaaaaaaa.rlib").exists()
    assert not (main / "build/unit-aaaaaaaa").exists()
    assert (main / ".fingerprint/unit-bbbbbbbb/record").exists()
    assert (main / "deps/libunit-bbbbbbbb.rlib").exists()
    assert all((main / name).exists() for name in ("app.exe", "app.dll", "app.pdb", "app.d", "deps/fresh-cccccccc.dll"))


def test_merged_slice_keeps_audit_evidence_and_active_data(tmp_path):
    def folder(name, read_only):
        assert read_only
        return tmp_path / name

    row = {"id": "s1", "status": "merged"}
    root = tmp_path / "spec-demo-s1"
    evidence = ["measure/1/report.json", "measure/1/chapters.json", "measure/1/clips/a", "measure/1/watch/a",
                "measure/1/listen/a", "measure/1/program-logs/out", "answer-1.txt", "refused-1.txt", "review-1.diff"]
    for name in evidence:
        write(root, name, "keep")
    for name in storage.SCRATCH:
        write(root / name, "payload", "large")
    assert storage.reclaim(folder, "demo", row, {"demo": {}}, {})
    assert storage.reclaim(folder, "demo", row, {}, {"demo": {"ended": False}})
    assert all((root / name).is_dir() for name in storage.SCRATCH)
    assert not storage.reclaim(folder, "demo", row, {}, {"demo": {"ended": True}})
    assert not storage.scratch(folder, "demo", row)
    assert all((root / name).read_text() == "keep" for name in evidence)


def test_uv_cache_only_removes_old_unlocked_orphans(tmp_path, monkeypatch):
    cache = tmp_path / "cache"
    monkeypatch.setenv("UV_CACHE_DIR", str(cache))
    for leaf in (".tmp-expired", "archive-v0", "wheels-v1"):
        write(cache, leaf, "old")
        os.utime(cache / leaf, (1, 1))
    write(cache, ".tmp-recent/item", "new")
    with locked(cache / ".lock"):
        provision.clean_uv(cache)
        assert (cache / ".tmp-expired").exists()
    settings = {}
    provision.uv_settings(tmp_path / ".venv", settings)
    assert settings["UV_LINK_MODE"] == "hardlink"
    settings["UV_LINK_MODE"] = "copy"
    provision.uv_settings(tmp_path / ".venv", settings)
    assert settings["UV_LINK_MODE"] == "copy"
    assert not (cache / ".tmp-expired").exists()
    assert all((cache / leaf).exists() for leaf in ("archive-v0", "wheels-v1", ".tmp-recent/item"))
