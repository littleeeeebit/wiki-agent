"""Process-tree activity monitoring, stall diagnostics, and bounded turn recovery."""

from __future__ import annotations

import ctypes as c
from ctypes import wintypes as w
import os
from pathlib import Path
import struct
import time

from common import errorlog
from . import chat_busy
from .chat_events import Event


MAX_ZERO_PROGRESS_STALLS = 2
MAX_IDENTICAL_STALLS = 2
_POLL_INTERVAL = 2.0
_LOG_TAIL_LINES = 12
_LOG_TAIL_CHARS = 900
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_JOB_BASIC_PROCESS_ID_LIST = 3
_JOB_BASIC_AND_IO_ACCOUNTING = 8


class PromptTimeout(TimeoutError):
    """A live session went silent with no observable progress past its idle window."""

    def __init__(self, message: str, *, detail: str = "") -> None:
        super().__init__(message)
        self.detail = detail.strip()


if os.name == "nt":
    class _JobBasicAccounting(c.Structure):
        _fields_ = [
            ("TotalUserTime", c.c_int64),
            ("TotalKernelTime", c.c_int64),
            ("ThisPeriodTotalUserTime", c.c_int64),
            ("ThisPeriodTotalKernelTime", c.c_int64),
            ("TotalPageFaultCount", w.DWORD),
            ("TotalProcesses", w.DWORD),
            ("ActiveProcesses", w.DWORD),
            ("TotalTerminatedProcesses", w.DWORD),
        ]

    class _IoCounters(c.Structure):
        _fields_ = [
            ("ReadOperationCount", c.c_uint64),
            ("WriteOperationCount", c.c_uint64),
            ("OtherOperationCount", c.c_uint64),
            ("ReadTransferCount", c.c_uint64),
            ("WriteTransferCount", c.c_uint64),
            ("OtherTransferCount", c.c_uint64),
        ]

    class _JobBasicAndIo(c.Structure):
        _fields_ = [("BasicInfo", _JobBasicAccounting), ("IoInfo", _IoCounters)]

    _k32 = c.WinDLL("kernel32", use_last_error=True)
    _k32.QueryInformationJobObject.argtypes = [w.HANDLE, c.c_int, c.c_void_p, w.DWORD, c.c_void_p]
    _k32.QueryInformationJobObject.restype = w.BOOL
    _k32.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
    _k32.OpenProcess.restype = w.HANDLE
    _k32.GetProcessTimes.argtypes = [w.HANDLE, c.c_void_p, c.c_void_p, c.c_void_p, c.c_void_p]
    _k32.GetProcessTimes.restype = w.BOOL
    _k32.GetProcessIoCounters.argtypes = [w.HANDLE, c.c_void_p]
    _k32.GetProcessIoCounters.restype = w.BOOL
    _k32.QueryFullProcessImageNameW.argtypes = [w.HANDLE, w.DWORD, w.LPWSTR, c.POINTER(w.DWORD)]
    _k32.QueryFullProcessImageNameW.restype = w.BOOL
    _k32.CloseHandle.argtypes = [w.HANDLE]
    _k32.CloseHandle.restype = w.BOOL


def _job_handle(job) -> int | None:
    if os.name != "nt" or isinstance(job, bool) or not isinstance(job, int) or job <= 0:
        return None
    return job


def _job_total_processes(job: int) -> int | None:
    info = _JobBasicAndIo()
    if not _k32.QueryInformationJobObject(job, _JOB_BASIC_AND_IO_ACCOUNTING, c.byref(info), c.sizeof(info), None):
        return None
    return int(info.BasicInfo.TotalProcesses)


def _job_pids(job: int) -> list[int]:
    capacity = 64
    ptr_size = c.sizeof(c.c_size_t)
    for _ in range(4):
        header_size = 8
        buf_size = header_size + capacity * ptr_size
        buf = c.create_string_buffer(buf_size)
        ok = _k32.QueryInformationJobObject(job, _JOB_BASIC_PROCESS_ID_LIST, buf, buf_size, None)
        if not ok:
            if c.get_last_error() == 234:  # ERROR_MORE_DATA
                assigned, _ = struct.unpack_from("<II", buf, 0)
                capacity = max(capacity * 2, assigned + 16)
                continue
            return []
        _, count = struct.unpack_from("<II", buf, 0)
        fmt = "<Q" if ptr_size == 8 else "<I"
        return [struct.unpack_from(fmt, buf, header_size + i * ptr_size)[0] for i in range(count)]
    return []


