"""app — the program's main. It weaves the pipelines and nothing weaves it.

Three parts hang here: the wiki query (`query`), the worktrees and their
agents (`work`), and what the whole screen shares — the translation switch,
looking inside a file, the map. The terminal is not here; the Tauri shell
holds it.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import mimetypes
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal
from urllib.parse import unquote

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import AnyHttpUrl, BaseModel, Field, StrictBool, StrictInt
from starlette.exceptions import HTTPException as StarletteHTTPException
from fastapi.encoders import jsonable_encoder
from fastapi.exception_handlers import http_exception_handler
from fastapi.exceptions import RequestValidationError

import translate
import agent
from common import errorlog, process, temp_reclaim
from common import settings as settings_file

from . import architecture, channels, connect, improvements, loop, mobile, oneshot, oneshot_android, oneshot_critique, oneshot_front, oneshot_needs, oneshot_pc, oneshot_phone, oneshot_research, oneshot_spec, oneshot_stuck, oneshot_switch, planning, powershell, query, recovery, refactor, refactor_api, release_api, runtime, specs, suite, survey, update, verification, wiring, work
from .runtime import server_owner
from . import onboarding
from . import (maintenance_intake, oneshot_budget, oneshot_chapters, oneshot_confirm, oneshot_dev_session, oneshot_dev_ui, oneshot_discard,
               oneshot_fake_api, oneshot_measure, oneshot_pre_measure, oneshot_proposal_card, oneshot_rescue, oneshot_revision, oneshot_review, oneshot_tell, oneshot_ui,
               orphan_links, repo_tools, system_resources, ui_improve, ui_roles, verify_main)
from . import ui_adopt, ui_candidates, ui_compose, ui_hand, ui_live, ui_refine, ui_steps, ui_variants  # noqa: F401 — register routes

# On Windows `mimetypes` reads the registry, where `.js` is commonly
# `text/plain`. The browser then refuses `<script type="module">` silently:
# nothing in the console, just an empty screen. It really did go blank that
# way once.
mimetypes.add_type("application/javascript", ".js")
mimetypes.add_type("text/css", ".css")
mimetypes.add_type("application/json", ".json")

ROOT = channels.WIKI
agent.guard.catalog = channels.fallback_seen
ui_roles.provider_ready = lambda model: oneshot_switch.provider_ready(model)
DIST = ROOT / "web" / "dist"
SCREEN_BUILDING = ("<!doctype html><meta charset=utf-8><meta http-equiv=refresh content=3>"
                   "<title>wiki-agent</title><body style='font:14px system-ui;padding:24px;background:#14161a;"
                   "color:#eceae5'>화면을 새 코드에 맞춰 다시 빌드하는 중이다. 끝나면 저절로 열린다.")
SWITCH = onboarding.FILE.parent / "raw/chat/main.json"


@asynccontextmanager
async def lifespan(application: FastAPI):
    """When the server goes down the children go with it, or `claude.exe` piles up.

    Runs on Ctrl+C, on an ordinary shutdown, and when the Tauri shell that
    started this closes its pipe. A forced kill never reaches this.
    """

    with server_owner(specs.SPECS.parent):
        from agent import recover_antigravity_acls
        if failure := recover_antigravity_acls():
            errorlog.record("antigravity-acl-recovery", RuntimeError(failure))
        temp_reclaim.startup()
        onboarding.desktop_migrate.resume_import(onboarding.DATA)
        runtime.stopping.clear()
        work.feed.done = False
        # Only the checkout's owner rebuilds its screen: a second launch, refused
        # above, must not write into the running server's `web/dist`.
        if getattr(application.state, "rebuild_screen", False):
            update.rebuild_screen()
        # Recovery must run only after exclusive ownership is acquired: a
        # second server must never mark the first server's live loops stopped.
        work.recover()
        resume = loop.recover()
        planning.recover()
        oneshot.recover()
        interrupted = oneshot_spec.recover()
        refactor.recover()
        ui_improve.recover()
        survey.recover()
        release_api.recover()
        for repo, lane in interrupted or ():
            try:
                oneshot_spec.continue_interrupted(repo, lane)
            except Exception as exc:
                errorlog.record("oneshot-restart", exc, repo=repo, lane=lane)
        for repo, sid in resume:
            try:
                loop.kick(repo, sid, automatic=True)
            except Exception as exc:
                errorlog.record("review-resume", exc, repo=repo, spec=sid)
        poll_stop = threading.Event()
        poll_thread = threading.Thread(target=loop.poll, args=(poll_stop,), daemon=True)
        poll_thread.start()
        threading.Thread(target=wiring.watch, args=(poll_stop,), daemon=True).start()
        try:
            verify_main.record_ran()
        except (OSError, subprocess.SubprocessError) as exc:
            errorlog.record("main-ran", exc)
        try:
            yield
        finally:
            going_down()
            poll_stop.set()
            poll_thread.join()
            mobile.companion.stop()
            close_turns()
            # Every request has finished by now; a server started again in this process may start providers.
            agent.reopen()


def going_down() -> None:
    """`runtime.stopping` set under the oneshot lock, which a round's grant to sample and its
    outcome are decided under (`owner_round._read`, `oneshot_pc.settled`): each happens wholly
    before the shutdown or as a stop. The wait has no deadline: it lasts as long as the
    holder's write or read does, a stalled file operation included. No holder waits on the
    shutdown."""

    with oneshot._lock:
        runtime.stopping.set()
    oneshot_dev_ui.shutdown()
    # Idle workspace subscriptions can otherwise outwait the desktop host's shutdown deadline.
    with work.feed.wake:
        work.feed.done = True
        work.feed.wake.notify_all()


def close_turns() -> None:
    """Every running turn ended and its provider gone, and none starts: one
    no registry holds, such as a query's explanation, included. Safe to call again."""

    going_down()
    onboarding.close()
    powershell.close_install()
    oneshot_android.close_install()
    # Every workflow is marked stopped, and kills its own providers, before any
    # other provider dies, so a turn `end_all` kills reads as a restart, not a
    # failure. Queries keep no workflow and close only after their providers
    # are dead: closing stdin waits on a prompt write a stalled provider blocks.
    threads = [*loop.close_all(wait=False), *planning.close_all(wait=False), *oneshot.close_all(wait=False)]
    threads += refactor.close_all(wait=False)
    threads += ui_improve.close_all(wait=False)
    ui_live.stop()   # its dev server's process tree and worktree
    release_api.close_all()   # a test build's checkout and keys go before the server lets go of its data
    threads += work.close_all(wait=False)
    agent.end_all()
    query.close_all()
    for thread in threads:
        thread.join()
    agent.deepseek.close()   # no CLI is left to use the relay; a server started again in this process makes another


