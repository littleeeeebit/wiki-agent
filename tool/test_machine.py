"""The machine's size line and its load line (plan 15a, "The machine and its load")."""

import ctypes
import json
import os
import shutil
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import gpu_queue
import machine
import native_process


def test_size_line_leaves_out_what_was_not_read():
    found = {"cpu": {"name": "Ryzen 7", "cores": 8, "threads": 16}, "ram_gb": 32,
             "gpus": [{"name": "RTX 3080", "vram_gb": 10}, {"name": "Intel UHD"}],
             "disks": [{"name": "Samsung 980", "type": "SSD", "bus": "NVMe", "gb": 1000}, {"name": "Old"}]}
    line = machine.size_line(found)
    assert "CPU Ryzen 7 (8 cores, 16 threads)" in line and "RAM 32 GB" in line
    assert "GPU RTX 3080 10 GB VRAM" in line and "GPU Intel UHD ·" in line   # two adapters, one without VRAM
    assert "Samsung 980 (SSD, NVMe, 1000 GB); Old" in line
    assert "RAM" not in machine.size_line({"cpu": {"name": "X"}})   # RAM unread: left out, never guessed
    assert machine.size_line({}) == ""


def test_load_line_says_what_it_could_not_read():
    now = time.time()
    two = {"at": now, "cpu": 12.0, "ram": (10.0, 32.0),
           "gpus": [{"uuid": "a", "name": "A", "used": 9216, "total": 10240},
                    {"uuid": "b", "name": "B", "used": 0, "total": 8192}],
           "holders": [{"gpu": "a", "pid": 42, "name": "python.exe"}, {"gpu": "a", "pid": 7, "name": ""}]}
    line = machine.load_line(two, [])
    assert "GPU 0 VRAM 9.0/10.0 GB used" in line and "GPU 1 VRAM 0.0/8.0 GB used" in line
    assert "python.exe 42, ? 7" in line and machine.UNOWNED not in line
    assert machine.UNOWNED in machine.load_line(two, None)
    assert "this session's own on the GPU: python.exe 42" in machine.load_line(two, [two["holders"][0]])
    blind = machine.load_line({"at": now, "cpu": None, "ram": None, "gpus": None, "holders": None}, None)
    assert f"CPU {machine.UNREAD}" in blind and f"RAM {machine.UNREAD} (no RAM floor)" in blind
    assert "nvidia-smi gave nothing" in blind and machine.UNOWNED not in blind   # no GPU: no owner to tell
    assert machine.load_line({**two, "at": now - machine.STALE - 1}, []) == ""
    listless = machine.load_line({**two, "holders": None}, [])   # VRAM read, the process list timed out
    assert "GPU 0 VRAM 9.0/10.0 GB used" in listless and f"GPU processes {machine.UNREAD}" in listless


def test_floor_holds_on_either_adapter_or_ram_and_not_on_what_was_not_read():
    gpus = [{"uuid": "a", "name": "A", "used": 1000, "total": 10240}, {"uuid": "b", "name": "B", "used": 7500,
                                                                       "total": 8192}]
    assert "GPU 1 VRAM free" in machine.floor({"gpus": gpus, "ram": (1, 32)})
    assert "RAM free" in machine.floor({"gpus": gpus[:1], "ram": (30, 32)})
    assert machine.floor({"gpus": gpus[:1], "ram": (1, 32)}) == ""
    assert machine.floor({"gpus": None, "ram": None}) == ""
    assert "needs 20 GB" in machine.floor({"ram": (16, 32)}, ram_gb=20)
    assert machine.floor({"ram": (12, 32)}, ram_gb=20) == ""
    assert machine.floor({}, ram_gb=20)
    assert "needs 5 GB" in machine.floor({"gpus": [{"total": 8192, "used": 4096}]}, vram_gb=5)


def test_explicit_memory_can_skip_both_percentage_floors():
    found = {"ram": (29, 32), "gpus": [{"total": 10240, "used": 10000}]}
    assert machine.floor(found, ram_gb=3)
    assert not machine.floor(found, ram_gb=3, default_floor=False)
    assert "needs 4 GB" in machine.floor(found, ram_gb=4, default_floor=False)
    assert "needs 1 GB" in machine.floor(found, vram_gb=1, default_floor=False)


def test_a_test_machine_reads_its_load_from_a_file(tmp_path, monkeypatch):
    given = tmp_path / "load.json"
    given.write_text(json.dumps({"cpu": 1.0, "ram": [1, 2], "gpus": None, "holders": None}), encoding="utf-8")
    monkeypatch.setenv("WIKI_AGENT_LOAD_FILE", str(given))
    assert machine.sample()["ram"] == [1, 2] and time.time() - machine.sample()["at"] < 5


def test_wddm_per_pid_bytes_and_ambiguous_or_failed_attribution():
    def item(pid, value, status=0, adapter=1):
        return machine._CounterItem(f"pid_{pid}_luid_0x00000000_0x{adapter:08X}_phys_0", status, value)

    assert machine._dedicated([item(7, 2**33), item(7, 0, adapter=2), item(8, 512, 1)]) == {7: 2**33, 8: 512}
    assert machine._dedicated([item(7, 123, 2)]) is None
    assert machine._dedicated([item(7, 123), item(8, 456, adapter=2)]) is None
    assert machine._dedicated([item(7, 123), item(7, 123)]) is None