def _process_counters(pid: int) -> tuple[int, int, int, int] | None:
    """Return `(creation_time, cpu_ticks, io_bytes, io_ops)` for `pid`, or `None` if unavailable."""
    handle = _k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None
    try:
        created, exited, kernel, user = c.c_uint64(), c.c_uint64(), c.c_uint64(), c.c_uint64()
        if not _k32.GetProcessTimes(handle, c.byref(created), c.byref(exited), c.byref(kernel), c.byref(user)):
            return None
        io = _IoCounters()
        if not _k32.GetProcessIoCounters(handle, c.byref(io)):
            return None
        io_bytes = int(io.ReadTransferCount + io.WriteTransferCount + io.OtherTransferCount)
        io_ops = int(io.ReadOperationCount + io.WriteOperationCount + io.OtherOperationCount)
        return int(created.value), int(kernel.value + user.value), io_bytes, io_ops
    finally:
        _k32.CloseHandle(handle)


def _process_basename(pid: int) -> str:
    handle = _k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ""
    try:
        buf = c.create_unicode_buffer(1024)
        size = w.DWORD(len(buf))
        if not _k32.QueryFullProcessImageNameW(handle, 0, buf, c.byref(size)):
            return ""
        return Path(buf.value).name
    finally:
        _k32.CloseHandle(handle)


def _watched_file_stamps(brain_dir: Path | None) -> dict[Path, tuple[int, int]]:
    if brain_dir is None or not brain_dir.is_dir():
        return {}
    stamps: dict[Path, tuple[int, int]] = {}
    for rel in ("logs/transcript.jsonl",):
        target = brain_dir / rel
        try:
            st = target.stat()
            stamps[target] = (st.st_mtime_ns, st.st_size)
        except OSError:
            pass
    tasks_dir = brain_dir / "tasks"
    if tasks_dir.is_dir():
        try:
            for entry in tasks_dir.iterdir():
                if entry.suffix == ".log" and entry.is_file():
                    st = entry.stat()
                    stamps[entry] = (st.st_mtime_ns, st.st_size)
        except OSError:
            pass
    return stamps


def _latest_task_log_tail(brain_dir: Path | None, since_ns: int) -> str:
    if brain_dir is None:
        return ""
    tasks_dir = brain_dir / "tasks"
    if not tasks_dir.is_dir():
        return ""
    latest: tuple[int, Path] | None = None
    try:
        for entry in tasks_dir.iterdir():
            if entry.suffix != ".log" or not entry.is_file():
                continue
            st = entry.stat()
            if st.st_size > 0 and st.st_mtime_ns >= since_ns:
                if latest is None or st.st_mtime_ns > latest[0]:
                    latest = (st.st_mtime_ns, entry)
    except OSError:
        return ""
    if latest is None:
        return ""
    path = latest[1]
    try:
        raw = path.read_bytes()
    except OSError:
        return ""
    text = raw[-8192:].decode("utf-8", errors="replace")
    lines = [line.rstrip() for line in text.splitlines() if line.strip()]
    tail = "\n".join(lines[-_LOG_TAIL_LINES:])[-_LOG_TAIL_CHARS:]
    if not tail:
        return ""
    return f"Last task log ({path.name}):\n{errorlog.redact(tail)}"


