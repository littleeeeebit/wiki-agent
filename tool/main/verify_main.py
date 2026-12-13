"""verify_main — try a maintenance fix in the main app, then return the main app to `main`.

Step 3 of `docs/plans/maintenance/0-overview.md`. The maintenance app asks
(`[메인에서 확인]`): it leaves `raw/verify-request.json` in the main checkout.
The main app's card starts it: the main checkout fetches the task's branch
from the maintenance clone, checks out the requested commit detached, and the
window restarts through the update card's path (`restart` in `main.rs`). While
`raw/verifying.json` exists the main app shows `검증 중`, across a crash too,
and the update check reports `verifying` rather than a branch that is not
`main`. `[해결됨]` and `[안 됨]` both write the verdict to the clone's
`raw/verify/<task>.jsonl`, check `main` out again and restart.

Step 5: each time the main app starts on `main`, `record_ran` writes that commit
to `raw/main-ran.json`; the maintenance app's update offer goes no further
(`update.followed`).

Every message is Korean: the owner reads them on the cards.
"""

from __future__ import annotations

import json
import re
import subprocess
import threading
import time
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from agent import cli_command
from common import layout

from . import channels, mobile, update
from .channels import WIKI

router = APIRouter()

REQUEST = "verify-request.json"
VERIFYING = "verifying.json"
VERDICTS = ("해결됨", "안 됨")
RAN = "main-ran.json"   # the `main` commit the main app last started on: as far as the maintenance app follows


def git(root: Path, *args: str, timeout: float = 120) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=timeout)


