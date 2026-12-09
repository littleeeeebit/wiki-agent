"""CPython's private-directory mode and non-socket IOCP support for the Windows AppContainer."""

import ctypes as c
from ctypes import wintypes as w
import errno
import importlib.machinery
import importlib.util
import os
from pathlib import Path
import sys
import threading

_finding = threading.local()
_overlapped_stubbed = False


def _blocked_socket(*_args, **_kwargs):
    raise PermissionError(errno.EACCES, "Windows AppContainer blocks overlapped socket I/O", None, 10013)


def _kernel32():
    k32 = c.WinDLL("kernel32", use_last_error=True)
    k32.CreateIoCompletionPort.argtypes = [w.HANDLE, w.HANDLE, c.c_size_t, w.DWORD]
    k32.CreateIoCompletionPort.restype = w.HANDLE
    k32.GetQueuedCompletionStatus.argtypes = [
        w.HANDLE, c.POINTER(w.DWORD), c.POINTER(c.c_size_t), c.POINTER(c.c_void_p), w.DWORD,
    ]
    k32.GetQueuedCompletionStatus.restype = w.BOOL
    k32.PostQueuedCompletionStatus.argtypes = [w.HANDLE, w.DWORD, c.c_size_t, c.c_void_p]
    k32.PostQueuedCompletionStatus.restype = w.BOOL
    k32.CreateEventW.argtypes = [c.c_void_p, w.BOOL, w.BOOL, w.LPCWSTR]
    k32.CreateEventW.restype = w.HANDLE
    k32.SetEvent.argtypes = [w.HANDLE]
    k32.SetEvent.restype = w.BOOL
    k32.ResetEvent.argtypes = [w.HANDLE]
    k32.ResetEvent.restype = w.BOOL
    k32.RegisterWaitForSingleObject.argtypes = [
        c.POINTER(w.HANDLE), w.HANDLE, c.c_void_p, c.c_void_p, w.DWORD, w.ULONG,
    ]
    k32.RegisterWaitForSingleObject.restype = w.BOOL
    k32.UnregisterWait.argtypes = [w.HANDLE]
    k32.UnregisterWait.restype = w.BOOL
    k32.UnregisterWaitEx.argtypes = [w.HANDLE, w.HANDLE]
    k32.UnregisterWaitEx.restype = w.BOOL
    k32.FormatMessageW.argtypes = [w.DWORD, c.c_void_p, w.DWORD, w.DWORD, c.POINTER(w.LPWSTR), w.DWORD, c.c_void_p]
    k32.FormatMessageW.restype = w.DWORD
    k32.LocalFree.argtypes = [c.c_void_p]
    k32.LocalFree.restype = c.c_void_p
    k32.CreateFileW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, c.c_void_p, w.DWORD, w.DWORD, w.HANDLE]
    k32.CreateFileW.restype = w.HANDLE
    k32.ReadFile.argtypes = [w.HANDLE, c.c_void_p, w.DWORD, c.POINTER(w.DWORD), c.c_void_p]
    k32.ReadFile.restype = w.BOOL
    k32.WriteFile.argtypes = [w.HANDLE, c.c_void_p, w.DWORD, c.POINTER(w.DWORD), c.c_void_p]
    k32.WriteFile.restype = w.BOOL
    k32.ConnectNamedPipe.argtypes = [w.HANDLE, c.c_void_p]
    k32.ConnectNamedPipe.restype = w.BOOL
    k32.GetOverlappedResult.argtypes = [w.HANDLE, c.c_void_p, c.POINTER(w.DWORD), w.BOOL]
    k32.GetOverlappedResult.restype = w.BOOL
    k32.CancelIoEx.argtypes = [w.HANDLE, c.c_void_p]
    k32.CancelIoEx.restype = w.BOOL
    return k32


class _OVERLAPPED(c.Structure):
    _fields_ = [
        ("Internal", c.c_size_t),
        ("InternalHigh", c.c_size_t),
        ("Offset", w.DWORD),
        ("OffsetHigh", w.DWORD),
        ("hEvent", w.HANDLE),
    ]


