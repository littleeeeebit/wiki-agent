"""Plan 21a (`docs/plans/oneshot/21-switch-models-while-stopped.md`): the owner changes a stopped run's models,
and the next turn of each changed group starts from a handoff the server writes from the run's records, with no
model call. The switch never resumes: `[재개]` does, as on any stop."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
import subprocess
import threading
import time
from types import SimpleNamespace

from fastapi import APIRouter, HTTPException

import setup_chat
from agent import deepseek, model_profiles
from common import errorlog

from . import channels, handoff, omm_header, oneshot, oneshot_screens, oneshot_sheet, oneshot_spec, specs
from .oneshot_files import git

router = APIRouter()
MAX_FINDINGS = 30
MAX_TEXT = 600
MAX_SHEET = 12_000
ROLE_OF = {"spec": "spec", "build": "build", "review": "review", "critic": "critic",   # each group's own role
           "research": "research", "evaluator": "watch"}
LOGIN_TTL = 60   # a `provider` stop's card reads the logins on every poll, the CLIs at most once a minute
_logins: dict[str, tuple[float, bool]] = {}
_login_locks: dict[str, threading.Lock] = {}


def provider_ready(model: str) -> str:
    """Why `model`'s CLI cannot take a turn, read with no model call; empty when it is logged in. DeepSeek runs on
    the relay's key, not a login."""

    if model.startswith("gemini:"):
        import translate
        return "" if translate.setting("GEMINI_API_KEY") else "Gemini API 키가 없다 — GEMINI_API_KEY 를 설정한다"
    who = deepseek.provider(model)
    if who == "deepseek":
        return ""
    if who == "agy":
        from . import onboarding
        try:
            return "" if onboarding.authenticated("agy") else "공식 Antigravity CLI에서 로그인하세요"
        except (OSError, ValueError, subprocess.SubprocessError):
            return "Antigravity CLI 계정 조회 실패 · PC 준비에서 실행 파일과 계정을 확인하세요"
    try:
        if setup_chat.logged_in(who):
            return ""
    except Exception as exc:  # noqa: BLE001 -- a CLI missing or broken is a reason, never a pass
        return f"{who} 로그인 상태를 확인하지 못했다 — {exc}"
    return f"{who} 에 로그인돼 있지 않다 — 다른 모델을 고르거나 로그인한 뒤 다시 하라"


def _selected_models(body: oneshot.Models) -> dict:
    models = {name: {k: v.strip() for k, v in role.items()} for name, role in body.model_dump().items()}
    if not models["spec"]["model"] or not models["build"]["model"]:
        raise HTTPException(400, "명세와 구현 모델을 먼저 선택하세요")
    if not any(models["research"].values()):   # kept only once a lost provider's card set it (plan 21c)
        del models["research"]
    return models


def checked(body: oneshot.Models) -> dict:
    """The owner's models as a run keeps them, each refused with why: the start's and a stopped run's switch."""

    models = _selected_models(body)
    try:
        if not models["review"]["model"]:   # "the Review Loop's model" is named now, so a later settings change moves nothing
            default = oneshot.ROLES["review"]()
            models["review"] = {**default, "effort": models["review"]["effort"] or default["effort"]}
        for name, role in models.items():
            if name == "evaluator" and (not role["model"] or role["model"].startswith("gemini:")):
                if role["model"] and not re.fullmatch(r"gemini:[a-z0-9][a-z0-9._-]{0,63}", role["model"]) \
                        or role["effort"] not in ("", "low", "medium", "high"):
                    raise HTTPException(400, "evaluator Gemini 모델 이름 또는 생각 수준을 받지 않는다")
                continue
            if channels.checked_agy(role["model"], role["effort"]):
                continue
            if role["model"] and not role["model"].startswith("codex:") and not channels.CLAUDE_MODEL.fullmatch(role["model"]):
                raise HTTPException(400, f"{name} 모델 이름을 받지 않는다: {role['model']}")
            if role["effort"] not in channels.efforts_of(role["model"]):   # an unlisted Codex model takes none
                raise HTTPException(400, f"{name} 모델 {role['model'] or '기본'} 이 받지 않는 선택이다: {role['effort'] or '기본'}")
    except HTTPException:
        raise
    except Exception as exc:   # listing Codex's models starts Codex
        raise HTTPException(503, f"모델 목록을 확인하지 못했다 — {exc}") from exc
    return models


