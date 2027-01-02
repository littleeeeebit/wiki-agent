"""refactor — the run record and worker behind the `[리팩터링]` survey
(`docs/plans/refactor/7-purpose-modes.md`).

A run is a record under `raw/refactor/runs/<repo>/`; `refactor_survey` owns
its phases. A worker drives one run on its own thread through read-only
turns; a restart stops a running run and `[재개]` continues from its phase.
Runs of the earlier cleanup/restructure/full workflow stay readable here but
never run again: their records keep their meaning, their pipeline is gone.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import threading
import time
from pathlib import Path

from fastapi import HTTPException

import debt
import improvement
import refactor_profile
from .agent_session import ChatSession
from common import errorlog, is_junction
from common.paths import RAW
from common.budget import Budget, Cancelled

from . import frontend_design_skills, omm_header, refactor_survey, repo_tools, runtime, specs, subagent_tiers, tracing, work
from .query import _lock
from .ui_deps import _writable as _writable, remove_tree_safe as _remove_tree, safe_internal_link

RUNS = RAW / "refactor" / "runs"
LEGACY = ("cleanup", "restructure", "full")   # the earlier workflow's modes: read, never run
REQUEST = re.compile(r"[A-Za-z0-9-]{8,64}")

_files = threading.RLock()   # reads too: on Windows a read racing `atomic`'s replace fails
_workers: dict[tuple[str, str], "Worker"] = {}
_launching = threading.RLock()   # a workerless cancel's release never interleaves with a resume


class Stop(Exception):
    def __init__(self, reason: str, detail: str = "", kind: str = "") -> None:
        super().__init__(reason)
        self.reason, self.detail, self.kind = reason, detail, kind


def block(tag: str, text: str) -> str:
    """The text of the last block tagged `tag`."""

    found = re.findall(rf"^```{tag}[ \t]*\r?\n(.*?)^```", text, re.M | re.S)
    if not found:
        raise Stop("format", f"`{tag}` 블록이 없다")
    return found[-1]


def fenced(tag: str, text: str):
    """The JSON in the last block tagged `tag`."""

    try:
        return json.loads(block(tag, text))
    except ValueError as exc:
        raise Stop("format", f"`{tag}` 블록을 읽지 못했다 — {exc}") from exc


# -- The record ----------------------------------------------------------------

# `runs` is another workflow's folder of the same records: the `[화면 개선]` diagnosis keeps its own.

def file_of(repo: str, rid: str, runs: Path | None = None) -> Path:
    return (runs or RUNS) / repo / f"{rid}.json"


def load(repo: str, rid: str, runs: Path | None = None) -> dict | None:
    try:
        with _files:
            return json.loads(file_of(repo, rid, runs).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def update(repo: str, rid: str, *, runs: Path | None = None, **fields) -> dict:
    with _files:
        run = load(repo, rid, runs)
        run.update(fields, updated=time.time())
        improvement.atomic(file_of(repo, rid, runs), run)
        return run


def listing(repo: str, runs: Path | None = None) -> list[dict]:
    found = (load(repo, f.stem, runs) for f in sorted(((runs or RUNS) / repo).glob("*.json")))
    return sorted((r for r in found if r), key=lambda r: -r["created"])


def scope_of(repo: Path) -> str:
    _, key = improvement.identity(repo)
    return "hub" if key == improvement.identity(improvement.HUB)[1] else "project"


def hotspots(repo: Path, top: int | None = None) -> list[dict]:
    """Scanned files with debt by `refactor_profile`'s measure, worst first.
    Test files are left out: they are what freezes behaviour."""

    rows = []
    for r in repo_tools.debt_scan(repo):
        owed = refactor_profile.score(r)
        if owed and not debt.TEST.search(r["path"]):
            rows.append({**r, "debt": owed})
    return rows[:top] if top else rows


# -- The worker ----------------------------------------------------------------

class Worker:
    """One run on its own thread. Waiting for review is not charged to its time. The `[화면 개선]` diagnosis
    drives its runs through `drive` and `launch` too: a subclass names another `home`."""

    home = sys.modules[__name__]   # the module whose `load`, `update`, `PHASES` and `_workers` a run uses
    area = "refactor"   # the error log's name for a run that broke
    busy = "이 리팩터링은 이미 돌고 있다"

    def __init__(self, repo: Path, run: dict) -> None:
        self.repo, self.rid = repo, run["id"]
        self.halt = threading.Event()
        self.thread: threading.Thread | None = None
        self.base = dict(run["spent"])
        self.budget = Budget(seconds=None, calls=None, candidates=0, cancel=self.halt)
        self.unknown = self.base.get("unknown", False)
        self.started = time.monotonic()
        self.active: work.Run | None = None
        self.active_role: dict | None = None
        self.by_role = {slot: {"calls": 0, "tokens": 0} for slot in ("main", "fast")}
        self.phase = ""   # the turn `refactor_survey.said` sent, its `:repair` too

    def live(self) -> dict | None:
        """The running turn as the survey panel shows it: a recheck is one turn of minutes, and its record
        does not move until the turn ends, so the panel had only a disabled button to go by."""

        run = self.active
        if run is None or run.done:
            return None
        tools = [e for e in list(run.events) if e["kind"] == "tool"]
        return {"phase": self.phase, "since": run.started_at, "tools": len(tools),
                "last": tools[-1]["text"][:160] if tools else "", **(self.active_role or {})}

    def cancel(self) -> None:
        self.halt.set()
        if self.active is not None:
            self.active.halt.set()
            self.active.chat.stop(self.active.halt)

    def charge(self, tokens, usage):
        if type(tokens.get("in")) is not int or type(tokens.get("out")) is not int:
            self.unknown = True
            return
        before = self.budget.used["tokens"]
        self.budget.charge({"input_tokens": tokens["in"], "output_tokens": tokens["out"]})
        usage["tokens"] += self.budget.used["tokens"] - before

    def spent(self) -> dict:
        active = time.monotonic() - self.started - self.budget.aside_ms / 1000
        return {"seconds": round(self.base["seconds"] + active, 1),
                "calls": self.base["calls"] + self.budget.used["calls"],
                "tokens": self.base["tokens"] + self.budget.used["tokens"], "unknown": self.unknown}

    def note(self, **fields) -> dict:
        return self.home.update(self.repo.name, self.rid, spent=self.spent(), **fields)

    def admit(self, run: dict) -> None:
        if run.get("kind") != "survey":
            raise HTTPException(409, "이전 정리·재구성·전면 리팩터링 실행은 읽기만 한다 — 새 모드로 조사해라")

    def ended(self, stop: Stop) -> None:
        """What a stop leaves to clean before it is recorded: nothing here, `[재개]` reuses the worktree."""


def git(repo: Path, *args: str) -> str:
    done = specs.sh(["git", *args], repo, 120)
    if done.returncode:
        raise Stop("git", specs.said(done))
    return done.stdout.strip()


def _real(path: Path) -> str:
    return os.path.normcase(os.path.realpath(path))


def _unlinked(repo: Path, path: Path) -> bool:
    node = Path(os.path.abspath(path))
    try:
        shared = Path(os.path.commonpath((os.path.abspath(repo), node)))
    except ValueError:   # Different Windows drives have no shared prefix.
        shared = None
    while True:
        if node.is_symlink() or is_junction(node):
            return False
        if node == shared or node.parent == shared or node.parent == node:
            return True
        node = node.parent


def valid_worktree(repo: Path, path: Path) -> bool:
    """Only the worktree root itself, sharing this repository's Git common directory."""

    dotgit = path / ".git"
    if not _worktree_location(repo, path) or not path.is_dir() or not dotgit.is_file() \
            or dotgit.is_symlink() or is_junction(dotgit):
        return False
    try:
        top = specs.sh(["git", "rev-parse", "--show-toplevel"], path, 60)
        common = specs.sh(["git", "rev-parse", "--git-common-dir"], path, 60)
        origin = specs.sh(["git", "rev-parse", "--git-common-dir"], repo, 60)
        directory = specs.sh(["git", "rev-parse", "--git-dir"], path, 60)
        metadata = Path(_real(path / directory.stdout.strip()))
        return not (top.returncode or common.returncode or origin.returncode or directory.returncode) \
            and _real(Path(top.stdout.strip())) == _real(path) \
            and _real(path / common.stdout.strip()) == _real(repo / origin.stdout.strip()) \
            and metadata.parent == Path(_real(repo / origin.stdout.strip())) / "worktrees" \
            and _real(metadata / (metadata / "gitdir").read_text(encoding="utf-8").strip()) == _real(dotgit)
    except (OSError, ValueError):
        return False


