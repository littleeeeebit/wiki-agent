"""Real Git checkouts recover Windows directory remnants without discarding active edits."""

import os
import stat
import subprocess
from types import SimpleNamespace

import pytest

from common import is_junction
from main import refactor, refactor_survey, specs, ui_candidates, ui_improve


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    repo, path = tmp_path / "repo", tmp_path / "wt" / "run"
    repo.mkdir()
    refactor.git(repo, "init", "-qb", "main")
    refactor.git(repo, "config", "user.name", "Test")
    refactor.git(repo, "config", "user.email", "test@example.invalid")
    refactor.git(repo, "config", "core.hooksPath", str(tmp_path / "no-hooks"))
    (repo / "tracked.txt").write_text("base\n", encoding="utf-8")
    refactor.git(repo, "add", ".")
    refactor.git(repo, "commit", "-qm", "base")
    worker = SimpleNamespace(repo=repo, rid="run-0001")
    run = {"id": worker.rid, "base": refactor.git(repo, "rev-parse", "HEAD")}
    monkeypatch.setattr(ui_candidates, "place", lambda *args: path)
    monkeypatch.setattr(ui_improve, "place", lambda *args: path)
    monkeypatch.setattr(refactor_survey, "place", lambda *args: path)
    return worker, run, path


def candidate(worker, run):
    return ui_candidates.checkout(worker, run, {"id": 1, "preset": "hierarchy"})


CHECKOUTS = [candidate, ui_improve.checkout, refactor_survey.checkout]


def shell(path):
    """Reproduce Git's missing marker and files while retaining its registration."""

    for name in (".git", "tracked.txt", "progress.txt"):
        (path / name).unlink(missing_ok=True)
    path.mkdir(parents=True, exist_ok=True)


def test_candidate_shell_recovers_the_existing_branch_and_commits(checkout, monkeypatch):
    worker, run, path = checkout
    candidate(worker, run)
    (path / "progress.txt").write_text("kept commit\n", encoding="utf-8")
    refactor.git(path, "add", ".")
    refactor.git(path, "commit", "-qm", "candidate progress")
    head = refactor.git(path, "rev-parse", "HEAD")
    shell(path)
    assert not refactor.valid_worktree(worker.repo, path)
    sh, calls = specs.sh, []

    def watched(args, *rest, **kw):
        calls.append(args)
        return sh(args, *rest, **kw)

    monkeypatch.setattr(specs, "sh", watched)
    assert candidate(worker, run) == path
    assert refactor.git(path, "rev-parse", "HEAD") == head
    assert (path / "progress.txt").read_text(encoding="utf-8") == "kept commit\n"
    assert specs.status(path).returncode == 0
    prune = calls.index(["git", "worktree", "prune"])
    add = next(i for i, args in enumerate(calls) if args[:3] == ["git", "worktree", "add"])
    assert prune < add and "-b" not in calls[add]


@pytest.mark.parametrize("make,remnant", [(make, "empty") for make in CHECKOUTS] + [
    (candidate, remnant) for remnant in ("nested", "modules", "pointer", "both")])
def test_checkouts_recover_only_known_remnants(checkout, make, remnant):
    worker, run, path = checkout
    path.mkdir(parents=True)
    if remnant == "nested":
        (path / "a" / "b").mkdir(parents=True)
    if remnant in ("modules", "both"):
        modules = path / "web" / "node_modules" / "package"
        modules.mkdir(parents=True)
        leftover = modules / "index.js"
        leftover.write_text("cached", encoding="utf-8")
        leftover.chmod(stat.S_IREAD)
    if remnant in ("pointer", "both"):
        (path / ".git").write_text("gitdir: ../missing/worktrees/run\n", encoding="utf-8")
    assert make(worker, run) == path
    assert refactor.valid_worktree(worker.repo, path)
    assert refactor.git(path, "rev-parse", "HEAD") == run["base"]
    assert specs.status(path).returncode == 0


@pytest.mark.parametrize("make,kind", [(make, "unexpected") for make in CHECKOUTS] + [
    (candidate, kind) for kind in ("file", "git-directory", "live-pointer", "bad-pointer")])
def test_checkouts_refuse_unrecognized_data_without_deleting_it(checkout, make, kind):
    worker, run, path = checkout
    path.parent.mkdir(parents=True)
    if kind == "file":
        path.write_text("keep", encoding="utf-8")
        kept = path
    else:
        path.mkdir()
        kept = path / "user.txt"
        if kind == "git-directory":
            (path / ".git").mkdir()
        elif kind == "live-pointer":
            target = path.parent / "live-gitdir"
            target.mkdir()
            (path / ".git").write_text(f"gitdir: {target}\n", encoding="utf-8")
        elif kind == "bad-pointer":
            (path / ".git").write_text("not a pointer", encoding="utf-8")
        else:
            kept.write_text("keep", encoding="utf-8")
        if kind != "unexpected":
            kept = path / ".git"
    with pytest.raises(refactor.Stop) as stop:
        make(worker, run)
    assert stop.value.reason == "worktree" and "올바른 Git 워크트리" in stop.value.detail
    assert kept.exists()
    if kept.is_file() and kind in ("file", "unexpected"):
        assert kept.read_text(encoding="utf-8") == "keep"


@pytest.mark.parametrize("make", CHECKOUTS)
def test_existing_worktree_edits_are_preserved(checkout, make):
    worker, run, path = checkout
    make(worker, run)
    (path / "tracked.txt").write_text("in progress", encoding="utf-8")
    (path / "untracked.txt").write_text("new work", encoding="utf-8")
    before = refactor.git(path, "status", "--porcelain"), (path / ".git").read_bytes()
    assert make(worker, run) == path
    assert (path / "tracked.txt").read_text(encoding="utf-8") == "in progress"
    assert before == (refactor.git(path, "status", "--porcelain"), (path / ".git").read_bytes())


