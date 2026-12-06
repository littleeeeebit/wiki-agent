"""refactor_api — the HTTP routes of the `[리팩터링]` survey.

The record and its worker are `refactor.py`, the phases `refactor_survey.py`;
this module only validates requests and calls them. Names are reached through
the module, `refactor.launch` and the rest, so what replaces them in a test
replaces them here. Runs of the earlier workflow are listed and read only.
"""

from __future__ import annotations

import re
import secrets
import time
from pathlib import Path

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from agent import deepseek
import improvement

from . import channels, planning, refactor, refactor_run, refactor_survey, runtime, specs, work
from .query import _lock, current_repo, hold

router = APIRouter()


class Role(BaseModel):
    model: str = ""
    effort: str = ""


CODEX_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._\-]{0,63}")


class Roles(BaseModel):
    """Fixed at `[리팩터링 시작]` for every card the survey makes: its rechecks, its work cell, its review cell."""

    survey: Role
    worker: Role
    reviewer: Role


class Start(BaseModel):
    request_id: str
    mode: str
    roles: Roles | None = None


class Pair(BaseModel):
    worker: Role
    reviewer: Role


class CardRoles(Pair):
    """An unstarted card's implementation and review models; its survey model stays."""

    was: Pair   # what the editor opened on: a change made since on another screen is not overwritten


def mine(repo: Path, rid: str) -> dict:
    run = refactor.load(repo.name, rid) if refactor.REQUEST.fullmatch(rid) else None
    if run is None:
        raise HTTPException(404, "그런 리팩터링이 없다")
    return run


@router.get("/api/refactors")
def runs() -> dict:
    repo = current_repo()
    with _lock:
        workers = {rid: w for (name, rid), w in refactor._workers.items() if name == repo.name}
    runs = [{**r, "live": w.live()} if (w := workers.get(r["id"])) else r for r in refactor.listing(repo.name)]
    return {"repo": repo.name, "scope": refactor.scope_of(repo), "runs": runs}


@router.get("/api/refactors/{rid}")
def status(rid: str) -> dict:
    repo = current_repo()
    run = mine(repo, rid)
    with _lock:
        worker = refactor._workers.get((repo.name, rid))
        return {**run, "spent": worker.spent()} if worker else run


def checked(repo: Path, body: Start) -> None:
    if not refactor.REQUEST.fullmatch(body.request_id):
        raise HTTPException(400, "요청 키는 영문·숫자·- 8–64자다")
    if body.mode not in refactor_survey.MODES:
        raise HTTPException(400, f"모드는 {', '.join(refactor_survey.MODES)} 중 하나다")
    if not specs.gate_of(repo):
        raise HTTPException(409, "연결 먼저 — 이 저장소의 `.wiki/adapter.toml` 에 `gate_cmd` 가 없다")


def named(roles: Roles | None) -> Roles:
    """Every role names its model: an empty one would follow whatever the CLI or settings default to then."""

    if roles is None:
        raise HTTPException(400, "조사·구현·리뷰 모델을 모두 골라라")
    for label, role in (("조사", roles.survey), ("구현", roles.worker), ("리뷰", roles.reviewer)):
        runnable(label, role)
    return roles


def runnable(label: str, role: Role) -> Role:
    """One role, named and runnable: `[화면 개선]`'s run takes the same check."""

    # Stored as checked: a padded `codex:` name would pass here and run on Claude.
    role.model, role.effort = model, effort = role.model.strip(), role.effort.strip()
    if not model:
        raise HTTPException(400, f"{label} 모델을 골라라 — 기본 모델로는 시작하지 않는다")
    if channels.checked_agy(model, effort):
        return role
    if not (CODEX_MODEL.fullmatch(model[6:]) if model.startswith("codex:") else channels.CLAUDE_MODEL.fullmatch(model)):
        raise HTTPException(400, f"{label} 모델 이름을 받지 않는다")
    if effort and not planning.EFFORT.fullmatch(effort) or model == deepseek.MODEL and effort not in channels.efforts_of(model):
        raise HTTPException(400, f"{label} 추론 강도를 받지 않는다")
    return role


