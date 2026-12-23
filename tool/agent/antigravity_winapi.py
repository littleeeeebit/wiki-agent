"""Handle-bound Windows ACLs, launch identities and job objects."""

from __future__ import annotations

from contextlib import contextmanager
import ctypes as c
from ctypes import wintypes as w
import os
from pathlib import Path
import re
import struct
import subprocess
import time
import uuid

from .antigravity_trust import verify_publisher


RC, WD, WO, DELETE, DELETE_CHILD = 0x20000, 0x40000, 0x80000, 0x10000, 0x40
ALL = 0x1f01ff
OWNER_RIGHTS = "S-1-3-4"
RESTRICTED = "S-1-5-12"


class RecoveryError(RuntimeError):
    """The recorded object cannot be safely reconciled; retain the journal."""


class ObjectDeletedError(FileNotFoundError):
    """NTFS confirmed the recorded file ID no longer exists on the same volume."""


class FileIdDescriptor(c.Structure):
    _fields_ = [("size", w.DWORD), ("kind", c.c_int), ("extended_id", c.c_byte * 16)]


class SidAttributes(c.Structure):
    _fields_ = [("sid", c.c_void_p), ("attributes", w.DWORD)]


class Startup(c.Structure):
    _fields_ = [("cb", w.DWORD), ("reserved", w.LPWSTR), ("desktop", w.LPWSTR), ("title", w.LPWSTR),
                ("position", w.DWORD * 4), ("characters", w.DWORD * 2), ("fill", w.DWORD),
                ("flags", w.DWORD), ("show", w.WORD), ("reserved_size", w.WORD),
                ("reserved_data", c.c_void_p), ("stdin", w.HANDLE), ("stdout", w.HANDLE), ("stderr", w.HANDLE)]

class Extended(c.Structure):
    _fields_ = [("startup", Startup), ("attributes", c.c_void_p)]

class Information(c.Structure):
    _fields_ = [("process", w.HANDLE), ("thread", w.HANDLE), ("pid", w.DWORD), ("tid", w.DWORD)]


