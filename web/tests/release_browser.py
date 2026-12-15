"""Follow a long package build without polling the GitHub preview. Run after building web/dist."""

import mimetypes
from pathlib import Path

from fastapi import FastAPI, Request, Response
from fastapi.staticfiles import StaticFiles
from playwright.sync_api import sync_playwright

from browser_fixture import fixture, page_of, served


def main(existing_candidate=False):
    mimetypes.add_type("text/javascript", ".js")
    app = FastAPI()
    previews = []
    polls = []
    targets = []
    press = {"boot": "one", "rev": 0, "state": "none"}
    offline = False

    @app.api_route("/api/{path:path}", methods=["GET", "POST"])
    async def api(path: str, request: Request):
        if path == "channels":
            return []
        if path == "connect":
            return {**fixture(path, "GET"), "rows": fixture("options", "GET")["projects"]}
        if path == "mobile/status":
            return {"local": True}
        if not path.startswith("release/"):
            return fixture(path, request.method)
        if path == "release/fixture/prepare":
            targets.append(request.query_params["platform"])
            assert request.query_params["version"] == "0.2.0" and request.query_params["bump"] == "minor"
            assert await request.json() == {"notes": "edited\nnotes"}
            press.update(state="running", version="0.2.0", preparing=True, rev=press["rev"] + 1,
                         stage="building", platform=targets[-1])
            return {"press": press}
        state = {"press": press, "settled": press["rev"] // 2,
                 "rehearsal": {"boot": "one", "rev": press["rev"], "state": "idle"}}
        if path.endswith("/rehearsal"):
            polls.append(press["state"])
            return Response(status_code=503) if offline else state
        previews.append(press["state"])
        card = {**state, "read": press["rev"], "remote": "github.com/o/r", "sha": "a" * 40, "package": True,
                "last": "v0.1.11", "versions": {"patch": "0.1.12", "minor": "0.2.0", "major": "1.0.0"},
                "notes_draft": "draft", "notes_by_version": {"0.2.0": "minor draft"}}
        if (existing_candidate and press["state"] == "none") or press.get("outcome") == "prepared":
            if previews.count("ended") == 2:
                return Response(status_code=503)
            card["candidate"] = {"id": "a", "version": "0.2.0", "platform": "windows",
                                 "folder": "fixture", "files": [], "notes": "edited\nnotes"}
        return card

    app.mount("/", StaticFiles(directory=Path(__file__).resolve().parents[1] / "dist", html=True))
    with served(app) as port, sync_playwright() as p:
        browser = p.chromium.launch()
        errors = []
        page = page_of(browser, errors)
        page.clock.install()
        page.goto(f"http://127.0.0.1:{port}")
        page.get_by_role("button", name="배포", exact=True).click()
        if existing_candidate:
            assert page.get_by_label("배포 대상").input_value() == "windows"
            page.get_by_text("준비된 파일", exact=False).wait_for()
            page.get_by_role("radio", name="고침 v0.1.12").click()
            assert not page.get_by_text("준비된 파일", exact=False).count()
        else:
            page.get_by_label("배포 대상").select_option("windows")
        editor = page.get_by_label("릴리스 노트")
        assert editor.input_value() == "draft"
        page.get_by_role("radio", name="기능 추가 v0.2.0").click()
        assert editor.input_value() == "minor draft"
        editor.fill("edited\nnotes")
        page.get_by_role("button", name="설치 파일 준비", exact=True).click()
        page.get_by_text("설치 파일 준비 중", exact=False).wait_for()
        page.get_by_text("Windows만 · 설치 파일 빌드 중").wait_for()
        offline = True
        page.clock.fast_forward(16000)
        page.get_by_text("서버 응답이 늦어", exact=False).wait_for()
        offline = False
        page.clock.fast_forward(65000)
        page.get_by_text("서버 응답이 늦어", exact=False).wait_for(state="hidden")
        assert polls.count("running") >= 2 and "running" not in previews
        press.update(state="ended", outcome="failed", rev=2)
        page.clock.fast_forward(5000)
        page.get_by_role("button", name="설치 파일 준비", exact=True).click()
        page.get_by_text("Windows만 · 설치 파일 빌드 중").wait_for()
        assert targets == ["windows", "windows"]
        press.update(state="ended", outcome="prepared", rev=4)
        page.clock.fast_forward(5000)
        page.get_by_text("자동으로 다시 확인", exact=False).wait_for()
        assert "승인 대기" in page.locator("body").inner_text()
        assert not page.get_by_role("button", name="설치 파일 준비", exact=True).count()
        page.clock.fast_forward(16000)
        page.get_by_text("준비된 파일", exact=False).wait_for()
        approve = page.get_by_role("button", name="v0.2.0 Windows만 GitHub에 게시")
        assert approve.is_disabled()
        page.get_by_role("checkbox").last.check()
        assert approve.is_enabled()
        assert "자동으로 다시 확인" not in page.locator("body").inner_text()
        assert previews == ["none", "ended", "ended", "ended"] and not errors, (previews, errors)
        if not existing_candidate:
            page.get_by_role("button", name="닫기", exact=True).last.click()
            setup_card(page)
            assert not errors, errors
        browser.close()


