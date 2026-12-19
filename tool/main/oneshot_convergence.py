"""Bound automatic design detours without changing quality or authorization limits."""

import time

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
