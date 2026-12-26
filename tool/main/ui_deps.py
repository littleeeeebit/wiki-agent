"""Copy installed packages without pointing a worktree back at its checkout."""

import os
import re
import shutil
import stat
import sys
from pathlib import Path

from common import is_junction, within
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


def _in_modules(path: Path, root: Path) -> bool:
    # Both paths are physical. A link named node_modules cannot supply a dependency root.
    return path.is_relative_to(root) and "node_modules" in path.relative_to(root).parts[:-1]


def safe_internal_link(link: Path, worktree_root: Path) -> bool:
    if link.name == "node_modules" or not _in_modules(link.parent.resolve() / link.name, worktree_root):
        return False
    target = read_link_target(link)
    return target is not None and _in_modules(target, worktree_root)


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


def _shim_paths(src, dst, repo, tree):
    pairs = [(src, dst), (repo, tree)]
    paths = [(form(old).encode(), form(new).encode()) for old, new in pairs for form in (str, Path.as_posix)]
    # Match the original shim once even when the worktree name starts with the checkout name.
    replacements = {old.lower(): new for old, new in dict.fromkeys(paths)}
    pattern = re.compile(b"|".join(map(re.escape, replacements)), re.I)
    return pattern, replacements


def _copy_file(shims, file, dest):
    if file.parent.name == ".bin" and file.suffix.lower() in ("", ".cmd", ".ps1") and file.stat().st_size <= 65536:
        data = file.read_bytes()
        if b"\0" not in data:
            pattern, replacements = shims
            data = pattern.sub(lambda match: replacements[match[0].lower()], data)
            dest.write_bytes(data)
            shutil.copystat(file, dest)
            return
    shutil.copy2(file, dest)


def _copy_entries(src, shims, folder, output, links):
    for entry in os.scandir(folder):
        file, dest = Path(entry.path), output / entry.name
        if folder == src and entry.name in CACHES:
            continue
        if entry.is_symlink() or is_junction(file):
            if links is not None:
                links.append((file, dest))
        elif entry.is_dir(follow_symlinks=False):
            dest.mkdir()
            _copy_entries(src, shims, file, dest, links)
        elif entry.is_file(follow_symlinks=False):
            _copy_file(shims, file, dest)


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


def _copy_link(link, dest, src, dst, repo, tree, shims):
    if link.name == "node_modules":
        return
    if relative := internal_target(link, src):
        if (dst / relative).exists():
            _relink(dst / relative, dest)
        return
    target = read_link_target(link)
    if not target or not target.is_relative_to(repo):
        return
    if _in_modules(target, repo):
        mapped = within(tree, *target.relative_to(repo).parts)
        if mapped and mapped.exists():
            _relink(mapped, dest)
            return
    if target.is_dir() and not src.is_relative_to(target) and not dst.is_relative_to(target):
        dest.mkdir()
        _copy_entries(src, shims, target, dest, None)


def copy_node_modules(src: Path, dst: Path, *, repo_root: Path | None = None,
                      worktree_root: Path | None = None) -> None:
    if linked(src) or not src.is_dir() or linked(dst) or dst.exists():
        return
    src, dst = src.resolve(), dst.resolve()
    repo = (repo_root or src.parent).resolve()
    tree = (worktree_root or dst.parent).resolve()
    shims = _shim_paths(src, dst, repo, tree)
    links = []
    dst.mkdir()
    try:
        _copy_entries(src, shims, src, dst, links)
        for link, dest in links:
            _copy_link(link, dest, src, dst, repo, tree, shims)
    except BaseException:
        remove_tree_safe(dst)
        raise
