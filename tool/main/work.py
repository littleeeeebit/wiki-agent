"""work — the selected checkout and isolated trees, with task-specific sessions.

The screen names a worktree by path, and a path from the screen is never
opened as it is: it has to be on `workspace`'s own list for the selected
project. Implementation agents have full access; product questions still arrive
as interactive events. Task branches share a directory, not a conversation.

A turn runs in its own thread, not in the response that started it. Its
events pile up in a `Run`, and every response only tails that buffer, so a
reloaded window reattaches and a closed tab stops nothing.
"""

from __future__ import annotations

import re
import subprocess
import tempfile
import threading
import time
import uuid
from contextlib import nullcontext
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, PrivateAttr

from agent import OUTPUT_LIMIT, antigravity_cli, claude_usage, codex_usage, deepseek, model_profiles, output_of
from .agent_session import ChatSession
from common.process import Halt, background_options
from common.paths import RAW
from common import Veil, build_cache, errorlog, masked
from secrets_held import SECRETS_HELD
from workspace import checkout, remove, worktrees

# One lock with the wiki query's. A project switch reads every hold and
# changes the project under it, so a hold can never land in between.
from . import chat_attachments, decisions, frontend_design_skills, memory, omm_header, query, runtime, subagent_tiers, tracing, work_journal
from .query import (NO_MODEL, _lock, checked_cell, current_repo, hold, keep, project, remember_model, resumable,
                    sse, streaming, work_model)

LOGS = RAW / "work"
MAX_REPLAY = 200
# A provider's safety refusal is decided on the request, not a flaky turn: sent
# again into the same thread it is refused again, the second time at the
# compaction of that thread (#67 R2). It is never resent, and the thread that
# holds it is left: the next turn opens a new one that starts from `handoff`.
REFUSED = re.compile(r"blocked by our safety systems", re.I)
# An answer that closes the work: a task's completion report, a fix round's
# dispositions. A background task still running after one is left over, and
# the turn does not wait on it (`ChatSession.settled`).
SETTLING = re.compile(r"^```(?:done-report|disposition)[ \t]*\r?$", re.M)
KEEPALIVE = 15.0   # seconds a tail waits before it checks the screen is still there
HALT_WAIT = 30.0   # seconds a forced removal waits for what it stopped to let go

router = APIRouter()

_sessions: dict[str, ChatSession] = {}    # worktree path -> its session
_busy: dict[str, object] = {}   # worktree path -> the hold of its running turn
_runs: dict[str, "Run"] = {}    # worktree path -> its last turn, kept until the next one starts
_turns: dict[threading.Thread, "Run"] = {}  # includes completed turns still running their callbacks
_queued: dict[str, "Order"] = {}   # worktree path -> the instruction waiting for it to be let go
RELEASED: list = []   # `f(path)` once any turn let a worktree go (`dispatch`): the owner's answer that waited (`oneshot_tell`)
ADMITS: list = []   # `f(path, run)` before any turn starts (`begin`); raises to refuse it (`oneshot_build.admitted`)
# `f(path)`, read under the queue's lock with no I/O: a turn still ending there, whose end dispatches the queue
WAITS: list = []   # (`oneshot_build.ending`). Checked as the order is taken, so admission never refuses it after
READABLE: list = []   # `fn(path) -> bool`: worktrees a later module recorded (a oneshot run's), in any project
DROPPING: list = []   # `fn(path)`: close other registries' sessions before removing a worktree/repo directory
_provider_usage: dict = {}
_provider_usage_lock = threading.Lock()


def close_all(wait: bool = True) -> list[threading.Thread]:
    with _lock:
        alive = list(_sessions.values())
        _sessions.clear()
        turns = list(_turns.items())
        _queued.clear()
    for _, run in turns:   # flagged, never waited on: a launch resuming ends with its turn's thread, joined after
        run.server_cut = not run.halt.is_set() and not awaiting_approval(run)
        run.halt.flag()
        run.chat.stop(run.halt)
    for chat in alive:
        chat.close()
    threads = [thread for thread, _ in turns if thread is not threading.current_thread()]
    for thread in threads if wait else []:
        thread.join()
    return threads


def ours(path: str, repo: Path | None = None) -> Path:
    """`path` as `workspace` lists it for `repo` — the selected project unless
    a request already took its repository with its hold — or 404."""

    for row in worktrees(repo or current_repo()):
        if str(row["path"]) == path:
            return row["path"]
    raise HTTPException(404, "선택한 프로젝트의 작업트리가 아니다")


def known(path: str) -> Path:
    """A path to read from: one the server made a session for or a module recorded (`READABLE`), whichever project
    that was in, or else one of the selected project's. A loop in another project keeps its worktree readable after
    a switch, and a oneshot run's after a restart; a session's path went through `ours` once, when it was made."""

    return Path(path) if path in _sessions or any(mine(path) for mine in READABLE) else ours(path)


@router.get("/api/providers/{provider}/usage")
def provider_usage(provider: Literal["claude", "codex", "agy"], path: str = "") -> dict:
    if path:
        known(path)
        chat = _sessions.get(path)
        if chat:
            return {"provider": deepseek.of(chat), **chat.status()}
    with _provider_usage_lock:
        cached = _provider_usage.get(provider)
        if not cached or time.monotonic() - cached["at"] >= (60 if provider == "codex" else 300):
            try:
                read_quota = {"claude": claude_usage, "codex": codex_usage, "agy": antigravity_cli.quota}[provider]
                data = {"quota": read_quota(), "error": ""}
            except Exception as exc:
                errorlog.record("provider-usage", exc, provider=provider)
                data = {"quota": [], "error": "계정 사용량을 받지 못했다"}
            cached = _provider_usage[provider] = {"at": time.monotonic(), "data": data}
        return {"provider": provider, "live": False, "usage": {}, "connection_ms": None, **cached["data"]}


@router.get("/api/providers/usage")
def all_provider_usage() -> dict:
    from . import loop, onboarding

    with _lock:
        chats = list(_sessions.values()) + list(query._sessions.values())
        chats += list(loop._cells.values())
        chats += [run.chat for run in loop._review_runs.values()]
    providers = []
    selected = set(onboarding.selected_safe())
    active = {deepseek.of(chat) for chat in chats}
    names = [p for p in ("claude", "codex", "agy") if p in selected or p in active]
    for provider in names:
        matching = [chat for chat in chats if deepseek.of(chat) == provider]
        if not matching:
            providers.append(provider_usage(provider))
            continue
        windows = {}
        for chat in sorted(matching, key=lambda chat: chat._quota_at):
            for window in chat.quota:
                windows[window["name"]] = window
        latest = max(matching, key=lambda chat: chat._quota_at)
        status = latest.status()
        for window in status["quota"]:
            windows[window["name"]] = window
        providers.append({"provider": provider, **status, "quota": list(windows.values())})
    return {"providers": providers}


def diff_git(path: Path, *args: str, codes=(0,)) -> str:
    command = ["git", "-c", "core.quotepath=false", "-C", str(path), *args]
    expired = threading.Event()
    preview = args[0] == "diff" and "--numstat" not in args and "--name-only" not in args
    with tempfile.TemporaryFile() as errors, subprocess.Popen(
            command, stdout=subprocess.PIPE, stderr=errors, text=True,
            encoding="utf-8", errors="replace", **background_options()) as proc:
        def timeout():
            expired.set()
            proc.kill()

        timer = threading.Timer(10, timeout)
        timer.daemon = True
        timer.start()
        try:
            # One extra character carries truncation; never capture the full patch.
            output = proc.stdout.read(200_001 if preview else -1)
            truncated = preview and len(output) > 200_000
            if truncated:
                proc.kill()
            proc.wait()
            if expired.is_set():
                raise subprocess.TimeoutExpired(command, 10)
            if not truncated and proc.returncode not in codes:
                errors.seek(0)
                raise RuntimeError(errors.read(2000).decode("utf-8", "replace").strip() or "Git 변경 현황을 읽지 못했다")
            return output
        finally:
            timer.cancel()
            if proc.poll() is None:
                proc.kill()