def pinned(repo: Path, role: dict) -> None:
    """A survey's start or resume: the refactoring conversation, which refines its cards, runs on the
    survey model until the mode changes. Another CLI is a new conversation, as a toolbar change makes one."""

    from . import query

    with _lock:
        if (str(repo), "refactor") in query._busy:
            raise HTTPException(409, "리팩터링 대화의 답변이 끝난 뒤 시작해라 — 대화가 조사 모델로 바뀐다")
        cfg = query.config("refactor", repo.name)
        query.refactor_mode(cfg["repo"], cfg["refactor_mode"], cfg["refactor_generation"], role)
        moved = deepseek.provider(role["model"]) != deepseek.provider(cfg["model"])
        cfg.update(model=role["model"], effort=role["effort"], refactor_pinned=True)
        if moved:
            query.remember("refactor", "context", "CLI 변경", repo=repo)
        key = (str(repo), "refactor")   # this survey's repository, not whatever is selected by now
        chat = query._sessions.pop(key, None) if moved else query._sessions.get(key)
    if chat is not None:
        chat.close() if moved else chat.reconfigure(role["model"], role["effort"])
    work.feed.put({"kind": "sync"})   # the screen locks its toolbar now, not on its next reload


def started(repo: Path, run: dict, pin: bool) -> None:
    """Pin the conversation (`pin`: a survey of the chosen mode, never a recheck) and give the record its
    worker. A start that fails leaves the record stopped, never running with no worker to stop it."""

    try:
        if pin:
            pinned(repo, run["role"])
        refactor.launch(repo, run)
    except BaseException as exc:
        if (repo.name, run["id"]) not in refactor._workers:
            restart = runtime.stopping.is_set()
            refactor.update(repo.name, run["id"], state="stopped",
                            stopped={"reason": "restart" if restart else "start",
                                     "detail": "서버가 다시 시작됐다 — [재개] 로 잇는다" if restart
                                     else str(getattr(exc, "detail", exc)), "ts": time.time()})
        raise


def fixed(spec: dict) -> Roles:
    """A card's roles; a card made before roles were fixed cannot tell which models to run."""

    if not spec["refactor"].get("roles"):
        raise HTTPException(409, "조사·구현·리뷰 모델을 고정하기 전의 명세다 — 모델을 골라 새로 조사해라")
    return Roles.model_validate(spec["refactor"]["roles"])


@router.post("/api/refactors")
def start(body: Start) -> dict:
    """`[리팩터링 시작]`: a read-only survey; no code changes, commits or pull requests."""

    repo = current_repo()
    checked(repo, body)
    return surveyed(repo, body, named(body.roles))


def surveyed(repo: Path, body: Start, roles: Roles, recheck: str | None = None) -> dict:
    """A survey in the focus's current mode; one live survey per repository.
    Starting one retires every stopped older survey, so only the newest resumes,
    and deletes the unstarted cards of older surveys of its mode (`replaced`).
    A `recheck` reads one stale card's pipeline again and leaves the rest alone."""

    from .query import _busy, config

    cfg = config("refactor", repo.name)
    if body.mode != cfg.get("refactor_mode"):
        raise HTTPException(409, "상단에서 고른 모드와 요청 모드가 다르다 — 화면을 새로 고쳐라")
    if recheck is None and (str(repo), "refactor") in _busy:
        raise HTTPException(409, "리팩터링 대화의 답변이 끝난 뒤 시작해라 — 대화가 조사 모델로 바뀐다")
    # A short request from the record to its worker: the project stays put, so the record never outlives its start.
    release = hold(work._busy, _lock, f"{repo}#refactor", "이 저장소의 조사를 시작하는 중이다")
    try:
        with refactor._files:
            found = refactor.listing(repo.name)
            if old := next((r for r in found if r["request_id"] == body.request_id), None):
                return old
            if live := next((r for r in found if r.get("kind") == "survey" and r["state"] == "running"), None):
                raise HTTPException(409, f"이 저장소의 조사 `{live['id']}` 가 돌고 있다 — 끝나거나 멈춘 뒤 시작해라")
            for r in found if recheck is None else ():
                if r.get("kind") == "survey" and r["state"] == "stopped":
                    refactor_survey.removed(repo, r["id"])
                    refactor.update(repo.name, r["id"], state="superseded")
            rid, now = secrets.token_hex(4), time.time()
            run = {"id": rid, "kind": "survey", "repo": repo.name, "mode": body.mode, "scope": refactor.scope_of(repo),
                   "request_id": body.request_id, "role": roles.survey.model_dump(), "roles": roles.model_dump(),
                   "generation": cfg.get("refactor_generation", 0),
                   "spent": {"seconds": 0, "calls": 0, "tokens": 0}, "phase": "baseline", "state": "running",
                   "stopped": None, "models": [], "specs": [], "recheck": recheck, "created": now, "updated": now}
            improvement.atomic(refactor.file_of(repo.name, rid), run)
        if recheck is None:
            replaced(repo, body.mode, rid)
        started(repo, run, recheck is None)
    finally:
        release()
    return refactor.load(repo.name, rid)


