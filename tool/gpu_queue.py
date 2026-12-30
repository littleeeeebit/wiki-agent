"""Host resource admission for the runner and server (plan 15).

The original no-share place and stop event live through teardown. The queue mutex guards publication,
never sampling or execution. A legacy launcher sees both the place and a fail-closed holder marker until
the last durable grant is settled. Existing callers retain serial FIFO admission.

Every ticket and grant names the protocol it was written under (`PROTOCOL`). A launcher without version
metadata — an older launcher — or one of another protocol keeps the queue conservative: no new grant is issued
until those active holders drain, all in the one `Local\\wiki-agent-gpu` namespace and the one queue folder.
"""

from __future__ import annotations

import ctypes
import hashlib
import json
import math
import os
import re
import tempfile
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from ctypes import wintypes as w
from dataclasses import asdict, dataclass
from pathlib import Path

import machine
import native_process
from common import retry_permission, swap
from common.file_lock import shared_reader

HUB = Path(__file__).resolve().parent.parent
POLL = 0.5   # seconds between looks at the queue and at a note's processes: a pace, never a limit
PROTOCOL = 3   # Older readers cannot see revocation when both on-disk records are locked. Drain them first.
BYPASSES, AGING = 3, 120
PHASES = {"agent", "measure", "smoke", "serve_check", "pre-measure", "T156", "gate.round", "gate.final", "dev_ui"}
ACTIVE_HOLDER: ContextVar = ContextVar("gpu_queue_active_holder", default=None)


@contextmanager
def grant_scope(holder):
    """Bind `holder` as the active scheduler grant so child gates run inside `owned_job.Job()` with exit proof."""

    token = ACTIVE_HOLDER.set(holder)
    try:
        yield holder
    finally:
        ACTIVE_HOLDER.reset(token)
MARKER = {"inconclusive": True, "proof": {"reasons": ["scheduler grants pending in gpu/grants"]}}
INCONCLUSIVE = "GPU 작업의 끝을 증명하지 못했다 — 확인 후 지우기"
# The proof a holder is given when reading its job's end raised: it covers nothing, so the note stays inconclusive.
UNREAD = {"clean": False, "total": None, "joined": 0, "members": [], "reasons": ["the job's end could not be read"]}
UNJOINABLE = "this account cannot join the GPU queue"
SHARING, MISSING, NO_PATH = 32, 2, 3
WAIT_TIMEOUT, WAIT_FAILED = 0x102, 0xFFFFFFFF
INFINITE = 0xFFFFFFFF


class Stopped(Exception):
    """A watched process ended, the stop was set, or the caller's halt: the job runs nothing more."""


class Refused(Exception):
    """This process may not take part: another account, or the queue could not be prepared."""


class QueueError(RuntimeError):
    """Host queue failure. A product build cannot repair it."""


def _k32():
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateMutexW.argtypes, k.CreateMutexW.restype = (w.LPVOID, w.BOOL, w.LPCWSTR), w.HANDLE
    k.CreateEventW.argtypes, k.CreateEventW.restype = (w.LPVOID, w.BOOL, w.BOOL, w.LPCWSTR), w.HANDLE
    k.OpenEventW.argtypes, k.OpenEventW.restype = (w.DWORD, w.BOOL, w.LPCWSTR), w.HANDLE
    k.SetEvent.argtypes = (w.HANDLE,)
    k.ReleaseMutex.argtypes = (w.HANDLE,)
    k.WaitForMultipleObjects.argtypes = (w.DWORD, ctypes.POINTER(w.HANDLE), w.BOOL, w.DWORD)
    k.WaitForMultipleObjects.restype = w.DWORD
    k.CreateFileW.argtypes = (w.LPCWSTR, w.DWORD, w.DWORD, w.LPVOID, w.DWORD, w.DWORD, w.HANDLE)
    k.CreateFileW.restype = w.HANDLE
    k.CloseHandle.argtypes = (w.HANDLE,)
    k.GetCurrentProcess.restype = w.HANDLE
    k.OpenProcess.argtypes, k.OpenProcess.restype = (w.DWORD, w.BOOL, w.DWORD), w.HANDLE
    return k


K = _k32() if os.name == "nt" else None
BAD = w.HANDLE(-1).value


# -- Whose queue, and where -----------------------------------------------------------------------------------------

def _sid_text(sid) -> str:
    adv = ctypes.WinDLL("advapi32", use_last_error=True)
    adv.ConvertSidToStringSidW.argtypes = (w.LPVOID, ctypes.POINTER(w.LPWSTR))
    text = w.LPWSTR()
    if not adv.ConvertSidToStringSidW(sid, ctypes.byref(text)):
        raise OSError(ctypes.get_last_error(), "cannot read a SID")
    try:
        return text.value
    finally:
        ctypes.windll.kernel32.LocalFree(text)


def owner_sid(folder: Path = HUB) -> str:
    """The SID owning `folder` (the hub checkout's), read with `GetNamedSecurityInfo`."""

    adv = ctypes.WinDLL("advapi32", use_last_error=True)
    adv.GetNamedSecurityInfoW.argtypes = (w.LPCWSTR, ctypes.c_int, w.DWORD, ctypes.POINTER(w.LPVOID),
                                          w.LPVOID, w.LPVOID, w.LPVOID, ctypes.POINTER(w.LPVOID))
    owner, descriptor = w.LPVOID(), w.LPVOID()
    error = adv.GetNamedSecurityInfoW(str(folder), 1, 1, ctypes.byref(owner), None, None, None,
                                      ctypes.byref(descriptor))   # SE_FILE_OBJECT, OWNER_SECURITY_INFORMATION
    if error:
        raise OSError(error, f"cannot read the owner of {folder}")
    try:
        return _sid_text(owner)
    finally:
        ctypes.windll.kernel32.LocalFree(descriptor)


def user_sid() -> str:
    """This process token's user SID."""

    adv = ctypes.WinDLL("advapi32", use_last_error=True)
    adv.OpenProcessToken.argtypes = (w.HANDLE, w.DWORD, ctypes.POINTER(w.HANDLE))
    adv.GetTokenInformation.argtypes = (w.HANDLE, ctypes.c_int, w.LPVOID, w.DWORD, ctypes.POINTER(w.DWORD))
    token = w.HANDLE()
    if not adv.OpenProcessToken(K.GetCurrentProcess(), 0x0008, ctypes.byref(token)):   # TOKEN_QUERY
        raise OSError(ctypes.get_last_error(), "cannot open this process's token")
    try:
        buffer, size = ctypes.create_string_buffer(512), w.DWORD()
        if not adv.GetTokenInformation(token, 1, buffer, 512, ctypes.byref(size)):   # TokenUser
            raise OSError(ctypes.get_last_error(), "cannot read this process's user")
        return _sid_text(ctypes.cast(buffer, ctypes.POINTER(w.LPVOID))[0])
    finally:
        K.CloseHandle(token)


def joinable() -> str:
    """"" when this process's account owns the hub checkout; else why it runs nothing. Read before anything of
    the queue is resolved or created."""

    if os.name != "nt":
        return "the GPU queue runs on Windows only"
    try:
        mine, owner = user_sid(), owner_sid()
    except OSError as error:
        return f"{UNJOINABLE}: the hub checkout's owner cannot be read ({error})"
    return "" if mine == owner else f"{UNJOINABLE}: it runs as {mine}, the hub checkout belongs to {owner}"