def ended_first(server) -> None:
    """`server`'s shutdown ends the running turns before it waits for open
    responses. Providers lead their own process group, so Ctrl+C never reaches
    them, and a stream waiting on a turn would hold that wait forever. The wait
    stays unbounded: a merge request in progress finishes while this server
    still owns the hub."""

    drain = server.shutdown

    async def shutdown(sockets=None):
        for listener in server.servers:
            listener.close()
        await asyncio.to_thread(close_turns)
        await drain(sockets)

    server.shutdown = shutdown


app = FastAPI(title="wiki-agent", lifespan=lifespan)
app.include_router(query.router)
app.include_router(query.chat_attachments.router)
app.include_router(architecture.router)
app.include_router(suite.router)
app.include_router(work.router)
app.include_router(specs.router)
app.include_router(loop.router)
app.include_router(recovery.router)
app.include_router(planning.router)
app.include_router(oneshot.router)
app.include_router(oneshot_discard.router)
app.include_router(oneshot_android.router)
app.include_router(oneshot_spec.router)
app.include_router(oneshot_rescue.router)
app.include_router(oneshot_revision.router)
app.include_router(oneshot_needs.router)
app.include_router(oneshot_review.router)
app.include_router(oneshot_measure.router)
app.include_router(oneshot_budget.router)
app.include_router(oneshot_pre_measure.router)
app.include_router(oneshot_chapters.router)
app.include_router(oneshot_dev_ui.router)
app.include_router(oneshot_tell.router)
app.include_router(oneshot_confirm.router)
app.include_router(oneshot_proposal_card.router)
app.include_router(oneshot_fake_api.router)
app.include_router(oneshot_front.router)
app.include_router(oneshot_ui.router)
app.include_router(verify_main.router)
app.include_router(maintenance_intake.router)
app.include_router(oneshot_critique.router)
app.include_router(oneshot_research.router)
app.include_router(oneshot_stuck.router)
app.include_router(oneshot_switch.router)
app.include_router(oneshot_phone.router)
app.include_router(oneshot_pc.router)
app.include_router(refactor_api.router)
app.include_router(ui_improve.router)
app.include_router(release_api.router)
app.include_router(improvements.router)
app.include_router(connect.router)
app.include_router(wiring.router)
app.include_router(powershell.router)
app.include_router(verification.router)
app.include_router(mobile.router)
app.include_router(update.router)
app.include_router(onboarding.router)
app.include_router(system_resources.router)


