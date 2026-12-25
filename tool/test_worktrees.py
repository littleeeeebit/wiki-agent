"""Worktrees an agent writes in: made beside the repo, listed, cleared safely."""

import importlib
import subprocess
import sys

import pytest

from workspace import create as make_workspace, remove, worktrees as list_workspaces


def create(repo, task):
    return make_workspace(repo, task, linked=True)


def worktrees(repo):
    return [row for row in list_workspaces(repo) if row["path"] != repo.resolve()]


def git(where, *args):
    return subprocess.run(["git", "-C", str(where), *args], check=True,
                          capture_output=True, text=True).stdout


@pytest.fixture
def repo(tmp_path, monkeypatch):
    for key in ("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME"):
        monkeypatch.setenv(key, "t")
    for key in ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"):
        monkeypatch.setenv(key, "t@example.com")
    path = tmp_path / "demo"
    path.mkdir()
    git(path, "init", "-q", "-b", "main")
    git(path, "commit", "-q", "--allow-empty", "-m", "start")
    return path


def test_create_puts_the_worktree_beside_the_repo(repo, monkeypatch):
    path = create(repo, "fix-login")
    assert path == (repo.parent / "demo-worktrees" / "fix-login").resolve()
    assert git(path, "branch", "--show-current").strip() == "fix-login"
    # nothing on it yet, so nothing would be lost
    head = git(repo, "rev-parse", "HEAD").strip()
    assert worktrees(repo) == [{"path": path, "branch": "fix-login", "head": head, "dirty": False, "merged": True}]
    (path / "a.txt").write_text("x")
    assert worktrees(repo)[0]["dirty"]
    real, calls = subprocess.run, []

    def read(args, *rest, **kwargs):
        calls.append(args)
        assert not any(arg in ("status", "merge-base", "ls-tree") for arg in args)
        return real(args, *rest, **kwargs)

    monkeypatch.setattr(subprocess, "run", read)
    assert list_workspaces(repo, details=False) == [
        {"path": repo.resolve(), "branch": "main", "head": head}, {"path": path, "branch": "fix-login", "head": head}]
    assert len(calls) == 2  # Fresh checkout identity and Git's registered worktree list.


def test_a_survey_checkout_is_not_a_task(repo):
    survey = repo.parent / "demo-worktrees" / "refactor-survey-1a2b3c4d"
    git(repo, "worktree", "add", "-q", "--detach", str(survey))
    assert worktrees(repo) == []
    create(repo, "refactor-survey-x")   # a task branch of that name is still a task
    assert [r["branch"] for r in worktrees(repo)] == ["refactor-survey-x"]


def test_create_refuses_bad_names_and_worktrees(repo):
    for name in ("Fix", "로그인", "../up", "-x", "a" * 65, ""):
        with pytest.raises(ValueError):
            create(repo, name)
    inner = create(repo, "one")
    with pytest.raises(ValueError):
        create(inner, "two")  # a worktree is not where worktrees are made
    with pytest.raises(RuntimeError):
        create(repo, "one")   # the branch exists already


def test_remove_keeps_unreviewed_work(repo):
    path = create(repo, "task")
    (path / "a.txt").write_text("x")
    with pytest.raises(ValueError):
        remove(repo, path)
    git(path, "add", "a.txt")
    git(path, "commit", "-q", "-m", "work")
    # Committed but not merged, and nothing says it was: the branch stays.
    assert "남겼다" in remove(repo, path)
    assert not path.exists()
    assert "task" in git(repo, "branch", "--list", "task")
    with pytest.raises(ValueError):
        remove(repo, repo)    # only what is under the worktrees folder


def test_a_deleted_remote_branch_is_not_a_merge(repo, tmp_path):
    """The upstream going away proves nothing: this lost a commit once."""

    remote = tmp_path / "remote.git"
    git(tmp_path, "init", "-q", "--bare", str(remote))
    git(repo, "remote", "add", "origin", str(remote))
    path = create(repo, "unmerged")
    (path / "work.txt").write_text("precious")
    git(path, "add", "work.txt")
    git(path, "commit", "-q", "-m", "work")
    git(path, "push", "-q", "-u", "origin", "unmerged")
    git(repo, "push", "-q", "origin", "--delete", "unmerged")
    git(repo, "fetch", "-q", "--prune")
    assert not worktrees(repo)[0]["merged"]
    assert "남겼다" in remove(repo, path)
    assert "unmerged" in git(repo, "branch", "--list", "unmerged")