def _worktree_location(repo: Path, path: Path) -> bool:
    source, target = Path(_real(repo)), Path(_real(path))
    return _unlinked(repo, path) and not source.is_relative_to(target) and not target.is_relative_to(source)


def _remnants(path: Path, files: bool = False, *, worktree_root: Path | None = None,
               links: list[Path] | None = None) -> bool:
    """Allow dependency links only between physical node_modules in this worktree."""

    worktree_root = worktree_root or path.resolve()

    for child in path.iterdir():
        if child.is_symlink() or is_junction(child):
            if not safe_internal_link(child, worktree_root):
                return False
            if links is not None:
                links.append(child)
            continue
        if child.name == ".git" and not files:
            if not child.is_file():
                return False
            pointer = re.fullmatch(r"gitdir:\s*(.+)", child.read_text(encoding="utf-8").strip())
            if not pointer or (child.parent / pointer[1]).exists():
                return False
        elif child.is_dir():
            if not _remnants(child, files or child.name == "node_modules", worktree_root=worktree_root, links=links):
                return False
        elif not files or not child.is_file():
            return False
    return True


def ensure_worktree(repo: Path, path: Path, base: str, *, branch: str = "", label: str = "조사",
                    allow_detached: bool = False) -> Path:
    """Resume an intact worktree without changing edits; recreate only recognized remnants."""

    detail = f"`{path}` 이 올바른 Git 워크트리가 아니다 — 확인하고 치운 뒤 [재개] 하라"
    if not _worktree_location(repo, path):
        raise Stop("worktree", detail)
    if not valid_worktree(repo, path):
        try:
            if path.exists() or path.is_symlink():
                if not path.is_dir() or not _remnants(path):
                    raise Stop("worktree", detail)
                _remove_tree(path)
        except (OSError, UnicodeError) as exc:
            raise Stop("worktree", detail) from exc
        specs.sh(["git", "worktree", "prune"], repo, 60)
        args = ["--detach", str(path), base]
        if branch:
            made = specs.sh(["git", "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"], repo, 30)
            args = [str(path), branch] if not made.returncode else ["-b", branch, str(path), base]
        git(repo, "worktree", "add", *args)
    if branch:
        current = git(path, "rev-parse", "--abbrev-ref", "HEAD")
        if current != branch and not (allow_detached and current == "HEAD"):
            raise Stop("worktree", f"`{path}` 이 후보 브랜치 `{branch}` 가 아니다 — 확인하고 치운 뒤 [재개] 하라")
    elif git(path, "rev-parse", "HEAD") != base:
        raise Stop("worktree", f"`{path}` 이 {label} 기준 커밋이 아니다 — 치운 뒤 [재개] 하라")
    return path