def ending(key: str, spec: dict | None = None) -> bool:
    """A turn the record's marks do not show: a live worker of the run or of its deep search (started before its
    state moves, or still ending after it saved a stop), or a turn holding the spec's worktree (the owner's own,
    `work.chat`). Only its end clears it, so the screen reads again while it lasts."""

    from . import work   # it imports this module's neighbours
    prefix = f"research:{spec['repo']}:" if spec else None
    keys = (key, *([f"research:{spec['repo']}"] if spec else []),
            *([k for k in oneshot._workers if k.startswith(prefix)] if prefix else []))
    if any((t := oneshot._workers.get(k)) is not None and t.is_alive() for k in keys):
        return True
    if not (spec and spec.get("worktree")):
        return False
    # The same directory however a holder spelled it (the worktree picker resolves, the bootstrap builds).
    # ponytail: read without the worktree lock, whose waiters take the spec lock this save holds; a turn starting
    # in the instant between this read and the save runs on the models it read, and the next turn on the new ones.
    tree = same(spec["worktree"])
    return any(same(k) == tree for k in list(work._busy))


def same(path: str) -> str:
    return os.path.normcase(os.path.realpath(path))


def stopped(o: dict, spec: dict | None = None) -> bool:
    """Stopped as the switch reads it: the run's own stop, or past the PR the Review Loop's on the spec."""

    return bool(o.get("stopped") or spec and o.get("stage") == "done" and spec.get("stopped"))


def state(o: dict, key: str, spec: dict | None = None) -> dict:
    """What a view carries, from one read of what runs: whether the switch is open, and `ending` — stopped with a
    turn still ending, so the screen reads again until the switch opens."""

    if spec and o.get("active_slice"):
        key = f"{key}:{o['active_slice']}"
    busy = ending(key, spec)
    return {"switchable": switchable(o, key, spec, busy), "ending": busy and stopped(o, spec), "lost": lost(o, spec)}


def logged_in(who: str) -> bool:
    """`setup_chat.logged_in`, the switch's own check, read again at most once in `LOGIN_TTL`; a CLI that cannot
    say counts as logged out."""

    with _login_locks.setdefault(who, threading.Lock()):   # views read at once wait on one check per provider
        at, ok = _logins.get(who, (float("-inf"), False))
        if time.monotonic() - at > LOGIN_TTL:
            try:
                if who == "gemini":
                    import translate
                    ok = bool(translate.setting("GEMINI_API_KEY"))
                elif who == "agy":
                    from . import onboarding
                    ok = bool(onboarding.authenticated("agy"))
                else:
                    ok = bool(setup_chat.logged_in(who))
            except Exception:  # noqa: BLE001 -- a CLI missing or broken offers nothing
                ok = False
            _logins[who] = (time.monotonic(), ok)
        return ok


def default_of(who: str) -> str:
    """The model a role moved to `who` is offered: Claude's strongest, Codex's default, or Antigravity's first."""

    if who == "claude":
        return "opus"
    if who == "gemini":
        return "gemini:gemini-4-hydrogen"
    if who == "agy":
        return channels.antigravity_cli.models()[0]["id"]
    from . import loop   # it imports `specs`, which imports this module's neighbours
    return loop.review_model("")


