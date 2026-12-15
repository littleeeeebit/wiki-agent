"""Two windows on one server keep their own projects (docs/plans/done/window-project, stage 3).

Run after building: python web/tests/window_project_browser.py
Page A shows `fixture-a`; page B starts on the server's default and picks `fixture-b`, which
moves the default. A reload of A still asks for `fixture-a`. A's rail names B's running turn in
a shared checkout by the project the server gives, and shows the approval it waits on. With a
stand-in for the desktop shell, closing one of two windows asks nothing, and closing the last
asks about the answer another window is waiting for; cancelling leaves the window open. A status
read that never answers still lets the question come, and a session store that throws still
lets a window start.
"""

import asyncio
import json
import sys
from urllib.parse import unquote, urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from playwright.sync_api import expect, sync_playwright

from mobile_browser import ROOT, fixture
from browser_fixture import page_of, prepare_plan, served

SHARED = "C:/repos/fixture-b"   # a primary checkout whose parent folder is not its project
ASKED = "C:/repos/fixture-b-asked"   # a loop stopped on the agent's question, whose answer turn runs
RUNNING = {"model": "codex:fixture-running", "effort": "", "fast": False}

# The desktop shell as the page sees it: `invoke` answers from `window.__shell`, and the close
# listener the page registers is kept so the test can fire it.
SHELL = """
window.__shell = { windows: ['main'], calls: [], listeners: {} }
let next = 0
window.__TAURI_INTERNALS__ = {
  metadata: { currentWindow: { label: 'main' }, currentWebview: { windowLabel: 'main', label: 'main' } },
  transformCallback(fn) { const id = ++next; window['_' + id] = fn; return id },
  unregisterCallback(id) { delete window['_' + id] },
  async invoke(cmd, args) {
    window.__shell.calls.push(cmd)
    if (cmd === 'plugin:event|listen') { window.__shell.listeners[args.event] = window['_' + args.handler]; return 1 }
    if (cmd === 'plugin:window|get_all_windows') return window.__shell.windows
    return null
  },
}
"""