class JobActivityMonitor:
    """Track non-baseline descendant CPU/I/O and task log progress inside a provider's job.

    Baseline harness PIDs (the ACP parent/worker or Node runtime itself) are excluded so
    idle event-loop polling never disguises a truly stalled or deadlocked turn as active.
    """

    def __init__(self, job=None, *, brain_dir: Path | None = None,
                 poll_interval: float = _POLL_INTERVAL) -> None:
        self._job = _job_handle(job)
        self._brain_dir = brain_dir
        self._poll_interval = poll_interval
        self._baseline: set[int] = set()
        self._total_procs: int | None = None
        self._descendants: dict[tuple[int, int], tuple[int, int, int]] = {}
        self._files: dict[Path, tuple[int, int]] = {}
        self._started_ns = time.time_ns()
        self._last_poll: float | None = None
        self.last_activity = 0.0
        self.capture_baseline()

    def capture_baseline(self) -> None:
        """Record the harness's own PIDs and existing files before a turn starts."""
        self._started_ns = time.time_ns()
        self._files = _watched_file_stamps(self._brain_dir)
        if self._job is None:
            return
        self._baseline = set(_job_pids(self._job))
        self._total_procs = _job_total_processes(self._job)
        self._descendants.clear()

    def begin_turn(self) -> None:
        """Reset per-turn file/log watermarks while keeping the original harness baseline PIDs."""
        self._started_ns = time.time_ns()
        self._last_poll = None
        self.last_activity = 0.0
        self._files = _watched_file_stamps(self._brain_dir)
        if self._job is not None:
            self._total_procs = _job_total_processes(self._job)
            self._descendants.clear()

    @property
    def has_job(self) -> bool:
        return self._job is not None

    def set_brain_dir(self, brain_dir: Path | None) -> None:
        self._brain_dir = brain_dir
        self._files = _watched_file_stamps(brain_dir)

    def _poll_job(self) -> bool:
        if self._job is None:
            return False
        moved = False
        total = _job_total_processes(self._job)
        if total is not None:
            if self._total_procs is not None and total > self._total_procs:
                moved = True
            self._total_procs = total
        live_keys: set[tuple[int, int]] = set()
        for pid in _job_pids(self._job):
            if pid in self._baseline:
                continue
            counters = _process_counters(pid)
            if counters is None:
                continue
            key = (pid, counters[0])
            live_keys.add(key)
            current = counters[1:]
            previous = self._descendants.get(key)
            if previous is None or current != previous:
                moved = True
            self._descendants[key] = current
        for stale in list(self._descendants):
            if stale not in live_keys:
                self._descendants.pop(stale, None)
        return moved

    def _poll_files(self) -> bool:
        current = _watched_file_stamps(self._brain_dir)
        moved = any(self._files.get(path) != stamp for path, stamp in current.items())
        self._files = current
        return moved

    def poll(self) -> float:
        """Return the latest monotonic timestamp of verified descendant or log progress."""
        now = time.monotonic()
        if self._last_poll is not None and now - self._last_poll < self._poll_interval:
            return self.last_activity
        self._last_poll = now
        job_moved = self._poll_job()
        files_moved = self._poll_files()
        if job_moved or files_moved:
            self.last_activity = now
        return self.last_activity

    def active_descendant_names(self) -> list[str]:
        if self._job is None:
            return []
        names: list[str] = []
        for pid in _job_pids(self._job):
            if pid in self._baseline:
                continue
            name = _process_basename(pid)
            if name and name not in names:
                names.append(name)
        return names

    def diagnose(self) -> str:
        """Summarize still-living silent descendants and recent task-log tail before teardown."""
        parts: list[str] = []
        names = self.active_descendant_names()
        if names:
            parts.append("Active child processes with no CPU/I/O progress: " + ", ".join(names[:8]))
        tail = _latest_task_log_tail(self._brain_dir, self._started_ns)
        if tail:
            parts.append(tail)
        return "\n".join(parts)


def agy_brain_dir(session_id: str, runtime: Path | None = None) -> Path | None:
    if not session_id:
        return None
    root = (runtime / "home") if runtime is not None else Path.home()
    return root / ".gemini" / "antigravity-cli" / "brain" / session_id / ".system_generated"


def stall_recovery_prompt(original_text: str, *, write: bool, resumed: bool, diagnostic: str = "") -> str:
    """Build a self-contained continuation prompt after a wedged worker is reconnected."""
    parts = [
        "The previous agent connection went silent with no observable progress and was automatically reconnected."
    ]
    if diagnostic.strip():
        parts.append("Observed stall state before reconnect:\n" + diagnostic.strip())
    if write:
        parts.append(
            "Inspect current git status, commits, partial files, and any command or test that may have hung or "
            "deadlocked before continuing this same task. Preserve completed work. Do not repeat external side "
            "effects, and fix any deadlocked test or command instead of re-running it unchanged. Finish the "
            "remaining checks and return the required closing block."
        )
    else:
        parts.append(
            "Continue this same request from where the previous turn stopped without redoing completed inspection. "
            "Return the complete required answer."
        )
    if not resumed:
        parts.append("Original request:\n" + original_text)
    return "\n\n".join(parts)