def remove_worktree(repo: Path, path: Path) -> None:
    """Git may unregister a Windows worktree but leave its directory behind."""

    if not _worktree_location(repo, path):
        return
    owned = valid_worktree(repo, path)
    try:
        links = []
        if path.exists() and (not path.is_dir() or not _remnants(path, files=owned, links=links)):
            return
        if owned:
            work.drop_sessions(path)
            # Git for Windows can delete a junction's target first and leave a broken remnant.
            for link in links:
                if is_junction(link):
                    link.rmdir()
                else:
                    link.unlink()
            done = specs.sh(["git", "worktree", "remove", "--force", str(path)], repo, 120)
            if not path.exists() and not done.returncode:
                return
        specs.sh(["git", "worktree", "prune"], repo, 60)
        if _worktree_location(repo, path) and path.is_dir() and _remnants(path, files=owned):
            work.drop_sessions(path)
            _remove_tree(path)
            specs.sh(["git", "worktree", "prune"], repo, 60)
    except (OSError, UnicodeError, RuntimeError):
        return   # An open Windows handle or ACL release failure leaves the directory intact for safe retry.


def _turn_role(run: dict, role: dict | None, effort: str | None) -> tuple[dict, str]:
    role = run["role"] if role is None else role
    return role, (role.get("effort") if effort is None else effort) or ""


