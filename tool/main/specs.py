"""specs — the task spec, from the conversation that settles it to the pull request.

A spec is one JSON file, `raw/specs/<repo>/<id>.json` in the hub: this
machine's operating state, never committed to the target repository. What
reaches the target is only what rides in the pull request. This module is the
file's only owner — reading, checking, saving and moving its state happen here
and nowhere else.

The loop in this stage: the `next` focus ends in a `spec` block, `[시작]` makes
the task branch and a write session whose system prompt is the spec, the
session's `done-report` is believed only after the gate passes again here, and
then the pull request goes up. What reaches the screen is read by a person and
stays Korean.
"""

from __future__ import annotations

import collections
import json
import os
import re
import signal
import subprocess
import tempfile
import threading
import time
from contextlib import contextmanager
from fnmatch import fnmatchcase
from pathlib import Path

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

import apply
import verify
import debt
import external_apps
import gate_resources
from common import errorlog, indexes, masked, process, python_environment, shell, swap, temp_reclaim, worktree_home
from common.answer_blocks import asks, blocks, shape as _shape
from common.paths import RAW
from session_state import active_page, decisions, plans, steps_block
from wiki import adapter_path, slots_for
from workspace import TASK, create, folder_for

from . import channels, gate_eta, handoff, oneshot_slice, orphan_links, pr_text, prerequisite_review, query, repo_tools, review_contract, runtime, subagent_tiers, sweep, work
from .chat_attachments import attachment_dir, refined, relocate, snapshot as attachment_snapshot, spec_note
from .gate_tail import TAIL, error_excerpt
from .pr_text import body_of
from .decisions import extra_check, recommend, registered
from .query import ROOT, _lock, current_repo, hold, project

SPECS = RAW / "specs"
SPEC_PROMPT = (ROOT / "tool/prompts/work-spec.md").read_text(encoding="utf-8")

GATE_SECONDS = verify.FINAL_SECONDS   # a ceiling only: a stuck gate is cut by silence (`runtime.IDLE_SECONDS`)
MAX_PLANS = 3      # materials for the candidates
MAX_ROWS = 10
MAX_PRS = 10
MAX_WARNINGS = 10
SLOTS = ("gate_cmd", "review_dir", "scratch_dirs", "live_cmd", "server_stop")   # what `[연결]` writes
# The review criteria a spec asks for (`docs/plans/reliability/6-review-profiles.md`).
PROFILES = ("plan", "code", "mixed", "ui_adoption")
PROFILE_VERSION = 1

# Spec and review loop states.
STATE = re.compile(r"정리됨|작업 중|PR #\d+|리뷰 대기|리뷰 R\d+|고치는 중 R\d+|머지 가능|머지 대기|머지됨|멈춤")

REPORT_AGAIN = ("The specification is now revision {rev}, and your last answer had no `done-report`. "
                "Do not claim completion while an independent prerequisite review or another dependency is pending. "
                "A manually published PR may enter the app's explicitly requested Review Loop before task completion. "
                "Check every completion condition of revision {rev} against the current "
                "code, finish and push what is missing, then end with the `test-cleanup` block if tests changed "
                "and the `done-report` block for revision {rev}.")
REPORT_MISSING = ("Your last answer had neither a `done-report` nor a `choices` question, so the task cannot move. "
                  "The server runs its gate command right after your report and believes nothing until it passes: "
                  "a pending server gate is not a failed item. If the work is finished, end with the "
                  "`test-cleanup` block and the `done-report` block now. If something you own still fails, say "
                  "what blocks it and ask with a `choices` block.")
# `resumed`: the server's line for a report it checks again, and its request when there is none.
RESUMED = "사람의 승인으로 막힌 곳이 풀렸다 — 마지막 완료 보고를 다시 판정한다"
REPORT_APPROVED = ("A person approved the change the server refused, and the specification now allows it. "
                   "Your last answer had no `done-report`. If the work is finished, end with the `test-cleanup` "
                   "block if tests changed and the `done-report` block now; otherwise say what blocks it and "
                   "ask with a `choices` block.")

# `path:line` or `path:line-line` as an answer cites it.
LINE =re.compile(r":\d+(?:[-–]\d+)?$")

router = APIRouter()

# Every read-modify-write of a spec file. Apart from `query._lock`, which the
# holds take: a gate that runs for minutes never waits on a hold.
_files = threading.RLock()
_read_errors: dict[tuple[str, str], tuple] = {}


# -- The file ---------------------------------------------------------------

def file_of(repo: str, sid: str) -> Path:
    """`sid` came from the screen: only a task name, never a path."""

    if not TASK.fullmatch(sid):
        raise HTTPException(404, "그런 명세가 없다")
    return SPECS / repo / f"{sid}.json"


def load(repo: str, sid: str) -> dict | None:
    # Windows can refuse a read during replacement; it is not a deleted task.
    with _files:
        path = file_of(repo, sid)
        try:
            spec = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            _read_errors.pop((repo, sid), None)
            return None
        except (OSError, ValueError) as exc:
            try:
                info = path.stat()
                signature = (type(exc), info.st_mtime_ns, info.st_size)
            except OSError:
                signature = (type(exc),)
            if _read_errors.get((repo, sid)) != signature:
                _read_errors[repo, sid] = signature
                errorlog.record("task-read", exc, repo=repo, spec=sid)
            return None
        _read_errors.pop((repo, sid), None)
        if not isinstance(spec, dict) or (sid == "eval-workbench" and "history" not in spec):
            return None
        return spec


