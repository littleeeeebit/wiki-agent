"""Codex's shell-free counterpart of Claude's Read, Glob and Grep."""

import fnmatch
import hashlib
import os
import re
import stat
import subprocess
from pathlib import Path
from common import is_junction


# A saved Codex thread keeps the tools it started with: a new tool is a new profile.
PROFILE = "repo-read-v2"
# The whole PR diff of the current round, under the worktree's git dir: never tracked, never in
# the source tree. Lines are wrapped at WRAP so every one is readable whole.
DIFF = "wiki-review/pr.diff"
WRAP = 2_000
IMAGE_BYTES = 2_500_000
IMAGE_SPEC = {"name": "repo_read_image", "description": "Inspect an image inside the granted read scope.",
              "inputSchema": {"type": "object", "properties": {"path": {"type": "string"}},
                              "required": ["path"], "additionalProperties": False}}
SPECS = []
for name, description, properties, required in (
    ("repo_read", "Read a UTF-8 text file in the repo or granted read-only reference folders, with numbered lines (not binary/image files). No shell or private files.",
     {"path": {"type": "string"}, "offset": {"type": "integer", "minimum": 1},
      "limit": {"type": "integer", "minimum": 1, "maximum": 500}}, ["path"]),
    ("repo_glob", "List tracked source paths matching a glob; * matches across directories.",
     {"pattern": {"type": "string"}}, ["pattern"]),
    ("repo_grep", "Search tracked UTF-8 source for literal text, returning path:line matches.",
     {"text": {"type": "string"}, "pattern": {"type": "string"}}, ["text"]),
    ("pr_diff", "Read the whole PR diff of this round, with numbered lines; the instruction names the lines "
     "of every file it shortened. A line starting with ~ continues the line before it.",
     {"offset": {"type": "integer", "minimum": 1}, "limit": {"type": "integer", "minimum": 1, "maximum": 500}}, []),
):
    SPECS.append({"type": "function", "name": name, "description": description,
                  "inputSchema": {"type": "object", "properties": properties,
                                  "required": required, "additionalProperties": False}})


def private(path: Path) -> bool:
    name = path.name.lower()
    return (any(p.lower() in {".git", ".codex", ".claude", ".gemini", ".agents", ".sandbox-secrets"} for p in path.parts)
            or (name.startswith(".env") and not name.endswith((".example", ".sample", ".template")))
            or name.endswith((".pem", ".key", ".p12", ".pfx"))
            or name in {"auth.json", "credentials.json", "sandbox_users.json", "id_rsa", "id_ed25519"})


def files(diff: str) -> list[str]:
    """`diff` per file. A diff line inside a hunk starts with `+`, `-`, ` ` or `\\`, never `diff --git`."""
    return [f for f in re.split(r"(?m)^(?=diff --git )", diff) if f]


def wrapped(text: str) -> list[str]:
    """`text`'s lines, a line over WRAP characters split into pieces of at most WRAP; a piece that
    continues a line starts with `~`, which no unified-diff line does."""
    out = []
    for line in text.removesuffix("\n").split("\n"):
        out.append(line[:WRAP])
        out += ["~" + line[i:i + WRAP - 1] for i in range(WRAP, len(line), WRAP - 1)]
    return out


def diff_file(repo: Path) -> Path:
    where = subprocess.run(["git", "-C", str(repo), "rev-parse", "--git-path", DIFF],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10, check=True).stdout.strip()
    return Path(where) if Path(where).is_absolute() else repo / where


def save_diff(repo: Path, diff: str) -> list[tuple[int, int]]:
    """Write `diff` where `pr_diff` reads it; each file's first and last line there."""
    lines, spans = [], []
    for f in files(diff):
        w = wrapped(f)
        spans.append((len(lines) + 1, len(lines) + len(w)))
        lines += w
    target = diff_file(repo)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8", newline="\n") as stream:
        stream.write("\n".join(lines) + "\n")
    return spans


def numbered(content: list[str], args: dict) -> str:
    start, limit = args.get("offset", 1), args.get("limit", 200)
    out = [f"{i}: {line}" for i, line in enumerate(content, 1) if start <= i < start + limit]
    out.append(f"(전체 {len(content)}줄; 다음 offset={start + limit})")
    result = "\n".join(out)
    return result if len(result) <= 60_000 else result[:60_000] + "\n(출력 제한: limit을 줄여 다시 읽어라)"


