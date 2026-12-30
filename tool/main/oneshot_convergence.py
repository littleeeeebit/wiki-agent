"""Bound automatic repair and design detours without changing quality or authorization limits."""

import re
import time

from . import oneshot_convergence_pause as pause

SOFT_BUDGET_S = 35 * 60
HARD_BUDGET_S = 55 * 60


def _paused_at(o):
    paused = o.get("slice_paused_at")
    if paused is None and (stop := o.get("stopped")):
        # A previous server may have recorded the stop without updating the slice clock.
        stamp = stop.get("at", stop.get("ts", o.get("stopped_at")))
        if isinstance(stamp, (int, float)):
            return stamp
    return paused


ALLOWED_MILESTONES = frozenset({"tests_pinned", "gate_passed", "measure_passed"})


def advance_milestone(o: dict, milestone: str, now: float | None = None) -> dict:
    """Grant a fresh repair window only on a new server-verified boundary."""
    used = list(o.get("convergence_milestones") or [])
    if milestone not in ALLOWED_MILESTONES:
        if not re.fullmatch(r"measure_progress:[1-9][0-9]*", milestone):
            raise ValueError(milestone)
        highest = max((int(key.split(":")[1]) for key in used if key.startswith("measure_progress:")), default=0)
        if int(milestone.split(":")[1]) <= highest:
            return {}
    if milestone in used or o.get("auto_repin_context"):
        return {}
    return _window(now, [*used, milestone])


def _window(now, milestones):
    return {"slice_started_at": time.time() if now is None else now, "slice_paused_at": None,
            "slice_paused_s": 0, "stalled_cycles": 0, "convergence_milestones": milestones}


def record_excluded(o, repo, lane=None, now=None):
    since = o.get("slice_started_at")
    delta = pause.consume_excluded_s(repo, lane, since=since or 0.0, now=now)
    if not delta or since is None or _paused_at(o) is not None:
        return {}
    return {"slice_paused_s": o.get("slice_paused_s", 0) + delta}


def clock(o, changes, now=None, *, repo="", lane=None):
    """Accumulate active wall time across worker handoffs. An owner wait consumes no budget."""
    now = time.time() if now is None else now
    excluded = record_excluded(o, repo, lane, now) if repo else {}
    working = changes.get("working", o.get("working"))
    active = (working and not changes.get("stopped", o.get("stopped"))
              and changes.get("stage", o.get("stage")) not in ("merged", "split", "done"))
    if o.get("slice_started_at") is None:
        return {"slice_started_at": now} if active and working in ("tests", "build", "measure", "review") else {}
    paused = _paused_at(o)
    if active and paused is not None:
        return {"slice_paused_at": None, "slice_paused_s": o.get("slice_paused_s", 0) + max(0, now - paused)}
    if not active and o.get("slice_paused_at") is None:
        return {**excluded, "slice_paused_at": now if paused is None else paused}
    return excluded


def reset_budget(now: float | None = None) -> dict:
    """Start a new active-time allowance after an explicit owner decision."""
    return _window(now, [])


def restart(o):
    if (o.get("stopped") or {}).get("reason") != "convergence":
        return {}
    return reset_budget()


def budget(o, now=None, *, repo="", lane=None):
    now = time.time() if now is None else now
    end = _paused_at(o)
    start = o.get("slice_started_at")
    elapsed = (now if end is None else end) - (now if start is None else start) - o.get("slice_paused_s", 0)
    if repo and start is not None and end is None:
        elapsed -= pause.active_excluded_s(repo, lane, now, since=start)
    return {"elapsed_s": max(0, int(elapsed)), "soft_budget_s": o.get("soft_budget_s", SOFT_BUDGET_S),
            "hard_budget_s": o.get("hard_budget_s", HARD_BUDGET_S), "stalled_cycles": o.get("stalled_cycles", 0)}


def exhausted(o):
    b = budget(o)
    return b["stalled_cycles"] >= 3 or b["elapsed_s"] >= b["hard_budget_s"]


def directive(o):
    b = budget(o)
    if b["elapsed_s"] < b["soft_budget_s"]:
        return ""
    return (f"\nMinimal convergence ({b['elapsed_s']}s active, hard limit {b['hard_budget_s']}s). "
            "Close only remaining blockers with the smallest diff. No refactors. Preserve passing invariants.\n")


