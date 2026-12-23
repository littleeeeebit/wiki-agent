"""Windows launch ACL leases. No provider may run until its entire lease is acquired.

The journal is a write-ahead record of ACE contributions, never a descriptor to
restore over somebody else's edits. Recovery uses the same lock and file IDs.
"""

from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
import ctypes as c
from ctypes import wintypes as w
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import uuid


from .antigravity_winapi import (
    ALL, DELETE, DELETE_CHILD, OWNER_RIGHTS, RC, WD, WO, ObjectDeletedError, RecoveryError, Windows,
    RESTRICTED as RESTRICTED, SidAttributes as SidAttributes,
)

BASELINE_DECISION = "Accept recorded baseline (Recommended)"
BASELINE_INCIDENT = "59e07179d064a670b5236ddfba35804ebae0afbde8754aaa440ade08aeb7f48a"
BASELINE_OBJECTS = {
    "C:/Users/dasdk": "ffddda3c18db3caa11981d00000024000000000000000000",
    "C:/Users/dasdk/AppData": "ffddda3c18db3caa6ae61d00000057000000000000000000",
    "C:/Users/dasdk/AppData/Local": "ffddda3c18db3caa71e81d00000019000000000000000000",
    "C:/Users/dasdk/AppData/Local/Temp": "ffddda3c18db3caa72e81d00000019000000000000000000",
}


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


def _baseline_scope(original):
    if original["version"] != 1 or original["leases"] or original["objects"]:
        raise RecoveryError("Baseline acceptance requires zero active lease dependencies")
    entries = original["blocked"]["objects"]
    expected = [{"path": entry["path"], "descriptor": entry["readback"]} for entry in entries]
    scope = {(Path(path), identity) for path, identity in BASELINE_OBJECTS.items()}
    if len(expected) != 4 or {(Path(e["path"]), e["descriptor"]["id"]) for e in expected} != scope:
        raise RecoveryError("Historical baseline acceptance has a different object identity")
    return expected


