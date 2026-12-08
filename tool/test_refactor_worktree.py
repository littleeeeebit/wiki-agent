"""Real Git checkouts recover Windows directory remnants without discarding active edits."""

import os
import stat
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from common import is_junction
from main import refactor, refactor_survey, specs, ui_candidates, ui_improve, ui_live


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


def assert_teardown_preserves(worker, path, kept, monkeypatch):
    sh = specs.sh
    before = kept.read_bytes() if kept.is_file() and not kept.is_symlink() else None

    def watched(args, *rest, **kw):
        assert args[:3] != ["git", "worktree", "remove"], "unsafe paths must never reach Git removal"
        return sh(args, *rest, **kw)

    with monkeypatch.context() as guard:
        guard.setattr(specs, "sh", watched)
        for remove in (refactor.remove_worktree, ui_improve.dropped,
                       lambda repo, path: refactor_survey.removed(repo, worker.rid)):
            remove(worker.repo, path)
            assert kept.exists() or kept.is_symlink() or is_junction(kept)
            if before is not None:
                assert kept.read_bytes() == before


def directory_link(link, target, junction=False):
    if junction:
        if os.name != "nt":
            pytest.skip("Windows junctions")
        done = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True)
        assert done.returncode == 0, done.stderr
        assert is_junction(link)
    else:
        try:
            link.symlink_to(target, target_is_directory=True)
        except OSError as exc:
            pytest.skip(f"Symlink creation unavailable: {exc}")


def unlink_directory(link):
    if is_junction(link):
        link.rmdir()
    elif link.is_symlink():
        link.unlink()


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
def test_checkouts_refuse_unrecognized_data_without_deleting_it(checkout, make, kind, monkeypatch):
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
    assert_teardown_preserves(worker, path, kept, monkeypatch)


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


@pytest.mark.parametrize("detached,variants", [(False, None), (True, None), (False, {"items": []})])
def test_candidate_refuses_the_wrong_branch_or_detached_head(checkout, detached, variants):
    worker, run, path = checkout
    candidate(worker, run)
    refactor.git(path, "checkout", "--detach" if detached else "-b", *([] if detached else ["wrong"]))
    with pytest.raises(refactor.Stop) as stop:
        ui_candidates.checkout(worker, run, {"id": 1, "preset": "hierarchy", "variants": variants})
    assert stop.value.reason == "worktree" and "후보 브랜치" in stop.value.detail
    assert path.is_dir()


@pytest.mark.parametrize("resume", [False, True])
def test_detached_variants_resume_through_checkout_and_the_builder(checkout, tmp_path, monkeypatch, resume):
    worker, run, path = checkout
    candidate(worker, run)
    refactor.git(path, "checkout", "--detach")
    (path / "tracked.txt").write_text("previous variant\n", encoding="utf-8")
    refactor.git(path, "commit", "-qam", "previous variant")
    previous = {"k": 1, "commit": refactor.git(path, "rev-parse", "HEAD"),
                "summary": "previous variant", "label": "previous", "answers": []}
    item = {"id": 1, "preset": "hierarchy", "state": "variants", "commit": run["base"],
            "shots": {str(width): "unused.png" for width in ui_improve.SEEN},
            "variants": {"element": {"tag": "h1", "selector": "h1", "text": "Orders", "html": "<h1>Orders</h1>"},
                         "move": "bolder", "text": "", "items": [previous] if resume else [], "shown": None}}
    run.update(screens=[{"name": "Home", "path": "/", "findings": []}],
               candidates={"screens": ["Home"], "identity": "plain", "items": [item]})
    folder = tmp_path / "records"
    ui_improve.improvement.atomic(folder / "kept.json", {"Home": {str(ui_improve.KEPT_AT): {}}})
    monkeypatch.setattr(ui_improve, "folder_of", lambda *args: folder)
    monkeypatch.setattr(ui_live, "held", lambda *args: True)
    turns = []

    def asked(w, record, label, *args, **kw):
        turns.append(label)
        assert kw["where"] == path and kw["write"]
        (path / "tracked.txt").write_text(label + "\n", encoding="utf-8")
        return {"summary": label, "label": label, "answers": []}

    def note(**fields):
        run.update(fields)
        return run

    worker.note = note
    monkeypatch.setattr(ui_improve, "asked", asked)
    assert ui_candidates.checkout(worker, run, item) == path
    assert refactor.git(path, "rev-parse", "HEAD") == previous["commit"]
    result = ui_candidates.built(worker, run)
    finished = result["candidates"]["items"][0]
    assert finished["state"] == "done" and len(finished["variants"]["items"]) == 3
    assert turns == [f"variant 1.{k}" for k in range(2 if resume else 1, 4)]
    assert refactor.git(path, "rev-parse", "--abbrev-ref", "HEAD") == "HEAD"
    assert refactor.git(worker.repo, "rev-parse", ui_candidates.branch_of(worker.rid, item)) == run["base"]
    assert ui_candidates.checkout(worker, run, finished) == path   # A restarted live view reuses the detached tree.


