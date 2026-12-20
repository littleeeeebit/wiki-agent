"""One GPU job at a time on this machine, in the order the jobs asked (plan 15a, "The queue's order and the lease").

Every participant follows the same protocol: the hook's runner (`gpu_run`) for an agent's GPU job, and the
server's own launches on the thread that runs them.

- Whose. The queue belongs to the account owning the hub checkout's folder. A process of any other account, the
  Codex sandbox's among them, runs nothing and creates nothing (`joinable`).
- Where. `wiki-agent-data\\gpu` under the owner's `FOLDERID_LocalAppData`, never `TEMP` or `LOCALAPPDATA`, so a
  shell and the server's gate, which points `TEMP` elsewhere, see one queue.
- The lease, mutex `Local\\wiki-agent-gpu`, is the only permission to run, owned by the thread that runs the job.
- The holder note, `gpu\\holder`, survives a holder that ends without cleaning up: written right after the lease
  is taken, it names the holder and the job's root; an end proven clean clears it, an unproven one leaves the
  processes not proven gone, or `inconclusive`. Every acquisition reads it first and waits for what it names.
- A place gives the order: under mutex `Local\\wiki-agent-gpu-queue` a taker raises the counter in `gpu\\next` and
  creates `gpu\\queue\\<counter>` with no sharing, held open while it waits and runs (and deleted on close). The
  head is the lowest place a live process holds; a place that opens belongs to no one and is removed; any other
  error stops the queue until it can be decided. Nothing is timed out anywhere.
- The head, holding the lease, waits for the free-memory floor (`machine.floor`) unless it is the owner's round.
"""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import re
import threading
import time
from contextlib import contextmanager
from ctypes import wintypes as w
from pathlib import Path

import machine
import native_process

HUB = Path(__file__).resolve().parent.parent
POLL = 0.5   # seconds between looks at the queue and at a note's processes: a pace, never a limit
FLOOR_EVERY = 2.0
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

SESSIONS = {"claude.exe", "codex.exe"}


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


# -- One participant --------------------------------------------------------------------------------------------------