def setup_card(page):
    """Hold individual responses to order a stale poll, a timed-out start, and a merge."""
    page.evaluate("""() => {
        const real = window.fetch
        window.pending = {}
        window.fetch = (url, init) => {
            if (!url.startsWith('/api/release/fixture')) return real(url, init)
            const endpoint = url.split('?')[0].split('/').pop()
            return new Promise(resolve => {
                pending[endpoint] = body => {
                    delete pending[endpoint]
                    resolve(Response.json(body))
                }
            })
        }
    }""")

    def respond(endpoint, body):
        page.wait_for_function("key => !!pending[key]", arg=endpoint)
        page.evaluate("([key, body]) => pending[key](body)", [endpoint, body])

    state = {"press": {"boot": "one", "rev": 0, "state": "none"}, "settled": 0,
             "rehearsal": {"boot": "one", "rev": 0, "state": "idle"}}
    drift = {**state, "read": 0, "sha": "a" * 40, "remote": "github.com/o/r",
             "detection": {"status": "partial_drift", "summary": "desktop"}}
    page.get_by_role("button", name="배포", exact=True).click()
    page.wait_for_function("() => !!pending.fixture")
    page.clock.fast_forward(5000)
    page.wait_for_function("() => !!pending.rehearsal")
    respond("fixture", drift)
    sync = page.get_by_role("button", name="배포 설정 동기화 PR 만들기")
    sync.wait_for()
    assert page.get_by_role("button", name="다시 읽기", exact=True).is_visible()
    # This poll was sent before the initial card identified its server.
    respond("rehearsal", {**state, "rehearsal": {**state["rehearsal"], "boot": "old"},
                          "setup_task": {"id": "stale", "state": "작업 중"}})
    page.wait_for_function("() => !!pending.fixture")
    assert sync.is_visible() and "stale" not in page.locator("body").inner_text()
    respond("fixture", drift)
    sync.click()
    page.wait_for_function("() => !!pending.configure")
    assert sync.is_disabled()
    page.clock.fast_forward(16000)
    page.get_by_text("서버가 답하지 않는다", exact=False).wait_for()
    assert sync.is_enabled()
    respond("rehearsal", {**state, "setup_task": {"id": "release-setup", "state": "리뷰 대기", "pr": 42}})
    page.get_by_role("link", name="PR #42").wait_for()
    page.clock.fast_forward(5000)
    respond("rehearsal", {**state, "setup_task": None})
    respond("fixture", {**drift, "sha": "b" * 40, "detection": {"status": "configured"}, "versions": {"first": "1.2.3"}})
    page.get_by_role("button", name="v1.2.3 게시").wait_for()
    assert not sync.count() and not page.get_by_role("link", name="PR #42").count()
    page.get_by_role("button", name="닫기", exact=True).last.click()
    page.get_by_role("button", name="배포", exact=True).click()
    package = {**drift, "package": True, "last": None, "versions": {"first": "1.2.3"}, "notes_draft": "notes"}
    respond("fixture", package)
    sync.wait_for()
    prepare = page.get_by_role("button", name="설치 파일 준비", exact=True)
    prepare.click()
    task = {"id": "release-setup", "state": "작업 중"}
    respond("prepare", {"press": state["press"], "handoff": "release-setup", "setup_task": task})
    page.get_by_text("정비 PR이 머지되면", exact=False).wait_for()
    assert prepare.is_disabled() and not sync.count()
    page.clock.fast_forward(5000)
    respond("rehearsal", {**state, "setup_task": {**task, "state": "리뷰 대기", "pr": 43}})
    link = page.get_by_role("link", name="PR #43")
    link.wait_for()
    assert link.get_attribute("href") == "https://github.com/o/r/pull/43"
    page.clock.fast_forward(5000)
    respond("rehearsal", {**state, "setup_task": None})
    respond("fixture", {**package, "sha": "c" * 40, "detection": {"status": "configured"}})
    prepare.wait_for()
    assert prepare.is_enabled() and not link.count()
    prepare.click()
    respond("prepare", {"press": {**state["press"], "state": "running", "rev": 1, "preparing": True,
                                  "platform": "both", "version": "1.2.3", "stage": "building"}})
    page.get_by_text("Windows와 Android · 설치 파일 빌드 중").wait_for()


if __name__ == "__main__":
    main()
    main(existing_candidate=True)
