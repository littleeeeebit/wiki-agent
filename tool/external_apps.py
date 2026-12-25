"""External desktop app grouping, friendly Korean naming, graceful shutdown, and OOM incident registry."""

from __future__ import annotations

import ctypes
from ctypes import wintypes as w
import json
import os
from pathlib import Path
import re
import threading
import time
import uuid

try:
    import psutil
except ImportError:
    psutil = None

from common.paths import RAW
import gpu_queue
import machine

PROTECTED_EXES = frozenset({
    "system", "system idle process", "registry", "memory compression", "smss.exe", "csrss.exe",
    "wininit.exe", "services.exe", "lsass.exe", "winlogon.exe", "dwm.exe", "explorer.exe",
    "svchost.exe", "fontdrvhost.exe", "sihost.exe", "ctfmon.exe", "runtimebroker.exe",
    "searchhost.exe", "searchindexer.exe", "shellexperiencehost.exe", "startmenuexperiencehost.exe",
    "taskhostw.exe", "securityhealthservice.exe", "msmpeng.exe", "audiodg.exe", "conhost.exe",
    "dllhost.exe", "spoolsv.exe", "wmiprvse.exe", "lsaiso.exe", "dashost.exe", "textinputhost.exe",
    "applicationframehost.exe", "wiki-agent.exe",
})

KNOWN_NAMES = {
    "chrome.exe": "크롬 브라우저",
    "msedge.exe": "엣지 브라우저",
    "firefox.exe": "파이어폭스 브라우저",
    "brave.exe": "브레이브 브라우저",
    "whale.exe": "네이버 웨일 브라우저",
    "code.exe": "VS Code 편집기",
    "pycharm64.exe": "PyCharm 편집기",
    "cursor.exe": "Cursor 편집기",
    "discord.exe": "디스코드",
    "kakaotalk.exe": "카카오톡",
    "slack.exe": "슬랙",
    "notion.exe": "노션",
    "obsidian.exe": "옵시디언",
    "spotify.exe": "스포티파이",
    "obs64.exe": "OBS 방송/녹화",
    "blender.exe": "블렌더 3D",
    "photoshop.exe": "포토샵",
    "steam.exe": "스팀",
    "steamwebhelper.exe": "스팀",
    "javaw.exe": "자바 프로그램",
    "python.exe": "파이썬 프로그램",
    "node.exe": "Node.js 프로그램",
    "windowsterminal.exe": "Windows 터미널",
    "ollama.exe": "Ollama 로컬 AI",
    "lm studio.exe": "LM Studio 로컬 AI",
}

NAME_CACHE_PATH = RAW / "app-name-cache.json"
_CUDA_OOM_RE = re.compile(
    r"(CUDA out of memory|OutOfMemoryError.*(?:CUDA|GPU|VRAM)|cudaErrorMemoryAllocation"
    r"|CUBLAS_STATUS_ALLOC_FAILED|VRAM.*short|GPU memory.*exhausted)",
    re.I,
)
_RAM_OOM_RE = re.compile(
    r"(MemoryError|std::bad_alloc|cannot allocate memory|ArrayMemoryError|out of memory)",
    re.I,
)
_ALLOC_RE = re.compile(r"Tried to allocate\s+(\d+(?:\.\d+)?)\s*(GiB|GB|MiB|MB)", re.I)

_INCIDENTS_LOCK = threading.Lock()
INCIDENTS: dict[str, dict] = {}


def _load_name_cache() -> dict[str, str]:
    try:
        data = json.loads(NAME_CACHE_PATH.read_text(encoding="utf-8"))
        return {str(k).lower(): str(v) for k, v in data.items() if isinstance(v, str)} if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_name_cache(cache: dict[str, str]) -> None:
    try:
        NAME_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        part = NAME_CACHE_PATH.with_suffix(".part")
        part.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(part, NAME_CACHE_PATH)
    except OSError:
        pass


def _pe_description(exe_path: str) -> str:
    """Read Windows PE FileDescription/ProductName; empty string on failure or non-Windows."""

    if os.name != "nt" or not exe_path or not os.path.isfile(exe_path):
        return ""
    try:
        ver = ctypes.WinDLL("version", use_last_error=True)
        size = ver.GetFileVersionInfoSizeW(exe_path, None)
        if not size:
            return ""
        buf = ctypes.create_string_buffer(size)
        if not ver.GetFileVersionInfoW(exe_path, 0, size, buf):
            return ""
        ptr, length = ctypes.c_void_p(), w.UINT()
        if not ver.VerQueryValueW(buf, r"\VarFileInfo\Translation", ctypes.byref(ptr), ctypes.byref(length)) or length.value < 4:
            return ""
        lang, codepage = ctypes.cast(ptr, ctypes.POINTER(ctypes.c_uint16 * 2)).contents
        for field in ("FileDescription", "ProductName"):
            sub = f"\\StringFileInfo\\{lang:04x}{codepage:04x}\\{field}"
            if ver.VerQueryValueW(buf, sub, ctypes.byref(ptr), ctypes.byref(length)) and length.value > 1:
                text = ctypes.wstring_at(ptr.value).strip()
                if text:
                    return text
    except (AttributeError, OSError, ValueError):
        return ""
    return ""


