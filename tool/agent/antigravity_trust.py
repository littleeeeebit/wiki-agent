"""Embedded Authenticode verification for the locked Antigravity executable."""

import ctypes as c
from ctypes import wintypes as w
import threading
import uuid


INVALID_HANDLE_VALUE = w.HWND(-1)
_binding_lock = threading.Lock()
_bindings = None


class FileInfo(c.Structure):
    _fields_ = [("size", w.DWORD), ("path", w.LPCWSTR), ("file", w.HANDLE), ("subject", c.c_void_p)]


class TrustData(c.Structure):
    _fields_ = [
        ("size", w.DWORD), ("policy", c.c_void_p), ("sip", c.c_void_p),
        ("ui", w.DWORD), ("revocation", w.DWORD), ("choice", w.DWORD),
        ("file", c.POINTER(FileInfo)), ("action", w.DWORD), ("state", w.HANDLE),
        ("url", w.LPCWSTR), ("flags", w.DWORD), ("context", w.DWORD), ("settings", c.c_void_p),
    ]


class ProviderCert(c.Structure):
    # Only the prefix of the provider-owned CRYPT_PROVIDER_CERT is read.
    _fields_ = [("size", w.DWORD), ("cert", c.c_void_p)]


def _libraries():
    global _bindings
    with _binding_lock:
        if _bindings is None:
            _bindings = _bind()
        return _bindings


def _bind():
    trust = c.WinDLL("wintrust")
    verify = trust.WinVerifyTrust
    verify.argtypes = [w.HWND, c.c_void_p, c.POINTER(TrustData)]
    verify.restype = w.LONG
    data = trust.WTHelperProvDataFromStateData
    data.argtypes, data.restype = [w.HANDLE], c.c_void_p
    signer = trust.WTHelperGetProvSignerFromChain
    signer.argtypes, signer.restype = [c.c_void_p, w.DWORD, w.BOOL, w.DWORD], c.c_void_p
    leaf = trust.WTHelperGetProvCertFromChain
    leaf.argtypes, leaf.restype = [c.c_void_p, w.DWORD], c.POINTER(ProviderCert)
    crypt = c.WinDLL("crypt32")
    name = crypt.CertGetNameStringW
    name.argtypes = [c.c_void_p, w.DWORD, w.DWORD, c.c_void_p, w.LPWSTR, w.DWORD]
    name.restype = w.DWORD
    return trust, crypt


def _google_signer(state):
    trust, crypt = _libraries()
    provider = state and trust.WTHelperProvDataFromStateData(state)
    chain = provider and trust.WTHelperGetProvSignerFromChain(provider, 0, False, 0)
    cert = chain and trust.WTHelperGetProvCertFromChain(chain, 0)
    if not cert or not cert.contents.cert:
        return False
    buf = c.create_unicode_buffer(256)
    length = crypt.CertGetNameStringW(cert.contents.cert, 4, 0, None, buf, len(buf))
    return length == len("Google LLC") + 1 and buf.value == "Google LLC"


def _verify(path, image, flags):
    trust, _ = _libraries()
    verify = trust.WinVerifyTrust
    action = c.create_string_buffer(uuid.UUID("00AAC56B-CD44-11d0-8CC2-00C04FC295EE").bytes_le)
    info = FileInfo(c.sizeof(FileInfo), str(path), image)
    data = TrustData(size=c.sizeof(TrustData), ui=2, revocation=1, choice=1,
                     file=c.pointer(info), action=1, flags=flags)
    try:
        status = verify(INVALID_HANDLE_VALUE, action, c.byref(data)) & 0xffffffff
        if status == 0 and not _google_signer(data.state):
            raise ValueError(INVALID)
        return status
    finally:
        data.action = 2  # WTD_STATEACTION_CLOSE
        verify(INVALID_HANDLE_VALUE, action, c.byref(data))


INVALID = "Antigravity CLI의 Google 게시자 서명이 유효하지 않습니다"
CHAIN_EXCLUDE_ROOT = 0x80
CACHE_ONLY = 0x1000
CACHE_MISS = {0x800B010A, 0x800B010E, 0x80092012, 0x80092013}


def verify_publisher(path, image=None):
    status = _verify(path, image, CHAIN_EXCLUDE_ROOT | CACHE_ONLY)
    if status in CACHE_MISS:
        status = _online(path, image)
    if status:
        raise ValueError(INVALID)


def _online(path, image):
    import _winapi

    # WinVerifyTrust has no caller deadline. Keep its own lock until the native call returns.
    process = _winapi.GetCurrentProcess()
    duplicate = image and _winapi.DuplicateHandle(process, image, process, 0, False, _winapi.DUPLICATE_SAME_ACCESS)
    result = []

    def check():
        try:
            result.append(_verify(path, duplicate, CHAIN_EXCLUDE_ROOT))
        except BaseException as exc:
            result.append(exc)
        finally:
            if duplicate:
                _winapi.CloseHandle(duplicate)

    thread = threading.Thread(target=check, daemon=True)
    try:
        thread.start()
    except BaseException:
        if duplicate:
            _winapi.CloseHandle(duplicate)
        raise
    thread.join(30)
    if thread.is_alive():
        raise ValueError(INVALID)
    if isinstance(result[0], BaseException):
        raise result[0]
    return result[0]