def turn(w: Worker, run: dict, text: str, system: str, where: Path, images: tuple = (), write: bool = False,
         tools: str = "Read,Glob,Grep", effort: str | None = None, isolated: bool = False,
         git_check: bool = True, session_key: tuple | None = None, role: dict | None = None,
         role_slot: str = "") -> str:
    if not tools and not write:
        system += "\nWork directly from the supplied evidence. Do not use tools or explore the repository."
    if session_key is None:
        return _turn(w, run, text, system, where, images, write, tools, effort, isolated, git_check, None, role, role_slot)
    from . import ui_sessions

    role, effort = _turn_role(run, role, effort)
    key = (*session_key, role["model"], effort, hashlib.sha256(system.encode()).hexdigest())
    def factory():
        chat = ChatSession(where, write=False, bypass=False, system=system, model=role["model"] or None,
                           effort=effort or None, tools=tools, isolated=isolated)
        omm_header.mark_due(chat)
        return chat
    for attempt in range(2):
        slot, warm = ui_sessions.acquire(key, factory)
        prompt, screens = ui_sessions.prompt(slot, text, warm)
        ok = False
        try:
            result = _turn(w, run, prompt, system, where, images, write, tools, effort, isolated, git_check, slot["chat"], role, role_slot)
            ok = True
            return result
        except Exception as exc:
            if not (warm and attempt == 0 and not w.halt.is_set() and
                    (not slot["chat"].alive or isinstance(exc, Stop) and exc.reason == "host")):
                raise
        finally:
            ui_sessions.release(key, slot, screens, ok, result if ok else "", text)
    raise Stop("host", "session disconnected")


def _chat_for_turn(pooled_chat, where: Path, *, write: bool, system: str, role: dict,
                   effort: str, tools: str, isolated: bool, role_slot: str):
    chat = pooled_chat
    if chat is None:
        chat = ChatSession(where, write=write, bypass=False, system=system, model=role["model"] or None,
                           effort=effort or None, tools=tools, isolated=isolated)
        omm_header.mark_due(chat)
    if role_slot:
        chat.subagent_leaf, chat.reasoning_tier = role_slot, subagent_tiers.CATALOG["ui"][role_slot].tier
    return chat


def _publish_turn_event(w, active, chat, ev, write):
    if w.halt.is_set():
        active.halt.set()
        chat.stop(active.halt)
    active.put({"kind": ev.kind, "text": ev.text, "meta": ev.meta, "session_id": chat.id, "parent_id": None})
    if write and ev.kind == "approval" and "answer" not in ev.meta:
        # The session already refused a write outside `where`; what waits is an edit inside it.
        # Codex names the same edit `fileChange`; one whose paths it never said is not checked, so not allowed.
        tool, paths = ev.meta.get("tool"), (ev.meta.get("input") or {}).get("paths")
        chat.answer(ev.meta["id"], tool in ("Edit", "Write") or tool == "fileChange" and bool(paths))


def _charge_turn(w, chat, sent, tokens, usage):
    if sent and (tokens.get("in") is None or tokens.get("out") is None):
        partial = getattr(chat, "turn_tokens", None)
        if isinstance(partial, dict) and partial:
            tokens = partial
            w.unknown = True
    w.charge(tokens, usage)