@pytest.mark.parametrize("make,label", [(ui_improve.checkout, "진단"), (refactor_survey.checkout, "조사")])
def test_base_checkout_refuses_a_different_commit(checkout, make, label):
    worker, run, path = checkout
    make(worker, run)
    refactor.git(path, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "--allow-empty", "-qm", "other")
    with pytest.raises(refactor.Stop) as stop:
        make(worker, run)
    assert stop.value.reason == "worktree" and f"{label} 기준 커밋" in stop.value.detail


@pytest.mark.parametrize("kind", ["symlink", "broken-symlink", "junction", "linked-parent", "junction-parent",
                                 "nested-link", "nested-junction", "owned-nested-link", "owned-nested-junction"])
def test_checkout_and_teardown_do_not_follow_links(checkout, tmp_path, monkeypatch, kind):
    worker, run, path = checkout
    target = tmp_path / "target"
    target.mkdir()
    kept = target / "user.txt"
    kept.write_text("keep", encoding="utf-8")
    owned = kind.startswith("owned-")
    if owned:
        candidate(worker, run)
    else:
        path.parent.mkdir()
    parent_link = kind in ("linked-parent", "junction-parent")
    link = path.parent if parent_link else path
    if parent_link:
        link.rmdir()
    elif "nested" in kind:
        path.mkdir(exist_ok=True)
        link = path / "node_modules"
    directory_link(link, target if kind != "broken-symlink" else tmp_path / "missing", "junction" in kind)
    try:
        if owned:
            assert candidate(worker, run) == path
        else:
            with pytest.raises(refactor.Stop) as stop:
                candidate(worker, run)
            assert stop.value.reason == "worktree"
        if parent_link:
            with monkeypatch.context() as relative:
                relative.chdir(link)
                assert Path(os.path.abspath("run")).parent == link
                assert not refactor._unlinked(worker.repo, Path("run"))
                assert not refactor._worktree_location(worker.repo, Path("run"))
                with pytest.raises(refactor.Stop):
                    refactor.ensure_worktree(worker.repo, Path("run"), run["base"])
                refactor.remove_worktree(worker.repo, Path("run"))
        assert_teardown_preserves(worker, path, link, monkeypatch)
        with pytest.raises(PermissionError):
            refactor._writable(os.unlink, str(link / "user.txt"), PermissionError("linked parent"))
        assert kept.read_text(encoding="utf-8") == "keep"
    finally:
        unlink_directory(link)


def test_validity_rejects_parent_repositories_and_foreign_worktrees(checkout, tmp_path, monkeypatch):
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
    kept = path / "user.txt"
    kept.write_text("foreign work", encoding="utf-8")
    assert_teardown_preserves(worker, path, kept, monkeypatch)
    assert refactor.valid_worktree(foreign, path)


def test_cargo_handoff_cannot_move_a_junction_out_of_the_teardown_guard(checkout, tmp_path, monkeypatch):
    worker, run, path = checkout
    (worker.repo / "Cargo.lock").write_text("# lock\n", encoding="utf-8")
    refactor.git(worker.repo, "add", ".")
    refactor.git(worker.repo, "commit", "-qm", "cargo lock")
    run["base"] = refactor.git(worker.repo, "rev-parse", "HEAD")
    monkeypatch.setattr(ui_improve, "CARGO", tmp_path / "cargo")
    candidate(worker, run)
    target = tmp_path / "external"
    target.mkdir()
    (target / "user.txt").write_text("keep", encoding="utf-8")
    link = path / "target"
    directory_link(link, target, junction=True)
    try:
        assert_teardown_preserves(worker, path, link, monkeypatch)
        assert (target / "user.txt").read_text(encoding="utf-8") == "keep"
    finally:
        unlink_directory(link)
        unlink_directory(ui_improve.CARGO / worker.repo.name / "root")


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


