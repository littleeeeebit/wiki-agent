"""ui_live — step 5 of `docs/plans/ui-improve/0-overview.md`, Live A: one candidate's worktree running the screen
profile's command, its dev server shown in a frame on the candidate's card.

One at a time: starting another stops the first. It stops on `[끄기]`, when its candidate is adopted or dropped, when
the run's worktrees go (`ui_improve.removed`), when the server shuts down, and after `IDLE` seconds in which no card
asked for its status. A revision round on that candidate edits the same worktree, so the frame shows each edit as the
dev server reloads it; the round still ends as a commit, its shots and the kept check. While it runs, the round leaves
the worktree in place (`held`); when it stops, the worktree goes unless a round is building in it.
"""

from __future__ import annotations

import contextlib
import socket
import socketserver
import tempfile
import threading
import time
import urllib.error
import urllib.request
from contextvars import copy_context
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

from fastapi import HTTPException, Request

from . import oneshot_look, refactor, ui_browser, ui_candidates, ui_capture, ui_improve, ui_scan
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


# -- The relay -----------------------------------------------------------------
# Between the frame and the dev server: each page it serves carries the picker (`ui_pick.js`), so the card can ask
# which element a person clicked. A WebSocket, the dev server's reload channel, passes through untouched; every
# other request goes upstream as `Connection: close` and uncompressed, so a page is read whole and changed in one
# place; any other answer, an event stream too, passes on as it arrives.

PICK = (Path(__file__).with_name("ui_pick.js")).read_bytes()
SCRIPT = b'<script src="/__ui_pick.js"></script>'


def received(sock: socket.socket) -> bytes:
    data = b""
    while b"\r\n\r\n" not in data:
        chunk = sock.recv(65536)
        if not chunk:
            break
        data += chunk
    return data


def dechunked(body: bytes) -> bytes:
    out = b""
    while body:
        size, _, body = body.partition(b"\r\n")
        n = int(size.split(b";")[0] or b"0", 16)
        if n == 0:
            break
        out, body = out + body[:n], body[n + 2:]
    return out


def injected(answer: bytes) -> bytes:
    """An upstream answer, its HTML carrying the picker."""

    head, _, body = answer.partition(b"\r\n\r\n")
    lines = head.split(b"\r\n")
    fields = {line.split(b":", 1)[0].strip().lower(): line.split(b":", 1)[1].strip() for line in lines[1:] if b":" in line}
    if b"text/html" not in fields.get(b"content-type", b""):
        return answer
    if b"chunked" in fields.get(b"transfer-encoding", b"").lower():
        body = dechunked(body)
    at = body.lower().find(b"</head>")
    body = body[:at] + SCRIPT + body[at:] if at >= 0 else SCRIPT + body
    kept = [line for line in lines[1:]
            if line.split(b":", 1)[0].strip().lower() not in (b"content-length", b"transfer-encoding")]
    # ponytail: a policy whose `script-src` holds only hashes or nonces refuses the picker; the frame still shows
    return b"\r\n".join([lines[0], *kept, b"Content-Length: %d" % len(body), b"", body])


def piped(a: socket.socket, b: socket.socket) -> None:
    def copy(src, dst):
        try:
            while chunk := src.recv(65536):
                dst.sendall(chunk)
        except OSError:
            pass
        finally:
            for s in (src, dst):
                with contextlib.suppress(OSError):
                    s.shutdown(socket.SHUT_RDWR)

    back = threading.Thread(target=copy, args=(b, a), daemon=True)
    back.start()
    copy(a, b)
    back.join()