def _turn(w: Worker, run: dict, text: str, system: str, where: Path, images: tuple = (), write: bool = False,
          tools: str = "Read,Glob,Grep", effort: str | None = None, isolated: bool = False,
          git_check: bool = True, pooled_chat=None, role: dict | None = None, role_slot: str = "") -> str:
    """One read-only native turn in the worktree `where`, shown in the agent
    pane like any work turn; usage is recorded without a ceiling. It gets read
    tools only — no shell — and must leave HEAD and the tree as it found them.
    Every message of the turn comes back, not the last alone: a hook that has
    the model go on after its report leaves the report's block in an earlier one.
    `images` travel with the text: the `[화면 개선]` critic's screenshots. With
    `write`, the `[화면 개선]` candidate builder's turn: `tools` and no more, the
    tree is its to change, and the server commits what it leaves."""

    try:
        w.budget.call()
    except Cancelled as exc:
        raise Stop("cancelled") from exc
    role, effort = _turn_role(run, role, effort)
    usage = getattr(w, "by_role", {}).get(role_slot, {"calls": 0, "tokens": 0})
    usage["calls"] += 1

    def state() -> tuple[str, str]:
        seen = specs.status(where)
        if seen.returncode:   # two failed reads must never compare equal
            raise Stop("git", seen.stdout.strip()[3:])
        return git(where, "rev-parse", "HEAD"), seen.stdout

    before = state() if git_check else None
    if w.halt.is_set():
        raise Stop("cancelled")
    chat = _chat_for_turn(pooled_chat, where, write=write, system=system, role=role,
                          effort=effort, tools=tools, isolated=isolated, role_slot=role_slot)
    chat.tools = tools   # a write session's own default carries the shell
    # Even the no-map header asks for a code inspection, impossible in an evidence-only turn.
    if tools or write:
        text = omm_header.attach_due(chat, where, text)
    active = work.Run(chat)
    w.active_role = {"slot": role_slot, "model": role["model"], "effort": effort}
    w.active = active
    if w.halt.is_set():
        active.halt.set()
    with _lock:
        work._runs[str(where)] = active
    final, failed, tokens, said = "", "", {}, []
    metrics = {"model": role["model"], "subagent_leaf": role_slot}
    sent = False
    try:
        work.remember(where, "user", text)
        work.feed.put({"kind": "started", "path": str(where), "turn": active.turn})
        sent = True
        for ev in chat.say(text, active.halt, images):
            _publish_turn_event(w, active, chat, ev, write)
            if ev.kind == "compaction" and ev.meta.get("phase") == "completed" and w.area in ("ui", "ui_improve"):
                kinds = (run.get("oneshot") or {}).get("kinds") or tuple(dict.fromkeys(
                    s["kind"] for s in run.get("screens") or [] if isinstance(s, dict) and s.get("kind")))
                steer_text = frontend_design_skills.design_context(kinds, path=where, compacted=True)
                if hasattr(chat, "steer") and chat.steer(steer_text):
                    active.put({"kind": "tool", "text": "압축 뒤 프런트엔드 디자인 스킬을 다시 넣었다",
                                "meta": {}, "session_id": chat.id, "parent_id": None})
            if ev.kind == "progress":
                said.append(ev.text)
            if ev.kind == "done":
                final = ev.text
            if ev.kind in ("done", "error"):
                metrics.update(ev.meta)
                tokens = ev.meta.get("tokens") or {}
                if ev.meta.get("usage_unknown"):
                    w.unknown = True
            if ev.kind == "error" or (ev.kind == "done" and ev.meta.get("error")):
                failed = ev.text or "호스트 오류"
    finally:
        _charge_turn(w, chat, sent, tokens, usage)
        if pooled_chat is None:
            chat.close()
        work.remember(where, "assistant", final, error=failed, steps=work.steps(active.events), turn=active.turn,
                      cell=chat.id, started_at=active.started_at, **tracing.turn_fields(metrics))
        active.finish()
        w.active = None
        w.active_role = None
        work.feed.put({"kind": "work-record", "path": str(where)})
    if failed or active.halt.is_set():
        raise Stop("cancelled" if w.halt.is_set() else "host", failed or "턴이 끊겼다")
    if git_check and not write and state() != before:
        raise Stop("read_only_wrote", "읽기 전용 턴이 저장소를 바꿨다 — 그 상태 위에서는 이어가지 않는다")
    return "\n\n".join([*said, final])


