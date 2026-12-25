"""FastAPI endpoint and `VIEWS` hook for the slice-independent cost estimate sheet (`[이대로 적용]`)."""

from __future__ import annotations

import math
import time

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from . import oneshot, oneshot_budget_view, oneshot_spec
from .oneshot_budget_view import (  # noqa: F401 — re-exported for callers/tests
    HINT_LABELS,
    SAVING_HINTS,
    TOLERANCE_USD,
    _load_plan,
    build_view,
    plan_fingerprint,
    problem,
)

router = APIRouter()


def view_of(spec: dict) -> dict:
    bv = oneshot_budget_view.build_view(spec)
    return {"budget": bv} if bv else {}


def approve_for_test(spec: dict, plan: dict, *, extra_usd: float = 100.0) -> dict:
    """Helper for runner unit tests whose fixtures assume an already-approved budget."""
    bv = oneshot_budget_view.build_view(spec, plan)
    if not bv or not bv["categories"]:
        return {}
    budgets = {c["id"]: round(float(c["estimated_usd"]) + extra_usd, 2) for c in bv["categories"]}
    return {
        "approved": {
            "plan_fingerprint": bv["plan_fingerprint"],
            "budgets": budgets,
            "total_usd": round(sum(budgets.values()), 2),
            "ts": time.time(),
        },
        "redesign": None,
    }


def _redesign_prompt(direction: str, target_budgets: dict[str, float], hints: list[str], note: str) -> str:
    hint_lines = [HINT_LABELS[h] for h in hints if h in HINT_LABELS]
    goal = (
        "Lower the evaluation cost to fit inside the owner's reduced budgets by reducing sample counts, "
        "switching to cheaper allowed models, or moving deterministic checks to free automated checks."
        if direction == "lower"
        else "Use the owner's increased budgets to raise evaluation precision (more samples/trials so metrics "
        "converge closer to the true average) while staying within the target budgets."
    )
    budget_lines = "\n".join(f"- `{k}`: ${v:.2f}" for k, v in target_budgets.items())
    parts = [
        "The owner updated the cost estimate sheet and clicked `[이대로 적용]`.",
        f"Direction: {direction} — {goal}",
        "",
        "Target budgets per category:",
        budget_lines,
    ]
    if hint_lines:
        parts.extend(["", "Owner-selected priorities: " + ", ".join(hint_lines)])
    if note:
        parts.extend(["", f"Owner note: {note}"])
    parts.extend([
        "",
        "Update `.wiki/measure.json` accordingly (including optional `estimated_usd`, `estimated_calls`, "
        "`models`, `why`, `positive`, and `negative` fields on `pre_measure` and `episodes` entries so the "
        "updated estimate sheet is accurate and easy to read), commit cleanly, and finish the turn.",
    ])
    return "\n".join(parts)


def _validate_budgets(raw_budgets: dict[str, float], cats: list[dict]) -> dict[str, float]:
    valid_ids = {c["id"] for c in cats}
    out: dict[str, float] = {}
    for c in cats:
        val = raw_budgets.get(c["id"], c["estimated_usd"])
        if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val) or val < 0:
            raise HTTPException(400, f"`{c['label']}` 예산은 0 이상의 숫자여야 합니다.")
        out[c["id"]] = round(float(val), 2)
    if stray := sorted(set(raw_budgets) - valid_ids):
        raise HTTPException(400, f"견적서에 없는 분야입니다: {', '.join(stray)}")
    return out


def _cat_is_top_up_ok(c: dict, val: float) -> bool:
    if val < c["spent_usd"]:
        return False
    app = c.get("approved_usd")
    if c["spent_usd"] > 0 and app is not None and c["spent_usd"] >= float(app) - TOLERANCE_USD:
        return val > c["spent_usd"] + TOLERANCE_USD
    return True


def _is_direct_approve(bv: dict, budgets: dict[str, float], hints: list[str], note: str) -> bool:
    if hints or note:
        return False
    cats = bv["categories"]
    if bv["trigger"] == "budget_exhausted":
        return (
            sum(budgets.values()) > bv["spent_total_usd"] + TOLERANCE_USD
            and all(_cat_is_top_up_ok(c, budgets[c["id"]]) for c in cats)
        )
    return all(abs(budgets[c["id"]] - float(c["estimated_usd"])) <= TOLERANCE_USD for c in cats)