def replaced(repo: Path, mode: str, rid: str) -> None:
    """A new survey of `mode` deletes the unstarted cards of every earlier one (user's choice): it reads the
    code again, and two sets of cards for the same debt would both stay startable. A started card goes on."""

    with specs._files:
        for spec in specs.listing(repo.name):
            r = spec.get("refactor") or {}
            if spec["state"] == "정리됨" and r.get("survey") not in (None, rid) and r.get("mode") == mode:
                specs.file_of(repo.name, spec["id"]).unlink(missing_ok=True)
    work.feed.put({"kind": "sync"})


@router.post("/api/refactors/specs/{sid}/roles")
def roles_of(sid: str, body: CardRoles) -> dict:
    """An unstarted card's implementation and review models, chosen again — a quota running low on one
    model (user's choice). Its survey model stays: rechecks and the conversation run on it."""

    repo = current_repo()
    with specs._files:
        spec = specs.load(repo.name, sid)
        if spec is None or not (spec.get("refactor") or {}).get("survey"):
            raise HTTPException(404, "그런 조사 명세가 없다")
        if spec["state"] != "정리됨":
            raise HTTPException(409, "시작한 명세의 모델은 바꾸지 않는다 — 끝까지 같은 모델로 간다")
        was = fixed(spec)
        if body.was.model_dump() != was.model_dump(include={"worker", "reviewer"}):
            raise HTTPException(409, "다른 화면에서 이 명세의 모델을 바꿨다 — 다시 열어 골라라")
        now = named(Roles(survey=was.survey, worker=body.worker, reviewer=body.reviewer)).model_dump()
        spec["refactor"]["roles"] = now
        spec["refactor"].setdefault("role_changes", []).append(
            {"ts": time.time(), "from": {k: was.model_dump()[k] for k in ("worker", "reviewer")},
             "to": {k: now[k] for k in ("worker", "reviewer")}})
        spec.update(cell={**now["worker"], "fast": False}, reviewer=now["reviewer"])
        specs.save(spec)
    work.feed.put({"kind": "sync"})
    return spec


@router.post("/api/refactors/specs/{sid}/recheck")
def recheck(sid: str, body: Start) -> dict:
    """`[다시 확인]`: one pipeline turn on the current commit for a card whose files changed."""

    repo = current_repo()
    checked(repo, body)
    from .query import config

    spec = specs.load(repo.name, sid)
    if spec is None or not (spec.get("refactor") or {}).get("survey") or spec["state"] != "정리됨":
        raise HTTPException(404, "다시 확인할 시작 전 조사 명세가 없다")
    if spec["refactor"]["mode"] != body.mode or \
            spec["source"].get("refactor_generation", 0) != config("refactor", repo.name).get("refactor_generation", 0):
        raise HTTPException(409, "명세 모드가 상단에서 고른 모드와 다르다 — 지금 모드로 다시 조사해라")
    # The card keeps the roles its survey started with, whatever the request carries.
    return surveyed(repo, body, fixed(spec), sid)


class Refreeze(BaseModel):
    head: str
    digest: str


def frozen_card(repo: Path, sid: str) -> dict:
    spec = specs.load(repo.name, sid)
    if spec is None:
        raise HTTPException(404, "그런 명세가 없다")
    return spec


@router.get("/api/refactors/specs/{sid}/frozen")
def frozen_of(sid: str) -> dict:
    """The refreeze card's read: what the frozen characterization tests became since their freeze. It first
    puts back what an interrupted re-freeze left, so the worktree is held for it."""

    repo = current_repo()
    spec = frozen_card(repo, sid)
    release = hold(work._busy, _lock, str(Path(spec.get("worktree") or repo)), "그 작업트리를 다른 요청이 쓰고 있다")
    try:
        return refactor_run.frozen_change(spec)
    finally:
        release()


