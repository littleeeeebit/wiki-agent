"""The machine an agent runs on: its size once per boot, and its load now (plan 15a).

The size is the CPU with its cores and threads, the RAM, each GPU with its VRAM and each disk with its type and
bus, read from WMI and `nvidia-smi` once per boot and kept under the temporary folder. A value that cannot be read
is left out, never guessed. The load is CPU percent (two `GetSystemTimes` reads 100 ms apart), RAM
(`GlobalMemoryStatusEx`) and, per NVIDIA adapter, VRAM and the processes the GPU lists. A sample is kept for
`KEEP` seconds across the hook's processes; a part that fails or runs out of time is `None`, shown as `읽지 못함`.

On WDDM `--query-compute-apps` lists graphics users too (`explorer.exe`, `ShellHost.exe`), each with memory
`[N/A]` and some named `[Insufficient Permissions]`. Every listed pid is a holder. Only the scheduler reads
per-process dedicated usage from PDH, separately from the cached load line.
"""

from __future__ import annotations

import ctypes
import json
import math
import os
import re
import subprocess
import tempfile
import threading
import time
from pathlib import Path

KEEP = 2.0   # seconds a sample is reused by the next hook process
STALE = 10.0   # a sample older than this is never shown
SMI_SECONDS = 1.5
UNREAD = "읽지 못함"
UNOWNED = "세션 소유 확인 불가"
VRAM_FLOOR, RAM_FLOOR = 0.20, 0.15   # the free share the queue's head waits for (`gpu_queue`)
STATE = Path(tempfile.gettempdir())


def _no_window() -> dict:
    return {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}


def _boot() -> float:
    """When this boot began, to the second, as the wall clock puts it."""

    if os.name != "nt":
        return time.time() - time.monotonic()
    k = ctypes.WinDLL("kernel32")
    k.GetTickCount64.restype = ctypes.c_uint64
    return time.time() - k.GetTickCount64() / 1000


def _wmi() -> dict:
    """CPU, RAM, video controllers and physical disks from WMI through PowerShell; `{}` when it cannot be read."""

    import shutil

    shell = shutil.which("pwsh") or shutil.which("powershell")
    if not shell or os.name != "nt":
        return {}
    script = ("$c = Get-CimInstance Win32_Processor | Select-Object Name,NumberOfCores,NumberOfLogicalProcessors; "
              "$m = (Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory; "
              "$v = Get-CimInstance Win32_VideoController | Select-Object Name; "
              "$d = Get-PhysicalDisk | Select-Object FriendlyName,MediaType,BusType,Size; "
              "@{cpu=@($c); ram=$m; video=@($v); disks=@($d)} | ConvertTo-Json -Compress -Depth 4")
    try:
        done = subprocess.run([shell, "-NoProfile", "-NonInteractive", "-Command", script], capture_output=True,
                              text=True, encoding="utf-8", errors="replace", timeout=15, **_no_window())
        return json.loads(done.stdout) if done.returncode == 0 else {}
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return {}


def _gpus(timeout: float = SMI_SECONDS) -> list[dict] | None:
    """Each NVIDIA adapter's uuid, name, used and total VRAM in MiB; `None` when `nvidia-smi` is missing or fails."""

    rows = _smi(["--query-gpu=uuid,name,memory.used,memory.total", "--format=csv,noheader,nounits"], timeout)
    if rows is None:
        return None
    try:
        adapters = []
        for line in rows:
            uuid, name, used, total = line.split(",", 3)
            used, total = float(used), float(total)
            if not (0 <= used <= total and math.isfinite(total) and total > 0):
                return None
            adapters.append({"uuid": uuid.strip(), "name": name.strip(), "used": used, "total": total})
        return adapters or None
    except ValueError:
        return None


def _smi(args: list[str], timeout: float) -> list[str] | None:
    try:
        done = subprocess.run(["nvidia-smi", *args], capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=timeout, **_no_window())
    except (OSError, subprocess.TimeoutExpired):
        return None
    return [line for line in done.stdout.splitlines() if line.strip()] if done.returncode == 0 else None


