"""Local staging and commit for the assigned branch. User text is never a host shell command."""

from contextlib import contextmanager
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


def _parse_git_write(segment):
    """Return normalized broker args for a `git ... add|commit` segment, None if not a write, or raise ValueError."""
    if len(segment) < 2 or segment[0].lower() not in ("git", "git.exe"):
        return None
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
    if i >= n or segment[i] not in ("add", "commit"):
        return None
    if rejected:
        raise ValueError("git add / git commit 에는 허용되지 않은 전역 옵션을 붙일 수 없습니다 — 옵션 없이 실행하세요")
    return [*kept, *segment[i:]]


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
    """Only standalone or chained add/commit invocations enter the broker. Mixing other commands fails fast."""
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
    if not any(_is_git_write(segment) for segment in segments):
        return None
    if invalid or not all(_is_git_write(segment) for segment in segments):
        raise ValueError(
            "git add / git commit 명령은 단독으로 실행하거나 git add / git commit 끼리만 ; 또는 && 로 연결해 실행하세요"
        )
    return [_parse_git_write(segment) for segment in segments]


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
