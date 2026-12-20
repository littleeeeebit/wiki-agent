"""Maintenance cannot start a trial. Older detached checkouts still have a way back."""


import json
import subprocess

import pytest
from fastapi import HTTPException

from main import verify_main


def test_main_state_reads_refs_without_git(tmp_path, monkeypatch):
    monkeypatch.setattr(verify_main.channels, "MAINTENANCE", True)
    monkeypatch.setattr(verify_main, "main_of", lambda _: tmp_path)
    monkeypatch.setattr(verify_main, "git", lambda *_a, **_k: pytest.fail("started git"))
    gitdir = tmp_path / ".git"
    (gitdir / "refs/heads").mkdir(parents=True)
    head = gitdir / "HEAD"
    head.write_text("a" * 40, encoding="utf-8")

    def check(prefix, branch):
        current = verify_main.main_state()["main"]
        assert (current["head"], current["branch"]) == (prefix * 8, branch)

    check("a", "")
    head.write_text("ref: refs/heads/main\n", encoding="utf-8")
    loose = gitdir / "refs/heads/main"
    loose.write_text("b" * 40, encoding="utf-8")
    check("b", "main")
    loose.unlink()
    (gitdir / "packed-refs").write_text(
        "# header refs/heads/main\n^peeled refs/heads/main\n"
        + "d" * 40 + " refs/heads/main-old\n" + "e" * 40 + " refs/heads/other refs/heads/main\n"
        + "c" * 40 + "\trefs/heads/main\n", encoding="utf-8")
    check("c", "main")
    gitdir.rename(tmp_path / "shared")
    gitdir.write_text("gitdir: admin", encoding="utf-8")
    admin = tmp_path / "admin"
    admin.mkdir()
    (admin / "commondir").write_text("../shared", encoding="utf-8")
    (admin / "HEAD").write_text("ref: refs/heads/main", encoding="utf-8")
    check("c", "main")


def test_unusual_head_caches_git_timeout(tmp_path, monkeypatch):
    calls = []

    def timeout(*args, **kwargs):
        calls.append(args)
        raise subprocess.TimeoutExpired(args, 10)

    monkeypatch.setattr(verify_main, "git", timeout)
    for _ in range(2):
        assert verify_main.checkout_state(tmp_path) == ("", "")
    assert len(calls) == 1


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def commit(repo, name, text):
    (repo / name).parent.mkdir(parents=True, exist_ok=True)
    (repo / name).write_text(text, encoding="utf-8")
    git(repo, "add", name)
    git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", name)


@pytest.fixture
def pair(tmp_path):
    """A main checkout on `main` and a maintenance clone with a task worktree holding one fix commit."""
    main = tmp_path / "wiki-agent"
    main.mkdir()
    git(main, "init", "-q", "-b", "main")
    commit(main, "tool/main/verify_main.py", "the way back")
    commit(main, "app.txt", "broken")
    clone = tmp_path / "wiki-agent-maint" / "wiki-agent"
    git(tmp_path, "clone", "-q", str(main), str(clone))
    (clone / "maintenance.json").write_text(json.dumps({"main": str(main)}), encoding="utf-8")
    tree = tmp_path / "wiki-agent-maint" / "wiki-agent-worktrees" / "fix-it"
    git(clone, "worktree", "add", "-q", "-b", "fix-it", str(tree))
    commit(tree, "app.txt", "fixed")
    return main, clone, tree


def test_stale_requests_cannot_start_a_trial(pair, monkeypatch):
    main, _, _ = pair
    monkeypatch.setattr(verify_main, "WIKI", main)
    monkeypatch.setattr(verify_main.channels, "MAINTENANCE", False)
    verify_main.write(main / "raw/verify-request.json", {"task": "old"})
    assert not verify_main.main_state().get("request")
    assert {route.path for route in verify_main.router.routes if "POST" in route.methods} == {"/api/verify/main/restore"}
    with pytest.raises(HTTPException):
        verify_main.restore(main)
    assert git(main, "branch", "--show-current") == "main"


def test_only_the_recorded_legacy_trial_can_be_restored(pair):
    main, clone, tree = pair
    commit = git(tree, "rev-parse", "HEAD")
    git(main, "fetch", str(clone), "fix-it")
    verify_main.write(main / "raw/verifying.json", {"commit": commit})
    with pytest.raises(HTTPException):
        verify_main.restore(main)
    git(main, "checkout", "--detach", commit)
    assert verify_main.restore(main)["failed"] == ""
    assert git(main, "branch", "--show-current") == "main"
    assert not (main / "raw/verifying.json").exists()
    assert not (clone / "raw/verify").exists()