def _window_titles() -> dict[int, list[str]]:
    """Collect visible top-level window titles keyed by PID on Windows."""

    if os.name != "nt":
        return {}
    found: dict[int, list[str]] = {}
    user = ctypes.WinDLL("user32", use_last_error=True)
    proc_type = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)

    def visit(hwnd, _lparam):
        if not user.IsWindowVisible(hwnd):
            return True
        length = user.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()
        if not title:
            return True
        pid = w.DWORD()
        user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value:
            items = found.setdefault(int(pid.value), [])
            if title not in items:
                items.append(title)
        return True

    try:
        user.EnumWindows(proc_type(visit), 0)
    except (AttributeError, OSError):
        return {}
    return found


def friendly_name(exe_name: str, exe_path: str = "", titles: list[str] | tuple[str, ...] = (),
                  *, ai_lookup=None) -> str:
    """Resolve an executable into an easy Korean name using dictionary, PE metadata, titles, and cache."""

    key = (exe_name or "").strip().lower()
    if key in KNOWN_NAMES:
        return KNOWN_NAMES[key]
    desc = _pe_description(exe_path)
    if desc:
        return desc
    for title in titles:
        if title and title.strip():
            return title.strip()[:48]
    cache = _load_name_cache()
    if key in cache:
        return cache[key]
    if callable(ai_lookup) and key:
        try:
            label = str(ai_lookup(exe_name, exe_path) or "").strip()
        except Exception:  # noqa: BLE001 -- advisory naming never fails
            label = ""
        if label:
            cache[key] = label
            _save_name_cache(cache)
            return label
    return Path(exe_name or "프로그램").stem or "프로그램"


def _own_protected_pids() -> set[int]:
    """PIDs of this app, its ancestors/descendants, and any active GPU queue holder."""

    protected: set[int] = {os.getpid()}
    if psutil is not None:
        try:
            me = psutil.Process(os.getpid())
            for ancestor in me.parents():
                protected.add(ancestor.pid)
            for child in me.children(recursive=True):
                protected.add(child.pid)
        except (psutil.Error, OSError):
            pass
    grants = gpu_queue.home() / "grants"
    if grants.is_dir():
        for path in grants.glob("*.json"):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            for item in [data.get("holder"), data.get("root"), *(data.get("processes") or [])]:
                if isinstance(item, dict) and type(item.get("pid")) is int:
                    protected.add(item["pid"])
    return protected


def _webview_owner(proc: dict, by_pid: dict[int, dict]) -> dict | None:
    cur = proc
    for _ in range(4):
        parent = by_pid.get(cur.get("ppid"))
        if not parent or parent["pid"] == cur["pid"]:
            return None
        if (parent.get("name") or "").lower() != "msedgewebview2.exe":
            return parent
        cur = parent
    return None


def _group_identity(proc: dict, by_pid: dict[int, dict], titles: dict[int, list[str]],
                    protected_pids: set[int]) -> tuple[str, str, str, bool]:
    pid = int(proc["pid"])
    exe_name = str(proc.get("name") or "")
    exe_low = exe_name.lower()
    exe_path = str(proc.get("exe") or "")
    is_protected = pid in protected_pids or exe_low in PROTECTED_EXES
    if exe_low == "msedgewebview2.exe":
        owner = _webview_owner(proc, by_pid)
        if owner is not None:
            owner_exe = str(owner.get("name") or "app.exe")
            owner_low = owner_exe.lower()
            owner_prot = int(owner["pid"]) in protected_pids or owner_low in PROTECTED_EXES
            owner_label = friendly_name(owner_exe, str(owner.get("exe") or ""), titles.get(int(owner["pid"]), ()))
            return (f"webview:{owner_low}", f"{owner_label} (내장 웹 화면)", exe_name, is_protected or owner_prot)
        return ("webview:unknown", "내장 웹 화면 (msedgewebview2)", exe_name, is_protected)
    label = friendly_name(exe_name, exe_path, titles.get(pid, ()))
    return (exe_low or f"pid:{pid}", label, exe_name, is_protected)


