"""Task branches in the selected checkout, plus explicitly isolated review trees.

Implementation tasks reuse the repository directory. Linked worktrees remain
available for independent reviewers and for tasks created by older versions.
"""

from __future__ import annotations

import hashlib
import re
import subprocess
from pathlib import Path

from common import indexes, worktree_home

from common.build_cache import linked

from .sessions import checkout

# A task name is both a branch and a directory. Lowercase ASCII only: a Korean
# directory name in a path has broken `subprocess` decoding on this machine.
TASK = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")


def base_branch(repo: Path, base: str) -> str:
    """A checkout-local base ref when the real base is open in a sibling."""
    key = hashlib.sha256(str(repo.resolve()).encode("utf-8")).hexdigest()[:12]
    return f"wiki-base/{key}/{base}"


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=60)


def _dirty_rows(path: Path, *extra: str) -> list[str] | None:
    done = _git(path, "-c", "core.quotepath=off", "status", "--porcelain", "--untracked-files=all", *extra)
    if done.returncode:
        return None
    return [line for line in done.stdout.splitlines() if not indexes.ignored_row(path, line)]


def _main(repo: Path) -> Path:
    """The original checkout, or `ValueError`. A worktree made inside a worktree
    would put its folder beside the wrong directory."""

    top, common, _ = checkout(Path(repo))
    if not top or top != common or Path(top) != Path(repo).resolve():
        raise ValueError(f"원본 체크아웃이 아니다: {repo}")
    return Path(top)


def create(repo: Path, task: str, *, linked: bool = False, base: str = "") -> Path:
    """Create a task branch in the selected checkout; linked checkouts are explicit."""

    top, _, _ = checkout(Path(repo))
    if not top or Path(top) != Path(repo).resolve():
        raise ValueError(f"저장소 루트가 아니다: {repo}")
    repo = Path(top)
    if not TASK.fullmatch(task):
        raise ValueError(f"작업 이름은 소문자·숫자·- 만, 64자까지: {task!r}")
    if not linked:
        clean = _git(repo, "status", "--porcelain")
        if clean.returncode:
            raise RuntimeError(clean.stderr.strip() or "현재 변경을 확인하지 못했다")
        # Git carries compatible edits into the new task and refuses a switch
        # that would overwrite them. Never commit or stash the person's work.
        if base:
            indexes.clear_hook_files(repo, base)
        done = _git(repo, "switch", "-c", task, *([base] if base else []))
        if done.returncode:
            raise RuntimeError(done.stderr.strip() or f"git switch 실패: {task}")
        return repo
    repo = _main(repo)
    path = worktree_home(repo) / task
    done = _git(repo, "worktree", "add", "-b", task, str(path), *([base] if base else []))
    if done.returncode:
        raise RuntimeError(done.stderr.strip() or f"git worktree add 실패: {task}")
    return path


def folder_for(branch: str) -> str:
    """A branch name as a task name: lowercase, anything else `-`. Empty when
    nothing usable is left."""

    name = re.sub(r"-{2,}", "-", re.sub(r"[^a-z0-9-]+", "-", branch.lower())).strip("-")[:64].rstrip("-")
    return name if TASK.fullmatch(name) else ""


def holder(repo: Path, branch: str) -> Path | None:
    """The worktree that has `branch` checked out, wherever it lives."""

    path = None
    for line in _git(repo, "worktree", "list", "--porcelain").stdout.splitlines():
        if line.startswith("worktree "):
            path = Path(line[9:]).resolve()
        elif line == f"branch refs/heads/{branch}":
            return path
    return None


