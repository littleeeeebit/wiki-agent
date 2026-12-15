"""Workspace visibility and filled action contrast against the built frontend."""

import mimetypes
from pathlib import Path

import pytest
from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles
from playwright.sync_api import expect, sync_playwright

from browser_fixture import fixture, page_of, served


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


@pytest.mark.parametrize("task", ["fixture-task", "second/remote-task"])
def test_selected_task_heading(screen, task):
    page, url = screen
    page.goto(url)
    page.locator(".mobile-navigation").get_by_text("목록", exact=True).click()
    page.locator("aside").get_by_text(task, exact=True).first.click()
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
@pytest.mark.parametrize("action", ["폴더 찾기", "재개"])
def test_filled_action_hover(screen, theme, action):
    page, url = screen
    page.set_viewport_size({"width": 1920, "height": 1080})
    page.add_init_script(f"localStorage.setItem('theme', '{theme}')")
    page.goto(url + ("#oneshot/spec:sample" if action == "재개" else ""))
    if action == "폴더 찾기":
        page.get_by_role("button", name="프로젝트 · 연결", exact=True).click()
    button = page.get_by_role("button", name=action, exact=True)
    expect(button).to_be_enabled()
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
    print(theme, action, round(ratio, 2))
    assert ratio >= 4.5