def size() -> dict:
    """The machine's parts, read once per boot and kept under the temporary folder."""

    kept, boot = STATE / "wiki-agent-machine.json", _boot()
    try:
        saved = json.loads(kept.read_text(encoding="utf-8"))
        if abs(saved["boot"] - boot) < 30:
            return saved["size"]
    except (OSError, ValueError, KeyError, TypeError):
        pass
    found, wmi = {}, _wmi()
    cpu = (wmi.get("cpu") or [None])[0]
    if isinstance(cpu, dict) and cpu.get("Name"):
        found["cpu"] = {"name": " ".join(str(cpu["Name"]).split()), "cores": cpu.get("NumberOfCores"),
                        "threads": cpu.get("NumberOfLogicalProcessors")}
    if isinstance(wmi.get("ram"), (int, float)) and wmi["ram"] > 0:
        found["ram_gb"] = round(wmi["ram"] / 2 ** 30)
    gpus = _gpus(5)
    if gpus:
        found["gpus"] = [{"name": g["name"], "vram_gb": round(g["total"] / 1024)} for g in gpus]
    elif wmi.get("video"):
        found["gpus"] = [{"name": v["Name"]} for v in wmi["video"] if isinstance(v, dict) and v.get("Name")]
    found["disks"] = [{"name": d.get("FriendlyName"), "type": d.get("MediaType"), "bus": d.get("BusType"),
                       "gb": round(d["Size"] / 1e9) if isinstance(d.get("Size"), (int, float)) else None}
                      for d in wmi.get("disks") or [] if isinstance(d, dict) and d.get("FriendlyName")]
    if wmi:   # a failed read is tried again by the next session, never kept for the boot
        try:
            part = kept.with_suffix(f".{os.getpid()}.{threading.get_ident()}.part")
            part.write_text(json.dumps({"boot": boot, "size": found}), encoding="utf-8")
            os.replace(part, kept)
        except OSError:
            pass
    return found


def cpu_slots() -> int:
    """Physical cores from the boot inventory. Never infer spare slots from instantaneous utilization."""

    if os.environ.get("WIKI_AGENT_LOAD_FILE"):
        return os.cpu_count() or 1
    cores = size().get("cpu", {}).get("cores")
    return cores if type(cores) is int and cores > 0 else 1