def lost(o: dict, spec: dict | None = None) -> dict | None:
    """A `provider` stop (plan 21c): the provider gone, the run's roles on it (`roles`), and for each a model of a
    provider still logged in (`suggested`, empty when none is). The deep search is among them only when its model is
    on that provider too: its field shows on the card then, and only then."""

    stop = (spec.get("stopped") if spec and o.get("stage") == "done" else None) or o.get("stopped") or {}
    if stop.get("reason") != "provider":
        return None
    gone, probe = stop.get("provider"), SimpleNamespace(get=lambda: o)

    def on_it(role: str) -> bool:
        try:
            model = str(oneshot.role_config(role, probe).get("model") or "")
            return ("gemini" if model.startswith("gemini:") else deepseek.provider(model)) == gone
        except Exception:  # noqa: BLE001 -- the deep search's default is listed by Codex, which may be the one gone
            return role == "research" and gone == "codex"

    from . import onboarding
    candidates = ("claude", "codex", *(["agy"] if onboarding.agy_selected() else []))
    roles = [group for group, role in ROLE_OF.items() if on_it(role)]
    other = next((who for who in candidates if who != gone and logged_in(who)), None)
    if other is None and roles == ["evaluator"] and gone != "gemini" and logged_in("gemini"):
        other = "gemini"
    try:
        model = default_of(other) if other else ""
    except Exception:  # noqa: BLE001 -- no list, no offer: the owner still picks by hand
        model = ""
    return {"provider": gone, "roles": roles, "other": other,
            "suggested": {group: {"model": model, "effort": ""} for group in roles} if model else {}}


def switchable(o: dict, key: str, spec: dict | None = None, busy: bool | None = None) -> bool:
    """A run no turn runs in: stopped before its PR, or past it with the work stopped, and nothing `ending`
    (`busy`, when the caller already read it). The screen and the switch both ask this."""

    if o.get("committed") or (ending(key, spec) if busy is None else busy):   # a committed run's turns are the spec's
        return False
    if o.get("working") or o.get("inflight") or (o.get("research") or {}).get("state") in ("dossier", "research", "rebut"):
        return False
    # A run record whose bootstrap already made the spec: the spec took its models, and `[재개]` only commits,
    # so a switch saved here would be lost. It is made on the spec once the run moves.
    if (o.get("steps") or {}).get("spec"):
        return False
    return stopped(o, spec)


def switch(store: oneshot.Store, body: oneshot.Models, spec_repo: str = "") -> dict:
    models = checked(body)
    with oneshot._lock:
        current = store.get()
        before = current.get("models") or {}
    none = {"model": "", "effort": ""}   # a group a run holds no entry for: a deep search cleared to its settings too
    changed = [g for g in oneshot.Models.model_fields if models.get(g, none) != before.get(g, none)]
    if not changed:
        raise HTTPException(400, "바뀐 모델이 없다")
    probe = SimpleNamespace(get=lambda: {"models": models})   # what each changed group's turns will run on
    for group in changed:
        try:
            model = str(oneshot.role_config(ROLE_OF[group], probe).get("model") or "")
        except Exception as exc:  # noqa: BLE001 -- a model list unread (a cleared deep search's Codex default) is a reason
            raise HTTPException(409, f"{group} 모델을 정하지 못했다 — {exc}") from exc
        if why := provider_ready(model):
            raise HTTPException(409, why)
    # Read again, as one step with the Review Loop's own move of the spec (`loop.kick` holds `specs._files`):
    # a `[재개]` pressed during the login check wins, and so does another switch saved meanwhile.
    with oneshot._lock, specs._files:
        current = store.get()
        if (current.get("models") or {}) != before:
            raise HTTPException(409, "다른 화면에서 모델이 바뀌었다 — 다시 열어 고르라")
        spec = oneshot_spec.spec_of(spec_repo) if spec_repo else None
        if not switchable(current, store.key, spec):
            raise HTTPException(409, "멈춘 실행에서만 모델을 바꾼다 — 지금은 턴이 돌고 있다")
        held = current.get("switched") or {}
        changed = [g for g in changed if g not in ("research", "evaluator")]   # independent evaluations need no handoff
        if current.get("stage") == "done":   # each Review Loop round's instruction is whole: no reviewer handoff
            changed = [g for g in changed if g != "review"]
        roles = sorted({*(held.get("roles") or []), *changed})
        # The stop as it was: `[재개]` clears it before the first turn reads the handoff.
        stop = (spec or {}).get("stopped") if current.get("stage") == "done" else current.get("stopped")
        fields = {"models": models, "switched": {"ts": time.time(), "roles": roles, "stopped": stop},
                  # A design revision runs on the design's author (`oneshot_tell.authored`) and a build's escalation
                  # asks the spec's (`handoff.author_of`): after a spec switch both take the new spec model, while
                  # the recorded `author` stays as written.
                  **({"design_author": None, "spec_switched": {"routed": routed(current, spec)}}
                     if oneshot.GROUPS["design"] in changed else {})}
        if spec_repo:   # the work cell and the Review Loop's reviewer follow (`work.session`, `loop.cell`)
            return oneshot_spec.saved(spec_repo, cell={**models["build"], "fast": False}, reviewer=models["review"],
                                      oneshot=fields)["oneshot"]
        return store.put(**fields)