def _unchanged_exhausted(bv: dict, budgets: dict[str, float], hints: list[str], note: str) -> bool:
    if bv["trigger"] != "budget_exhausted" or hints or note:
        return False
    return all(
        abs(budgets[c["id"]] - float(c["approved_usd"] if c.get("approved_usd") is not None else c["estimated_usd"]))
        <= TOLERANCE_USD
        for c in bv["categories"]
    )


def _is_lowered(bv: dict, budgets: dict[str, float], submitted_total: float, hints: list[str]) -> bool:
    return (
        submitted_total < bv["estimated_total_usd"] - TOLERANCE_USD
        or any(budgets[c["id"]] < c["estimated_usd"] - TOLERANCE_USD for c in bv["categories"])
        or bool(set(hints) & SAVING_HINTS)
    )


class BudgetApply(BaseModel):
    plan_fingerprint: str
    budgets: dict[str, float]
    hints: list[str] = []
    note: str = ""


def _apply_context(repo: str, body: BudgetApply) -> tuple[dict, dict, list[str], str, dict[str, float]]:
    spec = oneshot_spec.spec_of(repo)
    if spec["oneshot"].get("working"):
        raise HTTPException(409, "진행 중인 작업이 끝난 뒤에 견적서를 적용할 수 있습니다.")
    bv = oneshot_budget_view.build_view(spec)
    if not bv:
        raise HTTPException(409, "적용할 평가 계획(`.wiki/measure.json`)이 아직 없습니다.")
    if not bv["categories"]:
        raise HTTPException(409, "이번 조각에는 승인·조정할 유료 평가 항목이 없습니다.")
    if body.plan_fingerprint != bv["plan_fingerprint"]:
        raise HTTPException(409, "평가 계획이 그 사이 바뀌었습니다 — 새로고침해 새 견적서를 확인하세요.")
    hints = [h for h in body.hints if h in HINT_LABELS]
    if len(hints) != len(body.hints):
        raise HTTPException(400, "알 수 없는 방향 선택 항목이 포함되어 있습니다.")
    note = body.note.strip()
    if len(note) > 500:
        raise HTTPException(400, "메모는 500자 이하로 적어 주세요.")
    return spec, bv, hints, note, _validate_budgets(body.budgets, bv["categories"])


@router.post("/api/oneshot/spec/{repo}/budget/apply")
@oneshot_spec.on_displayed_lane
def apply_budget(repo: str, body: BudgetApply) -> dict:
    redesign_prompt = ""
    resume_measure = False
    with oneshot._lock:
        spec, bv, hints, note, budgets = _apply_context(repo, body)
        o = spec["oneshot"]
        submitted_total = round(sum(budgets.values()), 2)
        saved = dict(o.get("budget") or {})
        was_budget_stop = (o.get("stopped") or {}).get("reason") == "budget" and o.get("stage") == "measure"
        if _is_direct_approve(bv, budgets, hints, note):
            fields: dict = {
                "budget": {
                    **saved,
                    "approved": {
                        "plan_fingerprint": bv["plan_fingerprint"],
                        "budgets": budgets,
                        "total_usd": submitted_total,
                        "ts": time.time(),
                    },
                    "redesign": None,
                },
            }
            if (o.get("stopped") or {}).get("reason") == "budget":
                fields["stopped"] = None
            oneshot_spec.saved(repo, oneshot=fields)
            resume_measure = was_budget_stop
        elif _unchanged_exhausted(bv, budgets, hints, note):
            raise HTTPException(400, "소진된 예산을 늘리거나 비용을 줄일 금액·방향을 입력한 뒤 적용해 주세요.")
        else:
            direction = "lower" if _is_lowered(bv, budgets, submitted_total, hints) else "higher"
            oneshot_spec.saved(repo, oneshot={
                "stage": "build",
                "working": "build",
                "stopped": None,
                "budget": {
                    **saved,
                    "redesign": {
                        "status": "running",
                        "direction": direction,
                        "target_budgets": budgets,
                        "target_total_usd": submitted_total,
                        "hints": hints,
                        "note": note,
                        "ts": time.time(),
                    },
                },
            })
            redesign_prompt = _redesign_prompt(direction, budgets, hints, note)
    if redesign_prompt:
        if handler := oneshot_spec.ENTRIES.get("budget_redesign"):
            handler(repo, redesign_prompt)
    elif resume_measure:
        if handler := oneshot_spec.ENTRIES.get("budget_resume"):
            handler(repo)
    return oneshot_spec.view(oneshot_spec.spec_of(repo))


oneshot_spec.VIEWS.append(view_of)