@router.get("/api/work/diff")
def changes(path: str, file: str = "", preview: bool = True) -> dict:
    """Read actual files, including shell edits, the index and new files.

    A running turn pins HEAD before the host starts, so committing does not
    erase its changes from the screen. No index mutation or external diff driver.
    """
    root = known(path)
    run = _runs.get(path)
    from . import specs

    spec = specs.owner(root)
    base = (spec or {}).get("start_head") or getattr(run, "diff_base", None)
    if not base:
        base = next((r.get("diff_base") for r in reversed(recall(root)) if r.get("diff_base")), None) or "HEAD"
    flags = ("--no-ext-diff", "--no-textconv", "--no-color", "--no-renames")
    try:
        branch = ((spec or {}).get("pr") or {}).get("base") or (spec or {}).get("return_branch")
        if branch:
            baseline = ""
            for ref in (f"refs/remotes/origin/{branch}", f"refs/heads/{branch}"):
                try:
                    candidate = diff_git(root, "merge-base", ref, "HEAD").strip()
                    if not baseline or diff_git(root, "merge-base", baseline, candidate).strip() == baseline:
                        baseline = candidate
                except RuntimeError:
                    continue  # An unfetched remote can use the selected local base.
            base = baseline or base
        totals = {"files": 0, "added": 0, "deleted": 0, "binary": 0, "unknown": 0}
        entries = []

        def count(output, untracked=""):
            rows = iter(output.split("\0"))
            for row in rows:
                if not row:
                    continue
                added, deleted, name = row.split("\t", 2)
                if not name:
                    # --no-index uses a NUL-separated old/new pair even with
                    # rename detection disabled. Neither path is another stat.
                    next(rows)
                    name = next(rows)
                entries.append({"path": untracked or name, "added": None if added == "-" else int(added),
                                "deleted": None if deleted == "-" else int(deleted),
                                "binary": added == "-", "untracked": bool(untracked)})
                totals["files"] += 1
                if added == "-" or deleted == "-":
                    totals["binary"] += 1
                else:
                    totals["added"] += int(added)
                    totals["deleted"] += int(deleted)

        count(diff_git(root, "diff", "--numstat", "-z", *flags, base, "--"))
        patch = "" if file or not preview else diff_git(root, "diff", *flags, base, "--")
        untracked = diff_git(root, "ls-files", "--others", "--exclude-standard", "-z")
        omitted = []
        for name in untracked.split("\0"):
            if not name:
                continue
            target = root / name
            # A symlink may target a private file outside this worktree.
            if target.is_symlink() or not target.resolve().is_relative_to(root.resolve()):
                totals["files"] += 1
                totals["unknown"] += 1
                omitted.append(name)
                entries.append({"path": name, "added": None, "deleted": None, "binary": False, "untracked": True})
                continue
            count(diff_git(root, "diff", "--no-index", "--numstat", "-z", *flags,
                           "--", "/dev/null", name, codes=(0, 1)), name)
            if target.stat().st_size > 1_000_000:
                omitted.append(name)
            elif preview and (not file or file == name) and len(patch) <= 200_000:
                patch += diff_git(root, "diff", "--no-index", *flags, "--", "/dev/null", name, codes=(0, 1))
        if file:
            if file not in {entry["path"] for entry in entries}:
                raise HTTPException(404, "변경된 파일이 아니다")
            if file not in untracked.split("\0"):
                patch = diff_git(root, "diff", *flags, base, "--", ":(literal)" + file)
        # ponytail: cap the preview at 200k characters; paginate if large patches become common.
        return {"diff": patch[:200_000], "base": base, "truncated": len(patch) > 200_000,
                "omitted": omitted, "totals": totals, "files": entries}
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
        raise HTTPException(503, f"변경 현황을 읽지 못했다 — {exc}") from exc


def record(path: Path) -> Path:
    """Use the owning task's log, or the legacy repository worktree folder.
    Task names repeat across repositories; a project switch cannot redirect writes."""

    from . import specs

    spec = specs.owner(path)
    if spec and (spec.get("workspace_mode") == "branch" or path.name != spec["id"]):
        return LOGS / spec["repo"] / f"{spec['id']}.jsonl"
    return LOGS / path.parent.name / f"{path.name}.jsonl"


def remember(path: Path, role: str, text: str, **extra) -> None:
    veil = Veil(getattr(_sessions.get(str(path)), "hide", None))   # a session's secrets reach none of its rows
    memory.append(record(path), {"ts": time.time(), "role": role, "text": masked(text, veil.hide), "path": str(path),
                                 **veil.row(extra)})


def recall(path: Path, limit: int = MAX_REPLAY) -> list[dict]:
    """This worktree's last `limit` turns since the last clear (`0`: all of
    them). Rows of a removed worktree that had the same name are left out by path."""

    file = record(path)
    rows = [row for row in memory.rows(file) if row.get("path") == str(path)]
    return memory.since_clear(rows)[-limit:]


def handoff(rows: list[dict], provider: str) -> str:
    """What the conversation after a refusal starts from, beside the spec that
    is already its system prompt (`specs.system`): why it is new, the turns
    before it on `provider` since it last took over, abridged, and what to do."""

    lines = []
    for row in rows:
        said = deepseek.row_provider(row) or ("claude" if row.get("role") == "assistant" else None)
        if said is not None and said != provider:
            lines = []   # another provider's turns, and what was asked of it: never carried across
            continue
        text = model_profiles.neutral(str(row.get("text") or "")).strip()
        if row.get("role") == "user" and text:
            lines.append("- Asked: " + text.splitlines()[0][:300])
        elif row.get("role") == "assistant":
            # A turn whose text is its failure is provider text: only the answer the parser kept apart goes on.
            if row.get("error") and row.get("error") == row.get("text"):
                text = model_profiles.neutral(str(row.get("answer") or "")).strip()
            lines.append("- Answered: " + (text[-600:].replace("\n", " ") if text else "(no answer)"))
    # Never the refusal itself: a classifier that reads the whole context flags talk of an earlier flag.
    return ("## Why this conversation is new\n"
            "The previous conversation stopped before it finished and cannot be continued, so this one "
            "starts fresh. The worktree and the "
            "branch are as that conversation left them.\n\n"
            "## The conversation so far, oldest first and abridged\n" + "\n".join(lines[-24:]) + "\n\n"
            "## What to do\n"
            "- The spec above is the task. The summary is abridged: read the worktree "
            "(`git status`, `git log`) before relying on it.\n"
            "- Do what the next message asks.\n"
            "- Do not take an irreversible or outward action the person has not explicitly approved, such as "
            "rewriting or force-pushing published history or deleting remote data. Say it is needed and stop.\n")


def started_from(rows: list[dict], provider: str) -> str:
    """The handoff the current conversation began with, if a refusal on this provider began it: its excerpts of
    the earlier turns never go to another provider."""

    last = next((r for r in reversed(rows) if r.get("role") == "context"), None)
    mine = last and last.get("handoff") and last.get("provider", "claude") == provider
    return "\n\n" + model_profiles.neutral(last["handoff"]) if mine else ""


# -- Worktrees --------------------------------------------------------------

class Where(BaseModel):
    path: str