def routed(o: dict, spec: dict | None) -> bool:
    """Whether a build's escalation had a model to go to before this switch rewrote what that is read from: the
    first switch's answer stands for every later one."""

    if earlier := o.get("spec_switched"):   # `True`, from an earlier build, recorded no route: a recorded author routes
        return isinstance(earlier, dict) and bool(earlier.get("routed"))
    return bool(spec and handoff.written(spec))


def carried(spec: dict, role: str = "build", *, include_omm: bool = True):
    """`(lead, took)` for a work turn of a oneshot spec: the handoff, and what marks it taken once the turn is sent.
    Any other spec carries none."""

    if not spec.get("oneshot"):
        return "", lambda: None
    store = oneshot_spec.store(spec["repo"])
    return lead(store, role, include_omm=include_omm), lambda: taken(store, role)


def lead(store: oneshot.Store, role: str, *, include_omm: bool = True) -> str:
    """The handoff before a turn of `role`, when its group's model changed and no turn of that group has gone
    through since; else empty."""

    group = oneshot.GROUPS.get(role, "")
    if group not in ((store.get().get("switched") or {}).get("roles") or []):
        return ""
    return document(store, include_omm=include_omm) + "\n\n---\n\n"


def taken(store: oneshot.Store, role: str) -> None:
    """A turn of `role`'s group went through on the new model: it carries the handoff no more. Called after the
    turn is sent, so it never raises into the send's cleanup: a save that fails leaves the handoff owed, logged."""

    group = oneshot.GROUPS.get(role, "")
    try:
        with oneshot._lock:
            switched = store.get().get("switched") or {}
            if group in (switched.get("roles") or []):
                store.put(switched={**switched, "roles": [r for r in switched["roles"] if r != group]})
    except Exception as exc:  # noqa: BLE001
        errorlog.record("oneshot-switch-taken", exc, key=store.key, role=role)


def cut(text: str) -> str:
    return clip(" ".join(str(text or "").split()), MAX_TEXT)


def clip(text: str, most: int) -> str:
    text = model_profiles.neutral(text)
    return text if len(text) <= most else text[:most] + "…"