class NetSettings(BaseModel):
    download_mbps: StrictInt   # `false` or `"0"` is refused, never read as no ceiling


@app.get("/api/net/settings")
def get_net_settings() -> dict:
    """Plan 17: the machine's download ceiling in Mbps (0 is none)."""
    import netcap
    return {"download_mbps": netcap.ceiling()}


@app.post("/api/net/settings")
def set_net_settings(body: NetSettings) -> dict:
    import netcap
    try:
        return {"download_mbps": netcap.save(body.download_mbps)}
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


class AstraSettings(BaseModel, extra="forbid"):
    enabled: StrictBool
    mode: Literal["wait", "fallback"]
    fallback_model: str
    fallback_effort: str


@app.get("/api/astra-guard/settings")
def get_astra_settings() -> dict:
    return agent.guard.settings()


@app.post("/api/astra-guard/settings")
def set_astra_settings(body: AstraSettings) -> dict:
    model = body.fallback_model
    active = body.enabled and body.mode == "fallback" and model
    if model == agent.guard.model or (active and not channels.fallback_available(model, body.fallback_effort)):
        raise HTTPException(400, "사용 가능한 대체 모델과 추론 강도를 선택하세요.")
    return agent.guard.save(body.model_dump())


@app.get("/api/astra-guard/status")
def astra_status() -> dict:
    return agent.guard.status()


@app.post("/api/astra-guard/probe")
def astra_probe() -> dict:
    return agent.guard.ensure_ready(force=True)


class MeasureSettings(BaseModel):
    muted: StrictBool   # the server's own measurement launches muted; the owner's round is always heard


@app.get("/api/measure/settings")
def get_measure_settings() -> dict:
    """Plan 18: whether the measured program the server launches on the owner's desktop is muted."""
    from .oneshot_measure_app import muted
    return {"muted": muted()}


@app.post("/api/measure/settings")
def set_measure_settings(body: MeasureSettings) -> dict:
    from .oneshot_measure_app import save_muted
    return {"muted": save_muted(body.muted)}

@app.exception_handler(StarletteHTTPException)
async def http_error(request: Request, exc: StarletteHTTPException):
    errorlog.record("http", exc.detail, method=request.method, route=request.url.path, status=exc.status_code)
    return await http_exception_handler(request, exc)


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, exc: RequestValidationError):
    # Validation exceptions embed submitted inputs; record only locations/types.
    errorlog.record("http", "Invalid request", method=request.method, route=request.url.path, status=422,
                    fields=[{"loc": e["loc"], "type": e["type"]} for e in exc.errors()])
    # The answer leaves the input out too: a refused body may hold a secret the owner typed.
    return JSONResponse(status_code=422, content={"detail": jsonable_encoder(
        [{k: v for k, v in e.items() if k != "input"} for e in exc.errors()])})


@app.middleware("http")
async def log_failures(request: Request, call_next):
    try:
        response = await call_next(request)
    except Exception as exc:
        errorlog.record("http", exc, method=request.method, route=request.url.path)
        raise
    if response.status_code >= 500:
        errorlog.record("http-response", "Server error", method=request.method, route=request.url.path,
                        status=response.status_code)
    return response

class ScreenError(BaseModel):
    message: str = Field(max_length=8000)
    stack: str = Field(default="", max_length=16000)


@app.post("/api/errors")
def screen_error(body: ScreenError) -> dict:
    errorlog.record("screen", body.message, stack=body.stack)
    return {"ok": True}


def product_screen(request, remote, screen):
    if not remote and request.method == "POST" and request.url.path.endswith("/chapters/feedback"):
        parts = request.url.path.split("/")
        if len(parts) == 7 and parts[1:4] == ["api", "oneshot", "spec"]:
            screen = parts[4]  # The endpoint authenticates the repo-bound product session.
    return screen