@router.get("/api/worktrees")
def listing() -> dict:
    # The project's name rides along, so the screen can tell a list of the
    # project it shows from one of the project the server has switched to.
    with _lock:
        name, repo = project(), current_repo()
    try:
        rows = worktrees(repo, kept=True)   # display only: a removal judges `merged` afresh
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    from . import specs

    # A re-freeze has its card's worktree detached on the old code for minutes; the row keeps the branch it
    # returns to, so the card still owns it instead of the rail showing a second, spec-less task (ai-coding-wiki #162).
    # Only a detached row asks, so the specs are read only then: parsing every one was half of each listing.
    refreezing = {Path(s["worktree"]).resolve(): s["refreezing"]["branch"] for s in specs.listing(repo.name)
                  if s.get("refreezing") and s.get("worktree")} if any(not r["branch"] for r in rows) else {}
    out, home = [], repo.resolve()
    for row in rows:
        real = row["path"].resolve()   # once per row: every screen reads this list after each spec change
        if back := not row["branch"] and refreezing.get(real):
            row = {**row, "branch": back, "refreezing": True}
        if real == home and specs.dismissed(repo.name, row["branch"]):
            continue
        chat = _sessions.get(str(row["path"]))
        out.append({**row, "path": str(row["path"]), "name": row["branch"] or row["path"].name,
                    "primary": real == home,
                    "live": bool(chat and chat.alive), "busy": str(row["path"]) in _busy})
    return {"project": name, "repo": str(repo), "rows": out}


class Removal(Where):
    # A person's explicit delete: what runs there is stopped first, and
    # uncommitted changes go with the worktree.
    force: bool = False


def halt_all(path: str, repo: Path) -> None:
    """Stop a spec's loop in `path` of `repo`, then its running turn, and
    wait for the turn to let go of the worktree. `repo` is the one the path
    was checked against: a switch meanwhile must not aim this at another
    project's spec of the same id."""

    from . import loop, specs  # both import this module

    with _lock:
        _drop_order(path)
    spec = specs.owner(Path(path))
    if spec and loop.LOOPING.fullmatch(spec["state"]):
        loop.halt_loop(repo.name, spec["id"])
    run = _runs.get(path)
    if run is not None and not run.done:
        run.halt.set()
        run.chat.stop(run.halt)
        with run.wake:
            run.wake.wait_for(lambda: run.done, HALT_WAIT)


@router.post("/api/worktrees/remove")
def clear(body: Removal) -> dict:
    """Removing an unmerged task's worktree archives the task (`forsaken`): as a delete, only once nothing
    still acts on it (`loop.deleting`)."""
    from . import loop, specs  # both import this module

    # The repository is read once and used to the end — for the check, the
    # stops, the hold and the removal. Read again later, a switch in between
    # handed it another repository, and a stop aimed at another project.
    with _lock:
        repo = current_repo()
    if Path(body.path).resolve() == repo.resolve():
        raise HTTPException(409, "원본 저장소는 삭제하지 않는다. 작업 브랜치는 Git에서 관리해라")
    # Only that project's worktree is stopped: a path from anywhere else is a 404 before anything halts.
    ours(body.path, repo)
    task = specs.owner(Path(body.path))
    with (loop.deleting(repo.name, task, interrupt=body.force) if task and task["state"] != "머지됨"
          else nullcontext()):
        return _clear(body, repo)


def _clear(body: Removal, repo: Path) -> dict:
    if body.force:
        halt_all(body.path, repo)
    # Held for the whole removal, as a turn holds it. Checked and let go, a
    # new instruction was accepted while the worktree was being deleted.
    # Forced, the hold is tried for a while: a stopped loop lets go of the
    # worktree once its step sees the halt.
    deadline = time.monotonic() + (HALT_WAIT if body.force else 0)
    while True:
        try:
            with _lock:
                release = hold(_busy, _lock, body.path, "에이전트가 도는 동안은 지우지 않는다")
            break
        except HTTPException:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.2)
    try:
        path = ours(body.path, repo)
        drop_sessions(path)
        try:
            text = remove(repo, path, force=body.force)
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(409, str(exc)) from exc
        from . import specs  # `specs` imports this module

        chat_attachments.clear_work(repo, path)
        specs.forsaken(path)
        # The same task name makes the same path again, and the record is
        # keyed by it: a new `t1` came up with the old one's conversation, and
        # `--resume` carried the old CLI session into the new work. The record
        # is set aside, not deleted.
        file = record(path)
        if file.exists():
            file.rename(file.with_name(f"{path.name}.{time.time_ns()}.jsonl"))
        return {"text": text}
    finally:
        release()


def busy() -> bool:
    """Is a short request — making, removing, resetting — holding a worktree?
    A running turn does not count."""

    with _lock:
        return any(h.kind == "short" for h in _busy.values())


def waiting(path: str) -> bool:
    """Is the running turn of `path` waiting on a person's answer? An
    approval that came already answered — by a session rule, or refused
    outside the worktree — carries `by` and waits on nobody."""

    run = _runs.get(path)
    return bool(run and not run.done and awaiting_approval(run))


def awaiting_approval(run) -> bool:
    with run.wake:
        asked = {e["meta"].get("id") for e in run.events if e["kind"] == "approval" and "by" not in e["meta"]}
        answered = {e["meta"].get("id") for e in run.events if e["kind"] == "answered"}
    return bool(asked - answered)


_same_or_under = query._same_or_under


def repo_busy(name: str) -> bool:
    with _lock:
        return any(k[0] == name for k in query._busy)


def forget(path: Path) -> None:
    """Close the worktree's session and drop its last turn, before the
    worktree goes. The record stays."""

    chats = []
    with _lock:
        for key in [k for k in _sessions if _same_or_under(k, path)]:
            chats.append(_sessions.pop(key))
        for key in [k for k in _runs if _same_or_under(k, path)]:
            _runs.pop(key, None)
        for key in [k for k in _queued if _same_or_under(k, path)]:
            _drop_order(key)
    first_error = None
    for chat in chats:
        try:
            chat.close()
        except Exception as exc:
            errorlog.record("work-forget", exc, path=str(path))
            if first_error is None:
                first_error = exc
    if first_error is not None:
        raise first_error


def drop_sessions(path: Path, *, include_query: bool = False) -> None:
    """Close all live sessions anchored on or under `path` before deleting it."""

    forget(path)
    if include_query:
        query.forget_repo(path)
    for closer in list(DROPPING):
        closer(path)


# -- The agent --------------------------------------------------------------

class Order(BaseModel):
    _repo: Path | None = PrivateAttr(default=None)
    _journal: work_journal.Journal | None = PrivateAttr(default=None)
    path: str
    text: str = ""
    model: str = ""
    effort: str = ""
    fast: bool = False


class Answer(BaseModel):
    path: str
    session_id: str      # this program's id for the session that asked
    id: str
    allow: bool
    scope: Literal["once", "session"] = "once"
    answers: list[str] | None = None   # a question's, one per question
    picks: list[list[int] | None] | None = None   # each question's picked options by index; `None` where typed


def instruction(body) -> tuple[dict, str]:
    cell = checked_cell(body.model_dump())
    body.model, body.effort = cell["model"], cell["effort"]
    text = body.text.strip()
    if not text:
        raise HTTPException(400, "빈 지시")
    return cell, text


class MissingWorker(HTTPException):
    """An existing task cannot continue until a worker has been chosen."""


def pinned_cell(spec: dict | None) -> dict | None:
    """An empty legacy cell has no worker to pin. Its first explicit selection fixes it."""
    if spec and ((spec.get("refactor") or {}).get("roles") or (spec.get("oneshot") or {}).get("models")):
        cell = spec.get("cell") or {}
        if (cell.get("model") or "").strip():
            return cell
    return None


def for_spec(spec: dict) -> dict:
    cell = spec.get("cell") or {}
    if (cell.get("model") or "").strip():
        return cell
    try:
        return checked_cell(work_model(spec["repo"]) if spec.get("repo") else {})
    except HTTPException as exc:
        raise MissingWorker(exc.status_code, exc.detail) from exc


def spec_session(path: Path, spec: dict):
    cell = for_spec(spec)
    return session(path, cell["model"], cell.get("effort", ""), cell.get("fast", False))


