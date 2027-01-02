"""The isolated auto-merge gate for reviewed backend slices — pure checks over the facts the caller read.

`docs/plans/oneshot/26-pipeline-pr-slices.md` ("Isolated auto-merge for reviewed backend slices") is the design.
`oneshot_build.merge_worker` reads the facts (the worktree, GitHub, the merge base, the measurement) under
`oneshot._lock` right before acting and asks `ready` for the verdict; any mismatch is the slice's stop reason with
nothing changed. The merge itself, the ready transition, the main fast-forward and the cleanup live beside it, in
`oneshot_build`'s slice lane. Nothing here imports a run record: no records, no sessions.
"""

from __future__ import annotations


def merge_commit(pr: dict) -> str:
    """The merge commit's oid as `gh pr view --json mergeCommit` gives it, or empty."""

    value = pr.get("mergeCommit")
    return str((value or {}).get("oid") or "") if isinstance(value, dict) else str(value or "")


def authorized(spec: dict, s: dict, *, already_landed: bool = False) -> str:
    """The owner's authorization at R1 for this run only, and a slice sitting in `review`, unstopped, without an
    open conflict."""

    o = spec.get("oneshot") or {}
    am = o.get("auto_merge") or {}
    if not already_landed and (not am or am.get("run") != o.get("run")):
        return "R1 에서 이 실행의 조각 자동 머지를 허가하지 않았다 — 주인이 PR 을 머지한다"
    if s.get("stopped"):
        stopped = s.get("stopped") or {}
        return f"조각이 멈춰 있다 — {stopped.get('detail') or stopped.get('reason')}"
    if s.get("conflicts"):
        return "조각에 주인 결정을 기다리는 충돌이 있다"
    if s.get("status") != "review":
        return f"조각이 리뷰 단계에 있지 않다 — 상태 `{s.get('status')}`"
    return ""


def reviewed(s: dict, head: str) -> str:
    review = s.get("review") or {}
    if review.get("verdict") != "approve" or review.get("head") != head:
        return "백엔드 리뷰가 이 HEAD 를 승인하지 않았다"
    return ""


def identity(s: dict, head: str, facts: dict) -> str:
    """Exact identity: the clean tree at that head, the PR record and GitHub's own head and base, not a draft."""

    if facts.get("moved"):
        return f"작업트리가 리뷰한 HEAD 와 다르다 — {facts['moved']}"
    if facts.get("already_landed"):
        return ""
    pr = s.get("pr") or {}
    n = pr.get("number")
    if not n:
        return "조각의 PR 기록이 없다"
    if pr.get("head") != head or pr.get("base") != "main":
        return f"PR 기록의 HEAD·base 가 다르다 — `{str(pr.get('head'))[:12]}` → `{pr.get('base')}`"
    gh = facts.get("gh") or {}
    if gh.get("error"):
        return gh["error"]
    if gh.get("headRefOid") != head or gh.get("baseRefName") != "main":
        return (f"GitHub 의 PR #{n} 이 리뷰한 HEAD·base 와 다르다 — "
                f"`{str(gh.get('headRefOid'))[:12]}` → `{gh.get('baseRefName')}`")
    if facts.get("draft"):
        return f"PR #{n} 이 아직 초안이다 — 리뷰의 승인이 초안을 푼다"
    return ""


def needs_full_gate(o: dict, candidate: str) -> bool:
    """Read the slice's evidence before the lane view projects it to just the command."""
    gate = o.get("gate")
    if o.get("review_head") or not gate or o.get("full_gate_head") == candidate:
        return False
    return not (isinstance(gate, dict) and gate.get("head") == candidate
                and gate.get("passed") is True and gate.get("tier") != "fast")


def gated(s: dict, head: str, facts: dict) -> str:
    """The scoped gate passed on that head with the slice's pinned cases and the main regression checks, the
    slice's smoke stages ran there, and — when the slice measures — the owner approved a measurement of that head."""

    if s.get("review_head"):
        return "리뷰용 검사 뒤 전체 게이트를 통과해야 한다"
    gate = s.get("gate") if isinstance(s.get("gate"), dict) else {}
    if gate.get("head") != head or gate.get("passed") is not True or gate.get("tier") == "fast":
        return "이 HEAD 의 게이트 통과 기록이 없다"
    reg = s.get("regression") or {}
    if reg.get("head") != head or not reg.get("ok"):
        return "이 HEAD 에서 머지된 조각의 회귀 검사 통과 기록이 없다"
    smoke = s.get("smoke") or {}
    stages = [str(x) for x in ((s.get("verify") or {}).get("smoke") or [])]
    if smoke.get("head") != head or not set(stages) <= set(smoke.get("stages") or []):
        return "이 HEAD 에서 조각의 스모크 단계가 통과하지 않았다"
    if facts.get("verifying") and not facts.get("measured"):
        return "이 HEAD 의 실측을 주인이 승인하지 않았다"
    return ""


def ready(spec: dict, s: dict, facts: dict) -> str:
    """Why this slice may not auto-merge now, or empty when every condition holds.

    `facts`: `moved` (why the worktree is not the reviewed head with a clean tree), `gh` (GitHub's head and base
    read, or `{"error"}`), `draft` (its draft flag), `base_now` (the current merge base of `main` and the head),
    `verifying` (this slice measures) and `measured` (its head has an approved measurement)."""

    head = s.get("head") or ""
    if not head:
        return "빌드를 통과한 HEAD 가 없다"
    if facts.get("base_now") != (s.get("base") or ""):
        return f"`main` 이 조각의 기반 `{(s.get('base') or '')[:12]}` 에서 움직였다"
    return authorized(spec, s, already_landed=bool(facts.get("already_landed"))) or reviewed(s, head) \
        or identity(s, head, facts) or gated(s, head, facts)
