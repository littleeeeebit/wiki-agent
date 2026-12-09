"""Text edits performed by the app for one Windows role and one approved file version."""

from contextlib import contextmanager, ExitStack
from ctypes import wintypes as w
import hashlib
import ntpath
import os
from pathlib import Path
import stat
import subprocess
import tempfile

from .antigravity_windows import Windows
from .read_tools import private
from common.process import background_options


GRANTS = {"repo_write": "Write", "repo_edit": "Edit"}
FIELDS = {"repo_write": ("file_path", "content"), "repo_edit": ("file_path", "old_string", "new_string")}
SPECS = [{"name": name, "description": description, "inputSchema": {
    "type": "object", "properties": {key: {"type": "string"} for key in FIELDS[name]},
    "required": list(FIELDS[name]), "additionalProperties": False}} for name, description in (
        ("repo_write", "Create or replace one UTF-8 file in the assigned writable directory."),
        ("repo_edit", "Replace one unique literal text occurrence in a UTF-8 file in the assigned writable directory."))]


def granted(data):
    return {name for name, tool in GRANTS.items() if tool in data["tools"] and (data["write"] or data["verification"])}


class Change:
    def __init__(self, data, name, args):
        if (os.name != "nt" or name not in granted(data) or not isinstance(args, dict)
                or set(args) != set(FIELDS[name]) or any(not isinstance(v, str) or "\0" in v for v in args.values())):
            raise ValueError("파일 작업 권한 또는 인수가 올바르지 않습니다")
        self.win = Windows()
        self.repo = Path(data["repo"])
        self.verification = bool(data["verification"])
        self.root = Path(data["verification"]) if self.verification else self.repo
        path = Path(args["file_path"])
        self.path = path if path.is_absolute() else self.root / path
        if (not self.root.is_absolute() or self.path.drive.startswith("\\") or not self.path.is_relative_to(self.root)
                or self.path == self.root or (self.verification and self.repo.is_relative_to(self.root))):
            raise ValueError("할당된 쓰기 폴더 밖입니다")
        rel = self.path.relative_to(self.root)
        if (private(rel) or any(p in ("..", ".") or ntpath.isreserved(p) or p.casefold() in {".agents", ".gemini"}
                                for p in rel.parts) or self.path.resolve() != self.path):
            raise ValueError("보호되거나 다른 위치로 연결된 파일입니다")
        read_roots = tuple(Path(p).resolve() for p in data.get("read_roots", ()))
        resolved = self.path.resolve()
        if any(self.path == r or self.path.is_relative_to(r) or resolved == r or resolved.is_relative_to(r)
               for r in read_roots):
            raise ValueError("읽기 전용 참조 폴더는 수정할 수 없습니다")
        self.name, self.args = name, args
        with self._state() as (stamp, original, _):
            self.stamp = stamp
            if name == "repo_edit":
                old = args["old_string"]
                if original is None or not old or original.count(old) != 1:
                    raise ValueError("바꿀 원문이 파일에서 정확히 한 번 일치해야 합니다")
                text = original.replace(old, args["new_string"], 1)
            else:
                text = args["content"]
            self.content = text.removeprefix("\ufeff").encode("utf-8")
            if len(self.content) > 2_000_000:
                raise ValueError("편집 결과가 2 MB를 초과합니다")

    @contextmanager
    def _state(self):
        import msvcrt
        if self.verification and self.path.is_relative_to(self.repo):
            rel = self.path.relative_to(self.repo).as_posix()
            result = subprocess.run(["git", "--no-optional-locks", "-c", "core.fsmonitor=false", "-C", str(self.repo),
                                     "--literal-pathspecs", "ls-files", "-z", "--", rel],
                                    capture_output=True, check=True, timeout=10, **background_options())
            if result.stdout or private(Path(rel)) or any(
                    (p / ".git").exists() for p in self.path.parents if p != self.repo and p.is_relative_to(self.repo)):
                raise ValueError("검증 역할은 추적된 소스 파일을 변경할 수 없습니다")
        with ExitStack() as stack:
            directory = self.root
            parent_id = None
            for parent in reversed(self.path.parents):
                try:
                    pin = stack.enter_context(self.win.handle(parent, access=0x80000000, share=3))
                except FileNotFoundError:
                    if not parent.is_relative_to(self.root) or parent == self.root:
                        raise
                    break
                if not parent.is_dir():
                    raise ValueError("상위 경로가 폴더가 아닙니다")
                directory, parent_id = parent, self.win.file_identity(pin)
            try:
                file = stack.enter_context(self.win.handle(self.path, access=0x80000000, share=5))
            except FileNotFoundError:
                yield (parent_id, directory, None), None, directory
                return
            with self.path.open("rb") as source:
                info = os.fstat(source.fileno())
                if (self.win.file_identity(msvcrt.get_osfhandle(source.fileno())) != self.win.file_identity(file)
                        or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 2_000_000):
                    raise ValueError("2 MB 이하의 일반 텍스트 파일을 지정하세요")
                contents = source.read(2_000_001)
            if len(contents) > 2_000_000 or b"\0" in contents:
                raise ValueError("파일을 UTF-8 텍스트로 편집할 수 없습니다")
            yield (parent_id, self.win.file_identity(file), hashlib.sha256(contents).digest()), contents.decode("utf-8-sig"), directory

    def commit(self, permit):
        with self.win.locked("Local\\wiki-agent-agy-file-edits-" + self.win.user), self._state() as (stamp, _, directory):
            if stamp != self.stamp:
                raise ValueError("승인을 기다리는 동안 대상이 변경됐습니다")
            with tempfile.TemporaryDirectory(dir=directory, prefix=".wiki-agy-edit-") as staging:
                parts = self.path.relative_to(directory).parts
                staged = Path(staging).joinpath(*parts)
                staged.parent.mkdir(parents=True, exist_ok=True)
                with staged.open("xb") as stream:
                    stream.write(self.content)
                    stream.flush()
                    os.fsync(stream.fileno())
                # Recheck the worker connection and retirement immediately before publishing the staged bytes.
                with permit():
                    if stamp[-1] is None:
                        (Path(staging) / parts[0]).rename(directory / parts[0])
                    else:
                        replace = self.win.k.ReplaceFileW
                        replace.argtypes = [w.LPCWSTR, w.LPCWSTR, w.LPCWSTR, w.DWORD, w.LPVOID, w.LPVOID]
                        self.win.check(replace(str(self.path), str(staged), None, 0, None, None))
