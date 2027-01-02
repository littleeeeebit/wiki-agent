"""query — ask the wiki, under one of three focuses, and read the grounds.

Finding the answer and saying it simply are separate calls, so they are never
the same turn. Everything that reaches the screen is read by a person and
stays Korean.
"""

from __future__ import annotations

import contextvars
import dataclasses
import datetime as dt
from contextvars import ContextVar
from urllib.parse import quote
import json
import os
import re
import threading
import time
import weakref
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from agent import deepseek, explain, model_profiles
from .agent_session import ChatSession
from common import errorlog
from common.paths import PACKAGED, RAW
from search import refresh
from session_state import run
from wiki import label, match_pages, pages
import decision
import translate

from . import channels, chat_attachments, memory, omm_header, tracing
from . import knowledge
from .knowledge import Run, grounded, prepare
from .search_prompt import SEARCH_NOTE, focus_prompt, search_note  # noqa: F401 -- public prompt API

ROOT = channels.WIKI
LOGS = RAW / "chat"
CORRECTIONS = RAW / "corrections.jsonl"

MAX_REPLAY = 200  # How many past turns the screen restores

router = APIRouter()

_sessions: dict[tuple[str, str], ChatSession] = {}
# Reentrant: a stream's release can run from garbage collection while this
# very thread is inside `with _lock:`, and a plain lock waited on itself.
_lock = threading.RLock()
_busy: dict[tuple[str, str], object] = {}   # `session_key` -> the hold of the answer running in it
_used: dict[tuple[str, str], float] = {}   # `session_key` -> when its conversation was last asked
IDLE_SECONDS = 60 * float(channels.LOCAL.get("idle_minutes", 30))


def close_all() -> None:
    with _lock:
        alive = list(_sessions.values())
        _sessions.clear()
    for chat in alive:
        chat.close()


def _same_or_under(candidate: str | Path, target: Path) -> bool:
    try:
        cand = Path(os.path.normcase(str(Path(candidate).resolve())))
        base = Path(os.path.normcase(str(Path(target).resolve())))
        return cand == base or cand.is_relative_to(base)
    except (OSError, ValueError):
        return False


def forget_repo(path: Path) -> None:
    """Close any chat sessions anchored on or under `path` before deleting it."""
    chats = []
    with _lock:
        for key, chat in list(_sessions.items()):
            if _same_or_under(chat.repo, path):
                chats.append(_sessions.pop(key))
                _used.pop(key, None)
    for chat in chats:
        chat.close()


# Each window names its project with every request (`project`). The
# conversation and the model settings are per project and per focus.
_config: dict[tuple[str, str], dict] = {}
_project: str | None = None


# The project the screen that sent this request is showing (`X-Project`), set
# by `app.only_this_screen` for every route but the switch itself.
claimed: ContextVar[str | None] = ContextVar("claimed", default=None)
# Set for a screen's request, never for a background owner, which must not fall back to another project.
screened: ContextVar[bool] = ContextVar("screened", default=False)


def default() -> str:
    """The project a new window opens on: the last one a window picked (`raw/chat/project.json`)."""

    global _project
    if _project is None:
        path = LOGS / "project.json"
        name = json.loads(path.read_text(encoding="utf-8")) if path.exists() else channels.WIKI.name
        if not isinstance(name, str):
            raise HTTPException(409, "저장된 프로젝트 설정을 읽을 수 없습니다")
        _project = name
    if PACKAGED and channels.repo_for(_project) is None:
        from . import connect
        candidates = [*connect.added_names(), *(p.name for p in (channels.WORKSPACE.iterdir() if channels.WORKSPACE.is_dir() else ())
                                               if (p / ".git").exists())]
        _project = next((name for name in candidates if channels.repo_for(name)), "")
    elif screened.get() and _project != channels.WIKI.name and channels.repo_for(_project) is None:
        _project = channels.WIKI.name   # moved or gone: a fresh screen loads the hub and picks it again
    return _project


def project() -> str:
    """The project of the window that sent this request (`X-Project`); the default for one that names
    none (`/api/channels` before a screen knows its project, a background owner). One selection for
    the server let a second window move the first one's, or be refused with 409."""
    screen = claimed.get()
    if screen is None:
        return default()
    if screen != channels.WIKI.name and channels.repo_for(screen) is None:
        default()   # moved or gone (#264): the screen and a default naming it go back to the hub
        raise HTTPException(409, f"{screen} 저장소를 찾을 수 없다. 프로젝트를 다시 선택하세요",
                            headers={"X-Project-Moved": quote(default())})
    return screen


def current_repo() -> Path:
    repo = channels.repo_for(project())
    if repo is None:
        raise HTTPException(409, "선택한 프로젝트를 찾을 수 없습니다")
    return repo


def session_key(cid: str) -> tuple[str, str]:
    return (str(current_repo()), cid)


def known(cid: str) -> None:
    if cid not in channels.BY_ID:
        raise HTTPException(404, "그런 초점이 없다")


def config(cid: str, name: str | None = None) -> dict:
    """The model settings of a focus in project `name`, the selected one by default."""

    name = name or project()
    key = (name, cid)
    if key not in _config:
        made = {"repo": name}
        saved = refactor_mode(name) if cid == "refactor" else {}
        if saved:   # a survey's cards are startable only under the mode and generation they were made in
            made.update(refactor_mode=saved["mode"], refactor_generation=saved["generation"])
        if saved.get("survey"):   # the conversation that refines its cards runs on the survey model, not the pick
            made.update(model=saved["survey"]["model"], effort=saved["survey"]["effort"], refactor_pinned=True)
        else:
            made.update(picked(name, cid))
        # A setting written while this read waited on the Codex list wins: only an empty key is filled.
        return _config.setdefault(key, made)
    return _config[key]


def _codex_pick(model: str, effort: str, default: str, default_effort: str, explicit: bool) -> tuple[str, str]:
    try:
        listed = channels.codex_models()
    except Exception as exc:
        raise HTTPException(503, "Codex 모델 목록을 확인할 수 없습니다. 설치 명령을 다시 실행하세요.") from exc
    selected = next((m for m in listed if m["id"] == model), None)
    if selected is None and explicit:   # a list that answered without the pick: it is gone, not unreachable
        model, effort = default, default_effort
        selected = next((m for m in listed if m["id"] == model), None) if model.startswith("codex:") else {}
    if selected is None:
        raise HTTPException(503, "기본 Codex 모델을 확인할 수 없습니다. 설치 명령을 다시 실행하세요.")
    if selected and effort not in {e["id"] for e in selected["efforts"]}:
        effort = selected["default_effort"]
    return model, effort