def test_remove_deletes_a_squash_merged_branch(repo):
    path = create(repo, "squashed")
    for name in ("a.txt", "b.txt"):
        (path / name).write_text(name)
        git(path, "add", name)
        git(path, "commit", "-q", "-m", name)
    assert not worktrees(repo)[0]["merged"]
    git(repo, "merge", "-q", "--squash", "squashed")   # what a squash merge on GitHub leaves
    git(repo, "commit", "-q", "-m", "squashed (#1)")
    assert worktrees(repo)[0]["merged"]
    assert "브랜치 squashed 를 지웠다" in remove(repo, path)
    assert not git(repo, "branch", "--list", "squashed").strip()


def test_a_commit_made_after_the_check_keeps_the_branch(repo, monkeypatch):
    """An outside CLI commits between the merged check and the deletion."""

    wt = importlib.import_module("workspace.worktrees")
    path = create(repo, "late")
    real = wt._git

    def racing(where, *args):
        if args[:2] == ("worktree", "remove"):
            git(path, "commit", "-q", "--allow-empty", "-m", "late work")
        return real(where, *args)

    monkeypatch.setattr(wt, "_git", racing)
    assert worktrees(repo)[0]["merged"]
    assert "남겼다" in remove(repo, path)
    assert git(repo, "log", "-1", "--format=%s", "late").strip() == "late work"


def test_a_branch_checked_out_after_the_removal_is_kept(repo, monkeypatch):
    """`update-ref` would delete a branch the original checkout just switched to, leaving it no HEAD."""

    wt = importlib.import_module("workspace.worktrees")
    path = create(repo, "taken")
    real = wt._git

    def racing(where, *args):
        done = real(where, *args)
        if args[:2] == ("worktree", "remove") and not done.returncode:
            git(repo, "switch", "-q", "taken")
        return done

    monkeypatch.setattr(wt, "_git", racing)
    assert "남겼다" in remove(repo, path)
    assert git(repo, "rev-parse", "--abbrev-ref", "HEAD").strip() == "taken"


def test_a_squash_that_main_reverted_is_not_merged(repo):
    """The patch is in HEAD's history but not in HEAD: deleting loses it."""

    path = create(repo, "reverted")
    (path / "work.txt").write_text("precious\n")
    git(path, "add", "work.txt")
    git(path, "commit", "-q", "-m", "work")
    git(repo, "merge", "-q", "--squash", "reverted")
    git(repo, "commit", "-q", "-m", "squash")
    git(repo, "revert", "--no-edit", "HEAD")
    assert not worktrees(repo)[0]["merged"]
    assert "남겼다" in remove(repo, path)


def test_a_listing_reads_the_answer_for_a_pair_of_commits_once(repo, monkeypatch):
    # Every listing read three whole trees per worktree after each spec save.
    path = create(repo, "kept")
    (path / "work.txt").write_text("work\n")
    git(path, "add", "work.txt")
    git(path, "commit", "-q", "-m", "work")
    def shown():
        return list_workspaces(repo, kept=True)[1]["merged"]

    assert not shown()
    real, reads = subprocess.run, []
    monkeypatch.setattr(subprocess, "run", lambda args, *a, **k: reads.append("ls-tree" in args) or real(args, *a, **k))
    assert not shown() and not any(reads)
    git(repo, "merge", "-q", "--squash", "kept")
    git(repo, "commit", "-q", "-m", "squash")
    assert shown() and any(reads), "a new HEAD is a new pair, read again"


def test_a_removal_never_trusts_a_kept_answer(repo):
    # A replacement ref changes what the same ids mean; a True kept under it deleted an unmerged branch (#301 R1).
    base = git(repo, "rev-parse", "HEAD").strip()
    path = create(repo, "precious")
    (path / "only-here.txt").write_text("unmerged\n")
    git(path, "add", "only-here.txt")
    git(path, "commit", "-q", "-m", "work")
    tip = git(repo, "rev-parse", "refs/heads/precious").strip()
    empty = git(repo, "commit-tree", git(repo, "rev-parse", "HEAD^{tree}").strip(), "-p", base, "-m", "r").strip()
    git(repo, "replace", tip, empty)
    assert list_workspaces(repo, kept=True)[1]["merged"]
    git(repo, "replace", "-d", tip)
    assert "남겼다" in remove(repo, path)
    assert git(repo, "rev-parse", "refs/heads/precious").strip() == tip


