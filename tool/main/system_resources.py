"""Host resource status, RAM paging reboot banner, external-app relief, and web-searched optimization API."""

from __future__ import annotations

import json
import time

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

import external_apps
import gpu_queue
import machine
from search import providers

from . import loop

router = APIRouter(prefix="/api/system/resources")
_paging_dismissed_until = 0.0


class CloseRequest(BaseModel):
    incident_id: str = ""
    app_keys: list[str]
    force: bool = False


class DismissRequest(BaseModel):
    incident_id: str


class OptimizeSearch(BaseModel):
    incident_id: str = ""
    workload: str = ""
    resource_kind: str = "vram"
    required_gb: float = 0.0
    capacity_gb: float = 0.0


class OptimizeChoose(BaseModel):
    incident_id: str
    choice_id: str


def _active_grants() -> list[dict]:
    grants_dir = gpu_queue.home() / "grants"
    if not grants_dir.is_dir():
        return []
    rows = []
    for path in sorted(grants_dir.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        owner = data.get("owner") or {}
        req = data.get("request") or {}
        rows.append({
            "ticket": data.get("ticket"),
            "phase": owner.get("phase") or "unknown",
            "repo": owner.get("repo") or "",
            "compute": req.get("compute") or "unknown",
            "ram_peak_gb": req.get("ram_peak_gb") or 0,
            "vram_peak_gb": req.get("vram_peak_gb") or 0,
            "cpu": req.get("cpu") or 0,
        })
    return rows


def _zero_quality_tips(resource_kind: str) -> list[str]:
    tips = [
        "병렬 작업자 수를 1개로 자동 축소해 동시 메모리 사용량을 줄입니다.",
        "유휴 백그라운드 테스트 프로세스를 정리한 뒤 다시 시도합니다.",
    ]
    if resource_kind == "vram":
        tips.append("GPU 메모리 조각화를 줄이는 설정(PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True)을 권장합니다.")
    else:
        tips.append("임시 파일 캐시와 중복 메모리 버퍼를 비워 여유 공간을 확보합니다.")
    return tips


def _web_optimization_choices(workload: str, resource_kind: str) -> list[dict]:
    query = f"{workload} reduce {resource_kind} memory quantization offload".strip()
    sources = []
    try:
        hits = providers.web_search(query, permit=lambda: None) or []
        sources = [{"title": str(h.get("title") or ""), "url": str(h.get("url") or "")}
                   for h in hits[:4] if isinstance(h, dict) and h.get("url")]
    except Exception:  # noqa: BLE001 -- offline or rate-limited search still yields structured options
        sources = []
    return [
        {
            "id": "quantization",
            "title": "모델 경량 압축 (4비트·8비트 양자화)",
            "summary": "가중치 정밀도를 낮춰 같은 모델을 절반 이하 메모리로 실행합니다.",
            "memory_saving": "약 50~70% 절감",
            "quality_impact": "거의 없음~소폭 차이",
            "speed_impact": "비슷하거나 약간 빨라짐",
            "sources": sources[:2],
            "agent_instruction": f"Apply verified {resource_kind}-safe quantization (4-bit/8-bit) for {workload} and verify accuracy.",
        },
        {
            "id": "cpu_offload",
            "title": "GPU·RAM 나눠 쓰기 (단계별 로딩 / CPU 오프로드)",
            "summary": "원본 모델을 바꾸지 않고 필요한 층만 GPU에 올려 실행합니다.",
            "memory_saving": "VRAM 약 60~80% 절감",
            "quality_impact": "품질 손실 없음 (원본 그대로)",
            "speed_impact": "실행 시간 다소 증가",
            "sources": sources[1:3] or sources[:2],
            "agent_instruction": f"Enable sequential CPU offload / layer offloading for {workload} without lowering quality.",
        },
        {
            "id": "smaller_model",
            "title": "같은 계열의 가벼운 모델로 교체",
            "summary": "더 작은 모델 크기로 바꿔 여유 공간 안에서 안정적으로 실행합니다.",
            "memory_saving": "약 50~75% 절감",
            "quality_impact": "모델 크기에 따라 정확도 차이 가능",
            "speed_impact": "실행 속도 크게 향상",
            "sources": sources[2:4] or sources[:2],
            "agent_instruction": f"Switch {workload} to a smaller compatible model variant fitting the host hardware.",
        },
    ]


def _resume_incident_target(incident: dict) -> bool:
    if incident.get("kind") in ("round", "final", "gate") and incident.get("repo") and incident.get("sid"):
        try:
            loop.kick(incident["repo"], incident["sid"])
            return True
        except HTTPException:
            return False
    hook = incident.get("resume_hook")
    if callable(hook):
        hook()
        return True
    return False


@router.get("")
def get_resources() -> dict:
    load = machine.sample()
    paging = machine.PAGING.observe(
        ram=load.get("ram"),
        commit=machine.commit_memory(),
        page_reads=machine.page_reads_per_sec(),
    )
    if time.time() < _paging_dismissed_until:
        paging["recommended"] = False
    return {
        "load": {
            "cpu": load.get("cpu"),
            "ram": load.get("ram"),
            "gpus": load.get("gpus"),
            "at": load.get("at"),
        },
        "paging": paging,
        "grants": _active_grants(),
        "incidents": external_apps.active_incidents(refresh_apps=True),
    }


@router.post("/relief/close")
def relief_close(body: CloseRequest) -> dict:
    result = external_apps.close_app_groups(body.app_keys, force=body.force)
    resumed = False
    remaining_shortfall = 0.0
    if body.incident_id:
        incident = external_apps.INCIDENTS.get(body.incident_id)
        if incident is None:
            raise HTTPException(404, "해당 메모리 부족 안내를 찾을 수 없습니다")
        found = machine.sample(fresh=True)
        res_kind = incident.get("resource_kind") or "ram"
        _, free_gb = external_apps._capacity_and_free(found, res_kind)
        reclaimed = result["reclaimed_vram_gb"] if res_kind == "vram" else result["reclaimed_ram_gb"]
        remaining_shortfall = round(max(0.0, float(incident.get("shortfall_gb") or 0) - reclaimed), 2)
        if free_gb >= float(incident.get("required_gb") or 0) or remaining_shortfall <= 0.05:
            incident["status"] = "resolved"
            incident["resolved_at"] = time.time()
            resumed = _resume_incident_target(incident)
        else:
            incident["shortfall_gb"] = remaining_shortfall
            incident["free_gb"] = free_gb
    return {
        **result,
        "resumed": resumed,
        "remaining_shortfall_gb": remaining_shortfall,
        "apps": external_apps.snapshot_apps(),
    }


@router.post("/relief/dismiss")
def relief_dismiss(body: DismissRequest) -> dict:
    incident = external_apps.INCIDENTS.get(body.incident_id)
    if incident is not None:
        incident["status"] = "dismissed"
        incident["resolved_at"] = time.time()
    return {"ok": True}


@router.post("/paging/dismiss")
def paging_dismiss() -> dict:
    global _paging_dismissed_until
    _paging_dismissed_until = time.time() + 7200.0
    return {"ok": True}


@router.post("/optimize/search")
def optimize_search(body: OptimizeSearch) -> dict:
    incident = external_apps.INCIDENTS.get(body.incident_id) if body.incident_id else None
    workload = body.workload or (incident.get("workload") if incident else "model")
    res_kind = body.resource_kind or (incident.get("resource_kind") if incident else "vram")
    tips = _zero_quality_tips(res_kind)
    choices = _web_optimization_choices(workload, res_kind)
    if incident is not None:
        incident["auto_applied"] = tips
        incident["choices"] = choices
    return {"auto_applied": tips, "choices": choices}


@router.post("/optimize/choose")
def optimize_choose(body: OptimizeChoose) -> dict:
    incident = external_apps.INCIDENTS.get(body.incident_id)
    if incident is None:
        raise HTTPException(404, "해당 최적화 안내를 찾을 수 없습니다")
    choices = incident.get("choices") or []
    chosen = next((c for c in choices if c.get("id") == body.choice_id), None)
    if chosen is None:
        raise HTTPException(400, "선택한 최적화 항목을 찾을 수 없습니다")
    incident["approved_choice"] = chosen
    incident["status"] = "resolved"
    incident["resolved_at"] = time.time()
    resumed = _resume_incident_target(incident)
    return {"ok": True, "choice": chosen, "resumed": resumed}