def _local_appdata() -> Path:
    shell = ctypes.WinDLL("shell32")
    shell.SHGetKnownFolderPath.argtypes = (ctypes.c_char_p, w.DWORD, w.HANDLE, ctypes.POINTER(w.LPWSTR))
    guid = (ctypes.c_byte * 16).from_buffer_copy(
        __import__("uuid").UUID("F1B32785-6FBA-4FCF-9D55-7B8E7F157091").bytes_le)   # FOLDERID_LocalAppData
    path = w.LPWSTR()
    if shell.SHGetKnownFolderPath(ctypes.cast(guid, ctypes.c_char_p), 0, None, ctypes.byref(path)):
        raise Refused("cannot read the owner's LocalAppData folder")
    try:
        return Path(path.value)
    finally:
        ctypes.windll.ole32.CoTaskMemFree(path)


def home() -> Path:
    """The queue's folder. `WIKI_AGENT_GPU_HOME` gives a test a queue of its own, with mutexes of its own."""

    if given := os.environ.get("WIKI_AGENT_GPU_HOME"):
        return Path(given)
    return _local_appdata() / "wiki-agent-data" / "gpu"


@contextmanager
def _queue_lock(name, wait=None):
    """Only the admitting worker watches for cancellation. Readers and cleanup own no worker handles."""
    if os.name != "nt":
        yield
        return
    mutex = K.CreateMutexW(None, False, name)
    if not mutex:
        raise Refused(f"cannot open the queue mutex: Windows error {ctypes.get_last_error()}")
    try:
        if wait is None:
            result = K.WaitForMultipleObjects(1, (w.HANDLE * 1)(mutex), False, INFINITE)
            if result not in (0, 0x80):
                raise Refused(f"cannot wait for the queue mutex: Windows error {ctypes.get_last_error()}")
        else:
            while wait([mutex], None) is None:
                pass
        try:
            yield
        finally:
            K.ReleaseMutex(mutex)
    finally:
        K.CloseHandle(mutex)


def _sharing_event(folder, ticket):
    return f"{names(folder)[1]}-shared-{ticket}"


def _effective_grant(folder, record):
    """A stale 'none' on disk cannot authorize overlap after the owner revoked it or exited."""
    if (os.name == "nt" and record.get("version") == PROTOCOL
            and (record.get("request") or {}).get("compute") == "none"):
        permission = K.OpenEventW(0x00100000, False, _sharing_event(folder, record.get("ticket")))  # SYNCHRONIZE
        if permission:
            K.CloseHandle(permission)
        else:
            record["request"]["compute"] = "unknown"
    return record


def grant_records(folder: Path | None = None) -> list[dict] | None:
    """None means ownership could not be checked. Never allow a close action based on that."""
    folder = folder or home()
    records = []
    try:
        with _queue_lock(names(folder)[1]):
            for path in sorted((folder / "grants").glob("*.json")):
                try:
                    record = _read(path)
                    receipt = folder / "queue" / path.with_suffix(".released").name
                    if not _released(receipt, record):
                        records.append(_effective_grant(folder, record))
                except FileNotFoundError:
                    continue
    except (Refused, OSError, ValueError, KeyError, TypeError):
        return None
    return records


def active_gpu_grant(folder: Path | None = None) -> bool:
    """Return True when any readable active grant in the queue requests exclusive/unknown compute."""

    records = grant_records(folder)
    return records is None or any((data.get("request") or {}).get("compute") != "none" for data in records)


def wrapped(job_uuid: str) -> Path:
    """`gpu\\wrapped\\<uuid>`: the app's session `job_uuid` queued a GPU job (`gpu_job.mark`)."""

    return home() / "wrapped" / (job_uuid or "none")


def names(folder: Path) -> tuple[str, str, str]:
    """(lease, queue mutex, stop event prefix) for the queue in `folder`."""

    if not os.environ.get("WIKI_AGENT_GPU_HOME"):
        return "Local\\wiki-agent-gpu", "Local\\wiki-agent-gpu-queue", "Local\\wiki-agent-gpu-stop-"
    tag = hashlib.sha256(str(folder).lower().encode()).hexdigest()[:12]
    return f"Local\\wiki-agent-gpu-{tag}", f"Local\\wiki-agent-gpu-queue-{tag}", f"Local\\wiki-agent-gpu-{tag}-stop-"


def stop_event(counter: int, folder: Path | None = None) -> str:
    return names(folder or home())[2] + str(counter)


# -- The session a process belongs to ---------------------------------------------------------------------------------

SESSIONS = {"claude.exe", "codex.exe", "agy.exe"}


def ancestry(pid: int | None = None) -> tuple[dict | None, list[dict]]:
    """(the nearest ancestor that is the Claude or Codex program, the processes between it and `pid`, nearest
    first). Each step's parent was created before its child, so a reused parent pid ends the walk."""

    parents, chain = native_process.parents(), []
    here = native_process.identity(pid or os.getpid(), tree=parents)
    while here:
        up = parents.get(here["pid"])
        above = native_process.identity(up, tree=parents) if up else None
        if not above or above["created"] > here["created"]:
            return None, chain
        if Path(above["exe"]).name.lower() in SESSIONS:
            return above, chain
        chain.append(above)
        here = above
        if len(chain) > 32:
            return None, chain
    return None, chain


# -- The note's processes ---------------------------------------------------------------------------------------------

def gone(member: dict) -> bool:
    """`member` (an identity) is proven to have exited: no process has its pid, the one that has is another, or
    it has ended. One that cannot be read (access refused) is not: the note stays until that is proven."""

    return native_process.exited(member)


PROVEN = ("reasons", "total", "joined", "active", "unnamed", "terminated", "terminate_error", "count_error",
          "port_error", "strays", "held_left")


def proven(proof: dict | None) -> dict | None:
    """What a note keeps of an end proof: its reasons and numbers, never its member identities."""

    return None if proof is None else {k: proof.get(k) for k in PROVEN}


def _held_uncovered(proof: dict, members: list[dict]) -> bool:
    # Older proofs count outstanding handles without naming them. Never infer coverage from a member count.
    held = proof.get("held_members") or []
    return len(held) != (proof.get("held_left") or 0) or any(
        not m or not all(m.get(k) for k in ("pid", "created", "exe"))
        or not any(native_process.same(m, known) for known in members) for m in held)


def unproven(proof: dict | None, members: list[dict]) -> tuple[list[dict], bool, list[str]]:
    """After a job's end: (the members not proven to have exited, whether the proof itself failed, its gap).

    Inconclusive only when the proof failed: the job was not terminated (or the proof does not say it was), its
    count could not be read or is below the members that joined, its messages could not be read, a root refused at start is not proven ended, or a member it held (by
    handle) cannot be followed by identity. Named survivors keep the note until gone. A gap in what it
    followed (the job counted more processes than reported joining, or a member never held has no proven exit) is
    not: once the job was terminated and every member it held has exited, the lease goes, the gap recorded. No
    Windows or driver interface proves an unseen member's GPU work done, so the owner accepted on 2026-12-03 that
    such a member's last work may overlap the next job's start (plan 15)."""

    left = [m for m in members if not gone(m)]
    if proof is None:
        return left, False, []
    total, joined = proof.get("total"), int(proof.get("joined") or 0)
    # A member never held counts only while its exit is unproven (`unnamed`); a proof without it, every such member.
    unnamed = proof.get("unnamed", joined - len(proof.get("members") or []))
    gap = [f"the job counted {total} processes; {joined} were followed"] if total is not None and total > joined else []
    gap += [f"{unnamed} member(s) never held have no proven exit"] if unnamed > 0 else []
    blind = total is None or total < joined or not proof.get("terminated") or proof.get("port_error") is not None \
        or bool(proof.get("strays")) or _held_uncovered(proof, members)
    return left, blind, gap