def adaptive_workers(found: dict | None = None, *, gpu_busy: bool = False) -> int:
    """Choose a safe parallel worker count from physical cores, live CPU/RAM headroom, and GPU contention."""

    current = sample() if found is None else found
    cores = cpu_slots()
    cpu_pct = current.get("cpu")
    if isinstance(cpu_pct, (int, float)) and cpu_pct >= 80:
        cpu_cap = 1
    elif isinstance(cpu_pct, (int, float)) and cpu_pct >= 55:
        cpu_cap = max(1, cores // 2)
    else:
        cpu_cap = max(1, min(cores - 1, 4)) if cores > 1 else 1
    ram = current.get("ram")
    if ram and len(ram) == 2 and ram[1] > 0:
        free = max(0.0, ram[1] - ram[0])
        ram_cap = max(1, int(max(0.0, free - ram[1] * RAM_FLOOR) // 2.0))
    else:
        ram_cap = 4
    workers = max(1, min(cpu_cap, ram_cap, 4))
    if gpu_busy:
        workers = max(1, min(workers, max(1, cores // 2), 2))
    return workers


def size_line(found: dict | None = None) -> str:
    """One line for a session's opening context; parts that could not be read are left out."""

    found = size() if found is None else found
    bits = []
    if cpu := found.get("cpu"):
        counts = ", ".join(f"{cpu[k]} {k}" for k in ("cores", "threads") if cpu.get(k))
        bits.append(f"CPU {cpu['name']}" + (f" ({counts})" if counts else ""))
    if found.get("ram_gb"):
        bits.append(f"RAM {found['ram_gb']} GB")
    for gpu in found.get("gpus") or []:
        bits.append(f"GPU {gpu['name']}" + (f" {gpu['vram_gb']} GB VRAM" if gpu.get("vram_gb") else ""))
    disks = []
    for disk in found.get("disks") or []:
        parts = [str(x) for x in (disk.get("type"), disk.get("bus")) if x]
        parts += [f"{disk['gb']} GB"] if disk.get("gb") else []
        disks.append(disk["name"] + (f" ({', '.join(parts)})" if parts else ""))
    if disks:
        bits.append("disks " + "; ".join(disks))
    return ("This machine: " + " · ".join(bits) + ". Every session on it shares these; plan tests and GPU work "
            "for the load each call shows.") if bits else ""


# -- The load now ------------------------------------------------------------------------------------------------

def _cpu() -> float | None:
    if os.name != "nt":
        return None
    from ctypes import wintypes as w

    k = ctypes.WinDLL("kernel32", use_last_error=True)

    def read():
        idle, kernel, user = w.FILETIME(), w.FILETIME(), w.FILETIME()
        if not k.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
            return None
        return [t.dwHighDateTime << 32 | t.dwLowDateTime for t in (idle, kernel, user)]

    first = read()
    time.sleep(0.1)
    second = read()
    if not first or not second:
        return None
    idle, busy = second[0] - first[0], (second[1] - first[1]) + (second[2] - first[2])   # kernel includes idle
    return round(100 * (1 - idle / busy), 1) if busy > 0 else None


def _ram() -> tuple[float, float] | None:
    """(used, total) in GiB."""

    if os.name != "nt":
        return None

    class Status(ctypes.Structure):   # MEMORYSTATUSEX
        _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong), ("total", ctypes.c_ulonglong),
                    ("free", ctypes.c_ulonglong), ("page_total", ctypes.c_ulonglong),
                    ("page_free", ctypes.c_ulonglong), ("virtual_total", ctypes.c_ulonglong),
                    ("virtual_free", ctypes.c_ulonglong), ("extended", ctypes.c_ulonglong)]

    status = Status(length=ctypes.sizeof(Status))
    if not ctypes.WinDLL("kernel32").GlobalMemoryStatusEx(ctypes.byref(status)) or not status.total:
        return None
    return (status.total - status.free) / 2 ** 30, status.total / 2 ** 30


class _CounterItem(ctypes.Structure):
    # PDH_FMT_COUNTERVALUE_ITEM_W with the PDH_FMT_LARGE union selected.
    _fields_ = [("name", ctypes.c_wchar_p), ("status", ctypes.c_uint32), ("value", ctypes.c_int64)]


def _dedicated(items) -> dict[int, int] | None:
    """Bytes by PID. A second adapter cannot be matched to an SMI UUID by instance order."""

    usage, adapters = {}, set()
    for item in items:
        match = re.fullmatch(r"pid_(\d+)_(luid_\w+_phys_\d+)", item.name or "", re.I)
        if not match:
            continue
        if item.status not in (0, 1) or item.value < 0:
            return None
        if not item.value:
            continue
        adapters.add(match[2].lower())
        pid = int(match[1])
        if pid in usage:
            return None
        usage[pid] = item.value
    return usage if len(adapters) <= 1 else None


PDH_MORE_DATA = 0x800007D2


def _dedicated_array(read, counter) -> dict[int, int] | None:
    for _ in range(3):
        # PDH does not guarantee the size returned for a nonempty undersized buffer. Ask from zero again.
        size, count = ctypes.c_uint32(), ctypes.c_uint32()
        args = (counter, 0x400, ctypes.byref(size), ctypes.byref(count))
        if read(*args, None) & 0xffffffff != PDH_MORE_DATA or not size.value:
            return None
        buffer = ctypes.create_string_buffer(size.value)
        status = read(*args, buffer) & 0xffffffff
        if status == PDH_MORE_DATA:
            continue
        if status or count.value * ctypes.sizeof(_CounterItem) > len(buffer):
            return None
        return _dedicated((_CounterItem * count.value).from_buffer(buffer))
    return None


def dedicated_usage() -> dict[int, int] | None:
    """One uncached WDDM sample. Never put process usage in hook output."""

    if os.name != "nt":
        return None
    try:
        pdh = ctypes.WinDLL("pdh")
        path = r"\GPU Process Memory(pid_*)\Dedicated Usage"
        for _ in range(2):
            query, counter = ctypes.c_void_p(), ctypes.c_void_p()
            if pdh.PdhOpenQueryW(None, 0, ctypes.byref(query)):
                continue
            try:
                if pdh.PdhAddEnglishCounterW(query, path, 0, ctypes.byref(counter)) or pdh.PdhCollectQueryData(query):
                    continue
                return _dedicated_array(pdh.PdhGetFormattedCounterArrayW, counter)
            except OSError:
                continue
            finally:
                pdh.PdhCloseQuery(query)
    except (AttributeError, OSError):
        return None
    return None


def resident_ram(pid: int) -> int:
    """Working set in bytes. An unreadable process receives no credit."""

    class Counters(ctypes.Structure):   # PROCESS_MEMORY_COUNTERS
        _fields_ = [("size", ctypes.c_uint32), ("faults", ctypes.c_uint32), ("peak", ctypes.c_size_t),
                    ("working", ctypes.c_size_t), ("rest", ctypes.c_size_t * 6)]

    kernel = ctypes.WinDLL("kernel32")
    kernel.OpenProcess.restype = ctypes.c_void_p
    handle = ctypes.c_void_p(kernel.OpenProcess(0x1000, False, pid))
    if not handle:
        return 0
    try:
        counters = Counters()
        if kernel.K32GetProcessMemoryInfo(handle, ctypes.byref(counters), ctypes.sizeof(counters)):
            return counters.working
        return 0
    except (OSError, AttributeError):
        return 0
    finally:
        kernel.CloseHandle(handle)


def _holders(timeout: float = SMI_SECONDS) -> list[dict] | None:
    """Every process an NVIDIA adapter lists: its adapter, pid and name ("" when Windows withholds it)."""

    rows = _smi(["--query-compute-apps=gpu_uuid,pid,process_name", "--format=csv,noheader"], timeout)
    if rows is None:
        return None
    found = []
    for row in rows:
        parts = row.split(",", 2)
        if len(parts) < 2 or not parts[1].strip().isdigit():
            continue
        name = parts[2].strip() if len(parts) > 2 else ""
        found.append({"gpu": parts[0].strip(), "pid": int(parts[1]),
                      "name": "" if name.startswith("[") else Path(name).name})
    return found


def measured() -> dict:
    """A new sample: the parts are read side by side so the whole takes about the CPU's 100 ms."""

    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(4) as pool:
        parts = {name: pool.submit(read) for name, read in
                 (("cpu", _cpu), ("ram", _ram), ("gpus", _gpus), ("holders", _holders))}
        found = {}
        for name, future in parts.items():
            try:
                found[name] = future.result()
            except Exception:  # noqa: BLE001 -- a part that fails is unread, never a guess
                found[name] = None
    if found["gpus"] is None:   # the list means nothing without the adapters it belongs to
        found["holders"] = None
    return {"at": time.time(), **found}


def sample(fresh: bool = False) -> dict:
    """The load now: a sample another hook took in the last `KEEP` seconds, else a new one."""

    if given := os.environ.get("WIKI_AGENT_LOAD_FILE"):   # a test's machine: its load read from a file
        return {**json.loads(Path(given).read_text(encoding="utf-8")), "at": time.time()}
    kept = STATE / "wiki-agent-load.json"
    if not fresh:
        try:
            saved = json.loads(kept.read_text(encoding="utf-8"))
            if 0 <= time.time() - saved["at"] < KEEP:
                return saved
        except (OSError, ValueError, KeyError, TypeError):
            pass
    found = measured()
    try:
        part = kept.with_suffix(f".{os.getpid()}.{threading.get_ident()}.part")
        part.write_text(json.dumps(found), encoding="utf-8")
        os.replace(part, kept)
    except OSError:
        pass
    return found


def pools(found: dict, ram_gb=0, vram_gb=0, default_floor=True, ram_peak_gb=0, vram_peak_gb=0, check_vram=True,
          cpu_probe=False):
    """(name, free, capacity, minimum, peak, safety) in GiB. Every adapter must fit."""

    ram = found.get("ram")
    total = ram[1] if ram else 0
    yield "RAM", total - ram[0] if ram else None, total, ram_gb or 0, ram_peak_gb, total * RAM_FLOOR if default_floor else 0
    if not check_vram:
        return
    if not found.get("gpus"):
        yield "VRAM", None, 0, vram_gb or 0, vram_peak_gb, 0
    for i, gpu in enumerate(found.get("gpus") or []):
        total = gpu["total"] / 1024
        safety = total * VRAM_FLOOR if default_floor else 0
        # Only a graphics budget smaller than this adapter's compute floor may replace it.
        if cpu_probe and vram_peak_gb < safety:
            safety = 0
        yield f"GPU {i} VRAM", total - gpu["used"] / 1024, total, vram_gb or 0, vram_peak_gb, safety


def shortages(found, reserved=(0, 0), **limits):
    """Keep the default floor on readable pools. Explicit demand and outstanding peaks require readings."""

    short = {}
    for name, free, total, minimum, peak, safety in pools(found, **limits):
        pool = "RAM" if name == "RAM" else "VRAM"
        remaining = reserved[0] if pool == "RAM" else reserved[1]
        need = max(minimum, safety + peak)
        if free is None:
            if need or remaining:
                short[pool] = f"{name} unavailable (needs {need + remaining:g} GB)"
        elif free - remaining < need:
            target = f"{need:g} GB" if minimum or peak else f"{safety / total:.0%}"
            short[pool] = f"{name} free {free - remaining:.1f}/{total:.1f} GB (needs {target})"
    return short


def floor(found: dict, *, ram_gb: float | None = None, vram_gb: float | None = None,
          default_floor: bool = True) -> str:
    short = shortages(found, ram_gb=ram_gb, vram_gb=vram_gb, default_floor=default_floor)
    if short:
        names = ", ".join(f"{h['name'] or '?'} {h['pid']}" for h in found.get("holders") or [])
        return "; ".join(short.values()) + (f" — on the GPU: {names}" if names else "")
    return ""


def load_line(found: dict, own: list[dict] | None, *, list_all: bool = True) -> str:
    """The load for one call's context. `own`: the listed processes that are this session's, `None` when that
    could not be told."""

    if time.time() - found.get("at", 0) > STALE:
        return ""
    bits = [f"CPU {found['cpu']:.0f}%" if found.get("cpu") is not None else f"CPU {UNREAD}"]
    ram = found.get("ram")
    bits.append(f"RAM {ram[0]:.1f}/{ram[1]:.1f} GB used" if ram else f"RAM {UNREAD} (no RAM floor)")
    gpus = found.get("gpus")
    if gpus is None:
        bits.append(f"GPU {UNREAD} (nvidia-smi gave nothing: no VRAM floor, no own-holder check)")
    for i, gpu in enumerate(gpus or []):
        bits.append(f"GPU {i} VRAM {gpu['used'] / 1024:.1f}/{gpu['total'] / 1024:.1f} GB used")
    holders = found.get("holders")
    if gpus is not None and holders is None:   # VRAM read, the process list not: never shown as an empty list
        bits.append(f"GPU processes {UNREAD} (no own-holder check)")
    if holders:
        count = f"on the GPU ({len(holders)}, graphics users included)"
        if list_all:
            count += ": " + ", ".join(f"{h['name'] or '?'} {h['pid']}" for h in holders)
        bits.append(count)
    if gpus is not None and holders is not None:
        if own is None:
            bits.append(UNOWNED)
        elif own:
            bits.append("this session's own on the GPU: " + ", ".join(f"{h['name'] or '?'} {h['pid']}" for h in own))
    return "Load now: " + " · ".join(bits)


def commit_memory() -> tuple[float, float] | None:
    """(committed, limit) in GiB from `GlobalMemoryStatusEx`; None off Windows or when unreadable."""

    if os.name != "nt":
        return None

    class Status(ctypes.Structure):   # MEMORYSTATUSEX
        _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong), ("total", ctypes.c_ulonglong),
                    ("free", ctypes.c_ulonglong), ("page_total", ctypes.c_ulonglong),
                    ("page_free", ctypes.c_ulonglong), ("virtual_total", ctypes.c_ulonglong),
                    ("virtual_free", ctypes.c_ulonglong), ("extended", ctypes.c_ulonglong)]

    status = Status(length=ctypes.sizeof(Status))
    if not ctypes.WinDLL("kernel32").GlobalMemoryStatusEx(ctypes.byref(status)) or not status.page_total:
        return None
    return (status.page_total - status.page_free) / 2 ** 30, status.page_total / 2 ** 30


def page_reads_per_sec() -> float | None:
    """Instantaneous Windows `\\Memory\\Page Reads/sec` from two PDH samples 100 ms apart."""

    if os.name != "nt":
        return None

    class Value(ctypes.Structure):   # PDH_FMT_COUNTERVALUE (double)
        _fields_ = [("status", ctypes.c_uint32), ("pad", ctypes.c_uint32), ("value", ctypes.c_double)]

    query, counter = ctypes.c_void_p(), ctypes.c_void_p()
    try:
        pdh = ctypes.WinDLL("pdh")
        if pdh.PdhOpenQueryW(None, 0, ctypes.byref(query)):
            return None
        try:
            if pdh.PdhAddEnglishCounterW(query, r"\Memory\Page Reads/sec", 0, ctypes.byref(counter)):
                return None
            if pdh.PdhCollectQueryData(query):
                return None
            time.sleep(0.1)
            if pdh.PdhCollectQueryData(query):
                return None
            fmt = Value()
            if pdh.PdhGetFormattedCounterValue(counter, 0x200, None, ctypes.byref(fmt)) or fmt.status not in (0, 1):
                return None
            return round(max(0.0, float(fmt.value)), 2)
        finally:
            pdh.PdhCloseQuery(query)
    except (AttributeError, OSError):
        return None


def _paging_ratios(ram, commit) -> tuple[float | None, float | None, float | None, float | None]:
    commit_used = commit[0] if commit and len(commit) == 2 else None
    commit_limit = commit[1] if commit and len(commit) == 2 and commit[1] > 0 else None
    commit_pct = round(100.0 * commit_used / commit_limit, 1) if (commit_used is not None and commit_limit) else None
    ram_free_pct = round(100.0 * (ram[1] - ram[0]) / ram[1], 1) if (ram and len(ram) == 2 and ram[1] > 0) else None
    return commit_used, commit_limit, commit_pct, ram_free_pct


class PagingMonitor:
    """Detect sustained RAM paging pressure without blocking tasks or forcing a reboot."""

    COMMIT_RATIO = 0.85
    LOW_RAM_RATIO = 0.10
    PAGE_READS_THRESHOLD = 50.0
    SUSTAINED_SECONDS = 60.0

    def __init__(self) -> None:
        self._since: float | None = None

    def observe(self, *, ram=None, commit=None, page_reads=None, now: float | None = None) -> dict:
        stamp = time.monotonic() if now is None else now
        commit_used, commit_limit, commit_pct, ram_free_pct = _paging_ratios(ram, commit)
        memory_tight = (commit_pct is not None and commit_pct >= self.COMMIT_RATIO * 100.0) or (
            ram_free_pct is not None and ram_free_pct < self.LOW_RAM_RATIO * 100.0)
        thrashing = page_reads is not None and page_reads >= self.PAGE_READS_THRESHOLD
        if memory_tight and thrashing:
            self._since = stamp if self._since is None else self._since
            sustained = max(0.0, stamp - self._since)
        else:
            self._since = None
            sustained = 0.0
        recommended = sustained >= self.SUSTAINED_SECONDS
        reason = ("컴퓨터 메모리가 디스크로 계속 넘치고 있습니다. 지금 작업이 끝나면 PC를 한 번 재시작하는 것을 권장합니다."
                  if recommended else "")
        return {
            "recommended": recommended,
            "commit_used_gb": None if commit_used is None else round(commit_used, 2),
            "commit_limit_gb": None if commit_limit is None else round(commit_limit, 2),
            "commit_pct": commit_pct,
            "page_reads_per_sec": page_reads,
            "sustained_seconds": round(sustained, 1),
            "reason": reason,
        }


PAGING = PagingMonitor()
