"""Step 3 of the maintenance plan: a fix is tried in the main checkout and main always comes back."""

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


def test_a_verdict_returns_main_to_main_and_reaches_the_maintenance_task(pair):
    main, clone, tree = pair
    asked = verify_main.ask(clone, "fix-it", tree, "fix-it")
    assert asked["commit"] == git(tree, "rev-parse", "HEAD")

    verify_main.start(main)

    assert git(main, "rev-parse", "HEAD") == asked["commit"]
    assert (main / "app.txt").read_text(encoding="utf-8") == "fixed"
    assert verify_main.state(main) == {"request": None, "verifying": verify_main.read(main / "raw/verifying.json")}
    assert verify_main.state(main)["verifying"]["task"] == "fix-it", "the record outlives a crash of the server"
    with pytest.raises(HTTPException, match="이미 다른 수정"):
        verify_main.ask(clone, "fix-it", tree, "fix-it")

    verify_main.judge(main, "안 됨", "  still breaks on open  ")

    assert git(main, "branch", "--show-current") == "main"
    assert (main / "app.txt").read_text(encoding="utf-8") == "broken"
    assert verify_main.state(main) == {"request": None, "verifying": None}
    [row] = verify_main.verdicts(clone, "fix-it")
    assert (row["verdict"], row["note"], row["commit"]) == ("안 됨", "still breaks on open", asked["commit"])


def test_start_refuses_a_main_checkout_that_is_off_main_or_dirty(pair):
    main, clone, tree = pair
    verify_main.ask(clone, "fix-it", tree, "fix-it")
    (main / "app.txt").write_text("edited", encoding="utf-8")
    with pytest.raises(HTTPException, match="커밋하지 않은 변경"):
        verify_main.start(main)
    git(main, "checkout", "-q", "--", "app.txt")
    git(main, "switch", "-q", "-c", "other")
    with pytest.raises(HTTPException, match="main 브랜치"):
        verify_main.start(main)
    assert not (main / "raw/verifying.json").exists()


def test_start_refuses_a_commit_without_the_way_back(pair):
    main, clone, tree = pair
    git(tree, "rm", "-q", "tool/main/verify_main.py")
    git(tree, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "older base")
    verify_main.ask(clone, "fix-it", tree, "fix-it")
    with pytest.raises(HTTPException, match="돌아올 수 없습니다"):
        verify_main.start(main)
    assert git(main, "branch", "--show-current") == "main" and not (main / "raw/verifying.json").exists()


def test_ask_refuses_uncommitted_work_in_the_task(pair):
    main, clone, tree = pair
    (tree / "app.txt").write_text("half", encoding="utf-8")
    with pytest.raises(HTTPException, match="커밋한 뒤"):
        verify_main.ask(clone, "fix-it", tree, "fix-it")
    assert not (main / "raw/verify-request.json").exists()