def adopt(repo: Path, branch: str, oid: str, detached: bool = False) -> Path:
    """A worktree on a pull request's existing branch, standing on `oid`.

    `create` starts a new branch from HEAD, and a review cell there would read
    code other than the pull request's. Here the branch is fetched and checked
    out as it is; the folder takes the branch's name in task shape.

    A local branch of that name is common — a pull request opened by hand
    leaves one behind. At `oid` it is used; anywhere else it is refused, not
    moved: it may hold commits that exist nowhere else. A branch made here
    that does not land on `oid` is taken away again, worktree and all.
    A detached external review uses `oid` without touching a local branch.
    """

    repo = Path(repo).resolve()
    task = folder_for(branch)
    if not task or not re.fullmatch(r"[0-9a-f]{40}", oid):
        raise ValueError(f"받을 수 없는 브랜치다: {branch!r}")
    fetched = _git(repo, "fetch", "origin", f"+refs/heads/{branch}:refs/remotes/origin/{branch}")
    if fetched.returncode:
        raise RuntimeError(fetched.stderr.strip() or f"git fetch 실패: {branch}")
    path = worktree_home(repo) / task
    local = _git(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}").stdout.strip()
    if local and local != oid and not detached:
        raise RuntimeError(f"로컬 `{branch}` 가 PR 머리와 다르다 — 로컬 {local[:12]}, PR {oid[:12]}")
    if not detached and _git(repo, "branch", "--show-current").stdout.strip() == branch:
        rows = _dirty_rows(repo)
        if rows is None or rows:
            raise RuntimeError("PR 브랜치에 커밋하지 않은 변경이 있다. 변경을 보존한 채 리뷰를 기다린다")
        if _git(repo, "rev-parse", "HEAD").stdout.strip() != oid:
            raise RuntimeError("체크아웃의 커밋이 PR 머리와 다르다")
        return repo
    repo = _main(repo)
    held = holder(repo, branch) if local and not detached else None
    if held is not None and held != path.resolve():
        # Another checkout holds it — an Orca workspace that published the PR (rfg_rag #75) — so
        # `worktree add` refuses. Clean and at the head, it lets go on that commit; its files stay.
        # Untracked and submodule changes count whatever the person's `status` settings hide.
        rows = _dirty_rows(held, "--ignore-submodules=none")
        if rows is None or rows or _git(held, "rev-parse", "HEAD").stdout.strip() != oid:
            raise RuntimeError(f"`{branch}` 가 다른 작업트리 {held} 에 열려 있고, 커밋하지 않은 변경이 있거나 PR 머리와 다르다")
        freed = _git(held, "switch", "--detach")
        if freed.returncode:
            raise RuntimeError(freed.stderr.strip() or f"{held} 에서 `{branch}` 를 내려놓지 못했다")
    args = ["worktree", "add", "--detach", str(path), oid] if detached else \
        ["worktree", "add", str(path), branch] if local else \
        ["worktree", "add", "--track", "-b", branch, str(path), f"origin/{branch}"]
    done = _git(repo, *args)
    if done.returncode:
        raise RuntimeError(done.stderr.strip() or f"git worktree add 실패: {branch}")
    head = _git(path, "rev-parse", "HEAD").stdout.strip()
    if head != oid:
        if detached or not local:
            _git(repo, "worktree", "remove", "--force", str(path))
            if not detached:
                _git(repo, "branch", "-D", branch)
        raise RuntimeError(f"받은 작업트리가 PR 머리에 서지 않았다 — {head[:12]}, PR {oid[:12]}")
    return path


def _tree(repo: Path, rev: str) -> dict[bytes, bytes] | None:
    """Every entry of a commit's tree: path -> mode and object id. `None` if git fails.

    Read, not diffed. Every way git has of diffing reads some setting that
    can hide a path — `diff.renames`, `diff.ignoreSubmodules`,
    `submodule.<name>.ignore`, `ignore = all` in `.gitmodules` — and each of
    those hid a change the branch alone held. `ls-tree` lists every entry,
    gitlinks included, and no setting filters it.
    """

    done = subprocess.run(["git", "-C", str(repo), "ls-tree", "-r", "-z", rev],
                          capture_output=True, timeout=60)
    if done.returncode:
        return None
    entries = {}
    for line in done.stdout.split(b"\0"):
        if line:
            meta, path = line.split(b"\t", 1)
            mode, _, oid = meta.split(b" ")
            entries[path] = mode + b" " + oid
    return entries