PHASES = dict(refactor_survey.PHASES)


def drive(w: Worker) -> None:
    try:
        while (run := w.home.load(w.repo.name, w.rid))["phase"] in w.home.PHASES:
            if w.halt.is_set() or runtime.stopping.is_set():
                raise Stop("cancelled")
            w.home.PHASES[run["phase"]](w, run)
    except Stop as stop:
        if stop.reason == "cancelled":
            if runtime.stopping.is_set():
                stop = Stop("restart", "서버가 다시 시작됐다 — [재개] 로 잇는다")
            elif not stop.detail:
                stop = Stop("cancelled", "사람이 멈췄다")
        w.ended(stop)
        w.note(state="stopped", stopped={"reason": stop.reason, "detail": stop.detail, "ts": time.time()})
    except Exception as exc:  # a broken worker still owes the run a reason
        errorlog.record(w.area, exc, repo=w.repo.name, run=w.rid)
        w.note(state="stopped", stopped={"reason": "broken", "detail": f"{type(exc).__name__}: {exc}",
                                         "ts": time.time()})
    finally:
        with _lock:
            w.home._workers.pop((w.repo.name, w.rid), None)


def launch(repo: Path, run: dict, make: type[Worker] = Worker) -> None:
    w = make(repo, run)
    key = (repo.name, run["id"])
    with _launching:
        with _lock:
            if runtime.stopping.is_set():
                raise HTTPException(503, "서버가 종료 중이다")
            w.admit(run)
            if key in w.home._workers:
                raise HTTPException(409, w.busy)
        try:
            w.note(state="running", stopped=None)
            with _lock:
                if runtime.stopping.is_set():
                    raise HTTPException(503, "서버가 종료 중이다")
                if key in w.home._workers:
                    raise HTTPException(409, w.busy)
                w.thread = threading.Thread(target=drive, args=(w,), daemon=True)
                w.home._workers[key] = w
                try:
                    w.thread.start()
                except Exception:
                    w.home._workers.pop(key, None)
                    w.thread = None
                    raise
        except Exception as exc:
            restart = runtime.stopping.is_set()
            try:
                w.note(state="stopped", stopped={"reason": "restart" if restart else "start",
                       "detail": "서버가 다시 시작됐다 — [재개] 로 잇는다" if restart else str(getattr(exc, "detail", exc)),
                       "ts": time.time()})
            except Exception as failure:
                errorlog.record(w.area, failure, repo=repo.name, run=w.rid)
            raise


def close_all(wait: bool = True) -> list[threading.Thread]:
    return closed(_workers, wait)


def closed(table: dict, wait: bool) -> list[threading.Thread]:
    """Cancels every worker of `table`, a workflow's own, and with `wait` joins their threads."""

    with _lock:
        workers = list(table.values())
    for w in workers:
        w.cancel()
    threads = [w.thread for w in workers if w.thread is not None and w.thread is not threading.current_thread()]
    for thread in threads if wait else []:
        thread.join()
    return threads


def recover() -> None:
    """At start: a run left running is stopped, for `[재개]`. What the earlier
    workflow left waiting is let go, since nothing runs it again: its unstarted
    cards are set aside (`raw/specs/<repo>/dropped/`) and its steps' holds on
    the repository are released. Its started tasks and records stay as they are."""

    for folder in RUNS.glob("*"):
        for run in listing(folder.name):
            if run["state"] == "running":
                update(folder.name, run["id"], state="stopped",
                       stopped={"reason": "restart", "detail": "서버가 다시 시작됐다 — [재개] 로 잇는다", "ts": time.time()})
    for folder in specs.SPECS.glob("*"):
        for spec in specs.listing(folder.name):
            held = spec.get("refactor") or {}
            if held.get("survey") or not (held.get("mode") in LEGACY or held.get("run")):
                continue
            with specs._files:
                if spec["state"] == "정리됨" and not held.get("run"):
                    specs.aside(folder.name, spec["id"])
                elif held.get("block"):
                    specs.save({**spec, "refactor": {**held, "block": False}})
