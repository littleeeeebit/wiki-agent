"""Storage operations for retired oneshot worktrees, under the caller's work lock."""

import hashlib
import os
import subprocess
from pathlib import Path

from common import build_cache, worktree_home
from common.paths import RAW
from common.build_cache import linked
from common.tree_cleanup import remove_tree


def child(repo, tree):
    home = worktree_home(repo)
    return (tree.parent == home and not linked(home) and not linked(tree)
            and tree.is_dir() and tree.resolve().parent == home)


def clean(specs, tree):
    status = specs.status(tree)
    return not status.returncode and not status.stdout.strip()


def remove_checkout(specs, repo, tree, row):
    if not child(repo, tree) or linked(tree / ".git") or not (tree / ".git").is_file():
        return "조각 작업트리 위치를 확인하지 못했다"
    pinned = tree.stat()
    if row.get("branch") and specs.sh(["git", "branch", "--show-current"], tree).stdout.strip() != row["branch"]:
        return "조각 작업트리 브랜치가 바뀌었다"
    if not clean(specs, tree):
        return "조각 작업트리에 변경이 있거나 상태를 확인하지 못했다"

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


def pending(specs, repo, rows):
    merged = [s for s in rows if s.get("status") == "merged" and not s.get("working")]
    if not merged:
        return
    refs = {}
    if any(s.get("branch") and s.get("head") for s in merged):
        try:
            root = Path(specs.channels.repo_for(repo))
            result = specs.sh(["git", "for-each-ref", "--format=%(refname) %(objectname)", "refs/heads"], root)
            if not result.returncode:
                refs = dict(line.split() for line in result.stdout.splitlines())
        except (TypeError, ValueError, OSError, subprocess.SubprocessError):
            pass
    for row in merged:
        if (row.get("cleanup") or row.get("worktree") and Path(row["worktree"]).exists()
                or row.get("head") and refs.get("refs/heads/" + str(row.get("branch"))) == row["head"]):
            yield row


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


def transfer(src, dst, returning):
    if not src.is_dir() or linked(src) or src.resolve() != src.absolute() or dst.resolve() != dst.absolute():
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
            if not transfer(target, kept, True):
                return False
        elif kept.is_dir():
            transfer(kept, target, False)
    return True
