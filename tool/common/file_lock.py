"""Nonblocking file lock shared by the verification runner and credential vault."""

import os
from contextlib import contextmanager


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