def _baseline_report(entry, owner_access=ALL, app_access=ALL):
    descriptor = entry["descriptor"]
    return {"path": entry["path"], "id": descriptor["id"], "effective_owner_access": owner_access,
            "app_access": app_access, "descriptor_sha256": hashlib.sha256(json.dumps(
                descriptor, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()}


def baseline_readback(expected, win=None):
    """Read-only verification, also run in a fresh unelevated process before acceptance."""
    win = win or Windows()
    if not win.unelevated():
        raise RecoveryError("Historical baseline verification must be unelevated")
    rows = []
    for entry in expected:
        with win.handle(entry["path"], RC | 0x80) as handle:
            actual = win.snapshot(handle)
            if actual != entry["descriptor"]:
                raise RecoveryError(f"Historical baseline descriptor changed: {entry['path']}")
            owner_access = win.baseline_owner_access(handle)
            app_access = win.access(actual, actual["aces"])
            if owner_access != ALL or app_access != ALL:
                raise RecoveryError(f"Historical baseline owner access changed: {entry['path']}")
            rows.append(_baseline_report(entry, owner_access, app_access))
    return rows


class Leases:
    """Shared per-user write-ahead journal; each entry belongs to one lifetime job."""

    def __init__(self, directory: Path):
        self.win = Windows()
        self.directory = Path(directory).absolute()
        self.file = self.directory / "leases.json"
        self.mutex = "Local\\wiki-agent-agy-acl-" + self.win.user

    @contextmanager
    def locked(self):
        with self.win.locked(self.mutex):
            created = not self.directory.exists()
            if created:
                self.win.private_directory(self.directory)
            with self.win.handle(self.directory, RC | 0x80):
                self.win.private(self.directory)
                if created:
                    self.save({"version": 1, "leases": {}, "objects": {}})
                yield

    def _raw(self):
        with self.win.handle(self.file, RC | 0x81):
            self.win.private(self.file)
            if self.file.stat().st_size > 8_000_000:
                raise RecoveryError(f"ACL recovery journal is too large: {self.file}")
            return self.file.read_bytes()

    def read(self):
        try:
            data = json.loads(self._raw().decode("utf-8"))
        except (ValueError, OSError) as exc:
            raise RecoveryError(f"Cannot read ACL recovery journal: {self.file}") from exc
        if not isinstance(data, dict):
            raise RecoveryError(f"Invalid ACL recovery journal: {self.file}")
        accepted = self._accepted_baseline(data) if data.get("blocked") else False
        if data.get("blocked") and not accepted:
            incident = data["blocked"]
            affected = ", ".join(entry["path"] for entry in incident.get("objects", []))
            raise RecoveryError(f"Unresolved ACL recovery incident: {self.file}: {incident['reason']}; {affected}")
        keys = {"version", "leases", "objects"} | ({"blocked", "baseline_acceptance"} if accepted else set())
        if data.get("version") != 1 or set(data) != keys \
                or not isinstance(data["leases"], dict) or not isinstance(data["objects"], dict):
            raise RecoveryError(f"Invalid ACL recovery journal: {self.file}")
        return data

    @staticmethod
    def _accepted_baseline(data):
        accepted = data.get("baseline_acceptance")
        if not isinstance(accepted, dict):
            return False
        try:
            source = accepted["original_journal"]
            original = json.loads(source)
            expected = _baseline_scope(original)
            return (accepted["kind"] == "accepted-current-baseline"
                    and accepted["owner_decision"] == BASELINE_DECISION
                    and accepted["exact_historical_restoration_verified"] is False
                    and hashlib.sha256(source.encode("utf-8")).hexdigest() == BASELINE_INCIDENT
                    and accepted["original_sha256"] == BASELINE_INCIDENT
                    and original["blocked"] == data["blocked"]
                    and accepted["baseline_objects"] == expected
                    and accepted["fresh_process"]["unelevated"] is True
                    and accepted["fresh_process"]["objects"] == accepted["verification"]
                    and accepted["fresh_process"]["pid"] > 0
                    and accepted["fresh_process"]["parent_pid"] > 0
                    and accepted["fresh_process"]["pid"] != accepted["fresh_process"]["parent_pid"]
                    and accepted["verification"] == [_baseline_report(entry) for entry in expected])
        except (ValueError, KeyError, TypeError, RecoveryError):
            return False

    def _fresh_baseline(self, expected):
        from common.process import background_options
        script = ("import json,os,sys; sys.path.insert(0,sys.argv[1]); "
                  "from agent.antigravity_windows import baseline_readback; "
                  "rows=baseline_readback(json.load(sys.stdin)); "
                  "print(json.dumps({'pid':os.getpid(),'parent_pid':os.getppid(),'unelevated':True,'objects':rows}))")
        result = subprocess.run([sys.executable, "-I", "-X", "utf8", "-c", script,
                                 str(Path(__file__).resolve().parents[1])], input=json.dumps(expected),
                                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
                                **background_options())
        if result.returncode:
            raise RecoveryError("Fresh unelevated process could not verify the historical baseline")
        verified = json.loads(result.stdout)
        if verified["pid"] == os.getpid() or verified["parent_pid"] != os.getpid() or verified["unelevated"] is not True:
            raise RecoveryError("Historical baseline verifier has an unexpected process identity")
        return verified

    def accept_recorded_baseline(self, owner_decision):
        """Only the spec's pinned incident can be accepted; no ACL is written by this operation."""
        if owner_decision != BASELINE_DECISION:
            raise RecoveryError("Explicit owner authorization is required for historical baseline acceptance")
        with self.locked():
            before = self._raw()
            try:
                original = json.loads(before)
            except (ValueError, UnicodeError) as exc:
                raise RecoveryError("Historical incident is unreadable") from exc
            if not isinstance(original, dict):
                raise RecoveryError("Historical incident has an invalid format")
            if self._accepted_baseline(original):
                self.read()
                if original["leases"] or original["objects"] or not self.win.job_empty(original["blocked"]["retired_job"]):
                    raise RecoveryError("Historical baseline acceptance has active lease dependencies")
                expected = original["baseline_acceptance"]["baseline_objects"]
                baseline_readback(expected, self.win)
                self.recover()
                if self._raw() != before:
                    raise RecoveryError("Repeated historical baseline acceptance changed recovery state")
                return original["baseline_acceptance"]
            if hashlib.sha256(before).hexdigest() != BASELINE_INCIDENT:
                raise RecoveryError("Historical incident fingerprint does not match the approved incident")
            expected = _baseline_scope(original)
            if not self.win.job_empty(original["blocked"]["retired_job"]):
                raise RecoveryError("The historical incident's retired job still has processes")
            verified = baseline_readback(expected, self.win)
            fresh = self._fresh_baseline(expected)
            if fresh["objects"] != verified or baseline_readback(expected, self.win) != verified or self._raw() != before:
                raise RecoveryError("Historical baseline changed during verification")
            accepted = {"kind": "accepted-current-baseline", "owner_decision": owner_decision,
                        "accepted_at_utc": datetime.now(timezone.utc).isoformat(),
                        "original_journal": before.decode("utf-8"), "original_sha256": BASELINE_INCIDENT,
                        "baseline_objects": expected, "exact_historical_restoration_verified": False,
                        "verification": verified, "fresh_process": fresh}
            self.save({**original, "baseline_acceptance": accepted})
            committed = self._raw()
            try:
                self.recover()
                self.recover()
                if self._raw() != committed or baseline_readback(expected, self.win) != verified:
                    raise RecoveryError("Historical baseline recovery was not unchanged")
            except BaseException:
                current = self._raw()
                if current == committed:
                    self.save(original)
                else:
                    # Preserve external edits, adding a failure marker that normal schema validation refuses.
                    changed = json.loads(current)
                    changed["baseline_acceptance_failure"] = {"original_journal": before.decode("utf-8"),
                        "owner_decision": owner_decision, "reason": "Recovery changed during baseline acceptance"}
                    self.save(changed)
                raise
            return accepted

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

    def traversal_inputs(self, paths, token):
        """Removed traversal privilege requires an explicit lease for private input ancestors."""
        parents = {parent for path in paths for parent in Path(path).resolve(strict=True).parents}
        needed = []
        for path in sorted(parents, key=lambda p: (len(p.parts), str(p))):
            with self.win.handle(path, RC | 0x80) as handle:
                actual = self.win.snapshot(handle)
                if not self.win.access(actual, actual["aces"], token) & 0x20:
                    needed.append((path, 0x20, False))
        return needed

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

    def _verify(self, path, original, aces, *, by_id=False):
        # A fresh open proves restoration does not depend on our retained handle.
        opener = (self.win.handle_by_id(path, original["id"], RC | WD | 0x80)
                  if by_id else self.win.handle(path, RC | WD | 0x80))
        with opener as reopened:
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

    def _settle(self, data, key, handle, *, retiring=False, by_id=False):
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
                self._verify(entry["path"], current, pending["after"], by_id=by_id)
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
        if entry["pending"] and entry["pending"].get("lease") == lease:
            entry["pending"] = None
        del entry["leases"][lease]
        data["leases"][lease]["objects"].remove(key)
        if not entry["leases"]:
            del data["objects"][key]

    def _exclusive_recoverable(self, entry) -> bool:
        """Only an exclusive, non-pending target outside the journal ancestry may use File-ID / deletion recovery."""
        if entry.get("pending") or len(entry.get("leases") or {}) != 1:
            return False
        journal = self.directory.resolve(strict=False)
        target = Path(entry["path"]).resolve(strict=False)
        return target != journal and target not in journal.parents

    @contextmanager
    def _release_handle(self, entry):
        """Open a retiring lease's object by path, or by NTFS file ID if an exclusive target moved/vanished."""
        path, original_id = entry["path"], entry["original"]["id"]
        try:
            with self.win.handle(path) as handle:
                if self.win.file_identity(handle) == original_id or not self._exclusive_recoverable(entry):
                    yield handle, False
                    return
        except FileNotFoundError:
            if not self._exclusive_recoverable(entry):
                raise
        try:
            with self.win.handle_by_id(path, original_id) as handle:
                yield handle, True
        except ObjectDeletedError:
            yield None, True

    def _release(self, data, lease):
        held = data["leases"][lease]
        deadline = time.monotonic() + 2
        while not self.win.job_empty(held["job"]):
            if time.monotonic() >= deadline:
                raise RecoveryError(f"Antigravity job still has processes: {held['job']}")
            time.sleep(0.01)
        for key in list(reversed(held["objects"])):
            entry = data["objects"][key]
            with self._release_handle(entry) as (handle, by_id):
                if handle is None:
                    self._forget(data, key, lease)
                    self.save(data)
                    continue
                current = self._settle(data, key, handle, retiring=True, by_id=by_id)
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
                self._settle(data, key, handle, by_id=by_id)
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