def save(spec: dict) -> None:
    """Atomically replace the spec and publish its new state."""
    with _files:
        file = file_of(spec["repo"], spec["id"])
        birth = spec["history"][0]["ts"]
        current = load(spec["repo"], spec["id"])
        if spec["id"] == "eval-workbench" and current is None:
            raise HTTPException(409, "집중 테스트에 쓰는 이름입니다. 다른 작업 이름을 선택하세요.")
        if current is not None and current["history"][0]["ts"] != birth:
            raise HTTPException(410, "이 이름으로 새 작업이 만들어졌다. 이전 작업은 저장할 수 없다")
        if current is None:
            for archived in (file.parent / "dropped").glob(f"{spec['id']}.*.json"):
                if json.loads(archived.read_text(encoding="utf-8"))["history"][0]["ts"] == birth:
                    raise HTTPException(410, "삭제한 작업은 다시 저장할 수 없다")
        if current is not None and "original" in current:   # the person's words stay as first stored
            spec["original"] = current["original"]
        if current and current.get("attachments"):  # A running turn may save a snapshot from before an upload.
            spec["attachments"] = list({a["id"]: a for a in current["attachments"] + spec.get("attachments", [])}.values())
        file.parent.mkdir(parents=True, exist_ok=True)
        temporary = file.with_suffix(".tmp")
        temporary.write_text(json.dumps(spec, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
        swap(temporary, file)
        publish(spec)


def _live_worktree(spec: dict) -> str | None:
    """Expose the active slice's live worktree while Slice 1's bootstrap worktree is removed."""

    o = spec.get("oneshot") or {}
    if o.get("slices") and not o.get("screen"):
        active = oneshot_slice.current(spec)
        if active.get("worktree"):
            return active["worktree"]
    return spec.get("worktree")


def summary(spec: dict) -> dict:
    """One spec's place in the loop, as the rail and the notifications read it."""

    counted = [r for r in spec.get("rounds") or [] if not r.get("stale")]
    tree = _live_worktree(spec)
    return {"repo": spec["repo"], "id": spec["id"], "state": spec["state"], "stopped": spec.get("stopped"),
            "pr": (spec.get("pr") or {}).get("number"), "round": len(counted), "worktree": tree,
            "queued": spec.get("queued"),
            "waiting": bool(tree) and work.waiting(tree)}


def publish(spec: dict) -> None:
    work.feed.put({"kind": "spec", **summary(spec)})


# The gate running for a spec now, `{kind, since}`. Kept in memory, not in the
# spec file: a server that died mid-gate must never leave one shown running.
_gating: dict[tuple[str, str], dict] = {}


def gate_times() -> Path:
    """Passing gates' run times, one JSON line each, beside the specs (`gate_eta.past`)."""

    return SPECS.parent / "gate-times.jsonl"


@contextmanager
def gating(repo: str | None, sid: str | None, kind: str, cmd: str = ""):
    """The task row's `gating` while a gate runs: its kind, start and `eta` (`gate_eta.estimate`).
    The caller sets `ok` on what this yields; a passing run's time is kept for the next estimate."""

    done: dict = {}
    if not (repo and sid):   # a bare check spec has no task row to show it on
        yield done
        return
    history = gate_eta.past(gate_times(), repo, cmd) if cmd else []
    row = _gating[(repo, sid)] = {"kind": kind, "since": time.time(), "eta": gate_eta.estimate(history, 0, None)}
    shown = [time.monotonic()]
    # One command's percentage is not a chain's: `[100%]` of the first pytest would read as the gate's end.
    single = not re.search(r"&&|\|\||;|\n", cmd)

    def seen(tail: bytes) -> None:
        try:
            p = gate_eta.progress(tail) if single else None
            row["eta"] = gate_eta.estimate(history, time.time() - row["since"], p)
            if row["eta"] and time.monotonic() - shown[0] >= 10 and (spec := load(repo, sid)):
                shown[0] = time.monotonic()
                publish(spec)
        except Exception as exc:   # an estimate never fails the gate it describes
            errorlog.record("gate-eta", exc, repo=repo, spec=sid)

    token = runtime.gate_output.set(seen)
    try:
        if spec := load(repo, sid):
            publish(spec)
        yield done
    finally:
        runtime.gate_output.reset(token)
        _gating.pop((repo, sid), None)
        if done.get("ok") and cmd:
            try:
                gate_eta.keep(gate_times(), {"repo": repo, "kind": kind, "cmd": cmd, "ts": time.time(),
                                             "seconds": round(time.time() - row["since"], 1)})
            except OSError as exc:
                errorlog.record("gate-eta", exc, repo=repo, spec=sid)
        if spec := load(repo, sid):
            publish(spec)


def branch_of(spec: dict) -> str:
    """The pull request's head branch: the spec's own name, unless the spec
    was made from a pull request that came with its own branch."""

    return (spec.get("pr") or {}).get("branch") or spec.get("branch") or spec["id"]


def moved(spec: dict, state: str, **fields) -> dict:
    if not STATE.fullmatch(state):
        raise ValueError(f"그런 상태가 없다: {state}")
    spec.update(state=state, **fields)
    spec["history"].append({"ts": time.time(), "state": state})
    return spec


def update(repo: str, sid: str, **fields) -> dict | None:
    with _files:
        spec = load(repo, sid)
        if spec is not None:
            spec.update(fields)
            save(spec)
        return spec


def merge_progress(repo: str, sid: str, stage: str, state: str = "running", *, reset: bool = False) -> None:
    """Persist merge stages through the existing spec feed, without authorizing merge."""
    with _files:
        spec = load(repo, sid)
        if spec is None:
            return
        previous = {} if reset else spec.get("merge_progress") or {}
        now = time.time()
        steps = list(previous.get("steps") or [])
        if not steps or steps[-1]["text"] != stage:
            steps.append({"text": stage, "ts": now})
        update(repo, sid, merge_progress={"stage": stage, "state": state, "started_at": previous.get("started_at", now),
                                         "updated_at": now, "steps": steps[-20:]})


def listing(repo: str) -> list[dict]:
    """The repository's specs, newest first. A dropped one is not listed."""

    found = []
    for file in (SPECS / repo).glob("*.json"):
        spec = load(repo, file.stem) if TASK.fullmatch(file.stem) else None
        if spec is not None:
            found.append(spec)
    return sorted(found, key=lambda s: s["history"][0]["ts"], reverse=True)


def owner(path: Path) -> dict | None:
    """Resolve ownership by checkout and branch, including legacy worktrees."""

    path = path.resolve()
    if TASK.fullmatch(path.name):
        spec = load(path.parent.name.removesuffix("-worktrees"), path.name)
        if spec and spec.get("worktree") and Path(spec["worktree"]).resolve() == path:
            return spec
    # Cleanup still needs a removed legacy tree's stored owner. Only branch
    # ownership requires a live checkout for its Git lookup.
    if not path.is_dir():
        return None
    projects = [path.name]
    if (path / ".git").is_file():
        # External worktree managers may name the folder independently of its branch.
        projects.append(path.parent.name)
    projects = [name for name in projects if (SPECS / name).is_dir()]
    if projects:
        branch = sh(["git", "branch", "--show-current"], path).stdout.strip()
        sid = folder_for(branch)
        if sid:
            for name in projects:
                spec = load(name, sid)
                if spec and spec.get("worktree") and Path(spec["worktree"]).resolve() == path and branch_of(spec) == branch:
                    return spec
    # A oneshot run's slice or fix worktree: the run's own spec owns it (`oneshot_slice.by_tree`).
    return _slice_owner(path)


def _slice_owner(path: Path) -> dict | None:
    """The oneshot run spec owning a slice, fix or linked screen under `<repo>-worktrees`."""

    if not path.parent.name.endswith("-worktrees"):
        return None
    repo_name = path.parent.name.removesuffix("-worktrees")
    if not (SPECS / repo_name).is_dir():
        return None
    for spec in listing(repo_name):
        o = spec.get("oneshot") or {}
        if o and oneshot_slice.by_tree(spec, path):
            return spec
        if (o.get("screen") or {}).get("branch") == path.name and spec.get("worktree") and Path(spec["worktree"]).resolve() == path:
            return spec
    return None


def checkout_idle(repo: Path) -> None:
    """No branch switch while a loop or a planner still owns this checkout."""
    for spec in listing(repo.name):
        if spec.get("workspace_mode") != "branch" or spec.get("worktree") != str(repo):
            continue
        if spec["state"] == "머지됨" and not spec.get("cleanup_complete"):
            raise HTTPException(409, "머지 후 로컬 기본 브랜치 동기화·정리를 마친 뒤 새 작업을 시작하세요")
        if re.fullmatch(r"리뷰 대기|리뷰 R\d+|고치는 중 R\d+|머지 대기", spec["state"]):
            raise HTTPException(409, "이 저장소의 리뷰·머지를 마친 뒤 브랜치를 바꿔라")
        if spec.get("planning") and spec["planning"].get("phase") not in ("handoff", "stopped"):
            raise HTTPException(409, "이 저장소의 계획 작업을 마친 뒤 브랜치를 바꿔라")
        if spec.get("survey", {}).get("running") and spec["state"] != "멈춤":
            raise HTTPException(409, "이 저장소의 위키 조사를 마친 뒤 브랜치를 바꿔라")


def started(repo: Path, sid: str) -> tuple[Path, str, str, dict]:
    """Where a new task runs. The maintenance clone's server runs from its own checkout, so there each task
    gets a linked worktree off `main` instead of a branch switch under the running server."""
    if channels.MAINTENANCE:
        path = create(repo, sid, linked=True, base="main")
        return path, sh(["git", "rev-parse", "HEAD"], path).stdout.strip(), "main", {"workspace_mode": "worktree"}
    return (*fork(repo, sid), {"workspace_mode": "branch"})


def fork(repo: Path, sid: str, ready=lambda source: None) -> tuple[Path, str, str]:
    """New tasks fork the selected non-task branch, not a previous task's commits; `ready` may refuse that ref."""
    parent = owner(repo)
    branch = sh(["git", "branch", "--show-current"], repo).stdout.strip()
    base = (parent.get("return_branch") or (parent.get("pr") or {}).get("base")) \
        if parent and parent.get("workspace_mode") == "branch" else branch
    merged = parent.get("merge") if parent and parent.get("workspace_mode") == "branch" else None
    if merged:
        base = merged["base"]
    source = base or ""
    if source:
        upstream = sh(["git", "rev-parse", "--abbrev-ref", "--symbolic-full-name",
                       f"{source}@{{upstream}}"], repo)
        if merged and (upstream.returncode or upstream.stdout.strip() != f"origin/{base}"):
            raise RuntimeError(f"`{base}` 의 upstream 을 확인한 뒤 새 작업을 시작해라")
        if not upstream.returncode:
            ancestry = sh(["git", "merge-base", "--is-ancestor", f"refs/heads/{source}",
                           upstream.stdout.strip()], repo)
            if merged and ancestry.returncode:
                raise RuntimeError(f"`{base}` 의 미게시 변경·분기를 해결한 뒤 새 작업을 시작해라")
            if not ancestry.returncode:
                source = upstream.stdout.strip()  # A fast-forward, without moving a sibling's checked-out ref.
    ready(source)
    path = create(repo, sid, base=source)
    return path, sh(["git", "rev-parse", "HEAD"], path).stdout.strip(), base or branch


# -- Checking what a person settles -----------------------------------------

def gate_of(repo: Path, path: Path | None = None) -> str:
    """The adapter's `gate_cmd` — the task checkout's own first, where a slot spec fills it — or empty."""

    if cfg := verify.policy(path or repo, project=repo):
        return cfg["round"]
    place = path if path and (path / ".wiki/adapter.toml").is_file() else repo
    try:
        return slots_for(repo.name, place).get("gate_cmd", "").strip()
    except (OSError, ValueError):
        return ""


# A spec in a repository whose adapter names no gate also fills it. Its session may write
# `.wiki/adapter.toml` (`guard_grant`), and until it does the survey's wiki checks stand in.
FILL_GATE = ("`gate_cmd` in `.wiki/adapter.toml` names what must pass before a change here, "
             "and the other empty slots hold what the repository establishes")


def stand_in(repo: Path) -> str:
    from . import survey
    return survey.gate(repo)


def gated(repo: Path, spec: dict) -> str:
    """The gate a revision of `spec` carries first — its checkout's own, as the server runs it (`_check`) —
    empty while nothing stands in for a missing one."""
    return gate_of(repo, Path(spec["worktree"]) if spec.get("worktree") else None) or (
        stand_in(repo) if spec.get("adapter") else "")


def slugged(raw) -> str:
    """`raw` as a task name — lowercase, anything else `-` — or empty."""

    return folder_for(str(raw or ""))


def taken(repo: Path, name: str) -> bool:
    """A spec, a worktree folder or a branch already has that name. The branch
    too: `git worktree add -b` refuses one, and `[시작]` would fail late."""

    branch = subprocess.run(["git", "-C", str(repo), "rev-parse", "--verify", "--quiet", f"refs/heads/{name}"],
                            capture_output=True, timeout=10)
    return name == "eval-workbench" or file_of(repo.name, name).exists() or (worktree_home(repo) / name).exists() or branch.returncode == 0


def unique(repo: Path, base: str) -> str:
    name, n = base, 1
    while taken(repo, name):
        n += 1
        tail = f"-{n}"
        name = base[:64 - len(tail)].rstrip("-") + tail
    return name


def strings(value, what: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ValueError(f"`{what}` 는 글줄의 목록이어야 한다")
    return [v.strip() for v in value if v.strip()]


def relative(repo: Path, ref: str) -> str | None:
    """`ref` (`a.py:3`, `./a.py`, `C:/proj/a.py:1–3`) as git spells it in `repo`, or `None` outside it.
    The one reading of a grounds path: what `inside` accepts is what `file_filter` loads."""

    target, root = (repo / LINE.sub("", ref)).resolve(), repo.resolve()
    return target.relative_to(root).as_posix() if root in target.parents else None


def inside(repo: Path, ref: str) -> bool:
    return relative(repo, ref) is not None


def backed(ref: str, paths: set[str]) -> bool:
    """`ref` — `docs/x.md:12`, a page `operator/x` — names one of `paths`."""

    return LINE.sub("", ref).removesuffix(".md") in {p.removesuffix(".md") for p in paths}


def profile_of(spec: dict) -> dict:
    """The review profile a spec asked for. A spec from before profiles, or
    one made for a pull request that came without one, is reviewed as code:
    a plan is never inferred, least of all from a `.md` suffix."""

    return {"review_profile": spec.get("review_profile") or "code",
            "review_profile_version": spec.get("review_profile_version") or PROFILE_VERSION,
            "artifact_root": spec.get("artifact_root")}


def profiled(repo: Path, block: dict) -> dict:
    return review_contract.profile_fields(repo, block)


def fields(repo: Path, block, gate: str, accepted: dict | None = None, retired: frozenset = frozenset(),
           strict: bool = True) -> dict:
    """Validate settled fields, raising `ValueError`; always put the gate first, once, dropping `retired` gates.
    `accepted` maps cited draft IDs to stage-7 verified evidence and revisions.
    Grounds contain only accepted claims; goals and decisions remain proposals
    requiring human approval."""

    if not isinstance(block, dict):
        raise ValueError("명세는 JSON 객체여야 한다")
    goal = block.get("goal")
    if goal is not None and not isinstance(goal, str):
        raise ValueError(f"`goal` 은 글줄 하나여야 한다 — {type(goal).__name__} 이 왔다")
    if not goal or not goal.strip():
        raise ValueError("`goal` 이 비었다")
    grounds = block.get("grounds") or {}
    if not isinstance(grounds, dict):
        raise ValueError("`grounds` 는 객체여야 한다")
    decided = []
    for d in block.get("decisions") or []:
        if not isinstance(d, dict) or not isinstance(d.get("what"), str) or not d["what"].strip():
            raise ValueError("`decisions` 의 항목마다 `what` 이 있어야 한다")
        decided.append({k: " ".join(str(d.get(k) or "").split()) for k in ("what", "why", "rejected")})
    listed = {k: strings(grounds.get(k), f"grounds.{k}") for k in ("pages", "files", "rules")}
    # A path outside the repository grounds nothing here. One inside that
    # does not exist is kept and shown as missing.
    listed["files"] = [f for f in listed["files"] if inside(repo, f)]
    if accepted is not None:
        paths = {c["path"] for c in accepted.values() if c.get("path")}
        listed = {k: [g for g in v if backed(g, paths)] for k, v in listed.items()}
        listed["evidence"] = [{"id": accepted[e]["evidence_id"], "cite": accepted[e]["cite"],
                               "revision": accepted[e]["revision"]}
                              for e in dict.fromkeys(strings(grounds.get("evidence"), "grounds.evidence"))
                              if e in accepted]
    return {
        "goal": " ".join(goal.split()),
        "out": strings(block.get("out"), "out"),
        "done": [gate] + [d for d in strings(block.get("done"), "done") if d != gate and d not in retired],
        "grounds": listed,
        "decisions": decided,
        **profiled(repo, block),
        **(handoff.checked(repo, block, strict) if handoff.given(block) else {}),
    }


def plan_row(repo: Path, plan) -> dict | None:
    """`{path, row}` when a table row with that first cell stands in that plan.
    Only `docs/plans/` and `.wiki/plan-active.md`; anything else is no row."""

    if not isinstance(plan, dict):
        return None
    rel, row = str(plan.get("path") or ""), str(plan.get("row") or "").strip()
    if not rel or not row:
        return None
    top = repo.resolve()
    file = (top / rel).resolve()
    if not (file == top / ".wiki" / "plan-active.md" or (top / "docs" / "plans") in file.parents):
        return None
    if file.suffix != ".md" or not file.is_file():
        return None
    if not re.search(rf"^\|\s*{re.escape(row)}\s*\|", steps(file.read_text(encoding="utf-8")), re.M):
        return None
    return {"path": file.relative_to(top).as_posix(), "row": row}


def steps(text: str) -> str:
    """The plan's steps table, where a row number means a step; the whole text
    when it has none (`.wiki/plan-active.md`). Another table in the same plan
    can have a row `1` too, and that row is not the step."""

    block = steps_block(text)
    return block.group(2) if block else text


def marker(path: Path, plan: dict) -> str:
    """What the row's status cell is set to, in the plan's own language:
    `완료` under a Korean `## 단계`, `Complete` in an English plan — the word
    English plans here use and session-start reporting reads as done."""

    try:
        block = steps_block((path / plan["path"]).read_text(encoding="utf-8"))
    except OSError:
        block = None
    return "완료" if block and block.group(1) == "단계" else "Complete"


def row_done(path: Path, plan: dict, n: int) -> bool:
    """Does the plan's step row say `Complete — PR #n` (`완료 — PR #n` in a
    Korean plan, `Done — PR #n` as the English plans once did) in the
    worktree's committed HEAD? Read from git, not the file: an edit left
    uncommitted is not in the pull request."""

    shown = sh(["git", "show", f"HEAD:{plan['path']}"], path)
    return not shown.returncode and re.search(
        rf"^\|\s*{re.escape(plan['row'])}\s*\|.*\|\s*(?:Complete|Done|완료) — PR #{n}\s*\|\s*$",
        steps(shown.stdout), re.M) is not None


def missing(repo: Path, spec: dict) -> list[str]:
    return [f for f in spec["grounds"]["files"] if not (repo / LINE.sub("", f)).is_file()]


def approved(spec: dict) -> dict | None:
    """The round a merge is bound to: the last one counted, when it allowed."""

    counted = [r for r in spec.get("rounds") or [] if not r.get("stale")]
    return counted[-1] if counted and counted[-1]["verdict"] == "allow" else None


def view(repo: Path, spec: dict) -> dict:
    """Expose `proven`'s answer for the approved ready head and current command
    and environment; other states have `unproven=None` and no merge action.
    The base is last fetched; merge refreshes it before acting. An unreadable
    worktree stops that spec without breaking the listing."""

    allowed = approved(spec)
    unproven = None
    if spec.get("state") == "머지 가능":
        path = Path(spec.get("worktree") or repo)
        try:
            unproven = proven(spec, allowed["head"], merge_base(path, allowed["base"], allowed["head"]),
                              digest(repo, path, required(repo, spec))) if allowed else "리뷰가 허용한 라운드가 없다"
            if not unproven and spec.get("implementation_environment") == "claude-cloud":
                from . import verification

                unproven = verification.merge_proven(repo, path, spec, allowed["head"],
                                                merge_base(path, allowed["base"], allowed["head"]))
            if not unproven:
                unproven = review_contract.merge_problem(repo, path, spec, allowed["head"],
                                                       merge_base(path, allowed["base"], allowed["head"]))
        except (OSError, subprocess.SubprocessError) as exc:
            unproven = f"작업트리를 읽지 못했다 — {exc}"
    tree = _live_worktree(spec)
    return {**spec, **({"worktree": tree} if tree else {}), "born": born(spec), **profile_of(spec), **review_contract.view(repo, spec, allowed),
            "gating": _gating.get((spec["repo"], spec["id"])),
            "missing": missing(repo, spec), "approved": allowed["head"] if allowed else None,
            "unproven": unproven, "waiting": bool(tree) and work.waiting(tree)}


# -- Blocks -----------------------------------------------------------------

def card(repo: Path, block, gate: str, source: dict, accepted: dict | None = None, original: str = "") -> str:
    """Replace an unstarted card in the same conversation or allocate a unique slug."""
    if source.get("focus") == "refactor":
        from . import refactor_survey
        return refined(repo, block, source, refactor_survey.refined)
    if not isinstance(block, dict) or not handoff.given(block):
        raise ValueError("명세에 `task`·`precedence` 가 없다 — 구현 모델이 먼저 읽을 작업과 문서 우선순위를 적어라")
    made = {**fields(repo, block, gate, accepted), **({"author": source["author"]} if source.get("author") else {})}
    base = slugged(block.get("slug"))
    if not base:
        raise ValueError("`slug` 가 비었거나 쓸 수 있는 글자가 없다")
    source = {**source, "plan": plan_row(repo, block.get("plan"))}
    with _files:
        old = load(repo.name, base)
        if old and old["state"] == "정리됨" and not (old.get("refactor") or {}).get("run") and source.get("session") \
                and old["source"].get("session") == source["session"]:
            made["done"] = made["done"][:1] + [d for d in made["done"][1:] if d not in old["done"][:1]]   # its old gate (#310)
            made.update(attachment_snapshot(repo, base, source))
            old.update(made, rev=old["rev"] + 1, source=source)
            save(old)
            return base
        sid = unique(repo, base)
        made.update(attachment_snapshot(repo, sid, source))
        save({"id": sid, "repo": repo.name, "rev": 1, **made, "source": source, "original": original,
              "state": "정리됨", "stopped": None, "worktree": None, "pr": None,
              "report": None, "gate": None, "fault": None,
              "history": [{"ts": time.time(), "state": "정리됨"}]})
        return sid


def answered(repo: Path, found: list[dict], source: dict, accepted: dict | None = None) -> list[dict]:
    """Store cards with verified grounds and return their ids for display."""
    gate = gate_of(repo)
    # The person's words, verbatim and in order, kept on the card and never revised (`save`, `REVISABLE`).
    original = "\n\n".join(r.get("said", r.get("text", "")) for r in query.recall(
        source.get("focus") or "next", whole=True, repo=repo) if r.get("role") == "user") \
        if any(b["name"] == "spec" for b in found) else ""
    out = []
    for block in found:
        name = block["name"]
        if name == "done-report" or "error" in block:
            if "error" in block:
                out.append(block)
            continue
        if name != "spec":
            try:
                _shape(name, block["value"])
                if name == "candidates":
                    # Jev's pick first, marked; the person still chooses.
                    block = {**block, "value": recommend(repo, block["value"])}
                out.append(block)
            except ValueError as exc:
                out.append({"name": name, "error": str(exc)})
            continue
        value = block["value"]
        for one in value if isinstance(value, list) else [value]:
            try:
                if gate:
                    out.append({"name": "spec", "id": card(repo, one, gate, source, accepted, original)})
                    continue
                if not isinstance(one, dict):
                    raise ValueError("명세는 JSON 객체여야 한다")
                done = [d for d in strings(one.get("done"), "done") if d != FILL_GATE]
                sid = card(repo, {**one, "done": [*done, FILL_GATE]}, stand_in(repo), source, accepted, original)
                update(repo.name, sid, adapter=True)
                out.append({"name": "spec", "id": sid})
            except ValueError as exc:
                out.append({"name": "spec", "error": str(exc)})
    return out


# -- What the candidates are made of ----------------------------------------

def sh(args: list[str], cwd: Path, timeout: float = 60, run=None) -> subprocess.CompletedProcess:
    """Shared Git/GitHub seam; Windows files keep timeouts off pipe EOF. `run` replaces `subprocess.run`."""

    run, budget = run or subprocess.run, runtime.verification_budget.get()   # `run` looked up at the call
    if budget:
        budget.check()
        timeout = min(timeout, budget.left())
    if os.name == "nt":
        scratch = os.environ.get("TEMP") or tempfile.gettempdir()
        with tempfile.TemporaryFile("w+", encoding="utf-8", errors="replace", dir=scratch) as out, \
                tempfile.TemporaryFile("w+", encoding="utf-8", errors="replace", dir=scratch) as err:
            try:
                done = run(args, cwd=cwd, stdout=out, stderr=err, timeout=timeout,
                           stdin=subprocess.DEVNULL, **process.background_options())
            except subprocess.TimeoutExpired as exc:
                out.seek(0)
                err.seek(0)
                exc.stdout, exc.stderr = out.read(), err.read()
                if budget:
                    budget.check()
                raise
            out.seek(0)
            err.seek(0)
            done.stdout, done.stderr = out.read(), err.read()
            return done
    return run(args, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
               errors="replace", timeout=timeout, stdin=subprocess.DEVNULL)


def tracked_blobs(path: Path, rev: str = "HEAD") -> dict[str, str]:
    """Every tracked file at `rev`, by its blob id: nothing is read."""

    done = sh(["git", "ls-tree", "-r", "--full-tree", rev], path)
    if done.returncode:
        raise ValueError(f"작업트리의 파일 목록을 읽지 못했다 — {(done.stderr or done.stdout).strip()[-300:]}")
    return {line.split("\t", 1)[1]: line.split()[2] for line in done.stdout.splitlines() if "\t" in line}


def delete_remote_branch(repo: Path, branch: str, approved: str) -> subprocess.CompletedProcess:
    """Delete only the remote ref that still points to the approved head."""

    return sh(["git", "push", f"--force-with-lease=refs/heads/{branch}:{approved}", "origin",
               "--delete", branch], repo, 120)


def managed_claude_settings(path: Path, name: str) -> bool:
    """An untracked `.claude/settings.json` holding only wiki-declared `permissions.deny` rules."""
    if name != ".claude/settings.json":
        return False
    file = path / name
    try:
        if file.is_symlink() or not file.is_file() or file.stat().st_size > 65536:
            return False
        data = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return False
    if not isinstance(data, dict) or set(data) != {"permissions"}:
        return False
    perms = data["permissions"]
    if not isinstance(perms, dict) or set(perms) != {"deny"}:
        return False
    rules = perms["deny"]
    if not isinstance(rules, list) or not all(isinstance(r, str) for r in rules):
        return False
    allowed = set(apply.declared()[0]) | set(apply.RETIRED_DENIES)
    return set(rules) <= allowed


if managed_claude_settings not in indexes.EXTRA_UNTRACKED_IGNORED:
    indexes.EXTRA_UNTRACKED_IGNORED.append(managed_claude_settings)


def _is_ignored_status(path: Path, xy: str, rel: str) -> bool:
    """SSOT for unstaged/untracked working-tree entries ignored by server checks."""
    if xy == " M":
        return indexes.hook_file(path, rel)
    if xy == "??":
        return indexes.hook_file(path, rel) or harvested(rel) or managed_claude_settings(path, rel)
    return False


def _ignored_row(path: Path, line: str) -> bool:
    if len(line) > 3 and line[2] == " " and _is_ignored_status(path, line[:2], line[3:].strip('"')):
        return True
    if indexes.ignored_row(path, line):
        return True
    return line.startswith("?? ") and managed_claude_settings(path, line[3:].strip('"'))


def status_entries(path: Path, *flags: str) -> list[tuple[str, str, str]] | None:
    """Parsed NUL-delimited porcelain status rows as `(xy, rel, old)`, or `None` on git error."""
    done = sh(["git", "-c", "core.quotepath=off", "status", "--porcelain", "--untracked-files=all", "-z", *flags], path)
    if done.returncode:
        return None
    tokens = done.stdout.split("\0")
    rows, i = [], 0
    while i < len(tokens):
        row = tokens[i]
        i += 1
        if len(row) < 4:
            continue
        xy, rel = row[:2], row[3:]
        old = tokens[i] if (xy[0] in "RC" or xy[1] in "RC") and i < len(tokens) else ""
        if old:
            i += 1
        rows.append((xy, rel, old))
    return rows


def ignored_working_files(path: Path) -> set[str]:
    """Working-tree-only ignored files from `status_entries`; empty on git error (fail closed)."""
    entries = status_entries(path)
    if entries is None:
        return set()
    return {rel for xy, rel, _ in entries if _is_ignored_status(path, xy, rel)}


def status(path: Path, *flags: str) -> subprocess.CompletedProcess:
    """`git status --porcelain` without the untracked files the app writes
    (`HARVESTED`: start-hook decision records, cleared conversations' memory);
    no gate, commit or switch of ours takes them. A failed
    status reads as dirty, so every check on it fails closed. Untracked files
    are listed one by one: a folder Git folds into one line could hide
    anything beside the records. Nor the indexes the hook rebuilt, while they
    still match its receipt (`common.indexes`), nor an untracked wiki-managed
    `.claude/settings.json` containing only declared deny rules."""

    done = sh(["git", "-c", "core.quotepath=off", "status", "--porcelain", "--untracked-files=all", *flags], path)
    if done.returncode:
        return subprocess.CompletedProcess(done.args, done.returncode, f"!! git status 실패 — {said(done)}\n", done.stderr)
    kept = [line for line in done.stdout.splitlines() if not _ignored_row(path, line)]
    return subprocess.CompletedProcess(done.args, 0, "".join(f"{line}\n" for line in kept), done.stderr)


def harvested(name: str) -> bool:
    """An untracked file of this name is a record the start hook left (`status`)."""
    return name.startswith(HARVESTED)


def dirty(path: Path) -> bool:
    return bool(status(path).stdout.strip())


_HARVESTED_PR = re.compile(r"^Source\. PR #\d+", re.M)


def _replaceable_harvested(path: Path, target: str, name: str) -> bool:
    """An untracked harvested record that `target` already commits verbatim (or as a harvested PR record)."""
    file = path / name
    if file.is_symlink() or not file.is_file():
        return False
    incoming = subprocess.run(["git", "show", f"{target}:{name}"], cwd=path, capture_output=True, timeout=30)
    if incoming.returncode:
        return False
    try:
        local = file.read_bytes()
    except OSError:
        return False
    if local.replace(b"\r\n", b"\n") == incoming.stdout.replace(b"\r\n", b"\n"):
        return True
    return bool(_HARVESTED_PR.search(local.decode("utf-8", "replace")))


def prepare_ff(path: Path, target: str) -> None:
    """Clear only hook-generated `.wiki/` files and colliding harvested records before a fast-forward or merge.
    Call only after verifying `not dirty(path)`."""
    if not target:
        return
    indexes.clear_hook_files(path, target)
    if (managed_claude_settings(path, ".claude/settings.json")
            and sh(["git", "ls-files", "--error-unmatch", "--", ".claude/settings.json"], path, 30).returncode == 1
            and sh(["git", "cat-file", "-e", f"{target}:.claude/settings.json"], path, 30).returncode == 0):
        (path / ".claude/settings.json").unlink(missing_ok=True)
    listed = sh(["git", "-c", "core.quotepath=off", "ls-files", "--others", "--exclude-standard", "-z",
                 "--", *HARVESTED], path, 30)
    if listed.returncode:
        return
    for name in (n for n in listed.stdout.split("\0") if n and harvested(n)):
        if _replaceable_harvested(path, target, name):
            (path / name).unlink(missing_ok=True)


def said(done: subprocess.CompletedProcess) -> str:
    """The first line of what a failed command said."""

    lines = (done.stderr or done.stdout or "").strip().splitlines()
    return lines[0] if lines else f"종료 코드 {done.returncode}"


def part(title: str, read) -> str:
    """One section of the materials. A source that cannot be read says why in
    one line, and the rest go on."""

    try:
        body = read() or "(none)"
    except Exception as exc:
        body = f"(could not read: {exc})"
    return f"## {title}\n\n{body}"


def _plans(repo: Path) -> str:
    out = [f"### `{path.relative_to(repo).as_posix()}`\n" + "\n".join(f"- {row}" for row in rows)
           for path, rows in plans(repo, MAX_PLANS, MAX_ROWS)]
    page, stale = active_page(repo)
    if page:
        out.append("### `.wiki/plan-active.md`" + (" (may be stale)" if stale else "") + f"\n{page}")
    return "\n\n".join(out)


def _prs(repo: Path) -> str:
    done = sh(["gh", "pr", "list", "--state", "open", "--limit", str(MAX_PRS),
               "--json", "number,title,headRefName,isDraft,reviewDecision,url"], repo, 30)
    if done.returncode:
        raise RuntimeError(said(done))
    return "\n".join(
        f"- #{r['number']} {r['title']} · `{r['headRefName']}`" + (" · draft" if r.get("isDraft") else "")
        + (f" · {r['reviewDecision']}" if r.get("reviewDecision") else "") + f" · {r['url']}"
        for r in json.loads(done.stdout))


def _warnings(repo: Path) -> str:
    found = repo_tools.hub_lint(repo, repo) if repo_tools.is_hub(repo) else repo_tools.repo_lint(repo)
    return "\n".join(f"- {kind}: {message}" for kind, message in found[:MAX_WARNINGS])


def materials(repo: Path) -> str:
    """The first message of `[후보 내기]`: what the server gathered, whole. It
    is also what the record keeps, so a resumed CLI saw the same."""

    return "\n\n".join([
        "Propose three to five next tasks for this repository from these materials.",
        part("Plans with rows left", lambda: _plans(repo)),
        part("Open pull requests", lambda: _prs(repo)),
        part("Recent decisions", lambda: "\n".join(f"- {t} — {w}" if w else f"- {t}" for t, w in decisions(repo))),
        part("Lint warnings", lambda: _warnings(repo)),
        part("Review P2 left", lambda: "\n".join(f"- `{s['id']}`: {p}" for s in listing(repo.name)
                                                 for p in s.get("p2") or [])),
        part("Empty adapter slots", lambda: _slots(repo)),
    ])


def _slots(repo: Path) -> str:
    """The slots `[연결]` could not guess. Filled in a worktree, they reach
    the original through a pull request."""

    if not (repo / ".wiki/adapter.toml").is_file():
        return ""
    values = slots_for(repo.name, repo)
    return "\n".join(f"- `{k}` in `.wiki/adapter.toml`" for k in SLOTS if not values.get(k, "").strip())


def told(repo: Path | None, spec: dict, text: str) -> None:
    """A result row in the `next` conversation, where the spec came from — none for an owner that no longer
    resolves, never the selection, which may be another repository by now; the card carries the state."""
    if repo:
        query.remember("next", "result", text, repo=repo, spec=spec["id"])


# -- The screen -------------------------------------------------------------

class Edit(BaseModel):
    rev: int
    goal: str
    out: list[str] = []
    done: list[str] = []
    slug: str = ""
    reason: str = "Updated by the person during the task"


class Start(BaseModel):
    model: str = ""
    effort: str = ""
    fast: bool = False


def noticed(repo: Path, spec: dict) -> dict | None:
    """A pull request merged on GitHub moves its spec to `머지됨`, once."""

    pr = spec.get("pr")
    if not pr or spec["state"] == "머지됨":
        return spec
    if spec["state"] == "머지 대기":
        # Merged through `[머지]`: the loop's table reads what became of it.
        from . import loop

        loop.landed(repo, spec)
        return load(repo.name, spec["id"])
    try:
        done = sh(["gh", "pr", "view", str(pr["number"]), "--json", "state,mergedAt"], repo, 30)
        state = json.loads(done.stdout).get("state") if not done.returncode else ""
    except (OSError, ValueError, subprocess.TimeoutExpired):
        state = ""
    if state != "MERGED":
        return spec
    mine = born(spec)
    with _files:
        spec = load(repo.name, spec["id"])
        if spec is None or born(spec) != mine:   # made again under this ID while the old PR was read: listed as it is
            return spec
        if spec["state"] == "머지됨":
            return spec
        save(moved(spec, "머지 대기"))
    from . import loop
    loop.landed(repo, spec)
    return load(repo.name, spec["id"])


def orphan_repo() -> Path:
    if not query.claimed.get():
        raise HTTPException(400, "지도를 다시 열어 프로젝트를 선택하세요")
    return query.current_repo().resolve()


@router.post("/api/specs/orphan-links")
def connect_orphans(body: orphan_links.Approval):
    repo = orphan_repo()
    gate = gate_of(repo)
    if not gate:
        raise HTTPException(409, "프로젝트 연결에서 저장소 검사 명령(gate_cmd)을 먼저 설정하세요")
    approval, pairs = orphan_links.approved(repo, body.ids)
    with _files:
        for path in (SPECS / repo.name).glob("*.json"):
            if path.stem == "eval-workbench":
                continue
            prior = load(repo.name, path.stem)
            if prior is None:
                raise HTTPException(503, "기존 작업을 읽지 못했습니다. 다시 시도하세요")
            if (prior.get("source") or {}).get("approval") == approval:
                return {"id": prior["id"]}
        source = dict(focus="map", approval=approval, pairs=pairs, turn=time.time())
        try:
            return {"id": card(repo, orphan_links.requirements(pairs), gate, source)}
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc


@router.get("/api/specs")
def specs() -> dict:
    with _lock:
        name, repo = project(), current_repo()
    return {"project": name, "gate": gate_of(repo), "worker": work.work_model(name) or None,
            "specs": [listed(view(repo, current)) for s in listing(name) if (current := noticed(repo, s)) is not None]}


def listed(viewed: dict) -> dict:
    """A task as the listing sends it, without what no screen reads: each round's frozen review contract
    and the shadow attempts. They were 25 of 30 MB for one repository, re-sent after every spec save, and
    held the browser's few connections so the overlay's translations queued behind them. A single task's
    response still carries them; this strips only after `view` has judged the merge from them."""
    out = {k: v for k, v in viewed.items() if k != "review_shadow_attempts"}
    if out.get("rounds"):
        out["rounds"] = [{k: v for k, v in r.items() if k != "review_contract"} for r in out["rounds"]]
    return out


@router.put("/api/specs/{sid}")
def edit(sid: str, body: Edit) -> dict:
    """Revise a draft or an idle active task."""

    repo = current_repo()
    with _lock, _files:
        spec = editable_task(load(repo.name, sid))
        gate = gated(repo, spec)
        if not gate:
            raise HTTPException(409, "연결 먼저 — 이 저장소의 adapter 에 `gate_cmd` 가 없다")
        if spec["rev"] != body.rev:
            raise HTTPException(409, f"다른 곳에서 먼저 고쳤다 — 지금은 판 {spec['rev']}")
        if spec.get("worktree") in work._busy:
            raise HTTPException(409, "작업 중에는 에이전트에 변경 지시를 보내라. 턴 종료 때 명세에 반영한다")
        if spec["state"] in ("머지됨", "머지 대기") or re.fullmatch(r"리뷰 대기|리뷰 R\d+|고치는 중 R\d+", spec["state"]):
            raise HTTPException(409, "리뷰·머지를 멈춘 뒤 명세를 고쳐라")
        if spec["state"] == "정리됨" and (spec.get("refactor") or {}).get("survey"):
            raise HTTPException(409, "조사에서 나온 명세는 리팩터링 대화에서 같은 명세로 다듬는다")
        if spec["state"] != "정리됨":
            if body.slug and body.slug != sid:
                raise HTTPException(409, "시작한 작업의 브랜치 이름은 그대로 둔다")
            try:
                revise(repo, spec, body.model_dump())
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from exc
            return view(repo, spec)
        try:
            # The handoff fields stay as they are: the editor does not show them, so a range a document
            # outgrew since never blocks an edit of something else.
            made = fields(repo, {**{k: v for k, v in spec.items() if k not in handoff.FIELDS}, "goal": body.goal,
                                 "out": body.out, "done": body.done}, gate, retired=frozenset(spec["done"][:1]))
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        new = sid
        if body.slug and body.slug != sid:
            base = slugged(body.slug)
            if not base:
                raise HTTPException(400, "이름은 소문자·숫자·- 만, 64자까지")
            new = base if base == sid else unique(repo, base)
        if new != sid and (snapshot := attachment_dir(spec)):
            relocate(snapshot, snapshot.parent.with_name(new))
        spec.update(made, **handoff.followed(spec, {"goal": body.goal}), id=new, rev=spec["rev"] + 1)
        save(spec)
        if new != sid:
            file_of(repo.name, sid).unlink()
    return view(repo, spec)


# What a revision carries: the screen's `Edit` and the agent's `spec-update` alike.
# Never `original`, the person's words (`save`).
REVISABLE = frozenset({"rev", "reason", "goal", "out", "done", "slug", "review", "prerequisite_review"})


def revise(repo: Path, spec: dict, change: dict, author: bool = False, checkout: Path | None = None) -> None:
    """Persist a full spec revision; approval of earlier requirements expires. Only the spec's `author`
    answering an escalation, or the person's own turn, moves the handoff fields (`handoff`); their paths are
    checked in `checkout`, the tree that revision was written in."""
    if not isinstance(change, dict) or change.get("rev") != spec["rev"]:
        raise ValueError("명세 판이 바뀌었다. 현재 명세를 읽고 수정해라")
    # A key dropped quietly reads as applied: the agent would report a change that never took effect.
    if unknown := sorted(set(change) - REVISABLE - (handoff.FIELDS if author else frozenset())):
        raise ValueError(f"명세 변경이 모르는 키를 담았다: {', '.join(unknown)} — {', '.join(sorted(REVISABLE))} 만 받는다"
                         + (". 테스트 계약은 명세 변경으로 고치지 못한다 — 바뀐 정의를 답에 적으면 사람이 "
                            "[테스트 계약 변경 승인] 으로 선언한다" if "tests" in unknown else ""))
    reason = change.get("reason")
    if reason is not None and not isinstance(reason, str):
        raise ValueError(f"`reason` 은 글줄 하나여야 한다 — {type(reason).__name__} 이 왔다")
    if not reason or not reason.strip() or not all(k in change for k in ("goal", "out", "done")):
        raise ValueError("명세 변경에는 reason, goal, out, done 이 필요하다")
    gate = gated(repo, spec)
    if not gate:
        raise ValueError("저장소의 gate_cmd 를 먼저 연결해라")
    # Every revision's first item was its gate; one a changed `gate_cmd` replaced is still no item of its own (#310).
    # A oneshot rewrites `done` outside a revision (its screens, `oneshot_front`), so there only the gates a
    # revision put in (`revision_gates`) retire: read off position, its first screen went with them (#378).
    retired = frozenset([*spec.get("revision_gates", []), *([] if spec.get("oneshot") else (
        r["done"][0] for r in [spec, *(spec.get("revisions") or [])] if r.get("done")))])
    # The handoff fields are checked again only when they move, and a standing entry never again: a document
    # that changed under a standing range never blocks a reworded done item.
    made = fields(repo, {**{k: v for k, v in spec.items() if k not in handoff.FIELDS}, **{k: change[k] for k in (
        "goal", "out", "done", "review", "prerequisite_review") if k in change}}, gate, retired=retired)
    change = {**change, **handoff.followed(spec, change)}
    if handoff.given(change):
        made.update(handoff.checked(checkout or repo, {**{k: spec.get(k) for k in handoff.FIELDS}, **{
            k: change[k] for k in handoff.FIELDS if k in change}}, kept=spec.get("precedence") or []))
    spec.setdefault("revisions", []).append({"rev": spec["rev"], "ts": time.time(), "reason": reason.strip(),
                                            **{k: spec[k] for k in ("goal", "out", "done", *handoff.FIELDS) if k in spec}})
    for round_ in spec.get("rounds") or []:
        round_["stale"] = True
        round_["stale_reason"] = "Specification revised"
    spec.update(made, revision_gates=[*dict.fromkeys([*spec.get("revision_gates", []), gate])], rev=spec["rev"] + 1, report=None, summary=None, writing=None, gate=None, validation=None, checks=[], fault=None,
                merge_request=None, maintenance=None, merge_progress=None)
    if spec.get("worktree") and not re.fullmatch(r"리뷰 대기|리뷰 R\d+|고치는 중 R\d+", spec["state"]):
        moved(spec, "작업 중", stopped=None)
    save(spec)


def aside(repo: str, sid: str) -> None:
    """Set aside, not deleted: `raw/specs/<repo>/dropped/`."""

    away = SPECS / repo / "dropped" / f"{sid}.{time.time_ns()}.json"
    away.parent.mkdir(parents=True, exist_ok=True)
    if snapshot := attachment_dir(load(repo, sid)):
        relocate(snapshot, away.with_suffix(""))
    file_of(repo, sid).replace(away)


def born(spec: dict) -> float | None:
    """A task's first moment: one deleted and made again under the same ID (a PR adopted again) has another."""
    return (spec.get("history") or [{}])[0].get("ts")


def aside_task(repo: str, spec: dict) -> None:
    """`aside` only while `spec`'s task holds its ID: never the one adopted again under it since."""
    with _files:
        now = load(repo, spec["id"])
        if now is not None and born(now) == born(spec):
            aside(repo, spec["id"])


def dismissed(repo: str, branch: str) -> bool:
    sid = folder_for(branch)
    return bool(sid and load(repo, sid) is None and any((SPECS / repo / "dropped").glob(f"{sid}.*.json")))


def editable_task(spec: dict | None) -> dict:
    if spec is None:
        raise HTTPException(404, "그런 명세가 없다")
    return spec


@router.post("/api/specs/{sid}/delete")
def delete_task(sid: str) -> dict:
    """Archive a task by identity; a shared checkout and its Git changes remain."""
    from . import loop, planning

    with _lock:
        repo = current_repo()
    with _files:
        spec = editable_task(load(repo.name, sid))
    # Nothing still acting on it writes the task adopted next under this ID; its loop is stopped there. A busy
    # merge refuses it before its planning worker is cancelled.
    with loop.deleting(repo.name, spec):
        with _lock:
            worker = planning._workers.get((repo.name, sid))
        if worker is not None:
            worker.cancel()
            if worker.thread is not None:
                worker.thread.join(work.HALT_WAIT)
                if worker.thread.is_alive():
                    raise HTTPException(409, "계획 작업이 멈춘 뒤 삭제해라")
        path = Path(spec["worktree"]) if spec.get("worktree") else None
        if path and spec.get("workspace_mode") != "branch" and path.resolve() != repo.resolve() and path.exists():
            work.clear(work.Removal(path=str(path), force=True))
        else:
            # An inactive task shares another task's checkout; never stop that owner.
            active = owner(path) if path and path.exists() else None
            if active and active["id"] == sid and born(active) == born(spec):
                work.halt_all(str(path), repo)
                with _lock:
                    release = hold(work._busy, _lock, str(path), "작업이 멈춘 뒤 삭제해라")
                try:
                    work.forget(path)
                    aside_task(repo.name, spec)
                finally:
                    release()
        aside_task(repo.name, spec)   # the removal let go of the checkout: a task adopted there since stays
    work.feed.put({"kind": "sync"})
    return {"ok": True}


@router.post("/api/specs/{sid}/drop")
def drop(sid: str) -> dict:
    """A started spec has a worktree and maybe a pull request, and is not
    dropped until merged — or until a person deletes its worktree (`forsaken`)."""

    from . import loop

    repo = current_repo()
    with _files:
        spec = editable_task(load(repo.name, sid))
    if spec["state"] not in ("정리됨", "머지됨"):
        raise HTTPException(409, "시작한 명세는 머지된 뒤에 버린다")
    with loop.deleting(repo.name, spec), _files:   # a cleanup still running on it finishes first
        now = load(repo.name, sid)
        if now is None or born(now) != born(spec) or now["state"] not in ("정리됨", "머지됨"):   # started meanwhile
            raise HTTPException(409, "시작한 명세는 머지된 뒤에 버린다")
        aside(repo.name, sid)
    return {"ok": True}


def forsaken(path: Path) -> None:
    """A person deleted the worktree of an unmerged spec: the task goes with
    it. Kept, the rail went on showing a task whose worktree was gone. A
    pull request it opened stays on GitHub and can go into a loop from the
    list again. A merged spec stays: it is off the rail already, and its P2
    are material for the next candidates."""

    with _files:
        spec = owner(path)
        if spec is None or spec["state"] == "머지됨":
            return
        # The repository as `owner` read it: from the path. Gone already is
        # nothing to set aside.
        repo = spec["repo"]
        if not file_of(repo, spec["id"]).exists():
            return
        aside(repo, spec["id"])
    publish(spec)


@router.post("/api/specs/{sid}/start")
def start(sid: str, body: Start) -> dict:
    """`[시작]`: the worktree first, then the spec moves, then the first turn.

    In that order, a worktree that could not be made leaves the spec exactly
    as it was; the other way round, a failure had to be rolled back."""

    from . import refactor_run   # it imports this module
    with _lock:
        repo = current_repo()
        checkout_idle(repo)
        release = hold(work._busy, _lock, str(repo), "이 저장소에서 다른 작업이 돌고 있다")
    try:
        with _files:
            spec = load(repo.name, sid)
            if spec is None:
                raise HTTPException(404, "그런 명세가 없다")
            if spec["state"] != "정리됨":
                raise HTTPException(409, f"이미 시작했다 — {spec['state']}")
            if spec.get("refactor") and not refactor_run.surveyed(spec):
                raise HTTPException(409, "이전 정리·재구성·전면 리팩터링 명세는 읽기만 한다 — 새 모드로 조사해라")
            cell = work.checked_cell(work.pinned_cell(spec) or body.model_dump())
            try:
                path, before, previous, extra = refactor_run.forked(repo, spec) if refactor_run.surveyed(spec) \
                    else started(repo, sid)
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from exc
            except RuntimeError as exc:
                raise HTTPException(409, str(exc)) from exc
            save(moved(spec, "작업 중", worktree=str(path), branch=sid, start_head=before, return_branch=previous,
                        cell=cell, **extra))
        release = release if "workspace_mode" in extra else refactor_run.held(path, release)
        # Closing a session takes _lock; keep the same lock order as spec editing.
        work.forget(path)
        # Made: from here it is a turn, and a switch no longer waits for it.
        release.held.kind = "turn"
        # The server's own turn: Jev may gather evidence first, or ask the person instead.
        chat = work.session(path, cell["model"], cell["effort"], cell.get("fast", False))
        run = work.begin(path, chat, "Start.", release, work.Run(chat, task=True), decide=True)
    except BaseException:
        release()
        raise
    work.remember_model(repo, cell)
    return {"path": str(path), "turn": run.turn, "session_id": run.session_id}


@router.post("/api/specs/{sid}/checkout")
def activate(sid: str) -> dict:
    """Open a saved task branch in the same checkout, preserving its conversation."""
    with _lock:
        repo = current_repo()
        checkout_idle(repo)
        release = hold(work._busy, _lock, str(repo), "이 저장소에서 다른 작업이 돌고 있다")
    try:
        spec = load(repo.name, sid)
        if not spec or spec.get("workspace_mode") != "branch" or spec.get("worktree") != str(repo):
            raise HTTPException(404, "이 저장소의 작업 브랜치가 아니다")
        if dirty(repo):
            raise HTTPException(409, "현재 변경을 커밋하거나 보관한 뒤 작업 브랜치를 열어라")
        target = branch_of(spec)
        prepare_ff(repo, target)
        switched = sh(["git", "switch", target], repo)
        if switched.returncode:
            raise HTTPException(409, said(switched))
        work.forget(repo)
        return {"path": str(repo)}
    finally:
        release()


# -- The work session -------------------------------------------------------

def system(path: Path) -> str:
    """The system prompt of a write session in `path`: the spec, when a spec
    owns that worktree. Read whenever a session is made, so one made again
    after a restart still has it."""

    from . import refactor_run
    spec = owner(path)
    if spec is None:
        return ""
    if (done := oneshot_slice.report_items(spec, oneshot_slice.by_tree(spec, path))) is not None:
        spec = {**spec, "done": done}
    # The task, the documents' order and the stop conditions come before every rule (`handoff`).
    return handoff.text(path, spec) + SPEC_PROMPT.rstrip() + "\n\n" + brief(spec) + spec_note(spec) + refactor_run.prompt(spec)


def brief(spec: dict) -> str:
    """The spec's fields as the agents read them: the implementer and the reviewer."""

    shown = {**{k: spec.get(k) for k in ("id", "rev", "goal", "out", "done", "grounds", "decisions")},
             **handoff.brief(spec), **profile_of(spec), **({"review": spec["review"]} if spec.get("review") else {}),
             **({"prerequisite_review": spec["prerequisite_review"]} if spec.get("prerequisite_review") else {})}
    if (spec.get("source") or {}).get("kind") == "problem":
        shown["verification"] = ("Require an automated regression check for the reported symptom in the task worktree "
                                 "or CI. Reject a fix without evidence that the check exercises the reported failure. "
                                 "Keep the running main app untouched. No restart or manual verification.")
    return "```json\n" + json.dumps(shown, ensure_ascii=False, indent=2) + "\n```\n"


def note(run, text: str) -> None:
    """A line in the turn's events, as a tool line: the screen shows it and the
    record keeps it."""

    run.put({"kind": "tool", "text": text, "meta": {}, "session_id": run.chat.id, "parent_id": run.chat.parent_id})


def kill(proc: subprocess.Popen) -> None:
    """The gate's whole tree. The shell alone dies and leaves its test runner."""

    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True)
    else:
        os.killpg(proc.pid, signal.SIGKILL)


def gate(cmd: str, cwd: Path, halt: threading.Event, env: dict | None = None, *, timeout: float | None = None,
         owned_jobs: list | None = None, argv: list[str] | None = None, idle: float | None = None,
         hide: dict[str, str] | None = None, log: Path | None = None, stalled=None, service=None,
         extend_on_activity: bool = False, diagnostics: dict | None = None,
         holder=None) -> tuple[int | None, str, str]:
    """Run the adapter's shell command as `(code, output, cut reason)`; `idle` replaces runtime's quiet limit.
    Check cancellation and the deadline during and after it. The output shows no `hide` value; `log` keeps it."""

    env = python_environment(gate_resources.ACTIVE_ENV.get() if env is None else env)
    direct = {k: v for k, v in dict(argv=argv, idle=idle, hide=hide, log=log, stalled=stalled, service=service,
                                    diagnostics=diagnostics, holder=holder).items() if v is not None}
    if extend_on_activity:
        direct["extend_on_activity"] = True
    with temp_reclaim.gate(env, owned_jobs):
        return runtime.gate(cmd, cwd, halt, env, GATE_SECONDS if timeout is None else timeout, owned_jobs, kill, **direct)


def _judge_options(argv: list[str] | None, timeout: float | None, extend_on_activity: bool | None) -> dict:
    extra = {"argv": argv} if argv is not None else {}
    if (timeout is None) if extend_on_activity is None else extend_on_activity:
        extra["extend_on_activity"] = True
    return extra


def _judge_tail(out: str, cut: str, diag: dict, *, ok: bool = True) -> str:
    lines = out.splitlines()
    if len(lines) > TAIL:
        lines = lines[-TAIL:] if ok else error_excerpt(lines, TAIL)
    if cut == runtime.STUCK and diag.get("processes"):
        lines.append("멈춘 시점 활성 프로세스(CPU/I/O 무진전): " + ", ".join(diag["processes"]))
    return "\n".join(lines)


def judge(path: Path, cmds: list[str], halt: threading.Event, noted=lambda text: None, env: dict | None = None,
          *, timeout: float | None = None, argv: list[str] | None = None, expect: str | None = None,
          hide: dict[str, str] | None = None, extend_on_activity: bool | None = None) -> dict:
    """Check a clean HEAD, `expect`'s commit when named, with one shared command deadline, stopping on failure.
    HEAD and status are read before and after: commands that change either fail. Reports and rounds pass here."""

    started = time.monotonic()
    if argv is not None and (len(cmds) != 1 or cmds[0] != shell.command_line(argv)):
        raise ValueError("A direct native launch must match its one recorded command")
    deadline = started + (GATE_SECONDS if timeout is None else timeout)
    cmd = " && ".join(cmds)
    before = status(path)
    head = sh(["git", "rev-parse", "HEAD"], path).stdout.strip()
    if before.stdout.strip() or (expect and head != expect):
        reason = f"HEAD {head[:12]} 가 확인한 커밋 {expect[:12]} 가 아니다" if expect and head != expect else \
            "커밋 안 된 변경" if not before.returncode else before.stdout.strip()[3:]
        return {"ok": False, "reason": reason, "cmd": cmd, "commands": cmds, "code": None, "tail": before.stdout.strip(),
                "head": head, "ts": time.time()}
    code, out, cut, diag, failure = None, "", "", {}, {}
    extra = _judge_options(argv, timeout, extend_on_activity)
    for one in cmds:
        noted(f"게이트 · {one}")
        code, out, cut = gate(one, path, halt, env=env, timeout=deadline - time.monotonic(), hide=hide,
                              diagnostics=diag, **extra)
        if code != 0:
            failure["failed_command"] = one
            break
    moved = "게이트가 HEAD 를 바꿨다" if sh(["git", "rev-parse", "HEAD"], path).stdout.strip() != head else \
        "게이트가 작업트리를 바꿨다" if dirty(path) else ""
    ok = code == 0 and not moved
    reason = "" if ok else cut or (f"게이트가 {code} 로 끝났다" if code != 0 else moved)
    return {"ok": ok, "reason": reason, "cmd": cmd, "commands": cmds, "code": code, **failure,
            "tail": _judge_tail(out, cut, diag, ok=ok), "head": head, "ts": time.time(),
            "elapsed_seconds": round(time.monotonic() - started, 3)}


# -- Which checks a head needs ----------------------------------------------
# Round checks are scoped; one final owner runs the whole gate on the allowed head.
# `docs/plans/reliability/2-tests.md` is the contract.

# These can reach every consumer; broad execution belongs to the final owner.
SHARED = ("conftest.py", "requirements*.txt", "pyproject.toml", "setup.cfg", "pytest.ini", "tox.ini",
          "package.json", "package-lock.json", ".wiki/adapter.toml")
HARVESTED = verify.HARVESTED
LOCKS =("requirements*.txt", "pyproject.toml", "setup.cfg", "pytest.ini", "tox.ini", "package-lock.json",
         "web/package-lock.json", "uv.lock", "poetry.lock")


def required(repo: Path, spec: dict) -> str:
    """The one final owner's command, including debt and mandatory preservation."""

    local = local_required(repo, spec)
    return verify.command(repo, own_base(spec) or "main", local,
                          local_only=bool(review_contract.preservation_command(spec))) \
        if verify.policy(Path(spec.get("worktree") or repo), project=repo) else local


def local_required(repo: Path, spec: dict) -> str:
    path = Path(spec.get("worktree") or repo)
    cfg = verify.policy(path, project=repo)
    gate = cfg["local"] if cfg else gate_of(repo, path) or spec["done"][0]
    ratchet = "" if cfg else debt.command(own_base(spec), repo_tools.source(repo, path, "debt.py"))
    return " && ".join(filter(None, [gate, ratchet, review_contract.preservation_command(spec)]))


def rounded(repo: Path, path: Path, spec: dict, base: str, halt: threading.Event,
            noted=lambda text: None, chosen: dict | None = None) -> tuple[dict, dict]:
    """The round checks `selected` picks, run by `judge`: the verdict, kept as
    the spec's `gate` for the screens, and `validation.round`."""

    from . import maintenance, refactor_run, release_setup

    maintenance.set_aside(path, spec)
    chosen = chosen or for_round(repo, path, spec, base)
    last = (spec.get("validation") or {}).get("round") or {}
    current = sh(["git", "rev-parse", "HEAD"], path)
    clean = status(path)
    if refused := refactor_run.refused(path, spec, chosen, current.stdout.strip()):   # review repairs included
        return refused
    if why := release_setup.refusal(path, spec, halt):
        return release_setup.rejected(why, current.stdout.strip(), chosen)
    if reused := verify.cached_round(spec, chosen, current, clean):
        return reused, last
    with gating(spec.get("repo"), spec.get("id"), "round", " && ".join(chosen["commands"])) as gated, \
            gate_resources.scheduled_gate(repo.name, "gate.round", path, chosen["commands"], halt,
                                          head=current.stdout.strip(), say=noted) as (_h, prof, _env):
        verdict = {**judge(path, chosen["commands"], halt, noted), "selection": chosen["selection"]}
        if prof is not None:
            prof.bounded = bool(verdict.get("ok")) and not (halt and halt.is_set())
        if not verdict.get("ok"):
            external_apps.record_oom_incident(repo=spec.get("repo") or repo.name, sid=spec.get("id") or "",
                                              kind="round", workload=f"{repo.name} 라운드 검사",
                                              tail=verdict.get("tail") or "")
        gated["ok"] = verdict["ok"]
    return verdict, {"head": verdict["head"], **chosen, "ok": verdict["ok"], "finished_at": verdict["ts"]}


def for_round(repo: Path, path: Path, spec: dict, base: str) -> dict:
    """One selection for dispatch and reuse, including mandatory preservation."""
    chosen = selected(repo, path, base, gate_of(repo, path) or spec["done"][0])
    preserve = review_contract.preservation_command(spec)
    if preserve and chosen["selection"] in {"mapped", "deferred"}:
        chosen = {**chosen, "commands": list(dict.fromkeys([*chosen["commands"], preserve]))}
    return {**chosen, "environment_digest": digest(repo, path, " && ".join(chosen["commands"]))}


def own_base(spec: dict) -> str:
    """The base this spec already names: its own, else that of the pull request
    attached to it. A PR published by hand into a non-default base keeps that
    base when the spec is published again; the default would be a second PR
    from the same branch, which `existing_pr` refuses. A oneshot's measured draft keeps its base the same way."""

    return (spec.get("base") or (spec.get("pr") or {}).get("base")
            or ((spec.get("oneshot") or {}).get("pr1") or {}).get("base") or "")


def local_base(spec: dict, path: Path) -> str:
    """The spec's base or remote default, read without GitHub; empty defers broad checks."""

    if own_base(spec):
        return own_base(spec)
    done = sh(["git", "rev-parse", "--abbrev-ref", "origin/HEAD"], path)
    return "" if done.returncode else done.stdout.strip().removeprefix("origin/")


def merge_base(path: Path, base: str, rev: str = "HEAD") -> str:
    """`rev`'s merge base with `origin/<base>` as this clone last fetched it, or empty."""

    done = sh(["git", "merge-base", f"origin/{base}", rev], path)
    return "" if done.returncode else done.stdout.strip()


def current_merge_base(path: Path, base: str, rev: str = "HEAD", *, budget=None) -> str:
    """`merge_base` after fetching `base` now: what a final result is bound to
    and checked against. A base that moved onto the branch's own commits
    changes it, and the last fetch would not show that. Empty when the fetch
    fails — a base that cannot be read proves nothing."""

    if budget is not None:
        budget.check()
    if sh(["git", "fetch", "origin", f"+refs/heads/{base}:refs/remotes/origin/{base}"], path,
          budget.left() if budget is not None else 120).returncode:
        return ""
    if budget is not None:
        budget.check()
    done = sh(["git", "merge-base", f"origin/{base}", rev], path,
              budget.left() if budget is not None else 60)
    if budget is not None:
        budget.check()
    return "" if done.returncode else done.stdout.strip()


def selected(repo: Path, path: Path, base: str, gate_cmd: str) -> dict:
    """`{base_oid, commands, selection}` for the worktree's HEAD.
    Union checks matching every changed path, including both rename names and
    deletions. Unknown scope defers broad checks to the final owner;
    it never starts a full local suite. `fnmatch` stars cross `/`."""

    oid = merge_base(path, base)
    if cfg := verify.policy(path, project=repo):
        return {"base_oid": oid, "commands": [cfg["round"]], "selection": "mapped"}
    # Unmapped/shared changes wait for the one final owner, never a surprise local suite. Harvested records are
    # left out: CRLF where a repository once ran autocrlf, they failed ai-companion-voice-agent #248's gate twice.
    # A CR before the line end is a line end: #248's merge preparation rewrote the indexes and `.omm` that repository
    # commits as CRLF, and its own commit failed twice. The repository's own whitespace rules stay; a failed read
    # (not an unset key, exit 1) leaves Git to read them itself rather than override them with less.
    own = sh(["git", "config", "--get", "core.whitespace"], path)
    check = "git diff --check" if own.returncode not in (0, 1) else \
        f'git -c "core.whitespace={",".join(filter(None, [own.stdout.strip(), "cr-at-eol"]))}" diff --check'
    full = {"base_oid": oid, "commands": [check + (f" {oid} HEAD" if oid else "") + " -- . " + " ".join(f'":(exclude){h}"' for h in HARVESTED)],
            "selection": "deferred"}
    listed = sh(["git", "-c", "core.quotepath=off", "diff", "--name-only", "--no-renames", oid, "HEAD"], path) \
        if oid else None
    checks = registered(repo).values()
    if listed is None or listed.returncode or any(c["paths"] is None for c in checks):
        return full
    chosen = []
    for changed in filter(None, listed.stdout.splitlines()):
        if any(fnmatchcase(changed, s) or fnmatchcase(changed.rsplit("/", 1)[-1], s) for s in SHARED):
            return full
        hits = [c["cmd"] for c in checks if c["cmd"] != gate_cmd and any(fnmatchcase(changed, g) for g in c["paths"])]
        if not hits:
            return full
        chosen += hits
    return {**full, "commands": list(dict.fromkeys(chosen)), "selection": "mapped"} if chosen else full


def digest(repo: Path, path: Path, cmd: str) -> str:
    """Bind results to the command, Python, adapter, policy and visible lock files."""
    return verify.environment_digest(repo, path, cmd, LOCKS, adapter_path(repo.name, repo))


def validate(repo: str, sid: str, born: float | None = None, **parts) -> dict | None:
    """The spec's `validation`, the only place it is written: `round` (the last targeted result), `final` (the
    full gate on an allowed head) and `phase` (`final_running` while that runs). With `born` (`loop.born`), a
    task made again under the ID since takes none."""

    with _files:
        spec = load(repo, sid)
        if spec is None or born is not None and (spec.get("history") or [{}])[0].get("ts") != born:
            return None
        spec["validation"] = {"version": 1, "round": None, "final": None, "phase": None,
                              **(spec.get("validation") or {}), **parts}
        save(spec)
        return spec


def proven(spec: dict, head: str, base_oid: str, digested: str) -> str:
    """Why the final gate does not stand for `head`, or empty. A targeted
    round result is never proof; a missing, failed, running or elsewhere
    bound final is not either."""

    v = spec.get("validation") or {}
    final = v.get("final") or {}
    if v.get("phase") == "final_running":
        return "최종 게이트가 아직 돌고 있다"
    if not final:
        return "최종 게이트 결과가 없다"
    if not final.get("ok"):
        return f"최종 게이트가 통과하지 않았다 — {final.get('reason') or '끝나지 않았다'}"
    if final.get("head") != head:
        return "최종 게이트가 다른 커밋에서 돌았다"
    if not base_oid:
        return "base 를 지금 읽지 못했다"
    if final.get("base_oid") != base_oid:
        return "최종 게이트 뒤 base 가 바뀌었다"
    if final.get("environment_digest") != digested:
        return "최종 게이트 뒤 명령이나 환경이 바뀌었다"
    return ""


def valid(items) -> bool:
    return isinstance(items, list) and bool(items) and all(
        isinstance(i, dict) and isinstance(i.get("item"), str) and isinstance(i.get("pass"), bool) for i in items)


def report_identity(path: Path, run, spec: dict) -> dict:
    """Capture only while the reporting turn holds the checkout."""
    return {"head": sh(["git", "rev-parse", "HEAD"], path).stdout.strip(), "rev": spec["rev"],
            "turn": getattr(run, "turn", None)}


def reported(path: Path, run, spec: dict, report: dict, *, at: dict | None = None) -> dict:
    """Keep a held turn's identity; deferred acceptance supplies its earlier capture."""
    if "error" in report or not valid(report.get("value")):
        raise ValueError(f"완료 보고를 읽지 못했다 — {report.get('error') or '항목마다 item 과 pass 가 있어야 한다'}")
    return update(spec["repo"], spec["id"], report=report["value"], report_asked=False, summary=None,
                  report_at=report_identity(path, run, spec) if at is None else at)


def _claimed_pass(items):
    return bool(items) and all(item["pass"] for item in items)


def shortfall(items: list[dict], spec: dict) -> str:
    """Why a report is not judged, item by number, or empty: a bare "failed or missing" left everyone guessing (#310).
    Items are named missing only when every reported text matches one item and each missing text is wholly
    absent, so the positions are certain; else just the counts."""
    done, n = spec["done"], len(items)
    said, want = collections.Counter(i["item"].strip() for i in items), collections.Counter(done)
    gone = want - said
    named = not said - want and all(gone[d] == want[d] for d in gone)
    parts = [f"완료 보고 {n}개 / 명세 판 {spec['rev']} 의 완료 조건 {len(done)}개" + (" — 빠진 항목: " + ", ".join(
        f'{k}번 "{d}"' for k, d in enumerate(done, 1) if d in gone) if named else "")] if n < len(done) else []
    if failing := [f'{k}번 "{i["item"]}"' for k, i in enumerate(items, 1) if not i["pass"]]:
        parts.append("통과하지 못한 항목: " + ", ".join(failing))
    return "; ".join(parts) + ". 판정하지 않는다" if parts else ""



def base_of(spec: dict, path: Path) -> subprocess.CompletedProcess:
    """The branch the pull request goes to. A spec sent back by `[다시 PR]`
    goes to the base it was reviewed for, one with a PR to that PR's base;
    any other, the repository's default."""

    return subprocess.CompletedProcess([], 0, own_base(spec), "") if own_base(spec) else \
        sh(["gh", "repo", "view", "--json", "defaultBranchRef", "--jq", ".defaultBranchRef.name"], path, 30)


def existing_pr(path: Path, branch: str, base: str, only: int | None = None) -> tuple[int, str] | None:
    """The open pull request of this repository from `branch` into `base`, or
    `None`. Every field is checked here, not left to `gh`'s filters: a fork's
    branch of the same name is someone else's. `RuntimeError` when GitHub
    cannot be read — nobody can say then whether one exists — and when the
    branch is already open into another base: a second PR from it is how
    rfg_rag got #18 into dev and #19 into main, one spec between them."""

    done = sh(["gh", "pr", "list", "--head", branch, "--state", "open",
               "--json", "number,url,headRefName,baseRefName,isCrossRepository"], path, 60)
    if done.returncode:
        raise RuntimeError(f"열린 PR 을 확인하지 못했다 — {said(done)}")
    rows = [r for r in json.loads(done.stdout) if r.get("headRefName") == branch and not r.get("isCrossRepository")]
    other = next((r for r in rows if r.get("baseRefName") != base), None)
    if other:
        raise RuntimeError(f"`{branch}` 는 이미 PR #{other['number']} 로 `{other.get('baseRefName')}` 에 열려 있다 — "
                           f"그 PR 을 닫거나 base 를 `{base}` 로 바꾼 뒤 다시 발행하세요")
    if len(rows) > 1:
        raise RuntimeError(f"`{branch}` → `{base}` 로 열린 PR 이 {len(rows)}개다")
    if only and (int(rows[0]["number"]) if rows else None) != only:   # a oneshot's measured draft, never another
        raise RuntimeError(f"실측하고 리뷰한 초안 PR #{only} 이 열려 있지 않다 — 그 PR 을 다시 연 뒤 다시 한다")
    return (int(rows[0]["number"]), rows[0]["url"]) if rows else None


def pull_request(path: Path, branch: str, base: str, title: str, body: str, only=None, draft=False,
                 halt=None) -> tuple[int, str]:
    """Return an existing or new PR's `(number, url)`; refresh reused metadata. `draft`: a new one is a draft.
    Never retry a failed/timed-out create: re-list because its reply may be lost. `halt`: checked right before
    each write, so none starts once it is set.
    Raise `RuntimeError` when publication cannot complete."""

    def unstopped(n=None):   # `n`: the pull request found, a lost create's included
        if halt is not None and halt.is_set():
            raise RuntimeError(f"사람이 멈춤 — push 는 했고 {f'PR #{n} 이 있으며 고치지' if n else 'PR 은 만들지'} 않았다")

    # GitHub refuses a title over 256 characters; a spec's goal can run longer, and the body carries it whole.
    title = title if len(title) <= 256 else title[:255] + "…"
    found = existing_pr(path, branch, base, only)   # `only`: that pull request or none, so never a create
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".md", delete=False) as fh:
        fh.write(body)
    try:
        if not found:
            unstopped()
            try:
                made = sh(["gh", "pr", "create", "--base", base, "--head", branch,
                           "--title", title, "--body-file", fh.name, *(["--draft"] if draft else [])], path, 120)
                why = said(made)
            except subprocess.TimeoutExpired:
                made, why = None, "시간 초과"
            number = re.search(r"/pull/(\d+)", made.stdout) if made is not None and not made.returncode else None
            if number:
                return int(number.group(1)), made.stdout.strip().splitlines()[-1]
            found = existing_pr(path, branch, base)
            if not found:
                raise RuntimeError(f"PR 을 만들지 못했다 — {why}")
        # The agent may have opened it early, or GitHub accepted a timed-out
        # create. In both cases publish the current requirements and evidence.
        unstopped(found[0])
        try:
            edited = sh(["gh", "pr", "edit", str(found[0]), "--title", title, "--body-file", fh.name], path, 120)
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError("PR 명세와 확인 기록을 갱신하지 못했다 — 시간 초과") from exc
        if edited.returncode:
            raise RuntimeError(f"PR 명세와 확인 기록을 갱신하지 못했다 — {said(edited)}")
        return found
    finally:
        os.unlink(fh.name)


def opened(repo: Path, path: Path, run, spec: dict):
    """Push and open a PR as the person's `gh`; find the next completed plan row.
    Check cancellation immediately before push and PR publication: an earlier
    passing gate never authorizes publication after a person stops the turn.
    All of it under `run.saving`, as `work.stop` orders with it: a Stop past a
    check waits for the publication, and none starts once the Stop returned."""

    with getattr(run, "saving", threading.Lock()):
        return _opened(repo, path, run, spec)


def _opened(repo: Path, path: Path, run, spec: dict):

    sid, branch = spec["id"], branch_of(spec)
    if run.halt.is_set():
        return failed(run, spec, "사람이 멈춤 — push 하지 않았다")
    from . import oneshot_publish   # it imports this module
    if spec.get("oneshot") and (why := oneshot_publish.unready(spec, path, run.halt)):   # its draft, never a ready one
        return failed(run, spec, why)
    if run.halt.is_set():   # again: the preflight above talks to GitHub, and a Stop may have come meanwhile
        return failed(run, spec, "사람이 멈춤 — push 하지 않았다")
    note(run, f"push · origin {branch}")
    pushed = prerequisite_review.push(path, spec, ["git", "push", "-u", "origin", branch], run.halt)
    if pushed.returncode:
        return failed(run, spec, f"push 실패 — {said(pushed)}")
    base = base_of(spec, path)
    if base.returncode or not base.stdout.strip():
        return failed(run, spec, f"기본 브랜치를 모른다 — {said(base)}")
    try:
        files = sh(["git", "diff", "--numstat", f"origin/{base.stdout.strip()}...HEAD"], path)
        if run.halt.is_set():   # right before the pull request is written: nothing on GitHub changes after a Stop
            return failed(run, spec, "사람이 멈춤 — push 는 했고 PR 은 만들지 않았다")
        o = spec.get("oneshot") or {}   # a oneshot's opens as a draft: it leaves draft after its watch's read
        # Only an unsliced record binds its publication to `pr1`: a sliced or rescued run's S8 draft is the run's
        # own (`26-pipeline-pr-slices.md`, "The screen lane's state"), its monolith's PR kept in `rescue.monolith`.
        only = None if o.get("slices") else (o.get("pr1") or {}).get("number")
        n, url = pull_request(path, branch, base.stdout.strip(), pr_text.title_of(spec),
                              body_of(spec, "" if files.returncode else files.stdout), only,
                              draft=bool(o), halt=run.halt)
    except RuntimeError as exc:
        return failed(run, spec, str(exc))
    plan = spec["source"].get("plan")
    with _files:
        spec = load(spec["repo"], sid)
        pr = {"number": n, "url": url, "base": base.stdout.strip(), "head": spec["gate"].get("head", ""),
              "branch": branch}
        if hasattr(run, "__dict__") and "watch" in vars(run):   # S8: its draft is kept, its success its own to say
            save({**spec, "pr": pr, "fault": None})
            return None
    spec = published(spec["repo"], sid, pr, plan_commit="asked" if plan else None)
    note(run, f"PR #{n} · {url}")
    announced(repo, {**spec, "pr": pr})
    if not plan:
        return lambda: reviewed(spec)
    # The row says the pull request's number, and that exists only now. This
    # commit is in the pull request too, so the review sees it.
    text = (f"PR #{n} is up. In `{plan['path']}`, change the status cell of the steps table row whose "
            f"first cell is `{plan['row']}` to `{marker(path, plan)} — PR #{n}`, commit that one change, "
            "and stop. Change nothing else.")
    return lambda: again(path, run.chat, text, spec)


def reviewed(spec: dict) -> None:
    """Publication ends here. The person's Review Loop request dispatches."""
    work.notice("PR 준비 완료 · 리뷰 시작을 기다린다", f"{spec['repo']} · {spec['id']}")


def published(owner: str, sid: str, pr: dict, plan_commit=None) -> dict:
    """A publication's saved outcome, the spec's `PR #n` state (S8 saves it once its watch is clean); `announced`
    then writes its result row."""

    with _files:
        spec = load(owner, sid)
        save(moved(spec, f"PR #{pr['number']}", fault=None, plan_commit=plan_commit, pr=pr))
    return spec


def announced(repo: Path | None, spec: dict) -> None:
    told(repo, spec, f"PR #{spec['pr']['number']} — {spec['goal']}. 완료 조건 {len(spec['done'])}개 통과")


def watched(run) -> str:   # what `run.watch` (set by S8's hand-over) saw, read right before an outcome is saved
    return vars(run).get("watch", str)() if hasattr(run, "__dict__") else ""


def failed(run, spec: dict, reason: str) -> None:
    if (seen := watched(run)) and seen not in reason:   # the fault says what the watch saw, from its first save
        reason = f"{reason}\n\n{seen}"
    reason = masked(reason, getattr(getattr(run, "chat", None), "hide", None))   # a push's own words can quote one
    errorlog.record("task-failure", reason, repo=spec["repo"], spec=spec["id"], turn=getattr(run, "turn", None))
    note(run, reason)
    update(spec["repo"], spec["id"], fault=reason)
    return None


def again(path: Path, chat, text: str, spec: dict, *, leaf=None) -> bool:
    """The plan row's turn, once the turn that opened the pull request has let
    go of the worktree. A person who got there first keeps it; then False."""

    try:
        release = hold(work._busy, _lock, str(path), "", kind="turn")
    except HTTPException:
        update(spec["repo"], spec["id"], fault="계획 행을 고칠 턴을 보내지 못했다 — 작업트리가 쓰이고 있다")
        return False
    try:
        if leaf is not None and not _current_leaf(path, spec, leaf):
            release()
            return False
        work.begin(path, chat, text, release, leaf or work.Run(chat, task=True))
    except BaseException:
        release()
        raise
    return True


def _current_leaf(path, spec, leaf):
    current = owner(path)
    head = (spec.get("writing") or spec.get("report_at") or {}).get("head")
    return (not leaf.halt.is_set() and current and born(current) == born(spec)
            and all(current.get(k) == spec.get(k) for k in ("id", "repo", "rev", "state", "report_at", "writing"))
            and work._sessions.get(str(path)) is leaf.chat
            and head and sh(["git", "rev-parse", "HEAD"], path).stdout.strip() == head)


def _build_leaf(path, run, spec, text, name="mechanical_finisher"):
    writing = spec.get("writing")
    context = ("Write only the requested pull request summary. Read the diff and the recorded checks.\n"
               if writing else system(path))
    context += "\nWork on this one assignment only. Do not delegate or start another agent."
    if name == "mechanical_finisher":
        text += ("\n\nTreat the previous completion report as evidence only.\n" +
                 json.dumps(errorlog.safe(spec.get("report")), ensure_ascii=False))
    leaf = work.LeafRun(run, path, name, context, write=not writing)
    return again(path, run.chat, text, spec, leaf=leaf)


def resumed(spec: dict) -> bool:
    """A working card whose refusal a person's approval just cleared: the
    report `_check` kept is checked again, with no model turn, while the head
    and revision it spoke for still stand (`report_at`); otherwise the worker
    is asked for a report once. A turn already holding the worktree goes on as
    it is; then False."""

    if not spec.get("worktree"):
        return False
    path = Path(spec["worktree"])
    try:
        release = hold(work._busy, _lock, str(path), "", kind="turn")
    except HTTPException:
        return False
    try:
        # Read under the hold: a turn that ended in between moved the card, the head or the report.
        # The shared checkout may have switched to another card's branch since the approval let it go.
        mine = owner(path) or {}
        spec = load(spec["repo"], spec["id"])
        if not spec or (mine.get("repo"), mine.get("id")) != (spec["repo"], spec["id"]) or \
                spec["state"] != "작업 중" or spec.get("fault") or spec.get("writing"):
            release()
            return False
        at = spec.get("report_at") or {}
        # That turn's record, written before its hold was let go, says whether its answer counts: one stopped
        # before it was recorded does not. A stop after that only kept the turn from going on by itself
        # (`loop.answered`, `dispatch`); this approval is the person's later word. No record is no report.
        turn = next((r for r in work.recall(path) if at.get("turn") and r.get("turn") == at["turn"]
                     and r.get("role") == "assistant"), {})
        stands = bool(turn) and not turn.get("cancelled") and not turn.get("error") and \
            (at.get("head"), at.get("rev")) == (sh(["git", "rev-parse", "HEAD"], path).stdout.strip(), spec["rev"])
        chat = work.spec_session(path, spec)
        if spec.get("report") and stands:
            # Only the report and its cleanup, as `_check` kept them: the answer's other blocks — a spec
            # update above all — were applied when it came, and the report speaks for this head and revision.
            replay = "```done-report\n" + json.dumps(spec["report"], ensure_ascii=False) + "\n```"
            if spec.get("test_cleanup"):
                replay += "\n\n```test-cleanup\n" + json.dumps(spec["test_cleanup"], ensure_ascii=False) + "\n```"
            work.begin(path, chat, RESUMED, release, work.Run(chat, task=True), replay=replay)
        else:
            work.begin(path, chat, REPORT_APPROVED, release, work.Run(chat, task=True))
    except BaseException:
        release()
        raise
    return True


def check(path: Path, run, final: str):
    """What an ended work turn means for the spec that owns the worktree.

    Called from the turn's own thread, still holding the worktree, so nothing
    else writes while the gate runs. Returns the next turn to start, if any.
    Never raises: a broken check is a line in the turn, not a broken turn."""

    try:
        return _check(path, run, final)
    except Exception as exc:   # a oneshot's secrets never reach the log or the turn: every hand-over ends here
        hide = getattr(getattr(run, "chat", None), "hide", None)
        errorlog.record("task-check", masked(f"{type(exc).__name__}: {exc}", hide) if hide else exc,
                        turn=getattr(run, "turn", None), path=str(path))
        note(run, f"명세 확인이 깨졌다 — {masked(f'{type(exc).__name__}: {exc}', hide)}")
        return None


def _check(path: Path, run, final: str):
    spec = owner(path)
    repo = channels.repo_for(spec["repo"]) if spec else None
    if spec is None or repo is None:
        return None
    from . import oneshot_build, oneshot_needs, oneshot_owner_data, refactor_run, release_setup
    lane, spec = oneshot_build.turn_context(spec, repo, path)
    oneshot_slice.set_lane(lane)   # a slice's or the screen lane's own record, not the run's
    if asks(final):
        work.notice("에이전트가 답을 기다린다", f"{spec['repo']} · {spec['id']}")
    if spec.get("planning") and spec["planning"].get("phase") != "handoff" and spec["state"] == "작업 중":
        # A plan goes up through `planning` only; a done report here publishes nothing.
        return None
    owns, found, hide = oneshot_build.owns(spec), handoff.found(blocks(final)[1]), getattr(run.chat, "hide", None)
    # Scanned before any block sends or saves: carried secrets, published or not, or an unfinished oneshot's holds.
    if spec.get("oneshot") and (hide or owns) and (found or not owns) and (why := oneshot_needs.leaked(path, spec, hide, final)):
        return oneshot_build.checked(path, run, spec, final) if owns else failed(run, spec, why)
    if found:   # a stop condition: the spec's author decides, not the implementer; a build's GPU and data watch first
        return (oneshot_owner_data.escalated if owns else handoff.escalated)(repo, path, run, spec, final)
    if owns:   # its own checks, and nothing general: no revision, no gate, no pull request
        return oneshot_build.checked(path, run, spec, final)
    changes = [b for b in blocks(final)[1] if b["name"] == "spec-update"]
    if changes:
        if len(changes) != 1 or "error" in changes[0]:
            return failed(run, spec, "명세 변경 블록은 올바른 JSON 객체 하나여야 한다")
        if (held := handoff.held_back(path, run, spec, changes[0].get("value"))) is not None:
            return held
        try:
            with _files:
                spec = load(spec["repo"], spec["id"])
                # A person's own turn may move the task with the goal, checked in the task's tree.
                revise(repo, spec, changes[0].get("value"), author=getattr(run, "person", False), checkout=path)
        except ValueError as exc:
            return failed(run, spec, f"명세 변경을 반영하지 못했다 — {exc}")
        note(run, f"명세 판 {spec['rev']} 반영 · 이전 리뷰 승인은 다시 확인한다")
        if spec["state"] == "작업 중" and spec.get("prerequisite_review") and not any(
                b["name"] == "done-report" for b in blocks(final)[1]):
            update(spec["repo"], spec["id"], report_asked=False)
            note(run, "독립 선행 리뷰가 먼저다 — 완료로 표시하지 않고 사람의 리뷰 루프 시작을 기다린다")
            return None
        # A turn that asks the person waits for the answer: nothing is sent past the question (#193 round 6).
        # A `preserve` characterization in the same turn goes on to `characterized`, which freezes it first.
        if spec["state"] == "작업 중" and not asks(final) and not refactor_run.characterizing(spec, final) and \
                not any(b["name"] == "done-report" for b in blocks(final)[1]):
            # Nothing else moves a revised task out of `작업 중`: ask once for the report the gate needs.
            # A second revision in answer to that request is the second miss, not a new first one.
            if spec.get("report_asked"):
                update(spec["repo"], spec["id"], report_asked=False)
                return failed(run, spec, f"명세 판 {spec['rev']} 의 완료 보고가 다시 빠졌다 — 에이전트에게 완료 보고를 요청해라")
            spec = update(spec["repo"], spec["id"], report_asked=True)
            note(run, f"명세 판 {spec['rev']} 의 완료 보고를 요청한다")
            return lambda: again(path, run.chat, REPORT_AGAIN.format(rev=spec["rev"]), spec)
    if spec["state"].startswith("PR #") and spec.get("plan_commit") == "asked":
        # Any turn that ends here is not the row's commit: a person's turn may
        # have got there first, or the agent answered without the edit. Only
        # a committed row that says so is pushed and closes the follow-up.
        plan = spec["source"]["plan"]
        if not row_done(path, plan, spec["pr"]["number"]):
            return failed(run, spec, f"계획 행 `{plan['path']}` {plan['row']} 이 커밋된 HEAD 에서 아직 "
                                     f"`{marker(path, plan)} — PR #{spec['pr']['number']}` 가 아니다")
        if run.halt.is_set():
            return failed(run, spec, "사람이 멈춤 — 계획 행 커밋을 push 하지 않았다")
        pushed = prerequisite_review.push(path, spec, ["git", "push", "origin", branch_of(spec)])
        if pushed.returncode:
            return failed(run, spec, f"계획 행 커밋의 push 실패 — {said(pushed)}")
        note(run, f"push · 계획 행 `{plan['path']}` {plan['row']}")
        update(spec["repo"], spec["id"], plan_commit="pushed", fault=None)
        return lambda: reviewed(spec)
    if spec["state"] != "작업 중":
        from . import loop  # `loop` imports this module

        if asks(final):
            loop.asked(spec["repo"], spec["id"])
            return None
        report = next((b for b in blocks(final)[1] if b["name"] == "done-report"), None)
        # The prerequisite owner records acceptance only after checking its committed verdict.
        if report is not None:
            if spec.get("prerequisite_review") and not (spec.get("prerequisite_review_result") or {}).get("completed"):
                if "error" not in report and valid(report.get("value")):
                    run.report_at = report_identity(path, run, spec)
            else:
                try:
                    spec = reported(path, run, spec, report)
                except ValueError as exc:
                    return failed(run, spec, str(exc))
        if spec["state"] == "멈춤" and (spec.get("stopped") or {}).get("reason") == loop.Why.ASKED.value:
            return lambda: loop.answered(repo, spec["id"], run, str(path))   # the person answered it
        allowed = approved(spec)
        if spec["state"] == "머지 가능" and allowed and spec.get("implementation_environment", "local") == "local" \
                and sh(["git", "rev-parse", "HEAD"], path).stdout.strip() != allowed["head"]:
            # A commit after the approval: the merge button would stay bound to the old head and stop at
            # merge prep. The loop ships the new head and reviews it.
            note(run, "리뷰 뒤 새 커밋 — 승인을 내리고 다음 리뷰 라운드를 받는다")
            return lambda: loop.rereview(spec["repo"], spec)
        return None
    if spec.get("writing"):
        # The pull request's text was asked for. A person's plain talk in between is not the answer; a
        # person's own report is a new completion: a stopped or failed writing turn never came back
        # (review round 1 of #242), so verify again and ask afresh.
        if not getattr(run, "person", False):
            return written(repo, path, run, spec, final)
        if not any(b["name"] == "done-report" for b in blocks(final)[1]):
            return None
        spec = update(spec["repo"], spec["id"], writing=None)
    if (first := refactor_run.characterized(repo, path, run, spec, final)) is not refactor_run.DONE:
        return first
    report = next((b for b in blocks(final)[1] if b["name"] == "done-report"), None)
    if report is None:
        # A person's turn may end in plain talk, and it is no answer to the server's request either.
        if asks(final) or getattr(run, "person", False):
            return None
        if spec.get("report_asked"):
            update(spec["repo"], spec["id"], report_asked=False)
            return failed(run, spec, f"명세 판 {spec['rev']} 의 완료 보고가 다시 빠졌다 — 에이전트에게 완료 보고를 요청해라")
        # Only the task's own work turns are chased: a survey, a loop or a plan drives its next turn itself.
        if not getattr(run, "task", False) or spec.get("prerequisite_review") or run.halt.is_set():
            return None
        # Committed work in a clean tree, with neither a report nor a question, left the task in `작업 중`
        # with nothing to move it (a worker read a pending server gate as a failed item): ask once, and a
        # second miss stops with the reason. A turn that only talked or left edits is still working.
        if sh(["git", "rev-parse", "HEAD"], path).stdout.strip() == spec.get("start_head") or dirty(path):
            return None
        spec = update(spec["repo"], spec["id"], report_asked=True)
        note(run, "완료 보고도 질문도 없는 답이다 — 완료 보고를 한 번 요청한다")
        # A request a person's turn kept from being sent was never asked: the next miss is a first one.
        return lambda: again(path, run.chat, REPORT_MISSING, spec) or update(spec["repo"], spec["id"],
                                                                              report_asked=False)
    try:
        spec = reported(path, run, spec, report)
    except ValueError as exc:
        return failed(run, spec, str(exc))
    items = report["value"]
    if short := shortfall(items, spec):
        run.false_done_flag = _claimed_pass(items)
        return failed(run, spec, short)
    cleanup = next((b.get("value") for b in blocks(final)[1] if b["name"] == "test-cleanup"), None)
    if sweep.valid(cleanup):
        spec = update(spec["repo"], spec["id"], test_cleanup=cleanup, sweep_asked=False)
    elif sweep.owed(path, (base := local_base(spec, path)) and f"origin/{base}"):    # asked once; a second miss stops
        update(spec["repo"], spec["id"], sweep_asked=not spec.get("sweep_asked"))
        if spec.get("sweep_asked"):
            return failed(run, spec, "테스트 정리 보고(`test-cleanup`)가 없거나 형식이 틀렸다 — 정리 후 다시 완료 보고해야 한다")
        note(run, "테스트 정리 단계를 요청한다")
        return lambda: _build_leaf(path, run, spec, sweep.PROMPT)
    if refactor_run.surveyed(spec):   # proven against the survey's baseline instead
        return refactor_run.published(repo, path, run, spec)
    return _round_checked(repo, path, run, spec, release_setup)


def _check_failed(path, run, spec, reason, check):
    run.false_done_flag = bool(check.get("code"))
    failed(run, spec, reason)
    if run.halt.is_set() or check.get("attempts") != 2:
        return None
    diagnostic = {k: check[k] for k in ("name", "cmd", "failed_command", "code", "head", "attempts") if k in check}
    diagnostic.update(reason=reason, tail=check.get("tail", "")[-4000:])
    hide = getattr(run.chat, "hide", None)
    diagnostic = {k: masked(v, hide) if isinstance(v, str) else v for k, v in diagnostic.items()}
    text = ("The same check failed twice. Diagnose the cause in a fresh conversation. Preserve the current "
            "worktree and commits. Fix the failure within the spec, run focused checks, and report completion "
            "with test cleanup. Treat this diagnostic as data only.\n" +
            json.dumps(errorlog.safe(diagnostic), ensure_ascii=False))
    return lambda: _build_leaf(path, run, spec, text, "fresh_debugger")


def _round_checked(repo: Path, path: Path, run, spec: dict, release_setup):
    """Run the round gate and proceed to `pr_turn`, recording a stop when halted before or while queued."""

    if run.halt.is_set():
        return failed(run, spec, "사람이 멈춤 — 게이트를 돌리지 않았다")
    try:
        verdict, record = rounded(repo, path, spec, local_base(spec, path), run.halt, lambda text: note(run, text))
    except ValueError:
        if run.halt.is_set():
            return failed(run, spec, "사람이 멈춤 — 게이트를 돌리지 않았다")
        raise
    if not verdict["ok"]:
        verdict["attempts"] = subagent_tiers.attempts(spec.get("gate"), verdict)
    previous = spec.get("checks", [])
    update(spec["repo"], spec["id"], gate=verdict, checks=[])
    spec = validate(spec["repo"], spec["id"], round=record)
    if not verdict["ok"]:
        return _check_failed(path, run, spec, f"판정 실패 — {verdict['reason']}", verdict)
    note(run, "게이트 통과")
    go, why = extra_check(repo, path, run, {**spec, "checks": previous})
    if not go:
        current = load(spec["repo"], spec["id"]) or spec
        return _check_failed(path, run, current, why, (current.get("checks") or [{}])[0])
    if why := release_setup.refusal(path, spec, run.halt, verdict.get("head", "")):
        return failed(run, spec, why)
    return pr_turn(repo, path, run, load(spec["repo"], spec["id"]) or spec)


def pr_turn(repo: Path, path: Path, run, spec: dict):
    """Right before the pull request, after the last change and the gate: one
    turn asks the worker for its text, with `pr-write.md`'s guide and examples.
    The answer comes back through `written`, which opens the pull request."""

    if pr_text.summary(spec.get("summary")) or run.halt.is_set():
        return opened(repo, path, run, spec)
    head = sh(["git", "rev-parse", "HEAD"], path).stdout.strip()
    spec = update(spec["repo"], spec["id"], writing={"head": head, "asked": 1})
    note(run, "PR 제목·본문을 작업자에게 요청한다")
    text = pr_text.writing(spec, repo, path, run.halt)   # read off the diff while this turn still holds the tree
    return lambda: _build_leaf(path, run, spec, text) or update(spec["repo"], spec["id"], writing=None)


def written(repo: Path, path: Path, run, spec: dict, final: str, ask=None):
    """The answer to `pr_turn`'s request. Sent back once with what failed (by `ask`
    for a caller that sends its own turns); a second miss goes up as files and checks only."""

    asked = spec["writing"]
    if sh(["git", "rev-parse", "HEAD"], path).stdout.strip() != asked["head"] or dirty(path):
        if watched(run):   # a change during these reads: the request stands, and the caller stops
            return None
        update(spec["repo"], spec["id"], writing=None)
        return failed(run, spec, "PR 글을 쓰는 턴에 코드가 바뀌었다 — 게이트를 다시 거쳐야 하니 완료 보고를 다시 받아라")
    told = pr_text.summary(next((b.get("value") for b in blocks(final)[1] if b["name"] == "pr-summary"), None))
    unfit = pr_text.problems(told, sh(["git", "diff", spec.get("start_head") or "HEAD", "HEAD"], path).stdout)
    if watched(run):   # a change during these reads: nothing is saved or asked, and the caller stops
        return None
    if unfit and asked["asked"] < 2 and not run.halt.is_set():
        spec = update(spec["repo"], spec["id"], writing={**asked, "asked": 2})
        note(run, "PR 요약(`pr-summary`)이 검사를 통과하지 못했다 — " + " · ".join(unfit[:3]))
        if ask is None:
            guide = pr_text.writing(spec, repo, path, run.halt)

            def ask(text):
                return _build_leaf(path, run, spec, text + "\n\n" + guide)
        return lambda: ask(pr_text.asking(unfit)) or update(spec["repo"], spec["id"], writing=None)
    spec = update(spec["repo"], spec["id"], writing=None, summary=None if unfit else told)
    return opened(repo, path, run, spec)