# -- Scheduling --------------------------------------------------------------------------------------------------------

def conflicts(*, roots=(), ports=(), desktop=False, capture=False, caches=()):
    """Hash canonical paths and cache identifiers. A parent write also conflicts with a child write."""

    keys = set()
    for port in ports:
        if type(port) is not int or not 1 <= port <= 65535:
            raise Refused("invalid loopback port")
        keys.add(f"port:{port}")
    if desktop or capture:
        keys.add("desktop")
    for cache in caches:
        keys.add("cache:" + hashlib.sha256(cache.casefold().encode()).hexdigest())
    for root in roots:
        path = Path(root).resolve()
        for part in (path, *path.parents):
            prefix = "root:" if part == path else "parent:"
            keys.add(prefix + hashlib.sha256(os.path.normcase(str(part)).encode()).hexdigest())
    return tuple(sorted(keys))


@dataclass(frozen=True)
class Request:
    compute: str = "unknown"
    ram_gb: float = 0
    vram_gb: float = 0
    ram_peak_gb: float = 0
    vram_peak_gb: float = 0
    cpu: int = 1
    keys: tuple[str, ...] = ()
    cpu_probe: bool = False

    def __post_init__(self):
        if self.compute not in ("none", "exclusive", "unknown") or type(self.cpu) is not int or self.cpu < 0:
            raise Refused("invalid compute or CPU demand")
        if type(self.cpu_probe) is not bool or self.cpu_probe and (self.compute != "unknown" or self.vram_gb):
            raise Refused("a CPU probe must be exclusive and have no VRAM minimum")
        for value in (self.ram_gb, self.vram_gb, self.ram_peak_gb, self.vram_peak_gb):
            if type(value) not in (float, int) or not math.isfinite(value) or value < 0:
                raise Refused("invalid memory demand")
        for key in self.keys:
            if not re.fullmatch(r"desktop|port:\d{1,5}|(?:root|parent|cache):[a-f0-9]{64}", key):
                raise Refused("invalid resource key")


def _probe(ticket):
    return ticket.get("graphics_probe", ticket.get("cpu_probe", False))


def _limits(ticket):
    demand = ticket["request"]
    probe = demand["compute"] == "unknown" and _probe(ticket) is True
    return dict(ram_gb=demand["ram_gb"], vram_gb=demand["vram_gb"], default_floor=ticket["floor"],
                check_vram=(demand["compute"] != "none" and not probe) or "VRAM" in _demand(demand), cpu_probe=probe,
                ram_peak_gb=demand["ram_peak_gb"], vram_peak_gb=demand["vram_peak_gb"])


def _possible(ticket, found, cores):
    if ticket["request"]["cpu"] > cores:
        raise Refused(f"CPU request exceeds {cores} slots")
    for name, free, total, minimum, peak, safety in machine.pools(found, **_limits(ticket)):
        if free is not None and (minimum >= total or peak + safety > total):
            raise Refused(f"{name} request {max(minimum, peak + safety):g} GB must fit physical capacity {total:g} GB")


def _conflict(a, b):
    if a["compute"] != "none" and b["compute"] != "none":
        return "exclusive compute"
    for key in (*a["keys"], *b["keys"]):
        if key.startswith("parent:"):
            continue
        other = b["keys"] if key in a["keys"] else a["keys"]
        if key in other or key.replace("root:", "parent:") in other:
            return key.split(":")[0]
    return ""


def _live(root):
    return root and native_process.same(root, native_process.identity(root["pid"], tree={}))


def _sample(grants):
    """Credit only suspended-root identities still live on both sides of the sample. Never credit the server."""

    roots = {}
    if not os.environ.get("WIKI_AGENT_LOAD_FILE"):
        roots = {n: g["root"] for n, g in grants.items()
                 if (g["request"]["ram_peak_gb"] or g["request"]["vram_peak_gb"])
                 and not g["inconclusive"] and _live(g.get("root"))}
    ram = {n: machine.resident_ram(root["pid"]) for n, root in roots.items()}
    dedicated = machine.dedicated_usage() if roots else None
    found = machine.sample(fresh=True)
    return found, _remaining(grants, roots, ram, dedicated, found)


def _remaining(grants, roots, ram, dedicated, found):
    gpus = found.get("gpus") or []
    gpu = gpus[0].get("uuid") if len(gpus) == 1 else None
    listed = {h["pid"] for h in found.get("holders") or [] if gpu and h["gpu"] == gpu}
    credited, used = 0, set()
    reserved = [0., 0.]
    for n, grant in grants.items():
        root, demand = roots.get(n), grant["request"]
        pid = root["pid"] if _live(root) else None
        credit = pid and pid not in used
        used.add(pid)
        vram = (dedicated or {}).get(pid, 0) if credit and pid in listed else 0
        if vram and credited + vram > gpus[0]["used"] * 2**20:
            vram = 0
        credited += vram
        reserved[0] += max(0, demand["ram_peak_gb"] - (ram[n] / 2**30 if credit else 0))
        reserved[1] += max(0, demand["vram_peak_gb"] - vram / 2**30)
    return reserved


def _demand(request):
    return {k for k, v in (("RAM", request["ram_gb"] or request["ram_peak_gb"]),
                           ("VRAM", request["vram_gb"] or request["vram_peak_gb"]),
                           ("CPU", request["cpu"])) if v}


def _protected(ticket):
    return ticket["bypasses"] >= BYPASSES or time.monotonic() - ticket["since"] >= AGING


def _after_drain(grants, reserved, available):
    # Only grants that can clear automatically can give back their reservations and resident usage.
    draining = [g["request"] for g in grants.values() if not g["inconclusive"]]
    memory = [remaining - sum(r[key] for r in draining)
              for key, remaining in zip(("ram_peak_gb", "vram_peak_gb"), reserved)]
    return memory, available + sum(r["cpu"] for r in draining)


def _scan(waiters, grants, found, reserved, cores):
    """First runnable ticket wins. A blocked ticket fences its device and, after aging, contested pools."""

    active = [g["request"] for g in grants.values()]
    available = cores - sum(r["cpu"] for r in active)
    drained, eventual_cpu = _after_drain(grants, reserved, available)
    missing, reasons, protected = {}, {}, set()
    exclusive = False
    for n, ticket in waiters.items():
        request = ticket["request"]
        short = machine.shortages(found, reserved, **_limits(ticket))
        conflict = next((why for other in active if (why := _conflict(request, other))), "")
        if request["compute"] != "none":
            if exclusive:
                conflict = "exclusive FIFO"
            exclusive = True
        if request["cpu"] > available:
            short["CPU"] = "CPU slots"
        if protected & _demand(request):
            conflict = "reserved for older ticket"
        if not short and not conflict:
            return n, reasons, missing
        reasons[n] = conflict or "; ".join(short.values())
        if not conflict and request["cpu"] <= eventual_cpu and not machine.shortages(found, drained, **_limits(ticket)):
            missing[n] = set(short)
            if _protected(ticket):
                protected.update(short)
    return None, reasons, missing