def picked(name: str, cid: str, pick: dict | None = None) -> dict:
    """Resolve a focus pick, dropping delisted Codex models but surfacing lookup failures."""
    channel = channels.get(cid)
    from . import onboarding
    default = (channels.LOCAL.get("model") or "").strip()
    if not default and "claude" in onboarding.selected_safe():
        default = channel.model
    pick = (chosen(name).get(cid) or {}) if pick is None else pick
    model, effort = (pick.get("model") or "").strip() or default, pick.get("effort", channel.effort)
    if model.startswith("agy:"):
        available = channels.agy_models() if onboarding.agy_selected() else []
        ids = [m["id"] for m in available]
        if model in ids:
            return {"model": model, "effort": ""}
        model = default if not default.startswith("agy:") or default in ids else (ids[0] if ids else "")
        effort = "" if model.startswith("agy:") else channel.effort
    if model.startswith("codex:"):
        model, effort = _codex_pick(model, effort, default, channel.effort, bool(pick))
    return {"model": model, "effort": effort}


def chosen(name: str, cid: str = "", pick: dict | None = None, *, strict=False) -> dict:
    """Read the project's choices, atomically updating one first if supplied."""
    file = LOGS / "focus-model" / f"{name}.json"
    try:
        saved = json.loads(file.read_text(encoding="utf-8"))
        if not isinstance(saved, dict):
            raise ValueError("모델 설정 파일 형식이 잘못되었습니다")
    except FileNotFoundError:
        saved = {}
    except (OSError, ValueError):
        if strict:
            raise
        saved = {}
    if pick is not None:   # an empty one takes the focus's pick away
        if pick:
            saved[cid] = pick
        else:
            saved.pop(cid, None)
        file.parent.mkdir(parents=True, exist_ok=True)
        temporary = file.with_suffix(".tmp")
        temporary.write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
        temporary.replace(file)
    return saved


NO_MODEL = "작업 모델을 먼저 선택하세요 — 빈 모델로는 실행하지 않는다"


def work_model(name: str, choice: dict | None = None) -> dict:
    with _lock:
        return chosen(name, "_worker", choice).get("_worker") or {}


def checked_cell(cell: dict) -> dict:
    if not isinstance(cell, dict) or not isinstance(cell.get("model"), str) or not cell["model"].strip():
        raise HTTPException(400, NO_MODEL)
    if not isinstance(cell.get("effort", ""), str):
        raise HTTPException(400, "추론 강도를 확인하세요")
    role = channels.runnable("구현", channels.Role.model_validate(cell))
    fast = cell.get("fast", False)
    if not isinstance(fast, bool):
        raise HTTPException(400, "FAST 설정을 확인하세요")
    return {**role.model_dump(), "fast": fast}


def remember_model(repo: Path, cell: dict) -> None:
    try:
        work_model(repo.name, cell)
    except OSError as exc:  # The turn already owns its hold.
        errorlog.record("work-model", exc, repo=repo.name)


def refactor_mode(name: str, mode: str = "", generation: int = 0, survey: dict | None = None) -> dict:
    """The refactoring mode and generation `name` keeps on disk, and the survey model a survey of that
    generation fixed; given, they are written first, and a new mode clears the survey model."""
    file = LOGS / "refactor-mode" / f"{name}.json"
    if mode:
        file.parent.mkdir(parents=True, exist_ok=True)
        temporary = file.with_suffix(".tmp")
        temporary.write_text(json.dumps({"mode": mode, "generation": generation, **({"survey": survey} if survey
                                                                                    else {})}), encoding="utf-8")
        temporary.replace(file)
    try:
        return json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"mode": "preserve", "generation": 0}


def session(cid: str) -> ChatSession:
    """A focus's live conversation, started if there is none.

    The focus's introduction goes in as a system prompt. Sent as the first
    turn it took two minutes — the model reads the introduction and starts
    going through files — against six seconds for the actual question.

    A dead process is never swapped for a new object. Swapping it throws away
    the `session_id` that object was holding, leaving `--resume` nothing to
    attach to, and the conversation then disappeared quietly on every model or
    effort change. Reviving it is `ensure`'s job. Asking also ends conversations idle past
    `IDLE_SECONDS` (a switch no longer closes them). Each is held while it closes, so a question
    then is refused for that moment and the same object, `session_id` and all, revives after."""

    with _lock:
        key, now = session_key(cid), time.monotonic()
        _used[key] = now
        chat = _sessions.get(key)
        if chat is None:
            cfg = config(cid)
            repo = current_repo()
            tools, system = focus_prompt(cid, repo)
            # The web too: "search deeply" about a model, a library or a paper had nothing to search with.
            sent = chat_attachments.directory(chat_attachments.home(repo, cid), "sent")
            hub = channels.WIKI.resolve() if repo.resolve() != channels.WIKI.resolve() else None
            roots = (sent,) if sent.is_dir() else ()
            if deepseek.provider(cfg["model"]) == "agy":
                roots += chat_attachments.original_roots(repo, repo, channels.MAINTENANCE, channels.WIKI)
            chat = ChatSession(repo, tools=tools, local_reads=True,
                               hub_root=hub, read_roots=roots, model=cfg["model"],
                               system=system + channels.local_read_note(repo),
                               effort=cfg["effort"], choices=cid in ("next", "refactor"))
            # Restarting the server is not clearing the conversation either.
            # A context boundary or an incompatible instruction profile starts a new thread.
            chat.session_id = resumable(recall(cid, include_context=True), deepseek.provider(cfg["model"]), cfg["model"])
            omm_header.mark_due(chat)
            _sessions[key] = chat
        # ponytail: swept when someone asks, after all that can fail here, not on a timer (an unasked server keeps them).
        idle = [k for k, c in _sessions.items() if c.alive and k not in _busy and now - _used.get(k, now) > IDLE_SECONDS]
        stale = [(_sessions[k], hold(_busy, _lock, k, "")) for k in idle]
    for old, release in stale:
        try:
            old.close()
        except Exception as exc:  # noqa: BLE001 — one failed close must not keep the others held
            errorlog.record("query.idle", exc)
        finally:
            release()
    return chat


ASK_FIRST = ("먼저 물어라 — 이 대화에서 아직 선택지를 묻지 않았다. Ask the open decisions (scope, "
             "done conditions, what stays out, approach) as a `choices` block first; emit the spec after the answers.")
WAIT_ANSWER = ("답을 기다린다 — 같은 답에서 물은 결정을 명세가 미리 정했다. Emit the spec only after the person "
               "answers the `choices` block, not in the same answer.")