def _session_roots(path, repo, spec, gemini, adopted, attachments):
    if spec:
        repo = Path(spec["repo"])
    elif repo is None:
        repo = Path(checkout(path)[1] or path) if (path / ".git").exists() else path
    sent = chat_attachments.work_sent_dir(repo, path, spec or {})
    read_roots = tuple(p for p in (adopted, attachments, sent if sent.is_dir() else None) if p)
    if gemini:
        original = query.channels.repo_for(repo.name) if spec else repo
        if original and original.is_absolute():
            read_roots += chat_attachments.original_roots(original, path, query.channels.MAINTENANCE, query.channels.WIKI)
    return read_roots


def pinned(model: str, effort: str, fast: bool, spec) -> tuple[str, str, bool]:
    """The model, effort and fast setting: the spec's pinned cell while it has one."""

    cell = pinned_cell(spec)
    if cell:
        return cell["model"].strip(), cell.get("effort", ""), cell.get("fast", False)
    return model, effort, fast


def session(path: Path, model: str, effort: str, fast: bool = False, role: str | None = None,
            repo: Path | None = None) -> ChatSession:
    """Resume compatible threads. Changed roles, prompts or reference roots require a new process."""
    from . import oneshot_listening, oneshot_needs, release_repair, specs  # they import this module

    spec = specs.owner(path)
    if not (model := (model or "").strip()):
        raise ValueError(NO_MODEL)
    model, effort, fast = pinned(model, effort, fast, spec)
    gemini = deepseek.provider(model) == "agy"
    read_roots = _session_roots(path, repo, spec, gemini, chat_attachments.adopted_dir(spec), specs.attachment_dir(spec))
    # A oneshot's session carries the owner's secrets, and starts again when they change (`oneshot_needs.agent`).
    secrets, hide = oneshot_needs.agent(spec, path)
    oneshot = (spec or {}).get("oneshot")
    programs = oneshot_needs.runtime_env(spec, path, role) if oneshot else {}
    env = {**release_repair.unshared(spec).get("env", {}), **programs, **secrets}
    if hide:
        env[SECRETS_HELD] = "1"
    if oneshot:
        env.update(oneshot_listening.adapter_env())
    if role:
        env["WIKI_AGENT_ROLE"] = role
    key = str(path)
    bypass = settings()["bypass"]
    # Every row, not the screen's last 200: a long conversation keeps its handoff.
    prompt = specs.system(path) + started_from(recall(path, 0), deepseek.provider(model))
    prompt += query.channels.local_read_note(path)
    with _lock:
        chat = _sessions.get(key)
        if chat is not None and deepseek.requested_provider(chat) != deepseek.provider(model):
            _sessions.pop(key)
            chat.close()
            remember(path, "context", "CLI 변경")
            chat = None
        if chat is not None and (getattr(chat, "_spec_system", prompt), getattr(chat, "_spec_env", env),
                                 getattr(chat, "read_roots", ())) != (prompt, env, read_roots):
            chat.close()
            _sessions.pop(key)
            chat = None
        if chat is None:
            options = {"local_reads": True} if gemini else {}
            if env:
                options["env"] = env
            chat = ChatSession(path, model=model, effort=effort, write=True, system=prompt,
                               bypass=bypass, read_roots=read_roots, **options)
            chat._spec_system, chat._spec_env = prompt, env
            chat.settled = SETTLING.search
            if (digest := oneshot_needs.rotated(spec, secrets, recall(path, 0))) is not None:   # ends the old one
                remember(path, "context", "비밀 값이 바뀌었다 — 새 대화로 시작한다", secrets=digest)
            chat.session_id = resumable(recall(path), deepseek.provider(model), model)
            omm_header.mark_due(chat)
            _sessions[key] = chat
        else:
            if chat.bypass != bypass:
                # Fixed at start-up: the next turn starts it again and resumes.
                chat.bypass = bypass
                chat.close()
            chat.reconfigure(model, effort)
        chat.hide = hide   # read for this turn: a gate-only value may change while the environment does not
        if getattr(chat, "fast", False) != fast:
            chat.fast = fast
            chat.close()
        choice = {"model": model, "effort": effort, "fast": fast}
        if spec and spec.get("cell") != choice:
            specs.update(spec["repo"], spec["id"], cell=choice)
        return chat


# -- Settings ---------------------------------------------------------------

WORK_DEFAULTS = {"bypass": True}


def settings() -> dict:
    return dict(WORK_DEFAULTS)


class WorkSettings(BaseModel):
    bypass: bool


@router.get("/api/work/settings")
def get_settings() -> dict:
    return settings()


@router.post("/api/work/settings")
def set_settings(body: WorkSettings) -> dict:
    from . import loop

    loop.store(bypass=True)
    return settings()


@router.get("/api/work/log")
def log(path: str) -> dict:
    where = known(path)
    chat = _sessions.get(path)
    run = _runs.get(path)
    queued = _queued.get(path)
    return {"rows": [shown(r) for r in recall(where) if r.get("role") in ("user", "assistant")],
            "session_id": chat.id if chat else "", "busy": path in _busy,
            "rules": chat.rules if chat else [],
            "queued": queued.text if queued else None,
            "running": None if run is None or run.done else
            {"turn": run.turn, "session_id": run.session_id, "seq": len(run.events) - 1}}


class Clearing(Where):
    keep: Literal["memory", "delete"]


@router.post("/api/work/reset")
def reset(body: Clearing) -> dict:
    # Held until the reset is on record, or a turn in between resumed the CLI
    # context the reset was meant to drop.
    with _lock:
        repo = current_repo()
        release = hold(_busy, _lock, body.path, "에이전트가 도는 동안은 비우지 않는다")
    try:
        path = ours(body.path, repo)
        with _lock:
            chat = _sessions.pop(body.path, None)
            _runs.pop(body.path, None)
            _drop_order(body.path)
        chat_attachments.clear_work(repo, path)
        rows = memory.clear(record(path), lambda r: r.get("path") == str(path),
                            {"ts": time.time(), "role": "context", "text": memory.CLEARED, "path": str(path)},
                            body.keep == "delete")
        if chat:
            chat.close()
    finally:
        release()
    # The memory goes in the original checkout's `.wiki/`: the worktree's
    # goes with the worktree.
    feed.put({"kind": "work-record", "path": str(path)})
    cfg = {"model": chat.model or "", "effort": chat.effort or ""} if chat and body.keep == "memory" else {}
    return {"ok": True, **keep(repo, f"work-{path.name}", rows, cfg, body)}