def _save(path, record):
    part = path.with_suffix(path.suffix + ".part")
    part.write_text(json.dumps(record), encoding="utf-8")
    swap(part, path)


def _remove(path):
    retry_permission(lambda: path.unlink(missing_ok=True))


def check_storage(*additional_folders: Path) -> None:
    """Exercise publication and cleanup without allocating a ticket or touching another job's grant."""
    if why := joinable():
        raise Refused(why)
    folder = home()
    with _queue_lock(names(folder)[1]):
        for directory in (folder / "queue", folder / "grants", *additional_folders):
            _probe_storage(directory)


def _probe_storage(folder):
    folder.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=folder, suffix=".probe", delete=False) as probe_file:
        path = Path(probe_file.name)
    try:
        record = {"version": PROTOCOL}
        _save(path, record)
        if _read(path) != record:
            raise Refused("queue storage readback failed")
    finally:
        try:
            _remove(path)
        finally:
            _remove(path.with_suffix(".probe.part"))


def _identity(process):
    return {k: process[k] for k in ("pid", "created", "exe", "parent") if k in process}


def _valid(process):
    return (isinstance(process, dict) and type(process.get("pid")) is int and 0 < process["pid"] < 2**32
            and type(process.get("created")) is int and process["created"] > 0
            and isinstance(process.get("exe"), str) and bool(process["exe"]))


def _identifier(value):
    return value if type(value) is int or isinstance(value, str) and re.fullmatch(r"[\w./-]{1,128}", value) else None


def _ticket(record, n):
    request = record["request"]
    if set(request) != Request.__dataclass_fields__.keys() - {"cpu_probe"} or not isinstance(request["keys"], list):
        raise ValueError
    Request(**request, cpu_probe=_probe(record))
    if (record["ticket"] != n or type(record["serial"]) is not bool or type(record["floor"]) is not bool
            or type(record["bypasses"]) is not int or record["bypasses"] < 0 or not math.isfinite(record["since"])
            or not _valid(record["holder"]) or "version" in record and type(record["version"]) is not int):
        raise ValueError
    return record


def _read(path):
    with open(path, encoding="utf-8", opener=shared_reader) as stream:
        data = json.load(stream)
    if not isinstance(data, dict):
        raise ValueError
    return data


def _version(record) -> int | None:
    """The protocol a record was written under; None for a launcher that carries no version metadata."""

    value = record.get("version") if isinstance(record, dict) else None
    return value if type(value) is int else None


def _places(folder, own=PROTOCOL):
    tickets = {}
    queue = folder / "queue"
    for path in sorted(queue.iterdir(), key=lambda p: int(p.name) if p.name.isdigit() else 0):
        if path.suffix in (".who", ".released") and not path.with_suffix("").exists():
            _retire(folder, path.with_suffix(".who"))
        if not path.name.isdigit():
            continue
        state = probe(path)
        who = path.with_suffix(".who")
        if state in ("free", "gone"):
            _remove(path)
            _retire(folder, who)
        elif state == "live":
            n, record = int(path.name), _read(who)
            version = _version(record)
            if "ticket" not in record or version is not None and version != own:
                tickets[n] = None   # a pre-scheduler launcher, or another protocol's: never parsed as ours
            else:
                tickets[n] = _ticket(record, n)
        else:
            raise ValueError(f"{path} ({state})")
    return tickets


def _ownership(note):
    # Admission can repair the compute field without changing the owner's published process set.
    return {key: note[key] for key in ("ticket", "holder", "root", "processes", "inconclusive", "proof")}


def _released(receipt, record):
    return receipt.is_file() and not record["inconclusive"] and _read(receipt) == _ownership(record)


def _retire(folder, who):
    """Only a settled owner with no live place can release this exact set of processes."""
    note = folder / "grants" / who.with_suffix(".json").name
    receipt = who.with_suffix(".released")
    if receipt.is_file() and note.is_file():
        if _released(receipt, _note(note)):
            _remove(note)
    _remove(receipt)
    _remove(who)


def _match_ticket(folder, ticket, grant):
    """Finish an interrupted promotion under the mutex. No other mismatch is recoverable."""
    if not ticket:
        raise ValueError
    recorded = {k: grant[k] for k in ticket}
    if ticket == recorded:
        return
    a, b = ticket["request"], grant["request"]
    if ("unknown" not in (a["compute"], b["compute"]) or
            {**ticket, "request": {**a, "compute": b["compute"]}} != recorded):
        raise ValueError
    n = grant["ticket"]
    if a["compute"] == "unknown":
        grant["request"] = a
        _save(folder / "grants" / f"{n}.json", grant)
    else:
        ticket["request"] = b
        _save(folder / "queue" / f"{n}.who", ticket)


def _note(path, legacy=False):
    try:
        note = _read(path)
    except FileNotFoundError:
        if legacy:
            return None
        raise
    if legacy and note == MARKER:
        return note
    if not legacy:
        _ticket(note, int(path.stem))
        if note["root"] is not None and not _valid(note["root"]):
            raise ValueError
    members = note["processes"]
    if type(note["inconclusive"]) is not bool or not isinstance(members, list) or not all(map(_valid, members)):
        raise ValueError
    if not members and not note["inconclusive"]:
        raise ValueError
    return note


def _foreign_note(raw) -> dict:
    """What another protocol's grant says about its own exit, read without this protocol's ticket schema: only
    `processes` and `inconclusive`. A record this version cannot read stays blocking, naming why, rather than
    passing for an exited one or failing the waiter."""

    members = raw.get("processes") if isinstance(raw, dict) else None
    if isinstance(raw, dict) and raw.get("inconclusive") is False and isinstance(members, list) and members \
            and all(map(_valid, members)):
        return {"inconclusive": False, "processes": members}
    return {"inconclusive": True, "processes": [],
            "proof": {"reasons": ["another protocol's grant record cannot be read"]}}


def _pending(path, note):
    if note["inconclusive"]:
        proof = note.get("proof") or {}
        why = proof.get("reasons") if isinstance(proof, dict) else None
        if not isinstance(why, list):
            why = None
        return f"{INCONCLUSIVE} ({'; '.join(map(str, why or ['이유 기록 없음']))}): {path}"
    alive = [p for p in note["processes"] if not gone(p)]
    if alive:
        return "GPU lease waits for the last holder's processes to exit: " + ", ".join(
            f"{Path(p['exe']).name} {p['pid']}" for p in alive)
    return ""


# -- One participant --------------------------------------------------------------------------------------------------

def _reason_code(reason: str, compute: str) -> str:
    """Classify a queue wait reason into a stable UI code."""

    if not reason or reason == "grant":
        return ""
    if reason.startswith("protocol "):
        return "protocol_drain"
    if "GPU lease waits" in reason or INCONCLUSIVE in reason:
        return "pending_exit_proof"
    if "reserved for older ticket" in reason:
        return "starvation_reserved"
    if "port" in reason:
        return "shared_port"
    if "root" in reason or "cache" in reason:
        return "shared_data"
    if "desktop" in reason:
        return "shared_desktop"
    if "VRAM" in reason:
        return "low_vram"
    if "RAM" in reason:
        return "low_ram"
    if "CPU slots" in reason:
        return "low_cpu"
    if reason == "legacy exclusive":
        return "serial_wait"
    if reason == "earlier ready":
        return "queue_order"
    if reason in ("exclusive compute", "exclusive FIFO"):
        return "unknown_profile" if compute == "unknown" else "busy_device"
    return "busy_device"