def _populate_overlapped_stub(module):
    k32 = _kernel32()
    pointer_bits = c.sizeof(c.c_void_p) * 8
    invalid_handle = (1 << pointer_bits) - 1
    module.INVALID_HANDLE_VALUE = invalid_handle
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

    wait_lock = threading.Lock()
    wait_contexts = {}
    wait_seq = 0

    def create_iocp(handle, existing, key, threads):
        port = k32.CreateIoCompletionPort(w.HANDLE(handle), w.HANDLE(existing or 0), c.c_size_t(key), w.DWORD(threads))
        if not port:
            raise c.WinError(c.get_last_error())
        return int(port)

    def get_queued(iocp, ms):
        transferred, key, ov_ptr = w.DWORD(), c.c_size_t(), c.c_void_p()
        if k32.GetQueuedCompletionStatus(w.HANDLE(iocp), c.byref(transferred), c.byref(key), c.byref(ov_ptr), w.DWORD(ms)):
            return (0, transferred.value, key.value, ov_ptr.value or 0)
        err = c.get_last_error()
        if ov_ptr.value:
            return (err, transferred.value, key.value, ov_ptr.value)
        if err == 258:
            return None
        raise c.WinError(err)

    def post_queued(iocp, count, key, address):
        if not k32.PostQueuedCompletionStatus(w.HANDLE(iocp), w.DWORD(count), c.c_size_t(key), c.c_void_p(address)):
            raise c.WinError(c.get_last_error())

    def create_event(_attrs, manual_reset, initial_state, name):
        handle = k32.CreateEventW(None, bool(manual_reset), bool(initial_state), name)
        if not handle:
            raise c.WinError(c.get_last_error())
        return int(handle)

    def set_event(handle):
        if not k32.SetEvent(w.HANDLE(handle)):
            raise c.WinError(c.get_last_error())

    def reset_event(handle):
        if not k32.ResetEvent(w.HANDLE(handle)):
            raise c.WinError(c.get_last_error())

    def _on_wait(param, _timed_out):
        with wait_lock:
            target = wait_contexts.pop(param, None)
        if target is not None:
            k32.PostQueuedCompletionStatus(w.HANDLE(target[0]), 0, 0, c.c_void_p(target[1]))

    wait_cb_type = c.WINFUNCTYPE(None, c.c_void_p, w.BOOLEAN)
    wait_cb = wait_cb_type(_on_wait)
    module._wait_cb = wait_cb

    def register_wait(handle, iocp, address, ms):
        nonlocal wait_seq
        wait_handle = w.HANDLE()
        with wait_lock:
            wait_seq += 1
            token = wait_seq
            wait_contexts[token] = (iocp, address)
        if not k32.RegisterWaitForSingleObject(
            c.byref(wait_handle), w.HANDLE(handle), wait_cb, c.c_void_p(token), w.DWORD(ms), 0x00000008,
        ):
            with wait_lock:
                wait_contexts.pop(token, None)
            raise c.WinError(c.get_last_error())
        return int(wait_handle.value)

    def unregister_wait(wait_handle):
        if not k32.UnregisterWait(w.HANDLE(wait_handle)):
            raise c.WinError(c.get_last_error())

    def unregister_wait_ex(wait_handle, event):
        if not k32.UnregisterWaitEx(w.HANDLE(wait_handle), w.HANDLE(event)):
            raise c.WinError(c.get_last_error())

    def format_message(code):
        buf = w.LPWSTR()
        flags = 0x1000 | 0x200 | 0x100
        length = k32.FormatMessageW(flags, None, w.DWORD(code), 0, c.byref(buf), 0, None)
        if not length or not buf.value:
            return f"Windows error {code}"
        try:
            return buf.value.rstrip("\r\n")
        finally:
            k32.LocalFree(buf)

    def connect_pipe(address):
        handle = k32.CreateFileW(address, 0xC0000000, 0, None, 3, 0x40000000, None)
        if not handle or handle == invalid_handle:
            raise c.WinError(c.get_last_error())
        return int(handle)

    class Overlapped:
        def __init__(self, event=0):
            self._ov = _OVERLAPPED(hEvent=w.HANDLE(event))
            self._handle = None
            self._buf = None
            self._kind = None
            self._pending = False
            self.error = 0

        @property
        def address(self):
            return c.addressof(self._ov)

        @property
        def event(self):
            return int(self._ov.hEvent or 0)

        @property
        def pending(self):
            return self._pending

        def _finish_start(self, ok, kind, handle):
            self._handle = w.HANDLE(handle)
            self._kind = kind
            if ok:
                self._pending = False
                self.error = 0
                return False
            err = c.get_last_error()
            if err == 997:
                self._pending = True
                self.error = 0
                return True
            self._pending = False
            self.error = err
            raise c.WinError(err)

        def ReadFile(self, handle, size):
            self._buf = (c.c_char * size)()
            read = w.DWORD()
            ok = k32.ReadFile(w.HANDLE(handle), self._buf, w.DWORD(size), c.byref(read), c.byref(self._ov))
            return self._finish_start(ok, "read", handle)

        def ReadFileInto(self, handle, buf):
            self._buf = buf
            raw = (c.c_char * len(buf)).from_buffer(buf)
            read = w.DWORD()
            ok = k32.ReadFile(w.HANDLE(handle), raw, w.DWORD(len(buf)), c.byref(read), c.byref(self._ov))
            return self._finish_start(ok, "readinto", handle)

        def WriteFile(self, handle, data):
            raw_bytes = bytes(data)
            self._buf = c.create_string_buffer(raw_bytes, len(raw_bytes))
            written = w.DWORD()
            ok = k32.WriteFile(w.HANDLE(handle), self._buf, w.DWORD(len(raw_bytes)), c.byref(written), c.byref(self._ov))
            return self._finish_start(ok, "write", handle)

        def ConnectNamedPipe(self, handle):
            ok = k32.ConnectNamedPipe(w.HANDLE(handle), c.byref(self._ov))
            self._handle = w.HANDLE(handle)
            self._kind = "connect"
            if ok:
                self._pending = False
                self.error = 0
                return True
            err = c.get_last_error()
            if err == 535:  # ERROR_PIPE_CONNECTED
                self._pending = False
                self.error = 0
                return True
            if err == 997:
                self._pending = True
                self.error = 0
                return False
            self._pending = False
            self.error = err
            raise c.WinError(err)

        def cancel(self):
            if self._handle is not None:
                k32.CancelIoEx(self._handle, c.byref(self._ov))

        def getresult(self, wait=False):
            if self._handle is None:
                return None
            transferred = w.DWORD()
            if not k32.GetOverlappedResult(self._handle, c.byref(self._ov), c.byref(transferred), bool(wait)):
                err = c.get_last_error()
                self.error = err
                raise c.WinError(err)
            self._pending = False
            self.error = 0
            if self._kind == "read":
                return bytes(self._buf[:transferred.value])
            if self._kind in ("readinto", "write"):
                return int(transferred.value)
            return None

        AcceptEx = ConnectEx = DisconnectEx = TransmitFile = _blocked_socket
        WSARecv = WSARecvInto = WSARecvFrom = WSARecvFromInto = _blocked_socket
        WSASend = WSASendTo = _blocked_socket

    module.Overlapped = Overlapped
    module.CreateIoCompletionPort = create_iocp
    module.GetQueuedCompletionStatus = get_queued
    module.PostQueuedCompletionStatus = post_queued
    module.CreateEvent = create_event
    module.SetEvent = set_event
    module.ResetEvent = reset_event
    module.RegisterWaitWithQueue = register_wait
    module.UnregisterWait = unregister_wait
    module.UnregisterWaitEx = unregister_wait_ex
    module.FormatMessage = format_message
    module.ConnectPipe = connect_pipe
    module.BindLocal = _blocked_socket
    module.WSAConnect = _blocked_socket