@app.middleware("http")
async def only_this_screen(request: Request, call_next):
    """Keep the local origin guard and require pairing on the explicit tunnel."""

    def refused(status: int, message: str):
        errorlog.record("http-guard", message, method=request.method, route=request.url.path, status=status)
        return JSONResponse({"detail": message}, status_code=status)

    if not mobile.companion.allowed(request):
        return refused(403, "이 화면의 요청이 아니다")
    remote = not mobile.local(request)
    pairing = request.url.path == "/api/mobile/pair"
    if remote:
        if request.method != "GET" and request.headers.get("origin") != mobile.companion.origin:
            return refused(403, "이 화면의 요청이 아니다")
        if request.url.path.startswith("/api/") and request.url.path != "/api/mobile/status" and not pairing \
                and not mobile.companion.authenticated(request):
            return refused(401, "PC에서 연결 링크를 만들어 휴대폰을 연결하세요")
    # Which project the screen shows. `query.project()` refuses a request from
    # a screen that shows another — a switch included: a screen that shows the
    # current project switches as before, and a stale one must not act at all.
    # Leaving `/api/config/*` out let a stale screen's model change switch the
    # server back to the project it showed.
    screen = request.headers.get("x-project")
    # A write that does not say which project it is for is not judged by the
    # check above — it would land in whichever project the server is on. The
    # screen holds everything but `/api/channels` until it knows its project;
    # this is the check behind that promise.
    setup = request.url.path == "/api/onboarding" or request.url.path.startswith("/api/onboarding/")
    if setup and remote:
        return refused(403, "설정은 이 PC에서만 변경한다")
    if onboarding.importing() and request.url.path.startswith("/api/") and not setup:
        return refused(409, "가져오기가 끝나지 않았다. 준비 화면에서 다시 시도하거나 앱을 다시 시작하세요")
    machine_settings = not remote and request.url.path in {
        "/api/oneshot/research/settings",
        "/api/astra-guard/settings", "/api/astra-guard/probe",
        "/api/switch", "/api/loop/settings", "/api/connect/settings", "/api/architecture/settings",
        "/api/recovery/settings", "/api/jev/settings", "/api/jev/probe", "/api/net/settings", "/api/measure/settings",
        "/api/mobile/start", "/api/mobile/link", "/api/mobile/stop",
        "/api/folders", "/api/folders/browse",
        "/api/system/resources/relief/close", "/api/system/resources/relief/dismiss",
        "/api/system/resources/paging/dismiss", "/api/system/resources/optimize/search",
        "/api/system/resources/optimize/choose",
    }
    screen = product_screen(request, remote, screen)
    if not screen and request.method != "GET" and not pairing and not setup and not machine_settings:
        return refused(400, "어느 프로젝트의 화면인지 모르는 쓰기는 받지 않는다")
    token, screened = query.claimed.set(unquote(screen) if screen else None), query.screened.set(True)
    try:
        response = await call_next(request)
        if remote:
            response.headers["Cache-Control"] = "no-store"
            response.headers["Referrer-Policy"] = "no-referrer"
        return response
    finally:
        query.claimed.reset(token)
        query.screened.reset(screened)


# -- The translation switch -------------------------------------------------
#
# One for the whole app, remembered. Off means `/api/translate` never calls the
# translator: the screen also stops asking, but that is a promise, and this is
# the check. The English the hooks give the agent is not behind this switch —
# it is the agent's input, and a screen's choice must not cut it.

TRANSLATE_MAX = 40          # sentences per request
TRANSLATE_CHARS = 40_000    # characters per request
TRANSLATE_SECONDS = 60.0    # an overlay renders whole answers; the hook's 6s cut them (#19)


def translation_mode() -> str:
    try:
        # Both servers share the overlay. Only read the legacy file, which also owns local loop settings.
        shared = SWITCH.with_name("translation.json")
        saved = json.loads((shared if shared.exists() else SWITCH).read_text(encoding="utf-8"))
        mode = saved.get("translation_mode")
        if mode in ("off", "full", "partial"):
            return mode
        return "full" if saved.get("translate", True) else "off"
    except (OSError, ValueError, AttributeError):
        return "full"


def translating() -> bool:
    return translation_mode() != "off"


class Switch(BaseModel):
    translate: bool | None = None
    mode: Literal["off", "full", "partial"] | None = None


@app.get("/api/switch")
def switch() -> dict:
    mode = translation_mode()
    return {"translate": mode != "off", "mode": mode, "usage": translate.usage()}


@app.post("/api/switch")
def flip(body: Switch) -> dict:
    if body.mode is None and body.translate is None:
        raise HTTPException(400, "번역 모드를 선택하세요")
    mode = body.mode or ("full" if body.translate else "off")
    settings_file.saved(SWITCH.with_name("translation.json"), {"translation_mode": mode})
    work.feed.put({"kind": "sync"})
    return switch()


