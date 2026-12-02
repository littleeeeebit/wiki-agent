"""Plan 21a (`docs/plans/oneshot/21-switch-models-while-stopped.md`): the owner changes a stopped run's models,
and the next turn of each changed group starts from a handoff the server writes from the run's records, with no
model call. The switch never resumes: `[재개]` does, as on any stop."""

from __future__ import annotations

import time
from types import SimpleNamespace

from fastapi import APIRouter, HTTPException

import setup_chat
from agent import deepseek

from . import channels, oneshot, oneshot_spec

router = APIRouter()
MAX_FINDINGS = 30
MAX_TEXT = 600
ROLE_OF = {"spec": "spec", "build": "build", "review": "review", "critic": "critic"}   # each group's own role


def provider_ready(model: str) -> str:
    """Why `model`'s CLI cannot take a turn, read with no model call; empty when it is logged in. DeepSeek runs on
    the relay's key, not a login."""

    who = deepseek.provider(model)
    if who == "deepseek":
        return ""
    try:
        if setup_chat.logged_in(who):
            return ""
    except Exception as exc:  # noqa: BLE001 -- a CLI missing or broken is a reason, never a pass
        return f"{who} 로그인 상태를 확인하지 못했다 — {exc}"
    return f"{'Claude' if who == 'claude' else 'Codex'} 에 로그인돼 있지 않다 — 다른 모델을 고르거나 로그인한 뒤 다시 하라"


def checked(body: oneshot.Models) -> dict:
    """The owner's models as a run keeps them, each refused with why: the start's and a stopped run's switch."""

    models = {name: {k: v.strip() for k, v in role.items()} for name, role in body.model_dump().items()}
    try:
        if not models["review"]["model"]:   # "the Review Loop's model" is named now, so a later settings change moves nothing
            from . import loop   # it imports `specs`, which imports this module's neighbours
            models["review"] = {"model": loop.review_model(),
                                "effort": models["review"]["effort"] or loop.settings()["review_effort"]}
        for name, role in models.items():
            if role["model"] and not role["model"].startswith("codex:") and not channels.CLAUDE_MODEL.fullmatch(role["model"]):
                raise HTTPException(400, f"{name} 모델 이름을 받지 않는다: {role['model']}")
            if role["effort"] not in channels.efforts_of(role["model"]):   # an unlisted Codex model takes none
                raise HTTPException(400, f"{name} 모델 {role['model'] or '기본'} 이 받지 않는 선택이다: {role['effort'] or '기본'}")
    except HTTPException:
        raise
    except Exception as exc:   # listing Codex's models starts Codex
        raise HTTPException(503, f"모델 목록을 확인하지 못했다 — {exc}") from exc
    if models["critic"]["model"].startswith("codex:"):   # a Codex session refuses images (`ChatSession._say`)
        raise HTTPException(400, "화면 비평은 그림을 읽어야 해서 아직 Claude 모델만 받는다")
    return models


def switchable(o: dict, spec: dict | None = None) -> bool:
    """A run no turn runs in: stopped before its PR, or past it with the work stopped. A deep search running is
    a turn too."""

    if o.get("working") or o.get("inflight") or (o.get("research") or {}).get("state") in ("dossier", "research", "rebut"):
        return False
    if o.get("stopped"):
        return True
    return bool(spec and o.get("stage") == "done" and spec.get("stopped"))


def switch(store: oneshot.Store, body: oneshot.Models, spec_repo: str = "") -> dict:
    models = checked(body)
    with oneshot._lock:
        current = store.get()
        before = current.get("models") or {}
    changed = [g for g in models if models[g] != before.get(g, {"model": "", "effort": ""})]
    if not changed:
        raise HTTPException(400, "바뀐 모델이 없다")
    probe = SimpleNamespace(get=lambda: {"models": models})   # what each changed group's turns will run on
    for group in changed:
        if why := provider_ready(str(oneshot.role_config(ROLE_OF[group], probe).get("model") or "")):
            raise HTTPException(409, why)
    with oneshot._lock:   # read again: a `[재개]` pressed during the login check wins
        current = store.get()
        spec = oneshot_spec.spec_of(spec_repo) if spec_repo else None
        if not switchable(current, spec) or (thread := oneshot._workers.get(store.key)) and thread.is_alive():
            raise HTTPException(409, "멈춘 실행에서만 모델을 바꾼다 — 지금은 턴이 돌고 있다")
        roles = sorted({*((current.get("switched") or {}).get("roles") or []), *changed})
        fields = {"models": models, "switched": {"ts": time.time(), "roles": roles}}
        if spec_repo:   # the work cell and the Review Loop's reviewer follow (`work.session`, `loop.cell`)
            return oneshot_spec.saved(spec_repo, cell={**models["build"], "fast": False}, reviewer=models["review"],
                                      oneshot=fields)["oneshot"]
        return store.put(**fields)


