"""Copy installed packages without pointing a worktree back at its checkout."""

import os
import re
import shutil
import stat
import sys
from pathlib import Path

from common import is_junction
from common.build_cache import linked

if os.name == "nt":
    import _winapi

CACHES = {".vite", ".vite-temp", ".vitest-cache", ".cache"}


def read_link_target(link: Path) -> Path | None:
    try:
        raw = os.readlink(link)
        if os.name == "nt":
            raw = "\\\\" + raw[8:] if raw[:8].upper() == "\\\\?\\UNC\\" else raw.removeprefix("\\\\?\\")
        return (link.parent / raw).resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        return None


def internal_target(link: Path, modules_root: Path) -> Path | None:
    root = modules_root.resolve()
    target = read_link_target(link)
    if target and target != root and target.is_relative_to(root):
        return target.relative_to(root)
    return None


def safe_internal_link(link: Path, modules_root: Path) -> bool:
    return (not linked(modules_root) and link.parent.resolve().is_relative_to(modules_root.resolve())
            and internal_target(link, modules_root) is not None)


def _writable(func, path, exc) -> None:
    parent = Path(path).parent
    if linked(path) or linked(parent):
        raise exc if isinstance(exc, BaseException) else exc[1]
    os.chmod(parent, parent.stat().st_mode | stat.S_IWUSR | stat.S_IXUSR)
    os.chmod(path, stat.S_IRWXU)
    func(path)


def remove_tree_safe(path: Path) -> None:
    if is_junction(path):
        path.rmdir()
    elif path.is_symlink():
        path.unlink()
    else:
        # Since Python 3.8 rmtree removes nested junctions without visiting their targets.
        shutil.rmtree(path, **{"onexc" if sys.version_info >= (3, 12) else "onerror": _writable})


def _copy_file(src, dst, file, dest):
    if file.parent.name == ".bin" and file.suffix.lower() in ("", ".cmd", ".ps1") and file.stat().st_size <= 65536:
        data = file.read_bytes()
        if b"\0" not in data:
            for old, new in ((str(src), str(dst)), (src.as_posix(), dst.as_posix())):
                data = re.sub(re.escape(old.encode()), lambda _: new.encode(), data, flags=re.I)
            dest.write_bytes(data)
            shutil.copystat(file, dest)
            return
    shutil.copy2(file, dest)


def _copy_entries(src, dst, folder, output, links):
    for entry in os.scandir(folder):
        file, dest = Path(entry.path), output / entry.name
        if folder == src and entry.name in CACHES:
            continue
        if entry.is_symlink() or is_junction(file):
            if links is not None:
                links.append((file, dest))
        elif entry.is_dir(follow_symlinks=False):
            dest.mkdir()
            _copy_entries(src, dst, file, dest, links)
        elif entry.is_file(follow_symlinks=False):
            _copy_file(src, dst, file, dest)


def _relink(target, dest):
    if os.name == "nt" and target.is_dir():
        _winapi.CreateJunction(str(target), str(dest))
        return
    try:
        os.symlink(os.path.relpath(target, dest.parent), dest)
    except OSError:
        if os.name != "nt" or not target.is_file():
            raise
        shutil.copy2(target, dest)


def copy_node_modules(src: Path, dst: Path, *, repo_root: Path | None = None) -> None:
    if linked(src) or not src.is_dir() or linked(dst) or dst.exists():
        return
    src, dst = src.resolve(), dst.resolve()
    repo = (repo_root or src.parent).resolve()
    links = []
    dst.mkdir()
    try:
        _copy_entries(src, dst, src, dst, links)
        for link, dest in links:
            if relative := internal_target(link, src):
                if (dst / relative).exists():
                    _relink(dst / relative, dest)
            elif (target := read_link_target(link)) and target.is_relative_to(repo) and target.is_dir() \
                    and not src.is_relative_to(target) and not dst.is_relative_to(target):
                dest.mkdir()
                _copy_entries(src, dst, target, dest, None)
    except BaseException:
        remove_tree_safe(dst)
        raise