def merged(repo: Path, branch: str, *, kept: bool = False, against: str = "HEAD") -> bool:
    """Would deleting `branch` lose anything the original checkout's HEAD lacks?

    True when every path the branch changed since its merge base holds, in
    HEAD right now, exactly the branch's version — the same mode and object,
    or absent in both. A squash merge — how this repository merges — passes,
    as does a merge or a branch with no changes of its own.

    Three trees read and compared here, nothing asked of git beyond listing
    them. Every earlier reading deleted a commit that existed nowhere else,
    because each let git decide what counts as a change:

    - the upstream being gone: a remote branch can be deleted unmerged
    - `git cherry`: finds the patch in HEAD's history after HEAD reverted it
    - reversing the diff onto HEAD: `git apply` matches the same lines at
      another place in the file
    - merging into HEAD (`merge-tree`): a merge driver such as `merge=ours`
      drops the branch's side cleanly, and a modify/delete conflict keeps
      HEAD's version
    - diffing (`git diff`, then `diff-tree`): settings hide submodule
      pointers, and rename detection folds away the removal of the old path

    Unsure is `False` — HEAD not yet pulled, or HEAD having changed one of
    those files again since: a kept branch costs a line in a listing; a wrong
    `True` costs work. `against` replaces HEAD where the checkout deliberately
    stays behind the merge (the maintenance clone, `loop.local_pruned`).
    """

    if not branch:
        return False
    done = _git(repo, "rev-parse", against, f"refs/heads/{branch}")
    oids = done.stdout.split()
    if done.returncode or len(oids) != 2:
        return False
    key = (str(repo), *oids)
    if kept and key in _merges:
        return _merges[key]
    base = _git(repo, "merge-base", *oids).stdout.strip()
    if not base:
        return False
    old, ours, head = _tree(repo, base), _tree(repo, oids[1]), _tree(repo, oids[0])
    if old is None or ours is None or head is None:
        return False   # a failed read is not kept: asked again next time
    _merges[key] = all(head.get(path) == ours.get(path)
                       for path in old.keys() | ours.keys() if old.get(path) != ours.get(path))
    return _merges[key]


# A screen's listing (`kept`) reuses the answer for a pair of commit ids: it read three whole trees per
# worktree after each spec save. A deletion never does: replacement refs or grafts can change what the same
# ids mean, and a stale True deleted an unmerged branch (#301 round 1). ponytail: unbounded, one entry per
# (HEAD, branch) pair seen.
_merges: dict[tuple[str, str, str], bool] = {}


def worktrees(repo: Path, *, details: bool = True, kept: bool = False) -> list[dict]:
    """The selected checkout and legacy task trees; enrich only for status consumers. `kept` lets a
    display reuse `merged` answers; anything that deletes on `merged` leaves it off."""

    top, _, _ = checkout(Path(repo))
    if not top or Path(top) != Path(repo).resolve():
        raise ValueError(f"저장소 루트가 아니다: {repo}")
    repo = Path(top)
    root = worktree_home(repo)
    rows, row = [], {}
    for line in [*_git(repo, "worktree", "list", "--porcelain").stdout.splitlines(), ""]:
        if line.startswith("worktree "):
            row = {"path": Path(line[9:]).resolve(), "branch": "", "head": ""}
        elif line.startswith("HEAD "):
            row["head"] = line[5:]
        elif line.startswith("branch "):
            row["branch"] = line[7:].removeprefix("refs/heads/")
        elif not line and row:
            # A refactoring survey's detached read-only checkout (`refactor_survey.place`) is no task: listed,
            # the rail offered it as one with no model, and a message there ran on the CLI default.
            survey = not row["branch"] and row["path"].name.startswith("refactor-survey-")
            if row["path"] == repo or row["path"].parent == root and not survey:
                if details:
                    dirty = _dirty_rows(row["path"])
                    row["dirty"] = dirty is None or bool(dirty)
                    row["merged"] = row["path"] != repo and merged(repo, row["branch"], kept=kept)
                rows.append(row)
            row = {}
    return rows


