"""Single source of truth for oneshot stop-reason capabilities and plain-Korean notices.

Pure stdlib leaf module so backend endpoints (`oneshot_spec`, `oneshot_tell`, `oneshot_research`,
`oneshot_build`) and frontend views (`web/src/components/OneshotSpec.tsx`, `OneshotTrack.tsx`)
enforce identical rules for decision-required stops vs. ordinary resumable stops.
"""

from __future__ import annotations

GUIDANCE: dict[str, str] = {
    "proposal_decision": "위 제품 방향 선택 카드에서 원하는 선택지를 먼저 골라 주세요.",
    "fake": "위 가짜 검사 결정 카드에서 '검사 코드 고쳐서 다시 진행' 또는 '이 검사는 정당하니 그대로 유지하고 진행'을 먼저 선택해 주세요.",
    "budget": "위 예상 비용 견적서 카드에서 예산을 먼저 승인하거나 조정을 선택해 주세요.",
    "confirm_requirements": "위 요구사항 변경 확인 카드에서 변경할 항목을 먼저 선택해 주세요.",
    "maintenance": "유지보수 대기 중입니다. 환경 조치를 확인하고 빌드를 재개한 뒤 보내 주세요.",
    "result_kept": "현재 결과로 종료한 실행입니다.",
    "kind": "현재 멈춤 사유에서는 추가 지시를 보낼 수 없습니다.",
    "rekind": "현재 멈춤 사유에서는 추가 지시를 보낼 수 없습니다.",
}

DECISION_REQUIRED_REASONS = frozenset(GUIDANCE)
HARD_STOPS = DECISION_REQUIRED_REASONS
NO_GENERIC_RESUME = (DECISION_REQUIRED_REASONS - frozenset({"maintenance"})) | frozenset({"design_input"})
NO_DESIGN_TELL = DECISION_REQUIRED_REASONS
NO_DEFECT_TELL = DECISION_REQUIRED_REASONS | frozenset({"design_input"})
NO_RESEARCH = DECISION_REQUIRED_REASONS


def reason_of(stopped: dict | None) -> str:
    return str((stopped or {}).get("reason") or "") if isinstance(stopped, dict) else ""


def is_decision_required(stopped: dict | None) -> bool:
    return reason_of(stopped) in DECISION_REQUIRED_REASONS


def can_resume(stopped: dict | None) -> bool:
    return reason_of(stopped) not in NO_GENERIC_RESUME


def can_tell_design(stopped: dict | None) -> bool:
    return reason_of(stopped) not in NO_DESIGN_TELL


def can_tell_defect(stopped: dict | None) -> bool:
    return reason_of(stopped) not in NO_DEFECT_TELL


def can_research(stopped: dict | None) -> bool:
    return reason_of(stopped) not in NO_RESEARCH


def block_message(stopped: dict | None) -> str:
    reason = reason_of(stopped)
    detail = str((stopped or {}).get("detail") or "").strip() if isinstance(stopped, dict) else ""
    notice = GUIDANCE.get(reason, "")
    if reason in ("kind", "rekind", "fake") and detail:
        return f"{detail}\n{notice}" if notice else detail
    if reason == "design_input":
        return "이 결과에서는 구현 결함 보고를 시작할 수 없습니다."
    return notice or detail or "현재 멈춤 상태에서는 이 작업을 진행할 수 없습니다."


def capabilities(stopped: dict | None) -> dict | None:
    if not isinstance(stopped, dict) or not stopped:
        return None
    reason = reason_of(stopped)
    return {
        "reason": reason,
        "can_resume": can_resume(stopped),
        "can_tell_design": can_tell_design(stopped),
        "can_tell_defect": can_tell_defect(stopped),
        "can_research": can_research(stopped),
        "decision_required": is_decision_required(stopped),
        "notice": GUIDANCE.get(reason, ""),
    }


def view_fields(spec: dict) -> dict:
    return {"stop_policy": capabilities((spec.get("oneshot") or {}).get("stopped"))}