class Rendering(BaseModel):
    texts: list[str]
    direction: str = translate.EN_KO
    # A verified answer: a rendering that changes a number or identifier is refused (`translate.checked`).
    checked: bool = False


@app.post("/api/translate")
def render(body: Rendering) -> dict:
    """Render what a screen is about to show. Failure returns the original.

    The size limits are here because the monthly limit is shared with the
    hooks. A screen that accidentally posts a whole document burns what the
    hooks were going to spend.
    """

    if body.direction not in (translate.KO_EN, translate.EN_KO):
        raise HTTPException(400, "그런 방향이 없다")
    if len(body.texts) > TRANSLATE_MAX:
        raise HTTPException(413, f"한 번에 {TRANSLATE_MAX} 문장까지다")
    if sum(len(t) for t in body.texts) > TRANSLATE_CHARS:
        raise HTTPException(413, f"한 번에 {TRANSLATE_CHARS} 자까지다")
    if not translating():
        return {"texts": list(body.texts), "off": True}
    if body.checked:
        done = translate.checked(list(body.texts), body.direction, time.monotonic() + TRANSLATE_SECONDS)
        return {"texts": [t for t, _ in done], "statuses": [s for _, s in done]}
    return {"texts": translate.translate(
        list(body.texts), body.direction, time.monotonic() + TRANSLATE_SECONDS
    )}


# -- Looking inside a file --------------------------------------------------

def inside(base: Path, path: str) -> Path | None:
    target = (base / path).resolve()
    return target if base.resolve() in target.parents and target.is_file() else None


def git_lines(base: Path, *args: str) -> list[str]:
    try:
        return subprocess.run(["git", *args], cwd=base, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=10).stdout.splitlines()
    except (OSError, subprocess.SubprocessError):
        return []


def locate(base: Path, path: str) -> tuple[Path, str]:
    """The file a cite means, and its path from where it was found.

    An answer cites three ways: from the checkout's root, as a hub page
    (`craft/x.md` — the injected rules live in the hub, not in the
    repository being worked on), or by a tail of the path (`7-verify.md`,
    `main/work.py`). Several files ending with that tail: an answer talks
    about what was just worked on, so the one touched most recently —
    uncommitted first, then commit by commit. Still a tie, they are named in
    the refusal instead of a guess.
    """

    path = unquote(path).replace("\\", "/")
    if re.match(r"^/[A-Za-z]:/", path):
        path = path[1:]
    if found := inside(base, path):
        return found, found.relative_to(base.resolve()).as_posix()
    if found := inside(channels.WIKI, path):
        return found, path
    tail = "/" + path.removeprefix("./")
    hits = [f for f in git_lines(base, "ls-files", "-co", "--exclude-standard") if ("/" + f).endswith(tail)]
    if len(hits) > 1:
        groups = [git_lines(base, "diff", "--name-only", "HEAD")
                  + git_lines(base, "ls-files", "-o", "--exclude-standard")]
        for line in git_lines(base, "log", "--name-only", "--format=format:@", "-n", "50"):
            if line == "@":
                groups.append([])
            elif line:
                groups[-1].append(line)
        hits = next(([h for h in hits if h in group] for group in groups if set(hits) & set(group)), hits)
    if len(hits) == 1 and (found := inside(base, hits[0])):
        return found, hits[0]
    if hits:
        raise HTTPException(404, f"그 이름의 파일이 여럿이다 — {', '.join(hits[:5])}")
    raise HTTPException(404, f"그 파일이 없다 — {path}")


@app.get("/api/file")
def peek(repo: str, path: str, line: int = 1, around: int = 25) -> dict:
    """Show the place a quoted `path:line` points at.

    `repo` is a project name, or a worktree path `work` knows. Never outside
    that checkout.
    """

    base = channels.repo_for(repo) or (work.known(repo) if Path(repo).is_absolute() else None)
    if base is None:
        raise HTTPException(400, "그런 저장소가 없다")
    target, path = locate(base, path)
    if target.stat().st_size > 2_000_000:
        raise HTTPException(413, "너무 크다")
    rows = target.read_text(encoding="utf-8", errors="replace").splitlines()
    start = max(1, line - around)
    end = min(len(rows), line + around)
    return {"path": path, "start": start, "line": line, "total": len(rows),
            "lines": rows[start - 1:end]}


