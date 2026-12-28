"""Host workload profiles for the GPU queue (plan 15, PR 2): what a launched workload actually used.

A declaration in `.wiki/measure.json` is a request the host audits. An unprofiled workload runs serialized while
the host samples its owned process tree: peak resident RAM, PDH dedicated GPU memory (`machine.dedicated_usage`),
and the compute runtimes the tree loaded — CUDA (`nvcuda.dll`), the CUDA runtime and BLAS (`cudart*`, `cublas*`),
cuDNN/cuFFT/cuRAND/cuSPARSE/cuSOLVER/NVRTC, `onnxruntime_providers_cuda*`, DirectML and OpenCL compute providers,
and a child Python whose environment holds a CUDA build. Only a bounded run (ended inside its own bounds, fully
observed, no stop) with zero local compute activity is promoted to a verified `compute: none` profile, keyed by
`(repo, phase, fingerprint)` and kept under `raw/`, never `artifacts/`.

The fingerprint covers what decides a workload's resource use: its launch config (command, arguments, working
directory, environment names), the program and dependency state it runs, and the build it came from. A rebuilt
product can share compute with a verified zero-VRAM runtime or reuse a graphics budget for an exclusive probe.
If the tree exceeds its recorded peak budget or loads a compute runtime, the host records the mismatch and
downgrades the profile to `unknown` (exclusive). Profiles never carry environment values, arguments or secrets —
only the digest, the measured numbers and the mismatch reason.
"""

from __future__ import annotations

import ctypes
import hashlib
import json
import math
import os
import re
import secrets
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from ctypes import wintypes as w
from pathlib import Path

import gpu_job
import gpu_queue
import machine
import native_process
from common import swap, within
from common.file_lock import shared_reader
from common.paths import RAW

ROOT = RAW / "profiles"          # never `artifacts/`: a profile is a host observation, not a run's output
INTERVAL = 0.2                   # seconds between samples of the owned process tree
MARGIN = 1.25                    # multiplier applied to a measured peak before it becomes a budget
SLACK_GB = 0.25                  # added to a non-zero measured peak, so a small one never budgets zero
MISMATCHES = "mismatches.jsonl"
# Loaded compute runtimes (module base names) and compute providers. Graphics-only DLLs (d3d11, opengl32, skia)
# are not compute and never match.
COMPUTE = re.compile(
    r"^(?:nvcuda[^\\/]*\.dll|cudart[^\\/]*\.dll|cublas[^\\/]*\.dll|cudnn[^\\/]*\.dll|cufft[^\\/]*\.dll"
    r"|curand[^\\/]*\.dll|cusparse[^\\/]*\.dll|cusolver[^\\/]*\.dll|nvrtc[^\\/]*\.dll|nvjitlink[^\\/]*\.dll"
    r"|onnxruntime_providers_cuda[^\\/]*|onnxruntime_providers_tensorrt[^\\/]*|directml[^\\/]*\.dll"
    r"|opencl[^\\/]*\.dll|nvopencl[^\\/]*\.dll|intelocl[^\\/]*\.dll|amdocl[^\\/]*\.dll)$", re.I)
PYTHON = re.compile(r"(?i)^(python(3(\.\d+)?)?|pythonw|py)(\.exe)?$")
GPU_HINT = re.compile(r"cuda|cublas|cudnn|nvrtc|directml|opencl|onnx|tensorrt|tensorflow|torch|cupy|rocm|"
                      r"nvidia[-_]|(?:^|[^a-z0-9])(?:gpu|jax|transformers|train)(?:$|[^a-z0-9])", re.I)
CPU_KEY = re.compile(r"([a-f0-9]{64})-[a-f0-9]{16}")
CURRENT: ContextVar = ContextVar("gpu_profile_watch", default=None)

_MODULES = 0x0400 | 0x0010      # PROCESS_QUERY_INFORMATION | PROCESS_VM_READ
_LIST_ALL = 0x03                 # LIST_MODULES_ALL