class Relayed(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        got = received(self.request)
        head, _, rest = got.partition(b"\r\n\r\n")
        if not head:
            return
        lines = head.decode("latin-1").split("\r\n")
        target = (lines[0].split(" ") + ["", ""])[1]
        if target.split("?")[0] == "/__ui_pick.js":
            self.request.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: text/javascript\r\nCache-Control: no-store\r\n"
                                 b"Connection: close\r\nContent-Length: %d\r\n\r\n" % len(PICK) + PICK)
            return
        fields = [line for line in lines[1:] if line]
        try:
            up = socket.create_connection(self.server.target, timeout=10)
        except OSError:
            return
        with up:
            if any(f.lower().startswith("upgrade:") for f in fields):
                up.settimeout(None)   # a reload channel sits idle for as long as nothing changes
                up.sendall(got)
                piped(self.request, up)
                return
            up.settimeout(300)   # a dev server's first request may compile for a while
            sent = [f for f in fields if f.split(":")[0].strip().lower() not in ("accept-encoding", "connection",
                                                                                   "keep-alive")]
            up.sendall("\r\n".join([lines[0], *sent, "Accept-Encoding: identity", "Connection: close", "", ""])
                       .encode("latin-1") + rest)
            length = next((int(f.split(":", 1)[1]) for f in fields if f.lower().startswith("content-length:")), 0)
            # ponytail: a chunked request body is not relayed; a dev page sends none to its own server
            while len(rest) < length and (chunk := self.request.recv(65536)):
                rest += chunk
                up.sendall(chunk)
            answer = received(up)
            if b"text/html" not in answer.partition(b"\r\n\r\n")[0].lower():
                up.settimeout(None)   # an event stream stays open: each part goes on as it comes
                self.request.sendall(answer)
                while chunk := up.recv(65536):
                    self.request.sendall(chunk)
                return
            while chunk := up.recv(65536):   # only a page is held whole, to carry the picker
                answer += chunk
            self.request.sendall(injected(answer))


class Relay(socketserver.ThreadingTCPServer):
    daemon_threads = True

    def __init__(self, origin: str):
        parts = urlsplit(origin)
        self.target = (parts.hostname, parts.port)
        super().__init__(("127.0.0.1", 0), Relayed)
        threading.Thread(target=self.serve_forever, daemon=True, name="ui-live-relay").start()

    @property
    def origin(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}"

    def close(self) -> None:
        self.shutdown()
        self.server_close()


def answering(url: str) -> bool:
    parts = urlsplit(url)
    try:
        socket.create_connection((parts.hostname, parts.port), timeout=2).close()
        return True
    except OSError:
        return False


def _setup(origin, script, stop):
    if stop.is_set():
        return

    from playwright.sync_api import Error

    def initialize(browser):
        # A disconnect can follow a successful write. Keep the shared browser's retry from replaying it.
        try:
            ui_capture.setup_app(browser, origin, script, halt=stop)
        except (ValueError, refactor.Stop) as exc:
            return exc

    try:
        context = copy_context()
        failure = ui_browser.run(lambda browser: context.run(initialize, browser))
    except Error as exc:
        raise ValueError(ui_capture.diagnostic(str(exc))) from exc
    if failure is not None:
        raise failure


def served(entry: dict, repo: Path, run: dict, item: dict) -> None:
    """The thread: the candidate's worktree, its app until a stop, `IDLE` or the app's own exit, then the worktree
    gone unless a round is building in it."""

    path = ui_candidates.place(repo, run["id"], item)
    try:
        ui_candidates.checkout(SimpleNamespace(repo=repo, rid=run["id"]), run, item)
        if shown := (item.get("variants") or {}).get("shown"):   # the variant on show when it last ran
            refactor.git(path, "checkout", "-q", "--detach", item["variants"]["items"][shown - 1]["commit"])
        with tempfile.TemporaryDirectory() as data, \
                ui_scan.application(path, run["profile"]["command"], Path(data), entry["stop"].is_set, run["profile"]) as origin, \
                contextlib.closing(Relay(origin)) as relay:
            if run["profile"].get("seed"):   # the data the shots were taken with; a `ready` script is the person's
                oneshot_look.seeded(path, origin, run["profile"]["seed"])
            if run["profile"].get("setup"):
                _setup(origin, run["profile"]["setup"], entry["stop"])
            if entry["stop"].is_set():
                return
            # The first picked screen; the card opens another one's path on the same origin.
            url = relay.origin + ui_candidates.screens_of(run)[0]["path"]
            entry.update(url=url, state="ready" if framed(url, entry["parent"]) else "refused")
            missed = 0   # two misses in a row, ten seconds: a dev server reloading still answers in between
            while not entry["stop"].wait(5) and time.monotonic() - entry["seen"] < IDLE:
                missed = 0 if answering(origin) else missed + 1
                if missed == 2:
                    raise ValueError("개발 서버가 멈췄다 — [실시간 보기] 로 다시 띄운다")
    except (ValueError, RuntimeError, OSError, refactor.Stop) as exc:
        if not (entry.get("stop") and entry["stop"].is_set()):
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
            if mine.get("state") in ("done", "dropped"):
                ui_improve.dropped(repo, path)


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
