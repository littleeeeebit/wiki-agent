"""Windows credentials share one account vault, including across unrelated repositories and processes."""

import ctypes
import os
import time
from contextlib import ExitStack, contextmanager
from ctypes import wintypes

import owner_data
from common.file_lock import Pending, locked
from common import is_junction

LOCK_SECONDS = 60
GENERIC, LOCAL_MACHINE, NOT_FOUND = 1, 2, 1168


def target(name: str) -> str:
    return name if name.startswith("wiki-agent/") else f"wiki-agent release key {name}"


class _Credential(ctypes.Structure):   # CREDENTIALW
    _fields_ = [("Flags", wintypes.DWORD), ("Type", wintypes.DWORD), ("TargetName", wintypes.LPWSTR),
                ("Comment", wintypes.LPWSTR), ("LastWritten", wintypes.FILETIME),
                ("CredentialBlobSize", wintypes.DWORD), ("CredentialBlob", ctypes.c_void_p),
                ("Persist", wintypes.DWORD), ("AttributeCount", wintypes.DWORD), ("Attributes", ctypes.c_void_p),
                ("TargetAlias", wintypes.LPWSTR), ("UserName", wintypes.LPWSTR)]


def _advapi():
    if os.name != "nt":
        raise ValueError("정식 서명 키의 비밀번호는 Windows 자격 증명 관리자에만 둔다")
    return ctypes, ctypes.WinDLL("advapi32", use_last_error=True)


@contextmanager
def credentials():
    """Serialize reads too: concurrent native calls can lose writes to unrelated targets."""

    ctypes, api = _advapi()
    if (local := owner_data.known(owner_data.LOCAL)) is None:
        raise OSError("자격 증명 잠금에 쓸 실제 사용자 폴더를 확인하지 못했다")
    folder = (local / "wiki-agent-data" / "credential-manager").absolute()
    if os.path.normcase(os.path.realpath(folder)) != os.path.normcase(str(folder)) or \
            folder.is_symlink() or is_junction(folder):
        raise OSError("자격 증명 잠금 경로가 링크를 거친다")
    folder.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + LOCK_SECONDS
    with ExitStack() as stack:
        while True:
            try:
                stack.enter_context(locked(folder / "lock"))
                break
            except Pending:
                if time.monotonic() >= deadline:
                    raise OSError("다른 요청이 자격 증명 저장소를 쓰고 있다 — 끝난 뒤 다시 하라") from None
                time.sleep(0.2)
        yield ctypes, api


def secret_read(name: str) -> str | None:
    with credentials() as (ctypes, a):
        found = ctypes.POINTER(_Credential)()
        if not a.CredReadW(target(name), GENERIC, 0, ctypes.byref(found)):
            if ctypes.get_last_error() == NOT_FOUND:
                return None
            raise OSError(f"자격 증명을 읽지 못했다: {ctypes.get_last_error()}")
        try:
            blob = found.contents
            return ctypes.string_at(blob.CredentialBlob, blob.CredentialBlobSize).decode("utf-16-le")
        finally:
            a.CredFree(found)


def secret_write(name: str, value: str) -> None:
    with credentials() as (ctypes, a):
        data = value.encode("utf-16-le")
        blob = ctypes.create_string_buffer(data, len(data))
        cred = _Credential(Type=GENERIC, TargetName=target(name), CredentialBlobSize=len(data),
                           CredentialBlob=ctypes.cast(blob, ctypes.c_void_p), Persist=LOCAL_MACHINE,
                           UserName="wiki-agent")
        if not a.CredWriteW(ctypes.byref(cred), 0):
            raise OSError(f"자격 증명을 쓰지 못했다: {ctypes.get_last_error()}")


def secret_delete(name: str) -> bool:
    with credentials() as (ctypes, a):
        if not (done := a.CredDeleteW(target(name), GENERIC, 0)) and ctypes.get_last_error() != NOT_FOUND:
            raise OSError(f"자격 증명을 지우지 못했다: {ctypes.get_last_error()}")
        return bool(done)


def names(prefix: str, *, strict=False) -> list[str]:
    try:
        with credentials() as (ctypes, a):
            count = ctypes.c_uint32()
            found = ctypes.POINTER(ctypes.POINTER(_Credential))()
            if not a.CredEnumerateW(prefix + "*", 0, ctypes.byref(count), ctypes.byref(found)):
                if strict and ctypes.get_last_error() != NOT_FOUND:
                    raise OSError("자격 증명 목록을 읽지 못했습니다.")
                return []
            try:
                return sorted(found[i].contents.TargetName[len(prefix):] for i in range(count.value))
            finally:
                a.CredFree(found)
    except (ValueError, OSError):   # unavailable or busy: listing never bypasses the vault lock
        if strict:
            raise
        return []
