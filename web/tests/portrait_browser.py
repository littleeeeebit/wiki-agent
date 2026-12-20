"""Workspace visibility and filled action contrast against the built frontend."""

import mimetypes
from pathlib import Path

import pytest
from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles
from playwright.sync_api import expect, sync_playwright

from browser_fixture import fixture, page_of, pair_fixture, prepare_plan, served


@pytest.fixture(scope="module")
def site():
    # Match the app server even when the Windows registry maps JS to plain text.
    mimetypes.add_type("application/javascript", ".js")
    mimetypes.add_type("text/css", ".css")
    app = FastAPI()
    stopped = {"repo": "sample", "stage": "critique", "working": None, "waits": False,
               "stopped": {"reason": "critique", "detail": "fixture"}, "requirements": [],
               "oneshot": {"sentence": "fixture", "stage": "critique"}}

    @app.api_route("/api/{path:path}", methods=["GET", "POST", "PUT"])
    async def api(path: str, request: Request):
        if path == "mobile/status":
            return {"local": True}
        if path == "loops":
            return {"loops": [], "turns": [{"path": "second/remote-task", "repo": "second", "turn": "sample"}]}
        if path == "oneshot-specs":
            return {"specs": [stopped]}
        if path == "oneshot":
            return {"runs": [], "unavailable": {}}
        if path == "oneshot/spec/sample":
            return stopped
        return fixture(path, request.method)

    app.mount("/", StaticFiles(directory=Path(__file__).resolve().parents[1] / "dist", html=True))
    with served(app) as port, sync_playwright() as pw:
        browser = pw.chromium.launch()
        print("Chromium", browser.version)
        yield browser, f"http://127.0.0.1:{port}/"
        browser.close()


@pytest.fixture
def screen(site):
    browser, url = site
    errors = []
    page = page_of(browser, errors, viewport={"width": 375, "height": 812})
    page.set_default_timeout(6000)
    yield page, url
    page.close()
    assert not errors, errors


def test_maintenance_opens_on_tasks(screen):
    page, url = screen
    page.set_viewport_size({"width": 960, "height": 900})
    page.route("**/api/verify/main", lambda route: route.fulfill(json={"maintenance": True}))
    page.goto(url)
    page.locator('main[aria-label="참고"]').wait_for(state="attached")
    expect(page.locator("aside").get_by_text("fixture-task", exact=True).first).to_be_in_viewport()
    page.locator(".mobile-navigation").get_by_text("대화", exact=True).click()
    expect(page.locator(".conversation-pane")).to_be_in_viewport()


@pytest.mark.parametrize("running", [True, False])
def test_maintenance_problem_goes_from_automatic_check_to_merge(screen, running):
    page, url = screen
    page.set_viewport_size({"width": 1440, "height": 900})
    head = "a" * 40
    spec = {"id": "fixture-task", "repo": "fixture", "rev": 1, "worktree": "fixture-task", "goal": "Fix regression",
            "out": [], "done": [], "decisions": [], "history": [], "rounds": [], "missing": [],
            "source": {"kind": "problem"}, "grounds": {"pages": [], "files": [], "rules": []},
            "pr": {"number": 7, "head": head, "base": "main", "branch": "fixture", "url": "/pull/7"},
            "state": "리뷰 R1" if running else "머지 가능", "approved": head, "unproven": None if running else "",
            "validation": {"phase": "final_running" if running else None, "final": {"head": head, "ok": not running}}}
    page.route("**/api/verify/main", lambda route: route.fulfill(json={"maintenance": True}))
    page.route("**/api/specs", lambda route: route.fulfill(json={"project": "fixture", "specs": [spec]}))
    page.goto(url)
    page.locator(".task-row").filter(has_text="fixture-task").first.click()
    expect(page.locator('ol[aria-label="단계"] [aria-current="step"]')).to_have_text("자동 검증" if running else "머지")
    expect(page.get_by_text("메인에서 확인")).to_have_count(0)
    page.locator(".task-view-tabs").get_by_role("tab", name="리뷰", exact=True).click()
    merge = page.get_by_role("button", name="머지 ▸", exact=True)
    if running:
        expect(merge).to_have_count(0)
    else:
        expect(merge).to_be_enabled()