def _holder_summaries(grants: dict) -> list[dict]:
    """Safe summary of active grants for wait diagnostics — never secrets or command lines."""

    out = []
    for n, grant in sorted(grants.items()):
        owner = grant.get("owner") or {}
        req = grant.get("request") or {}
        out.append({"ticket": n, "phase": owner.get("phase") or "unknown",
                    "repo": owner.get("repo") or "", "compute": req.get("compute") or "unknown"})
    return out


class Holder:
    """One worker owns the place, grant and Windows handles through the final exit proof.
    `watch` is [(name, handle)] that end the wait when signalled (the stop event, the shell, the session);
    `halt` an Event checked between waits. `say` gets each line for whoever watches; `ahead` what the wait is for
    the card: the count of places in front, a short reason once at the head (the lease, a note, the floor), and
    `None` only when the launch may go."""

    def __init__(self, label: str, watch=(), halt=None, floor: bool = True, say=print, ahead=None, who: dict | None = None,
                 ram_gb: float | None = None, vram_gb: float | None = None, request: Request | None = None,
                 version: int | None = PROTOCOL, on_state=None):
        if why := joinable():
            raise Refused(why)
        if request is not None and (ram_gb is not None or vram_gb is not None):
            raise Refused("specify memory requirements once")
        self.serial = request is None
        self.request = request or Request(ram_gb=ram_gb or 0, vram_gb=vram_gb or 0)
        self.version = version
        self.label, self.watch, self.halt, self.use_floor = label, list(watch), halt, floor
        self.say, self.ahead_to, self.who, self.on_state = say, ahead, who or {}, on_state
        self.queued_at = time.monotonic()
        self._active_holders: list[dict] = []
        self.folder = home()
        self.lease_name, self.queue_name, self.stop_prefix = names(self.folder)
        self.grants = self.folder / "grants"
        try:
            (self.folder / "queue").mkdir(parents=True, exist_ok=True)
            self.grants.mkdir(exist_ok=True)
        except OSError as error:
            raise Refused(str(error)) from error
        self.marker = self.folder / "holder"
        self.last_decision = None
        self.counter = self.place = self.lease = self.stop_handle = None
        self.sharing = None
        self.noted = False
        self.root_identity, self.proof, self.members = None, None, []
        self.unwritten = False
        self.promotion_error = None
        self._record_lock = threading.Lock()   # one writer of this holder's record, from any of its threads
        self.me = native_process.identity(os.getpid())
        if not _valid(self.me):
            raise Refused("cannot identify the queue participant")

    def _metadata(self, counter):
        owner = {k: _identifier(self.who.get(k)) for k in ("repo", "slice", "build", "mode", "phase", "attempt")}
        phase = self.label.split(" ", 1)[0]
        owner["phase"] = owner["phase"] or (phase if phase in PHASES else "unknown")
        session = _identity(self.who["session"]) if _valid(self.who.get("session")) else None
        # Older schedulers reject cpu_probe with a nonzero peak. They ignore graphics_probe and keep the floor.
        request = asdict(self.request)
        probe = request.pop("cpu_probe")
        hint = "graphics_probe" if request["vram_peak_gb"] else "cpu_probe"
        return {"ticket": counter, "holder": self.me, "owner": owner, "session": session,
                "serial": self.serial, "request": request, "floor": self.use_floor,
                **({hint: True} if probe else {}),
                "since": time.monotonic(), "bypasses": 0,
                **({"version": self.version} if self.version is not None else {})}

    # The waits. `_wait` returns the index of the first of `handles` signalled, abandoned counted as signalled,
    # or `None` once `seconds` pass; a watched handle or the halt raises `Stopped` first.
    def _wait(self, handles: list, seconds: float | None) -> int | None:
        if self.halt is not None and self.halt.is_set():
            raise Stopped("halted")
        every = handles + [h for _, h in self.watch]
        ms = INFINITE if seconds is None else int(seconds * 1000)
        if self.halt is not None:   # an Event cannot be waited on with the handles: looked at every `POLL`
            ms = min(ms, int(POLL * 1000))
        if not every:
            time.sleep(ms / 1000)
            found = WAIT_TIMEOUT
        else:
            found = K.WaitForMultipleObjects(len(every), (w.HANDLE * len(every))(*every), False, ms)
        if found == WAIT_FAILED:
            raise Refused(f"cannot wait: Windows error {ctypes.get_last_error()}")
        if found == WAIT_TIMEOUT:
            if self.halt is not None and self.halt.is_set():
                raise Stopped("halted")
            return None
        index = found - 0x80 if found >= 0x80 else found
        if index >= len(handles):
            raise Stopped(self.watch[index - len(handles)][0])
        return index

    def _pause(self, seconds: float = POLL) -> None:
        self._wait([], seconds)

    def _check_worker(self):
        if self.place is not None and self.worker != threading.get_ident():
            raise Refused("the ticket belongs to another worker")

    def _locked(self, step, *, cleanup=False):
        """`step()` under the queue mutex, taken by this thread and released after."""

        self._check_worker()
        with _queue_lock(self.queue_name, None if cleanup else self._wait):
            try:
                return step()
            except OSError as error:
                raise Refused(f"{self.label} (ticket {self.counter}): {error}") from error

    def take(self) -> int:
        """A place: the counter raised, then its stop event and `.who`, then the place file created with no
        sharing, held open. All under the queue mutex, so a place anyone can see can be stopped and checked."""

        self.worker = threading.get_ident()

        def taken():
            counter_file = self.folder / "next"
            try:
                last = int(counter_file.read_text(encoding="utf-8").strip() or 0)
            except FileNotFoundError:
                last = 0
            except ValueError as error:
                raise Refused(f"`{counter_file}` is unreadable ({error}) — 확인 후 지우기") from None
            # Above every place and `.who` there is too: a lost counter never hands out a live place's number.
            last = max([last, *(int(p.stem) for p in self.grants.glob("*.json") if p.stem.isdigit())])
            counter = max([last, *(int(p.name.split(".")[0]) for p in (self.folder / "queue").iterdir()
                                   if p.name.split(".")[0].isdigit())]) + 1
            part = counter_file.with_suffix(f".{os.getpid()}.part")
            part.write_text(str(counter), encoding="utf-8")
            swap(part, counter_file)
            path = self.folder / "queue" / str(counter)
            event = K.CreateEventW(None, True, False, stop_event(counter, self.folder))
            if not event:
                raise Refused(f"cannot create the stop event of place {counter}: Windows error {ctypes.get_last_error()}")
            self.stop_handle = event
            who = path.with_name(f"{counter}.who")
            self.ticket = self._metadata(counter)
            self.note = self.grants / f"{counter}.json"
            _save(who, self.ticket)
            # GENERIC_READ | DELETE, no sharing, CREATE_NEW, deleted on close: held only while this process is.
            handle = K.CreateFileW(str(path), 0x80000000 | 0x00010000, 0, None, 1, 0x80 | 0x04000000, None)
            if handle == BAD or not handle:
                _remove(who)
                raise Refused(f"cannot create the place `{path}`: Windows error {ctypes.get_last_error()}")
            return counter, handle

        self.counter, self.place = self._locked(taken)
        self.watch.insert(0, ("stop", self.stop_handle))
        return self.counter

    def lead(self) -> None:
        """Open the legacy interlock on the worker that will commit and acknowledge the grant."""

        self._check_worker()
        self.lease = K.CreateMutexW(None, False, self.lease_name)
        if not self.lease:
            raise Refused(f"cannot open the GPU lease: Windows error {ctypes.get_last_error()}")

    def _snapshot(self):
        # The records themselves form the generation. Tickets are monotonic, including arrivals that
        # both start and finish during a sample. No second journal can get out of sync after a crash.
        path = self.marker
        try:
            legacy = _note(path, legacy=True)
            path = self.folder / "queue"
            tickets = _places(self.folder, self.version)
            grants, holders, foreign = {}, {}, {}
            for path in self.grants.iterdir():
                if path.suffix == ".json":
                    raw = _read(path)
                    version = _version(raw)
                    if version is not None and version != self.version:   # another protocol's: drains, never admitted
                        n = int(path.stem) if path.stem.isdigit() else -(len(foreign) + 1)
                        holders[n] = version
                        foreign[n] = (path, _foreign_note(raw))   # read here, under the mutex: never read again
                        continue
                    grant = _note(path)
                    n = grant["ticket"]
                    if path.name != f"{n}.json":
                        raise ValueError
                    if n in tickets:
                        _match_ticket(self.folder, tickets[n], grant)
                    grants[n] = _effective_grant(self.folder, grant)
                    holders[n] = version
            return tickets, grants, legacy, (self.folder / "next").read_bytes(), holders, foreign
        except (OSError, ValueError, KeyError, TypeError, Refused, OverflowError) as error:
            raise ValueError(f"GPU queue stopped: {INCONCLUSIVE}: {path} ({error})") from None

    def _recover(self, grants, legacy, exits, foreign):
        """A lost place alone proves no exit. Keep each unproven reservation — another protocol's included — until
        its members are gone, and keep the legacy interlock marker while any grant of any protocol still stands."""

        pending = {}
        for n, line in exits.items():
            if line:
                pending[n] = line
            else:
                path = foreign[n][0] if n in foreign else self.grants / f"{n}.json"
                _remove(path)
                grants.pop(n, None)
                foreign.pop(n, None)
        if legacy == MARKER and not grants and not foreign:
            _remove(self.marker)
        return pending

    def _select(self, tickets, grants, pending, found, reserved, cores, holders):
        ahead = sum(n < self.counter for n in tickets)
        waiters = {n: t for n, t in tickets.items() if n not in grants and t is not None}
        # An active holder of another protocol — an older launcher carries no version metadata — keeps the queue
        # conservative until it drains. A waiting ticket of another version is not a holder: it takes its turn
        # behind those ahead of it, as FIFO orders places.
        drain = sorted(n for n, version in holders.items() if n != self.counter and version != self.version)
        if drain:
            reason = f"protocol {self.version} drains {len(drain)} incompatible holder(s)"
            if pending:   # an unreadable or unproven foreign grant says why it holds the queue
                reason += " — " + "; ".join(pending.values())
            return reason, reason, ahead
        winner, reasons, bypass = _scan(waiters, grants, found, reserved, cores)
        proposed = reasons.get(self.counter, "grant" if winner == self.counter else "earlier ready")
        if self._serial_wait(tickets, grants, ahead):
            reason = next(iter(pending.values()), "legacy exclusive")
        elif self.serial:
            reason = machine.floor(found, ram_gb=self.request.ram_gb, vram_gb=self.request.vram_gb,
                                   default_floor=self.use_floor)
        else:
            reason = "" if winner == self.counter else proposed
            if reason and pending:
                reason += " — " + "; ".join(pending.values())
        if not reason:
            self._grant(tickets, bypass)
        return reason or "grant", proposed, ahead

    def _serial_wait(self, tickets, grants, ahead):
        if self.serial:
            return ahead or grants
        return (any(g["serial"] for g in grants.values()) or
                any(t is None or t["serial"] for n, t in tickets.items() if n < self.counter))

    def _grant(self, tickets, bypass):
        for n, pools in bypass.items():
            if n < self.counter and pools & _demand(self.ticket["request"]):
                older = tickets[n]
                _save(self.folder / "queue" / f"{n}.who", {**older, "bypasses": older["bypasses"] + 1})
        if not self.marker.exists():
            _save(self.marker, MARKER)
        self.ticket = tickets[self.counter]
        if self.request.compute == "none" and self.version == PROTOCOL:
            self.sharing = K.CreateEventW(None, True, True, _sharing_event(self.folder, self.counter))
            if not self.sharing:
                raise Refused(f"cannot create sharing event: Windows error {ctypes.get_last_error()}")
        self._write_note([self.me])

    def _commit(self, snapshot, found, reserved, cores, exits, legacy_wait):
        if self._snapshot() != snapshot or not 0 <= time.time() - found["at"] < machine.KEEP:
            return None
        tickets, grants, legacy, _, holders, foreign = snapshot
        if not tickets.get(self.counter):
            raise Refused("lost queue ticket")
        count = len(grants), len(foreign)
        pending = self._recover(grants, legacy, exits, foreign)
        if (len(grants), len(foreign)) != count:
            return None
        if self._wait([self.lease], 0) is None:
            return "legacy exclusive", "legacy interlock", sum(n < self.counter for n in tickets)
        try:
            if legacy and legacy != MARKER:
                if legacy_wait:
                    return legacy_wait, "legacy holder", 0
                _remove(self.marker)
            self._wait([], 0)
            return self._select(tickets, grants, pending, found, reserved, cores, holders)
        finally:
            K.ReleaseMutex(self.lease)

    def _shadow(self, decision, found):
        reason, proposed, ahead = decision
        if self.last_decision == decision:
            return
        ram = found.get("ram")
        row = {"at": time.time(), "ticket": self.counter, "phase": self.ticket["owner"]["phase"],
               "ahead": ahead, "reason": reason, "proposed": proposed,
               "free_ram_gb": ram[1] - ram[0] if ram else None,
               "free_vram_mib": [g["total"] - g["used"] for g in found.get("gpus") or []]}
        with (self.folder / "shadow.jsonl").open("a", encoding="utf-8") as log:
            log.write(json.dumps(row) + "\n")
        self.last_decision = decision

    def _attempt(self, cores):
        snapshot = self._locked(self._snapshot)
        tickets, grants, legacy, _, _holders, foreign = snapshot
        self._active_holders = _holder_summaries(grants)
        # Another protocol's grant whose place closed is settled like our own: never left on disk, never a stall.
        exits = {n: _pending(self.grants / f"{n}.json", grant) for n, grant in grants.items() if n not in tickets}
        exits.update({n: _pending(path, note) for n, (path, note) in foreign.items() if n not in tickets})
        legacy_wait = _pending(self.marker, legacy) if legacy and legacy != MARKER else ""
        found, reserved = _sample(grants)
        _possible(self.ticket, found, cores)

        def commit():
            decision = self._commit(snapshot, found, reserved, cores, exits, legacy_wait)
            if decision:
                self._shadow(decision, found)
            return decision
        return self._locked(commit)

    def _emit_state(self, phase: str, *, reason_code: str = "", reason: str = "", ahead: int = 0) -> None:
        if self.on_state is None:
            return
        self.on_state({
            "phase": phase,
            "reason_code": reason_code,
            "reason": reason,
            "ahead": ahead,
            "holders": list(self._active_holders),
            "queue_seconds": round(max(0.0, time.monotonic() - self.queued_at), 3),
            "at": time.time(),
        })

    def take_lease(self) -> None:
        """Callbacks and sampling run outside both mutexes. A stop through acknowledgement rolls back in finish."""

        shown = None
        cores = machine.cpu_slots()
        self.queued_at = time.monotonic()
        while True:
            try:
                decision = self._attempt(cores)
            except ValueError as error:
                decision = str(error), "", 0
            if decision is None:
                continue
            reason, _, ahead = decision
            if self.noted:
                self._wait([], 0)
                self._waiting(None)
                self._emit_state("executing")
                self._wait([], 0)
                return
            line = card = reason
            if reason == "legacy exclusive":
                count = f" — 앞에 {ahead}개" if ahead else ""
                line = f"단독 실행 작업 대기 중{count} (place {self.counter})"
                card = ahead or "단독 실행 작업이 끝나기를 기다린다"
            elif reason.startswith("protocol "):
                line = f"GPU 대기 중 — {reason}"
                card = "다른 프로토콜 버전의 작업이 끝나기를 기다린다 — " + reason
            elif "RAM free" in reason or "RAM unavailable" in reason:
                line = f"Job waits for free memory: {reason}"
                card = f"남는 메모리를 기다린다 — {reason}"
            elif reason.startswith("GPU lease waits"):
                card = "앞 작업의 프로세스가 끝나기를 기다린다 — " + reason.partition(": ")[2]
            if (key := re.sub(r"[\d.]+", "#", line)) != shown:
                self.say(line)
                shown = key
            self._waiting(card)
            self._emit_state("queued", reason_code=_reason_code(reason, self.request.compute), reason=reason, ahead=ahead)
            self._pause()

    def _waiting(self, what) -> None:
        if self.ahead_to:
            self.ahead_to(what)

    def _write_note(self, processes: list[dict], inconclusive: bool = False) -> None:
        with self._record_lock:
            record = {**self.ticket, "root": self.root_identity, "processes": [_identity(p) for p in processes],
                      "inconclusive": inconclusive, "proof": proven(self.proof)}
            _save(self.note, record)
            self.published = _ownership(record)
        self.noted = True

    def require_exclusive(self) -> None:
        """A verified non-exclusive grant contradicted its profile: this grant becomes exclusive so `_conflict`
        admits no new grant beside it, and the live record says so. Called from a sampler's thread: it touches no
        Windows wait handle, only the record, under the queue mutex."""

        try:
            self._locked_any(self._promote_ticket)
        except (Refused, OSError, ValueError) as error:
            # The sampler is best-effort, but a failed reservation change must reach the worker.
            self.promotion_error = Refused(f"cannot reserve exclusive compute (ticket {self.counter}): {error}")
            raise self.promotion_error from error

    def _revoke_sharing(self):
        if self.sharing:
            K.CloseHandle(self.sharing)
            self.sharing = None

    def _promote_ticket(self) -> None:
        """Rewrite both records the queue compares: the ticket anyone may read and the grant the next holder reads."""

        with self._record_lock:
            if not self.noted or self.ticket["request"]["compute"] == "unknown":
                return
            self._revoke_sharing()
            grant = _note(self.note)
            if any(grant[key] != value for key, value in self.ticket.items()):
                raise Refused("grant no longer matches its ticket")
            promoted = {**self.ticket, "request": {**self.ticket["request"], "compute": "unknown"}}
            failure = None
            who = self.folder / "queue" / f"{self.counter}.who"
            for path, record in ((self.note, {**grant, "request": promoted["request"]}), (who, promoted)):
                try:
                    _save(path, record)
                except OSError as error:
                    failure = error
                else:
                    self.ticket, self.request = promoted, Request(**promoted["request"])
            if failure:
                raise failure

    def _locked_any(self, step) -> None:
        """`step` under the queue mutex on any thread of this holder: the clock and records are shared, but no
        Windows handle of the owning worker is taken or released here. A wait that failed runs nothing and
        releases nothing, so no record is written outside the mutex."""

        with _queue_lock(self.queue_name):
            step()

    def _record_gap(self, gap: list[str]) -> None:
        """One line in `gpu\\gaps.jsonl` for an end released with a gap: what it was and the proof's numbers. A tail
        an earlier write left cut short is dropped first, so every line the file keeps reads as JSON."""

        line = json.dumps({"at": time.time(), "label": self.label, "holder": self.me, "root": self.root_identity,
                           "gap": gap, "proof": proven(self.proof)})
        with open(self.folder / "gaps.jsonl", "a+b") as log:   # ponytail: reads the whole file; gaps are rare
            log.seek(0)
            kept = log.read()
            whole = kept.rfind(b"\n") + 1
            if whole != len(kept):
                log.truncate(whole)
            log.write(line.encode("utf-8") + b"\n")

    # What the caller reports about its job.
    def root(self, identity: dict) -> None:
        """The job's root, still suspended: the note names it before it runs."""

        if not _valid(identity):
            raise Refused("cannot identify the suspended root")
        if self.proof is not None:
            if not self.proof.get("clean"):
                raise Refused("previous child exit not proven")
            self.proof, self.members = None, []
        self.root_identity = _identity(identity)
        self._locked(lambda: self._write_note([self.me, self.root_identity]), cleanup=True)

    def ended(self, proof: dict, members: list[dict] | None = None) -> None:
        """The final Job Object snapshot, including held members and roots with no join message."""

        self._check_worker()
        self.proof, self.members = proof, members if members is not None else list(proof.get("members") or [])

    def _settle(self):
        if self.proof is None:
            if self.root_identity is None:
                return
            self.proof = UNREAD
        if self.proof.get("clean"):
            return
        # A missing final member list does not erase the identity recorded before resume.
        members = self.members or ([self.root_identity] if self.root_identity else [])
        try:
            left, blind, gap = unproven(self.proof, members)
        except Exception:  # noqa: BLE001 -- an unreadable end is never a clean exit
            self.proof = UNREAD
            left, blind, gap = [m for m in members if _valid(m)], True, []
        if gap and not blind:
            self._holding(lambda: self._locked(lambda: self._record_gap(gap), cleanup=True), "gap record")
        if left or blind:
            self._holding(lambda: self._locked(lambda: self._write_note(left, blind), cleanup=True), "end note")
            self.noted = False  # the next worker must settle this grant
            self.say("GPU job's end not proven" + (" (inconclusive)" if blind else "") + ": "
                     + ", ".join(f"{Path(p.get('exe') or '?').name} {p['pid']}" for p in left)
                     + f" — {'; '.join(self.proof.get('reasons') or ['no reason recorded'])}")
        if gap and not blind:
            self.say(f"GPU job ended with a gap in what it followed, not holding the lease: {'; '.join(gap)}")

    def finish(self) -> None:
        """Only this worker can return the reservation, after teardown or a pre-launch cancellation."""

        self._check_worker()
        self._emit_state("closing")
        try:
            if self.noted:
                self._settle()
        finally:
            if self.lease:
                K.CloseHandle(self.lease)
                self.lease = None
            self.drop()

    def _holding(self, write, what: str) -> None:
        """`write` retried every `POLL` until it goes through, the lease held (`unwritten`) meanwhile."""

        self.unwritten = True
        said = False
        while True:
            try:
                write()
                self.unwritten = False
                return
            except (OSError, Refused) as error:
                if not said:
                    said = True
                    try:   # a closed output (a session gone) never ends the retry
                        self.say(f"GPU job's {what} could not be written ({error}); the lease stays held until it is")
                    except Exception:  # noqa: BLE001
                        pass
                time.sleep(POLL)

    def drop(self) -> None:
        self._check_worker()

        def dropped():
            who = self.folder / "queue" / f"{self.counter}.who"
            if self.noted and not self.unwritten:
                try:
                    _remove(self.note)
                except PermissionError:
                    # Neither the grant nor its ticket needs to be readable or replaceable at teardown.
                    _save(who.with_suffix(".released"), self.published)
                    K.CloseHandle(self.place)
                    self.place = None
                    raise
                self.noted = False
                if not any(self.grants.glob("*.json")) and _note(self.marker, legacy=True) == MARKER:
                    _remove(self.marker)
            K.CloseHandle(self.place)   # deleted on close
            self.place = None
            try:
                _remove(who)
            except OSError:
                pass

        try:
            if self.place is not None:
                self._locked(dropped, cleanup=True)
        finally:
            self._revoke_sharing()
            if self.place is not None:   # a failed mutex wait still releases the exclusive file handle
                K.CloseHandle(self.place)
                self.place = None
            if self.stop_handle is not None:
                K.CloseHandle(self.stop_handle)
                self.stop_handle = None