def _remove_tree(repo: Path, path: Path, force: bool):
    done = _git(repo, "worktree", "remove", *(["--force"] if force else []), str(path))
    if (done.returncode and not force and "contains modified or untracked files" in (done.stderr or "")
            and _dirty_rows(path) == []):
        return _git(repo, "worktree", "remove", "--force", str(path))
    return done


def _settled(repo, path):
    home = worktree_home(repo)
    if path.parent != home or linked(home) or linked(path):
        return False
    if _git(repo, "worktree", "prune").returncode:
        return False
    trees = _git(repo, "worktree", "list", "--porcelain", "-z")
    paths = [Path(line[9:]).resolve() for line in trees.stdout.split("\0") if line.startswith("worktree ")]
    if trees.returncode or repo not in paths or path.resolve() in paths:
        return False
    if path.exists():
        if not path.is_dir() or any(path.iterdir()):
            return False
        path.rmdir()
    return True


def _registered(repo, path):
    if linked(path) or linked(worktree_home(repo)):
        raise ValueError(f"연결된 작업트리다: {path}")
    row = next((r for r in worktrees(repo) if r["path"] == Path(path).resolve()), None)
    if (row is None or not Path(path).exists()) and _settled(repo, Path(path)):
        return None
    if row is None:
        raise ValueError(f"{worktree_home(repo)} 아래 작업트리가 아니다: {path}")
    return row


def remove(repo: Path, path: Path, force: bool = False, *, keep_branch: bool = False) -> str:
    """Remove one worktree made here, then its branch. Returns what happened.

    A dirty worktree is refused: that is work nobody has looked at — unless
    `force`, a person's explicit delete, which drops it. The branch goes only
    when `merged` says its work is in HEAD — `-D`, since git itself does not
    recognise a squash merge. Otherwise it stays, `force` or not.
    `keep_branch` delegates ref deletion to the caller's expected-head guard.
    """

    if Path(path).resolve() == Path(repo).resolve():
        raise ValueError("원본 저장소는 삭제하지 않는다. 작업 브랜치는 Git에서 관리해라")
    repo = _main(repo)
    row = _registered(repo, Path(path))
    if row is None:
        return "작업트리는 이미 없다"
    if row["dirty"] and not force:
        raise ValueError(f"커밋하지 않은 변경이 있다: {path}")
    done = _remove_tree(repo, row["path"], force)
    left = ""
    if done.returncode:
        # On Windows a process whose current directory is in there — a shell,
        # an editor — keeps the folder. Git has already forgotten the worktree
        # by then, so stopping here strands the branch where nothing lists it.
        if any(r["path"] == row["path"] for r in worktrees(repo)):
            raise RuntimeError(done.stderr.strip() or f"git worktree remove 실패: {path}")
        left = f" 폴더는 다른 프로세스가 쥐고 있어 남았다: {row['path']}"
    if not row["branch"] or keep_branch:
        return "작업트리를 지웠다" + left
    if not row["merged"]:
        return f"작업트리를 지웠다. 브랜치 {row['branch']} 는 머지되지 않아 남겼다" + left
    # Only the commit `merged` judged, and never a branch a checkout stands on
    # now: `update-ref` skips the refusal `branch -D` makes for that.
    trees = _git(repo, "worktree", "list", "--porcelain")
    if trees.returncode or f"branch refs/heads/{row['branch']}" in trees.stdout.splitlines():
        return f"작업트리를 지웠다. 브랜치 {row['branch']} 는 다른 체크아웃이 쓰고 있어 남겼다" + left
    done = _git(repo, "update-ref", "-d", f"refs/heads/{row['branch']}", row["head"])
    if done.returncode:
        return f"작업트리를 지웠다. 브랜치 {row['branch']} 는 확인 뒤 바뀌어 남겼다" + left
    _git(repo, "config", "--remove-section", f"branch.{row['branch']}")
    return f"작업트리와 브랜치 {row['branch']} 를 지웠다" + left
