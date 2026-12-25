"""Isolated real-Windows acceptance benchmark: serial baseline vs. unified multi-grant overlap."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

import gpu_queue


WORKER_SCRIPT = """
import json, os, sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import gpu_queue

mode, label, hold_s, root_dir, out_file = sys.argv[2:7]
t_submit = time.monotonic()
keys = gpu_queue.conflicts(roots=[Path(root_dir)])
req = None if mode == "serial" else gpu_queue.Request(
    compute="none" if label == "serve_check" else "exclusive",
    ram_peak_gb=1.0,
    vram_peak_gb=0.0 if label == "serve_check" else 1.5,
    cpu=1,
    keys=keys,
)
with gpu_queue.held(label, floor=False, request=req, say=lambda _: None):
    t_start = time.monotonic()
    time.sleep(float(hold_s))
    t_end = time.monotonic()
Path(out_file).write_text(json.dumps({
    "label": label,
    "pid": os.getpid(),
    "submit": t_submit,
    "start": t_start,
    "end": t_end,
    "wait_s": round(t_start - t_submit, 3),
    "exec_s": round(t_end - t_start, 3),
}), encoding="utf-8")
"""


def _run_scenario(tmp_path: Path, mode: str) -> dict:
    home = tmp_path / f"gpu-{mode}"
    home.mkdir()
    load_file = tmp_path / f"load-{mode}.json"
    load_file.write_text(json.dumps({
        "cpu": 10.0, "ram": [8, 64],
        "gpus": [{"uuid": "gpu-0", "name": "RTX", "used": 2000, "total": 10240}],
        "holders": [],
    }), encoding="utf-8")
    env = {**os.environ, "WIKI_AGENT_GPU_HOME": str(home), "WIKI_AGENT_LOAD_FILE": str(load_file)}
    tool_dir = str(Path(__file__).resolve().parent)
    jobs = [
        ("measure", 2.0),
        ("serve_check", 0.35),
        ("smoke", 1.0),
    ]
    procs = []
    outputs = {}
    t0 = time.monotonic()
    for i, (label, hold_s) in enumerate(jobs):
        rdir = tmp_path / f"{mode}-{label}"
        rdir.mkdir()
        out_file = tmp_path / f"{mode}-{label}.json"
        outputs[label] = out_file
        if i == 1:
            time.sleep(0.35)
        elif i == 2:
            time.sleep(0.1)
        proc = subprocess.Popen(
            [sys.executable, "-c", WORKER_SCRIPT, tool_dir, mode, label, str(hold_s), str(rdir), str(out_file)],
            env=env,
        )
        procs.append(proc)
    for proc in procs:
        assert proc.wait(timeout=30) == 0
    total_s = round(time.monotonic() - t0, 3)
    records = {label: json.loads(path.read_text(encoding="utf-8")) for label, path in outputs.items()}
    leaked_grants = list((home / "grants").glob("*.json"))
    leaked_places = [p for p in (home / "queue").iterdir() if p.name.isdigit()] if (home / "queue").is_dir() else []
    return {"total_s": total_s, "records": records, "leaked_grants": len(leaked_grants), "leaked_places": len(leaked_places)}


@pytest.mark.skipif(os.name != "nt", reason="Windows real-process GPU queue benchmark")
def test_unified_scheduler_overlaps_non_gpu_check_and_drains_cleanly(tmp_path):
    serial = _run_scenario(tmp_path, "serial")
    unified = _run_scenario(tmp_path, "unified")
    sys.stdout.reconfigure(encoding="utf-8")
    print(f"\n[BENCHMARK] serial={serial['total_s']}s serve_wait={serial['records']['serve_check']['wait_s']}s "
          f"| unified={unified['total_s']}s serve_wait={unified['records']['serve_check']['wait_s']}s "
          f"smoke_wait={unified['records']['smoke']['wait_s']}s")

    assert serial["leaked_grants"] == 0 and serial["leaked_places"] == 0
    assert unified["leaked_grants"] == 0 and unified["leaked_places"] == 0

    u_gpu1 = unified["records"]["measure"]
    u_cpu = unified["records"]["serve_check"]
    u_gpu2 = unified["records"]["smoke"]
    # Verified non-GPU startup check started AND finished before the first exclusive GPU job released.
    assert u_cpu["start"] < u_gpu1["end"] and u_cpu["end"] < u_gpu1["end"]
    # Second exclusive GPU job waited for the first exclusive GPU job.
    assert u_gpu2["start"] >= u_gpu1["end"] - 0.05
    # Non-GPU wait dropped dramatically versus serial FIFO.
    assert u_cpu["wait_s"] < serial["records"]["serve_check"]["wait_s"]
    # Avoid unused import warnings if threading is ever used in diagnostics.
    assert threading.active_count() >= 1 and gpu_queue.PROTOCOL >= 2
