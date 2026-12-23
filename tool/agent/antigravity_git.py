"""Local staging and commit for the assigned branch. User text is never a host shell command."""

from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from common.process import background_options
from .read_tools import private


_SAFE_CONFIG = {
    "core.autocrlf": frozenset({"true", "false", "input"}),
    "core.eol": frozenset({"lf", "crlf", "native"}),
    "core.safecrlf": frozenset({"true", "false", "warn"}),
}
_SAFE_GLOBAL_FLAGS = frozenset({"--no-optional-locks", "--no-pager", "--literal-pathspecs"})
_GLOBAL_ARG_FLAGS = frozenset({"-c", "-C", "--git-dir", "--work-tree", "--config-env", "--namespace", "--super-prefix"})
_MAX_BOX_COMMITS = 100
_OID_RE = re.compile(rb"[0-9a-f]{40}|[0-9a-f]{64}")
_STAMP_RE = re.compile(rb" (-?\d+) ([+-]\d{4})$")


@dataclass(frozen=True)
class BoxState:
    ref: str | None
    head: bytes
    index: dict[tuple[str, bytes], tuple[bytes, bytes, bytes]]
    merge_head: bytes | None


@dataclass(frozen=True)
class BoxCommit:
    oid: bytes
    tree: bytes
    parents: tuple[bytes, ...]
    message: bytes
    author_date: str | None
    committer_date: str | None
    diff: bytes
    is_merge: bool


@dataclass(frozen=True)
class PreparedBox:
    commits: tuple[BoxCommit, ...]
    needed_blobs: tuple[bytes, ...]
    index_changes: bytes
    zero: bytes


def _global_args(segment):
    """Scan `git`'s global options before the subcommand: `(kept, rejected, index of the subcommand)`."""
    i, n = 1, len(segment)
    kept, rejected = [], False
    while i < n and segment[i].startswith("-"):
        tok = segment[i]
        if tok in _SAFE_GLOBAL_FLAGS:
            i += 1
        elif tok == "-c" and i + 1 < n:
            kv = segment[i + 1]
            key, sep, val = kv.partition("=")
            if sep and key.lower() in _SAFE_CONFIG and val.lower() in _SAFE_CONFIG[key.lower()]:
                kept.extend(["-c", f"{key.lower()}={val.lower()}"])
            else:
                rejected = True
            i += 2
        elif tok == "-C" and i + 1 < n:
            kept.extend(["-C", segment[i + 1]])
            i += 2
        elif tok in _GLOBAL_ARG_FLAGS and i + 1 < n:
            rejected = True
            i += 2
        else:
            rejected = True
            i += 1
    return kept, rejected, i


def _parse_git_write(segment):
    """Return normalized broker args for a `git ... add|commit` segment, None if not a write, or raise ValueError."""
    if len(segment) < 2 or segment[0].lower() not in ("git", "git.exe"):
        return None
    kept, rejected, i = _global_args(segment)
    if i >= len(segment) or segment[i] not in ("add", "commit"):
        return None
    if rejected:
        raise ValueError("git add / git commit 에는 허용되지 않은 전역 옵션을 붙일 수 없습니다 — 옵션 없이 실행하세요")
    if segment[i] == "commit" and any(arg == "--amend" or arg.startswith("--amend=") for arg in segment[i + 1:]):
        raise ValueError("기존 커밋 이력을 덮어쓰는 --amend 는 허용되지 않습니다")
    return [*kept, *segment[i:]]


def _is_fast_broker_step(parsed):
    """Whether a parsed `git ... add|commit` segment can use the fast host-only broker without PowerShell."""
    i = 0
    while i < len(parsed) and parsed[i] in ("-c", "-C"):
        i += 2
    sub = parsed[i:]
    if not sub:
        return False
    if sub[0] == "commit":
        return len(sub) == 3 and sub[1] in ("-m", "--message") and bool(sub[2].strip())
    # `add`: allow standard paths, --, -A/--all, -u/--update; leave other flags (e.g. -f, -p) to writable box/git.
    literal = False
    for arg in sub[1:]:
        if not literal and arg == "--":
            literal = True
        elif not literal and arg.startswith("-") and arg not in ("-A", "--all", "-u", "--update"):
            return False
    return len(sub) > 1


def _is_git_write(segment):
    try:
        return _parse_git_write(segment) is not None
    except ValueError:
        return True


