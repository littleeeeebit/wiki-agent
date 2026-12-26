"""The wiki indexes the start hook rebuilds, and a receipt of what it wrote.

`tool/sync.py` rebuilds `.wiki/corpus.json` and `.wiki/graph.json` at a
session's start whenever documents are newer than the listing. Where a
repository commits them, every document push left the checkout modified, and
every review in ai-coding-wiki began with a repair turn that only committed
them. The receipt, in the checkout's own Git directory, holds the HEAD it was
written at and the hash of the exact bytes the hook wrote — never a file read
back later, which another writer may have changed meanwhile. A modification
matching it at that HEAD, or at a later one no document changed in, is the
hook's, not anybody's work; an edit after the hook, another writer or a
document commit no longer matches. Nothing here writes an index.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
from pathlib import Path

INDEXES = (".wiki/corpus.json", ".wiki/graph.json")
HARVESTED = (".wiki/decisions/", ".wiki/memory/")
STAMP = ".wiki/.sync"
HUSH_IGNORE = ".wiki/.gitignore"
HOOK_FILES = (*INDEXES, STAMP, HUSH_IGNORE)
EXTRA_UNTRACKED_IGNORED: list = []
RECEIPT = "wiki-indexes.json"
_STAMP_VALUE = re.compile(r"\d+(?:\.\d+)?")


def raw_transcript(name: str) -> bool:
    """Verbatim chat transcripts under `.wiki/memory/` are archival records, never style-linted."""
    norm = name.replace("\\", "/")
    return norm.startswith(".wiki/memory/") and norm.lower().endswith(".raw.md")


def harvested(name: str) -> bool:
    """A path belonging to the app's untracked harvested record directories."""
    norm = name.replace("\\", "/")
    return norm.startswith(HARVESTED)


def git_dir(repo: Path) -> Path | None:
    """This checkout's own Git directory; a linked worktree's `.git` is a file naming it."""
    dot = Path(repo) / ".git"
    if dot.is_dir():
        return dot
    try:
        line = dot.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not line.startswith("gitdir:"):
        return None
    found = Path(line.removeprefix("gitdir:").strip())
    return found if found.is_absolute() else (Path(repo) / found).resolve()


def _hash(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def head(repo: Path) -> str:
    done = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True,
                          encoding="utf-8", errors="replace")
    return done.stdout.strip() if not done.returncode else ""


def _receipt(where: Path | None) -> dict:
    try:
        found = json.loads((where / RECEIPT).read_text(encoding="utf-8")) if where else {}
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) and isinstance(found.get("files"), dict) else {}


def _encode(data: str | bytes) -> bytes:
    return data if isinstance(data, bytes) else data.replace("\n", os.linesep).encode("utf-8")


def record(repo: Path, written: dict[str, str | bytes], at: str) -> None:
    """After the hook wrote `written` (name -> the text it passed to
    `write_text`, or exact bytes written) at HEAD `at`, read before writing:
    the hashes of those bytes."""
    where = git_dir(repo)
    if where is None or not at:
        return
    kept = _receipt(where)
    files = dict(kept["files"]) if kept.get("head") == at else {}
    files.update({name: hashlib.sha256(_encode(text)).hexdigest()
                  for name, text in written.items() if name in HOOK_FILES})
    try:
        (where / RECEIPT).write_text(json.dumps({"head": at, "files": files}), encoding="utf-8")
    except OSError:
        pass   # no receipt: the rebuilt files count as changes, as before


def _is_index_source(path: str) -> bool:
    """Paths read by `corpus.DEFAULT_ROOTS` (`docs`, root `*.md`), `repo_graph` (`.wiki/*.md`, `.wiki/decisions/*.md`),
    or ignore rules. Nested markdown outside `docs/` and `.wiki/` never invalidates a hook index receipt."""
    low = path.replace("\\", "/").lower()
    return (
        path in INDEXES
        or low.endswith(".gitignore")
        or (low.endswith(".md") and ("/" not in low or low.startswith(("docs/", ".wiki/"))))
    )


def _same_sources(repo: Path, at: str, now: str) -> bool:
    """No commit between `at` and `now` touched a document — what both indexes
    are built from — an ignore rule, which picks the graph's decisions, or an
    index. A code-only review repair moves HEAD and nothing the hook read, so
    its output stays its own; a document commit between makes an old output a
    restore somebody chose. Case is ignored: Windows collects `GUIDE.MD` as a
    document. A tree with a submodule or a symbolic link is never compared:
    either can carry documents in from a path no diff here names."""
    if _links(repo, at) or _links(repo, now):
        return False
    done = subprocess.run(["git", "diff", "--name-only", "-z", "--no-renames", at, now],
                          cwd=repo, capture_output=True, text=True, encoding="utf-8", errors="replace")
    return not done.returncode and not any(_is_index_source(path) for path in done.stdout.split("\0") if path)