def group_apps(processes: list[dict], vram_by_pid: dict[int, int] | None = None,
               titles: dict[int, list[str]] | None = None,
               protected_pids: set[int] | None = None) -> list[dict]:
    """Group multi-process apps, splitting `msedgewebview2.exe` by owning parent app."""

    vram_map = vram_by_pid or {}
    title_map = titles or {}
    prot_set = protected_pids or set()
    by_pid = {int(p["pid"]): p for p in processes if isinstance(p, dict) and type(p.get("pid")) is int}
    buckets: dict[str, dict] = {}
    for proc in by_pid.values():
        key, label, exe_name, is_prot = _group_identity(proc, by_pid, title_map, prot_set)
        pid = int(proc["pid"])
        ram = float(proc.get("ram_bytes") or 0) / 2 ** 30
        vram = float(vram_map.get(pid, 0) or 0) / 2 ** 30
        bucket = buckets.setdefault(key, {
            "app_key": key,
            "display_name": label,
            "exe_name": exe_name,
            "ram_gb": 0.0,
            "vram_gb": 0.0,
            "process_count": 0,
            "pids": [],
            "titles": [],
            "protected": False,
        })
        bucket["ram_gb"] += ram
        bucket["vram_gb"] += vram
        bucket["process_count"] += 1
        bucket["pids"].append(pid)
        bucket["protected"] = bucket["protected"] or is_prot
        for title in title_map.get(pid, ()):
            if title not in bucket["titles"] and len(bucket["titles"]) < 2:
                bucket["titles"].append(title)
    rows = []
    for bucket in buckets.values():
        bucket["ram_gb"] = round(bucket["ram_gb"], 2)
        bucket["vram_gb"] = round(bucket["vram_gb"], 2)
        if bucket["ram_gb"] < 0.05 and bucket["vram_gb"] < 0.02 and not bucket["protected"]:
            continue
        rows.append(bucket)
    rows.sort(key=lambda r: (r["protected"], -(r["vram_gb"] * 4.0 + r["ram_gb"])))
    return rows


def snapshot_apps() -> list[dict]:
    """Read live processes, dedicated VRAM usage, and window titles into grouped app entries."""

    if psutil is None:
        return []
    procs = []
    for proc in psutil.process_iter(["pid", "ppid", "name", "exe", "memory_info"]):
        try:
            info = proc.info
            mem = info.get("memory_info")
            procs.append({
                "pid": info["pid"],
                "ppid": info.get("ppid"),
                "name": info.get("name") or "",
                "exe": info.get("exe") or "",
                "ram_bytes": getattr(mem, "rss", 0) if mem else 0,
            })
        except (psutil.Error, OSError):
            continue
    return group_apps(procs, machine.dedicated_usage() or {}, _window_titles(), _own_protected_pids())


def _post_wm_close(pids: set[int]) -> int:
    if os.name != "nt" or not pids:
        return 0
    sent = 0
    user = ctypes.WinDLL("user32", use_last_error=True)
    proc_type = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)

    def visit(hwnd, _lparam):
        pid = w.DWORD()
        user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if int(pid.value) in pids:
            user.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE
            nonlocal sent
            sent += 1
        return True

    try:
        user.EnumWindows(proc_type(visit), 0)
    except (AttributeError, OSError):
        return sent
    return sent


def _wait_exited(pids: set[int], seconds: float) -> set[int]:
    if psutil is None:
        return set(pids)
    deadline = time.monotonic() + max(0.0, seconds)
    remaining = set(pids)
    while remaining and time.monotonic() < deadline:
        remaining = {pid for pid in remaining if psutil.pid_exists(pid)}
        if remaining:
            time.sleep(0.25)
    return {pid for pid in remaining if psutil.pid_exists(pid)}


def _force_kill(pids: set[int]) -> None:
    if psutil is None:
        return
    for pid in pids:
        try:
            psutil.Process(pid).terminate()
        except (psutil.Error, OSError):
            continue
    still = _wait_exited(pids, 1.5)
    for pid in still:
        try:
            psutil.Process(pid).kill()
        except (psutil.Error, OSError):
            continue


