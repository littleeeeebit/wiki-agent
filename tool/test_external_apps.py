"""Tests for external app grouping, Korean naming, paging detection, OOM incidents, and `/api/system/resources`."""

from __future__ import annotations

import json
import os
from unittest.mock import patch

from fastapi.testclient import TestClient

import external_apps
import machine
from main import app as main_app
from main import system_resources


def test_group_apps_splits_webview_by_parent_and_protects_system_and_self(tmp_path, monkeypatch):
    monkeypatch.setattr(external_apps, "NAME_CACHE_PATH", tmp_path / "app-name-cache.json")
    procs = [
        {"pid": 100, "ppid": 1, "name": "chrome.exe", "exe": "C:/Chrome/chrome.exe", "ram_bytes": 2 * 2**30},
        {"pid": 101, "ppid": 100, "name": "chrome.exe", "exe": "C:/Chrome/chrome.exe", "ram_bytes": 1 * 2**30},
        {"pid": 200, "ppid": 1, "name": "KakaoTalk.exe", "exe": "C:/Kakao/KakaoTalk.exe", "ram_bytes": 300 * 2**20},
        {"pid": 201, "ppid": 200, "name": "msedgewebview2.exe", "exe": "C:/WV/msedgewebview2.exe", "ram_bytes": 400 * 2**20},
        {"pid": 300, "ppid": 1, "name": "wiki-agent.exe", "exe": "C:/WA/wiki-agent.exe", "ram_bytes": 500 * 2**20},
        {"pid": 301, "ppid": 300, "name": "msedgewebview2.exe", "exe": "C:/WV/msedgewebview2.exe", "ram_bytes": 600 * 2**20},
        {"pid": 400, "ppid": 4, "name": "explorer.exe", "exe": "C:/Windows/explorer.exe", "ram_bytes": 200 * 2**20},
    ]
    vram = {100: 3 * 2**30, 101: 1 * 2**30, 201: 200 * 2**20}
    titles = {100: ["YouTube - Chrome"], 200: ["카카오톡"]}
    rows = external_apps.group_apps(procs, vram, titles, protected_pids={300})
    by_key = {r["app_key"]: r for r in rows}

    assert by_key["chrome.exe"]["display_name"] == "크롬 브라우저"
    assert by_key["chrome.exe"]["process_count"] == 2
    assert by_key["chrome.exe"]["ram_gb"] == 3.0 and by_key["chrome.exe"]["vram_gb"] == 4.0
    assert by_key["chrome.exe"]["protected"] is False

    assert by_key["webview:kakaotalk.exe"]["display_name"] == "카카오톡 (내장 웹 화면)"
    assert by_key["webview:kakaotalk.exe"]["protected"] is False

    assert by_key["webview:wiki-agent.exe"]["protected"] is True
    assert by_key["wiki-agent.exe"]["protected"] is True
    assert by_key["explorer.exe"]["protected"] is True

    # Unprotected heavy apps appear before protected rows.
    first_protected = next(i for i, r in enumerate(rows) if r["protected"])
    assert all(not r["protected"] for r in rows[:first_protected])
    assert rows[0]["app_key"] == "chrome.exe"


def test_friendly_name_uses_cache_and_ai_fallback_once(tmp_path, monkeypatch):
    cache_path = tmp_path / "app-name-cache.json"
    monkeypatch.setattr(external_apps, "NAME_CACHE_PATH", cache_path)
    calls = []

    def lookup(name, path):
        calls.append(name)
        return "테스트 도우미 앱"

    assert external_apps.friendly_name("obscuretool.exe", "", (), ai_lookup=lookup) == "테스트 도우미 앱"
    assert external_apps.friendly_name("obscuretool.exe", "", (), ai_lookup=lookup) == "테스트 도우미 앱"
    assert calls == ["obscuretool.exe"]
    assert json.loads(cache_path.read_text(encoding="utf-8"))["obscuretool.exe"] == "테스트 도우미 앱"


def test_close_app_groups_refuses_protected_groups(monkeypatch):
    fake_apps = [
        {"app_key": "explorer.exe", "display_name": "explorer", "exe_name": "explorer.exe",
         "ram_gb": 0.2, "vram_gb": 0.1, "process_count": 1, "pids": [400], "titles": [], "protected": True},
    ]
    monkeypatch.setattr(external_apps, "snapshot_apps", lambda: fake_apps)
    res = external_apps.close_app_groups(["explorer.exe"], force=True)
    assert res["closed_pids"] == [] and res["still_running"] == []


