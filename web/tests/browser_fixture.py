"""Start only a browser test's own server, preserving its bound socket."""

from contextlib import contextmanager
import asyncio
import json
import socket
import threading
import time

import uvicorn
from playwright.sync_api import expect
from fastapi.responses import StreamingResponse


def start(server, sock):
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            return thread
        time.sleep(0.05)
    server.should_exit = True
    thread.join(timeout=5)
    sock.close()
    raise RuntimeError("Fixture server did not start")


@contextmanager
def served(app):
    """`app` on a free local port for the block; yields the port."""
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config(app, log_level="error", timeout_graceful_shutdown=1))
    thread = start(server, sock)
    try:
        yield sock.getsockname()[1]
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        sock.close()


def page_of(browser, errors: list, **options):
    """A page that records uncaught errors in `errors` and never fetches web fonts."""

    page = browser.new_page(**options)
    page.on("pageerror", lambda error: errors.append(str(error)))
    for fonts in ("https://fonts.googleapis.com/**", "https://fonts.gstatic.com/**"):
        page.route(fonts, lambda route: route.abort())
    return page


def fixture(path, method):
    if path == "onboarding":
        return {"packaged": False, "complete": True, "agents": ["codex"], "data": "fixture", "version": "development", "restart_required": False,
                "task": {"running": False, "action": "", "output": "", "error": ""}}
    if path == "onboarding/detect":
        return {"tools": {n: {"ready": True, "version": "fixture"} for n in ("git", "pwsh", "gh", "fd", "jq", "codex", "claude")},
                "accounts": {n: {"authenticated": True, "error": ""} for n in ("codex", "claude", "gh")}}
    if path == "channels":
        return [{"id": cid, "label": label, "blurb": "Synthetic conversation", "live": False,
                 "repo": "fixture", "remote": "", "model": "claude:default", "model_name": "Claude 기본", "effort": ""}
                for cid, label in (("next", "다음 작업"), ("wiki", "위키"), ("retro", "회고"))]
    if path == "options":
        return {"projects": [{"id": "fixture", "state": "연결 완료", "missing": [], "notes": [], "wired": True}],
                "models": [{"id": "claude:default", "label": "Claude 기본", "note": ""}], "efforts": [], "codex_error": ""}
    if path == "graph":
        return {"repo": "fixture", "hub": False, "wiki": "fixture", "layers": {
            "repo": {"nodes": [], "edges": []}, "hub": {"nodes": [], "edges": [], "ladder": []}},
                "metrics": {"pages": 0, "orphans": 0, "lint": 0}}
    if path == "switch":
        return {"translate": False, "usage": {"month": "2026-10", "usd": 0, "limit": 10}}
    if path == "worktrees":
        return {"project": "fixture", "repo": "fixture", "rows": [
            {"path": "fixture-task", "name": "fixture-task", "branch": "fixture", "dirty": False,
             "merged": False, "live": False, "busy": False}]}
    if path == "specs":
        return {"project": "fixture", "specs": []}
    if path == "prs":
        return {"project": "fixture", "rows": []}
    if path == "loops":
        return {"loops": [], "turns": []}
    if path == "loop/settings":
        return {"rounds": 3, "concurrent": 1}
    if path.startswith("log/"):
        return [{"role": "assistant", "text": "Synthetic conversation visible on the phone.", "ts": 1}]
    if path == "work/log":
        return {"rows": [{"role": "assistant", "text": "Synthetic task reply."}], "session_id": "fixture",
                "busy": False, "running": None, "rules": [], "queued": None}
    if path == "work/diff":
        return {"diff": "+synthetic change", "base": "fixture", "truncated": False, "omitted": [],
                "files": [{"path": "src/app.ts", "added": 1, "deleted": 0, "binary": False, "untracked": False}],
                "totals": {"files": 1, "added": 1, "deleted": 0, "binary": 0, "unknown": 0}}
    if path == "providers/usage":
        return {"providers": []}
    if path.startswith("providers/"):
        return {"provider": "claude", "live": False, "connection_ms": None, "error": "", "quota": [], "usage": {}}
    if path == "system/resources":
        return {"load": {}, "paging": {"recommended": False, "reason": ""}, "grants": [], "incidents": []}
    if path == "connect":
        return {"rows": [], "settings": {"survey": False}, "hub": {"name": "fixture", "needed": False, "refused": ""}}
    if path == "work/settings":
        return {"bypass": False}
    if path.endswith("events"):
        async def idle():
            yield b"data: null\n\n"
            await asyncio.sleep(60)
        return StreamingResponse(idle(), media_type="text/event-stream")
    if method == "POST" and path.startswith("say/"):
        return StreamingResponse(iter([b'data: {"kind":"done","text":"Synthetic sent reply.","seq":0}\n\n']),
                                 media_type="text/event-stream")
    return {}


def prepare_plan(page, form):
    """A filled plan becomes submittable only after all three roles have models."""
    for label in ("역할별 모델", "사용 한도"):
        closed = form.locator(f'details:not([open]) > summary[aria-label="{label}"]')
        if closed.count():
            closed.click()
    for field in form.get_by_role("spinbutton").all():
        field.fill("3")
    start = form.get_by_role("button", name="계획 시작 ▸")
    models = form.get_by_role("combobox", name="모델")
    expect(models).to_have_count(3)
    for model in models.all():
        expect(start).to_be_disabled()
        model.click()
        page.get_by_role("option", name="Claude 기본", exact=True).click()
    expect(start).to_be_enabled()
    return start


def pair_fixture(page):
    page.route("**/api/mobile/status", lambda route: route.fulfill(
        json={"local": False, "paired": True}))

    def bridge(ws):
        def answer(message):
            request = json.loads(message)
            path = request["url"].removeprefix("/api/").split("?")[0]
            stream = path.endswith("events") or path.startswith("say/")
            ws.send(json.dumps({"status": 200, "headers": [["content-type",
                "text/event-stream" if stream else "application/json"]]}))
            ws.send(b"data: null\n\n" if stream else json.dumps(fixture(path, request["method"])).encode())
            if not path.endswith("events"):
                ws.close(code=1000)
        ws.on_message(answer)

    page.route_web_socket("**/api/mobile/request", bridge)
