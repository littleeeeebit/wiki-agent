"""Autonomous conflict arbiter between builder and independent reviewer.

Reuses `oneshot.turned`, `oneshot_review.holding`/`seen_at`/`rulings`, `handoff._cited_excerpts`,
and `oneshot_rrsi` history so technical mechanism deadlocks resolve deterministically without
interrupting the owner, while genuine product/requirement tradeoffs or post-arbitration recurrences
still escalate cleanly to the human conflict board (`stage="conflict"`).
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from fastapi import HTTPException

from . import handoff, oneshot, oneshot_review, oneshot_rrsi, oneshot_slice, oneshot_spec
from .oneshot_profile import environment
from .query import ROOT

ARBITER_PROMPT = (ROOT / "tool/prompts/oneshot-arbiter.md").read_text(encoding="utf-8")
DECISIONS = ("review", "build", "architect", "escalate_owner")
KEEP_MAP = {"review": "review", "build": "build", "architect": "owner"}
MAX_AREA_ARBITRATIONS = 3
MAX_SLICE_ARBITRATIONS = 8
MAX_OWNER_OPTIONS = 4
ANCHOR_RE = re.compile(r"\b(?:R\d+|M\d+|A\d+|T\d+|X\d+|CAP)\b")


def eligible(o: dict, conflicts: list[dict]) -> bool:
    """Whether `conflicts` should be routed to the autonomous arbiter instead of stopping for the human."""
    if not conflicts:
        return False
    models = o.get("models") or {}
    if not ((models.get("evaluator") or {}).get("model") or (models.get("spec") or {}).get("model")):
        return False
    counts = o.get("arbiter_rounds") or {}
    total = sum(int(v) for v in counts.values() if isinstance(v, int) and v > 0)
    if total >= MAX_SLICE_ARBITRATIONS:
        return False
    return all(int(counts.get(c["key"], 0)) < MAX_AREA_ARBITRATIONS for c in conflicts)


def begin(repo: str) -> None:
    """Start one read-only arbiter worker on the active lane; a shutdown refusal leaves it resumable."""
    try:
        oneshot.start_worker(oneshot_spec.store(repo), "arbiter", arbitrate, (repo,), {})
    except HTTPException:
        head = oneshot_review.head_of(oneshot_spec.spec_of(repo))
        oneshot_spec.store(repo).stop(
            "restart",
            "서버가 꺼지는 중이라 충돌 중재를 시작하지 못했다",
            **({"continue_arbiter": head} if head else {}),
        )


def _rrsi_summary(o: dict) -> list[dict]:
    key = oneshot_rrsi.scope(o, "build")
    history = [r for r in (o.get("rrsi") or {}).get("history", []) if r.get("scope") == key]
    return [
        {
            "round": r.get("round"),
            "method": r.get("method"),
            "head": str(r.get("head") or "")[:12],
            "verdict": r.get("verdict"),
            "summary": r.get("summary") or "",
            "failed": (r.get("evaluation") or {}).get("failed") or [],
            **({"failed_hypotheses": r["failed_hypotheses"]} if r.get("failed_hypotheses") else {}),
            "seconds": r.get("seconds"),
            "tokens": r.get("tokens"),
        }
        for r in history[-6:]
    ]


def arbiter_text(spec: dict, conflicts: list[dict], seen: Path) -> str:
    o = spec["oneshot"]
    reading = oneshot_slice.reading(spec)
    design, reqs, _ = oneshot_review._review_part(spec)
    locs = [str(f.get("location") or "") for c in conflicts for f in c.get("findings") or [] if f.get("location")]
    excerpts = handoff._cited_excerpts(seen, locs)
    trials = _rrsi_summary(reading)
    counts = reading.get("arbiter_rounds") or {}
    rounds_meta = {
        c["key"]: {
            "arbitration_round": int(counts.get(c["key"], 0)) + 1,
            "max_area_arbitrations": MAX_AREA_ARBITRATIONS,
        }
        for c in conflicts
    }
    rearbitrating = any(m["arbitration_round"] >= 2 for m in rounds_meta.values())
    relevant_ids = {str(b) for c in conflicts for f in c.get("findings") or [] for b in f.get("breaks") or []}
    scoped_reqs = [r for r in reqs if str(r.get("id")) in relevant_ids] or reqs
    return (
        f"Arbitrate the unresolved review conflict(s) on HEAD `{oneshot_review.head_of(spec)}`.\n\n"
        f"Arbitration round status:\n```json\n{json.dumps(rounds_meta, ensure_ascii=False)}\n```\n"
        + ("NOTE: One or more areas are in RE-ARBITRATION (round >= 2). Do NOT repeat the prior patch approach. "
           "Explicitly prune the failed pattern in RRSI history, switch to a cleaner structural source of truth "
           "(`architect`), OR if the reviewer is demanding unbounded edge cases outside the approved contract, "
           "settle the boundary decisively with `build` citing exact anchors. Never punt a technical dispute to the human.\n\n"
           if rearbitrating else "\n")
        + f"Contested areas and evidence:\n\n```json\n{json.dumps(conflicts, ensure_ascii=False, indent=2)}\n```\n\n"
        f"Relevant requirements:\n\n```json\n{json.dumps(scoped_reqs, ensure_ascii=False)}\n```\n\n"
        f"Slice design modules and assumptions:\n\n```json\n"
        f"{json.dumps({k: design.get(k) for k in ('modules', 'assumptions', 'outside') if design.get(k)}, ensure_ascii=False)}"
        f"\n```\n\n"
        f"Environment:\n{environment(o)}\n"
        + (f"\nRecent RRSI build trials (do not repeat rejected hypotheses):\n```json\n"
           f"{json.dumps(trials, ensure_ascii=False)}\n```\n" if trials else "")
        + (f"\nEarlier rulings:\n{oneshot_review.rulings_text(reading)}\n"
           if reading.get("rulings") else "")
        + excerpts
        + "\nInspect only what is needed to settle each conflict key objectively. Output one `oneshot-arbiter` block.\n"
    )


def _clean_owner_options(raw_options, key: str) -> list[dict]:
    if not isinstance(raw_options, list):
        return []
    out: list[dict] = []
    for item in raw_options[:MAX_OWNER_OPTIONS]:
        if not isinstance(item, dict):
            continue
        label = str(item.get("label") or "").strip()[:120]
        summary = str(item.get("summary") or "").strip()[:320]
        keep = str(item.get("keep") or "owner").strip()
        note = str(item.get("note") or summary or label).strip()[:oneshot_review.MAX_NOTE]
        if keep not in oneshot_review.KEEPS:
            raise ValueError(f"`{key}` 의 선택지 keep 값은 review, build, owner 중 하나여야 한다")
        if not label or not note:
            continue
        out.append({"label": label, "summary": summary or label, "keep": keep, "note": note})
    return out


def verdict_of(value, conflicts: list[dict], allowed_anchors: set[str]) -> dict:
    if not isinstance(value, dict) or not isinstance(value.get("rulings"), dict):
        raise ValueError("`oneshot-arbiter` 블록은 `rulings` 객체를 담아야 한다")
    raw = value["rulings"]
    expected = {c["key"]: c for c in conflicts}
    if missing := [k for k in expected if k not in raw]:
        raise ValueError(f"빠진 충돌 영역이 있다: {', '.join(missing)}")
    cleaned: dict[str, dict] = {}
    for key, conflict in expected.items():
        entry = raw.get(key)
        if not isinstance(entry, dict):
            raise ValueError(f"`{key}` 판정은 객체여야 한다")
        decision = str(entry.get("decision") or "").strip()
        if decision not in DECISIONS:
            raise ValueError(f"`{key}` 의 decision 은 {', '.join(DECISIONS)} 중 하나여야 한다")
        note = str(entry.get("note") or "").strip()
        if len(note) > oneshot_review.MAX_NOTE:
            raise ValueError(f"`{key}` 의 note 는 {oneshot_review.MAX_NOTE}자까지다")
        verification = [str(v).strip() for v in (entry.get("verification") or []) if isinstance(v, str) and v.strip()][:5]
        alternatives = [str(v).strip() for v in (entry.get("alternatives") or []) if isinstance(v, str) and v.strip()][:3]
        options = _clean_owner_options(entry.get("options"), key) if decision == "escalate_owner" else []
        if decision == "architect" and (not note or not verification):
            raise ValueError(f"`{key}` 의 architect 판정은 구체적인 설계 규칙(note)과 검증 조건(verification)이 필요하다")
        if decision == "escalate_owner":
            if not note:
                raise ValueError(f"`{key}` 의 escalate_owner 판정은 주인에게 넘기는 제품·정책 트레이드오프 사유(note)를 적어야 한다")
            if len(options) < 2:
                raise ValueError(
                    f"`{key}` 의 escalate_owner 판정은 제품 관점의 구체 선택지(options)를 2개 이상 제시해야 한다"
                )
        if decision == "build":
            if any(f.get("severity") == "P0" for f in conflict.get("findings") or []):
                raise ValueError(f"`{key}` 에 P0 발견이 있어 `build` 로 기각할 수 없다")
            cited = set(ANCHOR_RE.findall(note))
            if not note or not cited or (allowed_anchors and not (cited & allowed_anchors)):
                raise ValueError(
                    f"`{key}` 의 `build` 판정은 승인된 요구·설계 번호(예: R1, M1)를 인용해 모순을 입증해야 한다"
                )
        cleaned[key] = {
            "decision": decision, "note": note, "verification": verification,
            "alternatives": alternatives, "options": options,
        }
    return {"rulings": cleaned}


def apply_verdict(repo: str, store, spec: dict, conflicts: list[dict], verdict: dict):
    o = spec["oneshot"]
    reviews = o.get("reviews") or []
    if not reviews:
        return None
    last = reviews[-1]
    rulings = dict(o.get("rulings") or {})
    counts = dict(o.get("arbiter_rounds") or {})
    escalated: list[dict] = []
    for c in conflicts:
        key = c["key"]
        got = verdict["rulings"][key]
        counts[key] = int(counts.get(key, 0)) + 1
        if got["decision"] == "escalate_owner":
            escalated.append({
                **c,
                "arbiter_note": got["note"],
                **({"arbiter_options": got["options"]} if got.get("options") else {}),
            })
            continue
        rulings[key] = {
            "area": c["area"],
            "keep": KEEP_MAP[got["decision"]],
            "note": got["note"],
            "round": len(reviews),
            "by": "arbiter",
            "arbiter_round": counts[key],
            **({"verification": got["verification"]} if got["verification"] else {}),
            **({"alternatives": got["alternatives"]} if got["alternatives"] else {}),
        }
    if escalated:
        oneshot_spec.saved(repo, oneshot={
            "stage": "conflict", "working": None, "rulings": rulings,
            "conflicts": escalated, "arbiter_rounds": counts,
        })
        return None
    updated = {**o, "rulings": rulings}
    left = oneshot_review.blocking(last, updated)
    if left:
        return oneshot_review.to_build(
            repo, updated, reviews, last,
            rulings=rulings, conflicts=None, arbiter_rounds=counts,
        )
    oneshot_spec.saved(repo, oneshot={
        "rulings": rulings, "conflicts": None, "arbiter_rounds": counts,
        "stage": "review", "attempts": 0, "working": "review",
    })
    return lambda: oneshot_review.begin(repo) or True


def retry(repo: str) -> dict:
    """Re-dispatch the autonomous arbiter on an idle conflict board (clearing errors and granting one more round)."""
    with oneshot._lock:
        spec = oneshot_spec.spec_of(repo)
        o = spec["oneshot"]
        oneshot_spec.idle(o, "conflict")
        conflicts = o.get("conflicts") or []
        if not conflicts:
            raise HTTPException(409, "재중재할 충돌이 없다")
        models = o.get("models") or {}
        if not ((models.get("evaluator") or {}).get("model") or (models.get("spec") or {}).get("model")):
            raise HTTPException(409, "자동 중재를 실행할 평가·명세 모델이 설정되어 있지 않다")
        cleaned = [{k: v for k, v in c.items() if k not in ("arbiter_error", "arbiter_options")} for c in conflicts]
        counts = dict(o.get("arbiter_rounds") or {})
        for c in cleaned:
            key = c["key"]
            if int(counts.get(key, 0)) >= MAX_AREA_ARBITRATIONS:
                counts[key] = MAX_AREA_ARBITRATIONS - 1
        oneshot_spec.saved(repo, oneshot={
            "stage": "conflict", "working": "arbiter", "stopped": None,
            "conflicts": cleaned, "arbiter_rounds": counts,
        })
    begin(repo)
    return oneshot_spec.view(oneshot_spec.spec_of(repo))


def arbitrate(repo: str) -> None:
    def body(store, spec, tree):
        o = oneshot_slice.reading(spec)
        conflicts = o.get("conflicts") or []
        if not conflicts:
            return None
        try:
            with oneshot_review.seen_at(spec, store) as seen:
                prompt = arbiter_text(spec, conflicts, seen)
                allowed = oneshot_review.anchors(spec)
                verdict = oneshot.turned(
                    store, "arbiter", ARBITER_PROMPT, prompt, "oneshot-arbiter",
                    lambda value: verdict_of(value, conflicts, allowed), seen,
                )
        except Exception as exc:
            # Never strand a conflict on an arbiter failure: leave the human conflict board usable.
            oneshot_spec.saved(repo, oneshot={
                "stage": "conflict", "working": None,
                "stopped": None,
                "conflicts": [{**c, "arbiter_error": str(exc)[:300]} for c in conflicts],
            })
            return None
        if verdict is None:
            # `oneshot.turned` stopped (e.g. server shutdown -> `continue_arbiter`, or provider error).
            # If stopped for a non-restart reason, leave the conflict board directly usable by the owner.
            stop = (store.get().get("stopped") or {})
            if stop.get("reason") != "restart":
                oneshot_spec.saved(repo, oneshot={"stage": "conflict", "working": None})
            return None
        return lambda: apply_verdict(repo, store, oneshot_spec.spec_of(repo), conflicts, verdict)

    quick = oneshot_slice.reading(oneshot_spec.spec_of(repo)).get("review_head")
    oneshot_review.holding(repo, "충돌 자동 중재", body, passed="review_head" if quick else "built_head")
