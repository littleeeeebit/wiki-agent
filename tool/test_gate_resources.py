"""Tests for adaptive gate sizing, non-GPU gate overlap, and `owned_job` grant scoping."""

from __future__ import annotations

import json
import os
import sys
import threading
from unittest.mock import patch

import pytest

import gate_resources
import gpu_profile
import gpu_queue
from main import runtime


@pytest.fixture
def isolated_queue(tmp_path, monkeypatch):
    home = tmp_path / "gpu"
    home.mkdir()
    monkeypatch.setenv("WIKI_AGENT_GPU_HOME", str(home))
    load_file = tmp_path / "load.json"
    load_file.write_text(
        json.dumps({"cpu": 10.0, "ram": [8, 64], "gpus": [{"uuid": "gpu-0", "name": "RTX", "used": 8000, "total": 10240}], "holders": []}),
        encoding="utf-8",
    )
    monkeypatch.setenv("WIKI_AGENT_LOAD_FILE", str(load_file))
    monkeypatch.setattr(gpu_profile, "ROOT", tmp_path / "raw" / "profiles")
    monkeypatch.setattr(gpu_profile, "INTERVAL", 0.02)
    return home, load_file


def test_desktop_and_backend_reserve_the_same_health_port():
    health = {"health": "http://127.0.0.1:54321/health"}
    for kind in ("app", "serve"):
        assert gate_resources.plan_keys({kind: health}) == ("port:54321",)


@pytest.mark.skipif(os.name != "nt", reason="Windows GPU queue")
def test_failed_profile_publication_still_reserves_compute_and_invalidates_overlap(isolated_queue):
    fp = gpu_profile.fingerprint(command="serve", head="a")
    gpu_profile.save({"repo": "proj", "phase": "serve", "fingerprint": fp, "compute": "none",
                      "ram_peak_gb": 1.0, "vram_peak_gb": 0.0, "measured": {"samples": 1, "vram_gb": 0}})
    with gpu_queue.held("serve_check", request=gpu_profile.request({}, "proj", "serve", fp)) as holder:
        watch = gpu_profile.Watch("proj", "serve", fp, holder=holder)
        watch.seen = ["nvcuda.dll"]
        with patch.object(gpu_profile, "swap", side_effect=PermissionError()), patch.object(watch, "_sample", watch._judge):
            watch.start()
            with pytest.raises(gpu_queue.QueueError):
                watch.stop()
        assert gpu_queue.active_gpu_grant()
        assert gpu_profile.request({}, "proj", "serve", fp).compute == "unknown"


@pytest.mark.skipif(os.name != "nt", reason="Windows file sharing")
def test_a_locked_profile_cannot_authorize_overlap_after_a_failed_downgrade(isolated_queue):
    key = "proj", "serve", "fp"
    gpu_profile.save({"repo": key[0], "phase": key[1], "fingerprint": key[2], "compute": "none",
                      "ram_peak_gb": 1.0, "vram_peak_gb": 0.0})
    with gpu_profile.path(*key).open("rb"), pytest.raises(gpu_queue.QueueError):
        gpu_profile.mismatch(*key, "compute runtime loaded")
    assert gpu_profile.request({}, *key).compute == "unknown"
    assert gpu_profile.Watch(*key).unknown


def test_adaptive_workers_scales_with_cpu_ram_and_gpu_busy(monkeypatch):
    monkeypatch.setattr(gate_resources.machine, "cpu_slots", lambda: 8)
    assert gate_resources.adaptive_workers({"cpu": 10, "ram": [8, 64]}, gpu_busy=False) == 4
    assert gate_resources.adaptive_workers({"cpu": 10, "ram": [8, 64]}, gpu_busy=True) == 2
    assert gate_resources.adaptive_workers({"cpu": 85, "ram": [8, 64]}, gpu_busy=False) == 1
    assert gate_resources.adaptive_workers({"cpu": 10, "ram": [54, 64]}, gpu_busy=False) == 1
    assert gate_resources.adaptive_workers({"cpu": 60, "ram": [8, 64]}, gpu_busy=False) == 4
    env, workers = gate_resources.worker_env({"EXISTING": "1"}, found={"cpu": 10, "ram": [8, 64]}, override=True)
    assert workers in (1, 2, 3, 4)
    assert env["PYTEST_XDIST_AUTO_NUM_WORKERS"] == str(workers)
    assert env["CARGO_BUILD_JOBS"] == str(workers)
    assert env["OMP_NUM_THREADS"] == str(max(1, min(workers, 2)))