def read(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    swap = path.with_suffix(".tmp")
    swap.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    swap.replace(path)


def main_of(clone: Path) -> Path | None:
    found = read(clone / "maintenance.json")
    return Path(found["main"]) if found and found.get("main") else None


def verdicts(clone: Path, task: str) -> list[dict]:
    try:
        lines = (clone / "raw" / "verify" / f"{task}.jsonl").read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    return [json.loads(line) for line in lines if line.strip()]


# ---- the maintenance app's side ----

def unverified(spec: dict, head: str) -> str:
    """Why a maintenance problem fix may not merge at `head` yet: it needs the owner's `해결됨` on that very
    commit in the main app (plan step 4). A feature, or any task outside the maintenance app, merges as before."""

    if not channels.MAINTENANCE or (spec.get("source") or {}).get("kind") != "problem":
        return ""
    if any(v.get("verdict") == "해결됨" and v.get("commit") == head for v in verdicts(WIKI, spec["id"])):
        return ""
    return f"문제 고치기는 메인에서 이 커밋({head[:8]})을 [해결됨] 으로 판정해야 머지한다"


def ask(clone: Path, task: str, tree: Path, branch: str) -> dict:
    """Leave the request for `task`'s committed head in the main checkout."""

    main = main_of(clone)
    if main is None:
        raise HTTPException(409, "유지보수 앱에서만 메인 확인을 요청할 수 있습니다")
    if read(main / "raw" / VERIFYING):
        raise HTTPException(409, "메인 앱이 이미 다른 수정을 확인하는 중입니다")
    if git(tree, "status", "--porcelain", "--untracked-files=no").stdout.strip():
        raise HTTPException(409, "작업트리에 커밋하지 않은 변경이 있습니다. 커밋한 뒤 요청하세요")
    commit = git(tree, "rev-parse", "HEAD").stdout.strip()
    if not commit:
        raise HTTPException(409, "작업트리의 커밋을 읽지 못했습니다")
    asked = {"task": task, "branch": branch, "commit": commit, "clone": str(clone), "at": time.time()}
    write(main / "raw" / REQUEST, asked)
    return asked


# ---- the main app's side ----

def record_ran() -> None:
    """The main app came up on `main` at the commit it loaded: the maintenance app may move to it.
    Not while a fix is tried, not on another branch, not in the maintenance app itself."""

    if channels.MAINTENANCE or update.PACKAGED or not update.STARTED or (WIKI / "raw" / VERIFYING).is_file():
        return
    if git(WIKI, "branch", "--show-current", timeout=10).stdout.strip() == "main":
        write(WIKI / "raw" / RAN, {"commit": update.STARTED, "at": time.time()})


def ran_on(main: Path) -> str:
    return (read(main / "raw" / RAN) or {}).get("commit") or ""


def state(main: Path) -> dict:
    return {"request": read(main / "raw" / REQUEST), "verifying": read(main / "raw" / VERIFYING)}


def start(main: Path) -> dict:
    """Check the requested commit out, detached. The record goes first, so a crash after the checkout still shows
    `검증 중` and can return. The restart is the window's (`restart`), after the page asked about running work."""

    raw = main / "raw"
    if read(raw / VERIFYING):
        raise HTTPException(409, "이미 확인 중입니다")
    asked = read(raw / REQUEST)
    if not asked:
        raise HTTPException(409, "확인 요청이 없습니다")
    if main_of(Path(asked["clone"])) != main:
        raise HTTPException(409, "요청한 유지보수 앱이 이 메인 체크아웃을 가리키지 않습니다")
    if git(main, "branch", "--show-current").stdout.strip() != "main":
        raise HTTPException(409, "메인 체크아웃이 main 브랜치에 있을 때만 확인할 수 있습니다")
    if git(main, "status", "--porcelain", "--untracked-files=no").stdout.strip():
        raise HTTPException(409, "메인 체크아웃에 커밋하지 않은 변경이 있습니다")
    fetched = git(main, "fetch", "--quiet", asked["clone"], f"refs/heads/{asked['branch']}")
    if fetched.returncode:
        raise HTTPException(409, f"유지보수 앱에서 브랜치를 가져오지 못했습니다 — {fetched.stderr.strip()[-300:]}")
    if git(main, "merge-base", "--is-ancestor", asked["commit"], "FETCH_HEAD").returncode:
        raise HTTPException(409, "요청한 커밋이 그 브랜치에 없습니다. 유지보수 앱에서 다시 요청하세요")
    if git(main, "cat-file", "-e", f"{asked['commit']}:tool/main/verify_main.py").returncode:
        # Started on it, the main app would have no card to judge with and so no way back to `main`.
        raise HTTPException(409, "이 커밋에는 메인 확인 기능이 없어 돌아올 수 없습니다. main 을 병합한 뒤 다시 요청하세요")
    head = git(main, "rev-parse", "HEAD").stdout.strip()
    write(raw / VERIFYING, {**asked, "from": head, "started": time.time()})
    moved = git(main, "checkout", "--quiet", "--detach", asked["commit"])
    if moved.returncode:
        (raw / VERIFYING).unlink()
        raise HTTPException(409, f"수정 커밋으로 바꾸지 못했습니다 — {moved.stderr.strip()[-300:]}")
    (raw / REQUEST).unlink(missing_ok=True)
    return {**state(main), "failed": prepare(main, head, asked["commit"])}


def judge(main: Path, verdict: str, note: str) -> dict:
    """Write the owner's verdict to the maintenance task, and check `main` out again."""

    raw = main / "raw"
    trying = read(raw / VERIFYING)
    if not trying:
        raise HTTPException(409, "확인 중인 수정이 없습니다")
    row = {"commit": trying["commit"], "verdict": verdict, "note": note.strip(), "at": time.time()}
    log = Path(trying["clone"]) / "raw" / "verify" / f"{trying['task']}.jsonl"
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("a", encoding="utf-8", newline="\n") as out:
        out.write(json.dumps(row, ensure_ascii=False) + "\n")
    back = git(main, "checkout", "--quiet", "main")
    if back.returncode:
        raise HTTPException(409, f"판정은 적었지만 main 으로 돌아가지 못했습니다 — {back.stderr.strip()[-300:]}")
    (raw / VERIFYING).unlink()
    return {**state(main), "failed": prepare(main, trying["commit"], "HEAD")}


def prepare(root: Path, before: str, after: str) -> str:
    """The update's preparation (`update.steps`) for what the switch changed: the restart runs on it."""

    for name, cwd, command in update.steps(git(root, "diff", "--name-only", before, after).stdout.splitlines()):
        if command[0] == "npm":
            command = [*cli_command("npm"), *command[1:]]
        try:
            done = subprocess.run(command, cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                                  errors="replace", timeout=900)
        except (OSError, subprocess.SubprocessError) as exc:
            return f"{name} 실패 — {exc}"
        if done.returncode:
            return f"{name} 실패 — {(done.stderr or done.stdout).strip()[-300:]}"
    return ""


def local(request: Request) -> None:
    if not mobile.local(request):
        raise HTTPException(403, "메인 확인은 PC 에서만 합니다")


_fallback = {}
_fallback_lock = threading.Lock()


def checkout_state(main: Path) -> tuple[str, str]:
    try:
        checkout = layout(main)
        if not checkout or checkout[0] != main:
            raise ValueError
        _, gitdir, common, _ = checkout
        oid = (gitdir / "HEAD").read_text(encoding="utf-8").strip()
        branch = ""
        if oid.startswith("ref: refs/heads/"):
            ref = oid[5:]
            branch = ref[11:]
            if ".." in branch or any(c in branch for c in "\\:"):
                raise ValueError
            try:
                oid = (common / ref).read_text(encoding="utf-8").strip()
            except FileNotFoundError:
                with (common / "packed-refs").open(encoding="utf-8") as packed:
                    for line in packed:
                        if line.startswith(("#", "^")):
                            continue
                        parts = line.split()
                        if len(parts) >= 2 and parts[1] == ref:
                            oid = parts[0]
                            break
        if re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", oid):
            return oid[:8], branch
    except (OSError, RuntimeError, ValueError):
        pass
    # Coalesce concurrent requests even when Git itself times out.
    with _fallback_lock:
        expires, result = _fallback.get(main, (0, ("", "")))
        if time.monotonic() >= expires:
            try:
                result = (git(main, "rev-parse", "--short=8", "HEAD", timeout=10).stdout.strip(),
                          git(main, "branch", "--show-current", timeout=10).stdout.strip())
            except (OSError, subprocess.SubprocessError):
                result = ("", "")
            _fallback[main] = time.monotonic() + 30, result
        return result


@router.get("/api/verify/main")
def main_state() -> dict:
    """The main app's request and trial; read from the maintenance app, where main stands too."""

    if not channels.MAINTENANCE:
        return {"maintenance": False, **state(WIKI)}
    main = main_of(WIKI)
    if main is None:
        return {"maintenance": True, "main": None}
    head, branch = checkout_state(main)
    return {"maintenance": True, "main": {"head": head, "branch": branch, **state(main)}}


@router.post("/api/verify/main/start")
def main_start(request: Request) -> dict:
    local(request)
    return start(WIKI)


@router.post("/api/verify/main/cancel")
def main_cancel(request: Request) -> dict:
    local(request)
    (WIKI / "raw" / REQUEST).unlink(missing_ok=True)
    return state(WIKI)


class Verdict(BaseModel):
    verdict: str = Field(pattern="^(해결됨|안 됨)$")
    note: str = Field(default="", max_length=4000)


@router.post("/api/verify/main/verdict")
def main_verdict(body: Verdict, request: Request) -> dict:
    local(request)
    return judge(WIKI, body.verdict, body.note)


@router.get("/api/verify/task/{task}")
def task_state(task: str) -> dict:
    if not channels.MAINTENANCE:
        return {"maintenance": False}
    main = main_of(WIKI)
    pending = state(main) if main else {}
    return {"maintenance": True, "verdicts": verdicts(WIKI, task),
            **{k: v for k, v in pending.items() if v and v.get("task") == task}}


@router.post("/api/verify/task/{task}")
def task_ask(task: str, request: Request) -> dict:
    from . import specs

    local(request)
    spec = specs.load("wiki-agent", task) if channels.MAINTENANCE else None
    if not spec or not spec.get("worktree"):
        raise HTTPException(409, "작업트리가 있는 유지보수 작업만 메인에서 확인할 수 있습니다")
    return ask(WIKI, task, Path(spec["worktree"]), spec.get("branch") or task)
