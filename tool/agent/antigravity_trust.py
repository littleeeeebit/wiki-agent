"""Embedded Authenticode verification for the locked Antigravity executable."""

import ctypes as c
from ctypes import wintypes as w
import threading
import uuid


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


def _google_signer(trust, state):
    data = trust.WTHelperProvDataFromStateData
    data.argtypes, data.restype = [w.HANDLE], c.c_void_p
    signer = trust.WTHelperGetProvSignerFromChain
    signer.argtypes, signer.restype = [c.c_void_p, w.DWORD, w.BOOL, w.DWORD], c.c_void_p
    leaf = trust.WTHelperGetProvCertFromChain
    leaf.argtypes, leaf.restype = [c.c_void_p, w.DWORD], c.POINTER(ProviderCert)
    provider = state and data(state)
    chain = provider and signer(provider, 0, False, 0)
    cert = chain and leaf(chain, 0)
    if not cert or not cert.contents.cert:
        return False
    name = c.WinDLL("crypt32").CertGetNameStringW
    name.argtypes = [c.c_void_p, w.DWORD, w.DWORD, c.c_void_p, w.LPWSTR, w.DWORD]
    name.restype = w.DWORD
    buf = c.create_unicode_buffer(256)
    length = name(cert.contents.cert, 4, 0, None, buf, len(buf))
    return length == len("Google LLC") + 1 and buf.value == "Google LLC"


def _verify(path, image, flags):
    trust = c.WinDLL("wintrust")
    verify = trust.WinVerifyTrust
    verify.argtypes = [w.HWND, c.c_void_p, c.POINTER(TrustData)]
    verify.restype = w.LONG
    action = c.create_string_buffer(uuid.UUID("00AAC56B-CD44-11d0-8CC2-00C04FC295EE").bytes_le)
    info = FileInfo(c.sizeof(FileInfo), str(path), image)
    data = TrustData(size=c.sizeof(TrustData), ui=2, revocation=1, choice=1,
                     file=c.pointer(info), action=1, flags=flags)
    try:
        status = verify(None, action, c.byref(data)) & 0xffffffff
        if status == 0 and not _google_signer(trust, data.state):
            raise ValueError(INVALID)
        return status
    finally:
        data.action = 2  # WTD_STATEACTION_CLOSE
        verify(None, action, c.byref(data))


INVALID = "Antigravity CLI의 Google 게시자 서명이 유효하지 않습니다"
CHAIN_EXCLUDE_ROOT = 0x80
CACHE_ONLY = 0x1000
REVOCATION_UNAVAILABLE = {0x800B010E, 0x80092012, 0x80092013}


def verify_publisher(path, image=None):
    status = _verify(path, image, CHAIN_EXCLUDE_ROOT | CACHE_ONLY)
    if status in REVOCATION_UNAVAILABLE:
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
        except Exception as exc:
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
    if isinstance(result[0], Exception):
        raise result[0]
    return result[0]
