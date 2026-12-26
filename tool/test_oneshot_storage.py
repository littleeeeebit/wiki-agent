"""Disk lifecycle regressions using disposable local Git worktrees."""

import subprocess

import pytest

from common import worktree_home
from main import loop, oneshot_build as build, oneshot_spec, oneshot_storage as storage, specs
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
    build.reconcile(repo.name)
    build.reconcile(repo.name)
    assert not tree.exists() and not git(repo, "branch", "--list", "slice")
    assert not data["oneshot"][key][0]["cleanup"] and len(calls) == 1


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
