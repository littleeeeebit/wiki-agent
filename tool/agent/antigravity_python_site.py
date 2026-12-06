"""CPython's private-directory mode for the per-command Windows AppContainer."""

import os
from pathlib import Path


def install():
    # CPython's Windows 0700 descriptor excludes the AppContainer SID. The two
    # private roots already grant access to this one container and its owner.
    if not os.environ.get("WIKI_COMMAND_ROOT"):
        return
    roots = tuple(Path(os.environ[key]).resolve() for key in ("WIKI_COMMAND_ROOT", "TEMP"))
    mkdir = os.mkdir

    def private_mkdir(path, mode=0o777, *, dir_fd=None):
        if mode == 0o700 and dir_fd is None:
            target = Path(os.fsdecode(path)).resolve()
            if any(target.is_relative_to(root) for root in roots):
                return mkdir(path)
        return mkdir(path, mode, dir_fd=dir_fd)

    os.mkdir = private_mkdir


def pytest_configure(config):
    # Pytest otherwise opens NUL for its default file handler, even when no log file was requested.
    if config.pluginmanager.hasplugin("logging") and not (config.getoption("log_file") or config.getini("log_file")):
        config.option.log_file = str(Path(os.environ["TEMP"]) / f"pytest-{os.getpid()}.log")
