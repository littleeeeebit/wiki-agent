"""Broker a coding command's private workspace back to its assigned NTFS checkout."""

import ctypes as c
from concurrent.futures import ThreadPoolExecutor
from ctypes import wintypes as w
from contextlib import ExitStack, contextmanager
import hashlib
import os
import stat
import subprocess
from pathlib import Path

from common.process import background_options

from .read_tools import private


def _contents(stream, output=None):
    digest = hashlib.sha256()
    while chunk := stream.read(64 * 1024):
        digest.update(chunk)
        if output is not None:
            output.write(chunk)
    return digest.digest()


def _index(root, git_repo, previous, tracked_paths):
    git = []
    keep = set(previous)
    gitlinks = set()
    if (git_repo / ".git").exists():
        prefix = ["git", "--no-optional-locks", "-c", "core.fsmonitor=false"]
        gitdir = subprocess.check_output([*prefix, "-C", str(git_repo), "rev-parse", "--absolute-git-dir"],
                                         timeout=30, **background_options()).decode().strip()
        git = [*prefix, "-C", str(root), "--git-dir", gitdir, "--work-tree", str(root)]
        index = subprocess.check_output([*git, "ls-files", "--stage", "-z", "--", *(tracked_paths or ())],
                                        timeout=30, **background_options())
        for row in index.split(b"\0"):
            if row:
                mode, _, name = row.partition(b"\t")
                path = Path(name.decode())
                if mode.startswith(b"160000 "):
                    gitlinks.add(path)
                else:
                    keep.add(path)
        keep.update(parent for rel in tuple(keep) for parent in rel.parents)
    return git, keep, gitlinks


def inventory(win, root, *, destination=None, permit, output=False, git_repo=None, previous=(), exclude_roots=(),
              tracked_paths=None):
    """Copy ordinary entries under pinned parents, applying the same Git rules in both directions."""
    result = {}
    git, keep, gitlinks = _index(root, git_repo or root, previous, tracked_paths)

    def snapshot(rel):
        item = root / rel
        with win.handle(item, access=0x80000000, share=3), item.open("rb") as source, ExitStack() as stack:
            if os.fstat(source.fileno()).st_nlink == 1:
                out = stack.enter_context((destination / rel).open("xb")) if destination else None
                return _contents(source, out)

    # Windows can stall each open for a scan. Drain all reads before releasing the parent handles.
    with ExitStack() as pins, ThreadPoolExecutor(max_workers=4) as readers:
        directories = [root]
        while directories:
            entries = {}
            for directory in directories:
                pins.enter_context(win.handle(directory, access=0x80))
                for item in directory.iterdir():
                    permit()
                    rel = item.relative_to(root)
                    if private(rel) or os.path.isreserved(item.name):
                        if output:
                            raise ValueError(f"보호된 경로에 생성한 결과를 반영할 수 없습니다: {rel}")
                        continue
                    if any(rel == ex or ex in rel.parents for ex in exclude_roots):
                        if output:
                            raise ValueError(f"읽기 전용 참조 폴더에 생성한 결과를 반영할 수 없습니다: {rel}")
                        continue
                    if rel in gitlinks or (tracked_paths is not None and rel not in keep):
                        continue
                    try:
                        entries[rel] = item.lstat()
                    except FileNotFoundError:
                        if output:
                            raise
            ignored = set()
            if git:
                candidates = [(rel.as_posix() + ("/" if stat.S_ISDIR(info.st_mode) else "")).encode()
                              for rel, info in entries.items() if rel not in keep]
                if candidates:
                    check = subprocess.run([*git, "check-ignore", "--no-index", "--stdin", "-z"],
                                           input=b"\0".join(candidates) + b"\0", capture_output=True,
                                           timeout=30, **background_options())
                    if check.returncode not in (0, 1):
                        raise ValueError(check.stderr.decode(errors="replace"))
                    ignored = {Path(name.decode()) for name in check.stdout.split(b"\0") if name}
            directories = []
            files = []
            for rel, info in entries.items():
                if rel in ignored:
                    continue
                item = root / rel
                out = destination / rel if destination else None
                if info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                    if output:
                        raise ValueError("연결된 경로를 코딩 결과로 반영할 수 없습니다")
                elif stat.S_ISDIR(info.st_mode):
                    if out:
                        out.mkdir()
                    result[rel] = None
                    directories.append(item)
                elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                    files.append(rel)
                elif output:
                    raise ValueError("다른 경로와 공유하는 파일을 코딩 결과로 반영할 수 없습니다")
            for rel, digest in zip(files, readers.map(snapshot, files)):
                permit()
                if digest is not None:
                    result[rel] = digest
    return result