# -- Where profiles live ---------------------------------------------------------------------------------------

def folder(repo: str, phase: str) -> Path:
    """The folder of one (repo, phase) workload under `raw/`; both names hashed and made filename-safe."""

    tag = hashlib.sha256(f"{repo}\0{phase}".encode("utf-8")).hexdigest()[:16]
    label = re.sub(r"[^A-Za-z0-9_.-]", "_", f"{repo}-{phase}")[:80]
    return ROOT / f"{label}-{tag}"


def runtime_key(fingerprint: str) -> str:
    """Keep one budget and revocation per compatible runtime, while exact approvals still name the HEAD."""
    match = CPU_KEY.fullmatch(fingerprint)
    return match[1] if match else fingerprint


def path(repo: str, phase: str, fingerprint: str) -> Path:
    return folder(repo, phase) / f"{runtime_key(fingerprint)}.json"


def _revocations(directory: Path) -> dict[Path, bytes] | None:
    """Older markers are empty. New ones change contents even on consecutive writes in the same clock tick."""
    try:
        return {p: p.read_bytes() for p in directory.iterdir() if p.suffix == ".revoked"}
    except FileNotFoundError:
        return {}
    except OSError:
        return None


def requires_floor(request: gpu_queue.Request, repo: str, *phases: str) -> bool:
    """Interactive launches may skip default floors only outside exclusive compute and revocation recovery."""
    return request.compute == "exclusive" or any(_revocations(folder(repo, phase)) != {} for phase in phases)


def save(record: dict, *, revocations: dict[Path, bytes] | None = None) -> dict | None:
    """Publish a profile before retiring any revocations that predate its conservative run."""

    target = path(record["repo"], record["phase"], record["fingerprint"])
    try:
        # A deferred confirmation must never clear a newer mismatch from another worker.
        with gpu_queue._queue_lock("Local\\wiki-agent-profile-" + target.parent.name):
            target.parent.mkdir(parents=True, exist_ok=True)
            stale = {}
            if record["compute"] == "unknown":
                # A reader can deny both replacement and deletion. Revoke overlap before touching that file.
                target.with_suffix(".revoked").write_text(secrets.token_hex(16), encoding="utf-8")
            elif record["compute"] == "none" and record.get("mismatch") is None and CPU_KEY.fullmatch(record["fingerprint"]):
                stale = _revocations(target.parent)
                if stale is None or stale != (revocations or {}):
                    return None
            part = target.with_suffix(f".{os.getpid()}.{threading.get_ident()}.part")
            part.write_text(json.dumps(record, ensure_ascii=False, allow_nan=False), encoding="utf-8")
            swap(part, target)
            prune(record["repo"], record["phase"], record["fingerprint"], stale)
    except OSError as error:
        raise gpu_queue.QueueError(f"GPU 자원 기록 갱신 실패 ({error})") from error
    return record


def prune(repo: str, phase: str, fingerprint: str, stale=()) -> None:
    """Retire old budgets before lifting the phase's revocation, leaving it in force on failure."""

    keep = path(repo, phase, fingerprint)
    try:
        for other in keep.parent.glob("*.json"):
            if other != keep:
                other.unlink(missing_ok=True)
        for marker in stale:
            marker.unlink(missing_ok=True)
    except OSError:
        pass


def load(repo: str, phase: str, fingerprint: str, *, previous=False) -> dict | None:
    """Return an exact profile, optionally accepting an observed budget from the same eligible runtime."""

    key = CPU_KEY.fullmatch(fingerprint)
    try:
        target = path(repo, phase, fingerprint)
        with open(target, encoding="utf-8", opener=shared_reader) as stream:
            data = json.load(stream)
        revoked = any(p.suffix == ".revoked" for p in target.parent.iterdir()) if key else target.with_suffix(".revoked").exists()
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or (data.get("repo"), data.get("phase")) != (repo, phase) or data.get("compute") not in ("none", "unknown"):
        return None
    for name in ("ram_peak_gb", "vram_peak_gb"):
        value = data.get(name)
        if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
            return None
    if revoked or data.get("mismatch") is not None:
        data["compute"] = "unknown"
    old = data.get("fingerprint")
    if old != fingerprint and not (previous and key and isinstance(old, str) and CPU_KEY.fullmatch(old)
                                   and runtime_key(old) == key[1]):
        return None
    if key and data["compute"] == "none":
        measured = data.get("measured")
        if not isinstance(measured, dict) or type(measured.get("samples")) is not int or measured["samples"] <= 0:
            return None
        vram = measured.get("vram_gb")
        if type(vram) not in (float, int) or not math.isfinite(vram) or vram < 0 or budget(vram) != data["vram_peak_gb"]:
            return None
    return data


