"""Read Windows process identity and prove an owner's exit, without signalling it."""

import ctypes
import os

INVALID_PARAMETER = 87
QUERY, TERMINATE, SYNCHRONIZE = 0x1000, 0x0001, 0x00100000   # PROCESS_QUERY_LIMITED_INFORMATION, …


def _kernel():
    from ctypes import wintypes as w

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.OpenProcess.argtypes, k.OpenProcess.restype = (w.DWORD, w.BOOL, w.DWORD), w.HANDLE
    k.CloseHandle.argtypes = (w.HANDLE,)
    k.GetProcessTimes.argtypes = (w.HANDLE, *[ctypes.POINTER(w.FILETIME)] * 4)
    k.QueryFullProcessImageNameW.argtypes = (w.HANDLE, w.DWORD, w.LPWSTR, ctypes.POINTER(w.DWORD))
    k.GetExitCodeProcess.argtypes = (w.HANDLE, ctypes.POINTER(w.DWORD))
    k.TerminateProcess.argtypes = (w.HANDLE, w.UINT)
    k.WaitForSingleObject.argtypes = (w.HANDLE, w.DWORD)
    k.CreateToolhelp32Snapshot.argtypes, k.CreateToolhelp32Snapshot.restype = (w.DWORD, w.DWORD), w.HANDLE
    return k, w


def parents() -> dict[int, int]:
    """Every live process's parent pid as Windows recorded it at creation. A parent pid may since belong to
    another process: compare creation times before trusting it."""

    k, w = _kernel()

    class Entry(ctypes.Structure):
        _fields_ = [("size", w.DWORD), ("usage", w.DWORD), ("pid", w.DWORD), ("heap", ctypes.c_size_t),
                    ("module", w.DWORD), ("threads", w.DWORD), ("parent", w.DWORD), ("priority", w.LONG),
                    ("flags", w.DWORD), ("exe", w.WCHAR * 260)]

    k.Process32FirstW.argtypes = k.Process32NextW.argtypes = (w.HANDLE, ctypes.POINTER(Entry))
    snapshot, found = k.CreateToolhelp32Snapshot(2, 0), {}
    try:
        entry = Entry(size=ctypes.sizeof(Entry))
        more = k.Process32FirstW(snapshot, ctypes.byref(entry))
        while more:
            found[int(entry.pid)] = int(entry.parent)
            more = k.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        k.CloseHandle(snapshot)
    return found


def created(handle) -> int | None:
    """Creation time of a pinned process, even after the launcher has exited."""
    k, w = _kernel()
    times = [w.FILETIME() for _ in range(4)]
    if k.GetProcessTimes(int(handle), *[ctypes.byref(t) for t in times]):
        return times[0].dwHighDateTime << 32 | times[0].dwLowDateTime
    return None


def _described(k, w, handle, pid: int, tree: dict[int, int] | None = None) -> dict | None:
    born = created(handle)
    image, size, code = ctypes.create_unicode_buffer(32768), w.DWORD(32768), w.DWORD()
    if born is None \
            or not k.QueryFullProcessImageNameW(handle, 0, image, ctypes.byref(size)) \
            or not k.GetExitCodeProcess(handle, ctypes.byref(code)) or code.value != 259:   # STILL_ACTIVE
        return None
    return {"pid": pid, "created": born, "exe": os.path.normcase(image.value),
            "parent": (parents() if tree is None else tree).get(pid, 0)}


def identity(pid: int, handle=None, tree: dict[int, int] | None = None) -> dict | None:
    """A live process's stable identity: pid, creation time (FILETIME ticks), image path (case-folded) and
    the parent pid recorded at its creation. `None` once it has exited or cannot be read. `handle` reads a
    process this one started, whose handle it holds; `tree`, a `parents()` snapshot already taken, saves a
    caller that walks several processes a snapshot per process."""

    k, w = _kernel()
    if handle is not None:
        return _described(k, w, int(handle), pid, tree)
    opened = k.OpenProcess(QUERY, False, pid)
    if not opened:
        return None
    try:
        return _described(k, w, opened, pid, tree)
    finally:
        k.CloseHandle(opened)


def same(recorded: dict | None, now: dict | None) -> bool:
    """`now` is the process `recorded` names: the same pid, creation time and image. A reused pid is not."""

    return bool(recorded and now) and all(recorded[key] == now[key] for key in ("pid", "created", "exe"))


def exited(recorded: dict) -> bool | None:
    """The process `recorded` names has exited: its handle is signalled, its pid opens nothing, or it opens a
    process created at another time. `None` when Windows gives no answer, such as access denied."""

    k, _ = _kernel()
    handle = k.OpenProcess(QUERY | SYNCHRONIZE, False, recorded["pid"])
    if not handle:
        return True if ctypes.get_last_error() == INVALID_PARAMETER else None
    try:
        if k.WaitForSingleObject(handle, 0) == 0:
            return True
        now = identity(recorded["pid"], handle)
        return None if now is None else not same(recorded, now)
    finally:
        k.CloseHandle(handle)