def _session_ticket(place, session_pid, keys):
    try:
        who = _read(place.with_suffix(".who"))
        session = who.get("session") or {}
        request = who.get("request") or {}
        return ((session_pid and session.get("pid") == session_pid)
                or keys.intersection(request.get("keys") or []))
    except (OSError, ValueError, TypeError, AttributeError):
        return False


def session_has_live_job(worktree: Path | str | None = None, *, session_pid: int | None = None,
                         folder: Path | None = None) -> tuple[bool, str]:
    """Only a held queue place proves liveness. Wrapper marks outlive commands."""
    if os.name != "nt" or not (worktree or session_pid):
        return False, ""
    try:
        root = folder or home()
        # Shared ancestors are not the worktree: sibling projects have the same parent keys.
        keys = set(conflicts(roots=[Path(worktree)])) if worktree else set()
        keys = {k for k in keys if not k.startswith("parent:")}
        keys.update(k.replace("root:", "parent:", 1) for k in tuple(keys))
        for place in (root / "queue").iterdir():
            if place.name.isdecimal() and probe(place) == "live" and _session_ticket(place, session_pid, keys):
                return True, "gpu_job" if (root / "grants" / f"{place.name}.json").is_file() else "gpu_queue"
    except (OSError, ValueError, Refused):
        pass
    return False, ""