def _links(repo: Path, commit: str) -> bool:
    """`commit`'s tree holds a submodule or a symbolic link, or cannot be read."""
    done = subprocess.run(["git", "ls-tree", "-r", "-z", commit],
                          cwd=repo, capture_output=True, text=True, encoding="utf-8", errors="replace")
    return bool(done.returncode) or any(entry.startswith(("120000 ", "160000 ")) for entry in done.stdout.split("\0"))


def _tracked(repo: Path, name: str) -> bool:
    """True if `name` is tracked in git (or if git cannot tell — fail closed)."""
    try:
        done = subprocess.run(["git", "ls-files", "--error-unmatch", "--", name],
                              cwd=repo, capture_output=True, text=True, encoding="utf-8", errors="replace")
    except OSError:
        return True
    return done.returncode != 1


def rebuilt(repo: Path, name: str) -> bool:
    """`name` is an index the hook wrote, nobody changed since, at this HEAD,
    at one whose documents are this HEAD's, or untracked matching its receipt."""
    file = Path(repo) / name
    if file.is_symlink():
        return False
    found = _receipt(git_dir(repo)) if name in HOOK_FILES else {}
    digest = found.get("files", {}).get(name)
    if not digest or digest != _hash(file):
        return False
    if not _tracked(repo, name):
        return True
    at, now = found.get("head") or "", head(repo)
    return bool(at and now) and (at == now or _same_sources(repo, at, now))


def sync_stamp(repo: Path, name: str) -> bool:
    """`name` is `.wiki/.sync` holding only a numeric Unix timestamp written by `tool/sync.py`."""
    if name != STAMP:
        return False
    file = Path(repo) / name
    try:
        if file.is_symlink() or not file.is_file() or file.stat().st_size > 32:
            return False
        text = file.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return False
    return bool(_STAMP_VALUE.fullmatch(text))


def hush_ignore(repo: Path, name: str) -> bool:
    """`name` is `.wiki/.gitignore` holding only `trajectory.jsonl` written by `tool/trajectory.py:hush`."""
    if name != HUSH_IGNORE:
        return False
    file = Path(repo) / name
    try:
        if file.is_symlink() or not file.is_file() or file.stat().st_size > 64:
            return False
        text = file.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return False
    return text == "trajectory.jsonl"


def hook_file(repo: Path, name: str) -> bool:
    """`name` is a Stop-hook generated index (matching its receipt), `.wiki/.sync`, or `.wiki/.gitignore`."""
    return rebuilt(repo, name) or sync_stamp(repo, name) or hush_ignore(repo, name)


def hook_row(repo: Path, line: str) -> bool:
    """A `git status --porcelain` row (v1, or v2 with `-z`) that is only a
    hook-generated index, `.wiki/.sync` timestamp, or `.wiki/.gitignore`, not staged."""
    if line[:3] == " M ":
        return hook_file(repo, line[3:].strip('"'))
    if line[:3] == "?? ":
        return hook_file(repo, line[3:].strip('"'))
    if line.startswith("? "):
        return hook_file(repo, line[2:].strip('"'))
    fields = line.split(" ", 8)
    return line.startswith("1 .M ") and len(fields) == 9 and hook_file(repo, fields[8])


def _extra_untracked(repo: Path, name: str) -> bool:
    return any(fn(repo, name) for fn in EXTRA_UNTRACKED_IGNORED)


def ignored_row(repo: Path, line: str) -> bool:
    """A `git status --porcelain` row (v1, or v2 with `-z`) that is only an
    unstaged hook-generated file, an untracked harvested record, or a registered extra predicate."""
    if hook_row(repo, line):
        return True
    if line[:3] == "?? ":
        name = line[3:].strip('"')
        return harvested(name) or _extra_untracked(repo, name)
    if line.startswith("? "):
        name = line[2:].strip('"')
        return harvested(name) or _extra_untracked(repo, name)
    return False


def clear_hook_files(repo: Path, target: str) -> None:
    """Restore or remove unstaged hook-generated `.wiki/` files that would block a switch or merge."""
    if not target:
        return
    for name in HOOK_FILES:
        if not hook_file(repo, name):
            continue
        staged = subprocess.run(["git", "diff", "--cached", "--quiet", "--", name],
                                cwd=repo, capture_output=True, timeout=30)
        if staged.returncode != 0:
            continue
        tracked = subprocess.run(["git", "ls-files", "--error-unmatch", "--", name],
                                 cwd=repo, capture_output=True, timeout=30)
        if tracked.returncode == 0:
            subprocess.run(["git", "checkout", "--", name], cwd=repo, capture_output=True, timeout=60)
        elif subprocess.run(["git", "cat-file", "-e", f"{target}:{name}"],
                            cwd=repo, capture_output=True, timeout=30).returncode == 0:
            (Path(repo) / name).unlink(missing_ok=True)