def scoped_bytes(path: Path, scopes: tuple[Path, ...], limit: int) -> bytes:
    if ".." in path.parts:
        raise ValueError("상위 경로는 읽을 수 없다")
    path = path.absolute()
    for scope in scopes:
        scope = scope.resolve(strict=True)
        if scope not in path.parents:
            continue
        relative = path.relative_to(scope)
        if private(relative):
            break
        parts = [scope.joinpath(*relative.parts[:i]) for i in range(1, len(relative.parts) + 1)]
        if any(p.is_symlink() or is_junction(p) for p in parts) or path.resolve(strict=True) != path:
            break
        with path.open("rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                break
            if os.name == "nt":
                import ctypes
                import msvcrt
                get_path = ctypes.windll.kernel32.GetFinalPathNameByHandleW
                get_path.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_ulong, ctypes.c_ulong]
                get_path.restype = ctypes.c_ulong
                buf = ctypes.create_unicode_buffer(32768)
                size = get_path(msvcrt.get_osfhandle(stream.fileno()), buf, len(buf), 0)
                if not 0 < size < len(buf) or Path(buf.value.removeprefix("\\\\?\\")) != path:
                    break
            data = stream.read(limit + 1)
        if len(data) <= limit:
            return data
        break
    raise ValueError("읽기 범위 밖이거나 안전하지 않은 파일이다")


class BinaryFileError(ValueError):
    """Raised when a text-only read tool targets binary or non-UTF-8 content."""


def _decode_utf8_lines(data: bytes) -> list[str]:
    if b"\0" in data:
        raise BinaryFileError("바이너리 파일은 repo_read로 읽을 수 없다 — 이미지는 repo_read_image를 사용하라")
    try:
        return data.decode("utf-8").splitlines()
    except UnicodeDecodeError as exc:
        raise BinaryFileError("바이너리 파일은 repo_read로 읽을 수 없다 — 이미지는 repo_read_image를 사용하라") from exc


def _inventory(root: Path, evidence: dict[str, str], workspace: bool, artifacts: Path | None = None) -> dict[str, Path]:
    def local_files(directory):
        for base, folders, names in os.walk(directory):
            here = Path(base)
            folders[:] = [d for d in folders if not private(Path(d)) and not (here / d).is_symlink()
                          and not is_junction(here / d)]
            for name in names:
                file = here / name
                if not file.is_symlink() and not private(file.relative_to(directory)):
                    yield file

    if workspace and not (root / ".git").exists():
        inventory = [p.relative_to(root).as_posix() for p in local_files(root)]
    else:
        include = ["--cached", "--others", "--exclude-standard"] if workspace else []
        inventory = subprocess.run(["git", "--no-optional-locks", "-c", "core.fsmonitor=false",
                                    "-C", str(root), "ls-files", "-z", *include],
                                   capture_output=True, timeout=10, check=True).stdout.decode("utf-8").split("\0")
    declared = {(root / name).absolute() for name in evidence}
    paths = {name: root / name for name in inventory
             if name and not private(Path(name)) and (root / name).absolute() not in declared}
    if artifacts:
        artifacts = artifacts.resolve(strict=True)
        for file in local_files(artifacts):
            if file.absolute() not in declared and not (file.is_relative_to(root) and private(file.relative_to(root))):
                paths[file.relative_to(root).as_posix() if file.is_relative_to(root) else file.as_posix()] = file
    return paths


def image(repo: Path, args: dict, evidence: dict[str, str] | None = None, *,
          workspace: bool = False, artifacts: Path | None = None, read_roots=()) -> tuple[str, bytes]:
    if not isinstance(args, dict) or set(args) != {"path"} or not isinstance(args["path"], str) or not 0 < len(args["path"]) <= 4096:
        raise ValueError("이미지 경로가 잘못됐다")
    raw = Path(args["path"])
    if ".." in raw.parts:
        raise ValueError("상위 경로는 읽을 수 없다")
    root = repo.resolve()
    resolved_roots = tuple(Path(p).resolve(strict=True) for p in read_roots)
    resolved_artifacts = artifacts.resolve(strict=True) if artifacts else None
    target = (raw if raw.is_absolute() else root / raw).absolute()
    if ".." in target.parts:
        raise ValueError("상위 경로는 읽을 수 없다")
    extra_scopes = (*resolved_roots, *((resolved_artifacts,) if resolved_artifacts else ()))
    if any(scope in target.parents for scope in extra_scopes):
        data = scoped_bytes(target, extra_scopes, IMAGE_BYTES)
    elif root in target.parents:
        evidence = evidence or {}
        paths = _inventory(root, evidence, workspace)
        if any(p.absolute() == target for p in paths.values()):
            data = scoped_bytes(target, (root,), IMAGE_BYTES)
        elif not workspace:
            pinned = next((sha for name, sha in evidence.items() if (root / name).absolute() == target), None)
            if pinned is None:
                raise ValueError("추적된 이미지 파일만 읽을 수 있다")
            data = scoped_bytes(target, (root,), IMAGE_BYTES)
            if hashlib.sha256(data).hexdigest() != pinned:
                raise ValueError("로컬 증거가 고정한 SHA-256 과 다르다")
        else:
            raise ValueError("읽기 범위 밖이거나 안전하지 않은 파일이다")
    else:
        raise ValueError("읽기 범위 밖이거나 안전하지 않은 파일이다")
    suffix = target.suffix.lower()
    if suffix == ".png" and data.startswith(b"\x89PNG\r\n\x1a\n"):
        mime = "image/png"
    elif suffix in (".jpg", ".jpeg") and data.startswith(b"\xff\xd8\xff"):
        mime = "image/jpeg"
    elif suffix == ".webp" and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        mime = "image/webp"
    else:
        raise ValueError("지원하지 않는 이미지 형식이다")
    return mime, data