IMAGES = {".png", ".jpg", ".jpeg", ".gif", ".webp"}


@app.get("/api/image")
def picture(repo: str, path: str) -> FileResponse:
    """An image an agent's answer or question names, such as a before and after of a design it asks to approve.

    Only an image file, inside that checkout, the temporary folder agents capture screens into, or that
    repository's `[화면 개선]` shots."""

    base = channels.repo_for(repo) or (work.known(repo) if Path(repo).is_absolute() else None)
    if base is None:
        raise HTTPException(400, "그런 저장소가 없다")
    path = unquote(path).replace("\\", "/").removeprefix("file://")
    if re.match(r"^/[A-Za-z]:/", path):
        path = path[1:]
    target = inside(base, path) or inside(Path(tempfile.gettempdir()), path) or inside(ui_improve.RUNS / base.name, path)
    if target is None or target.suffix.lower() not in IMAGES:
        raise HTTPException(404, f"보여 줄 수 있는 그림이 아니다 — {path}")
    if target.stat().st_size > 20_000_000:
        raise HTTPException(413, "너무 크다")
    return FileResponse(target, media_type=mimetypes.guess_type(target.name)[0],
                        headers={"Cache-Control": "no-store"})   # a capture taken again keeps its name


# -- The screen -------------------------------------------------------------

@app.get("/mobile-install.apk")
def mobile_apk() -> FileResponse:
    # Installation precedes pairing. Expose only this fixed build artifact.
    if not mobile.APK.is_file():
        raise HTTPException(404, "Android 설치 파일이 없습니다. PC에서 APK를 먼저 빌드하세요.")
    return FileResponse(mobile.APK, media_type="application/vnd.android.package-archive",
                        filename="wiki-agent.apk", headers={"Cache-Control": "no-store"})


@app.get("/mobile-install")
def mobile_install() -> FileResponse:
    if not mobile.APK.is_file() or not (DIST / "mobile-install.html").is_file():
        raise HTTPException(404, "Android 설치 파일이 준비되지 않았습니다. PC에서 다시 확인하세요.")
    return FileResponse(DIST / "mobile-install.html", headers={"Cache-Control": "no-store"})


@app.get("/api/graph/orphan-links")
def orphan_candidates():
    repo = specs.orphan_repo()
    return {"repo": repo.name, "pairs": orphan_links.suggestions(repo)}


@app.get("/api/graph")
def wiki_graph(repo: str = "") -> dict:
    """The map of one repository, in two layers the screen toggles.

    `repo`: the repository's own documents and what points at what, built in
    memory (`repo_graph.picture`). `hub`: the hub rules as they stand in that
    repository, in `graph.build`'s shape — for the hub itself, `graph.json`
    as `graph.py` produced it, the policy graph unchanged. Nothing here writes:
    `repo_graph.write` would write the original checkout's `.wiki/graph.json`,
    which is the `sync` hook's to keep.
    """

    import graph

    path = channels.repo_for(repo) if repo else ROOT
    if path is None:
        raise HTTPException(404, "그런 저장소가 없다")
    if path == ROOT:
        page = ROOT / "graph.json"
        if not page.exists():
            raise HTTPException(404, "python tool/graph.py 를 먼저 돌려라")
        hub = json.loads(page.read_text(encoding="utf-8"))
    else:
        # Only the hub's own rules: another repository's knowledge pages do
        # not apply here, and this one's are the other layer.
        hub = graph.build(graph.load_pages(), [path])
    mine = repo_tools.picture(path)
    findings = repo_tools.repo_lint(path)
    return {
        "repo": path.name,
        "hub": path == ROOT,
        "wiki": ROOT.name,
        "layers": {
            "repo": {"nodes": mine["nodes"], "edges": mine["edges"]},
            "hub": {"nodes": hub["nodes"], "edges": hub["links"],
                    "ladder": hub["ladder"]},
        },
        "metrics": {"pages": len(mine["nodes"]), "orphans": len(mine["orphans"]), "lint": len(findings)},
        # The lists behind the two counts, so the map can show and hand on each one.
        "orphans": mine["orphans"], "findings": [{"kind": kind, "text": text} for kind, text in findings],
    }