def _tokenize(command):
    tokens = []
    n = len(command)
    i = 0
    while i < n:
        ch = command[i]
        if ch in " \t":
            i += 1
            continue
        if ch in "\r\n":
            while i < n and command[i] in "\r\n":
                i += 1
            tokens.append(("op", "\n"))
            continue
        if ch in ";&|><":
            j = i + 1
            while j < n and command[j] in ";&|><":
                j += 1
            tokens.append(("op", command[i:j]))
            i = j
            continue
        buf = []
        while i < n:
            c = command[i]
            if c in " \t\r\n;&|><":
                break
            if c in ("'", '"'):
                quote = c
                i += 1
                start = i
                while i < n and command[i] != quote:
                    i += 1
                if i >= n:
                    raise ValueError("unterminated quote")
                buf.append(command[start:i])
                i += 1
            else:
                buf.append(c)
                i += 1
        tokens.append(("word", "".join(buf)))
    return tokens


def worktree_grep(command):
    """Recognize a single quoted search with simple pathspecs. Leave shell expressions to PowerShell."""
    match = re.fullmatch(
        r"""git[ \t]+grep[ \t]+((?:(?:-[nEFiwI]|-[ABC][ \t]+[0-9]+)[ \t]+)*)"""
        r"""(?:'([^'\r\n]+)'|"([^"$`\r\n]+)")((?:[ \t]+[\w.][\w./*-]*)*)""", command.strip())
    if not match:
        return None
    flags, single, double, paths = match.groups()
    pattern = single or double
    # A bare name can be a revision (e.g. HEAD) rather than a working-tree path.
    if pattern.startswith("-") or any("/" not in path or ".." in path.split("/") for path in paths.split()):
        return None
    return [*flags.split(), "-e", pattern], paths.split()


def operation(command):
    """Return fast-path broker ops for pure simple add/commit chains, fail fast on forbidden global flags,
    or return None so mixed/rich shell commands run against the writable sandbox `box/git` and publish safely."""
    try:
        tokens = _tokenize(command)
    except ValueError:
        return None
    segments, current, invalid, expect_next = [], [], False, False
    for kind, value in tokens:
        if kind == "op":
            if value == "\n" and expect_next and not current:
                continue
            if value not in (";", "\n", "&&") or (value == "&&" and not current):
                invalid = True
            if current:
                segments.append(current)
                current = []
            expect_next = value == "&&"
            continue
        expect_next = False
        current.append(value)
    if current:
        segments.append(current)
    elif tokens and expect_next:
        invalid = True
    # Always fail fast on explicitly disallowed global flags (e.g. `-c core.hooksPath=...`, `--git-dir=...`).
    parsed = [_parse_git_write(segment) for segment in segments]
    if invalid or not segments or not all(step is not None and _is_fast_broker_step(step) for step in parsed):
        return None
    return parsed


def invoke(repo, args, *, data=None, env=None, stdin=None, stdout=None, check=True):
    child = {k: v for k, v in os.environ.items() if k.upper() in {
        "SYSTEMROOT", "WINDIR", "COMSPEC", "PATH", "PATHEXT", "USERPROFILE", "HOME", "TEMP", "TMP",
        "GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL"}}
    child.update(GIT_TERMINAL_PROMPT="0", GIT_NO_REPLACE_OBJECTS="1", GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="file")
    child.update(env or {})
    return subprocess.run([shutil.which("git"), "--no-optional-locks", "--literal-pathspecs", "-c", "core.fsmonitor=false",
                           "-c", "core.hooksPath=NUL", "-c", "maintenance.auto=false", "-c", "gc.auto=0",
                           "-C", str(repo), *args], input=data, stdin=stdin, stdout=stdout or subprocess.PIPE,
                          stderr=subprocess.PIPE, env=child, check=check, timeout=120, **background_options())


def head(repo):
    ref = invoke(repo, ["symbolic-ref", "--quiet", "HEAD"], check=False)
    if ref.returncode or not ref.stdout.startswith(b"refs/heads/"):
        raise ValueError("체크아웃된 작업 브랜치에서만 변경을 커밋할 수 있습니다")
    oid = invoke(repo, ["rev-parse", "--verify", "--quiet", "HEAD"], check=False)
    return ref.stdout.decode().strip(), oid.stdout.strip()