@pytest.mark.parametrize("detached", [False, True])
def test_candidate_refuses_the_wrong_branch_or_detached_head(checkout, detached):
    worker, run, path = checkout
    candidate(worker, run)
    refactor.git(path, "checkout", "--detach" if detached else "-b", *([] if detached else ["wrong"]))
    with pytest.raises(refactor.Stop) as stop:
        candidate(worker, run)
    assert stop.value.reason == "worktree" and "후보 브랜치" in stop.value.detail
    assert path.is_dir()


@pytest.mark.parametrize("make,label", [(ui_improve.checkout, "진단"), (refactor_survey.checkout, "조사")])
def test_base_checkout_refuses_a_different_commit(checkout, make, label):
    worker, run, path = checkout
    make(worker, run)
    refactor.git(path, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "--allow-empty", "-qm", "other")
    with pytest.raises(refactor.Stop) as stop:
        make(worker, run)
    assert stop.value.reason == "worktree" and f"{label} 기준 커밋" in stop.value.detail


@pytest.mark.parametrize("kind", ["symlink", "broken-symlink", "junction", "linked-parent", "nested-link"])
def test_checkout_and_teardown_do_not_follow_links(checkout, tmp_path, kind):
    worker, run, path = checkout
    target = tmp_path / "target"
    target.mkdir()
    kept = target / "user.txt"
    kept.write_text("keep", encoding="utf-8")
    path.parent.mkdir()
    link = path.parent if kind == "linked-parent" else path
    if kind == "linked-parent":
        link.rmdir()
    elif kind == "nested-link":
        path.mkdir()
        link = path / "node_modules"
    if kind == "junction":
        if os.name != "nt":
            pytest.skip("Windows junctions")
        done = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True)
        assert done.returncode == 0, done.stderr
        assert is_junction(link)
    else:
        try:
            link.symlink_to(target if kind != "broken-symlink" else tmp_path / "missing", target_is_directory=True)
        except OSError as exc:
            pytest.skip(f"Symlink creation unavailable: {exc}")
    try:
        with pytest.raises(refactor.Stop) as stop:
            candidate(worker, run)
        assert stop.value.reason == "worktree"
        if kind != "nested-link":
            ui_improve.dropped(worker.repo, path)
            refactor_survey.removed(worker.repo, worker.rid)
            assert link.is_symlink() or is_junction(link)
        assert kept.read_text(encoding="utf-8") == "keep"
    finally:
        link.rmdir() if kind == "junction" else link.unlink()


def test_validity_rejects_parent_repositories_and_foreign_worktrees(checkout, tmp_path):
    worker, run, path = checkout
    child = worker.repo / "empty"
    child.mkdir()
    assert not refactor.valid_worktree(worker.repo, child)
    (child / ".git").mkdir()
    assert not refactor.valid_worktree(worker.repo, child)
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    refactor.git(foreign, "init", "-qb", "main")
    refactor.git(foreign, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "--allow-empty", "-qm", "foreign")
    refactor.git(foreign, "worktree", "add", "--detach", str(path), "HEAD")
    assert not refactor.valid_worktree(worker.repo, path)
    with pytest.raises(refactor.Stop):
        candidate(worker, run)
    assert refactor.valid_worktree(foreign, path)


@pytest.mark.parametrize("remove", [ui_improve.dropped, lambda repo, path: refactor_survey.removed(repo, "run-0001")])
@pytest.mark.parametrize("failure", [False, True])
def test_teardown_cleans_shells_and_prunes_registration(checkout, monkeypatch, remove, failure):
    worker, run, path = checkout
    candidate(worker, run)
    sh, calls = specs.sh, []

    def left_behind(args, *rest, **kw):
        calls.append(args)
        if args[:3] == ["git", "worktree", "remove"]:
            if not failure:
                shell(path)
            return subprocess.CompletedProcess(args, int(failure), "", "held" if failure else "")
        return sh(args, *rest, **kw)

    monkeypatch.setattr(specs, "sh", left_behind)
    remove(worker.repo, path)
    assert not path.exists()
    assert calls.count(["git", "worktree", "prune"]) == 2
    assert len(refactor.git(worker.repo, "worktree", "list", "--porcelain").split("worktree ")) == 2


def test_failed_cleanup_is_explicit_on_resume_and_best_effort_on_teardown(checkout, monkeypatch):
    worker, run, path = checkout
    path.mkdir(parents=True)

    def held(*args):
        raise PermissionError("open Windows handle")

    monkeypatch.setattr(refactor, "_remove_tree", held)
    with pytest.raises(refactor.Stop) as stop:
        candidate(worker, run)
    assert stop.value.reason == "worktree" and path.exists()
    ui_improve.dropped(worker.repo, path)
    refactor_survey.removed(worker.repo, worker.rid)
    assert path.exists()


def test_neither_checkout_nor_teardown_can_remove_the_repository(checkout):
    worker, run, _ = checkout
    for path in (worker.repo, worker.repo.parent):
        assert not refactor.valid_worktree(worker.repo, path)
        with pytest.raises(refactor.Stop):
            refactor.ensure_worktree(worker.repo, path, run["base"])
        ui_improve.dropped(worker.repo, path)
        refactor.remove_worktree(worker.repo, path)
    assert refactor.git(worker.repo, "rev-parse", "HEAD") == run["base"]
