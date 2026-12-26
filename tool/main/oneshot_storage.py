"""Storage operations for retired oneshot worktrees, under the caller's work lock."""

import hashlib
import os
import re
import subprocess
from pathlib import Path

from common import build_cache, within, worktree_home
from common.paths import RAW
from common.build_cache import linked
from common.tree_cleanup import remove_tree


def child(repo, tree):
    home = worktree_home(repo)
    return (tree.parent.resolve() == home and not linked(home) and not linked(tree)
            and tree.is_dir() and tree.resolve().parent == home)


def clean(specs, tree):
    status = specs.status(tree)
    return not status.returncode and not status.stdout.strip()


def checkout_issue(specs, repo, tree, row):
    if not child(repo, tree) or linked(tree / ".git") or not (tree / ".git").is_file():
        return "조각 작업트리 위치를 확인하지 못했다"
    if row.get("branch") and specs.sh(["git", "branch", "--show-current"], tree).stdout.strip() != row["branch"]:
        return "조각 작업트리 브랜치가 바뀌었다"
    if not clean(specs, tree):
        return "조각 작업트리에 변경이 있거나 상태를 확인하지 못했다"
    return ""


def remove_checkout(specs, repo, tree, row):
    pinned = tree.stat()
    if issue := checkout_issue(specs, repo, tree, row):
        return issue

    def same():
        return child(repo, tree) and os.path.samestat(pinned, tree.stat())

    args = ["git", "worktree", "remove"]
    if not same():
        return "조각 작업트리 위치가 바뀌었다"
    if not handoff(specs, repo, tree, returning=True):
        return "Cargo 빌드가 사용 중이어서 작업트리를 남긴다"
    if not same():
        return "조각 작업트리 위치가 바뀌었다"
    done = specs.sh([*args, str(tree)], repo, 120)
    if (done.returncode and "contains modified or untracked files" in done.stderr
            and same() and clean(specs, tree)):
        done = specs.sh([*args, "--force", str(tree)], repo, 120)
    if not done.returncode or not tree.exists():
        return ""
    said = done.stderr + done.stdout
    if ("Filename too long" in said or "failed to delete" in said) and same():
        remove_tree(tree)
        return ""
    return f"조각 작업트리를 지우지 못했다 — {specs.said(done)}"


def active(repo, sessions, measurements):
    running = measurements.get(repo)
    return repo in sessions or running is not None and not running.get("ended")


def branch_heads(specs, root, rows):
    if any(s.get("branch") and s.get("head") for s in rows):
        result = specs.sh(["git", "for-each-ref", "--format=%(refname) %(objectname)", "refs/heads"], root)
        if not result.returncode:
            return dict(line.split() for line in result.stdout.splitlines())
    return {}


def pending(specs, repo, rows, folder, sessions):
    merged = [s for s in rows if s.get("status") == "merged" and not s.get("working")]
    if not merged:
        return
    try:
        root = Path(specs.channels.repo_for(repo))
        refs = branch_heads(specs, root, merged)
    except (TypeError, ValueError, OSError, subprocess.SubprocessError):
        return
    for row in merged:
        tree = Path(row["worktree"]) if row.get("worktree") else None
        ref = refs.get("refs/heads/" + str(row.get("branch")))
        try:
            if tree and os.path.lexists(tree):
                if (not ref or ref == row.get("head")) and not checkout_issue(specs, root, tree, row):
                    yield row
            elif (ref and ref == row.get("head")) or (not active(repo, sessions, RUNNING) and scratch(folder, repo, row)):
                yield row
        except (OSError, subprocess.SubprocessError):
            continue


def disposable(specs, tree, folder):
    rel = folder.relative_to(tree).as_posix()
    ignored = specs.sh(["git", "check-ignore", "-q", "--", rel + "/"], tree)
    if ignored.returncode:
        return False
    files = specs.sh(["git", "--literal-pathspecs", "ls-files", "-z", "--cached", "--others",
                      "--exclude-standard", "--", rel], tree)
    return not files.returncode and not files.stdout


def retire_caches(specs, repo, tree):
    if not child(repo, tree):
        return
    for path, dirs, files in os.walk(tree):
        folder = Path(path)
        dirs[:] = [d for d in dirs if d != ".git" and not linked(folder / d)]
        if folder == tree or not {".cargo-lock", "pyvenv.cfg", ".package-lock.json"}.intersection(files):
            continue
        try:
            if disposable(specs, tree, folder) and build_cache.idle(folder):
                dirs.clear()
                remove_tree(folder)
        except (OSError, subprocess.SubprocessError):
            continue

CARGO = RAW / "oneshot-cargo"


def cargo_roots(specs, tree):
    listed = specs.sh(["git", "ls-files", "-z", "--", "Cargo.lock", "*/Cargo.lock"], tree, 60)
    if listed.returncode:
        return []
    return [Path(p).parent for p in listed.stdout.split("\0") if p]


def owned(path, base=None):
    if base is not None and linked(base):
        return None
    base = base or path.parent
    rel = path.relative_to(base)
    root = base.resolve()
    if not rel.parts or ".." in rel.parts or within(root, *rel.parts) is None:
        return None
    target = root / rel
    return target if target.resolve() == target else None


def transfer(src, dst, returning, *, tree=None, pool=None):
    src = owned(src, tree if returning else pool)
    dst = owned(dst, pool if returning else tree)
    if not src or not dst or not src.is_dir():
        return True
    if not build_cache.idle(src):
        return False
    if not dst.exists() and not linked(dst):
        dst.parent.mkdir(parents=True, exist_ok=True)
        if returning:
            build_cache.pruned(src)
        try:
            src.rename(dst)
        except OSError:
            pass  # Different volume, open handle or another owner won the rename.
    return True


def handoff(specs, repo, tree, *, returning=False):
    if not child(repo, tree):
        return False
    for rel in cargo_roots(specs, tree):
        target = tree / rel / "target"
        key = hashlib.sha256(rel.as_posix().encode()).hexdigest()
        kept = CARGO / repo.name / key
        if not disposable(specs, tree, target):
            continue
        if returning:
            if not transfer(target, kept, True, tree=tree, pool=CARGO):
                return False
        elif kept.is_dir():
            transfer(kept, target, False, tree=tree, pool=CARGO)
    return True


RUNNING: dict[str, dict] = {}   # last measurement per repository, shared with oneshot_kept
SCRATCH = ("smoke", "stage-cache", "measure-app/app", "measure-app/agent", "measure-app/looks", "measure-app/data")


def scratch(folder, repo, row):
    sid = row.get("id")
    if not isinstance(sid, str) or not re.fullmatch(r"[a-zA-Z0-9_-]+", sid) or Path(repo).name != repo:
        return []
    root = owned(folder(f"spec-{repo}-{sid}", read_only=True))
    if not root or not root.is_dir():
        return []
    return [path for name in SCRATCH if (path := owned(root / name, root)) and path.is_dir()]


def reclaim(folder, repo, row, sessions, measurements):
    targets = scratch(folder, repo, row)
    if not targets:
        return []
    if active(repo, sessions, measurements):
        return ["측정이나 개발자 점검이 끝날 때까지 조각 파일 정리 대기"]
    for path in targets:
        if not linked(path) and path.resolve() == path:
            remove_tree(path)
    return []