def call(repo: Path, tool: str, args: dict, evidence: dict[str, str] | None = None, *,
         workspace=False, artifacts: Path | None = None, read_roots=()) -> str:
    """Only fixed git inventory and bounded file reads; no model command is executed.
    `evidence` maps the untracked local files a prerequisite review declared to their
    pinned SHA-256: `repo_read` opens exactly those too, while their bytes match."""
    spec = next((s for s in SPECS if s["name"] == tool), None)
    if spec is None or not isinstance(args, dict):
        raise ValueError("지원하지 않는 읽기 도구다")
    schema = spec["inputSchema"]
    if set(args) - schema["properties"].keys() or any(k not in args for k in schema["required"]):
        raise ValueError("읽기 도구 인수가 잘못됐다")
    for key, value in args.items():
        if schema["properties"][key]["type"] == "string":
            if not isinstance(value, str) or not value or len(value) > 4096:
                raise ValueError("검색어와 경로는 비어 있지 않은 문자열이어야 한다")
        elif type(value) is not int or not 1 <= value <= (500 if key == "limit" else 10_000_000):
            raise ValueError("줄 범위가 잘못됐다")
    root = repo.resolve()
    resolved_roots = tuple(Path(p).resolve(strict=True) for p in read_roots)
    if tool == "pr_diff":
        try:
            # Bytes, so a carriage return inside a line does not move the line numbers given.
            content = diff_file(root).read_bytes().decode("utf-8").removesuffix("\n").split("\n")
        except (OSError, subprocess.SubprocessError) as error:
            raise ValueError("이번 회차의 PR diff 가 없다") from error
        return numbered(content, args)
    if tool == "repo_read":
        target = Path(args["path"])
        target = (target if target.is_absolute() else root / target).absolute()
        if any(scope in target.parents for scope in resolved_roots):
            data = scoped_bytes(target, resolved_roots, 2_000_000)
            return numbered(_decode_utf8_lines(data), args)
    evidence = evidence or {}
    paths = _inventory(root, evidence, workspace, artifacts)
    if artifacts:
        artifacts = artifacts.resolve(strict=True)

    def lines(path: Path, pinned: str | None = None) -> list[str]:
        resolved = path.resolve()
        scope = artifacts if artifacts and path.is_relative_to(artifacts) else root
        if scope not in resolved.parents or private(resolved.relative_to(scope)) or not resolved.is_file():
            raise ValueError("리뷰 범위 밖 파일이다")
        if (workspace or artifacts) and path.absolute() != resolved:
            raise ValueError("연결된 경로는 읽을 수 없다")
        with resolved.open("rb") as stream:
            if (workspace or artifacts) and os.fstat(stream.fileno()).st_nlink != 1:
                raise ValueError("여러 경로가 공유하는 파일은 읽을 수 없다")
            data = stream.read(2_000_001)
        if len(data) > 2_000_000:
            raise ValueError("2 MB 이하 텍스트 파일만 읽을 수 있다")
        if pinned is not None and hashlib.sha256(data).hexdigest() != pinned:
            raise ValueError("로컬 증거가 고정한 SHA-256 과 다르다")
        return _decode_utf8_lines(data)

    if tool == "repo_read":
        target = Path(args["path"])
        target = (target if target.is_absolute() else root / target).absolute()
        # Match the lexical tracked path before resolving symlinks.
        path = next((p for p in paths.values() if p.absolute() == target), None)
        if path is not None:
            return numbered(lines(path), args)
        pinned = next((sha for name, sha in evidence.items() if (root / name).absolute() == target), None)
        if pinned is None:
            raise ValueError("추적된 소스 파일만 읽을 수 있다")
        return numbered(lines(target, pinned), args)
    out = []
    for name, path in sorted(paths.items()):
        if not fnmatch.fnmatchcase(name, args.get("pattern", "*")):
            continue
        if tool == "repo_glob":
            out.append(name)
        else:
            try:
                content = lines(path)
            except (OSError, UnicodeError, ValueError):
                continue
            out.extend(f"{name}:{i}: {line[:1000]}" for i, line in enumerate(content, 1) if args["text"] in line)
        if len(out) >= 200:
            return "\n".join(out[:200])[:60_000] + "\n(결과 제한: 검색 범위를 좁혀라)"
    result = "\n".join(out)
    if len(result) > 60_000:
        return result[:60_000] + "\n(출력 제한: 검색 범위를 좁혀라)"
    return result or "(결과 없음)"