def test_neither_checkout_nor_teardown_can_remove_the_repository_or_its_contents(checkout, monkeypatch):
    worker, run, _ = checkout
    for path in (worker.repo, worker.repo.parent, worker.repo / "subdir"):
        path.mkdir(exist_ok=True)
        kept = path / "user.txt"
        kept.write_text("keep", encoding="utf-8")
        monkeypatch.setattr(refactor_survey, "place", lambda *args: path)
        assert not refactor.valid_worktree(worker.repo, path)
        with pytest.raises(refactor.Stop):
            refactor.ensure_worktree(worker.repo, path, run["base"])
        assert_teardown_preserves(worker, path, kept, monkeypatch)
    assert refactor.git(worker.repo, "rev-parse", "HEAD") == run["base"]


@pytest.mark.parametrize("other_worktree", [False, True])
def test_a_fake_pointer_cannot_share_another_index_and_head(checkout, tmp_path, monkeypatch, other_worktree):
    worker, run, path = checkout
    target = worker.repo / ".git"
    if other_worktree:
        other = tmp_path / "other"
        refactor.git(worker.repo, "worktree", "add", "--detach", str(other), run["base"])
        target = other / refactor.git(other, "rev-parse", "--git-dir")
    path.mkdir(parents=True)
    marker = path / ".git"
    marker.write_text(f"gitdir: {target}\n", encoding="utf-8")
    assert not refactor.valid_worktree(worker.repo, path)
    with pytest.raises(refactor.Stop) as stop:
        candidate(worker, run)
    assert stop.value.reason == "worktree"
    assert_teardown_preserves(worker, path, marker, monkeypatch)
    assert refactor.git(worker.repo, "rev-parse", "HEAD") == run["base"]


def test_live_checkout_failure_cannot_delete_the_directory_it_refused(checkout, monkeypatch):
    worker, run, path = checkout
    path.mkdir(parents=True)
    kept = path / "user.txt"
    kept.write_text("keep", encoding="utf-8")
    item = {"id": 1, "preset": "hierarchy", "state": "done"}
    run["candidates"] = {"items": [item]}
    monkeypatch.setattr(ui_improve, "load", lambda *args: run)
    entry = {"state": "starting"}
    ui_live.served(entry, worker.repo, run, item)
    assert entry["state"] == "failed"
    assert kept.read_text(encoding="utf-8") == "keep"


def test_a_symlink_git_marker_is_not_a_linked_worktree(checkout, monkeypatch):
    worker, run, path = checkout
    candidate(worker, run)
    marker, pointer = path / ".git", path.parent / "pointer"
    marker.rename(pointer)
    try:
        marker.symlink_to(pointer)
    except OSError as exc:
        pytest.skip(f"Symlink creation unavailable: {exc}")
    assert not refactor.valid_worktree(worker.repo, path)
    with pytest.raises(refactor.Stop):
        candidate(worker, run)
    assert_teardown_preserves(worker, path, marker, monkeypatch)


@pytest.mark.parametrize("junction", [False, True])
def test_a_shared_symlinked_root_does_not_reject_a_valid_worktree(checkout, tmp_path, junction):
    worker, run, path = checkout
    candidate(worker, run)
    alias = tmp_path / "alias"
    directory_link(alias, tmp_path, junction)
    try:
        repo, worktree = alias / "repo", alias / "wt" / "run"
        assert refactor._unlinked(repo, worktree)
        assert refactor.valid_worktree(repo, worktree)
        assert not refactor._unlinked(repo, alias), "the path itself must always be checked"
    finally:
        unlink_directory(alias)


@pytest.mark.parametrize("legacy", [False, True])
def test_writable_cleanup_repairs_the_parent_before_retrying(tmp_path, monkeypatch, legacy):
    parent = tmp_path / "readonly"
    parent.mkdir()
    child = parent / "file"
    child.write_text("cache", encoding="utf-8")
    child.chmod(0o400)
    parent.chmod(0o500)
    chmod, calls = os.chmod, []

    def changed(path, mode):
        calls.append(Path(path))
        chmod(path, mode)

    monkeypatch.setattr(refactor.os, "chmod", changed)
    error = PermissionError("parent is read-only")
    refactor._writable(os.unlink, str(child), (PermissionError, error, None) if legacy else error)
    assert calls == [parent, child]
    assert parent.stat().st_mode & stat.S_IWUSR and not child.exists()
