"""What the owner holds when a oneshot is stuck (`docs/plans/oneshot/20-owner-unsticks-a-run.md`).

A higher model's proposal to change the design is shown on the stopped run, and `[제안 적용]` sends it as a design
word that always reaches the contract tests (`oneshot_tell.take(contract=True)`); `[재개]` alone would resend the
same build instruction. A running work turn of the run is stopped from the run's own screen, so words said during it
are taken in at once rather than after it.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from . import oneshot, oneshot_spec, oneshot_tell, work

router = APIRouter()

# The proposal is the server's own composition, not the owner's typing: a longer bound than `MAX_TELL`, still one
# the design turn reads whole.
MAX_PROPOSAL = 3 * oneshot_tell.MAX_TELL


def word(spec: dict, value: dict) -> str:
    """The design word a proposal amounts to: its reason, and the items it adds or changes against the task's."""

    done = [x for x in value.get("done") or [] if isinstance(x, str) and x not in (spec.get("done") or [])]
    out = [x for x in value.get("out") or [] if isinstance(x, str) and x not in (spec.get("out") or [])]
    return "\n\n".join(part for part in (
        "상위 모델의 제안 — 구현 에이전트가 막혀 올린 보고에 대한 답이다. 주인이 이 제안을 설계에 넣는다.",
        f"이유: {str(value.get('reason') or '').strip()}",
        "고칠 것:\n" + "\n".join(f"- {x}" for x in done) if done else "",
        "하지 않을 것:\n" + "\n".join(f"- {x}" for x in out) if out else "") if part)


def proposal(spec: dict) -> dict | None:
    """The last escalation's design change the server held for the owner, while the run is stopped on it at a stage
    that takes a design word (`oneshot_tell.OPEN`) and no word was said since."""

    o = spec["oneshot"]
    last = (spec.get("escalations") or [None])[-1]
    answer = (last or {}).get("answer") or {}
    if not o.get("stopped") or o.get("stage") not in oneshot_tell.OPEN or answer.get("kind") != "person" or answer.get("proposed") != "spec-update" \
            or not isinstance(answer.get("value"), dict):
        return None
    if any(w.get("ts", 0) >= last["ts"] for w in o.get("told") or []):   # the owner answered it with a word
        return None
    return {"ts": last["ts"], "text": word(spec, answer["value"]),
            "condition": str((last.get("escalation") or {}).get("condition") or "")}


oneshot_spec.VIEWS.append(lambda spec: {"proposal": proposal(spec)})


class Shown(BaseModel):
    ts: float   # the proposal the owner's screen shows


@router.post("/api/oneshot/spec/{repo}/proposal/apply")
def apply(repo: str, body: Shown) -> dict:
    with oneshot._lock:   # the proposal checked is the proposal sent
        shown = proposal(oneshot_spec.spec_of(repo))
        if shown is None or shown["ts"] != body.ts:
            raise HTTPException(409, "화면의 제안이 지금 것이 아니다 — 새로 읽어라")
        if len(shown["text"]) > MAX_PROPOSAL:
            raise HTTPException(409, f"제안이 {MAX_PROPOSAL}자를 넘는다 — 줄여서 설계 변경으로 보내라")
        return oneshot_tell.take(repo, shown["text"], contract=True)


class Running(BaseModel):
    turn: str   # the work turn the owner's screen shows (`inflight.turn`, a `oneshot_build.Turn`'s token)


@router.post("/api/oneshot/spec/{repo}/stop")
def stop(repo: str, body: Running) -> dict:
    """The run's running work turn ended, as the task window's stop does; its stage stops where `[재개]` resumes it,
    and words waiting are taken in then. Only the turn the screen shows: a later one on the same tree is not it."""

    path = str(oneshot_spec.spec_of(repo).get("worktree") or "")
    run = work._runs.get(path)
    if not path or run is None or run.done or getattr(run, "token", None) != body.turn:
        raise HTTPException(409, "화면의 작업 턴이 지금 도는 턴이 아니다 — 새로 읽어라")
    work.stop(work.Stop(path=path, turn=run.turn))
    return oneshot_spec.view(oneshot_spec.spec_of(repo))
