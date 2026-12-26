"""Model selection and accounting for UI diagnosis and design turns."""

import time

from fastapi import HTTPException
from pydantic import BaseModel

from . import channels, subagent_tiers
from .channels import Role as Role

provider_ready = None

FAST = {"studio:fanout", "studio:gate-repair", "compose", "compose:consistency-repair", "sync_system",
        "variants", "identity:verify", "asked():repair"}


class Roles(BaseModel):
    main: Role | None = None
    fast: Role | None = None


def roles_of(run: dict) -> dict:
    roles = run.get("roles") or {}
    fast = roles.get("fast") or {}
    return {"main": roles.get("main") or run.get("role", {}), "fast": fast if fast.get("model") else None}


def slot_for(stage: str, *, deep=False, take=False, targets=1, fault=False, attempts=0) -> str:
    if stage == "revise":
        return "main" if deep or take or targets != 1 else "fast"
    if stage == "preview:repair":
        return "main" if fault or attempts else "fast"
    return "fast" if stage in FAST or stage.startswith("variant ") else "main"


def tier_for(slot: str) -> str:
    return subagent_tiers.CATALOG["ui"][slot].tier


def resolve(run: dict, slot: str) -> tuple[str, dict]:
    roles = roles_of(run)
    if slot == "fast" and roles["fast"]:
        return "fast", roles["fast"]
    return "main", roles["main"]


def check_provider_ready(model: str) -> None:
    if provider_ready and (reason := provider_ready(model)):
        raise HTTPException(409, reason)


def _supports_images(model):
    return all(m.get("supports_images") is not False for m in channels.catalog_for(model) if m["id"] == model)


@channels.shared_catalogs()
def validate_roles(main: Role | None, fast: Role | None, *, check_login: bool = True) -> dict:
    if main is None:
        raise HTTPException(400, "진단 모델을 먼저 선택하세요")
    roles = {"main": channels.runnable("메인", main).model_dump()}
    if fast and fast.model.strip():
        roles["fast"] = channels.runnable("보조", fast).model_dump()
    elif fast and fast.effort.strip():
        raise HTTPException(400, "보조 모델을 고르지 않고 추론 강도만 지정할 수 없다")
    checked = set()
    for slot, role in roles.items():
        model = role["model"]
        provider = model.partition(":")[:2]  # Share CLI logins for prefixed models, keep bare names distinct.
        if check_login and provider not in checked:
            check_provider_ready(model)
            checked.add(provider)
        try:
            if role["effort"] not in channels.efforts_of(model):
                raise HTTPException(400, f"{model} 모델에서 지원하지 않는 추론 강도입니다")
            if slot == "fast" and not _supports_images(model):
                raise HTTPException(400, "이미지를 지원하는 보조 모델을 선택하세요")
        except (RuntimeError, OSError, ValueError) as exc:
            raise HTTPException(503, f"모델 목록을 확인하지 못했습니다 — {exc}") from exc
    return roles


def changeable(run: dict, active: bool) -> dict:
    if run.get("oneshot"):
        raise HTTPException(409, "원샷 화면 설계의 모델은 원샷 화면에서 바꾸세요")
    if active or run["state"] not in ("stopped", "waiting", "done"):
        raise HTTPException(409, "실행 중인 진단의 모델은 바꿀 수 없다 — 먼저 멈춘 뒤 바꿔라")
    if (run.get("candidates") or {}).get("adopted"):
        raise HTTPException(409, "이미 적용한 진단의 모델은 바꿀 수 없다")
    return {k: v for k, v in roles_of(run).items() if v}


def changes(run: dict, before: dict, roles: dict, active: bool) -> dict:
    if changeable(run, active) != before:
        raise HTTPException(409, "진단 모델이 이미 변경됐다 — 새로 확인한 뒤 바꿔라")
    if roles == before:
        raise HTTPException(400, "바뀐 모델이 없다")
    entry = {"ts": time.time(), "from": before, "to": roles}
    return dict(role=roles["main"], roles=roles, role_changes=[*run.get("role_changes", []), entry])


def totals(base, delta):
    return {slot: {key: base.get(slot, {}).get(key, 0) + values[key] for key in ("calls", "tokens")}
            for slot, values in delta.items()}