class Holder:
    """One job's place, lease and note. Every method but `stop_line` runs on one thread: the lease is that
    thread's. `watch` is [(name, handle)] that end the wait when signalled (the stop event, the shell, the session);
    `halt` an Event checked between waits. `say` gets each line for whoever watches; `ahead` what the wait is for
    the card: the count of places in front, a short reason once at the head (the lease, a note, the floor), and
    `None` only when the launch may go."""

    def __init__(self, label: str, watch=(), halt=None, floor: bool = True, say=print, ahead=None, who: dict | None = None,
                 ram_gb: float | None = None, vram_gb: float | None = None):
        self.ram_gb, self.vram_gb = ram_gb, vram_gb
        if why := joinable():
            raise Refused(why)
        self.label, self.watch, self.halt, self.use_floor = label, list(watch), halt, floor
        self.say, self.ahead_to, self.who = say, ahead, who or {}
        self.folder = home()
        self.lease_name, self.queue_name, self.stop_prefix = names(self.folder)
        (self.folder / "queue").mkdir(parents=True, exist_ok=True)
        self.counter = self.place = self.lease = self.stop_handle = None
        self.noted = False   # this holder wrote the note: until then the note is an earlier holder's, left alone
        self.root_identity, self.proof, self.members = None, None, []
        self.unwritten = False   # an unproven end whose note is not yet written: the lease is not released
        self.me = native_process.identity(os.getpid())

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

    def _locked(self, step, *, cleanup=False):
        """`step()` under the queue mutex, taken by this thread and released after."""

        mutex = K.CreateMutexW(None, False, self.queue_name)
        if not mutex:
            raise Refused(f"cannot open the queue mutex: Windows error {ctypes.get_last_error()}")
        try:
            if cleanup:   # a stop ends the job, but its place still has to be cleared
                result = K.WaitForMultipleObjects(1, (w.HANDLE * 1)(mutex), False, INFINITE)
                if result not in (0, 0x80):
                    raise Refused(f"cannot wait for the queue mutex: Windows error {ctypes.get_last_error()}")
            else:
                while self._wait([mutex], None) is None:
                    pass
            try:
                return step()
            finally:
                K.ReleaseMutex(mutex)
        finally:
            K.CloseHandle(mutex)

    def take(self) -> int:
        """A place: the counter raised, then its stop event and `.who`, then the place file created with no
        sharing, held open. All under the queue mutex, so a place anyone can see can be stopped and checked."""

        def taken():
            counter_file = self.folder / "next"
            try:
                last = int(counter_file.read_text(encoding="utf-8").strip() or 0)
            except FileNotFoundError:
                last = 0
            except ValueError as error:
                raise Refused(f"`{counter_file}` is unreadable ({error}) — 확인 후 지우기") from None
            # Above every place and `.who` there is too: a lost counter never hands out a live place's number.
            counter = max([last, *(int(p.name.split(".")[0]) for p in (self.folder / "queue").iterdir()
                                   if p.name.split(".")[0].isdigit())]) + 1
            part = counter_file.with_suffix(f".{os.getpid()}.part")
            part.write_text(str(counter), encoding="utf-8")
            os.replace(part, counter_file)
            path = self.folder / "queue" / str(counter)
            event = K.CreateEventW(None, True, False, stop_event(counter, self.folder))
            if not event:
                raise Refused(f"cannot create the stop event of place {counter}: Windows error {ctypes.get_last_error()}")
            self.stop_handle = event
            who = path.with_name(f"{counter}.who")
            who.write_text(json.dumps({**self.who, "label": self.label, "holder": self.me}), encoding="utf-8")
            # GENERIC_READ | DELETE, no sharing, CREATE_NEW, deleted on close: held only while this process is.
            handle = K.CreateFileW(str(path), 0x80000000 | 0x00010000, 0, None, 1, 0x80 | 0x04000000, None)
            if handle == BAD or not handle:
                who.unlink(missing_ok=True)
                raise Refused(f"cannot create the place `{path}`: Windows error {ctypes.get_last_error()}")
            return counter, handle

        self.counter, self.place = self._locked(taken)
        self.watch.insert(0, ("stop", self.stop_handle))
        return self.counter

    def _scan(self) -> tuple[int, list[str]]:
        """(live places ahead of this one, the places that could not be decided), removing places no one holds."""

        ahead, stuck = 0, []

        def scan():
            nonlocal ahead
            for who in (self.folder / "queue").glob("*.who"):   # a runner killed outright leaves its `.who`
                if not who.with_suffix("").exists():
                    who.unlink(missing_ok=True)
            for path in sorted((p for p in (self.folder / "queue").iterdir() if p.name.isdigit()),
                               key=lambda p: int(p.name)):
                if int(path.name) >= self.counter:
                    break
                state = probe(path)
                if state == "live":
                    ahead += 1
                elif state == "free":
                    path.unlink(missing_ok=True)
                    path.with_name(path.name + ".who").unlink(missing_ok=True)
                elif state == "gone":
                    path.with_name(path.name + ".who").unlink(missing_ok=True)
                else:
                    stuck.append(f"{path} ({state})")

        self._locked(scan)
        return ahead, stuck

    def lead(self) -> None:
        """Wait until this place is the head: no live or undecided place below it."""

        shown = None
        while True:
            ahead, stuck = self._scan()
            if not ahead and not stuck:
                return
            line = (f"GPU queue stopped: place {', '.join(stuck)} cannot be decided — 확인 후 지우기 once its "
                    "process is gone" if stuck else f"GPU 대기 중 — 앞에 {ahead}개 (place {self.counter})")
            if line != shown:
                self.say(line)
                shown = line
            self._waiting("판단할 수 없는 자리가 있다 — 확인 후 지우기" if stuck else ahead)
            self._pause()

    def _waiting(self, what) -> None:
        if self.ahead_to:
            self.ahead_to(what)

    def take_lease(self) -> None:
        """The lease, then the note any earlier holder left, then the floor; the note names this holder."""

        mutex = K.CreateMutexW(None, False, self.lease_name)
        if not mutex:
            raise Refused(f"cannot open the GPU lease: Windows error {ctypes.get_last_error()}")
        try:
            if self._wait([mutex], 0) is None:
                self._waiting("GPU를 지금 쓰는 작업이 끝나기를 기다린다")
                while self._wait([mutex], None) is None:
                    pass
        except BaseException:
            K.CloseHandle(mutex)
            raise
        self.lease = mutex
        self._settle_note()
        if self.use_floor or self.ram_gb is not None or self.vram_gb is not None:
            self._floor()
        self._write_note([self.me])
        self._waiting(None)

    def _settle_note(self) -> None:
        note, shown = self.folder / "holder", None
        while True:
            try:
                left = json.loads(note.read_text(encoding="utf-8"))
            except FileNotFoundError:
                return
            except (OSError, ValueError):
                left = {"inconclusive": True, "processes": []}
            if left.get("inconclusive"):
                why = (left.get("proof") or {}).get("reasons") or ["이유 기록 없음"]
                line = f"{INCONCLUSIVE} ({'; '.join(why)}): `{note}`"
                self._waiting(line)
            else:
                alive = [p for p in left.get("processes") or [] if not gone(p)]
                if not alive:
                    note.unlink(missing_ok=True)
                    return
                line = "GPU lease waits for the last holder's processes to exit: " + ", ".join(
                    f"{Path(p.get('exe') or '?').name} {p['pid']}" for p in alive)
                self._waiting("앞 작업의 프로세스가 끝나기를 기다린다 — " + ", ".join(
                    f"{Path(p.get('exe') or '?').name} {p['pid']}" for p in alive))
            if line != shown:
                self.say(line)
                shown = line
            self._pause()

    def _floor(self) -> None:
        shown = None
        while True:
            found = machine.sample(fresh=True)
            if self.ram_gb and (ram := found.get("ram")) and self.ram_gb >= ram[1]:
                raise Refused(f"RAM request {self.ram_gb:g} GB must be below physical RAM {ram[1]:g} GB")
            if self.vram_gb and (gpus := found.get("gpus")):
                capacity = max(g["total"] for g in gpus) / 1024
                if self.vram_gb >= capacity:
                    raise Refused(f"VRAM request {self.vram_gb:g} GB must be below GPU capacity {capacity:g} GB")
            short = machine.floor(found, ram_gb=self.ram_gb, vram_gb=self.vram_gb, default_floor=self.use_floor)
            if not short:
                return
            line = f"GPU job waits for free memory: {short}"
            self._waiting(f"남는 메모리를 기다린다 — {short}")
            if (key := re.sub(r"[\d.]+", "#", line)) != shown:   # said again when what is short changes
                self.say(line)
                shown = key
            self._pause(FLOOR_EVERY)

    def _write_note(self, processes: list[dict], inconclusive: bool = False) -> None:
        note = self.folder / "holder"
        part = note.with_suffix(f".{os.getpid()}.{threading.get_ident()}.part")
        part.write_text(json.dumps({"label": self.label, "holder": self.me, "root": self.root_identity,
                                    "processes": [p for p in processes if p], "inconclusive": inconclusive,
                                    "proof": proven(self.proof)}),
                        encoding="utf-8")
        os.replace(part, note)
        self.noted = True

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

        self.root_identity = identity
        self._write_note([self.me, identity])

    def ended(self, proof: dict, members: list[dict] | None = None) -> None:
        """The job's end proof (`owned_job.Job.end`), with every member it learned when `proof` lacks them."""

        self.proof, self.members = proof, members if members is not None else list(proof.get("members") or [])

    def finish(self) -> None:
        """Clear the note after a clean end, or leave the processes not proven gone; release the lease; drop the
        place. Every step is tried whatever an earlier one did."""

        try:
            if self.lease is not None and self.noted:   # stopped before its own note: an earlier one stays
                # Nothing started (no root, no proof), or a clean end: cleared. A proof that is not clean stays,
                # a root rolled back before its identity was read included.
                if (self.root_identity is None and self.proof is None) or (self.proof or {}).get("clean"):
                    (self.folder / "holder").unlink(missing_ok=True)
                else:
                    members = self.members or [m for m in [self.root_identity] if m]
                    left, blind, gap = unproven(self.proof, members)
                    if gap and not blind:   # kept before the lease goes; the start's note stays until it is
                        self._holding(lambda: self._record_gap(gap), "gap record")
                        self.say(f"GPU job ended with a gap in what it followed, not holding the lease: {'; '.join(gap)}")
                    self._end_note(left, blind)
                    if left or blind:
                        self.say("GPU job's end not proven" + (" (inconclusive)" if blind else "") + ": "
                                 + ", ".join(f"{Path(p.get('exe') or '?').name} {p['pid']}" for p in left)
                                 + f" — {'; '.join((self.proof or {}).get('reasons') or ['no reason recorded'])}")
                    else:
                        (self.folder / "holder").unlink(missing_ok=True)
        finally:
            try:
                if self.lease is not None and not self.unwritten:
                    K.ReleaseMutex(self.lease)
                    K.CloseHandle(self.lease)
                    self.lease = None
            finally:
                self.drop()

    def _end_note(self, processes: list[dict], inconclusive: bool) -> None:
        """The note an unproven end leaves, written before the lease goes: until it is, the lease stays held
        (`unwritten`), retried every `POLL`, so the next holder never reads the start's note in its place. An
        exit before it is written leaves the lease to Windows, as a crash does."""

        self._holding(lambda: self._write_note(processes, inconclusive), "end note")

    def _holding(self, write, what: str) -> None:
        """`write` retried every `POLL` until it goes through, the lease held (`unwritten`) meanwhile."""

        self.unwritten = True
        said = False
        while True:
            try:
                write()
                self.unwritten = False
                return
            except OSError as error:
                if not said:
                    said = True
                    try:   # a closed output (a session gone) never ends the retry
                        self.say(f"GPU job's {what} could not be written ({error}); the lease stays held until it is")
                    except Exception:  # noqa: BLE001
                        pass
                time.sleep(POLL)

    def drop(self) -> None:
        def dropped():
            K.CloseHandle(self.place)   # deleted on close
            self.place = None
            try:
                (self.folder / "queue" / f"{self.counter}.who").unlink(missing_ok=True)
            except OSError:
                pass

        try:
            if self.place is not None:
                self._locked(dropped, cleanup=True)
        finally:
            if self.place is not None:   # a failed mutex wait still releases the exclusive file handle
                K.CloseHandle(self.place)
                self.place = None
            if self.stop_handle is not None:
                K.CloseHandle(self.stop_handle)
                self.stop_handle = None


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
         ram_gb: float | None = None, vram_gb: float | None = None):
    """A place, its turn and the lease for the block, on this thread; the holder for the block to report its root
    and its end proof to. Leaves the note and the place settled however the block ends."""

    holder = Holder(label, halt=halt, floor=floor, say=say, ahead=ahead, who=who, ram_gb=ram_gb, vram_gb=vram_gb)
    try:
        holder.take()
        holder.lead()
        holder.take_lease()
        yield holder
    finally:
        holder.finish()


