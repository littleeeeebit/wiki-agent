"""Windows launch ACL leases. No provider may run until its entire lease is acquired.

The journal is a write-ahead record of ACE contributions, never a descriptor to
restore over somebody else's edits. Recovery uses the same lock and file IDs.
"""

from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
import ctypes as c
from ctypes import wintypes as w
import json
import os
from pathlib import Path
import struct
import time
import uuid


RC, WD, WO, DELETE, DELETE_CHILD = 0x20000, 0x40000, 0x80000, 0x10000, 0x40
ALL = 0x1f01ff
OWNER_RIGHTS = "S-1-3-4"
RESTRICTED = "S-1-5-12"


class RecoveryError(RuntimeError):
    """The recorded object cannot be safely reconciled; retain the journal."""


class Windows:
    """Only handle-based file security operations; no elevation or ownership changes."""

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
        }
        for name, (result, arguments) in signatures.items():
            function = getattr(self.k, name)
            function.restype, function.argtypes = result, arguments
        for name, result, arguments in (
            ("GetSecurityInfo", w.DWORD, [w.HANDLE, c.c_int, w.DWORD, *([c.c_void_p] * 5)]),
            ("GetSecurityDescriptorControl", w.BOOL, [c.c_void_p, c.c_void_p, c.c_void_p]),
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
    def handle(self, path, access=RC | WD | 0x80, *, pin=True):
        path = Path(path).absolute()
        handle = self.k.CreateFileW(str(path), access, 3 if pin else 7,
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

    def snapshot(self, handle):
        identity = c.create_string_buffer(24)
        self.check(self.k.GetFileInformationByHandleEx(handle, 18, identity, 24))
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
            return {"id": identity.raw.hex(), "owner": self.sid_text(owner), "group": self.sid_text(group),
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

    @contextmanager
    def restricted_token(self, sid):
        class SidAttributes(c.Structure):
            _fields_ = [("sid", c.c_void_p), ("attributes", w.DWORD)]
        base, restricted = w.HANDLE(), w.HANDLE()
        pointers = []
        self.check(self.a.OpenProcessToken(self.k.GetCurrentProcess(), 0xf01ff, c.byref(base)))
        try:
            length = w.DWORD()
            self.a.GetTokenInformation(base, 2, None, 0, c.byref(length))
            groups = c.create_string_buffer(length.value)
            self.check(self.a.GetTokenInformation(base, 2, groups, length, c.byref(length)))
            count = struct.unpack_from("<I", groups)[0]
            values = (SidAttributes * count).from_buffer(groups, c.alignment(SidAttributes))
            logon = [self.sid_text(value.sid) for value in values if value.attributes & 0xc0000000 == 0xc0000000]
            if len(logon) != 1:
                raise RecoveryError("The Windows logon identity is unavailable")
            names = [sid, self.user, RESTRICTED, "S-1-1-0", "S-1-5-32-545", "S-1-5-11", "S-1-5-4", *logon]
            for name in names:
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
            yield restricted.value
        finally:
            for pointer in pointers:
                self.k.LocalFree(pointer)
            for handle in (restricted, base):
                if handle:
                    self.k.CloseHandle(handle)

    def check_restriction(self, token, sid):
        length = w.DWORD()
        self.a.GetTokenInformation(token, 11, None, 0, c.byref(length))
        data = c.create_string_buffer(length.value)
        self.check(self.a.GetTokenInformation(token, 11, data, length, c.byref(length)))
        count = struct.unpack_from("<I", data)[0]
        alignment = c.alignment(c.c_void_p)
        stride = (c.sizeof(c.c_void_p) + 4 + alignment - 1) // alignment * alignment
        names = {self.sid_text(c.c_void_p.from_buffer(data, alignment + index * stride)) for index in range(count)}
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
    def security(self):
        sd = c.c_void_p()
        sddl = f"D:P(D;;FA;;;{RESTRICTED})(A;;RC;;;OW)(A;;FA;;;{self.user})(A;;FA;;;SY)"
        self.check(self.a.ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl, 1, c.byref(sd), None))
        class Attributes(c.Structure):
            _fields_ = [("size", w.DWORD), ("sd", c.c_void_p), ("inherit", w.BOOL)]
        try:
            yield Attributes(c.sizeof(Attributes), sd, False)
        finally:
            self.k.LocalFree(sd)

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

    def job_empty(self, name):
        handle = self.k.OpenJobObjectW(4, False, name)
        if not handle:
            if c.get_last_error() == 2:
                return True
            raise c.WinError(c.get_last_error())
        try:
            accounting = c.create_string_buffer(48)
            self.check(self.k.QueryInformationJobObject(handle, 1, accounting, len(accounting), None))
            return struct.unpack_from("<I", accounting, 40)[0] == 0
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


def _same_object(current, original):
    return all(current[key] == original[key] for key in ("id", "owner", "group", "control"))


def _without(current, contributions, path):
    """Remove only our ACE counts, preserving order and unrelated later additions."""
    removed = Counter(contributions)
    counts = Counter(current)
    for ace, count in removed.items():
        if counts[ace] < count:
            raise RecoveryError(f"ACL contribution changed: {path}")
    result = list(current)
    for ace, count in removed.items():
        for _ in range(count):
            result.remove(ace)
    return result


class Leases:
    """Shared per-user write-ahead journal; each entry belongs to one lifetime job."""

    def __init__(self, directory: Path):
        self.win = Windows()
        self.directory = Path(directory).absolute()
        self.file = self.directory / "leases.json"
        self.mutex = "Local\\wiki-agent-agy-acl-" + self.win.user

    @contextmanager
    def locked(self):
        with self.win.security() as attributes:
            handle = self.win.k.CreateMutexW(c.byref(attributes), False, self.mutex)
        self.win.check(handle)
        try:
            if self.win.k.WaitForSingleObject(handle, 30000) not in (0, 0x80):
                raise RecoveryError("Antigravity ACL journal lock is unavailable")
            try:
                created = False
                if not self.directory.exists():
                    self.win.private_directory(self.directory)
                    created = True
                with self.win.handle(self.directory, RC | 0x80, pin=True):
                    self.win.private(self.directory)
                    if created:
                        self.save({"version": 1, "leases": {}, "objects": {}})
                    yield
            finally:
                self.win.k.ReleaseMutex(handle)
        finally:
            self.win.k.CloseHandle(handle)

    def read(self):
        try:
            with self.win.handle(self.file, RC | 0x81):
                self.win.private(self.file)
                if self.file.stat().st_size > 8_000_000:
                    raise RecoveryError(f"ACL recovery journal is too large: {self.file}")
                data = json.loads(self.file.read_text(encoding="utf-8"))
        except (ValueError, OSError) as exc:
            raise RecoveryError(f"Cannot read ACL recovery journal: {self.file}") from exc
        if not isinstance(data, dict):
            raise RecoveryError(f"Invalid ACL recovery journal: {self.file}")
        if data.get("blocked"):
            incident = data["blocked"]
            affected = ", ".join(entry["path"] for entry in incident.get("objects", []))
            raise RecoveryError(f"Unresolved ACL recovery incident: {self.file}: {incident['reason']}; {affected}")
        if data.get("version") != 1 or set(data) != {"version", "leases", "objects"} \
                or not isinstance(data["leases"], dict) or not isinstance(data["objects"], dict):
            raise RecoveryError(f"Invalid ACL recovery journal: {self.file}")
        return data

    def save(self, data):
        temporary = self.directory / (uuid.uuid4().hex + ".tmp")
        with self.win.security() as attributes:
            handle = self.win.k.CreateFileW(str(temporary), 0x40000000, 0, c.byref(attributes), 1, 0x80000000, None)
        if handle == w.HANDLE(-1).value:
            raise c.WinError(c.get_last_error())
        import msvcrt
        with os.fdopen(msvcrt.open_osfhandle(handle, os.O_WRONLY | os.O_BINARY), "wb") as stream:
            stream.write(json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
            stream.flush()
            os.fsync(stream.fileno())
        self.win.check(self.win.k.MoveFileExW(str(temporary), str(self.file), 9))

    def acquire(self, sid: str, job: str, objects: list[tuple[Path, int, bool]], *, token: int):
        """Objects carry exact deny or allow masks; shared inputs must be listed too."""
        with self.locked():
            data = self.read()
            self._recover(data)
            if not isinstance(token, int) or not token or any(held["sid"] == sid for held in data["leases"].values()):
                raise RecoveryError("A fresh restricted token and unique launch SID are required")
            self.win.check_restriction(token, sid)
            targets = {Path(path).resolve(strict=True): (mask, deny) for path, mask, deny in objects}
            parents = set(self.directory.parents) | {p for path in targets for p in path.parents}
            anchors = []
            for parent in sorted(parents, key=lambda path: (len(path.parts), str(path))):
                if parent in targets:
                    continue
                with self.win.handle(parent, RC | 0x80) as handle:
                    snapshot = self.win.snapshot(handle)
                    if self.win.access(snapshot, snapshot["aces"], token) & (DELETE | DELETE_CHILD | WD | WO):
                        anchors.append((parent, DELETE | DELETE_CHILD | WD | WO, True))
            lease = uuid.uuid4().hex
            data["leases"][lease] = {"sid": sid, "job": job, "pid": os.getpid(),
                                      "created": self.win.process_stamp(os.getpid()), "objects": [], "retired": False}
            try:
                for path, mask, deny in [*anchors, *((path, *grant) for path, grant in targets.items())]:
                    path = str(Path(path).resolve(strict=True))
                    with self.win.handle(path) as handle:
                        current = self.win.snapshot(handle)
                        key = current["id"]
                        if key in data["leases"][lease]["objects"]:
                            raise RecoveryError(f"Duplicate lease object: {path}")
                        entry = data["objects"].get(key)
                        if entry and (entry["path"] != path or not _same_object(current, entry["original"])):
                            raise RecoveryError(f"ACL object identity changed: {path}")
                        if entry is None:
                            entry = {"path": path, "original": current, "shared": [], "leases": {}, "pending": None}
                        private = [self.win.ace(sid, mask, deny)] if deny else [
                            self.win.ace(sid, WD | WO | DELETE | 0x156, True), self.win.ace(sid, mask)]
                        added = list(private)
                        if not entry["leases"]:
                            owner_sid = bytes.fromhex(self.win.ace(OWNER_RIGHTS, RC))[8:]
                            if not any(bytes.fromhex(ace)[8:] == owner_sid for ace in current["aces"]):
                                entry["shared"] = [ace for ace in (self.win.ace(OWNER_RIGHTS, RC),
                                    self.win.ace(current["owner"], RC | WD)) if ace not in current["aces"]]
                                added.extend(entry["shared"])
                        after = added + current["aces"]
                        old_access = self.win.access(current, current["aces"])
                        new_access = self.win.access(current, after)
                        if not old_access & WD or new_access != old_access or new_access & (RC | WD | 0x80) != RC | WD | 0x80:
                            raise RecoveryError(f"Proposed ACL loses owner or recovery access: {path}")
                        restricted = self.win.access(current, after, token)
                        if restricted & (mask if deny else WD | WO | DELETE | 0x156):
                            raise RecoveryError(f"Proposed ACL does not confine the restricted token: {path}")
                        data["objects"][key] = entry
                        entry["leases"][lease] = private
                        data["leases"][lease]["objects"].append(key)
                        entry["pending"] = {"before": current["aces"], "after": after, "lease": lease, "release": False}
                        self.save(data)
                        self.win.set_aces(handle, after)
                        self._verify(path, current, after)
                        entry["pending"] = None
                        self.save(data)
                return lease
            except BaseException:
                data["leases"][lease]["retired"] = True
                self.save(data)
                self._release(data, lease)
                raise

    def _verify(self, path, original, aces):
        # A fresh open proves restoration does not depend on our retained handle.
        with self.win.handle(path, RC | WD | 0x80) as reopened:
            actual = self.win.snapshot(reopened)
        if not _same_object(actual, original) or actual["aces"] != aces:
            raise RecoveryError(f"ACL readback or restoration access failed: {path}")

    def release(self, lease, *, retired: bool):
        if not retired:
            raise RecoveryError("Retire the process grant before releasing its ACL lease")
        with self.locked():
            data = self.read()
            if lease not in data["leases"]:
                return
            data["leases"][lease]["retired"] = True
            self.save(data)
            self._release(data, lease)

    def _settle(self, data, key, handle, *, retiring=False):
        entry = data["objects"][key]
        current = self.win.snapshot(handle)
        if not _same_object(current, entry["original"]):
            raise RecoveryError(f"ACL object was replaced or security identity changed: {entry['path']}")
        pending = entry["pending"]
        if pending:
            if current["aces"] == pending["before"]:
                if not pending["release"]:
                    if not retiring:
                        raise RecoveryError(f"Live ACL acquisition was not committed: {entry['path']}")
                    self._forget(data, key, pending["lease"])
                    self.save(data)
                    return current
                self.win.set_aces(handle, pending["after"])
                self._verify(entry["path"], current, pending["after"])
            elif current["aces"] != pending["after"]:
                raise RecoveryError(f"Unacknowledged ACL write conflicts with current ACL: {entry['path']}")
            entry["pending"] = None
            if pending["release"]:
                self._forget(data, key, pending["lease"])
            self.save(data)
        return self.win.snapshot(handle)

    @staticmethod
    def _forget(data, key, lease):
        entry = data["objects"][key]
        entry["pending"] = None
        del entry["leases"][lease]
        data["leases"][lease]["objects"].remove(key)
        if not entry["leases"]:
            del data["objects"][key]

    def _release(self, data, lease):
        held = data["leases"][lease]
        deadline = time.monotonic() + 2
        while not self.win.job_empty(held["job"]):
            if time.monotonic() >= deadline:
                raise RecoveryError(f"Antigravity job still has processes: {held['job']}")
            time.sleep(0.01)
        for key in list(reversed(held["objects"])):
            entry = data["objects"][key]
            with self.win.handle(entry["path"]) as handle:
                current = self._settle(data, key, handle, retiring=True)
                if key not in held["objects"]:
                    continue
                removed = entry["leases"][lease] + (entry["shared"] if len(entry["leases"]) == 1 else [])
                expected = Counter(entry["original"]["aces"] + entry["shared"]
                                   + [ace for aces in entry["leases"].values() for ace in aces])
                if any(Counter(current["aces"])[ace] < expected[ace] for ace in removed):
                    raise RecoveryError(f"ACL contribution was removed externally: {entry['path']}")
                after = _without(current["aces"], removed, entry["path"])
                entry["pending"] = {"before": current["aces"], "after": after, "lease": lease, "release": True}
                self.save(data)
                self._settle(data, key, handle)
        del data["leases"][lease]
        self.save(data)

    def _recover(self, data):
        for lease, held in list(data["leases"].items()):
            if self.win.process_stamp(held["pid"]) == held["created"] and not held["retired"]:
                for key in list(held["objects"]):
                    entry = data["objects"][key]
                    with self.win.handle(entry["path"]) as handle:
                        current = self._settle(data, key, handle)
                        required = Counter(entry["shared"] + [ace for aces in entry["leases"].values() for ace in aces])
                        if any(Counter(current["aces"])[ace] < count for ace, count in required.items()):
                            raise RecoveryError(f"A live ACL lease changed: {entry['path']}")
                continue
            self._release(data, lease)

    def recover(self):
        with self.locked():
            self._recover(self.read())


def journal_directory():
    return Path(os.environ["LOCALAPPDATA"]) / "wiki-agent-agy-acl"


def recover() -> str:
    """Startup reports recovery failure without disabling the other providers."""
    if os.name != "nt":
        return ""
    try:
        directory = journal_directory()
        if directory.exists():
            Leases(directory).recover()
        return ""
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError) as exc:
        return f"Antigravity ACL recovery failed: {exc}"


def require_recovered():
    failure = recover()
    if failure:
        raise RecoveryError(failure)