def signature(path):
    if not path.exists():
        return None
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").digest()


def merge_head(gitdir):
    try:
        parent = (gitdir / "MERGE_HEAD").read_bytes().strip()
    except FileNotFoundError:
        return None
    if not re.fullmatch(rb"[0-9a-f]{40}|[0-9a-f]{64}", parent):
        raise ValueError("병합 대상 커밋을 하나로 확인할 수 없습니다")
    return parent


@contextmanager
def index_lock(index):
    lock = index.with_name(index.name + ".lock")
    try:
        stream = lock.open("xb")
    except FileExistsError as exc:
        raise ValueError("다른 Git 작업이 인덱스를 사용 중입니다") from exc
    try:
        identity = os.fstat(stream.fileno())
        stream.close()
        yield lock
    finally:
        if lock.exists() and os.path.samestat(identity, lock.stat()):
            lock.unlink()


def _parse_commit(args):
    if len(args) != 3 or args[1] not in ("-m", "--message") or not args[2].strip():
        raise ValueError("커밋은 파일을 먼저 스테이징한 뒤 git commit -m 메시지로 실행하세요")
    return args[2]


def _extract_globals(step, repo, cwd):
    """Separate validated `-c` overrides and `-C` working directory from a brokered add/commit step."""
    overrides, effective_cwd, i = [], cwd, 0
    while i < len(step) and step[i] in ("-c", "-C"):
        flag, val = step[i], step[i + 1]
        if flag == "-c":
            overrides.extend(["-c", val])
        else:
            target = (effective_cwd / val).resolve()
            if not target.is_relative_to(repo) or (target != repo and private(target.relative_to(repo))):
                raise ValueError("작업 체크아웃 안의 폴더만 -C 로 지정할 수 있습니다")
            effective_cwd = target
        i += 2
    return overrides, effective_cwd, step[i:]


def _parse_add(args, repo, cwd, overrides=()):
    flags, paths = set(), []
    literal = False
    for arg in args[1:]:
        if not literal and arg == "--":
            literal = True
        elif not literal and arg.startswith("-"):
            if arg not in ("-A", "--all", "-u", "--update"):
                raise ValueError("git add에는 파일 경로, -A 또는 -u를 지정하세요")
            flags.add(arg)
        else:
            target = (cwd / arg).resolve()
            if not target.is_relative_to(repo) or private(target.relative_to(repo)):
                raise ValueError("작업 체크아웃 안의 소스 경로만 스테이징할 수 있습니다")
            paths.append(target.relative_to(repo))
    if not paths and not flags:
        raise ValueError("스테이징할 파일이나 -A를 지정하세요")
    return flags, paths, tuple(overrides)