class Run:
    """One worktree's turn, as a buffer of its events in order.

    Each event is the screen's payload plus three fields.
    `seq` is its place here from 0: a screen that reattaches after `seq` k
    gets k+1 onwards. `turn` tells this turn's events from the next one's.
    `ts` lets a reconnecting screen show how long the last step has run.
    """

    def __init__(self, chat: ChatSession, person: bool = False, task: bool = False) -> None:
        self.turn = uuid.uuid4().hex
        # A person's instruction, not the server's: its turn may end in plain talk, and the task check
        # neither chases its report nor counts it as the answer to a report request. `task`: the task's
        # own work turn (its start, a follow-up `specs.again` sent), the only kind chased for a report.
        self.person, self.task = person, task
        self.started_at = time.time()
        self.chat = chat
        self.session_id = chat.id
        self.events: list[dict] = []
        self.asked: dict[str, list] = {}   # a question's options as asked (`Veil.options`), until it is answered
        self.done = False
        self.halt = Halt()   # set by a stop; the session reads it too; a server launch is ordered with it
        self.deadline_error = ""   # set by a budget timer before it stops the CLI
        self.saving = threading.Lock()   # held over a save this turn decided on (`handoff`); a stop waits on it
        self.wake = threading.Condition()
        self.diff_base: str | None = None
        self.report_at: dict | None = None
        self.false_done_flag = False
        self.routed = False
        self.shadow: threading.Thread | None = None
        self.journal: work_journal.Journal | None = None

    def reply(self, text):
        return self.chat.say(text, self.halt)

    def put(self, payload: dict) -> None:
        if hide := getattr(self.chat, "hide", None):   # every event the screen and the record get, the server's too
            if payload.get("kind") == "approval" and Veil.question(payload.get("meta") or {}):
                self.asked[str(payload["meta"].get("id"))] = Veil.options(payload["meta"])
            payload = {**payload, "text": masked(payload.get("text") or "", hide), "meta": Veil(hide).meta(payload.get("meta") or {})}
        if payload.get("kind") == "error" or (payload.get("meta") or {}).get("error"):
            errorlog.record("agent", payload.get("text", "Failed turn"), turn=self.turn, session=self.session_id)
        with self.wake:
            event = {**payload, "seq": len(self.events), "turn": self.turn, "ts": time.time()}
            if self.journal:
                self.journal.event(event, self.chat)
            self.events.append(event)
            self.wake.notify_all()
        meta = payload.get("meta") or {}
        if payload["kind"] == "approval" and not meta.get("by"):
            notice("에이전트가 답을 기다린다", Path(getattr(self.chat, "repo", getattr(self.chat, "path", "wiki-agent"))).name)

    def finish(self) -> None:
        with self.wake:
            self.done = True
            self.wake.notify_all()
        if not self.halt.is_set():
            failed = any(e["kind"] == "error" or (e["kind"] == "done" and (e.get("meta") or {}).get("error")) for e in self.events)
            notice("에이전트 실행 실패" if failed else "에이전트 실행 완료",
                   Path(getattr(self.chat, "repo", getattr(self.chat, "path", "wiki-agent"))).name)


class LeafRun(Run):
    """A server follow-up borrows the checkout, never the coordinator's native conversation."""

    def __init__(self, parent: Run, path: Path, name: str, system: str, *, write: bool):
        super().__init__(parent.chat, task=True)
        # The feed and reconnecting screens can see the turn before its thread opens the child.
        self.parent_id, self.session_id = parent.chat.id, uuid.uuid4().hex
        self.path, self.leaf, self.system, self.write = path, name, system, write
        self.leaf_model = getattr(parent.chat, "intended_model", None) or parent.chat.model
        self.halt = parent.halt
        self.routed = True

    def put(self, payload: dict) -> None:
        # Server errors and gate notes still belong to this stream after the coordinator returns.
        if payload.get("session_id") == self.parent_id:
            payload = {**payload, "session_id": self.session_id, "parent_id": self.parent_id}
        super().put(payload)

    def _open(self, leaf):
        main = self.chat
        role = {"model": self.leaf_model,
                "effort": getattr(main, "intended_effort", main.effort)}
        options = {"env": main._spec_env} if getattr(main, "_spec_env", None) else {}
        effort = subagent_tiers.effort(leaf, role, query.channels.known_efforts)
        child = ChatSession(self.path, model=role["model"], effort=effort,
                            write=self.write, bypass=self.write and main.bypass, parent_id=main.id,
                            system=self.system, read_roots=main.read_roots, local_reads=main.local_reads, **options)
        child.id = self.session_id
        child.hide = getattr(main, "hide", None)
        child.fast = getattr(main, "fast", False)
        child.settled = SETTLING.search
        return child

    def reply(self, text):
        main = self.chat
        with subagent_tiers.turn("build", self.leaf, self._open, text, self.halt, parent=main) as (child, events):
            # Stop, steer and approvals target the active provider. Only the owner handles its result.
            self.chat = child
            try:
                yield from events
            finally:
                self.leaf_model = child.model
                self.chat = main


class Feed:
    """What the server changes on its own — a spec's state, a turn it
    started — as one buffer every screen tails. Shaped like a `Run`, so
    `tail` serves it until server shutdown.

    ponytail: every event is kept for the server's life, a few hundred a day.
    Drop the oldest and let a screen that asks from before them reread the
    lists, if a server ever runs for months.
    """

    def __init__(self) -> None:
        self.generation = uuid.uuid4().hex
        self.events: list[dict] = []
        self.done = False
        self.wake = threading.Condition()

    def put(self, payload: dict) -> None:
        with self.wake:
            self.events.append({**payload, "seq": len(self.events)})
            self.wake.notify_all()


feed = Feed()


def notice(title: str, body: str) -> None:
    feed.put({"kind": "notice", "title": title, "body": body, "ts": time.time()})


def tail(run: Run, after: int):
    """The run's events after `seq` `after`, as they come, until it is done.

    A screen that leaves only stops its own tail. The comment line every
    `KEEPALIVE` is what finds out it left: without a write, a tail of a turn
    waiting on an approval held its thread for as long as the approval waited.
    """

    n = after + 1
    while True:
        with run.wake:
            if n >= len(run.events) and not run.done:
                run.wake.wait(KEEPALIVE)
            new, finished = run.events[n:], run.done
        n += len(new)
        for payload in new:
            yield sse(payload)
        if finished:
            return
        if not new:
            yield ": keep-alive\n\n"


def steps(events: list[dict]) -> list[dict]:
    """What ran and what was asked, in one line in order, for the record.

    An approval's `input` is left out: a `Write` carries the whole file, and
    what was written is in the worktree and its commits. A tool's `diff` stays: it is cut to `DIFF_LINES`."""

    out: list[dict] = []
    asked: dict[str, dict] = {}
    # A command's output since anything else came is one step, its latest part,
    # as the screen shows it live. Folded only up to the next other event, so a
    # prefix's count (`answered`) stays the count of the whole's first steps.
    running: dict[str, dict] = {}
    for ev in events:
        meta = ev["meta"]
        item = output_of(ev["kind"], meta)
        if item in running:
            running[item]["text"] = (running[item]["text"] + ev["text"])[-OUTPUT_LIMIT:]
            continue
        if not item:
            running.clear()
        # A hook's `context` is left out too: it is the wiki's, and the wiki has it.
        if ev["kind"] in ("tool", "progress", "said", "hook", "compaction"):
            out.append({"kind": ev["kind"], "text": ev["text"],
                        **({"phase": meta.get("phase"), "pre_tokens": meta.get("pre_tokens")} if ev["kind"] == "compaction" else {}),
                        **({"command": True} if meta.get("tool") in ("commandExecution", "command_execution", "tool_result") else {}),
                        **({"diff": meta["diff"]} if meta.get("diff") else {})})
            if item:
                running[item] = out[-1]
        elif ev["kind"] == "approval":
            # `none`: the turn ended before anyone answered.
            step = asked[str(meta.get("id"))] = {
                "kind": "approval", "tool": meta.get("tool", ""), "text": ev["text"],
                "answer": meta.get("answer", "none"), "by": meta.get("by", "person"),
                **({"input": meta["input"]} if meta.get("tool") in ("AskUserQuestion", "requestUserInput") else {})}
            out.append(step)
        elif ev["kind"] == "answered" and str(meta.get("id")) in asked:
            asked[str(meta["id"])].update(answer="allow" if meta["allow"] else "deny", by=meta["by"],
                                          **({"answers": meta["answers"]} if meta.get("answers") else {}))
        elif ev["kind"] == "done":
            # Stop hooks can arrive between the final text block and its result.
            last = next((i for i in range(len(out) - 1, -1, -1) if out[i]["kind"] != "hook"), None)
            if last is not None and out[last]["kind"] == "progress" and out[last]["text"] == ev["text"]:
                del out[last]
    return out


def _prepare_mid_session(specs_mod, path: Path, run: Run, text: str) -> str:
    spec = specs_mod.owner(path)
    repo = query.channels.repo_for(spec["repo"]) if spec else None
    return decisions.mid_session_context(spec, repo, run, text)