def probe(path: Path) -> str:
    """`live` (held by a process), `free` (opens: no one holds it), `gone`, or the Windows error number."""

    handle = K.CreateFileW(str(path), 0x80000000, 0x7, None, 3, 0x80, None)   # read, share all, OPEN_EXISTING
    if handle and handle != BAD:
        K.CloseHandle(handle)
        return "free"
    error = ctypes.get_last_error()
    return {SHARING: "live", MISSING: "gone", NO_PATH: "gone"}.get(error, f"Windows error {error}")


@contextmanager
def held(label: str, halt=None, floor: bool = True, say=print, ahead=None, who: dict | None = None,
         ram_gb: float | None = None, vram_gb: float | None = None, *, request: Request | None = None,
         version: int | None = PROTOCOL, on_state=None):
    """A place, its turn and the lease for the block, on this thread; the holder for the block to report its root
    and its end proof to. Leaves the note and the place settled however the block ends. `version` is this
    launcher's protocol; None writes no version metadata, as an older launcher does."""

    holder = Holder(label, halt=halt, floor=floor, say=say, ahead=ahead, who=who, ram_gb=ram_gb, vram_gb=vram_gb,
                    request=request, version=version, on_state=on_state)
    try:
        holder.take()
        holder.lead()
        holder.take_lease()
        try:
            yield holder
        except (OSError, ValueError) as error:
            if holder.promotion_error and not (halt is not None and halt.is_set()):
                raise holder.promotion_error from error
            raise
        if holder.promotion_error:
            raise holder.promotion_error
    finally:
        holder.finish()