def lead(store: oneshot.Store, role: str) -> str:
    """The handoff before a turn of `role`, when its group's model changed and no turn of that group has gone
    through since; else empty."""

    group = oneshot.GROUPS.get(role, "")
    if group not in ((store.get().get("switched") or {}).get("roles") or []):
        return ""
    return document(store) + "\n\n---\n\n"


def taken(store: oneshot.Store, role: str) -> None:
    """A turn of `role`'s group went through on the new model: it carries the handoff no more."""

    group = oneshot.GROUPS.get(role, "")
    with oneshot._lock:
        switched = store.get().get("switched") or {}
        if group in (switched.get("roles") or []):
            store.put(switched={**switched, "roles": [r for r in switched["roles"] if r != group]})


def cut(text: str) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= MAX_TEXT else text[:MAX_TEXT] + "…"


def document(store: oneshot.Store) -> str:
    """The run as its records hold it, for a model that did not see the turns before: what the owner asked, the
    spec and contract tests, the progress, why it stopped and what is still open."""

    spec = oneshot_spec.spec_of(store.key.removeprefix("spec:")) if store.key.startswith("spec:") else None
    o = spec["oneshot"] if spec else store.get()
    out = ["# You take over this run",
           "The owner changed the model for this part of the run while it was stopped. Another model did the work "
           "before you, in a conversation you do not have. Below is the run's record, written by the server from what "
           "it saved; the task after it is yours. Where the files differ from this summary, the files are right.",
           "", "## What the owner asked for", str(o.get("sentence") or "")]
    if (o.get("intent") or {}).get("restated"):
        out += ["", f"Restated: {o['intent']['restated']}"]
    if spec:
        out += ["", "## The spec", f"Goal: {spec.get('goal') or ''}",
                *(f"- Done when: {d}" for d in spec.get("done") or []), *(f"- Out of scope: {d}" for d in spec.get("out") or [])]
        if o.get("gate"):
            out += ["", "## Contract tests", f"Gate command: `{o['gate']}`", *(f"- `{c}`" for c in o.get("contract") or [])]
        pr = spec.get("pr") or o.get("pr")
        out += ["", "## Progress", f"Stage: `{o.get('stage')}`", *([f"Pull request: #{pr['number']}"] if pr else [])]
    if stopped := o.get("stopped"):
        out += ["", "## Why the run stopped", f"`{stopped.get('reason')}`: {cut(stopped.get('detail'))}"]
    if o.get("broken"):
        out += ["", f"Last broken check: {cut(o['broken'])}"]
    if isinstance(fix := o.get("fix"), dict) and fix.get("findings"):
        out += ["", f"## Findings still to fix — {fix.get('who') or 'open'}",
                *(f"- [{f.get('severity', '')}] {f.get('location') or f.get('screen') or ''}: {cut(f.get('reason') or f.get('text') or f)}"
                  for f in fix["findings"][:MAX_FINDINGS])]
    if (reviews := o.get("reviews")) and reviews[-1].get("findings"):
        last = reviews[-1]
        out += ["", f"## The last review ({len(reviews)} rounds so far): {last.get('verdict', '')}",
                *(f"- [{f.get('severity', '')}] {f.get('location', '')}: {cut(f.get('reason'))}"
                  for f in last["findings"][:MAX_FINDINGS])]
    if rounds := (o.get("research") or {}).get("rounds"):
        out += ["", "## The last deep search's answer", cut(rounds[-1].get("word"))]
    return "\n".join(out)


oneshot_spec.VIEWS.append(lambda spec: {"switchable": switchable(spec["oneshot"], spec)})


@router.post("/api/oneshot/{rid}/models")
def switch_run(rid: str, body: oneshot.Models) -> dict:
    if oneshot.load(rid).get("committed"):   # its turns are the spec's now
        raise HTTPException(409, "저장소를 만든 실행이다 — 명세 화면에서 바꾼다")
    switch(oneshot.run_store(rid), body)
    return oneshot.view(oneshot.load(rid))


@router.post("/api/oneshot/spec/{repo}/models")
def switch_spec(repo: str, body: oneshot.Models) -> dict:
    switch(oneshot_spec.store(repo), body, repo)
    return oneshot_spec.view(oneshot_spec.spec_of(repo))