def _stall_notice(event: Event, attempt: int) -> str:
    detail = str((event.meta or {}).get("stall_detail") or "").strip()
    head = f"{event.text}. 작업을 자동으로 재연결해 이어갑니다 (복구 {attempt}회)."
    return f"{head}\n{detail}" if detail else head


def _carry_stall_spend(carried, cost, paid, reported, stalled: Event, worked: bool):
    carried = chat_busy._carry_tokens(carried, stalled, worked)
    price = (stalled.meta or {}).get("cost_usd")
    if isinstance(price, (int, float)):
        paid, reported = paid + price, True
        cost = None if cost is None else cost + price
    elif worked:
        cost = None
    return carried, cost, paid, reported


def _merge_stall_meta(event: Event, carried, cost, paid, reported, recoveries: int) -> None:
    if not recoveries:
        return
    if event.kind == "done":
        event.meta = chat_busy.charged(event.meta, carried, cost)
        return
    if event.kind == "error":
        sent = not (event.meta or {}).get("unsent")
        spent = {"cost_usd": paid, **({"cost_partial": True} if sent or cost is None else {})} if reported else {}
        meta = {k: v for k, v in (event.meta or {}).items() if k != "unsent"} | spent
        event.meta = chat_busy._error_usage(meta, carried, sent=sent)


def _should_stop_stall_recovery(worked: bool, detail: str, prev_detail: str,
                                zero_progress: int, same_detail: int) -> tuple[bool, int, int]:
    zero_progress = 0 if worked else zero_progress + 1
    same_detail = (same_detail + 1) if (detail and detail == prev_detail) else 0
    stop = zero_progress > MAX_ZERO_PROGRESS_STALLS or same_detail >= MAX_IDENTICAL_STALLS
    return stop, zero_progress, same_detail


def _consume_stall_attempt(stream, carried, cost, paid, reported, recoveries: int):
    worked, stalled = False, None
    try:
        for event in stream:
            if event.kind == "error" and (event.meta or {}).get("acp_prompt_timeout"):
                stalled = event
                break
            if (event.meta or {}).get("tool") not in ("busy", "astra_guard"):
                worked = worked or event.kind in ("delta", "progress", "tool", "approval")
            _merge_stall_meta(event, carried, cost, paid, reported, recoveries)
            yield event
    finally:
        stream.close()
    return worked, stalled


def recover_stalls(run_attempt, original_text, *, write: bool, isolated: bool, over, mark,
                   has_session=None):
    """Reconnect and continue automatically when a live session stalls with zero progress.

    Active builds/tests/streams never trigger `acp_prompt_timeout` because process-tree and
    relay monitors keep the deadline sliding. When a genuine stall or deadlocked child
    occurs, this generator cleanly restarts the worker and feeds back any captured
    diagnostic evidence, resetting the zero-progress budget whenever an attempt moves forward.
    """

    carried, cost, paid, reported = {}, 0.0, 0.0, False
    recoveries = zero_progress = same_detail = 0
    prev_detail = ""
    current_text, fallback = original_text, ""
    while True:
        stream = run_attempt(current_text, recovering=recoveries > 0, stall_fallback=fallback)
        worked, stalled = yield from _consume_stall_attempt(stream, carried, cost, paid, reported, recoveries)
        if stalled is None:
            return
        detail = str((stalled.meta or {}).get("stall_detail") or "").strip()
        stop, zero_progress, same_detail = _should_stop_stall_recovery(
            worked, detail, prev_detail, zero_progress, same_detail)
        prev_detail = detail
        if over() or stop:
            if not over():
                stalled.meta = {**(stalled.meta or {}), "stall_recovery_exhausted": True}
            _merge_stall_meta(stalled, carried, cost, paid, reported, recoveries)
            yield stalled
            return
        carried, cost, paid, reported = _carry_stall_spend(carried, cost, paid, reported, stalled, worked)
        recoveries += 1
        yield mark(Event("progress", _stall_notice(stalled, recoveries),
                         {"tool": "stall_recovery", "recovery": recoveries,
                          **({"stall_detail": detail} if detail else {})}))
        fallback = original_text() if callable(original_text) else original_text
        resumed = (not isolated) and (True if has_session is None else bool(has_session()))
        current_text = stall_recovery_prompt(fallback, write=write, resumed=resumed, diagnostic=detail)