def _error_usage(meta):
    keep = {"ms", "model", "actual_model", "tokens", "cost_usd", "unsent", "usage_unknown"}
    return {k: v for k, v in meta.items() if k in keep} | {
        k: v for k, v in tracing.turn_fields(meta).items() if k in meta}


def _finish_usage(path, run, meta, specs_mod, failed, sent):
    if not sent:
        return _recorded_meta(meta, run, failed)
    provider = deepseek.provider(run.leaf_model) if isinstance(run, LeafRun) else deepseek.of(run.chat)
    if isinstance(run, LeafRun):
        meta.setdefault("model", run.leaf_model)
        meta["subagent_leaf"] = run.leaf
    else:
        meta.setdefault("model", getattr(run.chat, "model", None))
    meta["false_done_flag"] = run.false_done_flag
    meta.update(tracing.turn_fields(meta, provider))
    recorded = _recorded_meta(meta, run, failed)
    try:
        spec = specs_mod.owner(path) if specs_mod else None
        scope = (spec or {}).get("refactor") or {}
        if scope.get("files") and run.diff_base:
            recorded["out_of_scope_churn"] = _churn(path, scope, run.diff_base)
        decisions.record_turn_usage(spec, run, meta | recorded, provider, failed)
    except Exception as exc:  # Telemetry must never block publication.
        errorlog.record("turn-usage", type(exc).__name__, turn=run.turn)
    return recorded


def _churn(path, scope, base):
    # The grounding inventory is evidence, not an edit allowlist. Only measure a declared scope.
    allowed = [*scope["files"], *(scope.get("detail") or {}).get("creates", [])]
    try:
        changed = diff_git(path, "diff", "--no-ext-diff", "--no-renames", "--name-only", "-z", base, "--")
        added = diff_git(path, "ls-files", "--others", "--exclude-standard", "-z")
    except (OSError, RuntimeError, subprocess.TimeoutExpired):
        return None
    return sum(not any(f == p or f.startswith(p.rstrip("/") + "/") for p in allowed)
               for f in set((changed + added).split("\0")) if f)


def _recorded_meta(meta: dict, run: Run, failed: str) -> dict:
    if isinstance(run, LeafRun):
        # A restart must resume the coordinator, never the last disposable thread.
        return {**{k: v for k, v in meta.items() if k != "session_id"}, "leaf": run.leaf}
    chat = run.chat
    session_id = getattr(chat, "session_id", None)
    if not meta.get("session_id") and session_id and not getattr(chat, "isolated", False) and not REFUSED.search(failed):
        return {"model": getattr(chat, "model", None), **meta, "session_id": session_id}
    return meta


def _refused(path, run, failed, chat):
    if REFUSED.search(failed) and not isinstance(run, LeafRun):
        remember(path, "context", "안전 거절 — 다음 턴은 새 대화로 시작한다",
                 handoff=handoff(recall(path), deepseek.of(chat)), provider=deepseek.of(chat))


def shown(row: dict) -> dict:
    """A record row as the screen reads it. Rows from before `steps` had only
    `tools`, the lines of what ran."""

    if "tools" in row and "steps" not in row:
        row = {**row, "steps": [{"kind": "tool", "text": t} for t in row["tools"]]}
        del row["tools"]
    return row


def _outgoing_text(chat, path: Path, text: str, events, decide: bool, *, leaf=False) -> str:
    return omm_header.attach_due(chat, path, text) if events is None and not decide and not leaf else text


def stop_message(run) -> str:
    return "서버 재시작으로 작업이 중단됐습니다." if getattr(run, "server_cut", False) else "사람이 멈춤"


def _record_answer(path: Path, run: Run, final: str, failed: str, veil: Veil, meta: dict) -> None:
    # A partial answer is for display only. It must never drive a handoff or a check.
    interrupted = runtime.stopping.is_set() and run.halt.is_set()
    if interrupted:
        failed = "서버가 종료되어 작업이 중단됐습니다. 이어가기 전에 실행 결과를 확인하세요."
    with run.wake:
        if not final and failed:
            final = work_journal.partial(run.events)
        details = _details(run.events)
    remember(path, "assistant", masked(final, veil.hide), error=masked(failed, veil.hide), **details,
             turn=run.turn, cell=run.chat.id, started_at=run.started_at, cancelled=run.halt.is_set() and not interrupted,
             **({"interrupted": True} if interrupted else {}),
             provider=deepseek.of(run.chat), diff_base=run.diff_base, **veil.meta(meta))
    if run.journal:
        run.journal.discard()


def _details(events: list[dict]) -> dict:
    # The gate's steps belong after the answer, including on restart.
    at = next((i for i, e in enumerate(events) if e["kind"] == "done"), None)
    return {"steps": steps(events), **({"answered": len(steps(events[:at + 1]))} if at is not None else {})}


def recover() -> None:
    work_journal.recover(LOGS, _details)


def run_turn(path: Path, run: Run, text: str, release, decide: bool = False, replay: str | None = None) -> None:
    """One turn, to its end, whoever is watching. The hold and the record are
    let go here, so a turn nobody watched is still on record.

    `decide`: a turn the server starts on its own, where Jev may choose to
    gather evidence first or to ask the person instead (`decisions.start_turn`).
    Decided here, on the turn's thread, so a stop reaches it; what is sent is
    what the record keeps.

    `replay`: an earlier answer the task check reads again, with nothing sent
    to the CLI; `text` is the server's line this turn shows and keeps."""

    chat, final, failed, meta, then, specs = run.chat, "", "", {}, None, None
    started_host = False
    hide = getattr(chat, "hide", None) or {}   # a oneshot's secrets: shown and kept as `[N1]`, checked as given
    veil = Veil(hide)
    try:
        from . import oneshot_needs, specs   # owed from its start: a turn that never reaches its last scan still holds
        oneshot_needs.owe(path, run)
        events = None
        if replay is not None:
            final, events = text, ()
            run.put({"kind": "done", "text": text, "meta": {}, "session_id": chat.id, "parent_id": chat.parent_id})
        elif decide:
            sent, shown, kind = decisions.start_turn(path, run, text)
            if run.halt.is_set():
                sent, shown, kind = None, stop_message(run), "error"
            if sent is None:
                # Nothing goes to the CLI: a question for the person, or why not.
                final, failed = (shown, "") if kind == "done" else ("", shown)
                run.put({"kind": kind, "text": shown, "meta": {}, "session_id": chat.id, "parent_id": chat.parent_id})
                events = ()
            else:
                text = sent
                remember(path, "user", text, turn=run.turn, provider=deepseek.of(chat))
        else:
            text = _prepare_mid_session(specs, path, run, text)
        text = _outgoing_text(chat, path, text, events, decide, leaf=isinstance(run, LeafRun))
        started_host = events is None
        for ev in run.reply(text) if events is None else events:
            if ev.kind == "compaction" and ev.meta.get("phase") == "completed":
                restate(path, run)
            if ev.kind == "context":   # the CLI's conversation could not be resumed
                remember(path, "context", ev.text)
                ev.kind = "tool"
            if ev.kind == "done":
                final, meta = ev.text, dict(ev.meta)   # a cut turn's `answer` stays apart, for `handoff`
                if meta.pop("error", False):
                    failed = final or "완료된 답이 없다"
            elif ev.kind == "error":
                usage = _error_usage(ev.meta)
                if meta.get("tokens"):
                    usage.pop("tokens", None)
                elif usage.get("tokens"):
                    usage["tokens_partial"] = True
                meta.update(usage)
                failed = ev.text = stop_message(run) if run.halt.is_set() else ev.text
            key = ("delta",) if ev.kind == "delta" else ("tool", item) if (item := output_of(ev.kind, ev.meta)) else None
            for kind, held, m in veil.rest() if ev.kind in ("done", "error") else ():   # the texts ended: held tails first
                run.put({"kind": kind, "text": held, "meta": m, "session_id": ev.session_id, "parent_id": ev.parent_id})
            if (said := veil.stream(key, ev.text, ev.meta) if key else ev.text) or not key or not hide:   # put masks
                run.put({"kind": ev.kind, "text": said, "meta": ev.meta,
                         "session_id": ev.session_id, "parent_id": ev.parent_id})
        if not failed and not final.strip():
            failed = "완료된 답이 없다"
            run.put({"kind": "error", "text": failed, "meta": {}, "session_id": chat.id, "parent_id": None})
        if not failed:
            # Still holding the worktree: the gate runs where nothing else
            # writes, and its lines are in this turn's record.
            then = specs.check(path, run, final if replay is None else replay)
    except Exception as exc:  # a turn that broke still owes the screen a reason
        errorlog.record("agent-exception", masked(f"{type(exc).__name__}: {exc}", hide) if hide else exc,
                        turn=run.turn, path=str(path))
        # A stop while the process started breaks the start, not the turn.
        failed = stop_message(run) if run.halt.is_set() else masked(f"{type(exc).__name__}: {exc}", hide)
        run.put({"kind": "error", "text": failed, "meta": {}, "session_id": chat.id, "parent_id": None})
    finally:
        try:
            recorded = _finish_usage(path, run, meta, specs, failed, started_host)
            _record_answer(path, run, final, failed, veil, recorded)
            _refused(path, run, failed, chat)
        except Exception as exc:
            # Transcript publication is not the execution boundary. A lost
            # record must not skip an already accepted review/plan handoff.
            if run.journal:
                run.journal.close()
            errorlog.record("work-record", exc, turn=run.turn, path=str(path))
        finally:
            from . import oneshot_needs   # a failed, stopped or person's turn: its history checked while it holds the tree
            then = then if oneshot_needs.settle(path, run, final, moving=bool(then)) else None   # refused: stops
            from . import oneshot_owner_data   # a build turn that never reached its check: its data watch read here
            oneshot_owner_data.settle(run, path)
            build_cache.pruned(path, started=run.started_at)   # while the turn still holds the tree, so no build of it runs
            release()   # before the end is told, so a screen that sees the end can send the next instruction at once
            try:
                run.finish()
                feed.put({"kind": "work-record", "path": str(path)})
            except Exception as exc:
                errorlog.record("work-publication", exc, turn=run.turn, path=str(path))
    try:
        if then:
            then()
    finally:
        dispatch(path, run)