@router.post("/api/refactors/specs/{sid}/refreeze")
def refreeze(sid: str, body: Refreeze) -> dict:
    """`[고정 테스트 변경 승인]`: the diff the person read, run on the code before the refactoring, frozen at `head`.
    The card's worktree is held meanwhile, so no turn moves the head under it. Held as a turn: the run takes
    minutes and reads only the repository it was given, so a project switch need not wait (ai-coding-wiki #162)."""

    repo = current_repo()
    spec = frozen_card(repo, sid)
    release = hold(work._busy, _lock, str(Path(spec.get("worktree") or repo)), "그 작업트리를 다른 요청이 쓰고 있다",
                   kind="turn")
    try:
        spec = refactor_run.refreeze(repo, spec, body.head, body.digest)
    finally:
        release()
    work.feed.put({"kind": "sync"})
    return spec


@router.get("/api/refactors/specs/{sid}/removals")
def removals_of(sid: str) -> dict:
    """`[테스트 파일 삭제 승인]`: the deleted test files the card's contract does not free, as they were."""

    return refactor_run.removals(frozen_card(current_repo(), sid))


@router.post("/api/refactors/specs/{sid}/removals")
def remove_whole(sid: str, body: Refreeze) -> dict:
    """The person declares the files read at `head` removed whole. The card's worktree is held meanwhile,
    so no turn moves the head under it. A card that approval freed goes on by itself (`specs.resumed`)."""

    repo = current_repo()
    spec = frozen_card(repo, sid)
    release = hold(work._busy, _lock, str(Path(spec.get("worktree") or repo)), "그 작업트리를 다른 요청이 쓰고 있다")
    try:
        spec = refactor_run.approve_removal(spec, body.head, body.digest)
    finally:
        release()
    specs.resumed(spec)
    work.feed.put({"kind": "sync"})
    return spec


@router.get("/api/refactors/specs/{sid}/amendments")
def amendments_of(sid: str) -> dict:
    """`[테스트 계약 변경 승인]`: the existing test files the card changed outside its contract, as diffs."""

    return refactor_run.amendments(frozen_card(current_repo(), sid))


@router.post("/api/refactors/specs/{sid}/amendments")
def amend(sid: str, body: Refreeze) -> dict:
    """The person declares changed definitions and module imports read at `head` in the test contract, by name.
    Held and resumed as `remove_whole` is: a spec-update cannot reach the contract, only this can."""

    repo = current_repo()
    spec = frozen_card(repo, sid)
    release = hold(work._busy, _lock, str(Path(spec.get("worktree") or repo)), "그 작업트리를 다른 요청이 쓰고 있다")
    try:
        spec = refactor_run.approve_amendment(spec, body.head, body.digest)
    finally:
        release()
    specs.resumed(spec)
    work.feed.put({"kind": "sync"})
    return spec


@router.post("/api/refactors/{rid}/cancel")
def cancel(rid: str) -> dict:
    repo = current_repo()
    mine(repo, rid)
    with refactor._launching, _lock:
        w = refactor._workers.get((repo.name, rid))
    if w is not None:
        w.cancel()
    return refactor.load(repo.name, rid)


@router.post("/api/refactors/{rid}/resume")
def resume(rid: str) -> dict:
    """`[재개]` a stopped survey from its phase; what finished is not asked again.
    One that has made no card yet takes the current generation when its mode is
    still chosen: a mode switched away and back retires cards, and it has none."""

    from .query import config

    repo = current_repo()
    run = mine(repo, rid)
    if run["state"] != "stopped":
        raise HTTPException(409, "멈춘 조사만 잇는다")
    if not run.get("roles"):
        raise HTTPException(409, "조사·구현·리뷰 모델을 고정하기 전의 조사다 — 모델을 골라 새로 시작해라")
    release = hold(work._busy, _lock, f"{repo}#refactor", "이 저장소의 조사를 시작하는 중이다")
    try:
        cfg = config("refactor", repo.name)
        if not run.get("recheck") and run["mode"] == cfg.get("refactor_mode") \
                and not any((s.get("refactor") or {}).get("survey") == rid for s in specs.listing(repo.name)):
            run = refactor.update(repo.name, rid, generation=cfg.get("refactor_generation", 0))
        # Its cards will be refined under the current generation: the conversation takes its survey model again.
        started(repo, run, not run.get("recheck") and run.get("generation") == cfg.get("refactor_generation", 0)
                and run["mode"] == cfg.get("refactor_mode"))
    finally:
        release()
    return refactor.load(repo.name, rid)