def author(cfg: dict, meta: dict) -> dict:
    """Record who wrote the card, even if a different model handles later escalations."""
    return {"model": cfg["model"] or str(meta.get("model") or ""), "effort": cfg["effort"]}


def asked_first(cid: str, found: list[dict], model: str) -> list[dict]:
    """Codex's spec waits for the person. One beside a `choices` block decides
    what it asks, so it is held as `WAIT_ANSWER`; the first in a conversation
    that asked nothing comes back once as `ASK_FIRST` — Codex wrote specs on
    choices it made alone, Claude asked. After that a spec goes through, so a
    person who wants no questions is held one turn."""

    from . import specs  # `specs` imports this module

    def asks(block: dict) -> bool:
        if block.get("name") != "choices" or "error" in block:
            return False
        try:
            specs._shape("choices", block.get("value"))
            return True
        except ValueError:
            return False

    if not model.startswith("codex:") or not any(b["name"] == "spec" for b in found):
        return found
    held = [b for b in found if b["name"] != "spec"]
    if any(asks(b) for b in found):
        return held + [{"name": "spec", "error": WAIT_ANSWER}]
    # A recorded `choices` passed `answered`'s shape check; a broken one was recorded as an error.
    prior = [b for r in recall(cid) if r.get("role") == "assistant" for b in r.get("blocks") or []]
    if any(asks(b) or b.get("error") == ASK_FIRST for b in prior):
        return found
    return held + [{"name": "spec", "error": ASK_FIRST}]


def resumable(rows: list[dict], provider: str, model: str | None = None) -> str | None:
    """A saved thread can only resume with its original provider and profile."""

    for row in reversed(rows):
        if row.get("role") == "context":
            return None
        if row.get("session_id"):
            left = deepseek.row_provider(row) or ("claude" if str(row.get("model", "")).startswith("claude-") else "codex")
            previous = row.get("actual_model") or row.get("model") or ""
            if row.get("actual_model"):
                left = deepseek.provider(previous)
            saved = model_profiles.qualified(left, previous)
            if model and model_profiles.resolve(saved).id != model_profiles.resolve(model).id:
                return None
            return row["session_id"] if left == provider else None
    return None


# -- Records ----------------------------------------------------------------
# No database. On a localhost one person uses, there is nothing a line of
# jsonl cannot do.

def remember(cid: str, role: str, text: str, error: str = "", repo: Path | None = None, **extra) -> None:
    """`repo` for a row written outside a request — a spec's result, from a
    turn's thread — which names its repository rather than the selected one."""

    row = {"ts": time.time(), "role": role, "text": text, "repo": str(repo or current_repo()), **extra}
    if error:
        row["error"] = error
    memory.append(LOGS / f"{cid}.jsonl", row)
    # Publish an invalidation, not conversation content. Each client reads
    # its own selected project's record through the existing scope guard.
    from main import work
    work.feed.put({"kind": "conversation", "cid": cid})


def recall(cid: str, legacy: bool = False, include_context: bool = False, whole: bool = False, *, repo: Path | None = None) -> list[dict]:
    """This project's rows since the last clear. A cleared conversation came
    back on the next switch of focus when this read the whole file."""

    path = LOGS / f"{cid}.jsonl"
    if not path.exists():
        return []
    rows, owner = [], str(repo or current_repo())   # once: resolved per row, it was most of a read of a long log
    for row in memory.rows(path):
        if (not row.get("repo")) if legacy else row.get("repo") == owner:
            rows.append(row)
    rows = memory.since_clear(rows)
    if not include_context:
        rows = [r for r in rows if r.get("role") in memory.SAID]
    return rows if whole else rows[-MAX_REPLAY:]   # `whole`: a record that must keep the start (a card's `original`)


def unseen(cid: str) -> list[dict]:
    """The result rows the CLI has not been told: those after the last thing
    said to it. Told once, in front of the next thing said."""

    rows = recall(cid, include_context=True)
    last = max((i for i, r in enumerate(rows) if r.get("role") == "user"), default=-1)
    return [r for r in rows[last + 1:] if r.get("role") == "result"]


def sse(payload: dict) -> str:
    return "data: " + json.dumps(payload, ensure_ascii=False) + "\n\n"


