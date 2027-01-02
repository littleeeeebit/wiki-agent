"""Bound automatic repair and design detours without changing quality or authorization limits."""

import re
import time

from . import oneshot_convergence_pause as pause
from . import oneshot_convergence_progress as progress

NO_COMMIT_STALL_LIMIT = progress.NO_COMMIT_STALL_LIMIT
MAX_STALLED_CYCLES = progress.MAX_STALLED_CYCLES
MAX_NO_PROGRESS_TURNS = progress.MAX_NO_PROGRESS_TURNS
FAILURE_WINDOW = progress.FAILURE_WINDOW
MAX_CONVERGENCE_RESEARCH = progress.MAX_CONVERGENCE_RESEARCH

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
    return _window(now, [*used, milestone], o)


def _window(now, milestones, o=None):
    fields = progress.clear_progress()
    if o is not None:
        # Preserve the sparse shape of old records until their first repair.
        fields = {k: v for k, v in fields.items() if k == "stalled_cycles" or k in o}
    return {"slice_started_at": time.time() if now is None else now, "slice_paused_at": None,
            "slice_paused_s": 0, **fields, "convergence_milestones": milestones}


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
    return {**_window(now, []), "convergence_research_runs": 0}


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
            "hard_budget_s": HARD_BUDGET_S if o.get("hard_budget_s") is None else o["hard_budget_s"],
            "stalled_cycles": int(o.get("stalled_cycles") or 0)}


def progress_budget(o, now=None, *, repo="", lane=None):
    fields = {k: o.get(k, v) for k, v in progress.clear_progress().items()}
    return {**fields, **budget(o, now, repo=repo, lane=lane),
            "convergence_research_runs": int(o.get("convergence_research_runs") or 0)}


def enforce_deadline(o):
    return bool(o.get("hard_budget_s") is not None or o.get("enforce_wall_clock"))


def wall_expired(o):
    if not enforce_deadline(o):
        return False
    b = budget(o)
    return b["elapsed_s"] >= b["hard_budget_s"]


def exhausted(o):
    return progress.exhausted(o) or wall_expired(o)


def directive(o):
    b = budget(o)
    if b["elapsed_s"] < b["soft_budget_s"] and b["stalled_cycles"] < 2 and int(o.get("no_progress_turns") or 0) < 4:
        return ""
    limit = f", hard limit {b['hard_budget_s']}s" if enforce_deadline(o) else ""
    return (f"\nMinimal convergence ({b['elapsed_s']}s active{limit}). "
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
    card = {"title": "Root-Cause Escalation Card", **progress_budget(o), "head": o.get("built_head"),
            "best_head": (o.get("best_measured") or {}).get("head"),
            "failed_hypotheses": list(dict.fromkeys(str(x)[:180] for x in (reason, *reversed(failed)) if x))[:5],
            "regressed_invariants": list(dict.fromkeys(lost))[:10], "artifacts": artifacts,
            "next_decision": "실패 근거를 확인하고 새 수리 방향을 지정하거나 현재 빌드를 중단하세요."}
    lines = [f"수렴 한도 도달 · {card['elapsed_s']}초 · 정체 {card['stalled_cycles']}회 "
             f"· 커밋 없음 {card['no_commit_stalls']}회 · 진척 없음 {card['no_progress_turns']}회"]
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


# The escalation worker supplies the live spec and agent dispatch without importing workers into clock code.
DISPATCH = None


def handoff(repo: str, store, o: dict, *, kind: str, stage: str, why: str, stop: str) -> bool:
    if o.get("fix_merge") or wall_expired(o) or DISPATCH is None:
        return False
    reason = progress.escalation_key(why or kind)
    tier = progress.handoff_tier(o, reason, auto_reviews=automatic_reviews(o), max_auto_reviews=MAX_AUTO_REVIEWS)
    if tier == "owner":
        return False
    detail = (why or kind) + "\n\n" + escalation(o, why)["detail"]
    if tier == "design":
        research = o.get("auto_research") or {}
        if answer := (research.get("rounds") or [{}])[-1].get("word"):
            detail += "\n\nLatest research:\n" + answer
    return DISPATCH(repo, store, tier, kind, stage, detail, stop, reason)


def handoff_or_stop(repo, store, o, *, kind, stage, why, stop):
    if o.get("fix_merge"):
        store.stop("fix-merge", why or escalation(o)["detail"])
    elif not handoff(repo, store, o, kind=kind, stage=stage, why=why, stop=stop):
        store.put(working=None, stopped=escalation(o, why))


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