def _patch_proactor_loop(module):
    cls = module.BaseProactorEventLoop
    if getattr(cls, "_wiki_iocp_patched", False):
        return
    orig_init = cls.__init__
    orig_read = cls._loop_self_reading
    orig_write = cls._write_to_self
    orig_close = cls._close_self_pipe

    def _patched_init(self, proactor):
        try:
            orig_init(self, proactor)
        except OSError as exc:
            if getattr(exc, "winerror", None) != 10013:
                raise
            self._ssock = None
            self._csock = None
            self._iocp_wakeup = True

    def _patched_read(self, f=None):
        if getattr(self, "_iocp_wakeup", False):
            return
        return orig_read(self, f)

    def _patched_write(self):
        if getattr(self, "_iocp_wakeup", False):
            proactor = getattr(self, "_proactor", None)
            iocp = getattr(proactor, "_iocp", None)
            if iocp is not None:
                import _overlapped
                _overlapped.PostQueuedCompletionStatus(iocp, 0, 0, 0)
            return
        return orig_write(self)

    def _patched_close(self):
        if getattr(self, "_iocp_wakeup", False):
            self._self_reading_future = None
            return
        return orig_close(self)

    cls.__init__ = _patched_init
    cls._loop_self_reading = _patched_read
    cls._write_to_self = _patched_write
    cls._close_self_pipe = _patched_close
    cls._wiki_iocp_patched = True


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
        global _overlapped_stubbed
        if self._stub:
            _overlapped_stubbed = True
            _populate_overlapped_stub(module)
            return
        if hasattr(self._real, "exec_module"):
            try:
                self._real.exec_module(module)
            except OSError as exc:
                if getattr(exc, "winerror", None) != 10013:
                    raise
                _overlapped_stubbed = True
                _populate_overlapped_stub(module)


class _ProactorPatchLoader:
    def __init__(self, real_loader):
        self._real = real_loader

    def create_module(self, spec):
        return self._real.create_module(spec) if hasattr(self._real, "create_module") else None

    def exec_module(self, module):
        if hasattr(self._real, "exec_module"):
            self._real.exec_module(module)
        if _overlapped_stubbed:
            _patch_proactor_loop(module)


class _OverlappedFinder:
    def find_spec(self, fullname, path, target=None):
        if fullname not in ("_overlapped", "asyncio.proactor_events") or getattr(_finding, "active", False):
            return None
        if fullname == "asyncio.proactor_events" and not _overlapped_stubbed:
            return None
        _finding.active = True
        try:
            real_spec = importlib.util.find_spec(fullname)
        finally:
            _finding.active = False
        if real_spec is None or real_spec.loader is None:
            return None
        wrapper = _OverlappedLoader if fullname == "_overlapped" else _ProactorPatchLoader
        spec = importlib.machinery.ModuleSpec(
            fullname,
            wrapper(real_spec.loader),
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