@contextmanager
def launched(label: str, halt, floor: bool = True, ahead=None, say=lambda line: None,
             ram_gb: float | None = None, vram_gb: float | None = None, *, request: Request | None = None,
             version: int | None = PROTOCOL, on_state=None):
    """`held` for the server's own launches, on the worker thread that runs them: the place and the lease before
    the launch and its deadlines start, kept until the program has ended. A halt while waiting is the owner's
    stop (`ValueError`); a queue the server cannot join is the owner's to see to (`RuntimeError`). Off Windows
    there is no queue."""

    if os.name != "nt":
        yield None
        return
    try:
        with held(label, halt=halt, floor=floor, say=say, ahead=ahead, ram_gb=ram_gb, vram_gb=vram_gb,
                  request=request, version=version, on_state=on_state) as holder:
            yield holder
    except Stopped:
        raise ValueError("사람이 멈췄다") from None
    except Refused as error:
        raise QueueError(f"호스트 GPU 큐에서 작업을 처리하지 못했습니다. {error}") from error


def stop(counter: int, session: dict | None, say=print) -> int:
    """`gpu_run.py --stop`: set place `counter`'s stop event and wait until the place is no longer live. Refuses a
    place whose `.who` names another session than `session`. 0 once the place is gone."""

    if why := joinable():
        say(f"{why}; a job started with `require_escalated` is stopped by a `--stop` with the same "
            "`require_escalated`")
        return 2
    folder = home()
    place, who = folder / "queue" / str(counter), folder / "queue" / f"{counter}.who"
    try:   # written before its place appears (`Holder.take`): a live place whose session cannot be read is refused
        named = _read(who).get("session")
    except (OSError, ValueError):
        named = None
    if not native_process.same(named, session):
        if probe(place) == "gone":
            say(f"place {counter} is gone")
            return 0
        say(f"place {counter} belongs to another session; not stopped")
        return 3
    event = K.OpenEventW(0x0002, False, stop_event(counter, folder))   # EVENT_MODIFY_STATE
    signalled = bool(event) and bool(K.SetEvent(event))
    error = ctypes.get_last_error()
    if event:
        K.CloseHandle(event)
    if not signalled:   # never a wait the runner was not told to end
        if probe(place) == "gone":
            say(f"place {counter} is gone")
            return 0
        say(f"cannot signal place {counter}'s stop (Windows error {error}); not stopped — the runner's job is "
            "still queued or running")
        return 4
    lease, queue, _ = names(folder)
    while True:
        state = probe(place)
        if state == "gone":
            break
        if state == "free":   # no holder: removed under the queue mutex, as any scan would
            with _queue_lock(queue):
                _remove(place)
                _retire(folder, who)
            break
        time.sleep(POLL)
    say(f"place {counter} is gone; the runner's own last line in its session says whether its command started")
    return 0
