"""CPython's private-directory mode and overlapped stub for the Windows AppContainer."""

import ctypes as c
import importlib.machinery
import importlib.util
import os
from pathlib import Path
import sys
import threading

_finding = threading.local()


def _populate_overlapped_stub(module):
    pointer_bits = c.sizeof(c.c_void_p) * 8
    module.INVALID_HANDLE_VALUE = (1 << pointer_bits) - 1
    module.NULL = 0
    module.INFINITE = 0xFFFFFFFF
    module.ERROR_IO_PENDING = 997
    module.ERROR_PIPE_BUSY = 231
    module.ERROR_NETNAME_DELETED = 64
    module.ERROR_OPERATION_ABORTED = 995
    module.ERROR_PORT_UNREACHABLE = 1234
    module.ERROR_SEM_TIMEOUT = 121
    module.SO_UPDATE_ACCEPT_CONTEXT = 0x700B
    module.SO_UPDATE_CONNECT_CONTEXT = 0x7010
    module.TF_REUSE_SOCKET = 2

    def _blocked(*_args, **_kwargs):
        raise PermissionError(10013, "Windows AppContainer blocks overlapped socket I/O")

    class Overlapped:
        def __init__(self, event=0):
            _blocked()

    module.Overlapped = Overlapped
    for name in (
        "BindLocal",
        "ConnectPipe",
        "CreateEvent",
        "CreateIoCompletionPort",
        "FormatMessage",
        "GetQueuedCompletionStatus",
        "PostQueuedCompletionStatus",
        "RegisterWaitWithQueue",
        "ResetEvent",
        "SetEvent",
        "UnregisterWait",
        "UnregisterWaitEx",
        "WSAConnect",
    ):
        setattr(module, name, _blocked)


class _OverlappedLoader:
    def __init__(self, real_loader):
        self._real = real_loader
        self._stub = False

    def create_module(self, spec):
        if hasattr(self._real, "create_module"):
            try:
                return self._real.create_module(spec)
            except OSError as exc:
                if getattr(exc, "winerror", None) != 10013:
                    raise
                self._stub = True
                return None
        return None

    def exec_module(self, module):
        if self._stub:
            _populate_overlapped_stub(module)
            return
        if hasattr(self._real, "exec_module"):
            try:
                self._real.exec_module(module)
            except OSError as exc:
                if getattr(exc, "winerror", None) != 10013:
                    raise
                _populate_overlapped_stub(module)


class _OverlappedFinder:
    def find_spec(self, fullname, path, target=None):
        if fullname != "_overlapped" or getattr(_finding, "active", False):
            return None
        _finding.active = True
        try:
            real_spec = importlib.util.find_spec("_overlapped")
        finally:
            _finding.active = False
        if real_spec is None or real_spec.loader is None:
            return None
        spec = importlib.machinery.ModuleSpec(
            fullname,
            _OverlappedLoader(real_spec.loader),
            origin=real_spec.origin,
            loader_state=real_spec.loader_state,
        )
        spec.has_location = real_spec.has_location
        return spec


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
    if os.name == "nt" and not any(isinstance(finder, _OverlappedFinder) for finder in sys.meta_path):
        sys.meta_path.insert(0, _OverlappedFinder())


def pytest_configure(config):
    # Pytest otherwise opens NUL for its default file handler, even when no log file was requested.
    if config.pluginmanager.hasplugin("logging") and not (config.getoption("log_file") or config.getini("log_file")):
        config.option.log_file = str(Path(os.environ["TEMP"]) / f"pytest-{os.getpid()}.log")