def _apply_step(kind, parsed, repo, tree, metadata, before, baseline, permit):
    ref, old, index, original, parent = baseline

    def check():
        if head(repo) != (ref, old) or signature(index) != original or merge_head(index.parent) != parent:
            raise ValueError("준비하는 동안 Git 브랜치, 인덱스 또는 병합 대상이 변경되었습니다")

    check()
    if kind == "commit":
        message = parsed
        with index_lock(index), tempfile.TemporaryDirectory(dir=metadata.parent) as scratch:
            check()
            if original is None:
                return 1, "nothing to commit", baseline
            staged = Path(scratch) / "index"
            shutil.copyfile(index, staged)
            oid = invoke(repo, ["write-tree"], env={"GIT_INDEX_FILE": str(staged)}).stdout.strip()
            if old and not parent and oid == invoke(repo, ["rev-parse", "HEAD^{tree}"]).stdout.strip():
                return 1, "nothing to commit", baseline
            parents = ["-p", old.decode()] if old else []
            if parent:
                parents.extend(["-p", parent.decode()])
            commit = invoke(repo, ["commit-tree", "--no-gpg-sign", oid.decode(), *parents, "-F", "-"],
                            data=message.encode("utf-8")).stdout.strip().decode()
            prior = old.decode() if old else "0" * len(commit)
            def publish():
                check()
                invoke(repo, ["update-ref", "-m", "commit: " + message.splitlines()[0], ref, commit, prior])
                if parent:
                    invoke(repo, ["merge", "--quit"])
            permit(publish)
            summary = f"[{ref.removeprefix('refs/heads/')} {commit[:12]}] {message.splitlines()[0]}"
            return 0, summary, (ref, commit.encode(), index, original, None)

    flags, paths, overrides = parsed
    env = {"GIT_DIR": str(metadata), "GIT_WORK_TREE": str(tree), "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    def rows():
        listed = invoke(tree, ["ls-files", "--stage", "-z"], env=env).stdout
        return {row.partition(b"\t")[2].decode(): row for row in listed.split(b"\0") if row}
    previous = rows()
    tracked = {Path(name) for name in previous}
    visible = tracked & before.keys() if flags & {"-u", "--update"} else set(before)
    visible.update(p for p in tracked if not private(p) and not os.path.lexists(repo / p))
    files = sorted(p.as_posix() for p in visible if before.get(p, b"") is not None and
                   (not paths or any(p.is_relative_to(target) for target in paths)))
    if not files:
        return 1, "no eligible paths to stage", baseline
    selected = b"\0".join(p.encode() for p in files) + b"\0"
    invoke(tree, [*overrides, "add", "--pathspec-from-file=-", "--pathspec-file-nul"], data=selected, env=env)
    updated = rows()
    files = [p for p in files if previous.get(p) != updated.get(p)]
    if not files:
        return 0, "", baseline
    objects = sorted({updated[p].split(b" ", 2)[1] for p in files if p in updated})
    if objects:
        with tempfile.TemporaryFile(dir=metadata.parent) as pack:
            invoke(tree, ["pack-objects", "--stdout"], data=b"\n".join(objects) + b"\n", env=env, stdout=pack)
            pack.seek(0)
            invoke(repo, ["index-pack", "--stdin", "--strict"], stdin=pack)
    zero = b"0" * (len(old) if old else len(next(iter(objects), b"0" * 40)))
    changes = b"".join(updated.get(p, b"0 " + zero + b"\t" + p.encode()) + b"\0" for p in files)
    with index_lock(index) as lock, tempfile.TemporaryDirectory(dir=metadata.parent) as scratch:
        check()
        next_index = Path(scratch) / "index"
        if original is not None:
            shutil.copyfile(index, next_index)
        invoke(repo, ["update-index", "-z", "--index-info"], env={"GIT_INDEX_FILE": str(next_index)}, data=changes)
        updated_signature = signature(next_index)
        shutil.copyfile(next_index, lock)
        permit(lambda: lock.replace(index))
    return 0, "", (ref, old, index, updated_signature, parent)


def _box_env(metadata, tree):
    return {"GIT_DIR": str(metadata), "GIT_WORK_TREE": str(tree),
            "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


def _box_index_rows(metadata, tree):
    listed = invoke(tree, ["ls-files", "--stage", "-z"], env=_box_env(metadata, tree)).stdout
    rows = {}
    for row in listed.split(b"\0"):
        if not row:
            continue
        meta, sep, raw_name = row.partition(b"\t")
        if not sep:
            continue
        parts = meta.split()
        if len(parts) != 3:
            continue
        mode, oid, stage = parts
        name = raw_name.decode("utf-8", "surrogateescape")
        rows[(name, stage)] = (mode, oid, row)
    return rows


def snapshot_box(metadata, tree) -> BoxState:
    """Read the sandbox `box/git` branch, HEAD, staged index rows and MERGE_HEAD from the host."""
    env = _box_env(metadata, tree)
    ref_done = invoke(tree, ["symbolic-ref", "--quiet", "HEAD"], env=env, check=False)
    ref = (ref_done.stdout.decode("utf-8", "replace").strip()
           if ref_done.returncode == 0 and ref_done.stdout.startswith(b"refs/heads/") else None)
    oid_done = invoke(tree, ["rev-parse", "--verify", "--quiet", "HEAD"], env=env, check=False)
    oid = oid_done.stdout.strip() if oid_done.returncode == 0 else b""
    return BoxState(ref=ref, head=oid, index=_box_index_rows(metadata, tree), merge_head=merge_head(metadata))


def _check_box_path(name: str, mode: bytes | None, exclude_roots) -> None:
    if "\0" in name or name.startswith("/") or "\\" in name:
        raise ValueError(f"허용되지 않은 Git 경로입니다: {name}")
    rel = Path(name)
    if rel.is_absolute() or ".." in rel.parts or private(rel):
        raise ValueError(f"보호된 경로는 스테이징하거나 커밋할 수 없습니다: {name}")
    if any(rel == ex or ex in rel.parents for ex in exclude_roots):
        raise ValueError(f"읽기 전용 참조 폴더는 스테이징하거나 커밋할 수 없습니다: {name}")
    if mode is not None and mode not in (b"100644", b"100755"):
        raise ValueError(f"일반 파일만 스테이징하거나 커밋할 수 있습니다: {name}")


def _box_tree_map(metadata, tree, commit_oid: bytes) -> dict[str, tuple[bytes, bytes]]:
    if not commit_oid:
        return {}
    out = invoke(tree, ["ls-tree", "-r", "-z", commit_oid.decode()], env=_box_env(metadata, tree)).stdout
    entries = {}
    for row in out.split(b"\0"):
        if not row:
            continue
        meta, sep, raw_name = row.partition(b"\t")
        if not sep:
            continue
        parts = meta.split()
        if len(parts) != 3:
            continue
        mode, _kind, oid = parts
        entries[raw_name.decode("utf-8", "surrogateescape")] = (mode, oid)
    return entries


def _safe_stamp(line: bytes, time_window) -> str | None:
    if not time_window or not line:
        return None
    match = _STAMP_RE.search(line)
    if not match:
        return None
    ts = int(match.group(1))
    start, end = time_window
    if start - 5 <= ts <= end + 5:
        return f"{ts} {match.group(2).decode('ascii')}"
    return None


def _read_box_commit(metadata, tree, oid: bytes, time_window):
    if not _OID_RE.fullmatch(oid):
        raise ValueError("유효하지 않은 커밋 객체입니다")
    raw = invoke(tree, ["cat-file", "commit", oid.decode()], env=_box_env(metadata, tree)).stdout
    header, sep, message = raw.partition(b"\n\n")
    if not sep:
        raise ValueError("커밋 형식이 올바르지 않습니다")
    tree_oid, parents, author_line, committer_line = b"", [], b"", b""
    for line in header.split(b"\n"):
        if line.startswith(b"tree "):
            tree_oid = line[5:].strip()
        elif line.startswith(b"parent "):
            parents.append(line[7:].strip())
        elif line.startswith(b"author "):
            author_line = line
        elif line.startswith(b"committer "):
            committer_line = line
    if not _OID_RE.fullmatch(tree_oid) or any(not _OID_RE.fullmatch(p) for p in parents):
        raise ValueError("커밋 헤더의 객체 ID가 올바르지 않습니다")
    return (tree_oid, tuple(parents), message,
            _safe_stamp(author_line, time_window), _safe_stamp(committer_line, time_window))


def _box_commit_chain(metadata, tree, box_before: BoxState, box_after: BoxState, time_window):
    """The commits the sandbox made since `box_before`, oldest first; raises when history is rewritten."""

    raw_commits = []
    if box_after.head == box_before.head:
        return raw_commits
    if not box_after.head:
        raise ValueError("커밋 이력을 지울 수 없습니다")
    cur = box_after.head
    for _ in range(_MAX_BOX_COMMITS):
        if box_before.head and cur == box_before.head:
            break
        tree_oid, parents, message, a_date, c_date = _read_box_commit(metadata, tree, cur, time_window)
        raw_commits.append((cur, tree_oid, parents, message, a_date, c_date))
        if len(parents) == 0:
            if box_before.head:
                raise ValueError("기존 커밋 이력을 덮어쓰는 작업(--amend, reset 등)은 허용되지 않습니다")
            break
        if len(parents) == 1:
            cur = parents[0]
        elif (len(parents) == 2 and box_before.merge_head is not None
              and parents[0] == box_before.head and parents[1] == box_before.merge_head):
            cur = parents[0]
        else:
            raise ValueError("허용되지 않은 병합 커밋입니다")
    else:
        raise ValueError("한 명령에서 생성할 수 있는 커밋 수를 초과했습니다")
    raw_commits.reverse()
    if box_before.merge_head is not None:
        if not raw_commits or raw_commits[0][2] != (box_before.head, box_before.merge_head) or box_after.merge_head is not None:
            raise ValueError("진행 중인 병합 커밋의 두 부모를 모두 유지해야 합니다")
    return raw_commits


def _box_commits(raw_commits, metadata, tree, box_before: BoxState, exclude_roots, zero: bytes):
    """Each commit's tree diff against its parent for the host to replay, and the blobs those diffs name."""

    needed_blobs: set[bytes] = set()
    commits: list[BoxCommit] = []
    prev_tree = _box_tree_map(metadata, tree, box_before.head) if raw_commits else {}
    for idx, (oid, tree_oid, parents, message, a_date, c_date) in enumerate(raw_commits):
        cur_tree = _box_tree_map(metadata, tree, oid)
        diff_chunks = []
        for name in sorted(prev_tree.keys() | cur_tree.keys()):
            if prev_tree.get(name) == cur_tree.get(name):
                continue
            if name in cur_tree:
                mode, blob_oid = cur_tree[name]
                _check_box_path(name, mode, exclude_roots)
                needed_blobs.add(blob_oid)
                diff_chunks.append(mode + b" " + blob_oid + b"\t" + name.encode("utf-8", "surrogateescape") + b"\0")
            else:
                _check_box_path(name, None, exclude_roots)
                diff_chunks.append(b"0 " + zero + b"\t" + name.encode("utf-8", "surrogateescape") + b"\0")
        commits.append(BoxCommit(
            oid=oid, tree=tree_oid, parents=parents, message=message,
            author_date=a_date, committer_date=c_date, diff=b"".join(diff_chunks),
            is_merge=(idx == 0 and box_before.merge_head is not None),
        ))
        prev_tree = cur_tree
    return commits, needed_blobs


def _box_index(box_before: BoxState, box_after: BoxState, exclude_roots, zero: bytes, needed_blobs: set) -> bytes:
    """The index entries the sandbox changed for the host's index; the blobs they name join `needed_blobs`."""

    # Group index entries by path to handle multi-stage entries (merge conflicts) cleanly.
    def by_path(entries):
        grouped: dict[str, dict[bytes, tuple[bytes, bytes, bytes]]] = {}
        for (name, stage), info in entries.items():
            grouped.setdefault(name, {})[stage] = info
        return grouped

    before_by_path, after_by_path = by_path(box_before.index), by_path(box_after.index)
    index_chunks = []
    for name in sorted(before_by_path.keys() | after_by_path.keys()):
        old_stages = before_by_path.get(name, {})
        new_stages = after_by_path.get(name, {})
        if old_stages == new_stages:
            continue
        if new_stages:
            for stage, (mode, blob_oid, _row) in new_stages.items():
                if old_stages.get(stage) != (mode, blob_oid, _row):
                    _check_box_path(name, mode, exclude_roots)
                    needed_blobs.add(blob_oid)
        else:
            _check_box_path(name, None, exclude_roots)
        index_chunks.append(b"0 " + zero + b"\t" + name.encode("utf-8", "surrogateescape") + b"\0")
        for stage in sorted(new_stages):
            index_chunks.append(new_stages[stage][2] + b"\0")
    return b"".join(index_chunks)


def prepare_box(repo, metadata, tree, box_before: BoxState, box_after: BoxState, baseline,
                *, exclude_roots=(), time_window=None) -> PreparedBox | None:
    """Validate sandbox Git mutations before touching the host checkout or real Git metadata."""
    if box_after == box_before:
        return None
    if baseline is None:
        raise ValueError("체크아웃된 작업 브랜치에서만 변경을 커밋할 수 있습니다")
    ref, old, index, original, parent = baseline
    if head(repo) != (ref, old) or signature(index) != original or merge_head(index.parent) != parent:
        raise ValueError("준비하는 동안 Git 브랜치, 인덱스 또는 병합 대상이 변경되었습니다")
    if box_after.ref != box_before.ref or box_after.ref != ref:
        raise ValueError("작업 브랜치를 바꾸거나 분리된 HEAD 로 이동할 수 없습니다")
    if box_before.merge_head is None and box_after.merge_head is not None:
        raise ValueError("허용되지 않은 병합 상태 변경입니다")
    if box_before.merge_head is not None and box_after.merge_head not in (None, box_before.merge_head):
        raise ValueError("병합 대상 커밋을 바꿀 수 없습니다")
    if box_before.merge_head is not None and box_after.merge_head is None and box_after.head == box_before.head:
        raise ValueError("진행 중인 병합을 중단하지 말고 충돌을 해결해 커밋하세요")

    raw_commits = _box_commit_chain(metadata, tree, box_before, box_after, time_window)
    oid_len = len(old) if old else len(box_after.head) if box_after.head else 40
    zero = b"0" * oid_len
    commits, needed_blobs = _box_commits(raw_commits, metadata, tree, box_before, exclude_roots, zero)
    index_changes = _box_index(box_before, box_after, exclude_roots, zero, needed_blobs)
    return PreparedBox(
        commits=tuple(commits),
        needed_blobs=tuple(sorted(needed_blobs)),
        index_changes=index_changes,
        zero=zero,
    )


def publish_box(repo, metadata, tree, prepared: PreparedBox, baseline, permit) -> None:
    """Publish validated sandbox blobs, commits and index state onto the host repository atomically."""
    ref, old, index, original, parent = baseline

    def check():
        if head(repo) != (ref, old) or signature(index) != original or merge_head(index.parent) != parent:
            raise ValueError("준비하는 동안 Git 브랜치, 인덱스 또는 병합 대상이 변경되었습니다")

    check()
    if prepared.needed_blobs:
        with tempfile.TemporaryFile(dir=metadata.parent) as pack:
            invoke(tree, ["pack-objects", "--stdout"],
                   data=b"\n".join(prepared.needed_blobs) + b"\n", env=_box_env(metadata, tree), stdout=pack)
            pack.seek(0)
            invoke(repo, ["index-pack", "--stdin", "--strict"], stdin=pack)

    with index_lock(index) as lock, tempfile.TemporaryDirectory(dir=metadata.parent) as scratch:
        check()
        current_parent = old
        for i, item in enumerate(prepared.commits):
            commit_index = Path(scratch) / f"commit-{i}.index"
            c_env = {"GIT_INDEX_FILE": str(commit_index)}
            if current_parent:
                invoke(repo, ["read-tree", current_parent.decode()], env=c_env)
            if item.diff:
                invoke(repo, ["update-index", "-z", "--index-info"], env=c_env, data=item.diff)
            tree_oid = invoke(repo, ["write-tree"], env=c_env).stdout.strip()
            parents_args = ["-p", current_parent.decode()] if current_parent else []
            if item.is_merge and parent:
                parents_args.extend(["-p", parent.decode()])
            date_env = {}
            if item.author_date:
                date_env["GIT_AUTHOR_DATE"] = item.author_date
            if item.committer_date:
                date_env["GIT_COMMITTER_DATE"] = item.committer_date
            current_parent = invoke(
                repo, ["commit-tree", "--no-gpg-sign", tree_oid.decode(), *parents_args, "-F", "-"],
                data=item.message, env=date_env,
            ).stdout.strip()

        if prepared.index_changes:
            next_index = Path(scratch) / "index"
            if original is not None:
                shutil.copyfile(index, next_index)
            invoke(repo, ["update-index", "-z", "--index-info"],
                   env={"GIT_INDEX_FILE": str(next_index)}, data=prepared.index_changes)
            shutil.copyfile(next_index, lock)

        def publish_all():
            check()
            if prepared.commits:
                prior = old.decode() if old else "0" * len(current_parent)
                raw_msg = prepared.commits[-1].message.decode("utf-8", "replace").strip()
                first_line = raw_msg.splitlines()[0] if raw_msg else "commit"
                invoke(repo, ["update-ref", "-m", "commit: " + first_line, ref, current_parent.decode(), prior])
                if parent:
                    invoke(repo, ["merge", "--quit"])
            if prepared.index_changes:
                lock.replace(index)

        permit(publish_all)


def apply(operations, repo, cwd, tree, metadata, before, baseline, permit):
    steps = [operations] if operations and isinstance(operations[0], str) else operations
    parsed = []
    for step in steps:
        overrides, step_cwd, sub = _extract_globals(step, repo, cwd)
        if sub[0] == "commit":
            parsed.append(("commit", _parse_commit(sub)))
        else:
            parsed.append(("add", _parse_add(sub, repo, step_cwd, overrides)))
    outputs = []
    for kind, step_spec in parsed:
        code, out, baseline = _apply_step(kind, step_spec, repo, tree, metadata, before, baseline, permit)
        if out:
            outputs.append(out)
        if code:
            return code, "\n".join(outputs)
    return 0, "\n".join(outputs)