def test_the_same_change_elsewhere_in_the_file_is_not_merged(repo):
    """Two identical blocks: the branch changed one, HEAD the other."""

    block = "".join(f"line {i}\n" for i in range(5)) + "old\n" + "".join(f"tail {i}\n" for i in range(5))
    (repo / "f.txt").write_text(block + "---\n" + block)
    git(repo, "add", "f.txt")
    git(repo, "commit", "-q", "-m", "blocks")
    path = create(repo, "first")
    (path / "f.txt").write_text(block.replace("old", "new") + "---\n" + block)
    git(path, "commit", "-q", "-am", "first block")
    (repo / "f.txt").write_text(block + "---\n" + block.replace("old", "new"))
    git(repo, "commit", "-q", "-am", "second block")
    assert not worktrees(repo)[0]["merged"]


def test_a_conflicted_merge_is_not_merged(repo):
    """The branch deletes a file HEAD modified. The conflicted merge keeps
    HEAD's version, so its tree equals HEAD's — only the exit code says no."""

    (repo / "f.txt").write_text("base\n")
    git(repo, "add", "f.txt")
    git(repo, "commit", "-q", "-m", "base")
    path = create(repo, "delete")
    git(path, "rm", "-q", "f.txt")
    git(path, "commit", "-q", "-m", "delete")
    (repo / "f.txt").write_text("changed\n")
    git(repo, "commit", "-q", "-am", "change")
    assert not worktrees(repo)[0]["merged"]


def test_a_merge_driver_that_drops_the_branch_is_not_merged(repo):
    """`merge=ours` makes the merge clean and equal to HEAD while throwing the
    branch's change away. Nothing a merge driver does is proof."""

    (repo / ".gitattributes").write_text("f.txt merge=ours\n")
    (repo / "f.txt").write_text("base\n")
    git(repo, "config", "merge.ours.driver", "true")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "base")
    path = create(repo, "task")
    (path / "f.txt").write_text("branch only\n")
    git(path, "commit", "-q", "-am", "branch")
    (repo / "f.txt").write_text("head only\n")
    git(repo, "commit", "-q", "-am", "head")
    assert not worktrees(repo)[0]["merged"]


def test_a_rename_counts_the_old_path_too(repo):
    """The branch renamed a→b. HEAD copied a→b but kept a: the removal of a is
    the branch's alone, and rename detection would hide it."""

    (repo / "a.txt").write_text("same\n")
    git(repo, "add", "a.txt")
    git(repo, "commit", "-q", "-m", "a")
    path = create(repo, "rename")
    git(path, "mv", "a.txt", "b.txt")
    git(path, "commit", "-q", "-m", "rename")
    (repo / "b.txt").write_text("same\n")
    git(repo, "add", "b.txt")
    git(repo, "commit", "-q", "-m", "copy")
    assert not worktrees(repo)[0]["merged"]


def test_a_submodule_pointer_hidden_by_config_is_not_merged(repo):
    """`diff.ignoreSubmodules=all` makes porcelain `git diff` skip gitlinks."""

    path = create(repo, "sub")
    head = git(repo, "rev-parse", "HEAD").strip()
    git(path, "update-index", "--add", "--cacheinfo", f"160000,{head},sub")
    git(path, "commit", "-q", "-m", "submodule pointer")
    git(repo, "config", "diff.ignoreSubmodules", "all")
    assert not worktrees(repo)[0]["merged"]


def test_a_submodule_pointer_hidden_by_gitmodules_is_not_merged(repo):
    """`ignore = all` in `.gitmodules` hides a gitlink from `diff-tree` too."""

    (repo / ".gitmodules").write_text('[submodule "sub"]\n\tpath = sub\n\turl = ./sub\n\tignore = all\n')
    git(repo, "add", ".gitmodules")
    git(repo, "commit", "-q", "-m", "gitmodules")
    path = create(repo, "sub")
    head = git(repo, "rev-parse", "HEAD").strip()
    git(path, "update-index", "--add", "--cacheinfo", f"160000,{head},sub")
    git(path, "commit", "-q", "-m", "submodule pointer")
    assert not worktrees(repo)[0]["merged"]