def document(store: oneshot.Store, *, include_omm: bool = True) -> str:
    """The run as its records hold it, for a model that did not see the turns before: what the owner asked, the
    spec and contract tests, the progress, why it stopped and what is still open."""

    spec = oneshot_spec.spec_of(store.key.removeprefix("spec:").split(":", 1)[0]) if store.key.startswith("spec:") else None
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
        # A design or screens still under review are proposals: only what the owner approved (R1 sets
        # `design_head`, R2 `front_head`) is handed over as approved; a proposal is the stop's to redo.
        if o.get("design") and o.get("design_head"):   # as the owner read it on the R1 sheet
            out += [f"Complete approved design at {o['design_head']}: " + ", ".join(oneshot_spec.design_files(o))]
            try:
                if o.get("revision"):
                    out += ["Read the approved files above for details. The imported code is an unverified draft."]
                else:
                    out += ["", "## The approved design", clip(oneshot_sheet.sheet(spec), MAX_SHEET)]
            except Exception:  # noqa: BLE001 -- a sheet this version cannot render: the design stays in the files
                out += ["", "## The approved design", "Read it from the spec record; it could not be rendered here."]
        if o.get("front_head") and (screens := (o.get("front") or {}).get("screens")):
            out += ["", "## The approved screens", *(f"- `{s.get('id')}` {oneshot_screens.place(s)}: {cut(s.get('purpose'))}"
                                                     for s in screens)]
        pr = spec.get("pr") or o.get("pr")
        try:   # the commits are optional context: a gone folder or a slow git leaves them out, never the turn
            done = git(Path(spec["worktree"]), "log", "--oneline", "-30", f"{spec['start_head']}..HEAD", timeout=15) \
                if spec.get("worktree") and spec.get("start_head") else None
        except Exception:  # noqa: BLE001
            done = None
        out += ["", "## Progress", f"Stage now: `{o.get('stage')}`", *([f"Pull request: #{pr['number']}"] if pr else []),
                *(["Commits on the run's branch so far, newest first:", *(f"- {c}" for c in done.stdout.splitlines())]
                  if done is not None and not done.returncode and done.stdout.strip() else []),
                *([f"Build attempts at this stage: {o['attempts']}"] if o.get("attempts") else []),
                *([f"Review rounds so far: {len(o['reviews'])}"] if o.get("reviews") else []),
                *([f"Screen critiques so far: {len(o['critiques'])}"] if o.get("critiques") else []),
                *([f"Measurements so far: {len(o['measures'])}"] if o.get("measures") else [])]
    else:   # before the repository: the run record's own steps
        out += ["", "## Progress", f"Step now: `{o.get('state')}`", f"Restatement confirmed: {bool(o.get('confirmed'))}",
                *([f"Environment card: {json.dumps(o['profile'], ensure_ascii=False)}"] if o.get("profile") else [])]
    stopped = (o.get("switched") or {}).get("stopped") or o.get("stopped") or (spec or {}).get("stopped")
    if stopped:
        out += ["", "## Why the run stopped", f"`{stopped.get('reason')}`: {cut(stopped.get('detail'))}"]
    for key, label in (("measures", "Last measured result"), ("cut_measures", "Last interrupted measurement")):
        if (entries := o.get(key)) and oneshot_spec.exclusions.current(o, entries[-1]):
            m = entries[-1]
            from . import oneshot_measure
            reason = oneshot_measure.failure(m) if m.get("status") == "failed" else (
                m.get("why") or m.get("error") or m.get("notes") or m.get("tail"))
            out += [f"{label} #{m.get('n')} at {m.get('head')}: {m.get('status', 'interrupted')}; "
                    f"episode {m.get('episode') or m.get('from')}; evidence: {(store.folder / 'measure' / str(m.get('folder') or '')).as_posix()}. "
                    f"{cut(reason)}"]
    if spec and (entries := spec.get("escalations")) and oneshot_spec.exclusions.current(o, entries[-1]):
        last = entries[-1]
        out += [f"Last escalation: {cut((last.get('escalation') or {}).get('conflict'))}",
                f"Author's decision: {cut(last.get('answer'))}"]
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
    if (rounds := (o.get("research") or {}).get("rounds")) and oneshot_spec.exclusions.current(o, rounds[-1]):
        out += ["", "## The last deep search's answer", cut(rounds[-1].get("word"))]
    omm_header.append_doc(out, spec, include_omm=include_omm)
    return model_profiles.neutral("\n".join(out))


oneshot_spec.VIEWS.append(lambda spec: state(spec["oneshot"], f"spec:{spec['repo']}", spec))


@router.post("/api/oneshot/{rid}/models")
def switch_run(rid: str, body: oneshot.Models) -> dict:
    if oneshot.load(rid).get("committed"):   # its turns are the spec's now
        raise HTTPException(409, "저장소를 만든 실행이다 — 명세 화면에서 바꾼다")
    switch(oneshot.run_store(rid), body)
    return oneshot.view(oneshot.load(rid))


@router.post("/api/oneshot/spec/{repo}/models")
@oneshot_spec.on_displayed_lane
def switch_spec(repo: str, body: oneshot.Models) -> dict:
    switch(oneshot_spec.store(repo), body, repo)
    return oneshot_spec.view(oneshot_spec.spec_of(repo))
