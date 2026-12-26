"""Remove owned scratch trees, including long and read-only Windows paths."""

import os
import shutil
import stat

from common.build_cache import linked


def _writable(func, path, exc):
    if not isinstance(exc, PermissionError) or linked(path):
        raise exc
    os.chmod(path, stat.S_IWRITE)
    func(path)


def remove_tree(path):
    if linked(path):
        raise OSError(f"linked directory: {path}")
    name = os.path.abspath(path)
    if os.name == "nt" and not name.startswith("\\\\?\\"):
        name = "\\\\?\\UNC\\" + name[2:] if name.startswith("\\\\") else "\\\\?\\" + name
    shutil.rmtree(name, onexc=_writable)