def escalation(o, reason=""):
    state = o.get("rrsi") or {}
    last = (o.get("measures") or [{}])[-1]
    failed = [h.get("why") for trial in state.get("history", [])[-5:] for h in trial.get("failed_hypotheses", [])]
    failed.extend(p.get("failed_because") for p in state.get("forbidden_paths", [])[-2:])
    failed.extend(f.get("reason") for f in (o.get("reviews") or [{}])[-1].get("findings", [])[:2])
    failed.append(last.get("error"))
    lost = [m for r in state.get("rollbacks", [])[-3:] for m in r["regressed_metrics"]]
    lost.extend(m["id"] for m in last.get("metrics", []) if m.get("id") and m.get("ok") is False
                and not m.get("informational"))
    artifacts = [f"measure/{m['folder']}/report.json" for m in (o.get("measures") or [])[-3:] if m.get("folder")]
    if cut := (o.get("cut_measures") or [{}])[-1].get("folder"):
        artifacts.append(f"measure/{cut}/")
    if not artifacts:
        artifacts = ((state.get("history") or [{}])[-1].get("audit") or {}).get("touched_files", [])[:5]
    card = {"title": "Root-Cause Escalation Card", **budget(o), "head": o.get("built_head"),
            "best_head": (o.get("best_measured") or {}).get("head"),
            "failed_hypotheses": list(dict.fromkeys(str(x)[:180] for x in (reason, *reversed(failed)) if x))[:5],
            "regressed_invariants": list(dict.fromkeys(lost))[:10], "artifacts": artifacts,
            "next_decision": "실패 근거를 확인하고 새 수리 방향을 지정하거나 현재 빌드를 중단하세요."}
    lines = [f"수렴 한도 도달 · {card['elapsed_s']}초 · 정체 {card['stalled_cycles']}회"]
    for title, key in (("실패한 가설", "failed_hypotheses"), ("회귀·미통과 항목", "regressed_invariants"),
                       ("재현 자료", "artifacts")):
        if card[key]:
            lines.append(title + " · " + " / ".join(card[key]))
    detail = "\n".join([*lines, card["next_decision"]])
    return {"reason": "convergence", "detail": detail, "state": o.get("stage"), "card": card}

MAX_AUTO_REVIEWS = 2
PRINCIPLE = ("Do not add rejection or audit rituals that permanently block build -> measure. Never lower quality "
             "criteria or relabel a failure as passed. When a prerequisite is exhausted or terminally closed, "
             "propose an honest route to real measurement (such as approved after_measure assertions in a declared "
             "episode), or request the owner's direction through oneshot-input / a choices question before adding "
             "more tests or guards. Identify the unresolved downstream checks and concrete options.")
INPUT = ("자동 설계 재검토 한도에 도달했습니다. 위 차단 항목의 방향을 선택해 알려 주세요: "
         "선언된 실측 에피소드에서 기존 기준으로 검증하도록 시점을 바꾸기, 필요한 새 입력·승인 제공하기, "
         "또는 종결된 경로를 유지하고 남은 요구사항의 진행 방향 정하기. 실패를 통과로 바꾸지는 않습니다.")


def boundary(o: dict) -> float:
    return max((m.get("ts", 0) for m in o.get("measures") or []), default=0)


def automatic_reviews(o: dict) -> int:
    since = max(boundary(o), max((w.get("ts", 0) for w in o.get("told") or []), default=0))
    # Undated legacy reviews still deduplicate, but cannot be assigned to a measurement/input interval.
    return sum(bool(r.get("review_key")) and r.get("ts", 0) > since for r in o.get("retold") or [])


def context(spec: dict, *, now: float | None = None) -> str:
    o = spec.get("oneshot") or {}
    if not o:
        return ""
    since = boundary(o)
    retold = sum(r.get("ts", since) >= since for r in o.get("retold") or [])
    escalations = sum(e.get("ts", since) >= since for e in spec.get("escalations") or [])
    now = time.time() if now is None else now
    elapsed = f"{max(0, now - since) / 3600:.1f} hours" if since else "no recorded measurement"
    return (f"\nMeasurement progress: {elapsed} since the last measurement; {retold} design rewrites and "
            f"{escalations} escalations since it. Consecutive reviews without measurement or owner input: "
            f"{automatic_reviews(o)}/{MAX_AUTO_REVIEWS}.\n{PRINCIPLE}\n")