@pytest.mark.parametrize("task", ["fixture-task", "second/remote-task"])
def test_selected_task_heading(screen, task):
    page, url = screen
    page.goto(url)
    page.locator(".mobile-navigation").get_by_text("목록", exact=True).click()
    if task.startswith("second/"):
        page.locator(".repo-group > summary").filter(has_text="second").click()
    page.locator("aside").get_by_text(task.split("/")[-1], exact=True).first.click()
    title = page.locator(".mobile-header .portrait-title")
    expect(title).to_have_text(task)
    expect(title).to_be_in_viewport(ratio=1)
    expect(page.locator(".mobile-header .project-switch")).to_be_in_viewport()


@pytest.mark.parametrize("explicit_list", [False, True])
def test_map_status_in_viewport(screen, explicit_list):
    page, url = screen
    pending = []
    page.route("**/api/graph?*", lambda route: pending.append(route))
    page.goto(url)
    with page.expect_request("**/api/graph?*"):
        page.locator(".mobile-navigation").get_by_text("지도", exact=True).click()
    if explicit_list:
        page.locator(".map-mode").get_by_text("목록").click()

    def visible_status(message):
        expect(page.locator(".node-list")).to_be_hidden()
        expect(message).to_be_in_viewport(ratio=1)
        assert message.evaluate("""e => {
            const panel = e.parentElement.getBoundingClientRect(), status = e.getBoundingClientRect()
            return status.top >= panel.top && status.bottom <= panel.bottom
        }""")

    visible_status(page.get_by_text("지도를 그리는 중…"))
    for route in pending:
        route.fulfill(status=500, json={"detail": "fixture"})
    visible_status(page.get_by_role("alert").filter(has_text="지도를 못 읽었다"))


@pytest.mark.parametrize("theme", ["dark", "light"])
@pytest.mark.parametrize("action", ["프로젝트 추가", "재개"])
def test_filled_action_hover(screen, theme, action):
    page, url = screen
    page.set_viewport_size({"width": 1920, "height": 1080})
    page.add_init_script(f"localStorage.setItem('theme', '{theme}')")
    page.goto(url + ("#oneshot/spec:sample" if action == "재개" else ""))
    if action == "프로젝트 추가":
        page.locator(".rail-switch").get_by_text("기능").click()
        page.get_by_role("button", name="프로젝트 · 연결", exact=True).click()
    button = page.get_by_role("button", name=action, exact=True)
    expect(button).to_be_enabled()
    check_hover(button)


def check_hover(button):
    button.hover()
    ratio = button.evaluate("""async b => {
      await Promise.all(b.getAnimations().map(a => a.finished))
      const s = getComputedStyle(b)
      if (s.opacity !== '1' || !b.matches(':hover')) throw Error('Expected opaque hovered action')
      const ctx = document.createElement('canvas').getContext('2d')
      const rgb = color => {
        ctx.fillStyle = color
        ctx.fillRect(0,0,1,1)
        return ctx.getImageData(0,0,1,1).data.slice(0,3)
      }
      const luminance = color => rgb(color).reduce((sum, n, i) => {
        const c = n / 255
        return sum + [0.2126,0.7152,0.0722][i] * (c <= .04045 ? c/12.92 : ((c+.055)/1.055)**2.4)
      }, 0) + .05
      const r = luminance(s.color) / luminance(s.backgroundColor)
      return Math.max(r, 1/r)
    }""")
    print(round(ratio, 2))
    assert ratio >= 4.5