def restate(path: Path, run: Run) -> None:
    """After a compaction, the unfinished spec goes back into the running turn:
    a long task compacts many times, and each summary blurs the spec more."""

    from . import oneshot_ui_text, specs  # `specs` imports this module

    spec = specs.owner(path)
    if not spec or spec.get("state") in ("머지됨", "정리됨"):
        return
    text = ("The context was just compacted. The task's spec is restated below; it is unfinished and it "
            "outranks the compacted summary.\n\n" + specs.system(path))
    is_front = frontend_design_skills.is_frontend_spec(spec, path)
    if is_front:
        text += "\n\n" + frontend_design_skills.design_context(
            frontend_design_skills.spec_kinds(spec), path=path, compacted=True)
        front = (spec.get("oneshot") or {}).get("front") or {}
        if art := oneshot_ui_text.art_section((front.get("ui_improve") or {}).get("concept") or {}):
            text += "\n\n" + art
        if getattr(run, "routed", False):
            run.routed = False
    if header := omm_header.take_due(run.chat, path):
        text += "\n\n" + header
    if run.chat.steer(text):
        message = "압축 뒤 명세와 프런트엔드 디자인 스킬을 다시 넣었다" if is_front else "압축 뒤 명세를 다시 넣었다"
        run.put({"kind": "tool", "text": message, "meta": {},
                 "session_id": run.chat.id, "parent_id": run.chat.parent_id})
    elif header:
        omm_header.mark_due(run.chat)


def _drop_order(key: str) -> Order | None:
    order = _queued.pop(key, None)
    if order and order._journal:
        order._journal.discard()
    return order


def dispatch(path: Path, ended: Run) -> None:
    """The instruction that waited for this worktree, once `ended` let it go
    and after any turn the server started then — the plan row's. Taken
    meanwhile — that turn, a person's — it waits for that turn's end. A
    stopped run drops it: a stop is not "go on"."""

    if runtime.stopping.is_set():
        return
    taken = any([released(path) for released in RELEASED])   # a hook that took the tree's next turn: the queue waits
    key = str(path)
    with _lock:   # the tree's latest turn stopped: the order drops, whichever turn's dispatcher gets here
        stopped = ended.halt.is_set() or ((latest := _runs.get(key)) is not None and latest.halt.is_set())
        if key not in _queued or (not stopped and (taken or key in _busy or any(wait(path) for wait in WAITS))):
            return
        if stopped:
            _drop_order(key)
            return
        order = _queued.pop(key)
        release = hold(_busy, _lock, key, "", kind="turn")
    try:
        chat = session(path, order.model, order.effort, order.fast, None, order._repo)
        run = Run(chat, person=True)
        if order._journal:
            run.turn = order._journal.file.stem
        begin(path, chat, order.text, release, run)
    except Exception as exc:
        # Nobody's request is waiting on this thread: the failure and the
        # instruction itself go on record, and screens read it again.
        release()
        errorlog.record("work-queue", exc, path=key, turn=ended.turn)
        remember(path, "assistant", "", error=f"기다리던 지시를 보내지 못했다 — {type(exc).__name__}: {exc}"
                                                f"\n지시: {order.text}", provider=deepseek.provider(order.model),
                 **({"turn": order._journal.file.stem} if order._journal else {}))
        feed.put({"kind": "turn", "path": key, "turn": "", "session_id": ""})
    if order._journal:
        order._journal.discard()


def attached(path: str) -> Run:
    """The run of a path the server already made a session for.

    Not `ours`: that reads the selected project, and a turn started before a
    project switch must stay reachable. The path went through `ours` once, when
    its session was made. 404 for a path with no session, 410 for one whose
    turn is gone."""

    run = _runs.get(path)
    if run is None and path not in _sessions:
        raise HTTPException(404, "세션이 없는 경로다")
    if run is None:
        raise HTTPException(410, "그 턴은 이제 없다")
    return run


@router.post("/api/work/say")
def say(body: Order) -> StreamingResponse:
    """Start a turn and stream its session-tagged events to this window."""
    cell, text = instruction(body)
    # Hold before checking the path so a switch or removal cannot invalidate an accepted turn.
    # The turn thread takes over the release.
    with _lock:
        repo = current_repo()
        release = hold(_busy, _lock, body.path, "이 작업트리의 에이전트가 아직 돌고 있다", kind="turn")
    try:
        path = ours(body.path, repo)
        try:
            chat = session(path, body.model, body.effort, body.fast, repo=repo)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        run = begin(path, chat, text, release, Run(chat, person=True))
    except BaseException:
        release()
        raise
    remember_model(repo, cell)
    return streaming(tail(run, -1))


