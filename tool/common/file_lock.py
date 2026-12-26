"""Exclusive file locks and nonblocking readers of replaceable records."""

import os
from contextlib import contextmanager


def shared_reader(path, flags):
    """Allow the publisher to delete an open snapshot on Windows (replacement still needs coordination)."""
    if os.name != "nt":
        return os.open(path, flags)
    import _winapi
    import msvcrt

    share_all = 7  # FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE
    handle = _winapi.CreateFile(path, _winapi.GENERIC_READ, share_all, 0, _winapi.OPEN_EXISTING, 0, 0)
    try:
        return msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except BaseException:
        _winapi.CloseHandle(handle)
        raise


class Pending(RuntimeError):
    """Preparation or interrupted work needs attention, not an implementation repair."""


@contextmanager
def locked(path):
    """Keep the lock file and refuse a second owner promptly."""
    with path.open("a+b") as handle:
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (BlockingIOError, PermissionError) as exc:
            raise Pending("이 저장소의 다른 최종 검증이 진행 중입니다. 중복 실행하지 않았습니다") from exc
        try:
            yield
        finally:
            handle.seek(0)
            if os.name == "nt":
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
