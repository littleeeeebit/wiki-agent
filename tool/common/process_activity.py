"""Windows Job Object process-tree activity monitoring shared by agents and gates."""

from __future__ import annotations

import ctypes as c
from ctypes import wintypes as w
import os
from pathlib import Path
import struct
import time


_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_JOB_BASIC_PROCESS_ID_LIST = 3
_JOB_BASIC_AND_IO_ACCOUNTING = 8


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


def job_handle(job) -> int | None:
    if os.name != "nt" or isinstance(job, bool) or not isinstance(job, int) or job <= 0:
        return None
    return job


def job_total_processes(job: int) -> int | None:
    if os.name != "nt":
        return None
    info = _JobBasicAndIo()
    if not _k32.QueryInformationJobObject(job, _JOB_BASIC_AND_IO_ACCOUNTING, c.byref(info), c.sizeof(info), None):
        return None
    return int(info.BasicInfo.TotalProcesses)


def job_pids(job: int) -> list[int]:
    if os.name != "nt":
        return []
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


def process_counters(pid: int) -> tuple[int, int, int, int] | None:
    """Return `(creation_time, cpu_ticks, io_bytes, io_ops)` for `pid`, or `None` if unavailable."""
    if os.name != "nt":
        return None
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


def process_basename(pid: int) -> str:
    if os.name != "nt":
        return ""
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


class ProcessTreeActivity:
    """Track CPU, I/O, and process-creation progress inside a Windows Job Object.

    Set `exclude_baseline=True` for long-lived harnesses whose idle event loops must not
    mask a stalled turn. Set `exclude_baseline=False` for bounded command trees such as
    gates, where the root process itself may compile or load weights quietly.
    """

    def __init__(self, job=None, *, exclude_baseline: bool = True, poll_interval: float = 1.0) -> None:
        self._job = job_handle(job)
        self._exclude_baseline = exclude_baseline
        self._poll_interval = poll_interval
        self._baseline: set[int] = set()
        self._total_procs: int | None = None
        self._tracked: dict[tuple[int, int], tuple[int, int, int]] = {}
        self._last_poll: float | None = None
        self.last_activity = 0.0
        self.capture_baseline()

    @property
    def has_job(self) -> bool:
        return self._job is not None

    def _seed_tracked(self) -> None:
        self._tracked.clear()
        if self._job is None or self._exclude_baseline:
            return
        for pid in job_pids(self._job):
            counters = process_counters(pid)
            if counters is not None:
                self._tracked[(pid, counters[0])] = counters[1:]

    def capture_baseline(self) -> None:
        if self._job is None:
            return
        self._baseline = set(job_pids(self._job)) if self._exclude_baseline else set()
        self._total_procs = job_total_processes(self._job)
        self._seed_tracked()

    def reset_turn(self) -> None:
        self._last_poll = None
        self.last_activity = 0.0
        if self._job is None:
            return
        self._total_procs = job_total_processes(self._job)
        self._seed_tracked()

    def _sample(self) -> bool:
        if self._job is None:
            return False
        moved = False
        total = job_total_processes(self._job)
        if total is not None:
            if self._total_procs is not None and total > self._total_procs:
                moved = True
            self._total_procs = total
        live_keys: set[tuple[int, int]] = set()
        for pid in job_pids(self._job):
            if pid in self._baseline:
                continue
            counters = process_counters(pid)
            if counters is None:
                continue
            key = (pid, counters[0])
            live_keys.add(key)
            current = counters[1:]
            previous = self._tracked.get(key)
            if previous is None or current != previous:
                moved = True
            self._tracked[key] = current
        for stale in list(self._tracked):
            if stale not in live_keys:
                self._tracked.pop(stale, None)
        return moved

    def poll_moved(self, now: float | None = None) -> bool:
        """Return True when CPU, I/O, or process creation moved since the previous sample."""
        stamp = time.monotonic() if now is None else now
        if self._last_poll is not None and stamp - self._last_poll < self._poll_interval:
            return False
        self._last_poll = stamp
        if self._sample():
            self.last_activity = stamp
            return True
        return False

    def active_names(self, limit: int = 8) -> list[str]:
        if self._job is None:
            return []
        names: list[str] = []
        for pid in job_pids(self._job):
            if pid in self._baseline:
                continue
            name = process_basename(pid)
            if name and name not in names:
                names.append(name)
                if len(names) >= limit:
                    break
        return names