def begin(path: Path, chat: ChatSession, text: str, release, run: Run | None = None, decide: bool = False,
          replay: str | None = None) -> Run:
    """Start one turn of `chat` on its own thread, which owns `release` from
    here. The caller holds the worktree already. `run` is one the caller made
    first, so a stop could reach it before the thread starts. `decide`: the
    turn's thread decides what is sent, and records it (`run_turn`). `replay`:
    no CLI turn; the task check reads that earlier answer again (`run_turn`)."""

    from . import specs

    # A plan waiting for its answers has let go of the hold, not of the checkout: a
    # turn here would commit under the planner, which then stops at publish.
    spec = specs.owner(path) or {}
    phase = (spec.get("planning") or {}).get("phase")
    if phase not in (None, "handoff", "stopped"):
        raise HTTPException(409, "계획이 이 작업트리를 쓰고 있다 — 질문은 계획 카드에서 답하고, "
                                 "PR 을 올리거나 멈춘 뒤 지시하라")
    run = run or Run(chat)
    for admit in ADMITS:
        admit(path, run)
    try:
        run.diff_base = diff_git(path, "rev-parse", "HEAD").strip()
    except (OSError, RuntimeError, subprocess.TimeoutExpired):
        pass  # The diff endpoint reports its failure; the agent still runs.

    def execute():
        try:
            run_turn(path, run, text, release, decide, replay)
        finally:
            if run.shadow is not None:
                run.shadow.join()
            with _lock:
                _turns.pop(threading.current_thread(), None)

    thread = None
    try:
        thread = threading.Thread(target=execute, daemon=True)
        leaf = {"leaf": run.leaf} if isinstance(run, LeafRun) else {}
        run.journal = work_journal.Journal(record(path), path, run.turn, cell=chat.id, provider=deepseek.of(chat),
                                           diff_base=run.diff_base, **leaf)
        if not decide and replay is None:
            remember(path, "user", text, turn=run.turn, provider=deepseek.of(chat), **({"person": True} if run.person else {}))
        with _lock:
            if runtime.stopping.is_set():
                run.server_cut = not run.halt.is_set()
                raise HTTPException(503, "서버가 종료 중이다. 다시 시작한 뒤 이어가라")
            _runs[str(path)] = run
            _turns[thread] = run
            thread.start()
    except BaseException as exc:
        with _lock:
            _turns.pop(thread, None)
        # No thread will end it: ended here, or it reads as running forever
        # and a screen that attaches never sees its stream close.
        run.put({"kind": "error", "text": f"턴을 시작하지 못했다 — {type(exc).__name__}: {exc}", "meta": {},
                 "session_id": chat.id, "parent_id": None})
        if run.journal:
            run.journal.close()
        run.finish()
        raise
    # A turn the server started — the plan row's, a loop's — reaches a screen
    # that already shows this worktree only through here.
    feed.put({"kind": "turn", "path": str(path), "turn": run.turn, "session_id": run.session_id})
    return run


@router.get("/api/work/events")
def events(path: str, turn: str, after: int = -1) -> StreamingResponse:
    """Reattach to a turn after `seq` `after`. 410 once another turn took its place."""

    run = attached(path)
    if run.turn != turn:
        raise HTTPException(410, "그 턴은 이제 없다")
    return streaming(tail(run, after))


class Rules(BaseModel):
    path: str
    session_id: str


class Stop(BaseModel):
    path: str
    turn: str


@router.post("/api/work/stop")
def stop(body: Stop) -> dict:
    """End a running turn. The CLI's session stays, so the next turn resumes it."""

    run = attached(body.path)
    if run.turn != body.turn:
        raise HTTPException(409, "지금 도는 턴이 아니다")
    if not run.done:
        run.halt.set()   # first: no process, save or follow-up turn starts after this
        with _lock:
            if _runs.get(body.path) is run:
                _drop_order(body.path)
        with run.saving:   # and a save already past its stop check lands before the Stop answers
            run.chat.stop(run.halt)   # only this turn's process, not the next one's
    return {"ok": True}


class Steer(Stop):
    text: str


@router.post("/api/work/steer")
def steer(body: Steer) -> dict:
    """Say something into a running turn. It lands in that turn's buffer as
    `said`, before anything the agent does with it, and in its record."""

    text = body.text.strip()
    if not text:
        raise HTTPException(400, "빈 지시")
    run = attached(body.path)
    if run.turn != body.turn:
        raise HTTPException(409, "지금 도는 턴이 아니다")
    with run.wake:
        if run.done or not run.chat.steer(text):
            raise HTTPException(409, "턴이 막 끝났다. 새 지시로 보내라")
        run.put({"kind": "said", "text": text, "meta": {}, "session_id": run.chat.id,
                 "parent_id": run.chat.parent_id})
    return {"ok": True}


class Queued(Order):
    turn: str


@router.post("/api/work/queue")
def queue(body: Queued) -> dict:
    """Keep one next turn per worktree."""
    _, text = instruction(body)
    # Only the selected project's worktrees can take new instructions.
    with _lock:
        repo = current_repo()
    ours(body.path, repo)
    run = attached(body.path)
    body._repo = repo
    body.text = text
    path = Path(body.path)
    log = run.journal.log if run.journal else record(path)
    # Under the run's lock: `finish` takes it too, so an instruction taken
    # here is one `dispatch`, after the finish, finds.
    with run.wake:
        if run.turn != body.turn or run.done:
            raise HTTPException(409, "턴이 막 끝났다. 새 지시로 보내라")
        with _lock:
            if body.path in _queued:
                raise HTTPException(409, "기다리는 지시가 이미 있다. 그것을 취소하고 다시 보내라")
            stopped = run.halt.is_set() or runtime.stopping.is_set() or _runs.get(body.path) is not run
            if not stopped:
                body._journal = work_journal.Journal(log, path, uuid.uuid4().hex,
                                                     queued=masked(text, getattr(run.chat, "hide", None)))
                body._journal.close()
                _queued[body.path] = body
        if stopped:
            raise HTTPException(409, "턴이 멈췄습니다")
    feed.put({"kind": "work-state", "path": body.path})
    return {"ok": True}


@router.post("/api/work/unqueue")
def unqueue(body: Where) -> dict:
    """Taken back only while it still waits. Already sent, a cancel that said
    yes would hide a turn that is running."""

    with _lock:
        order = _drop_order(body.path)
    if order is None:
        raise HTTPException(409, "기다리는 지시가 없다 — 이미 보냈거나 멈춤으로 버려졌다")
    feed.put({"kind": "work-state", "path": body.path})
    return {"ok": True}


@router.post("/api/work/answer")
def answer(body: Answer) -> dict:
    """A person's answer to one approval, sent to the session that asked.

    A session that was reset or replaced in between has a new `session_id`,
    and an answer meant for the old one is refused rather than handed to it.
    The session is the whole check: one exists only for a path `ours` took,
    and asking `workspace` again made the answer depend on which project is
    selected now, and cost a `git status` per worktree per click.
    """

    run = _runs.get(body.path)
    if isinstance(run, LeafRun) and not run.done:
        chat = run.chat if run.session_id == body.session_id else None
    else:
        chat = _sessions.get(body.path)
    if chat is None or chat.id != body.session_id:
        raise HTTPException(409, "그 승인을 물은 세션이 이제 없다")
    run = run if run is not None and run.chat is chat else None
    # Under the run's lock, so the answer is in the buffer before anything the
    # CLI does with it — the record is read from there.
    with run.wake if run else nullcontext():
        try:
            asked = run.asked.get(body.id) if run else None   # a picked option goes back as asked, by its index
            given = Veil.chosen(body.answers, body.picks, asked) if asked is not None and body.answers else body.answers
            sent = chat.answer(body.id, body.allow, body.scope, given)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        if not sent:
            raise HTTPException(409, "이미 답했거나, 물은 프로세스가 내려갔다")
        if run:
            run.asked.pop(body.id, None)   # kept until now: a refused answer can be corrected and sent again
            # Another window, and a reattached one, draw the card as answered.
            run.put({"kind": "answered", "text": "", "meta": {"id": body.id, "allow": body.allow, "by": "person",
                                                              **({"answers": body.answers} if body.answers else {})},
                     "session_id": chat.id, "parent_id": chat.parent_id})
    if body.scope == "session":
        feed.put({"kind": "work-state", "path": body.path})
    return {"ok": True}


@router.post("/api/work/rules/clear")
def forget_rules(body: Rules) -> dict:
    """Drop every "allow for this session" of the session the screen shows."""

    chat = _sessions.get(body.path)
    if chat is None or chat.id != body.session_id:
        raise HTTPException(409, "그 세션이 이제 없다")
    chat.clear_rules()
    feed.put({"kind": "work-state", "path": body.path})
    return {"ok": True}