def verified(repo: str, phase: str, fingerprint: str) -> dict | None:
    """The verified `compute: none` profile for this exact build, or None."""

    data = load(repo, phase, fingerprint)
    return data if data is not None and data["compute"] == "none" else None


# -- The fingerprint -------------------------------------------------------------------------------------------

def _stat(file: Path) -> str:
    try:
        found = file.stat()
        return f"{os.path.normcase(str(file.resolve()))}:{found.st_size}:{found.st_mtime_ns}"
    except OSError:
        return f"{os.path.normcase(str(file))}:missing"


def _packages(base: Path) -> list[str]:
    """A Python environment's installed distribution names: a changed package set changes the workload."""

    found = ["cuda"] if gpu_job.cuda_prefix(base) else []
    for site in [base / "Lib" / "site-packages", *base.glob("lib/python*/site-packages")]:
        if site.is_dir():
            found += sorted(item.name for item in site.glob("*.dist-info"))
    return found


def _dependencies(program: Path) -> list[str]:
    """The dependency state beside an executable: a Python environment's config and packages, else nothing."""

    if not PYTHON.match(program.name):
        return []
    parent = program.parent
    venv = parent.parent if parent.name.lower() in ("scripts", "bin") and (parent.parent / "pyvenv.cfg").is_file() \
        else None
    base = venv or parent
    return ([_stat(venv / "pyvenv.cfg")] if venv is not None else []) + _packages(base)


LOCK_FILES = ("setup-manifest.json", "requirements.txt", "pyproject.toml", "uv.lock", "poetry.lock",
              "package.json", "package-lock.json", "node_modules/.package-lock.json", "pnpm-lock.yaml", "yarn.lock",
              "Cargo.toml", "Cargo.lock",
              "go.mod", "go.sum", "pom.xml", "build.gradle", "build.gradle.kts", "settings.gradle",
              "settings.gradle.kts", "gradle.lockfile", "gradle.properties", "gradle/libs.versions.toml",
              "gradle/wrapper/gradle-wrapper.properties")


def _tree_state(tree: Path) -> list[str]:
    """A worktree's lock files and installed environments: what a workload there runs with, at any HEAD."""

    found = []
    for name in LOCK_FILES:
        manifest = tree / name
        if manifest.is_file():
            if not within(tree, *name.split("/")) or manifest.stat().st_size > 8 * 2 ** 20:
                found.extend(["unreadable", _stat(manifest)])
                continue
            content = manifest.read_bytes()
            found.append(name + ":" + hashlib.sha256(content).hexdigest())
            if GPU_HINT.search(content.decode("utf-8", errors="replace")):
                found.append("gpu")
    venv = tree / ".venv"
    if (venv / "pyvenv.cfg").is_file():
        found.append(_stat(venv / "pyvenv.cfg"))
    found += _packages(venv)
    return found


def tools(o: dict | None) -> list[str]:
    """The executable paths a run resolved for its stages (`oneshot.toolpaths`), for `fingerprint(tools=...)`."""

    paths = ((o or {}).get("toolpaths") or {}).get("paths") or {}
    return [value for _, value in sorted(paths.items()) if isinstance(value, str) and value]