def streaming(events) -> StreamingResponse:
    return StreamingResponse(events, media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


class Held:
    """One hold. `kind` is what a project switch reads: a `turn` — an agent
    turn or a loop — goes on in the repository it took, and a switch does not
    wait for it; a `short` request reads the selected project partway through,
    and a switch waits until it ends."""

    __slots__ = ("kind",)

    def __init__(self, kind: str) -> None:
        self.kind = kind


def hold(busy: dict, lock: threading.Lock, key: str, refused: str, kind: str = "short"):
    """Take `key` for a stream from the moment the request is accepted, or 409.

    Returns the release; call it from the stream's `finally` and pass it to
    `held`. Two ways out, and both are covered. A body that runs releases in
    its `finally`. A body that never starts — the client gone before the first
    byte — runs no `finally`, so the release also rides on the body being
    collected. Taken only inside the body, the key was free between accepting
    and starting, and a project switch or a removal walked through that gap.
    The token makes a second release, or a late one after a new hold, a no-op.
    It rides on the release as `release.held`, so a hold can change its kind.
    """

    with lock:
        if key in busy:
            raise HTTPException(409, refused)
        token = busy[key] = Held(kind)

    def release() -> None:
        with lock:
            if busy.get(key) is token:
                del busy[key]

    release.held = token
    return release


def held(events, release) -> StreamingResponse:
    weakref.finalize(events, release)
    return streaming(events)


# -- API ------------------------------------------------------------------

# What the screen reads while an answer is prepared (stage 7 of `docs/plans/jev/`):
# a line of what ran, like a tool's. The draft itself is never sent.
PROGRESS = {"draft": "답변 · 근거를 종합해 답을 쓴다",
            "attribute": "근거 · 출처를 실행 기록에 남긴다",
            "verify": "검증 · 주장마다 인용과 근거를 대조한다",
            "retrieve": "검증 · 저장소 사실이 필요해 다시 찾는다",
            "repair": "답변 · 초안을 한 번 고쳐 쓴다"}


class Failed(Exception):
    """The host's turn ended without an answer: an error event, or `done` flagged as one."""

    def __init__(self, text: str, meta: dict | None = None):
        super().__init__(text)
        self.meta = meta or {}


def line(cid: str, ev) -> dict | None:
    """What the screen is told of an event that is not the answer, or `None`."""

    # A read session answers every approval itself, with a refusal.
    # The query screen shows that as what it is: a line of what ran.
    if ev.kind == "approval":
        return {"kind": "tool", "text": f"거절 · {ev.text}"}
    if ev.kind == "hook":   # a line of what ran, as the work pane has it
        return {"kind": "tool", "text": f"훅 · {ev.text}"}
    if ev.kind == "compaction":
        if ev.meta.get("phase") == "completed":
            _steer_omm(cid)
        return {"kind": "tool", "text": ev.text, **ev.meta}
    if ev.kind == "context":   # the CLI's conversation could not be resumed
        remember(cid, "context", ev.text)
        return {"kind": "tool", "text": ev.text}
    return None


def _with_omm(cid: str, repo: Path, sent: str, flags: dict, text: str) -> str:
    """Append the `.omm/` header once on structural boundaries without mutating `chat.system`."""
    header = omm_header.take_due(session(cid), repo)
    if not header:
        return sent
    flags.setdefault("said", text)
    return f"{sent}\n\n{header}"


def _steer_omm(cid: str) -> None:
    """Re-anchor `.omm/` after compaction; keep due for the next turn if steering is refused."""
    chat = _sessions.get(session_key(cid))
    if chat is None:
        return
    header = omm_header.take_due(chat, chat.repo)
    if header and not chat.steer("The context was just compacted.\n\n" + header):
        omm_header.mark_due(chat)


def drafting(cid: str, lead: str, spent: dict, halt: threading.Event | None = None):
    """Stream grounded tool events and accumulate cost while withholding the draft."""
    said = [lead]

    def generate(message: str):
        if said:
            message = f"{said.pop()}\n\n{message}"
        for ev in session(cid).say(message, halt):
            if (shown := line(cid, ev)) is not None:
                yield shown
            elif ev.kind == "tool":
                yield {"kind": "tool", "text": ev.text, **ev.meta}
            elif ev.kind == "error":
                yield {**ev.meta, "kind": "usage"}
                raise Failed(ev.text, ev.meta)
            elif ev.kind == "done":
                yield {**ev.meta, "kind": "usage"}   # this turn's model and tokens, for the trace
                if ev.meta.get("error"):
                    raise Failed(ev.text or "완료된 답변이 없습니다", ev.meta)
                for name in ("ms", "cost_usd"):
                    if isinstance(ev.meta.get(name), (int, float)):
                        ev.meta[name] += spent.get(name, 0)
                spent.update(ev.meta)
                return ev.text
        raise Failed("답변 생성이 완료되지 않았습니다")

    return generate


class Say(BaseModel):
    text: str = ""
    propose: bool = False    # `[후보 내기]`: the server gathers the materials
    # The documentation scope retrieval is narrowed to (reliability PR 3). None: every audience, as before.
    audiences: list[Literal["product", "hooks", "jev"]] | None = Field(None, min_length=1)
    kind: Literal["problem", "feature"] | None = None   # the maintenance entrance; the specs it writes carry it


class Config(BaseModel):
    repo: str
    model: str | None = None   # none: the request sets no model (a mode change, a project switch)
    effort: str | None = None
    refactor_mode: Literal["preserve", "simplify", "rework"] | None = None


def requested(model: str, effort: str) -> dict:
    """A model and effort a request sets, checked: 400 for one that cannot run, 503 when the Codex list
    cannot be read."""

    if not model.strip():
        raise HTTPException(400, "모델을 먼저 선택하세요")
    if channels.checked_agy(model, effort):
        return {"model": model, "effort": effort}
    models = channels.MODELS
    if model.startswith("codex:"):
        try:
            models = channels.codex_models()
        except Exception as exc:
            raise HTTPException(503, f"Codex 모델 목록 확인 실패: {exc}") from exc
    selected = next((m for m in models if m["id"] == model), None)
    if selected is None and not model.startswith("codex") and channels.CLAUDE_MODEL.fullmatch(model):
        # Typed in by hand. The list only holds aliases, which already follow
        # the latest model; a name that is not on it goes to `--model` as it
        # is and the CLI says whether it knows it.
        selected = {"id": model}
    if selected is None:
        raise HTTPException(400, "지원하지 않는 모델 선택")
    if effort not in {e["id"] for e in selected.get("efforts", channels.EFFORTS)}:
        raise HTTPException(400, "이 모델이 지원하지 않는 effort")
    return {"model": model, "effort": effort or selected.get("default_effort", "")}


@router.get("/api/options")
def options() -> dict:
    """Everything the screen can choose between."""

    codex, error, pending = channels.codex_models_seen()   # never a wait on Codex (`CodexServer` waits minutes)
    from . import onboarding
    agy, agy_error, agy_pending = channels.agy_catalog.read() if onboarding.agy_selected() else ([], "", False)
    return {"packaged": PACKAGED, "projects": channels.projects(),
            "models": channels.MODELS + codex + (agy or []), "efforts": channels.EFFORTS,
            "agy_error": agy_error, "agy_pending": agy_pending,
            "codex_error": f"Codex 모델 목록을 불러오지 못했습니다: {error}" if error else "", "codex_pending": pending}


@router.get("/api/jev")
def jev_status() -> dict:
    """The Jev settings as this process reads them now: mode, model, whether a
    key exists and where from — and which of this server's choices Jev
    controls, by entry point and operation (stage 8). Sends nothing."""

    from . import decisions  # `decisions` imports this module

    cfg = decision.config(current_repo() if claimed.get() is not None else None)
    return {**cfg.status(), "models": decision.MODELS, "agent_decisions": decisions.coverage(cfg)}


@router.post("/api/jev/probe")
def jev_probe() -> dict:
    """One live request with a synthetic question — the same probe as
    `python tool/jev_probe.py --live`, from inside the server process."""

    return decision.probe(decision.config())


class JevSettings(BaseModel):
    model: str | None = None
    mode: str | None = None          # none: `.env` decides
    disabled_sources: list[str] = []
    limits: dict = {}
    active_projects: list[str] | None = None   # none: the saved canary list stays


@router.post("/api/jev/settings")
def jev_settings(body: JevSettings) -> dict:
    """The app's Jev settings (stage 9): mode, the source families a
    question may search, a question's limits, and the checkouts active mode
    is limited to (stage 10). A new run reads them; a run in flight keeps
    what it started with. The key is not among them."""

    try:
        decision.save(body.model_dump(exclude_none=True))
    except ValueError as exc:
        raise HTTPException(400, f"설정을 저장하지 않았다 — {exc}") from exc
    return jev_status()


# -- Runs (stage 9 of `docs/plans/jev/`) --------------------------------------
#
# A question's run belongs to the repository it ran in: every route reads the
# selected project and answers only for its runs, so knowing a run id is not
# enough to read another project's evidence.

@router.get("/api/knowledge/status")
def knowledge_status() -> dict:
    return knowledge.status(current_repo())


@router.get("/api/knowledge/graph/health")
def knowledge_graph_health() -> dict:
    """The selected repository's knowledge graph, checked as its index holds
    it now (reliability PR 4). Reads: no index is built, nothing extracted,
    no model asked."""

    return knowledge.graph_health(current_repo())


@router.get("/api/knowledge/runs/{run_id}")
def knowledge_run(run_id: str) -> dict:
    """A finished run's summary, each file it cited checked against the file
    now; a live one's stage and last `seq`."""

    repo = current_repo()
    run = knowledge.live(run_id, repo)
    if run is not None:
        return knowledge.standing(run.summary) if run.done else run.brief()
    summary, events = knowledge.stored(run_id, repo)
    if summary is not None:
        return knowledge.standing(summary)
    if events:
        return {"schema_version": knowledge.RUN_SUMMARY, "run_id": run_id, "done": True, "outcome": "interrupted",
                "reason": "server_stopped", "events": len(events)}
    raise HTTPException(404, "이 프로젝트에 그런 실행이 없다")


@router.get("/api/knowledge/runs/{run_id}/events")
def knowledge_events(run_id: str, after: int = -1) -> StreamingResponse:
    """The run's events after `seq` `after`: tailed while it runs, read from
    its trace once it is over. A run the server went down with ends in an
    `interrupted` error."""

    from .work import tail  # `work` imports this module

    repo = current_repo()
    run = knowledge.live(run_id, repo)
    if run is not None:
        return streaming(tail(run, after))
    summary, events = knowledge.stored(run_id, repo)
    if summary is None and not events:
        raise HTTPException(404, "이 프로젝트에 그런 실행이 없다")
    rest = [e for e in events if e.get("seq", -1) > after]
    if summary is None:
        rest.append({"kind": "error", "code": "interrupted", "run_id": run_id,
                     "text": "서버가 내려가며 이 실행이 끊겼다. 다시 물어라"})
    return streaming(iter([sse(e) for e in rest]))


@router.post("/api/knowledge/runs/{run_id}/cancel")
def knowledge_cancel(run_id: str) -> dict:
    """Stop a run through its owner: the run's stop, which retrieval,
    verification and the host's turn all read, and the turn's process."""

    run = knowledge.live(run_id, current_repo())
    if run is None:
        raise HTTPException(404, "이 프로젝트에 도는 그런 실행이 없다")
    # First: a turn not started yet is stopped by this. After the answer is
    # published a stop only cuts the plain explanation (`published`).
    published = not run.stop()
    if not run.done:
        chat = _sessions.get(session_key(run.focus))
        if chat is not None:
            chat.stop(run.cancel)
    return {"ok": True, "done": run.done, "published": published}


def shadow(cid: str, query: str, repo: Path, context: str, cfg: decision.Config,
           audiences: list[str] | None = None) -> None:
    """Shadow mode: Jev decides beside the turn and its dossier is recorded,
    while the turn runs on baseline behaviour and waits for none of it."""

    def record():
        try:
            dossier = prepare(query, repo, context, cfg=cfg, audiences=audiences)
        except Exception as exc:  # noqa: BLE001 — a shadow never touches the turn
            dossier = {"status": "fallback", "trace": [{"fallback": type(exc).__name__}]}
        remember(cid, "retrieval", "Jev shadow decision", repo=repo, dossier=knowledge.scrub(dossier, cfg),
                 shadow=True)

    threading.Thread(target=record, daemon=True).start()


@router.get("/api/channels")
def focuses() -> list[dict]:
    return [] if PACKAGED and not project() else [
        {"id": c.id, "label": c.label, "blurb": c.blurb,
         "live": (chat := _sessions.get(session_key(c.id))) is not None and chat.alive,
         "model_name": chat.model_name if chat is not None else "",
         # Used to turn a SHA in an answer into a commit link. Empty with no remote.
         "remote": repo_url(current_repo()),
         **config(c.id)}
        for c in channels.CHANNELS
    ]


class _Moved(Exception):
    """Another request changed what a settings request's lookups were made for."""


@router.post("/api/config/{cid}")
def configure(cid: str, body: Config) -> dict:
    """A new `repo` moves this window, and is the project the next new window opens on; the model and
    effort apply to this focus of the window's project."""

    known(cid)
    if channels.repo_for(body.repo) is None:
        raise HTTPException(400, f"그런 저장소가 없다: {body.repo}")
    for _ in range(3):   # ponytail: three tries; a race past that is the person's to retry
        try:
            return _configure(cid, body)
        except _Moved:
            continue
    raise HTTPException(409, "다른 창이 설정을 계속 바꾸고 있다 — 다시 시도해 주세요")


def _configure(cid: str, body: Config) -> dict:
    global _project

    def basis(cfg: dict) -> tuple:   # what the lookups below are made for
        return (project(), chosen(body.repo).get(cid), cfg.get("model"), cfg.get("effort"),
                cfg.get("refactor_mode", "preserve"), cfg.get("refactor_generation"), bool(cfg.get("refactor_pinned")))

    # Whatever waits on the Codex CLI (a cold configuration, a requested model, a released pin's pick: the one
    # `seen` holds) runs before the lock that also admits work turns, which applies it only if nothing it was
    # looked up for moved meanwhile; otherwise `configure` looks it up again.
    seen = basis(config(cid, body.repo))   # a first read fills only an empty key, locked or not
    asked_for = requested(body.model, body.effort or "") if body.model is not None and body.repo == seen[0] else None
    released_to = picked(body.repo, cid, seen[1] or {}) if asked_for is None and cid == "refactor" and seen[6] \
        and body.refactor_mode not in (None, seen[4]) else None

    with _lock:
        cfg = config(cid, body.repo)   # the destination's on a switch, which moves only after what can fail
        if basis(cfg) != seen:
            raise _Moved
        switched = body.repo != project()
        # A switch changes nothing others read; a setting, or a mode a switch carries, waits for that answer.
        if (not switched or body.refactor_mode is not None) and (str(channels.repo_for(body.repo)), cid) in _busy:
            raise HTTPException(409, "답변 생성이 끝난 뒤 설정을 바꿔 주세요")
        # A survey fixed the conversation's model for its mode; only another mode lets it go.
        mode = body.refactor_mode if cid == "refactor" else None
        renewed = mode is not None and mode != cfg.get("refactor_mode", "preserve")
        pinned = bool(cfg.get("refactor_pinned"))
        # No model, or a switch (it carries none of its own), sets none: a mode-only request means the same
        # thing again after its first try released the pin.
        given = body.model is not None and not switched
        if given and pinned and not renewed:
            if (body.model, body.effort or "") != (cfg["model"], cfg["effort"]):
                raise HTTPException(409, f"리팩터링 대화는 조사 모델 `{cfg['model']}` 로 고정됐다 — 모드를 바꾸거나 새로 조사해라")
            given = False
        want = asked_for if given else None
        if want is None and pinned and renewed:   # the pin lets go: the person's own pick, checked as a cold read
            want = released_to
        # Everything is written before anything is published, and a failed write takes back the ones before it:
        # the focus, its session, the default project and a retry's view of the pin stay as they were.
        generation = cfg.get("refactor_generation", 0) + renewed
        before, prior = chosen(cfg["repo"]).get(cid) or {}, refactor_mode(cfg["repo"]) if mode is not None else None
        if given:
            chosen(cfg["repo"], cid, want)
        try:
            if mode is not None:
                refactor_mode(cfg["repo"], mode, generation, prior.get("survey") if pinned and not renewed else None)
            if switched:
                LOGS.mkdir(parents=True, exist_ok=True)
                path = LOGS / "project.json"
                temporary = path.with_suffix(".tmp")
                temporary.write_text(json.dumps(body.repo, ensure_ascii=False) + "\n", encoding="utf-8")
                temporary.replace(path)
        except Exception:
            if given:
                chosen(cfg["repo"], cid, before)
            if prior is not None:
                refactor_mode(cfg["repo"], prior["mode"], prior["generation"], prior.get("survey"))
            raise
        if switched:
            _project = body.repo
            # This request moved the project itself; the rest of it works in
            # the new one. Its screen follows from the answer.
            claimed.set(body.repo)
        previous = cfg["model"]
        if want is not None:
            cfg.update(want)
        moved = deepseek.provider(previous) != deepseek.provider(cfg["model"])
        kept = not moved and model_profiles.resolve(previous).id == model_profiles.resolve(cfg["model"]).id
        if mode is not None:
            cfg.update(refactor_mode=mode, refactor_generation=generation)
            if renewed:
                cfg.pop("refactor_pinned", None)
        key = session_key(cid)
        if moved:
            remember(cid, "context", "CLI 변경")
        chat = _sessions.pop(key, None) if moved else _sessions.get(key)
    if chat is not None:
        if moved:
            chat.close()
        else:
            chat.reconfigure(cfg["model"], cfg["effort"])
    from main import work
    work.feed.put({"kind": "sync"})
    return {"kept": kept, "switched": switched, **cfg}


@router.get("/api/log/{cid}")
def log(cid: str, legacy: bool = False) -> list[dict]:
    known(cid)
    return recall(cid, legacy)


class Clear(BaseModel):
    # `memory`: the pair in the repository's `.wiki/memory/`. `delete`: the
    # rows go from the record too.
    keep: Literal["memory", "delete"]


@router.post("/api/reset/{cid}")
def reset(cid: str, body: Clear) -> dict:
    known(cid)
    with _lock:
        if session_key(cid) in _busy:
            raise HTTPException(409, "답변 생성이 끝난 뒤 대화를 초기화해 주세요")
        repo, cfg = current_repo(), dict(config(cid))
        chat_attachments.clear(repo, cid)
        rows = memory.clear(LOGS / f"{cid}.jsonl", lambda r: r.get("repo") == str(repo),
                            {"ts": time.time(), "role": "context", "text": memory.CLEARED, "repo": str(repo)},
                            body.keep == "delete")
        chat = _sessions.pop(session_key(cid), None)
    if chat:
        chat.close()
    from main import work
    work.feed.put({"kind": "conversation", "cid": cid})
    return {"ok": True, **keep(repo, cid, rows, cfg, body)}


def keep(repo: Path, focus: str, rows: list[dict], cfg: dict, body: Clear) -> dict:
    """The memory pair, outside every lock: it is a model turn. A failure is
    said, not raised — the conversation is cleared by then either way."""

    if body.keep != "memory":
        return {}
    try:
        kept = memory.keep(repo, focus, rows, cfg.get("model", ""), cfg.get("effort", ""))
    except RuntimeError as exc:
        return {"fault": str(exc)}
    if kept:
        # Searchable now, not at the next question (stage 3 of `docs/plans/jev/`).
        refresh(repo)
    return kept


@router.post("/api/say/{cid}")
def say(cid: str, body: Say) -> StreamingResponse:
    """Start a per-project run with fixed settings. A reconnect can tail its events."""
    from .work import tail  # `work` imports this module

    known(cid)
    text = body.text.strip()
    if body.propose and cid != "next":
        raise HTTPException(400, "후보는 다음 작업 초점에서만 낸다")
    if not text and not body.propose:
        raise HTTPException(400, "빈 발화")
    # Resolve settings before taking the hold so an unavailable model cannot strand a focus.
    with _lock:
        cfg = dict(config(cid))
        if not cfg["model"]:
            raise HTTPException(400, "대화 모델을 먼저 선택하세요")
        release = hold(_busy, _lock, session_key(cid), "이 초점의 답변을 생성하고 있습니다")
    try:
        repo = current_repo()
        # What Jev leaves uncertain goes to the model this conversation answers with.
        run = Run(repo, cid, text or "(후보 요청)", dataclasses.replace(decision.config(repo), host=cfg["model"] or ""))
        # The thread reads the project this request was checked against.
        threading.Thread(target=contextvars.copy_context().run, args=(ask, cid, body, text, cfg, run, release),
                         daemon=True).start()
    except BaseException:
        release()
        raise
    return streaming(tail(run, -1))


def ask(cid: str, body: Say, text: str, cfg: dict, run: Run, release) -> None:
    """The question's turn, from the utterance to the record. Every payload
    goes to `run`; the record and the run's summary are written, and the
    focus let go, however it ends."""

    put = run.put

    def keep(*args, **extra) -> None:
        """A row of this run's record — `/api/log` serves it — with the key
        replaced, as in the run's events."""

        remember(*run.redact(args), **run.redact(extra))

    reply: list[str] = []
    failed = ""
    code = ""
    simple = ""
    simple_error = ""
    finished = False
    metadata = {}
    simple_meta = {}
    shown: list[dict] = []
    verification = None
    out = None
    try:
        from . import specs  # `specs` imports this module

        # The row keeps what the CLI was sent, whole, so a resumed CLI
        # saw the same; `said` is what the screen shows instead.
        sent, flags = text, {}
        if body.propose:
            sent = specs.materials(run.repo) + (f"\n\n{text}" if text else "")
            flags = {"said": "(후보 요청)" + (f" {text}" if text else ""), "propose": True}
        if cid == "refactor":
            from . import refactor_run

            sent = refactor_run.context(run.repo, cfg) + "\n\n" + sent
            flags["said"] = text
        results = unseen(cid)
        if results:
            sent = "Since your last turn:\n" + "\n".join(f"- {r['text']}" for r in results) + "\n\n" + sent
            flags.setdefault("said", text)
        sent = _with_omm(cid, run.repo, sent, flags, text)
        # The run's repository, not a read of the selection: this thread writes its record whatever happens after.
        keep(cid, "user", sent, repo=run.repo, run_id=run.id, **flags)
        jev = run.cfg
        dossier = None
        if jev.mode != "off":
            # Record the utterance before any external request. The dossier
            # is context for this turn, not a second user utterance.
            prior = recall(cid)[-7:-1]
            context = "\n".join(f"{r['role']}: {r.get('said', r['text'])}" for r in prior)
            if jev.mode == "active":
                dossier = prepare(text or sent, run.repo, context, cfg=jev, run=run, audiences=body.audiences)
                keep(cid, "retrieval", "Jev retrieval decision", repo=run.repo, dossier=dossier, run_id=run.id)
            else:
                shadow(cid, text or sent, run.repo, context, jev, body.audiences)
        # A display-time match against the relevant rules. Not a check
        # that the host actually injected anything.
        hits = hits_for(text) if text else []
        if hits:
            put({"kind": "hits", "text": "", "pages": hits})
        if dossier is None:
            run.step("answer", "baseline")
        events = iter(()) if dossier is not None else session(cid).say(sent, run.cancel)
        started, searches = time.monotonic(), 0
        if dossier is not None:
            # Retrieval informs the host's synthesis. Provenance is recorded
            # separately; uncertain coverage never gates an ordinary answer.
            spent: dict = {}
            # What a direct run's text may restate: answers that were verified, English as code wrote them.
            # An unverified one restated would come out verified.
            verified = "\n".join(r["text"] for r in prior if r["role"] == "assistant"
                                 and (r.get("verification") or {}).get("verified")
                                 and not r["verification"].get("degraded"))
            flow = grounded(text or sent, run.repo, context, dossier,
                            drafting(cid, sent, spent, run.cancel), jev, said=verified, run=run)
            try:
                while True:
                    try:
                        ev = next(flow)
                    except StopIteration as stop:
                        out = stop.value
                        break
                    put(ev if "kind" in ev else
                        {"kind": "tool", "text": PROGRESS[ev["progress"]], "progress": ev["progress"]})
            except Failed as exc:
                if run.cancel.is_set():
                    raise Stopped() from exc   # the stop killed the draft's turn
                failed, code = str(exc), "host_failed"
                put({"kind": "error", "text": failed, "code": code, **exc.meta})
            else:
                # The drafts are the run's own record, never the conversation's.
                keep(cid, "draft", "Jev answer draft", repo=run.repo, record=out["record"], run_id=run.id)
                if not run.seal():
                    # Stopped while it was checked: nothing of it is published.
                    out = None
                    raise Stopped()
                verification = out["verified"]
                reply = [out["text"]]
                finished = True
                metadata = {k: v for k, v in spent.items() if k != "error"}
                if cid in ("next", "refactor"):
                    interaction = out.get("interaction", out)
                    found = asked_first(cid, specs.blocks(interaction["rest"])[1], cfg["model"] or "")
                    cited = {c["evidence_id"]: c for c in interaction["verified"]["citations"]}
                    accepted = {e: cited[c] for e, c in interaction["evidence_ids"].items() if c in cited}
                    source = {"focus": cid, "turn": time.time(), "session": metadata.get("session_id", ""),
                              "author": author(cfg, metadata), **({"kind": body.kind} if body.kind else {})}
                    if cid == "refactor":
                        source["refactor_mode"] = cfg.get("refactor_mode", "preserve")
                        source["refactor_generation"] = cfg.get("refactor_generation", 0)
                    shown = specs.answered(run.repo, found, source, accepted)
                put({"kind": "done", "text": reply[0], **metadata, "verification": verification})
                if shown:
                    put({"kind": "blocks", "text": "", "blocks": shown})
        for ev in events:
            if run.cancel.is_set():
                break   # what the stopped turn says after the stop is not the answer
            if (shown_line := line(cid, ev)) is not None:
                put(shown_line)
                continue
            searches += ev.kind == "tool" and bool(knowledge.HOST_SEARCH.search(ev.text or ""))
            if ev.kind == "delta":
                reply.append(ev.text)
            # A quota or API error arrives on `done` with `error=True`. It
            # is an error, not an answer. Held together with the partial
            # answer instead of separately, the reason for the cut-off is
            # gone when the conversation is restored — a retro that hit a
            # session limit survived as the single line `세겠습니다`.
            if ev.kind == "done" and ev.meta.get("error"):
                metadata = ev.meta
                failed, code = ev.text or "완료된 답변이 없습니다", "host_failed"
                put({"kind": "error", "text": failed, "code": code, **ev.meta})
                break
            if ev.kind == "error":
                metadata = ev.meta
                failed, code = ev.text, "host_failed"
            if ev.kind == "done" and not run.seal():
                break
            if ev.kind == "done":
                reply = [ev.text or "".join(reply)]
                finished = bool(reply[0].strip())
                metadata = ev.meta
                metadata.pop("error", None)
                if cid in ("next", "refactor"):
                    # The blocks leave the answer, so the overlay never
                    # translates JSON; they go to the screen apart.
                    reply[0], found = specs.blocks(reply[0])
                    found = asked_first(cid, found, cfg["model"] or "")
                    source = {"focus": cid, "turn": time.time(), "session": metadata.get("session_id", ""),
                              "author": author(cfg, metadata), **({"kind": body.kind} if body.kind else {})}
                    if cid == "refactor":
                        source["refactor_mode"] = cfg.get("refactor_mode", "preserve")
                        source["refactor_generation"] = cfg.get("refactor_generation", 0)
                    shown = specs.answered(run.repo, found, source)
                    ev.text = reply[0]
            put({"kind": ev.kind, "text": ev.text, **({"code": code} if ev.kind == "error" else {}), **ev.meta})
            if ev.kind == "done" and shown:
                put({"kind": "blocks", "text": "", "blocks": shown})
        if dossier is None:
            # The host answered on its own, searching as it chose: one call, its searches counted.
            run.called(tracing.call("draft", "host", "host", model=metadata.get("model"), parent=run.id, sent=sent,
                                    elapsed_ms=round((time.monotonic() - started) * 1000),
                                    tokens=metadata.get("tokens"), cost_usd=metadata.get("cost_usd"),
                                    outcome="ok" if finished else "failed", host_searches=searches,
                                    **tracing.turn_fields(metadata)))
        if run.cancel.is_set() and not run.sealed:
            getattr(events, "close", lambda: None)()   # the host's turn lets go of its session now
            raise Stopped()
        if not finished and not failed:
            failed, code = "답변 생성이 완료되지 않았습니다", "incomplete"
            put({"kind": "error", "text": failed, "code": code})
        if finished and not failed and reply[0].strip() and not run.cancel.is_set():
            run.step("explain", "writing")
            put({"kind": "simple_start", "text": ""})
            started = time.monotonic()
            try:
                simple_finished = False
                for ev in explain("".join(reply), cfg["model"], cfg["effort"], run.cancel):
                    if run.cancel.is_set():
                        raise ValueError("멈췄다")
                    if ev.kind == "delta":
                        simple += ev.text
                        if verification is not None:
                            continue   # a verified answer's explanation is shown once it is checked
                    elif ev.kind == "done":
                        simple_meta = ev.meta
                        if ev.meta.get("error") or not ev.text.strip():
                            raise ValueError(ev.text or "쉬운 설명이 비어 있습니다")
                        # Explaining may drop a fact of the accepted answer, never add one.
                        new = translate.added(reply[0], ev.text) if verification is not None else []
                        if new:
                            raise ValueError(f"표시 오류 — 답에 없는 숫자나 식별자가 생겼다: {', '.join(new[:5])}")
                        simple = ev.text
                        simple_finished = True
                    elif ev.kind == "error":
                        simple_meta = ev.meta
                        raise ValueError(ev.text)
                    elif ev.kind == "tool":   # a capacity wait: the next attempt starts over (`chat_busy`)
                        simple = ""
                        put({"kind": "simple_start", "text": ""})
                    if ev.kind in ("delta", "done"):
                        put({"kind": "simple_" + ev.kind, "text": ev.text, **ev.meta})
                if not simple_finished:
                    raise ValueError("쉬운 설명 생성이 완료되지 않았습니다")
            except Exception as exc:
                simple, simple_error = "", f"{type(exc).__name__}: {exc}"
                put({"kind": "simple_error", "text": simple_error})
            run.called(tracing.call("explain", "host", "host", model=simple_meta.get("model"), parent=run.id,
                                    sent=reply, elapsed_ms=round((time.monotonic() - started) * 1000),
                                    tokens=simple_meta.get("tokens"), cost_usd=simple_meta.get("cost_usd"),
                                    outcome="failed" if simple_error else "ok", **tracing.turn_fields(simple_meta)))
    except Stopped:
        # A stop is its own outcome: not an error, not an answer. What had
        # streamed before it stays on record beside the reason.
        failed, code = "멈췄다", "cancelled"
        put({"kind": "cancelled", "text": failed, "code": code})
    except Exception as exc:  # a cut run still owes the screen a reason
        failed, code = f"{type(exc).__name__}: {exc}", "internal"
        put({"kind": "error", "text": failed, "code": code})
    finally:
        try:
            if reply or failed:
                # The host uses "error" for a flag. History stores the failure message there.
                record = {**metadata, "error": failed}
                keep(cid, "assistant", "".join(reply), repo=run.repo,
                     simple_text=simple, simple_error=simple_error, simple_meta=simple_meta,
                     provider=deepseek.provider(cfg["model"]), run_id=run.id,
                     **({"cancelled": True} if code == "cancelled" else {}),
                     **({"blocks": shown} if shown else {}),
                     **({"verification": verification} if verification else {}), **record)
        finally:
            # The durable answer is complete; a finished tail must observe an available focus.
            release()
            outcome = ("cancelled" if code == "cancelled" else "failed" if failed else
                       verification["status"] if verification else "answered")
            run.finish(outcome, code or None, out if verification else None, answered="".join(reply))
            if code != "cancelled":
                from . import work

                work.notice("대화 응답 실패" if failed else "대화 응답 완료", f"{run.repo} · {cid}")


class Stopped(Exception):
    """The run's stop was heard: nothing more is published."""


# -- Trigger hits -----------------------------------------------------------

def repo_url(repo: Path) -> str:
    """`git@…` and `https://…` both to one web address. Empty with no remote."""

    remote = run(repo, "remote", "get-url", "origin")
    if not remote:
        return ""
    remote = re.sub(r"^git@([^:]+):", r"https://\1/", remote)
    return re.sub(r"\.git$", "", remote)


def hits_for(text: str) -> list[str]:
    """A display-time trigger match.

    Not evidence that the host injected anything, and it does not re-run the
    hook.
    """
    repo = current_repo()
    try:
        return [label(path) for _severity, _body, path in match_pages(text, pages(repo.name, repo))]
    except Exception:
        return []


# -- That was wrong ---------------------------------------------------------

class Mark(BaseModel):
    kind: str            # correction, re-entry, partial completion, reversal
    user_text: str
    assistant_text: str = ""
    session_id: str = ""


KINDS = ("교정", "재입력", "부분수행", "되돌림")


@router.post("/api/mark/{cid}")
def mark(cid: str, body: Mark) -> dict:
    """A person marks it at the moment it was wrong, in the census's own format.

    A census only speaks once dozens of sessions have piled up, and it rides
    on the bias of its marker regexes. A person naming the category at the
    moment it went wrong has neither problem. `raw/corrections.jsonl` carries
    the same columns as the census output — session, order, at, chars, text —
    plus `kind`.
    """

    known(cid)
    if body.kind not in KINDS:
        raise HTTPException(400, f"부류는 {' · '.join(KINDS)} 중 하나")
    CORRECTIONS.parent.mkdir(parents=True, exist_ok=True)
    order = sum(1 for _ in CORRECTIONS.open(encoding="utf-8")) if CORRECTIONS.exists() else 0
    row = {
        "session": body.session_id or f"chat:{cid}",
        "order": order,
        "at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        "chars": len(body.user_text),
        "text": body.user_text,
        "kind": body.kind,
        "channel": cid,
        "repo": config(cid)["repo"],
        "answer": body.assistant_text[:600],
    }
    with CORRECTIONS.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    return {"ok": True, "total": order + 1}
