"""ui_live — step 5 of `docs/plans/ui-improve/0-overview.md`, Live A: one candidate's worktree running the screen
profile's command, its dev server shown in a frame on the candidate's card.

One at a time: starting another stops the first. It stops on `[끄기]`, when its candidate is adopted or dropped, when
the run's worktrees go (`ui_improve.removed`), when the server shuts down, and after `IDLE` seconds in which no card
asked for its status. A revision round on that candidate edits the same worktree, so the frame shows each edit as the
dev server reloads it; the round still ends as a commit, its shots and the kept check. While it runs, the round leaves
the worktree in place (`held`); when it stops, the worktree goes unless a round is building in it.
"""

from __future__ import annotations

import socket
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

from fastapi import HTTPException, Request

from . import oneshot_look, refactor, specs, ui_candidates, ui_improve
from .query import current_repo

IDLE = 30 * 60
_lock = threading.Lock()
_turn = threading.Lock()   # one start or stop at a time, so no two starts both find nothing to stop
_now: dict | None = None   # the one live dev server: {"rid", "cid", "state", "url", "detail", "seen", "stop", ...}
SHOWN = ("rid", "cid", "state", "url", "detail")


def status() -> dict:
    with _lock:
        if _now is None:
            return {"state": "off"}
        _now["seen"] = time.monotonic()   # a card asking is a card on the screen
        return {k: _now[k] for k in SHOWN}


def held(rid: str, cid: int) -> bool:
    with _lock:
        return _now is not None and (_now["rid"], _now["cid"]) == (rid, cid)


def stop(rid: str | None = None, cid: int | None = None) -> None:
    """The live dev server stopped and waited for, if it is `rid`'s (and `cid`'s) or either is `None`."""

    with _turn:
        stopping(rid, cid)


def stopping(rid: str | None = None, cid: int | None = None) -> None:
    global _now
    with _lock:
        entry = _now
        if entry is None or (rid is not None and entry["rid"] != rid) or (cid is not None and entry["cid"] != cid):
            return
        _now = None
    entry["stop"].set()
    entry["thread"].join(timeout=120)


def allows(headers, parent: str) -> bool:
    """Whether a page answering with `headers` lets the page at origin `parent` frame it."""

    if headers.get("X-Frame-Options"):   # `DENY` and `SAMEORIGIN` both refuse another origin
        return False
    for directive in (headers.get("Content-Security-Policy") or "").split(";"):
        words = directive.split()
        if words and words[0].lower() == "frame-ancestors":
            sources = words[1:]
            return "*" in sources or bool(parent) and (parent in sources or f"{urlsplit(parent).scheme}:" in sources)
    return True


def framed(url: str, parent: str) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=10) as answer:
            return allows(answer.headers, parent)
    except (urllib.error.URLError, OSError):
        return True   # it answered the harness a moment ago; the frame shows what it shows


def answering(url: str) -> bool:
    parts = urlsplit(url)
    try:
        socket.create_connection((parts.hostname, parts.port), timeout=2).close()
        return True
    except OSError:
        return False


def served(entry: dict, repo: Path, run: dict, item: dict) -> None:
    """The thread: the candidate's worktree, its app until a stop, `IDLE` or the app's own exit, then the worktree
    gone unless a round is building in it."""

    path = ui_candidates.place(repo, run["id"], item)
    try:
        ui_candidates.checkout(SimpleNamespace(repo=repo, rid=run["id"]), run, item)
        with tempfile.TemporaryDirectory() as data, \
                oneshot_look.served(path, run["profile"]["command"], Path(data), entry["stop"].is_set) as origin:
            url = origin + ui_candidates.screen_of(run)["path"]
            entry.update(url=url, state="ready" if framed(url, entry["parent"]) else "refused")
            missed = 0   # two misses in a row, ten seconds: a dev server reloading still answers in between
            while not entry["stop"].wait(5) and time.monotonic() - entry["seen"] < IDLE:
                missed = 0 if answering(origin) else missed + 1
                if missed == 2:
                    raise ValueError("개발 서버가 멈췄다 — [실시간 보기] 로 다시 띄운다")
    except (ValueError, RuntimeError, OSError, refactor.Stop) as exc:
        entry.update(state="failed", detail=str(exc))
    finally:
        global _now
        with _lock:   # idle: off; a failure stays to be read until the next start or `[끄기]`
            if _now is entry and entry["state"] != "failed":
                _now = None
        # Under the records' lock, which a revision takes to start its round: it starts after this removal and
        # makes the worktree again, or before this read and keeps it.
        with ui_improve._files:
            now = ui_improve.load(repo.name, run["id"]) or {}
            mine = next((i for i in (now.get("candidates") or {"items": []})["items"] if i["id"] == item["id"]), {})
            if mine.get("state") in ("done", "dropped") and path.exists():
                specs.sh(["git", "worktree", "remove", "--force", str(path)], repo, 120)


# -- The routes ----------------------------------------------------------------

@ui_improve.router.post("/api/ui/runs/{rid}/candidates/{cid}/live")
def start(rid: str, cid: int, request: Request) -> dict:
    """The candidate's dev server, started in the background: `status` follows it from `starting` to `ready`."""

    global _now
    repo = current_repo()
    run, item = ui_candidates.finished(repo, rid, cid)
    if (run.get("candidates") or {}).get("adopted"):
        raise HTTPException(409, "채택한 진단의 후보는 띄우지 않는다")
    entry = {"rid": rid, "cid": cid, "state": "starting", "url": "", "detail": "", "seen": time.monotonic(),
             "stop": threading.Event(), "parent": request.headers.get("origin") or ""}
    entry["thread"] = threading.Thread(target=served, args=(entry, repo, run, item), daemon=True,
                                       name=f"ui-live-{rid}-{cid}")
    with _turn:
        stopping()
        with _lock:
            _now = entry
        entry["thread"].start()
    return status()


@ui_improve.router.get("/api/ui/live")
def read() -> dict:
    return status()


@ui_improve.router.post("/api/ui/live/stop")
def stopped() -> dict:
    stop()
    return status()