@app.get("/")
def index():
    # Resolve at request time so a clean checkout and a built checkout share one route.
    if not DIST.is_dir():
        return {"화면이 아직 없다": "npm --prefix web run build 를 먼저 돌려라"}
    if not update.screen_ready():
        return HTMLResponse(SCREEN_BUILDING, 503, headers={"Cache-Control": "no-store", "Retry-After": "3"})
    return FileResponse(DIST / "index.html", headers={"Cache-Control": "no-store"})


@app.get("/assets/{path:path}")
async def assets(request: Request, path: str):
    if not (DIST / "assets").is_dir():
        raise HTTPException(404, "화면을 먼저 빌드하세요")
    return await StaticFiles(directory=DIST / "assets").get_response(path, request.scope)


def screen_file(name: str, **kwargs) -> FileResponse:
    if not (DIST / name).is_file():
        raise HTTPException(404, "화면 파일이 없습니다")
    return FileResponse(DIST / name, **kwargs)


@app.get("/manifest.webmanifest")
def manifest() -> FileResponse:
    return screen_file("manifest.webmanifest", media_type="application/manifest+json")


@app.get("/mobile-icon.svg")
def mobile_icon() -> FileResponse:
    return screen_file("mobile-icon.svg", media_type="image/svg+xml")


@app.get("/pwa-192.png")
@app.get("/pwa-512.png")
@app.get("/pwa-maskable-512.png")
@app.get("/apple-touch-icon.png")
def mobile_png(request: Request) -> FileResponse:
    return screen_file(request.url.path.removeprefix("/"), media_type="image/png")


@app.get("/offline.html")
def offline() -> FileResponse:
    return screen_file("offline.html", headers={"Cache-Control": "no-cache"})