class Transaction:
    """NTFS holds conflicting writes until commit; a crash or a failed check rolls every change back."""

    def __init__(self, win):
        self.win = win
        self.tm = c.WinDLL("KtmW32", use_last_error=True)
        self.tm.CreateTransaction.restype = w.HANDLE
        self.tm.CommitTransaction.argtypes = [w.HANDLE]
        self.k = win.k
        self.k.CreateFileTransactedW.restype = w.HANDLE
        self.k.CreateFileTransactedW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, c.c_void_p, w.DWORD, w.DWORD,
                                                w.HANDLE, w.HANDLE, c.c_void_p, c.c_void_p]
        self.k.CreateDirectoryTransactedW.argtypes = [w.LPCWSTR, w.LPCWSTR, c.c_void_p, w.HANDLE]
        self.k.RemoveDirectoryTransactedW.argtypes = self.k.DeleteFileTransactedW.argtypes = [w.LPCWSTR, w.HANDLE]

    def __enter__(self):
        self.handle = self.tm.CreateTransaction(None, None, 0, 0, 0, 0, None)
        if self.handle == w.HANDLE(-1).value:
            raise c.WinError(c.get_last_error())
        return self

    def __exit__(self, *_):
        self.k.CloseHandle(self.handle)

    @contextmanager
    def file(self, path, exists, keep):
        import msvcrt
        handle = self.k.CreateFileTransactedW(str(path), 0xc0000000, 1, None, 3 if exists else 1,
                                             0x00200000, None, self.handle, None, None)
        if handle == w.HANDLE(-1).value:
            raise c.WinError(c.get_last_error())
        with os.fdopen(msvcrt.open_osfhandle(handle, os.O_RDWR | os.O_BINARY), "r+b") as file:
            info = os.fstat(file.fileno())
            if (info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT or info.st_nlink != 1
                    or not stat.S_ISREG(info.st_mode)):
                raise ValueError("일반 파일만 코딩 결과로 반영할 수 있습니다")
            if exists and _contents(file) != keep:
                raise ValueError(f"명령 실행 중 파일이 변경되었습니다: {path.name}")
            yield file


def publish(win, root, shadow, before, after, permit, *, exclude_roots=()):
    changed = {rel for rel in before.keys() | after.keys()
               if rel not in before or rel not in after or before[rel] != after[rel]}
    if not changed:
        return
    removed_dirs = {p for p in changed if p in before and before[p] is None}
    if any(rel == ex or ex in rel.parents or (rel in removed_dirs and rel in ex.parents)
           for rel in changed for ex in exclude_roots):
        raise ValueError("읽기 전용 참조 폴더의 변경은 반영할 수 없습니다")
    created_dirs = {p for p in changed if p in after and after[p] is None}
    with ExitStack() as pins, Transaction(win) as tx:
        # Existing ancestors cannot be renamed or replaced with a junction during publication.
        ancestors = {p for rel in changed for p in (root / rel).parents}
        removable = {}
        for path in sorted(ancestors, key=lambda p: len(p.parts)):
            rel = path.relative_to(root) if path.is_relative_to(root) else None
            if rel in created_dirs:
                continue
            holder = pins.enter_context(ExitStack()) if rel in removed_dirs else pins
            holder.enter_context(win.handle(path, access=0x80))
            if rel in removed_dirs:
                removable[rel] = holder
        for rel in sorted(changed, key=lambda p: -len(p.parts)):
            if rel in before and before[rel] is not None and (rel not in after or rel in created_dirs):
                with tx.file(root / rel, True, before[rel]):
                    pass
                win.check(tx.k.DeleteFileTransactedW(str(root / rel), tx.handle))
            if rel in removed_dirs:
                # Do not follow a directory that changed after the snapshot.
                if rel in removable:
                    removable.pop(rel).close()
                with win.handle(root / rel, access=0x80, share=7):
                    win.check(tx.k.RemoveDirectoryTransactedW(str(root / rel), tx.handle))
        for rel in sorted(changed, key=lambda p: len(p.parts)):
            if rel not in after:
                continue
            path = root / rel
            if rel in created_dirs:
                win.check(tx.k.CreateDirectoryTransactedW(None, str(path), None, tx.handle))
            else:
                with tx.file(path, rel in before and rel not in removed_dirs, before.get(rel)) as dest:
                    dest.seek(0)
                    dest.truncate()
                    with (shadow / rel).open("rb") as source:
                        if _contents(source, dest) != after[rel]:
                            raise ValueError("코딩 결과가 반영 전에 변경되었습니다")
        permit(lambda: win.check(tx.tm.CommitTransaction(tx.handle)))