def test_gate_request_distinguishes_verified_and_unprofiled_external_vram(isolated_queue, tmp_path):
    _, load_file = isolated_queue
    repo = tmp_path / "proj"
    repo.mkdir()
    found = json.loads(load_file.read_text(encoding="utf-8"))
    fp = gpu_profile.fingerprint(command="checks", head="a")
    req, floor = gate_resources.gate_request("proj", "gate.round", fp, path=repo, workers=2, found=found)
    assert req.compute == "unknown" and floor is False and req.ram_gb == round(64 * 0.15, 2)
    gpu_profile.save({
        "repo": "proj", "phase": "gate.round", "fingerprint": fp, "compute": "none",
        "ram_peak_gb": 1.5, "vram_peak_gb": 0.0, "measured": {"samples": 1, "vram_gb": 0},
    })
    req2, floor2 = gate_resources.gate_request("proj", "gate.round", fp, path=repo, workers=2, found=found)
    assert req2.compute == "none" and floor2 is True and req2.ram_peak_gb == 1.5 and req2.vram_peak_gb == 0.0
    next_fp = gpu_profile.fingerprint(command="checks", head="b")
    assert gate_resources.gate_request("proj", "gate.round", next_fp, path=repo, workers=2, found=found) == (req2, True)
    gpu_profile.mismatch("proj", "gate.round", fp, "OpenCL.dll")
    for command in ("checks", "changed checks", "run --cuda"):
        key = gpu_profile.fingerprint(command=command, head="b")
        req, floor = gate_resources.gate_request("proj", "gate.round", key, path=repo, workers=2, found=found)
        assert floor and req.compute == "unknown" and not req.cpu_probe


@pytest.mark.skipif(os.name != "nt", reason="Windows GPU queue and owned_job only")
def test_verified_gate_overlaps_active_gpu_grant_and_uses_owned_job_proof(isolated_queue, tmp_path):
    repo = tmp_path / "proj"
    repo.mkdir()
    other = tmp_path / "other"
    other.mkdir()
    cmd = f'"{sys.executable}" -c "print(\'ok\')"'
    halt = threading.Event()
    fp = gpu_profile.fingerprint(command=cmd, head="h1", cwd=str(repo), tree=str(repo), env={})
    gpu_profile.save({
        "repo": "proj", "phase": "gate.round", "fingerprint": fp, "compute": "none",
        "ram_peak_gb": 1.0, "vram_peak_gb": 0.0, "measured": {"samples": 1, "vram_gb": 0},
    })
    gpu_req = gpu_queue.Request(compute="exclusive", cpu=1, vram_peak_gb=1.0, keys=gpu_queue.conflicts(roots=[other]))
    with gpu_queue.held("measure 1", floor=False, request=gpu_req, say=lambda _: None):
        with patch.object(gate_resources.gpu_profile, "fingerprint", return_value=fp):
            with gate_resources.scheduled_gate("proj", "gate.round", repo, [cmd], halt, head="h1") as (holder, prof, _env):
                assert holder is not None and holder.noted
                code, out, cut = runtime.gate(cmd, repo, halt, None, 30, None, lambda p: p.kill())
                assert code == 0 and not cut and "ok" in out
                assert holder.root_identity is not None
                assert holder.proof is not None and holder.proof.get("clean") is True
                prof.bounded = True