@contextmanager
def launched(label: str, halt, floor: bool = True, ahead=None, say=lambda line: None,
             ram_gb: float | None = None, vram_gb: float | None = None):
    """`held` for the server's own launches, on the worker thread that runs them: the place and the lease before
    the launch and its deadlines start, kept until the program has ended. A halt while waiting is the owner's
    stop (`ValueError`); a queue the server cannot join is the owner's to see to (`RuntimeError`). Off Windows
    there is no queue."""

    if os.name != "nt":
        yield None
        return
    try:
        with held(label, halt=halt, floor=floor, say=say, ahead=ahead, ram_gb=ram_gb, vram_gb=vram_gb) as holder:
            yield holder
    except Stopped:
        raise ValueError("사람이 멈췄다") from None
    except Refused as error:
        raise RuntimeError(f"GPU 줄에 서지 못했다 — {error}") from None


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
        named = json.loads(who.read_text(encoding="utf-8")).get("session")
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
            mutex = K.CreateMutexW(None, False, queue)
            K.WaitForMultipleObjects(1, (w.HANDLE * 1)(mutex), False, INFINITE)
            try:
                place.unlink(missing_ok=True)
                who.unlink(missing_ok=True)
            finally:
                K.ReleaseMutex(mutex)
                K.CloseHandle(mutex)
            break
        time.sleep(POLL)
    say(f"place {counter} is gone; the runner's own last line in its session says whether its command started")
    return 0