class Windows:
    """Launch-owned tokens and kernel objects, plus handle-bound file ACL leases."""

    def __init__(self):
        if os.name != "nt":
            raise OSError("Antigravity ACL leases require Windows")
        self.k = c.WinDLL("kernel32", use_last_error=True)
        self.a = c.WinDLL("advapi32", use_last_error=True)
        self.paths = {}
        self.nt = c.WinDLL("ntdll")
        self.nt.NtSetSecurityObject.argtypes = [w.HANDLE, w.DWORD, c.c_void_p]
        self.nt.NtSetSecurityObject.restype = c.c_long
        self.nt.RtlNtStatusToDosError.argtypes = [c.c_long]
        self.nt.RtlNtStatusToDosError.restype = w.DWORD
        signatures = {
            "CreateFileW": (w.HANDLE, [w.LPCWSTR, w.DWORD, w.DWORD, c.c_void_p, w.DWORD, w.DWORD, w.HANDLE]),
            "OpenFileById": (w.HANDLE, [w.HANDLE, c.c_void_p, w.DWORD, w.DWORD, c.c_void_p, w.DWORD]),
            "CloseHandle": (w.BOOL, [w.HANDLE]),
            "GetFileInformationByHandleEx": (w.BOOL, [w.HANDLE, c.c_int, c.c_void_p, w.DWORD]),
            "LocalFree": (c.c_void_p, [c.c_void_p]),
            "GetCurrentProcess": (w.HANDLE, []),
            "CreateMutexW": (w.HANDLE, [c.c_void_p, w.BOOL, w.LPCWSTR]),
            "WaitForSingleObject": (w.DWORD, [w.HANDLE, w.DWORD]),
            "ReleaseMutex": (w.BOOL, [w.HANDLE]),
            "CreateDirectoryW": (w.BOOL, [w.LPCWSTR, c.c_void_p]),
            "MoveFileExW": (w.BOOL, [w.LPCWSTR, w.LPCWSTR, w.DWORD]),
            "OpenProcess": (w.HANDLE, [w.DWORD, w.BOOL, w.DWORD]),
            "GetProcessTimes": (w.BOOL, [w.HANDLE, *([c.c_void_p] * 4)]),
            "OpenJobObjectW": (w.HANDLE, [w.DWORD, w.BOOL, w.LPCWSTR]),
            "QueryInformationJobObject": (w.BOOL, [w.HANDLE, c.c_int, c.c_void_p, w.DWORD, c.c_void_p]),
            "CreateJobObjectW": (w.HANDLE, [c.c_void_p, w.LPCWSTR]),
            "SetInformationJobObject": (w.BOOL, [w.HANDLE, c.c_int, c.c_void_p, w.DWORD]),
            "AssignProcessToJobObject": (w.BOOL, [w.HANDLE, w.HANDLE]),
            "TerminateJobObject": (w.BOOL, [w.HANDLE, w.UINT]),
            "ResumeThread": (w.DWORD, [w.HANDLE]),
            "GetExitCodeProcess": (w.BOOL, [w.HANDLE, c.c_void_p]),
            "IsProcessInJob": (w.BOOL, [w.HANDLE, w.HANDLE, c.c_void_p]),
        }
        for name, (result, arguments) in signatures.items():
            function = getattr(self.k, name)
            function.restype, function.argtypes = result, arguments
        for name, result, arguments in (
            ("GetSecurityInfo", w.DWORD, [w.HANDLE, c.c_int, w.DWORD, *([c.c_void_p] * 5)]),
            ("GetSecurityDescriptorControl", w.BOOL, [c.c_void_p, c.c_void_p, c.c_void_p]),
            ("GetSecurityDescriptorDacl", w.BOOL, [c.c_void_p, c.c_void_p, c.c_void_p, c.c_void_p]),
            ("SetSecurityInfo", w.DWORD, [w.HANDLE, c.c_int, w.DWORD, *([c.c_void_p] * 4)]),
            ("GetAce", w.BOOL, [c.c_void_p, w.DWORD, c.c_void_p]),
            ("InitializeAcl", w.BOOL, [c.c_void_p, w.DWORD, w.DWORD]),
            ("AddAce", w.BOOL, [c.c_void_p, w.DWORD, w.DWORD, c.c_void_p, w.DWORD]),
            ("ConvertSidToStringSidW", w.BOOL, [c.c_void_p, c.c_void_p]),
            ("ConvertStringSidToSidW", w.BOOL, [w.LPCWSTR, c.c_void_p]),
            ("GetLengthSid", w.DWORD, [c.c_void_p]),
            ("ConvertStringSecurityDescriptorToSecurityDescriptorW", w.BOOL,
             [w.LPCWSTR, w.DWORD, c.c_void_p, c.c_void_p]),
            ("OpenProcessToken", w.BOOL, [w.HANDLE, w.DWORD, c.c_void_p]),
            ("GetTokenInformation", w.BOOL, [w.HANDLE, c.c_int, c.c_void_p, w.DWORD, c.c_void_p]),
            ("SetTokenInformation", w.BOOL, [w.HANDLE, c.c_int, c.c_void_p, w.DWORD]),
            ("DuplicateToken", w.BOOL, [w.HANDLE, c.c_int, c.c_void_p]),
            ("AccessCheck", w.BOOL, [c.c_void_p, w.HANDLE, w.DWORD, *([c.c_void_p] * 5)]),
            ("InitializeSecurityDescriptor", w.BOOL, [c.c_void_p, w.DWORD]),
            ("SetSecurityDescriptorDacl", w.BOOL, [c.c_void_p, w.BOOL, c.c_void_p, w.BOOL]),
            ("SetSecurityDescriptorOwner", w.BOOL, [c.c_void_p, c.c_void_p, w.BOOL]),
            ("SetSecurityDescriptorGroup", w.BOOL, [c.c_void_p, c.c_void_p, w.BOOL]),
            ("SetSecurityDescriptorControl", w.BOOL, [c.c_void_p, w.WORD, w.WORD]),
            ("CreateRestrictedToken", w.BOOL, [w.HANDLE, w.DWORD, w.DWORD, c.c_void_p, w.DWORD,
                                              c.c_void_p, w.DWORD, c.c_void_p, c.c_void_p]),
            ("LookupPrivilegeValueW", w.BOOL, [w.LPCWSTR, w.LPCWSTR, c.c_void_p]),
            ("AdjustTokenPrivileges", w.BOOL, [w.HANDLE, w.BOOL, c.c_void_p, w.DWORD, c.c_void_p, c.c_void_p]),
            ("IsTokenRestricted", w.BOOL, [w.HANDLE]),
        ):
            function = getattr(self.a, name)
            function.restype, function.argtypes = result, arguments
        token = w.HANDLE()
        self.check(self.a.OpenProcessToken(self.k.GetCurrentProcess(), 8, c.byref(token)))
        try:
            length = w.DWORD()
            self.a.GetTokenInformation(token, 1, None, 0, c.byref(length))
            data = c.create_string_buffer(length.value)
            self.check(self.a.GetTokenInformation(token, 1, data, length, c.byref(length)))
            self.user = self.sid_text(c.c_void_p.from_buffer(data))
            self.logons = [name for name, flags in self.token_groups(token, 2) if flags & 0xc0000000 == 0xc0000000]
        finally:
            self.k.CloseHandle(token)

    @staticmethod
    def check(ok):
        if not ok:
            raise c.WinError(c.get_last_error())

    def sid_text(self, sid):
        text = c.c_void_p()
        self.check(self.a.ConvertSidToStringSidW(sid, c.byref(text)))
        try:
            return c.wstring_at(text)
        finally:
            self.k.LocalFree(text)

    def ace(self, sid: str, mask: int, deny: bool = False) -> str:
        pointer = c.c_void_p()
        self.check(self.a.ConvertStringSidToSidW(sid, c.byref(pointer)))
        try:
            body = struct.pack("<I", mask) + c.string_at(pointer, self.a.GetLengthSid(pointer))
            return (struct.pack("<BBH", int(deny), 0, len(body) + 4) + body).hex()
        finally:
            self.k.LocalFree(pointer)

    @contextmanager
    def handle(self, path, access=RC | WD | 0x80, *, share=3):
        path = Path(path).absolute()
        handle = self.k.CreateFileW(str(path), access, share,
                                    None, 3, 0x02200000, None)
        if handle == w.HANDLE(-1).value:
            failure = c.WinError(c.get_last_error())
            failure.filename = str(path)
            raise failure
        try:
            attributes = c.create_string_buffer(8)
            self.check(self.k.GetFileInformationByHandleEx(handle, 9, attributes, 8))
            if struct.unpack_from("<I", attributes)[0] & 0x400:
                raise RecoveryError(f"Reparse point is not a lease object: {path}")
            self.paths[handle] = str(path)
            yield handle
        finally:
            self.paths.pop(handle, None)
            self.k.CloseHandle(handle)

    @contextmanager
    def handle_by_id(self, path, file_id_hex: str, access=RC | WD | 0x80, *, share=3):
        """Open a journaled object by its NTFS volume serial and 128-bit file ID."""
        try:
            raw = bytes.fromhex(file_id_hex)
        except ValueError as exc:
            raise RecoveryError(f"Invalid ACL object identity: {path}") from exc
        if len(raw) != 24:
            raise RecoveryError(f"Invalid ACL object identity: {path}")
        anchor = Path(path).absolute().anchor
        if not anchor:
            raise RecoveryError(f"Cannot resolve volume for ACL object: {path}")
        volume = self.k.CreateFileW(str(anchor), 0x80, 7, None, 3, 0x02200000, None)
        if volume == w.HANDLE(-1).value:
            failure = c.WinError(c.get_last_error())
            failure.filename = str(anchor)
            raise failure
        try:
            if bytes.fromhex(self.file_identity(volume))[:8] != raw[:8]:
                raise RecoveryError(f"ACL object volume changed: {path}")
            descriptor = FileIdDescriptor(c.sizeof(FileIdDescriptor), 2, (c.c_byte * 16)(*raw[8:]))
            handle = self.k.OpenFileById(volume, c.byref(descriptor), access, share, None, 0x02200000)
            if handle == w.HANDLE(-1).value:
                error = c.get_last_error()
                if error in (2, 3, 87):
                    raise ObjectDeletedError(error, "ACL object no longer exists on volume", str(path))
                failure = c.WinError(error)
                failure.filename = str(path)
                raise failure
        finally:
            self.k.CloseHandle(volume)
        try:
            attributes = c.create_string_buffer(8)
            self.check(self.k.GetFileInformationByHandleEx(handle, 9, attributes, 8))
            if struct.unpack_from("<I", attributes)[0] & 0x400:
                raise RecoveryError(f"Reparse point is not a lease object: {path}")
            if self.file_identity(handle) != file_id_hex:
                raise RecoveryError(f"ACL object identity mismatch on open by ID: {path}")
            self.paths[handle] = str(Path(path).absolute())
            yield handle
        finally:
            self.paths.pop(handle, None)
            self.k.CloseHandle(handle)

    def file_identity(self, handle):
        identity = c.create_string_buffer(24)
        self.check(self.k.GetFileInformationByHandleEx(handle, 18, identity, 24))
        return identity.raw.hex()

    @contextmanager
    def verified_image(self, path):
        """Keep the signed installed image open through process admission."""
        # An attributes-only open does not enforce Windows data sharing restrictions.
        with self.handle(path, access=0x80000000, share=1) as image:
            if self.verify_publisher is verify_publisher:
                verify_publisher(path, image)
            else:
                self.verify_publisher(path)
            yield image

    verify_publisher = staticmethod(verify_publisher)

    def snapshot(self, handle):
        identity = self.file_identity(handle)
        owner, group, acl, sd = (c.c_void_p() for _ in range(4))
        error = self.a.GetSecurityInfo(handle, 1, 7, c.byref(owner), c.byref(group), c.byref(acl), None, c.byref(sd))
        if error:
            raise c.WinError(error)
        try:
            if not acl.value:
                raise RecoveryError("A null DACL cannot be leased")
            control, revision = w.WORD(), w.DWORD()
            self.check(self.a.GetSecurityDescriptorControl(sd, c.byref(control), c.byref(revision)))
            count = struct.unpack_from("<H", c.string_at(acl, 8), 4)[0]
            aces = []
            for index in range(count):
                pointer = c.c_void_p()
                self.check(self.a.GetAce(acl, index, c.byref(pointer)))
                size = struct.unpack_from("<H", c.string_at(pointer, 4), 2)[0]
                aces.append(c.string_at(pointer, size).hex())
            return {"id": identity, "owner": self.sid_text(owner), "group": self.sid_text(group),
                    "control": control.value & 0x140c, "aces": aces}
        finally:
            self.k.LocalFree(sd)

    def set_aces(self, handle, aces):
        original = self.snapshot(handle)
        acl = self.acl(aces)
        sd = c.create_string_buffer(40)
        self.check(self.a.InitializeSecurityDescriptor(sd, 1))
        self.check(self.a.SetSecurityDescriptorDacl(sd, True, acl, bool(original["control"] & 8)))
        control = original["control"] & 0x1400
        # AUTO_INHERIT_REQ retains AUTO_INHERITED; the native handle API does not walk descendants.
        self.check(self.a.SetSecurityDescriptorControl(sd, 0x1500, control | (0x100 if control & 0x400 else 0)))
        status = self.nt.NtSetSecurityObject(handle, 4, sd)
        if status < 0:
            failure = c.WinError(self.nt.RtlNtStatusToDosError(status))
            failure.filename = self.paths[handle]
            raise failure

    def acl(self, aces):
        raw = b"".join(bytes.fromhex(ace) for ace in aces)
        acl = c.create_string_buffer(8 + len(raw))
        self.check(self.a.InitializeAcl(acl, len(acl), 4))
        if raw:
            self.check(self.a.AddAce(acl, 4, 0xffffffff, raw, len(raw)))
        return acl

    def access(self, snapshot, aces, token=None):
        """Evaluate proposed rights before a write, including implicit owner rights."""
        pointers = []
        base, impersonated = w.HANDLE(), w.HANDLE()
        try:
            for name in ("owner", "group"):
                pointer = c.c_void_p()
                self.check(self.a.ConvertStringSidToSidW(snapshot[name], c.byref(pointer)))
                pointers.append(pointer)
            if token is None:
                self.check(self.a.OpenProcessToken(self.k.GetCurrentProcess(), 10, c.byref(base)))
                token = base
            self.check(self.a.DuplicateToken(token, 2, c.byref(impersonated)))
            sd = c.create_string_buffer(40)
            acl = self.acl(aces)
            self.check(self.a.InitializeSecurityDescriptor(sd, 1))
            self.check(self.a.SetSecurityDescriptorOwner(sd, pointers[0], False))
            self.check(self.a.SetSecurityDescriptorGroup(sd, pointers[1], False))
            self.check(self.a.SetSecurityDescriptorDacl(sd, True, acl, False))
            mapping = (w.DWORD * 4)(0x120089, 0x120116, 0x1200a0, ALL)
            privileges, length = c.create_string_buffer(1024), w.DWORD(1024)
            granted, allowed = w.DWORD(), w.BOOL()
            self.check(self.a.AccessCheck(sd, impersonated, 0x02000000, mapping, privileges,
                                         c.byref(length), c.byref(granted), c.byref(allowed)))
            return granted.value if allowed.value else 0
        finally:
            for pointer in pointers:
                self.k.LocalFree(pointer)
            for handle in (base, impersonated):
                if handle:
                    self.k.CloseHandle(handle)

    def unelevated(self):
        token, elevated, length = w.HANDLE(), w.DWORD(), w.DWORD()
        self.check(self.a.OpenProcessToken(self.k.GetCurrentProcess(), 8, c.byref(token)))
        try:
            self.check(self.a.GetTokenInformation(token, 20, c.byref(elevated), c.sizeof(elevated), c.byref(length)))
            return not elevated.value
        finally:
            self.k.CloseHandle(token)

    def baseline_owner_access(self, handle):
        """A SID-only full-access lower bound is conclusive for these allow-only DACLs."""
        snapshot = self.snapshot(handle)
        if any(bytes.fromhex(ace)[0] != 0 for ace in snapshot["aces"]):
            raise RecoveryError(f"Baseline owner access needs an allow-only DACL: {self.paths[handle]}")
        class Luid(c.Structure):
            _fields_ = [("low", w.DWORD), ("high", w.LONG)]
        class Request(c.Structure):
            _fields_ = [("desired", w.DWORD), ("self_sid", c.c_void_p), ("types", c.c_void_p),
                        ("count", w.DWORD), ("arguments", c.c_void_p)]
        class Reply(c.Structure):
            _fields_ = [("count", w.DWORD), ("granted", c.POINTER(w.DWORD)),
                        ("sacl", c.POINTER(w.DWORD)), ("error", c.POINTER(w.DWORD))]
        authz = c.WinDLL("authz", use_last_error=True)
        authz.AuthzInitializeResourceManager.argtypes = [w.DWORD, c.c_void_p, c.c_void_p, c.c_void_p, w.LPCWSTR, c.c_void_p]
        authz.AuthzInitializeContextFromSid.argtypes = [w.DWORD, c.c_void_p, w.HANDLE, c.c_void_p, Luid, c.c_void_p, c.c_void_p]
        authz.AuthzAccessCheck.argtypes = [w.DWORD, w.HANDLE, c.c_void_p, w.HANDLE, c.c_void_p,
                                         c.c_void_p, w.DWORD, c.c_void_p, c.c_void_p]
        authz.AuthzFreeContext.argtypes = [w.HANDLE]
        authz.AuthzFreeResourceManager.argtypes = [w.HANDLE]
        owner, sd, manager, context = c.c_void_p(), c.c_void_p(), w.HANDLE(), w.HANDLE()
        error = self.a.GetSecurityInfo(handle, 1, 7, c.byref(owner), None, None, None, c.byref(sd))
        if error:
            raise c.WinError(error)
        try:
            self.check(authz.AuthzInitializeResourceManager(1, None, None, None, None, c.byref(manager)))
            # Skip group resolution: no S4U logon, privileges or network lookup is needed for this lower bound.
            self.check(authz.AuthzInitializeContextFromSid(2, owner, manager, None, Luid(), None, c.byref(context)))
            granted, sacl, result = w.DWORD(), w.DWORD(), w.DWORD()
            request = Request(0x02000000, None, None, 0, None)
            reply = Reply(1, c.pointer(granted), c.pointer(sacl), c.pointer(result))
            self.check(authz.AuthzAccessCheck(0, context, c.byref(request), None, sd, None, 0, c.byref(reply), None))
            if result.value:
                raise c.WinError(result.value)
            return granted.value
        finally:
            if context:
                authz.AuthzFreeContext(context)
            if manager:
                authz.AuthzFreeResourceManager(manager)
            self.k.LocalFree(sd)

    def token_groups(self, token, kind):
        length = w.DWORD()
        self.a.GetTokenInformation(token, kind, None, 0, c.byref(length))
        groups = c.create_string_buffer(length.value)
        self.check(self.a.GetTokenInformation(token, kind, groups, length, c.byref(length)))
        count = struct.unpack_from("<I", groups)[0]
        values = (SidAttributes * count).from_buffer(groups, c.alignment(SidAttributes))
        return [(self.sid_text(value.sid), value.attributes) for value in values]

    def restricting_sids(self, sid, low_candidate):
        if len(self.logons) != 1:
            raise RecoveryError("The Windows logon identity is unavailable")
        names = [sid, RESTRICTED, "S-1-1-0", "S-1-5-32-545", "S-1-5-4"]
        return names if low_candidate else [*names, self.user, "S-1-5-11", *self.logons]

    @contextmanager
    def restricted_token(self, sid, *, low_candidate=False):
        base, restricted = w.HANDLE(), w.HANDLE()
        pointers = []
        self.check(self.a.OpenProcessToken(self.k.GetCurrentProcess(), 0xf01ff, c.byref(base)))
        try:
            for name in self.restricting_sids(sid, low_candidate):
                pointer = c.c_void_p()
                self.check(self.a.ConvertStringSidToSidW(name, c.byref(pointer)))
                pointers.append(pointer)
            restrictions = (SidAttributes * len(pointers))(*(SidAttributes(p, 0) for p in pointers))
            self.check(self.a.CreateRestrictedToken(base, 1, 0, None, 0, None, len(restrictions),
                                                   restrictions, c.byref(restricted)))
            luid = c.c_uint64()
            self.check(self.a.LookupPrivilegeValueW(None, "SeChangeNotifyPrivilege", c.byref(luid)))
            privilege = struct.pack("<IQI", 1, luid.value, 4)
            self.check(self.a.AdjustTokenPrivileges(restricted, False, privilege, 0, None, None))
            if c.get_last_error():
                raise c.WinError(c.get_last_error())
            if low_candidate:
                label = c.c_void_p()
                self.check(self.a.ConvertStringSidToSidW("S-1-16-4096", c.byref(label)))
                pointers.append(label)
                mandatory = SidAttributes(label, 0x20)
                self.check(self.a.SetTokenInformation(restricted, 25, c.byref(mandatory),
                                                      c.sizeof(mandatory) + self.a.GetLengthSid(label)))
                with self.security(launch_sid=sid, access=0x10000000, kernel=True) as security:
                    present, defaulted, acl = w.BOOL(), w.BOOL(), c.c_void_p()
                    self.check(self.a.GetSecurityDescriptorDacl(security.sd, c.byref(present),
                                                               c.byref(acl), c.byref(defaulted)))
                    self.check(self.a.SetTokenInformation(restricted, 6, c.byref(acl), c.sizeof(acl)))
                # The worker can query its own token, never duplicate or adjust it.
                with self.security(launch_sid=sid, access=8, kernel=True) as security:
                    self.check(self.a.GetSecurityDescriptorDacl(security.sd, c.byref(present),
                                                               c.byref(acl), c.byref(defaulted)))
                    error = self.a.SetSecurityInfo(restricted, 6, 4, None, None, acl, None)
                    if error:
                        raise c.WinError(error)
            yield restricted.value
        finally:
            for pointer in pointers:
                self.k.LocalFree(pointer)
            for handle in (restricted, base):
                if handle:
                    self.k.CloseHandle(handle)

    @contextmanager
    def launch_token(self, sid, *, low_candidate=False):
        """Derive the file-lease token or the historical Low diagnostic candidate."""
        if not self.unelevated():
            raise RecoveryError("Antigravity launch requires the unelevated signed-in logon")
        with self.restricted_token(sid, low_candidate=low_candidate) as token:
            self.check_launch_token(token, sid, low_candidate=low_candidate)
            yield token

    @contextmanager
    def readonly_command_token(self, sid):
        """Read and verification commands use Low integrity across all descendants."""
        if not self.unelevated():
            raise RecoveryError("Antigravity command execution requires the unelevated signed-in logon")
        with self.restricted_token(sid, low_candidate=False) as token:
            label = c.c_void_p()
            self.check(self.a.ConvertStringSidToSidW("S-1-16-4096", c.byref(label)))
            try:
                mandatory = SidAttributes(label, 0x20)
                self.check(self.a.SetTokenInformation(token, 25, c.byref(mandatory),
                                                      c.sizeof(mandatory) + self.a.GetLengthSid(label)))
            finally:
                self.k.LocalFree(label)
            self.check_restriction(token, sid)
            yield token

    def set_low_integrity(self, path):
        """Mark an app-owned writable artifact or temp directory Low integrity for scoped commands."""
        sd = c.c_void_p()
        self.check(self.a.ConvertStringSecurityDescriptorToSecurityDescriptorW("S:(ML;OICI;NW;;;LW)", 1, c.byref(sd), None))
        try:
            present, defaulted, sacl = w.BOOL(), w.BOOL(), c.c_void_p()
            self.a.GetSecurityDescriptorSacl.argtypes = [c.c_void_p, c.POINTER(w.BOOL), c.POINTER(c.c_void_p), c.POINTER(w.BOOL)]
            self.a.GetSecurityDescriptorSacl.restype = w.BOOL
            self.check(self.a.GetSecurityDescriptorSacl(sd, c.byref(present), c.byref(sacl), c.byref(defaulted)))
            self.a.SetNamedSecurityInfoW.argtypes = [w.LPWSTR, c.c_int, w.DWORD, c.c_void_p, c.c_void_p, c.c_void_p, c.c_void_p]
            self.a.SetNamedSecurityInfoW.restype = w.DWORD
            error = self.a.SetNamedSecurityInfoW(str(Path(path).resolve(strict=True)), 1, 0x10, None, None, None, sacl)
            if error:
                raise c.WinError(error)
        finally:
            self.k.LocalFree(sd)

    def check_launch_token(self, token, sid, *, low_candidate=False):
        self.check_restriction(token, sid)
        for kind, expected in ((8, 1), (20, 0)):
            value, length = w.DWORD(), w.DWORD()
            self.check(self.a.GetTokenInformation(token, kind, c.byref(value), c.sizeof(value), c.byref(length)))
            if value.value != expected:
                raise RecoveryError("The provider token must be primary and unelevated")
        length = w.DWORD()
        self.a.GetTokenInformation(token, 25, None, 0, c.byref(length))
        label = c.create_string_buffer(length.value)
        self.check(self.a.GetTokenInformation(token, 25, label, length, c.byref(length)))
        if self.sid_text(c.c_void_p.from_buffer(label)) != ("S-1-16-4096" if low_candidate else "S-1-16-8192"):
            raise RecoveryError("Unexpected integrity level for this launch token")
        names = {name for name, _ in self.token_groups(token, 11)}
        if names != set(self.restricting_sids(sid, low_candidate)):
            raise RecoveryError("The provider token contains an unexpected restricting identity")
        self.a.GetTokenInformation(token, 3, None, 0, c.byref(length))
        privileges = c.create_string_buffer(length.value)
        self.check(self.a.GetTokenInformation(token, 3, privileges, length, c.byref(length)))
        if any(struct.unpack_from("<I", privileges, 12 + index * 12)[0] & 2
               for index in range(struct.unpack_from("<I", privileges)[0])):
            raise RecoveryError("The provider token has an enabled privilege")

    def check_process_image(self, process, expected):
        self.k.QueryFullProcessImageNameW.argtypes = [w.HANDLE, w.DWORD, w.LPWSTR, c.POINTER(w.DWORD)]
        path = c.create_unicode_buffer(32768)
        size = w.DWORD(len(path))
        self.check(self.k.QueryFullProcessImageNameW(process, 0, path, c.byref(size)))
        with self.handle(path.value, access=0x80) as actual:
            if self.file_identity(actual) != self.file_identity(expected):
                raise RecoveryError("The suspended process image differs from the selected executable")

    def command_line(self, process):
        """Inspect the suspended launch through its existing process handle."""
        class UnicodeString(c.Structure):
            _fields_ = [("length", w.USHORT), ("capacity", w.USHORT), ("address", c.c_void_p)]

        query = c.WinDLL("ntdll").NtQueryInformationProcess
        query.argtypes = [w.HANDLE, c.c_int, c.c_void_p, w.ULONG, c.POINTER(w.ULONG)]
        size = w.ULONG()
        query(process, 60, None, 0, c.byref(size))   # ProcessCommandLineInformation
        if not c.sizeof(UnicodeString) <= size.value <= 0x20000:
            raise RecoveryError("The suspended process command line is unavailable")
        buf = c.create_string_buffer(size.value)
        returned = w.ULONG()
        if query(process, 60, buf, c.sizeof(buf), c.byref(returned)) or not c.sizeof(UnicodeString) <= returned.value <= len(buf):
            raise RecoveryError("The suspended process command line could not be read")
        value = UnicodeString.from_buffer(buf)
        start = c.addressof(buf)
        if not value.address or value.length % 2 or value.length > value.capacity or not (
                start + c.sizeof(UnicodeString) <= value.address <= start + returned.value - value.length):
            raise RecoveryError("Invalid command line returned for the suspended process")
        return c.string_at(value.address, value.length).decode("utf-16-le")

    def check_command_line(self, process, argv):
        if self.command_line(process) != subprocess.list2cmdline(argv):
            raise RecoveryError("The suspended process command line differs from the selected invocation")

    def check_job_token(self, process, job, sid, *, low_candidate=False):
        admitted = w.BOOL()
        self.check(self.k.IsProcessInJob(process, job, c.byref(admitted)))
        if not admitted:
            raise RecoveryError("The suspended provider is not in its lifetime job")
        actual = w.HANDLE()
        self.check(self.a.OpenProcessToken(process, 8, c.byref(actual)))
        try:
            self.check_launch_token(actual, sid, low_candidate=low_candidate)
        finally:
            self.k.CloseHandle(actual)

    @contextmanager
    def suspended(self, token, sid, job, argv, cwd, env, *, image, low_candidate=False, debug_children=False):
        """Own the three ACP streams and a child atomically created in its lifetime job."""
        import msvcrt

        self.check_launch_token(token, sid, low_candidate=low_candidate)
        if not argv or Path(argv[0]).resolve(strict=True) != Path(argv[0]):
            raise ValueError("An absolute resolved executable is required")
        self.k.CreatePipe.argtypes = [c.c_void_p, c.c_void_p, c.c_void_p, w.DWORD]
        self.k.SetHandleInformation.argtypes = [w.HANDLE, w.DWORD, w.DWORD]
        self.k.InitializeProcThreadAttributeList.argtypes = [c.c_void_p, w.DWORD, w.DWORD, c.c_void_p]
        self.k.UpdateProcThreadAttribute.argtypes = [c.c_void_p, w.DWORD, c.c_size_t, c.c_void_p,
                                                    c.c_size_t, c.c_void_p, c.c_void_p]
        self.k.DeleteProcThreadAttributeList.argtypes = [c.c_void_p]
        self.a.CreateProcessAsUserW.argtypes = [w.HANDLE, w.LPCWSTR, w.LPWSTR, c.c_void_p, c.c_void_p,
                                               w.BOOL, w.DWORD, c.c_void_p, w.LPCWSTR, c.c_void_p, c.c_void_p]
        handles, streams, pipes, initialized = set(), [], [], False
        info, attributes = Information(), None
        try:
            for _ in range(3):
                reader, writer = w.HANDLE(), w.HANDLE()
                with self.security(launch_sid=sid, low=low_candidate) as security:
                    security.inherit = True
                    self.check(self.k.CreatePipe(c.byref(reader), c.byref(writer), c.byref(security), 0))
                handles.update((reader.value, writer.value))
                pipes.append((reader.value, writer.value))
            child = (w.HANDLE * 3)(pipes[0][0], pipes[1][1], pipes[2][1])
            parents = [pipes[0][1], pipes[1][0], pipes[2][0]]
            for handle in parents:
                self.check(self.k.SetHandleInformation(handle, 1, 0))
            size = c.c_size_t()
            self.k.InitializeProcThreadAttributeList(None, 2, 0, c.byref(size))
            attributes = c.create_string_buffer(size.value)
            self.check(self.k.InitializeProcThreadAttributeList(attributes, 2, 0, c.byref(size)))
            initialized = True
            jobs = (w.HANDLE * 1)(job)
            for key, value in ((0x20002, child), (0x2000d, jobs)):
                self.check(self.k.UpdateProcThreadAttribute(attributes, 0, key, c.byref(value),
                                                           c.sizeof(value), None, None))
            startup = Extended()
            startup.startup.cb, startup.startup.flags = c.sizeof(Extended), 0x101
            startup.startup.stdin, startup.startup.stdout, startup.startup.stderr = child
            startup.attributes = c.cast(attributes, c.c_void_p)
            environment = c.create_unicode_buffer("\0".join(f"{key}={value}" for key, value in sorted(
                env.items(), key=lambda item: item[0].upper())) + "\0\0")
            command = c.create_unicode_buffer(subprocess.list2cmdline(argv))
            with self.security(launch_sid=sid, access=0x1fffff, low=low_candidate, kernel=True) as security:
                self.check(self.a.CreateProcessAsUserW(token, argv[0], command, c.byref(security),
                    c.byref(security), True, 0x08080404 | int(debug_children), environment, str(cwd),
                    c.byref(startup), c.byref(info)))
            self.check_process_image(info.process, image)
            self.check_command_line(info.process, argv)
            self.check_job_token(info.process, job, sid, low_candidate=low_candidate)
            for handle in child:
                self.k.CloseHandle(handle)
                handles.remove(handle)
            for handle, mode in zip(parents, ("wb", "rb", "rb")):
                descriptor = msvcrt.open_osfhandle(handle, os.O_BINARY | (os.O_WRONLY if mode == "wb" else os.O_RDONLY))
                handles.remove(handle)
                streams.append(os.fdopen(descriptor, mode, buffering=0))
            yield info, streams
        finally:
            try:
                if info.process:
                    self.retire_job(job)
            finally:
                if info.process:
                    self.k.CloseHandle(info.thread)
                    self.k.CloseHandle(info.process)
                for stream in streams:
                    stream.close()
                for handle in handles:
                    self.k.CloseHandle(handle)
                if initialized:
                    self.k.DeleteProcThreadAttributeList(attributes)

    def check_restriction(self, token, sid):
        length = w.DWORD()
        names = {name for name, _ in self.token_groups(token, 11)}
        if not self.a.IsTokenRestricted(token) or not {sid, RESTRICTED} <= names or sid == self.user:
            raise RecoveryError("The restricted token does not contain this launch identity")
        self.a.GetTokenInformation(token, 3, None, 0, c.byref(length))
        privileges = c.create_string_buffer(length.value)
        self.check(self.a.GetTokenInformation(token, 3, privileges, length, c.byref(length)))
        luid = c.c_uint64()
        self.check(self.a.LookupPrivilegeValueW(None, "SeChangeNotifyPrivilege", c.byref(luid)))
        if any(struct.unpack_from("<Q", privileges, 4 + index * 12)[0] == luid.value
               for index in range(struct.unpack_from("<I", privileges)[0])):
            raise RecoveryError("The restricted token still has traversal bypass")

    @contextmanager
    def security(self, *, launch_sid=None, access=ALL, low=False, descendants=False, kernel=False):
        sd = c.c_void_p()
        if launch_sid is not None and not re.fullmatch(r"S-1-(?:[0-9]+-){1,14}[0-9]+", launch_sid):
            raise ValueError("Invalid launch identity")
        flags = "OICI" if descendants else ""
        grant = f"(A;{flags};0x{access:x};;;{launch_sid})" if launch_sid else f"(D;;FA;;;{RESTRICTED})"
        if descendants and launch_sid:
            # The runtime's own SID matches first. Other file-lease tokens also carry the user's SID.
            grant += f"(D;{flags};FA;;;{RESTRICTED})"
        owner_access = "GA" if kernel else "FA"
        sddl = f"D:P{grant}(A;{flags};RC;;;OW)(A;{flags};{owner_access};;;{self.user})(A;{flags};{owner_access};;;SY)"
        if low:
            sddl += "S:(ML;OICI;NW;;;LW)"
        self.check(self.a.ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl, 1, c.byref(sd), None))
        class Attributes(c.Structure):
            _fields_ = [("size", w.DWORD), ("sd", c.c_void_p), ("inherit", w.BOOL)]
        try:
            yield Attributes(c.sizeof(Attributes), sd, False)
        finally:
            self.k.LocalFree(sd)

    @contextmanager
    def locked(self, name, timeout_ms=30000):
        with self.security() as attributes:
            handle = self.k.CreateMutexW(c.byref(attributes), False, name)
        self.check(handle)
        try:
            if self.k.WaitForSingleObject(handle, timeout_ms) not in (0, 0x80):
                raise RecoveryError("Antigravity operation lock is unavailable")
            try:
                yield
            finally:
                self.k.ReleaseMutex(handle)
        finally:
            self.k.CloseHandle(handle)

    def private(self, path):
        with self.handle(path, RC | 0x80) as handle:
            actual = self.snapshot(handle)
        expected = [self.ace(RESTRICTED, ALL, True), self.ace(OWNER_RIGHTS, RC),
                    self.ace(self.user, ALL), self.ace("S-1-5-18", ALL)]
        if actual["owner"] != self.user or actual["aces"] != expected or not actual["control"] & 0x1000:
            raise RecoveryError(f"ACL journal object is not app-private: {path}")

    def private_directory(self, path):
        with self.security() as attributes:
            if not self.k.CreateDirectoryW(str(path), c.byref(attributes)):
                raise c.WinError(c.get_last_error())

    def runtime_directory(self, path, sid, *, low_candidate=False):
        with self.security(launch_sid=sid, low=low_candidate, descendants=True) as attributes:
            self.check(self.k.CreateDirectoryW(str(path), c.byref(attributes)))

    def process_stamp(self, pid):
        handle = self.k.OpenProcess(0x1000, False, pid)
        if not handle:
            if c.get_last_error() == 87:
                return None
            raise c.WinError(c.get_last_error())
        try:
            times = [c.c_uint64() for _ in range(4)]
            self.check(self.k.GetProcessTimes(handle, *(c.byref(t) for t in times)))
            return times[0].value if not times[1].value else None
        finally:
            self.k.CloseHandle(handle)

    def job_count(self, job):
        accounting = c.create_string_buffer(48)
        self.check(self.k.QueryInformationJobObject(job, 1, accounting, len(accounting), None))
        return struct.unpack_from("<I", accounting, 40)[0]

    def retire_job(self, job):
        self.check(self.k.TerminateJobObject(job, 130))
        deadline = time.monotonic() + 5
        while self.job_count(job):
            if time.monotonic() >= deadline:
                raise RecoveryError("The restricted lifetime job still has survivors")
            time.sleep(0.02)

    def job_empty(self, name):
        handle = self.k.OpenJobObjectW(4, False, name)
        if not handle:
            if c.get_last_error() == 2:
                return True
            raise c.WinError(c.get_last_error())
        try:
            return self.job_count(handle) == 0
        finally:
            self.k.CloseHandle(handle)

    @contextmanager
    def lifetime(self):
        from common.process import _Limits
        name = "Local\\wiki-agent-session-" + uuid.uuid4().hex
        with self.security() as attributes:
            handle = self.k.CreateJobObjectW(c.byref(attributes), name)
        self.check(handle)
        try:
            limits = _Limits(flags=0x2000)
            self.check(self.k.SetInformationJobObject(handle, 9, c.byref(limits), c.sizeof(limits)))
            yield name, handle
        finally:
            self.k.CloseHandle(handle)