@app.get("/sw.js")
def service_worker() -> FileResponse:
    return screen_file("sw.js", media_type="application/javascript",
                       headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"})


def taken(host: str, port: int) -> bool:
    """Is somebody already listening on that port?"""

    with socket.socket() as probe:
        probe.settimeout(0.5)
        return probe.connect_ex((host, port)) == 0


def demo() -> None:
    """Does the conversation survive an effort change? It once did not.

    No HTTP. The bug was `session()` swapping a dead process for a new object
    and throwing the `session_id` away.

        python tool/main --check
    """

    cid = "wiki"
    token = "QUOKKA-9"
    wipe = query.Clear(keep="delete")
    query.reset(cid, wipe)
    try:
        first = last = {}
        for ev in query.session(cid).say(f"이 표를 기억해라: {token}. '알겠다' 한 마디만."):
            if ev.kind == "done":
                first = ev.meta

        now = query.config(cid)   # a request without a model sets none: the effort goes with the current model
        others = sorted(query.channels.efforts_of(now["model"]) - {now["effort"], ""})
        if not others:
            raise SystemExit(f"`{now['model']}` 에는 바꿀 effort 가 없다 — effort 가 여럿인 모델을 골라 다시 확인하라")
        effort = others[0]
        answer = query.configure(cid, query.Config(repo=now["repo"], model=now["model"], effort=effort))
        assert answer["kept"] and query.config(cid)["effort"] == effort, answer

        text = ""
        for ev in query.session(cid).say("아까 기억하라고 한 표를 그대로 적어라. 그것만."):
            if ev.kind == "done":
                text, last = ev.text, ev.meta

        assert first.get("session_id"), first
        assert first["session_id"] == last.get("session_id"), (first, last)
        assert token in text, text
        print(f"ok  effort 를 바꿔도 대화가 남는다 — session {first['session_id']}")
    finally:
        query.reset(cid, wipe)
        query.close_all()


def main() -> int:
    import uvicorn

    # The port notice and the self-check output are both Korean. The encoding
    # is not left to the environment — this repository has been burned by one
    # cp949 character eight times.
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    # Cargo's incremental cache stays on where each turn's end bounds it (`common.build_cache`, Windows), so a fix
    # rebuilds only what changed. Elsewhere nothing bounds it, and one worktree's `target` reached 24 GB: off there,
    # unless the owner set it, for every agent, gate and build this server starts.
    if os.name != "nt":
        os.environ.setdefault("CARGO_INCREMENTAL", "0")
    process.hide_child_consoles()   # no console window of a gate, agent or build reaches the owner's screen
    # Plan 17: every gate, build, measurement and launch downloads through the owner's ceiling. A first start that
    # fails is logged and the server still starts; the watch keeps trying and sets the variables once one answers.
    import netcap
    try:
        if url := netcap.ensure():
            os.environ.update(netcap.variables(url))
    except Exception as exc:  # noqa: BLE001
        errorlog.record("netcap", exc)
    netcap.watched()
    previous_exception, previous_thread_exception = sys.excepthook, threading.excepthook
    def exception(kind, value, trace):
        errorlog.record("uncaught", value)
        previous_exception(kind, value, trace)
    def thread_exception(args):
        errorlog.record("thread", args.exc_value, thread=args.thread.name if args.thread else "")
        previous_thread_exception(args)
    sys.excepthook, threading.excepthook = exception, thread_exception

    ap = argparse.ArgumentParser(prog="python tool/main")
    ap.add_argument("--port", type=int, default=8787)
    ap.add_argument("--workspace", type=Path, help="프로젝트들이 들어 있는 폴더")
    # Local requests have no login. Remote access uses the paired tunnel,
    # never a listener exposed to the LAN.
    ap.add_argument("--host", choices=("127.0.0.1", "localhost"), default="127.0.0.1")
    ap.add_argument("--mobile-origin", default="", help="고정 HTTPS 터널 주소 (Host는 mobile.wiki-agent.invalid)")
    ap.add_argument("--check", action="store_true", help="자체 점검만 하고 끝낸다")
    # The Tauri shell holds our stdin. When it closes — the window shut, or
    # the shell died — the pipe closes too, and this goes down properly,
    # taking the agent processes with it.
    ap.add_argument("--exit-with-stdin", action="store_true", help=argparse.SUPPRESS)
    args = ap.parse_args()
    mobile.companion.port = oneshot_dev_session.port = args.port
    if args.mobile_origin:
        try:
            origin = AnyHttpUrl(args.mobile_origin)
            if origin.scheme != "https" or not origin.host or origin.username is not None or origin.password is not None \
                    or origin.path not in (None, "/") or origin.query is not None or origin.fragment is not None \
                    or origin.port == 0:
                raise ValueError
        except ValueError:
            ap.error("--mobile-origin은 경로 없는 HTTPS 주소여야 합니다")
        mobile.companion.key()
        # Use the browser's canonical host and port at every exact-origin guard.
        mobile.companion.origin = str(origin).removesuffix("/")

    if args.workspace:
        channels.WORKSPACE = args.workspace.expanduser().resolve()
    if not channels.WORKSPACE.is_dir():
        ap.error("프로젝트 폴더가 없습니다. --workspace로 실제 폴더를 지정하세요.")
    # Pointed at the wiki itself, there are no repositories underneath and the
    # list quietly shrinks to the wiki alone.
    if channels.WORKSPACE == channels.WIKI:
        ap.error("프로젝트 폴더가 위키 자신입니다. 프로젝트들이 들어 있는 상위 폴더를 지정하세요: "
                 f"{channels.WIKI.parent}")

    if args.check:
        demo()
        return 0

    # With the port taken, uvicorn prints one English line and exits 1. Say
    # what is blocked and how to clear it, first.
    if taken(args.host, args.port):
        print(
            f"\n{args.port} 번 포트를 이미 누가 듣고 있다. 그래서 안 뜬다.\n\n"
            f"  누구인지 본다   netstat -ano | findstr :{args.port}\n"
            f"  다른 포트로     python tool/main --port 9090\n",
            file=sys.stderr,
        )
        return 1

    app.state.rebuild_screen = True   # done by `lifespan` once this server owns the checkout
    server = uvicorn.Server(uvicorn.Config(app, host=args.host, port=args.port, log_level="warning",
                                        proxy_headers=False, ws="wsproto", ws_max_size=100_000))
    ended_first(server)
    if args.exit_with_stdin:
        # The pipe is read through a private copy, and fd 0 becomes devnull.
        # On Windows a synchronous read pending on the handle a child would
        # inherit as its stdin blocks `CreateProcess`: every `git` and every
        # agent hung, while the routes that start nothing answered.
        pipe = os.dup(0)    # not inheritable
        os.dup2(os.open(os.devnull, os.O_RDONLY), 0)

        def watch() -> None:
            with os.fdopen(pipe, "rb") as parent:
                while parent.read(4096):
                    pass
            print(f"Desktop pipe closed at {time.time()}", flush=True)
            server.should_exit = True

        threading.Thread(target=watch, daemon=True).start()

    print(f"http://{args.host}:{args.port}/  — 끄려면 Ctrl+C", flush=True)
    server.run()
    print(f"Server stopped at {time.time()}", flush=True)
    return 0