def test_detect_oom_and_record_incident(monkeypatch):
    cuda = external_apps.detect_oom("torch.OutOfMemoryError: CUDA out of memory. Tried to allocate 4.50 GiB")
    assert cuda == {"resource_kind": "vram", "requested_gb": 4.5}
    ram = external_apps.detect_oom("MemoryError: unable to allocate")
    assert ram == {"resource_kind": "ram", "requested_gb": 0.0}
    assert external_apps.detect_oom("AssertionError: 1 != 2") is None

    monkeypatch.setattr(external_apps.machine, "sample", lambda fresh=False: {
        "ram": [20.0, 64.0], "gpus": [{"uuid": "g0", "name": "RTX", "used": 8000, "total": 10240}], "holders": [],
    })
    monkeypatch.setattr(external_apps, "snapshot_apps", lambda: [
        {"app_key": "chrome.exe", "display_name": "크롬 브라우저", "exe_name": "chrome.exe",
         "ram_gb": 6.0, "vram_gb": 6.5, "process_count": 10, "pids": [1], "titles": [], "protected": False},
    ])
    external_apps.INCIDENTS.clear()
    solvable = external_apps.record_oom_incident(
        repo="moss", workload="moss final", tail="CUDA out of memory. Tried to allocate 4.50 GiB",
    )
    assert solvable is not None and solvable["exceeds_hardware"] is False

    too_big = external_apps.record_oom_incident(
        repo="huge", workload="huge model", tail="CUDA out of memory. Tried to allocate 24.0 GiB",
    )
    assert too_big is not None and too_big["exceeds_hardware"] is True


def test_paging_monitor_requires_sustained_pressure():
    mon = machine.PagingMonitor()
    normal = mon.observe(ram=(16, 64), commit=(20, 80), page_reads=5.0, now=0.0)
    assert normal["recommended"] is False
    # Brief spike must not recommend reboot.
    spike = mon.observe(ram=(60, 64), commit=(72, 80), page_reads=120.0, now=10.0)
    assert spike["recommended"] is False and spike["sustained_seconds"] == 0.0
    # Sustained for 65 seconds triggers non-blocking recommendation.
    later = mon.observe(ram=(60, 64), commit=(72, 80), page_reads=120.0, now=75.0)
    assert later["recommended"] is True and "재시작" in later["reason"]
    # Pressure cleared resets timer.
    recovered = mon.observe(ram=(16, 64), commit=(20, 80), page_reads=2.0, now=80.0)
    assert recovered["recommended"] is False


def test_system_resources_api_relief_paging_and_optimize(monkeypatch):
    external_apps.INCIDENTS.clear()
    monkeypatch.setattr(system_resources, "_paging_dismissed_until", 0.0)
    monkeypatch.setattr(system_resources.machine, "sample", lambda fresh=False: {
        "cpu": 12.0, "ram": [20.0, 64.0], "gpus": [{"uuid": "g0", "name": "RTX", "used": 2000, "total": 10240}],
        "holders": [], "at": 1.0,
    })
    monkeypatch.setattr(system_resources.machine, "commit_memory", lambda: (20.0, 80.0))
    monkeypatch.setattr(system_resources.machine, "page_reads_per_sec", lambda: 1.0)
    monkeypatch.setattr(external_apps, "snapshot_apps", lambda: [
        {"app_key": "chrome.exe", "display_name": "크롬 브라우저", "exe_name": "chrome.exe",
         "ram_gb": 5.0, "vram_gb": 6.0, "process_count": 5, "pids": [999999], "titles": [], "protected": False},
    ])
    resumed_calls = []
    inc = external_apps.record_oom_incident(
        repo="proj", sid="", kind="gate", workload="proj gate", required_gb=6.0, resource_kind="vram",
    )
    inc["resume_hook"] = lambda: resumed_calls.append(1)

    with patch.object(main_app, "app", main_app.app):
        client = TestClient(main_app.app)
        headers = {"Host": "127.0.0.1:8787"}
        got = client.get("/api/system/resources", headers=headers)
        assert got.status_code == 200 and len(got.json()["incidents"]) == 1

        with patch.object(external_apps, "close_app_groups", return_value={
            "closed_pids": [999999], "still_running": [], "needs_force_confirm": False,
            "reclaimed_ram_gb": 5.0, "reclaimed_vram_gb": 6.0,
        }):
            closed = client.post("/api/system/resources/relief/close", headers=headers,
                                 json={"incident_id": inc["id"], "app_keys": ["chrome.exe"], "force": False})
        assert closed.status_code == 200 and closed.json()["resumed"] is True and resumed_calls == [1]

        assert client.post("/api/system/resources/paging/dismiss", headers=headers, json={}).status_code == 200

        inc2 = external_apps.record_oom_incident(
            repo="big", workload="big model", required_gb=24.0, resource_kind="vram",
        )
        with patch.object(system_resources.providers, "web_search", return_value=[
            {"title": "BitsAndBytes 4-bit Guide", "url": "https://example.test/bnb", "snippet": "4-bit"},
        ]):
            searched = client.post("/api/system/resources/optimize/search", headers=headers,
                                   json={"incident_id": inc2["id"]})
        assert searched.status_code == 200
        data = searched.json()
        assert len(data["choices"]) == 3 and data["choices"][0]["sources"][0]["url"] == "https://example.test/bnb"

        chosen = client.post("/api/system/resources/optimize/choose", headers=headers,
                             json={"incident_id": inc2["id"], "choice_id": "cpu_offload"})
        assert chosen.status_code == 200 and chosen.json()["choice"]["id"] == "cpu_offload"
    assert os.name in ("nt", "posix")