def close_app_groups(app_keys: list[str], *, force: bool = False, wait_seconds: float = 5.0) -> dict:
    """Close selected unprotected external app groups gracefully (`WM_CLOSE`), or force-terminate when confirmed."""

    wanted = set(app_keys or ())
    groups = [g for g in snapshot_apps() if g["app_key"] in wanted and not g["protected"]]
    protected_pids = _own_protected_pids()
    target_pids = {pid for g in groups for pid in g["pids"] if pid not in protected_pids}
    before_ram = round(sum(g["ram_gb"] for g in groups), 2)
    before_vram = round(sum(g["vram_gb"] for g in groups), 2)
    if not target_pids:
        return {
            "closed_pids": [],
            "still_running": [],
            "needs_force_confirm": False,
            "reclaimed_ram_gb": 0.0,
            "reclaimed_vram_gb": 0.0,
        }
    if not force:
        _post_wm_close(target_pids)
        remaining = _wait_exited(target_pids, wait_seconds)
    else:
        _force_kill(target_pids)
        remaining = _wait_exited(target_pids, 1.5)
    still = []
    for g in groups:
        left = [pid for pid in g["pids"] if pid in remaining]
        if left:
            still.append({"app_key": g["app_key"], "display_name": g["display_name"],
                          "exe_name": g["exe_name"], "pids": left})
    closed_ratio = (len(target_pids) - len(remaining)) / len(target_pids)
    return {
        "closed_pids": sorted(target_pids - remaining),
        "still_running": still,
        "needs_force_confirm": bool(still and not force),
        "reclaimed_ram_gb": round(before_ram * closed_ratio, 2),
        "reclaimed_vram_gb": round(before_vram * closed_ratio, 2),
    }


def detect_oom(text: str) -> dict | None:
    """Detect CUDA/VRAM or system RAM exhaustion from a gate/worker tail."""

    if not text:
        return None
    if _CUDA_OOM_RE.search(text):
        kind = "vram"
    elif _RAM_OOM_RE.search(text):
        kind = "ram"
    else:
        return None
    req_gb = 0.0
    if match := _ALLOC_RE.search(text):
        amount = float(match.group(1))
        req_gb = amount / 1024.0 if match.group(2).lower() in ("mib", "mb") else amount
    return {"resource_kind": kind, "requested_gb": round(req_gb, 2)}


def _capacity_and_free(found: dict, kind: str) -> tuple[float, float]:
    if kind == "vram":
        gpus = found.get("gpus") or []
        if gpus:
            cap = gpus[0]["total"] / 1024.0
            free = (gpus[0]["total"] - gpus[0]["used"]) / 1024.0
            return round(cap, 2), round(max(0.0, free), 2)
        return 0.0, 0.0
    ram = found.get("ram")
    if ram and len(ram) == 2:
        return round(ram[1], 2), round(max(0.0, ram[1] - ram[0]), 2)
    return 0.0, 0.0


def record_oom_incident(*, repo: str, sid: str = "", kind: str = "gate", workload: str = "",
                        tail: str = "", required_gb: float = 0.0, resource_kind: str = "") -> dict | None:
    """Create a live resource-shortfall incident for the relief or hardware-limit optimization UI."""

    detected = None if resource_kind else detect_oom(tail)
    if not resource_kind and not detected:
        return None
    res_kind = resource_kind or detected["resource_kind"]
    needed = required_gb or (detected["requested_gb"] if detected else 0.0)
    found = machine.sample()
    cap, free = _capacity_and_free(found, res_kind)
    apps = snapshot_apps()
    field = "vram_gb" if res_kind == "vram" else "ram_gb"
    reclaimable = round(sum(a[field] for a in apps if not a["protected"]), 2)
    if needed <= 0:
        shortfall = round(max(1.0, (cap * 0.25 if cap else 2.0) - free), 2)
        needed = round(free + shortfall, 2)
    else:
        shortfall = round(max(0.5, needed - free), 2) if free < needed else round(max(0.5, needed * 0.5), 2)
    exceeds = bool((cap > 0 and needed > cap * 0.92) or reclaimable < shortfall * 0.5)
    incident = {
        "id": uuid.uuid4().hex[:12],
        "status": "open",
        "repo": repo,
        "sid": sid,
        "kind": kind,
        "workload": workload or f"{repo} {kind}",
        "resource_kind": res_kind,
        "required_gb": round(needed, 2),
        "free_gb": free,
        "capacity_gb": cap,
        "shortfall_gb": shortfall,
        "external_reclaimable_gb": reclaimable,
        "exceeds_hardware": exceeds,
        "apps": apps,
        "created_at": time.time(),
    }
    with _INCIDENTS_LOCK:
        INCIDENTS[incident["id"]] = incident
    return incident


def active_incidents(*, refresh_apps: bool = True) -> list[dict]:
    with _INCIDENTS_LOCK:
        open_items = [{k: v for k, v in item.items() if k != "resume_hook"}
                      for item in INCIDENTS.values() if item.get("status") == "open"]
    if open_items and refresh_apps:
        apps = snapshot_apps()
        for item in open_items:
            item["apps"] = apps
    return open_items
