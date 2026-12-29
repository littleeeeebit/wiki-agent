"""Shared resource sizing and admission helpers for general gates and product launches.

Pure leaf module: imports only stdlib, `machine`, `gpu_queue`, and `gpu_profile`.
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from urllib.parse import urlsplit

import gpu_profile
import gpu_queue
import machine

ACTIVE_ENV: ContextVar = ContextVar("gate_resources_active_env", default=None)
WORKER_KEYS = ("PYTEST_XDIST_AUTO_NUM_WORKERS", "CARGO_BUILD_JOBS", "RAYON_NUM_THREADS", "WIKI_AGENT_GATE_WORKERS")
THREAD_KEYS = ("OMP_NUM_THREADS", "MKL_NUM_THREADS")
PRE_LIVE: dict[str, dict] = {}


def _live_durations(prev: dict, state: dict, same: bool, phase: str, now: float) -> tuple[float | None, float, float]:
    exec_started = state.get("exec_started_at") or (prev.get("exec_started_at") if same else None)
    if phase == "executing" and exec_started is None and now:
        exec_started = now
    if exec_started and now:
        exec_seconds = round(max(0.0, now - exec_started), 3)
    else:
        exec_seconds = prev.get("exec_seconds", 0.0) if same else 0.0
    queue_seconds = state.get("queue_seconds")
    if queue_seconds is None:
        queue_seconds = prev.get("queue_seconds", 0.0) if same else 0.0
    return exec_started, exec_seconds, round(float(queue_seconds or 0.0), 3)


def record_live(store: dict, key: str, attempt: int, state: dict) -> dict:
    """Update a monotonic-generation live execution phase record without exposing secrets."""

    prev = store.get(key) or {}
    same = prev.get("attempt") == attempt
    generation = (prev.get("generation") or 0) + 1 if same else 1
    phase = state.get("phase") or (prev.get("phase") if same else "preparing")
    now = state.get("at") or 0.0
    exec_started, exec_seconds, queue_seconds = _live_durations(prev, state, same, phase, now)
    record = {
        "attempt": attempt,
        "generation": generation,
        "phase": phase,
        "queue_seconds": queue_seconds,
        "exec_seconds": exec_seconds,
        "exec_started_at": exec_started,
        "reason_code": str(state.get("reason_code") or ""),
        "reason": str(state.get("reason") or ""),
        "ahead": int(state.get("ahead") or 0),
        "holders": list(state.get("holders") or []),
        "at": now,
    }
    store[key] = record
    return record


def active_gpu_grant(folder: Path | None = None) -> bool:
    """Return True when any readable active grant in the queue requests exclusive/unknown compute."""

    return gpu_queue.active_gpu_grant(folder)


def adaptive_workers(found: dict | None = None, *, gpu_busy: bool | None = None) -> int:
    """Choose a safe worker count from physical cores, live CPU/RAM headroom, and active GPU grants."""

    busy = gpu_queue.active_gpu_grant() if gpu_busy is None else gpu_busy
    return machine.adaptive_workers(found, gpu_busy=busy)


def worker_env(env: dict | None = None, *, found: dict | None = None, override: bool = False) -> tuple[dict[str, str], int]:
    """Return a copied env with worker/thread caps derived from live PC headroom."""

    updated = dict(os.environ if env is None else env)
    workers = adaptive_workers(found)
    threads = str(max(1, min(workers, 2)))
    for key in WORKER_KEYS:
        if override or key not in updated:
            updated[key] = str(workers)
    for key in THREAD_KEYS:
        if override or key not in updated:
            updated[key] = threads
    return updated, workers


def plan_keys(plan: dict, *, data_dir: Path | None = None, desktop: bool = False, extra_roots=()) -> tuple[str, ...]:
    """Conflict keys for a serve/app launch: loopback port, data directory, desktop, and any extra roots."""

    ports = []
    for key in ("serve", "app"):
        port = urlsplit((plan.get(key) or {}).get("health") or "").port
        if isinstance(port, int) and 1 <= port <= 65535:
            ports.append(port)
    roots = [*([data_dir] if data_dir else []), *extra_roots]
    return gpu_queue.conflicts(ports=ports, roots=roots, desktop=desktop)


def gate_request(repo_name: str, phase: str, fp: str, *, path: Path, workers: int,
                 found: dict | None = None) -> tuple[gpu_queue.Request, bool]:
    """Build `(request, floor)` for a general round or final gate.

    Verified `compute: none` profiles skip VRAM checks automatically while keeping RAM safety floors.
    Unprofiled gates stay mutually exclusive on GPU (`unknown`) with a 15% RAM floor, but do not pre-block
    for external desktop apps' VRAM when no other internal GPU grant is active.
    """

    keys = gpu_queue.conflicts(roots=[path])
    if prof := gpu_profile.verified(repo_name, phase, fp):
        return (gpu_queue.Request(compute="none", ram_peak_gb=prof["ram_peak_gb"],
                                  vram_peak_gb=prof["vram_peak_gb"], cpu=workers, keys=keys), True)
    ram = (machine.sample() if found is None else found).get("ram")
    ram_floor_gb = round(ram[1] * machine.RAM_FLOOR, 2) if ram and len(ram) == 2 and ram[1] > 0 else 0.0
    return gpu_queue.Request(compute="unknown", ram_gb=ram_floor_gb, cpu=workers, keys=keys), False


@contextmanager
def scheduled_gate(repo_name: str, phase: str, path: Path, commands: list[str], halt, *, head: str = "",
                   env: dict | None = None, override_workers: bool = False, ahead=None, say=None, on_state=None):
    """Admit, profile, and bind env/grant context for a general round or final gate."""

    tuned, workers = worker_env(env, override=override_workers)
    env_token = ACTIVE_ENV.set(tuned)
    try:
        if os.name != "nt":
            yield None, None, tuned
            return
        fp = gpu_profile.fingerprint(command=" && ".join(commands), head=head, cwd=str(path),
                                     tree=str(path), env=tuned)
        req, floor = gate_request(repo_name, phase, fp, path=path, workers=workers)
        with gpu_queue.launched(phase, halt, floor=floor, ahead=ahead, say=say or (lambda _: None),
                                request=req, on_state=on_state) as holder, \
                gpu_queue.grant_scope(holder), \
                gpu_profile.watch(repo_name, phase, fp, holder=holder) as prof:
            yield holder, prof, tuned
    finally:
        ACTIVE_ENV.reset(env_token)