def check_plan_ownership(page, picker):
    # Leaving and reopening a pending form must not authorize a late
    # response to navigate, or mint a second key for the same submission.
    requests = []
    page.route("**/api/plans", lambda route: requests.append(route))
    tab = page.get_by_role("tab", name="계획", exact=True)
    form = page.get_by_role("region", name="계획 세우기")
    goal = form.get_by_label("목표")
    loaded = []
    page.on("request", lambda r: loaded.append(unquote(r.url)))

    def submit():
        with page.expect_request("**/api/plans"):
            start.click()
        expect(form.get_by_text("시작하는 중…")).to_be_disabled()
        assert requests[-1].request.headers["x-project"] == "fixture-a"
        return requests[-1].request.post_data_json["request_id"]

    def release():
        with page.expect_response("**/api/plans"):
            requests[-1].fulfill(json={"repo": "fixture-a", "worktree": "original-plan-tree"})
        page.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(() => done(true))))")

    tab.click()
    goal.fill("Plan the first project")
    start = prepare_plan(page, form)
    key = submit()
    page.get_by_role("tab", name="지도", exact=True).click()
    tab.click()
    expect(goal).to_have_value("Plan the first project")
    expect(form.get_by_text("시작하는 중…")).to_be_disabled()
    release()
    expect(start).to_be_enabled()
    assert submit() == key
    page.get_by_role("tab", name="지도", exact=True).click()
    tab.click()
    release()
    expect(start).to_be_enabled()
    goal.fill("Revise the first project")
    assert submit() != key
    assert requests[-1].request.post_data_json["goal"] == "Revise the first project"
    picker(page).click()
    page.get_by_role("option", name="fixture-b", exact=True).click()
    expect(picker(page)).to_contain_text("fixture-b")
    expect(goal).to_have_value("")
    goal.fill("Plan the second project")
    release()
    expect(goal).to_have_value("Plan the second project")
    assert not any("original-plan-tree" in req for req in loaded)
    assert len(requests) == 3


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    fake, default, asked = FastAPI(), ["fixture-a"], []
    live, faults = {"answers": 0}, {"stall": False, "channels": False, "quiet": False}

    @fake.api_route("/api/{path:path}", methods=["GET", "POST", "PUT"])
    async def api(path: str, request: Request):
        named = unquote(request.headers.get("x-project", ""))
        asked.append((path, named))
        project = named or default[0]
        if path == "channels":
            if faults["channels"]:
                return JSONResponse({"detail": "fixture channel failure"}, status_code=500)
            return [{**c, "repo": project} for c in fixture(path, request.method)]
        if path == "config/wiki" and request.method == "POST":
            default[0] = (await request.json())["repo"]
            return {**fixture("channels", "GET")[1], "repo": default[0]}
        if path == "options":
            options = fixture(path, request.method)
            options["projects"] = [{**options["projects"][0], "id": name} for name in ("fixture-a", "fixture-b")]
            return options
        if path in ("worktrees", "specs", "prs"):
            rows = [{"path": f"{project}-task", "name": f"{project}-task", "branch": "fixture", "dirty": False,
                     "merged": False, "live": False, "busy": False}]
            return {"project": project, "repo": project, "rows": rows, "specs": []}
        if path == "loops":
            while faults["stall"] and not await request.is_disconnected():
                await asyncio.sleep(0.1)
            stop = {"state": "멈춤", "pr": 3, "round": 1, "waiting": False, "cell": None}
            question = {**stop, "repo": "fixture-b", "id": "asked-task", "worktree": ASKED,
                        "stopped": {"reason": "작업 에이전트의 질문", "detail": ""}}
            # Another task's stop on the shared checkout: the turn running there is not its.
            # `waiting` as the server gives it: the checkout's approval, which is the running turn's.
            parked = {**stop, "repo": "fixture-b", "id": "parked-task", "worktree": SHARED, "waiting": True,
                      "stopped": {"reason": "게이트", "detail": ""}}
            # Another stop on the same checkout: each row opens its own task.
            idle = {**parked, "id": "idle-task", "stopped": {"reason": "검증", "detail": ""}}
            # `quiet`: the listing has not caught up with the shared checkout's turn either.
            shared = [] if faults["quiet"] else [{"path": SHARED, "repo": "fixture-b", "spec": None, "turn": "turn-b",
                                                  "cell": RUNNING}]
            return {"loops": [question, parked, idle], "turns": [*shared,
                {"path": ASKED, "repo": "fixture-b", "spec": {"repo": "fixture-b", "id": "asked-task"}, "turn": "turn-a",
                 "cell": RUNNING}], **live}
        if path == "work/log" and request.query_params["path"] == SHARED:
            return {"rows": [], "session_id": "b", "busy": True, "running": {"turn": "turn-b", "session_id": "b", "seq": 0},
                    "rules": [{"kind": "tool", "tool": "Bash"}], "queued": "Then run the linter"}
        if path == "work/events" and request.query_params["path"] == SHARED and faults["quiet"]:
            return JSONResponse({"detail": "fixture stream down"}, status_code=503)
        if path == "work/events" and request.query_params["path"] == SHARED:
            async def waiting():
                ev = {"kind": "approval", "text": "Run the checks", "meta": {"id": "ask-b", "tool": "Bash"},
                      "seq": 0, "turn": "turn-b", "session_id": "b"}
                yield f"data: {json.dumps(ev)}\n\n".encode()
                await asyncio.sleep(60)
            return StreamingResponse(waiting(), media_type="text/event-stream")
        return {"local": True} if path == "mobile/status" else fixture(path, request.method)

    fake.mount("/", StaticFiles(directory=ROOT / "web/dist", html=True))
    with served(fake) as port, sync_playwright() as p:
        browser = p.chromium.launch()
        base, errors = f"http://127.0.0.1:{port}", []
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        a, b = page_of(context, errors), page_of(context, errors)
        picker = lambda page: page.get_by_role("combobox", name="프로젝트", exact=True)   # noqa: E731
        a.goto(base)
        expect(picker(a)).to_contain_text("fixture-a")
        b.goto(base)
        expect(picker(b)).to_contain_text("fixture-a")   # a new window starts from the default
        picker(b).click()
        b.get_by_role("option", name="fixture-b", exact=True).click()
        expect(picker(b)).to_contain_text("fixture-b")
        assert default[0] == "fixture-b"

        from_a = []
        # The phone link's own status is no project's.
        a.on("request", lambda r: "/api/" in r.url and "/api/mobile/" not in r.url
             and from_a.append((r.url, r.headers.get("x-project"))))
        a.reload()
        expect(picker(a)).to_contain_text("fixture-a")
        a.get_by_text("fixture-a-task").first.wait_for()
        onboarding = [(url, named) for url, named in from_a if urlsplit(url).path == "/api/onboarding"]
        project_requests = [(url, named) for url, named in from_a if urlsplit(url).path != "/api/onboarding"]
        assert onboarding and all(not named for _, named in onboarding), onboarding
        assert project_requests and all(named == "fixture-a" for _, named in project_requests), project_requests

        other = a.get_by_role("button", name="fixture-b/fixture-b")
        other.wait_for()
        assert "repos" not in a.get_by_role("navigation").first.inner_text()
        other.click()
        expect(a.get_by_role("button", name="fixture-b/fixture-b")).to_contain_text("승인 1")
        # Another project's running task shows the model it runs on, not the default.
        expect(a.get_by_label("선택한 작업 모델", exact=True)).to_have_text("codex:fixture-running")
        # A stopped loop whose answer turn runs reads as being worked on.
        answering = a.get_by_role("button", name="fixture-b/asked-task")
        expect(answering).to_contain_text("작업 중")
        expect(answering).not_to_contain_text("멈춤")
        # The running row's pane steers its own turn, its queue and its session's permissions.
        expect(a.get_by_role("button", name="멈춤", exact=True)).to_be_visible()
        for control in ("취소", "해제"):
            expect(a.get_by_role("button", name=control, exact=True)).to_be_visible()
        # Two other tasks stopped on the same checkout: each is its own row, with its own reason, and opens alone.
        parked, idle = (a.get_by_role("button", name=f"fixture-b/{n}") for n in ("parked-task", "idle-task"))
        expect(parked).to_contain_text("게이트")
        expect(parked).not_to_contain_text("승인")   # the checkout's approval is the running task's
        expect(idle).to_contain_text("검증")
        for row in (parked, idle):
            row.click()
            expect(row).to_have_attribute("aria-current", "true")
            expect(a.locator("nav [aria-current=true]")).to_have_count(1)
            # The checkout's running turn is not this task's: shown, never stopped, answered or steered here.
            expect(a.get_by_text("다른 작업의 턴이 돌고 있다")).to_be_visible()
            for control in ("멈춤", "취소", "해제"):
                expect(a.get_by_role("button", name=control, exact=True)).to_have_count(0)
            expect(a.get_by_role("tab", name="에이전트").locator('[title="승인을 기다린다"]')).to_have_count(0)   # nor its dot
            expect(a.get_by_role("button", name="허용", exact=True)).to_be_disabled()

        shell = page_of(context, errors)
        shell.add_init_script(SHELL)
        shell.goto(base)
        # The desktop minimum uses the portrait header. Folding the rail must also keep one launcher.
        for n, (width, folded) in enumerate(((1440, False), (1440, True), (1200, False), (960, False)), 1):
            shell.set_viewport_size({"width": width, "height": 900})
            shell.wait_for_function("mode => document.documentElement.dataset.mobileLayout === mode",
                                    arg="portrait" if width <= 1100 else "desktop")
            if folded:
                shell.get_by_role("button", name="작업 목록 접기", exact=True).click()
            shell.get_by_role("button", name="새 창", exact=True).click()
            shell.wait_for_function("n => window.__shell.calls.filter(c => c === 'new_window').length === n", arg=n)
            if folded:
                shell.get_by_role("button", name="작업 목록 펼치기", exact=True).click()
        shell.set_viewport_size({"width": 1440, "height": 900})
        shell.wait_for_function("'tauri://close-requested' in window.__shell.listeners")
        close = "window.__shell.listeners['tauri://close-requested']({ event: 'tauri://close-requested', id: 1 })"

        dialogs = []
        shell.on("dialog", lambda d: (dialogs.append(d.message), d.dismiss()))
        shell.evaluate("window.__shell.windows = ['main', 'main-2']")
        shell.evaluate(close)
        shell.wait_for_function("window.__shell.calls.includes('plugin:window|destroy')")
        assert not dialogs, f"closing one of two windows asked {dialogs}"

        def last_close(page, dialogs):
            """Closes `page` as the last window and cancels: the question it asked."""
            dialogs.clear()
            page.evaluate("window.__shell.windows = ['main']; window.__shell.calls = []")
            page.evaluate(close)
            for _ in range(80):   # the status read gives up after three seconds
                if dialogs:
                    break
                page.wait_for_timeout(100)
            page.wait_for_timeout(300)
            assert "plugin:window|destroy" not in page.evaluate("window.__shell.calls"), "a cancelled close closed"
            return dialogs[0] if dialogs else ""

        live["answers"] = 1
        asked_now = last_close(shell, dialogs)
        assert "도는 작업 2개" in asked_now and "만드는 답 1개" in asked_now, asked_now   # SHARED's turn and ASKED's
        # Review R1-2: a status read that never answers held the close for good.
        faults["stall"] = True
        assert "읽지 못했다" in last_close(shell, dialogs)
        shell.close()
        faults["stall"], faults["channels"] = False, True
        fresh = page_of(context, errors)   # no project stored, and its first channel list fails
        fresh.add_init_script(SHELL)
        fresh.on("dialog", lambda d: (dialogs.append(d.message), d.dismiss()))
        fresh.goto(base)
        fresh.wait_for_function("'tauri://close-requested' in window.__shell.listeners")
        assert "읽지 못했다" in last_close(fresh, dialogs)
        fresh.close()
        faults["channels"] = False

        # Review R1-1: a session store that throws, on reading or on a full write, kept the window
        # from starting. It only forgets the project.
        broken = page_of(context, errors)
        broken.add_init_script("""for (const name of ['getItem', 'setItem']) {
          const real = Storage.prototype[name]
          Storage.prototype[name] = function (...args) {
            if (this === window.sessionStorage) throw new DOMException('fixture', 'QuotaExceededError')
            return real.apply(this, args)
          }
        }""")
        broken.goto(base)
        expect(picker(broken)).to_contain_text("fixture-b")
        expect(picker(broken)).to_be_enabled()
        picker(broken).click()
        broken.get_by_role("option", name="fixture-a", exact=True).click()
        expect(picker(broken)).to_contain_text("fixture-a")
        broken.get_by_text("fixture-a-task").first.wait_for()
        check_plan_ownership(broken, picker)

        # Last, since a reload moves the fixture's default. The stream fails and the listing has not caught up,
        # yet the work log still names the running turn: the parked pane stays read-only on that alone.
        faults["quiet"] = True
        a.reload()
        a.get_by_role("button", name="fixture-b/parked-task").click()
        expect(a.get_by_text("fixture stream down")).to_be_visible()   # the stream's own turn no longer pends
        expect(a.get_by_text("다른 작업의 턴이 돌고 있다")).to_be_visible()
        for control in ("취소", "해제"):
            expect(a.get_by_role("button", name=control, exact=True)).to_have_count(0)
        browser.close()
    assert not errors, errors
    print("PASS: two windows keep their own projects; the rail and the close question cover every window")


if __name__ == "__main__":
    main()