@pytest.mark.parametrize("response", [None, 200, 409], ids=["draft", "late-success", "late-refusal"])
@pytest.mark.parametrize("via", ["portrait-list", "one-shot"])
def test_plan_return(screen, via, response):
    # Returning to a retained draft starts a new visit. Neither an earlier
    # success nor an earlier error may replace what the user is editing.
    page, url = screen
    if via == "one-shot":
        page.set_viewport_size({"width": 1440, "height": 900})
    pending, loaded = [], []
    page.route("**/api/plans", lambda route: pending.append(route))
    page.on("request", lambda request: loaded.append(request.url))
    page.goto(url)
    tasks = page.locator(".mobile-navigation").get_by_text("목록", exact=True)
    planning = page.get_by_role("button", name="계획", exact=True)
    if via == "portrait-list":
        tasks.click()
    page.locator(".rail-switch").get_by_text("기능").click()
    planning.click()
    form = page.locator(".plan-page")
    goal = form.get_by_label("목표")
    goal.fill("Draft goal")
    if response:
        start = prepare_plan(page, form)
        with page.expect_request("**/api/plans"):
            start.click()
        expect(form.get_by_text("시작하는 중…")).to_be_disabled()
    if via == "portrait-list":
        tasks.click()
        expect(planning).not_to_have_attribute("aria-current", "page")
        planning.click()
    else:
        page.get_by_role("tablist", name="창").get_by_role("tab", name="원샷").click()
        expect(form).to_be_hidden()
        page.get_by_role("tab", name="유지보수", exact=True).click()
    if response:
        goal.scroll_into_view_if_needed()
    expect(goal).to_be_in_viewport()
    expect(goal).to_have_value("Draft goal")
    if response:
        goal.fill("Revised goal")
        result = {"repo": "fixture", "worktree": "original-plan-tree"} if response == 200 else {"detail": "Earlier request"}
        with page.expect_response("**/api/plans"):
            pending[0].fulfill(status=response, json=result)
        expect(start).to_be_enabled()
        expect(goal).to_have_value("Revised goal")
        expect(form.get_by_role("alert")).to_have_count(0)
        assert not any("original-plan-tree" in url for url in loaded)


def test_maintenance_tabs_preserve_plan(screen):
    page, url = screen
    page.set_viewport_size({"width": 1440, "height": 900})
    page.route("**/api/verify/main", lambda route: route.fulfill(json={"maintenance": True}))
    page.goto(url)
    page.get_by_role("button", name="참고 ▸").click()
    drawer = page.get_by_role("main", name="참고")
    drawer.get_by_role("button", name="계획", exact=True).click()
    goal = drawer.get_by_label("목표")
    goal.fill("Draft alongside task")
    for label in ("리뷰", "에이전트"):
        tab = page.locator(".task-view-tabs").get_by_role("tab", name=label, exact=True)
        tab.click()
        expect(tab).to_have_attribute("aria-selected", "true")
        expect(goal).to_be_in_viewport()
        expect(goal).to_have_value("Draft alongside task")
    page.get_by_role("button", name="참고 닫기").click()
    expect(drawer).to_be_hidden()
    page.get_by_role("button", name="참고 ▸").click()
    expect(goal).to_have_value("Draft alongside task")


@pytest.mark.parametrize("width", [375, 1440])
def test_task_project_refusal(screen, width):
    page, url = screen
    page.set_viewport_size({"width": width, "height": 812})
    options = fixture("options", "GET")
    options["projects"].append({**options["projects"][0], "id": "second"})
    page.route("**/api/options", lambda route: route.fulfill(json=options))
    page.route("**/api/config/wiki", lambda route: route.fulfill(status=409, json={"detail": "Switch refused"}))
    page.goto(url)
    if width == 375:
        page.locator(".mobile-navigation").get_by_text("작업", exact=True).click()
    else:
        page.locator(".rail-switch").get_by_text("기능").click()
        page.locator(".destinations").get_by_text("다음 작업").click()
        page.get_by_role("tab", name="작업", exact=True).click()
    picker = page.get_by_role("combobox", name="프로젝트", exact=True)
    expect(picker).to_contain_text("fixture")
    picker.click()
    page.get_by_role("option", name="second", exact=True).click()
    alert = page.get_by_role("alert").filter(has_text="Switch refused")
    expect(alert).to_be_in_viewport(ratio=1)
    expect(picker).to_contain_text("fixture")
    alert.get_by_text("닫기").click()
    expect(alert).to_have_count(0)


@pytest.mark.parametrize("theme", ["dark", "light"])
def test_landscape_selected_hover(screen, theme):
    page, url = screen
    pair_fixture(page)
    page.set_viewport_size({"width": 844, "height": 390})
    page.add_init_script(f"localStorage.setItem('theme', '{theme}')")
    page.goto(url)
    expect(page.locator("html")).to_have_attribute("data-mobile-client", "remote")
    page.evaluate("window.dispatchEvent(new CustomEvent('mobile-screen-mode', {detail: 'landscape'}))")
    group = page.get_by_role("group", name="가로 작업 공간")
    for label in ("함께", "대화", "작업"):
        button = group.get_by_role("button", name=label, exact=True)
        button.click()
        expect(button).to_have_attribute("aria-pressed", "true")
        check_hover(button)
