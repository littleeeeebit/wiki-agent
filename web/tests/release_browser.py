"""Follow a long package build without polling the GitHub preview. Run after building web/dist."""

import mimetypes
from pathlib import Path

from fastapi import FastAPI, Request, Response
from fastapi.staticfiles import StaticFiles
from playwright.sync_api import sync_playwright

from browser_fixture import fixture, page_of, served


def main():
    mimetypes.add_type("text/javascript", ".js")
    app = FastAPI()
    previews = []
    polls = []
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
            press.update(state="running", version="0.1.11", preparing=True, rev=1, stage="building", platform="both")
            return {"press": press}
        state = {"press": press, "settled": int(press["state"] == "ended"),
                 "rehearsal": {"boot": "one", "rev": press["rev"], "state": "idle"}}
        if path.endswith("/rehearsal"):
            polls.append(press["state"])
            return Response(status_code=503) if offline else state
        previews.append(press["state"])
        card = {**state, "read": press["rev"], "remote": "github.com/o/r", "sha": "a" * 40, "package": "0.1.11"}
        if press["state"] == "ended":
            if previews.count("ended") == 1:
                return Response(status_code=503)
            card["candidate"] = {"id": "a", "platform": "both", "folder": "fixture", "files": [], "notes": "ok"}
        return card

    app.mount("/", StaticFiles(directory=Path(__file__).resolve().parents[1] / "dist", html=True))
    with served(app) as port, sync_playwright() as p:
        browser = p.chromium.launch()
        errors = []
        page = page_of(browser, errors)
        page.clock.install()
        page.goto(f"http://127.0.0.1:{port}")
        page.get_by_role("button", name="배포", exact=True).click()
        page.get_by_role("button", name="설치 파일 준비", exact=True).click()
        page.get_by_text("설치 파일 준비 중", exact=False).wait_for()
        page.get_by_text("Windows와 Android · 설치 파일 빌드 중").wait_for()
        offline = True
        page.clock.fast_forward(16000)
        page.get_by_text("서버 응답이 늦어", exact=False).wait_for()
        offline = False
        page.clock.fast_forward(65000)
        page.get_by_text("서버 응답이 늦어", exact=False).wait_for(state="hidden")
        assert polls.count("running") >= 2 and "running" not in previews
        press.update(state="ended", outcome="prepared", rev=2)
        page.clock.fast_forward(5000)
        page.get_by_text("자동으로 다시 확인", exact=False).wait_for()
        assert "승인 대기" in page.locator("body").inner_text()
        assert not page.get_by_role("button", name="설치 파일 준비", exact=True).count()
        page.clock.fast_forward(16000)
        page.get_by_text("준비된 파일", exact=False).wait_for()
        assert "자동으로 다시 확인" not in page.locator("body").inner_text()
        assert previews == ["none", "ended", "ended"] and not errors, (previews, errors)
        browser.close()


if __name__ == "__main__":
    main()