def test_a_mode_change_alone_is_work(repo):
    (repo / "run.sh").write_text("echo hi\n")
    git(repo, "add", "run.sh")
    git(repo, "commit", "-q", "-m", "script")
    path = create(repo, "exec")
    git(path, "update-index", "--chmod=+x", "run.sh")
    git(path, "commit", "-q", "-m", "executable")
    assert not worktrees(repo)[0]["merged"]


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows locks a process's current directory")
def test_a_folder_held_by_a_shell_still_loses_its_branch(repo):
    """The app's terminal sat in the worktree being cleared. Git forgot the
    worktree, failed to delete the folder, and the branch was left with nothing
    on the screen to clear it — the same task name could not be made again."""

    path = create(repo, "held")
    holder = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], cwd=path)
    try:
        said = remove(repo, path)
    finally:
        holder.kill()
        holder.wait()
    assert not worktrees(repo)
    assert not git(repo, "branch", "--list", "held").strip()
    assert "남았다" in said


def test_worktrees_ignore_hook_metadata_and_untracked_harvested_records(repo, monkeypatch):
    from common import indexes

    (repo / ".wiki").mkdir()
    (repo / ".wiki/.sync").write_text("1700000000", encoding="utf-8")
    (repo / ".wiki/corpus.json").write_text('{"docs": []}\n', encoding="utf-8")
    git(repo, "add", "-f", ".wiki/.sync", ".wiki/corpus.json")
    git(repo, "commit", "-qm", "seed wiki")

    # create(linked=False, base=...) clears conflicting unstaged hook files while keeping user edits.
    base = git(repo, "rev-parse", "HEAD").strip()
    other = create(repo, "advance")
    (other / ".wiki/.sync").write_text("1700000100", encoding="utf-8")
    git(other, "add", "-f", ".wiki/.sync")
    git(other, "commit", "-qm", "advance sync")
    advanced = git(other, "rev-parse", "HEAD").strip()
    remove(repo, other)

    (repo / ".wiki/.sync").write_text("1700000200", encoding="utf-8")
    (repo / ".wiki/.gitignore").write_text("trajectory.jsonl\n", encoding="utf-8")
    (repo / ".wiki/decisions").mkdir()
    (repo / ".wiki/decisions/2026-12-25-001-note.md").write_text("# Note\n", encoding="utf-8")
    (repo / "wip.txt").write_text("keep me\n", encoding="utf-8")
    make_workspace(repo, "branch-from-advanced", linked=False, base=advanced)
    assert git(repo, "rev-parse", "HEAD").strip() == advanced
    assert (repo / "wip.txt").read_text(encoding="utf-8") == "keep me\n"
    (repo / "wip.txt").unlink()

    # adopt() succeeds with hook metadata and untracked harvested records, and still refuses real edits.
    branch = git(repo, "branch", "--show-current").strip()
    (repo / ".wiki/.sync").write_text("1700000300", encoding="utf-8")
    (repo / ".wiki/.gitignore").write_text("trajectory.jsonl\n", encoding="utf-8")
    (repo / ".wiki/decisions/2026-12-25-002-note.md").write_text("# Note 2\n", encoding="utf-8")
    worktrees_mod = importlib.import_module("workspace.worktrees")
    real_git = worktrees_mod._git
    monkeypatch.setattr(worktrees_mod, "_git", lambda r, *a: subprocess.CompletedProcess(a, 0, "", "")
                        if a[:1] == ("fetch",) else real_git(r, *a))
    adopted = worktrees_mod.adopt(repo, branch, advanced)
    assert adopted == repo.resolve()
    (repo / "real.txt").write_text("dirty\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="커밋하지 않은 변경"):
        worktrees_mod.adopt(repo, branch, advanced)
    (repo / "real.txt").unlink()

    # worktrees() reports clean and remove() deletes a tree holding only hook + harvested files.
    tree = create(repo, "hook-only")
    (tree / ".wiki/.sync").write_text("1700000400", encoding="utf-8")
    (tree / ".wiki/.gitignore").write_text("trajectory.jsonl\n", encoding="utf-8")
    (tree / ".wiki/decisions").mkdir()
    (tree / ".wiki/decisions/2026-12-25-003-note.md").write_text("# Note 3\n", encoding="utf-8")
    at = indexes.head(tree)
    indexes.record(tree, {indexes.INDEXES[0]: '{"docs": ["hook"]}\n'}, at)
    (tree / ".wiki/corpus.json").write_text('{"docs": ["hook"]}\n', encoding="utf-8")
    row = next(r for r in worktrees(repo) if r["path"] == tree.resolve())
    assert not row["dirty"]
    assert "지웠다" in remove(repo, tree)
    assert not tree.exists()
    assert base != advanced