@pytest.mark.parametrize(("collect", "races", "reads", "success"), [
    ([0], 1, 2, True), ([1, 0], 2, 3, True), ([OSError(), 0], 0, 1, True),
    ([1, 1], 0, 0, False), ([0], 3, 3, False),
])
def test_wddm_retries_collection_and_resizes_on_process_churn(monkeypatch, collect, races, reads, success):
    pdh = Mock()
    pdh.PdhOpenQueryW.return_value = pdh.PdhAddEnglishCounterW.return_value = 0
    pdh.PdhCollectQueryData.side_effect = collect
    item = machine._CounterItem("pid_7_luid_0x00000000_0x00000001_phys_0", 0, 2**33)
    lengths = []

    def read(counter, fmt, size, count, buffer):
        if buffer is None:
            assert size._obj.value == 0
            size._obj.value = (len(lengths) + 1) * ctypes.sizeof(item)
            return ctypes.c_int32(0x800007D2).value
        lengths.append(len(buffer))
        if len(lengths) <= races:
            size._obj.value = 1  # unusable after a nonzero buffer proved too small
            return 0x800007D2
        count._obj.value = 1
        ctypes.memmove(buffer, ctypes.byref(item), ctypes.sizeof(item))
        return 0

    pdh.PdhGetFormattedCounterArrayW.side_effect = read
    monkeypatch.setattr(machine, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(machine.ctypes, "WinDLL", lambda name: pdh, raising=False)
    assert machine.dedicated_usage() == ({7: 2**33} if success else None)
    assert lengths == [ctypes.sizeof(item) * n for n in range(1, reads + 1)]
    assert pdh.PdhOpenQueryW.call_count == pdh.PdhCloseQuery.call_count == len(collect)


def test_unavailable_pdh(monkeypatch):
    if os.name != "nt":
        assert machine.dedicated_usage() is None
        return
    assert machine.resident_ram(os.getpid()) > 0

    def absent(name):
        raise OSError(126, name)

    monkeypatch.setattr(machine.ctypes, "WinDLL", absent)
    assert machine.dedicated_usage() is None


@pytest.mark.skipif(os.name != "nt" or not shutil.which("nvidia-smi"), reason="requires a Windows NVIDIA host")
def test_live_wddm_attribution_through_scheduler(tmp_path, monkeypatch, record_property):
    """Read an existing graphics user's identity without launching, reserving or stopping any desktop job."""

    monkeypatch.delenv("WIKI_AGENT_LOAD_FILE", raising=False)
    monkeypatch.setattr(machine, "STATE", tmp_path)
    adapters = machine._gpus()
    assert adapters, "NVIDIA adapter totals unavailable"
    if len(adapters) > 1:
        pytest.skip("per-process attribution requires one adapter")
    usage = machine.dedicated_usage()
    assert usage and all(pid > 0 and size > 0 for pid, size in usage.items())
    holders = machine._holders()
    assert holders, "NVIDIA process list unavailable or empty"
    listed = {h["pid"] for h in holders if h["gpu"] == adapters[0]["uuid"]}
    candidates = listed.intersection(usage)
    for pid in sorted(candidates, key=usage.get, reverse=True):
        root = native_process.identity(pid, tree={})
        if not root:
            continue
        demand = {"ram_peak_gb": 8, "vram_peak_gb": 8}
        found, remaining = gpu_queue._sample({1: {"root": root, "inconclusive": False, "request": demand}})
        if all(0 < value < 8 for value in remaining):
            gpu, = found["gpus"]
            assert any(h["pid"] == pid and h["gpu"] == gpu["uuid"] for h in found["holders"])
            ram, vram = [round((8 - value) * 2**30) for value in remaining]
            record_property("adapter", gpu["name"])
            record_property("used_mib", gpu["used"])
            record_property("total_mib", gpu["total"])
            record_property("pdh_processes", len(usage))
            record_property("matched_processes", len(candidates))
            record_property("pid", pid)
            record_property("credited_ram_bytes", ram)
            record_property("credited_vram_bytes", vram)
            return
    pytest.fail("no live graphics process received both RAM and VRAM credit")


def test_missing_smi_blocks_explicit_peaks_and_reservations_only(monkeypatch):
    monkeypatch.setattr(machine, "_smi", lambda *args: ["a,A,10,1024", "b,B,nan,1024"])
    assert machine._gpus() is None
    monkeypatch.setattr(machine, "_smi", lambda *args: None)
    found = machine.measured()
    assert found["gpus"] is found["holders"] is None
    assert "VRAM" in machine.shortages(found, vram_peak_gb=1)
    assert "VRAM" in machine.shortages(found, reserved=(0, 1), default_floor=False)
    assert "VRAM" not in machine.shortages(found)
    assert "RAM" in machine.shortages({}, ram_peak_gb=1)


def test_peak_and_remaining_reservations_on_every_pool():
    found = {"ram": [16, 40], "gpus": [{"total": 10240, "used": 2048}, {"total": 5120, "used": 1024}]}
    limits = dict(ram_gb=18, ram_peak_gb=13, vram_peak_gb=2)
    assert not machine.shortages(found, (5, 1), **limits)
    assert machine.shortages(found, (5.1, 1), **limits).keys() == {"RAM"}
    assert machine.shortages(found, (5, 1.1), **limits).keys() == {"VRAM"}
    assert machine.shortages(found, (6.1, 1), default_floor=False, **limits).keys() == {"RAM"}


def test_cpu_slots_use_cores_independently_of_load_and_logical_threads(monkeypatch):
    monkeypatch.delenv("WIKI_AGENT_LOAD_FILE", raising=False)
    monkeypatch.setattr(machine, "size", lambda: {"cpu": {"cores": 6, "threads": 12}})
    assert machine.cpu_slots() == 6
    monkeypatch.setattr(machine, "size", lambda: {})
    assert machine.cpu_slots() == 1


def test_a_real_sample_has_every_part_and_a_holder_list_only_with_its_adapters():
    found = machine.measured()
    assert set(found) == {"at", "cpu", "ram", "gpus", "holders"}
    assert found["gpus"] is not None or found["holders"] is None