def fingerprint(*, command: str = "", head: str = "", cwd: str = "", program: str = "", args=(), env=(),
                files=(), tree: str = "", tools=(), product_key: str = "") -> str:
    """A stable digest of what decides a workload's resources. Never an environment value or an argument's text
    beyond the digest: `env` carries names only. `tree` adds the worktree's installed environments and lock files,
    `tools` the resolved executables. An episode inherits the product's runtime and exact build identity."""

    if product_key:
        command = f"{runtime_key(product_key)}\n{command}"
    exact = product_key or head
    record = {"command": command, "cwd": os.path.normcase(str(cwd or "")), "program": "",
              "args": [str(argument) for argument in args],
              "env": sorted(str(name).upper() for name in env), "deps": [], "tree": []}
    if program:
        file = Path(program)
        if not file.is_absolute() and (tree or cwd):
            file = Path(tree or cwd) / file
        record["program"] = _stat(file) if file.is_absolute() else os.path.normcase(str(file))
        if file.is_absolute() and file.is_file():
            record["deps"] = _dependencies(file)
            # A rebuilt product changes exact approval, but its path still identifies the monitored runtime.
            if (command == "app" and tree and not PYTHON.match(file.name) and file.is_relative_to(tree)
                    and within(Path(tree), *file.relative_to(tree).parts) and not record["program"].endswith(":missing")):
                exact += "\0" + record["program"]
                record["program"] = os.path.normcase(str(file.resolve()))
    for tool in tools:
        file = Path(str(tool))
        record["deps"].append(_stat(file))
        if file.is_file():
            record["deps"] += _dependencies(file)
    if tree:
        try:
            record["tree"] = _tree_state(Path(tree))
        except OSError:
            record["tree"] = ["unreadable"]
    for extra in files:
        record["deps"].append(_stat(Path(extra)))
    # Never use a declaration to skip a GPU floor for a known compute runtime or an unreadable launch.
    inputs = [command, record["program"], *record["args"], *record["deps"], *record["tree"]]
    eligible = (head and (command or program) and "unreadable" not in inputs
                and (not product_key or CPU_KEY.fullmatch(product_key))
                and not any(GPU_HINT.search(s) or s.endswith(":missing") for s in inputs))
    if not eligible:
        record["head"] = exact
    digest = hashlib.sha256(json.dumps(record, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    return digest + "-" + hashlib.sha256(exact.encode("utf-8")).hexdigest()[:16] if eligible else digest


def product(plan: dict, head: str, tree: str = "", env=(), tools=()) -> str:
    """The fingerprint of the product's own launch config (`serve` command, or `app` run block) at `head`, with the
    worktree's dependency state, the run's resolved tools and the launch environment's names."""

    if "app" in plan:
        run = plan["app"].get("run") or {}
        folder, program = str(run.get("folder") or ""), str(run.get("program") or "")
        return fingerprint(command="app", program=f"{folder}/{program}" if folder and program else program,
                           args=run.get("args") or [], cwd=str(run.get("cwd") or ""), env=run.get("env") or {},
                           head=head, tree=tree, tools=tools)
    return fingerprint(command=str((plan.get("serve") or {}).get("command") or ""), head=head, cwd=tree, env=env,
                       tree=tree, tools=tools)


# -- What a process tree loaded ---------------------------------------------------------------------------------

def _kernel():
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.OpenProcess.argtypes, k.OpenProcess.restype = (w.DWORD, w.BOOL, w.DWORD), w.HANDLE
    k.CloseHandle.argtypes = (w.HANDLE,)
    k.K32GetModuleBaseNameW.argtypes = (w.HANDLE, w.HMODULE, w.LPWSTR, w.DWORD)
    k.K32GetModuleBaseNameW.restype = w.DWORD
    return k


def modules(pid: int) -> list[str] | None:
    """Base names of the modules `pid` has loaded (`EnumProcessModulesEx`), or None when they cannot be read."""

    if os.name != "nt":
        return None
    try:
        k, psapi = _kernel(), ctypes.WinDLL("psapi", use_last_error=True)
        psapi.EnumProcessModulesEx.argtypes = (w.HANDLE, ctypes.POINTER(w.HMODULE), w.DWORD,
                                               ctypes.POINTER(w.DWORD), w.DWORD)
        psapi.EnumProcessModulesEx.restype = w.BOOL
        handle = k.OpenProcess(_MODULES, False, pid)
        if not handle:
            return None
        try:
            size, buffer = w.DWORD(), (w.HMODULE * 2048)()
            if not psapi.EnumProcessModulesEx(handle, buffer, ctypes.sizeof(buffer), ctypes.byref(size), _LIST_ALL):
                return None
            found = []
            for index in range(min(size.value // ctypes.sizeof(w.HMODULE), len(buffer))):
                name = ctypes.create_unicode_buffer(260)
                if k.K32GetModuleBaseNameW(handle, buffer[index], name, 260):
                    found.append(name.value)
            return found
        finally:
            k.CloseHandle(handle)
    except (AttributeError, OSError):
        return None


def cuda_environment(exe: str) -> bool:
    """A Python interpreter whose environment holds a CUDA build (`gpu_job`'s reading)."""

    try:
        path = Path(exe)
        return bool(PYTHON.match(path.name) and gpu_job.cuda_prefix(gpu_job.prefix_of(path)))
    except Exception:  # noqa: BLE001 -- an unreadable environment is no evidence of compute
        return False


def loaded(pids: list[dict]) -> tuple[list[str], bool]:
    """(compute runtimes the processes loaded, whether any live process could not be read)."""

    found, unreadable = set(), False
    for process in pids:
        if cuda_environment(process.get("exe") or ""):
            found.add(f"child Python CUDA environment ({Path(process['exe']).name})")
        names = modules(process["pid"])
        if names is None:
            if native_process.identity(process["pid"]) is not None:
                unreadable = True
            continue
        found.update(name for name in names if COMPUTE.match(name))
    return sorted(found), unreadable


# -- The owned process tree -------------------------------------------------------------------------------------

def owned(roots: list[dict]) -> list[dict]:
    """The live roots and every live descendant that is theirs, by recorded parents and creation times."""

    if not roots:
        return []
    parents, children = native_process.parents(), {}
    for pid, parent in parents.items():
        children.setdefault(parent, []).append(pid)
    found, queue, seen = [], [], set()
    for root in roots:
        now = native_process.identity(root["pid"])
        if native_process.same(root, now) and now["pid"] not in seen:
            seen.add(now["pid"])
            found.append(now)
            queue.append(now)
    while queue:
        parent = queue.pop()
        for pid in children.get(parent["pid"], []):
            now = native_process.identity(pid, tree=parents)
            if pid in seen or not now or now["created"] < parent["created"] or now.get("parent") != parent["pid"]:
                continue
            seen.add(pid)
            found.append(now)
            queue.append(now)
    return found


def budget(measured_gb: float) -> float:
    """A measured peak in GiB as a budget: its safety margin, and a fixed slack when it is not zero."""

    return round(measured_gb * MARGIN + (SLACK_GB if measured_gb else 0.0), 3)


def _valid(identity) -> bool:
    return (isinstance(identity, dict) and type(identity.get("pid")) is int and 0 < identity["pid"] < 2 ** 32
            and type(identity.get("created")) is int and identity["created"] > 0
            and isinstance(identity.get("exe"), str) and bool(identity["exe"]))


# -- One workload's sampling ------------------------------------------------------------------------------------

class Watch:
    """One workload's profiler. It samples the owned process tree while the workload runs and, when it ends,
    promotes a clean bounded run — or downgrades a profile the run contradicted. `bounded` is set by the caller
    once the run ended inside its own bounds; an exception through the context manager never promotes."""

    def __init__(self, repo: str, phase: str, fingerprint: str, *, holder=None, resources: dict | None = None,
                 interval: float = INTERVAL):
        self.repo, self.phase, self.fingerprint = repo, phase, fingerprint
        self.holder, self.resources = holder, dict(resources or {})
        self.interval = interval
        self.bounded = False
        self.roots: list[dict] = []
        grant = getattr(holder, "request", None)
        conservative = (CPU_KEY.fullmatch(fingerprint) and isinstance(grant, gpu_queue.Request)
                        and grant.compute == "unknown" and not grant.cpu_probe and getattr(holder, "use_floor", False) is True
                        and self.resources.get("compute") != "exclusive")
        self.revocations = _revocations(folder(repo, phase)) if conservative else None
        stored = load(repo, phase, fingerprint, previous=True)
        self.profile = stored if stored is not None and stored["compute"] == "none" else None
        self.unknown = stored is not None and stored["compute"] == "unknown"   # this key already downgraded
        self.peak_ram = self.peak_vram = 0
        self.samples = 0
        self.started = 0.0
        self.ended = 0.0
        self.seen: list[str] = []
        self.incomplete = False
        self.misses = 0
        self.read_error = ""
        self.downgraded = False
        self.storage_error = None
        self.deferred = False   # the caller confirms the run (`confirm`) before its profile is saved
        self.pending: dict | None = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._stopped = False

    def root(self, identity: dict | None) -> None:
        """A root process the host started for this workload (the product's, or a script's)."""

        if _valid(identity):
            with self._lock:
                if not any(native_process.same(identity, known) for known in self.roots):
                    self.roots.append({k: identity[k] for k in ("pid", "created", "exe", "parent") if k in identity})

    def _tree(self) -> list[dict]:
        with self._lock:
            roots = list(self.roots)
        holder = self.holder
        if holder is not None and _valid(getattr(holder, "root_identity", None)):
            roots.append(holder.root_identity)
        return owned(roots)

    def _sample(self) -> None:
        tree = self._tree()
        if not tree:
            return
        ram = sum(machine.resident_ram(process["pid"]) for process in tree)
        dedicated = machine.dedicated_usage()
        vram = sum(dedicated.get(process["pid"], 0) for process in tree) if dedicated is not None else 0
        compute, unreadable = loaded(tree)
        with self._lock:
            self.samples += 1
            self.peak_ram, self.peak_vram = max(self.peak_ram, ram), max(self.peak_vram, vram)
            self.read_error = ""
            if unreadable:
                self.read_error = "the owned process tree could not be read whole (a module list was unavailable)"
            elif dedicated is None:
                self.read_error = "GPU memory of the owned process tree could not be read"
            self.misses = self.misses + 1 if self.read_error else 0
            self.incomplete |= bool(self.read_error)
            if compute:
                self.seen = sorted(set(self.seen) | set(compute))
        self._judge()

    def _measured(self) -> dict:
        vram = self.peak_vram / 2 ** 30
        # Even a sub-MiB allocation must stay distinguishable from a verified zero.
        return {"ram_gb": round(self.peak_ram / 2 ** 30, 3), "vram_gb": round(vram, 3) or vram, "samples": self.samples}

    def _violation(self) -> str:
        """An isolated miss prevents promotion. Only repeated or wholly unreadable samples revoke a budget."""

        if self.seen:
            return "compute runtime loaded: " + ", ".join(self.seen[:4])
        if self.profile is not None:
            ram, vram = self.peak_ram / 2 ** 30, self.peak_vram / 2 ** 30
            if ram > self.profile["ram_peak_gb"]:
                return f"owned process tree peaked at {ram:.2f} GiB RAM, over its {self.profile['ram_peak_gb']:g} GiB budget"
            if vram > self.profile["vram_peak_gb"]:
                return (f"owned process tree peaked at {vram:.3g} GiB GPU memory, over its "
                        f"{self.profile['vram_peak_gb']:g} GiB budget")
        if self.misses >= 2 or self._stopped and self.misses == self.samples:
            return self.read_error
        return ""

    def _judge(self) -> None:
        """A run that contradicts its verified profile downgrades it at once and makes the live grant exclusive,
        so no new conflicting grant is admitted beside it."""

        with self._lock:
            if self.downgraded:
                return
            if self.profile is None and not self.seen and not getattr(getattr(self.holder, "request", None), "cpu_probe", False):
                return
            reason = self._violation()
            if not reason:
                return
            self.downgraded = True
            observed = self._measured()
        self.profile = None
        holder = self.holder
        try:
            if holder is not None and hasattr(holder, "require_exclusive"):
                holder.require_exclusive()
        finally:
            mismatch(self.repo, self.phase, self.fingerprint, reason, observed)

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self._sample()
            except (gpu_queue.QueueError, gpu_queue.Refused) as error:
                self.storage_error = error
                return
            except Exception:  # noqa: BLE001 -- a sampler that fails never ends the workload
                self.incomplete = True
            self._stop.wait(self.interval)

    def start(self, *, owner=False) -> "Watch":
        # Another launch may have revoked the profile while this ticket was waiting.
        grant = getattr(self.holder, "request", None)
        if isinstance(grant, gpu_queue.Request):
            changed = (getattr(self.holder, "use_floor", None) is False
                       and requires_floor(grant, self.repo, self.phase))
            if grant.compute == "none" or grant.cpu_probe:
                fresh = request(self.resources, self.repo, self.phase, self.fingerprint, owner=owner)
                changed |= fresh.ram_peak_gb > grant.ram_peak_gb or fresh.vram_peak_gb > grant.vram_peak_gb
                changed |= not (fresh.compute == "none" or grant.cpu_probe and fresh.cpu_probe)
            if changed:
                self.holder.require_exclusive()
                raise gpu_queue.QueueError("대기 중 GPU 자원 기록이 변경되어 실행을 중단했습니다. 다시 시도해 주세요.")
        self.started = time.monotonic()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="gpu-profile-sample")
        self._thread.start()
        return self

    def stop(self, bounded: bool | None = None) -> dict | None:
        """Finish sampling: promote a clean bounded run, or leave the profile as it stands. Idempotent."""

        if self._stopped:
            return None
        self._stopped = True
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=10)
            if self._thread.is_alive():
                self.incomplete = True
        if self.storage_error:
            raise self.storage_error
        try:
            self._sample()
        except (gpu_queue.QueueError, gpu_queue.Refused):
            raise
        except Exception:  # noqa: BLE001 -- an unreadable last sample is never a promotion
            self.incomplete = True
        if self.misses and self.misses == self.samples:
            self._judge()  # the only unreadable process may already have exited before the final sample
        self.ended = time.monotonic()
        if bounded is None:
            bounded = self.bounded
        if self.downgraded or self.profile is not None and self.profile["fingerprint"] == self.fingerprint:
            return None
        if self.seen:   # a compute runtime in the tree: this key is never a verified `compute: none`
            self._downgrade("compute runtime loaded: " + ", ".join(self.seen[:4]))
            return None
        if not bounded or not self.samples or self.incomplete or self.resources.get("compute") == "exclusive":
            return None
        if self.unknown and self.revocations is None:
            return None
        measured = self._measured()
        record = {"repo": self.repo, "phase": self.phase, "fingerprint": self.fingerprint, "compute": "none",
                  "ram_peak_gb": budget(measured["ram_gb"]), "vram_peak_gb": budget(measured["vram_gb"]),
                  "measured": {**measured, "seconds": round(self.ended - self.started, 3)},
                  "at": time.time(), "mismatch": None}
        if self.deferred:
            self.pending = record
            return None
        return save(record, revocations=self.revocations)

    def _downgrade(self, reason: str) -> None:
        """Record this fingerprint `unknown`, with what the host observed: it is no longer verified."""

        mismatch(self.repo, self.phase, self.fingerprint, reason, self._measured())
        self.unknown = True

    def confirm(self) -> dict | None:
        """Save the promotion a deferred run earned, once the caller judged it a complete measurement."""

        record, self.pending = self.pending, None
        return save(record, revocations=self.revocations) if record is not None else None

    def drop(self) -> None:
        """A deferred run the caller found incomplete: its pending promotion is dropped, never saved."""

        self.pending = None
        self.bounded = False


def mismatch(repo: str, phase: str, fingerprint: str, reason: str, observed: dict | None = None) -> dict:
    """Record the contract mismatch and downgrade that profile back to `unknown` (exclusive)."""

    previous = load(repo, phase, fingerprint, previous=True) or {}
    now = {"at": time.time(), "reason": reason, "observed": observed or {}}
    record = {"repo": repo, "phase": phase, "fingerprint": fingerprint, "compute": "unknown",
              "ram_peak_gb": previous.get("ram_peak_gb", 0.0), "vram_peak_gb": previous.get("vram_peak_gb", 0.0),
              "measured": previous.get("measured") or {}, "at": time.time(), "mismatch": now}
    save(record)
    try:
        line = json.dumps({"at": now["at"], **{k: record[k] for k in ("repo", "phase", "fingerprint")},
                           "reason": reason, "observed": now["observed"]}, ensure_ascii=False)
        with (ROOT / MISMATCHES).open("a", encoding="utf-8") as log:
            log.write(line + "\n")
    except OSError:
        pass  # the downgraded profile above is the record that matters; the log is a courtesy
    return record


# -- The host's launches ----------------------------------------------------------------------------------------

def root(pid: int) -> None:
    """A host launch reports the root it just started to this thread's workload watch, if there is one."""

    watch = CURRENT.get()
    if watch is not None and os.name == "nt":
        watch.root(native_process.identity(pid))


@contextmanager
def watch(repo: str, phase: str, fingerprint: str, *, holder=None, resources: dict | None = None,
          interval: float = INTERVAL, owner=False):
    """Sample one host launch under `phase` and record the result when the block ends. An exception through the
    block is never a bounded run."""

    profiler = Watch(repo, phase, fingerprint, holder=holder, resources=resources, interval=interval).start(owner=owner)
    token = CURRENT.set(profiler)
    try:
        yield profiler
    except BaseException:
        CURRENT.reset(token)
        profiler.stop(bounded=False)
        raise
    else:
        CURRENT.reset(token)
        profiler.stop(bounded=profiler.bounded)


def first_launch(repo: str, phase: str) -> bool:
    """Changed dependencies, unreadable profiles and revocations require a normal admission."""
    try:
        return not any(folder(repo, phase).iterdir())
    except FileNotFoundError:
        return True
    except OSError:
        return False


def request(resources: dict, repo: str, phase: str, fingerprint: str, *, keys: tuple[str, ...] = (), owner=False):
    """Verified zero-VRAM runtimes may share across builds. Owner measurements still require the exact build."""

    declared = resources.get("compute") or "unknown"
    ram_gb = resources.get("ram_gb") or 0
    cpu_slots = resources.get("cpu_slots") or 1
    eligible = CPU_KEY.fullmatch(fingerprint) is not None
    profile = load(repo, phase, fingerprint, previous=True) if declared != "exclusive" else None
    vram_peak = resources.get("vram_peak_gb") or 0
    ram_peak = resources.get("ram_peak_gb") or 0
    compute = "exclusive" if declared == "exclusive" else "unknown"
    probe = False
    if profile is not None and profile["compute"] == "none":
        if eligible and not vram_peak:
            if not profile["vram_peak_gb"] and (not owner or profile["fingerprint"] == fingerprint):
                compute = "none"
            else:
                probe = True
        ram_peak = max(ram_peak, profile["ram_peak_gb"])
        vram_peak = max(vram_peak, profile["vram_peak_gb"])
    else:
        # A script can load compute before the first sample. A hint-free command alone is no evidence.
        probe = eligible and declared == "none" and not vram_peak and first_launch(repo, phase)
    return gpu_queue.Request(compute=compute, ram_gb=ram_gb, ram_peak_gb=ram_peak, vram_peak_gb=vram_peak,
                             cpu=cpu_slots, keys=keys, cpu_probe=probe)
