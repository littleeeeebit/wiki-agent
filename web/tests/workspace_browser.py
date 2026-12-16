"""Run the built workspace with a temporary Map repository and synthetic PR and stream."""

import asyncio
import json
from pathlib import Path
import sys
import tempfile
import threading
from unittest.mock import patch

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles
from playwright.sync_api import expect, sync_playwright

from browser_fixture import fixture, page_of, served
from mobile_browser import ROOT, app
from main import channels, repo_tools, specs
from oneshot_browser import run
from task_models import feature


def workspace(repo, starts, maintenance=False):
    site = FastAPI()
    site.middleware("http")(app.only_this_screen)
    site.get("/api/graph/orphan-links")(app.orphan_candidates)
    site.post("/api/specs/orphan-links")(specs.connect_orphans)
    task = dict(id="fixture-task", repo="fixture", rev=1, born=1, state="PR #7",
                goal="세션 연결 상태 확인", worktree="fixture-task", workspace_mode="branch",
                branch="fixture", pr=dict(number=7, base="main", head="a"*40),
                grounds=dict(pages=[], files=[], rules=[]), history=[], decisions=[], missing=[],
                out=[], done=["git --version"], source=dict(plan=None), rounds=[])
    choice = dict(model="claude:default", effort="", source="project")
    ledger = run("ledger", "r1")
    build = run("ledger-mobile", "build", working="build")
    build["oneshot"]["retold"] = [
        dict(words=["화폐 표시를 통일하세요."], changed=["currency"], ts=1),
        dict(words=["빈 목록을 확인하세요."], changed=[], ts=2),
        dict(words=["입력 조건을 확인하세요."], changed=[], review_key="amount", ts=3),
        dict(words=["합계를 다시 검토하세요."], changed=[], review_key="total", plan="합계 표시 확인", ts=4),
    ]
    graph = fixture("graph", "GET")
    picture = repo_tools.picture(repo)
    graph["layers"]["repo"] = picture
    graph.update(findings=[], orphans=picture["orphans"])
    graph["metrics"].update(pages=len(picture["nodes"]), orphans=len(picture["orphans"]))

    async def stream():
        for i in range(600):
            await asyncio.sleep(.6)
            event = dict(turn="compact-turn", session_id="fixture", seq=i,
                         kind="tool", text=f"연결 확인 · {i+1}", meta={})
            yield f"data: {json.dumps(event)}\n\n"

    @site.api_route("/api/{path:path}", methods=["GET", "POST", "PUT", "DELETE"])
    async def api(path: str, request: Request):
        if path == "specs/fixture-task/review" and request.method == "POST":
            starts.append(await request.json())
            raise HTTPException(409, "설정이 변경되었습니다. 다시 확인하세요.")
        if request.method != "GET":
            raise HTTPException(409, "미리보기에서는 실행할 수 없습니다.")
        if path == "verify/main":
            return dict(maintenance=maintenance, branch="main", head="abcd1234")
        if path == "update":
            return dict(state="current", running="abcd1234")
        if path == "mobile/status":
            return {"local": True}
        if path == "graph":
            return graph
        if path == "specs":
            drafts = [dict(s, born=s["history"][0]["ts"], missing=[]) for s in specs.listing(repo.name)]
            return dict(project=repo.name, specs=[task, *drafts], worker=choice)
        if path == "specs/fixture-task/review/setup":
            return dict(repo=repo.name, pr=7, head=task["pr"]["head"], born=1,
                        identity=f"setup-{len(starts)}", reviewer=choice, research=choice)
        if path == "work/log":
            log = fixture(path, "GET")
            log.update(busy=True, running=dict(turn="compact-turn", session_id="fixture", seq=-1),
                       rows=[dict(role="assistant", text=f"세션 {i+1} · 연결 상태를 확인했습니다.") for i in range(24)])
            return log
        if path == "work/events":
            return StreamingResponse(stream(), media_type="text/event-stream")
        if path == "oneshot-specs":
            return {"specs": [ledger, build]}
        if path == "oneshot/spec/ledger-mobile":
            return build
        if path in ("ui/runs", "refactors"):
            return dict(repo=repo.name, scope="project", runs=[])
        if path in ("log/ui", "log/refactor"):
            return []
        if path == "suite":
            return dict(repo="fixture", history_limit=100, rows=[
                dict(id=str(i), kind="query", target=f"연결 검사 {i}", status="completed",
                     steps=[], text="연결 확인 완료") for i in range(1, 10)])
        if path == "options":
            options = fixture(path, "GET")
            options["models"].append(dict(id="opus", label="Opus", note=""))
            return options
        if path == "oneshot":
            return dict(runs=[], unavailable={})
        if path == "oneshot/spec/ledger":
            return ledger
        if path == "channels":
            rows = fixture(path, "GET")
            return rows + [dict(rows[0], id=k, label=v) for k, v in (("ui", "화면 개선"), ("refactor", "리팩터링"))]
        return fixture(path, "GET")

    site.mount("/", StaticFiles(directory=ROOT / "web/dist", html=True))
    return site


def check_review_refresh(page, url, case):
    """Only the displayed task's current, confirmed setup can authorize a start."""
    tasks = [dict(repo="remote", id=name, born=n, worktree=name, state="머지 가능",
                  pr=dict(number=n, head="a"*40), rounds=[], goal=name, history=[])
             for n, name in enumerate(("editable", "locked"), 1)]
    loops = [dict(t, pr=t["pr"]["number"], round=1, waiting=False) for t in tasks]
    starts, saves = [], []
    page.route("**/api/loops", lambda r: r.fulfill(json=dict(loops=loops, turns=[])))
    page.route("**/api/specs", lambda r: r.fulfill(json=dict(project="remote", specs=tasks))
               if r.request.headers.get("x-project") == "remote" else r.continue_())

    def settings(route):
        if route.request.method == "GET":
            return route.continue_()
        saves.append(route.request.post_data_json["repo"])
        route.fulfill(status=503, json={"detail": "Selection unavailable"})

    def setup(route):
        assert route.request.headers["x-project"] == "remote"
        task = next(t for t in tasks if t["id"] == route.request.url.split("/")[-3])
        pr = task["pr"]
        choice = dict(model="claude:default", effort="", locked=task["id"] == "locked")
        route.fulfill(json=dict(repo="remote", born=task["born"], pr=pr["number"], head=pr["head"],
                                identity=task["id"] + pr["head"], reviewer=choice, research=choice))

    def start(route):
        starts.append((route.request.headers["x-project"], route.request.post_data_json))
        route.fulfill(status=409, json={"detail": "Changed selection"})

    page.route("**/api/loop/settings", settings)
    page.route("**/api/specs/*/review/setup", setup)
    page.route("**/api/specs/*/review", start)
    page.goto(url, wait_until="domcontentloaded", timeout=20000)
    page.locator('summary[title="remote"]').click()
    page.locator(".task-row").filter(has_text="editable").click()
    card = page.locator(".review-setup")
    button = card.get_by_text("리뷰 시작", exact=True)
    expect(button).to_be_enabled()
    current = tasks[0]
    if case in ("failed-save", "locked-sibling"):
        card.get_by_role("combobox").first.click()
        page.get_by_role("option", name="Opus", exact=True).click()
        expect(card).to_contain_text("Selection unavailable")
        expect(button).to_be_disabled()
        assert saves == ["remote"]
    else:
        current["pr"]["head"] = "b"*40  # The summary for the sidebar stays identical.
    if case == "locked-sibling":
        current = tasks[1]
        page.locator(".task-row").filter(has_text="locked").click()
        expect(card).to_contain_text("지정됨")
        expect(card.get_by_role("combobox")).to_have_count(0)
    elif case == "conflict":
        with page.expect_response("**/api/specs/editable/review/setup"):
            button.click()
    else:
        with page.expect_response("**/api/specs/editable/review/setup"):
            card.get_by_text("새로고침", exact=True).click()
    expect(button).to_be_enabled()
    expect(card).not_to_contain_text("Selection unavailable")
    assert len(starts) == int(case == "conflict")
    with page.expect_response("**/api/specs/*/review"):
        button.click()
    assert len(starts) == 1 + int(case == "conflict")
    assert starts[-1] == ("remote", {"expected_setup": current["id"] + current["pr"]["head"]})


def check(url, maintenance, starts):
    errors = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        print("Chromium", browser.version, url, maintenance)
        page = page_of(browser, errors, viewport={"width": 1440, "height": 900})
        page.set_default_timeout(6000)
        for case in ("failed-save", "locked-sibling", "head-refresh", "conflict"):
            other = page_of(browser, errors, viewport={"width": 1440, "height": 900})
            other.set_default_timeout(6000)
            check_review_refresh(other, url, case)
            other.close()
            print("Passed check_review_refresh", case)
        page.goto(url)
        try:
            page.locator(".task-row").first.click()
            toggle = page.locator(".task-pane").get_by_label("자동 스크롤", exact=True)
            chat_toggle = page.locator(".conversation-pane").get_by_label("자동 스크롤", exact=True)
            expect(toggle).to_be_checked()
            toggle.uncheck()
            expect(chat_toggle).to_be_checked()
            stream = page.locator(".agent-stream")
            stream.evaluate("el => el.scrollTop = 120")
            expect(stream).to_contain_text("연결 확인 · 3", timeout=10000)
            assert stream.evaluate("el => el.scrollTop") == 120
            # Check the glyphs Chromium actually drew, including Windows fallback.
            status = ".agent-stream [role=status]"
            expect(page.locator(status).last).to_contain_text("실행 중")
            expect(page.locator(status).last).to_have_css("font-size", "14px")
            page.evaluate("document.fonts.ready")
            session = page.context.new_cdp_session(page)
            try:
                session.send("DOM.enable")
                session.send("CSS.enable")
                root = session.send("DOM.getDocument")["root"]["nodeId"]
                node = session.send("DOM.querySelector", dict(nodeId=root, selector=status))["nodeId"]
                fonts = session.send("CSS.getPlatformFontsForNode", dict(nodeId=node))["fonts"]
                assert fonts and all("gulim" not in f["familyName"].lower() for f in fonts), fonts
            finally:
                session.detach()
            page.get_by_role("tab", name="리뷰", exact=True).click()
            page.get_by_role("tab", name="에이전트", exact=True).click()
            expect(toggle).not_to_be_checked()
            toggle.check()
            page.wait_for_function("""() => {const s = document.querySelector('.agent-stream')
                return s.scrollHeight - s.scrollTop - s.clientHeight < 3}""")
            page.get_by_role("tab", name="함께", exact=True).click()
            page.set_viewport_size({"width": 1024, "height": 900})
            expect(page.locator(".composer-frame:visible")).to_have_count(1)
            expect(page.locator(".auto-scroll:visible svg")).to_be_visible()
            for width in (1101, 1280, 1915, 2070, 2560, 1440):
                page.set_viewport_size({"width": width, "height": 900})
                expect(page.locator(".composer-frame:visible")).to_have_count(2)
                tops = page.locator(".composer-frame:visible").evaluate_all(
                    "els => els.map(el => el.getBoundingClientRect().top)")
                assert len(tops) == 2 and abs(tops[0] - tops[1]) < 1, (width, tops)
            setup = page.locator(".review-setup")
            expect(setup).to_have_count(1)
            page.screenshot(path="artifacts/workspace.png")
            assert not starts
            setup.get_by_text("리뷰 시작").click()
            expect(setup).to_contain_text("다시 확인하세요")
            expect(setup.get_by_text("리뷰 시작")).to_be_enabled()
            assert starts == [{"expected_setup": "setup-0"}]
            feature(page, "다음 작업")
            transcript = page.locator(".conversation-stream")
            expect(transcript).to_contain_text("fixture-task")
            expect(transcript.get_by_text("명세 수정", exact=True)).to_have_css("font-size", "14px")
            feature(page, "지도")
            with page.expect_response("**/api/graph/orphan-links") as preview:
                page.get_by_text("고아 문서 연결", exact=True).click()
            all_links = page.get_by_label("전체 선택")
            expect(all_links).to_be_visible()
            for width in (390, 1440):
                page.set_viewport_size({"width": width, "height": 900})
                assert all_links.evaluate("el => el.offsetWidth < el.parentElement.clientWidth / 2")
                assert page.locator(".link-pair").first.evaluate("""row => {
                    const [box, text] = row.children
                    return box.getBoundingClientRect().right <= text.getBoundingClientRect().left
                        && row.scrollWidth <= row.clientWidth
                }""")
            all_links.check()
            page.get_by_role("dialog").get_by_role("checkbox").last.uncheck()
            page.get_by_text("선택 미리보기 · 2").click()
            page.screenshot(path="artifacts/map-preview.png")
            with page.expect_response("**/api/specs/orphan-links") as approval:
                page.get_by_text("승인하고 명세 만들기 · 2").click()
            for response in (preview.value, approval.value):
                print(response.request.method, response.url, response.status)
                assert response.status == 200
            expect(page.locator(".task-row")).to_have_count(2, timeout=15000)
            drafts = specs.listing("fixture")
            assert len(drafts) == 1 and not drafts[0].get("worktree")
            assert len(drafts[0]["source"]["pairs"]) == 2
            expect(transcript).to_contain_text(drafts[0]["id"])
            expect(transcript.get_by_text("시작 ▸", exact=True)).to_be_visible()
            page.screenshot(path="artifacts/draft.png")
            page.locator(".task-row").filter(has_text="fixture-task").click()
            expect(transcript).to_contain_text("fixture-task")
            expect(transcript.get_by_text("시작 ▸", exact=True)).to_have_count(0)
            page.set_viewport_size({"width": 1440, "height": 520})
            transcript.evaluate("el => el.scrollTop = 0")
            page.locator(".task-row").filter(has_text=drafts[0]["id"]).click()
            expect(transcript.get_by_text("시작 ▸", exact=True)).to_be_in_viewport(ratio=1)
            draft = page.locator(".conversation-pane .composer-frame textarea")
            for name, text in (("화면 개선", "진단 초안"), ("리팩터링", "조사 초안")):
                feature(page, name)
                expect(page.locator(".survey-setup h2")).to_contain_text(name)
                expect(page.locator(".survey-setup h2")).to_be_in_viewport(ratio=1)
                expect(page.locator(".query-toolbar")).to_have_count(0)
                expect(draft).to_have_value("")
                expect(draft).to_be_in_viewport(ratio=1)
                draft.fill(text)
            feature(page, "화면 개선")
            expect(draft).to_have_value("진단 초안")
            page.set_viewport_size({"width": 360, "height": 840})
            page.evaluate("document.documentElement.style.fontSize = '20px'")
            steps = page.locator(".diagnosis li")
            expect(steps).to_have_count(5)
            picker = page.locator(".focus-picker summary")
            expect(picker).to_be_visible()
            assert abs(picker.bounding_box()["x"] - page.locator(".diagnosis").bounding_box()["x"]) < 1
            assert steps.evaluate_all("""items => items.every(el =>
                el.scrollWidth <= el.clientWidth + 1 && el.offsetTop === items[0].offsetTop)""")
            page.evaluate("document.documentElement.style.removeProperty('font-size')")
            page.set_viewport_size({"width": 1440, "height": 900})
            page.goto(url + "#oneshot/spec%3Aledger-mobile")
            history = page.locator(".applied-history")
            entries = history.locator("details")
            expect(entries).to_have_count(3)
            expect(entries.first).to_contain_text("설계 재검토")
            expect(entries.nth(1)).to_contain_text("추가 입력 요청")
            expect(entries.nth(2)).to_contain_text("빌드 전달")
            history.get_by_text("이전 기록 더 보기").click()
            expect(entries.last).to_contain_text("설계 변경")
            entries.first.locator("summary").click()
            expect(history.get_by_text("합계 표시 확인")).to_be_visible()
            expect(page.get_by_text("작업 기록을 읽지 못했다.", exact=False)).to_have_count(0)
            page.screenshot(path="artifacts/history.png")
            page.goto(maintenance)
            page.locator(".task-row").first.click()
            expect(page.get_by_text("문제 고치기", exact=True).first).to_be_visible()
            expect(page.get_by_text("기능 추가", exact=True).first).to_be_visible()
            expect(page.locator(".review-setup")).to_have_count(1)
            assert not errors, errors
        finally:
            page.screenshot(path="artifacts/workspace-last.png")
            if errors:
                print(errors)
            browser.close()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        repo = root / "fixture"
        (repo / ".wiki").mkdir(parents=True)
        (repo / ".wiki/adapter.toml").write_text('[slots]\ngate_cmd = "git --version"\n', encoding="utf8")
        for name, body in zip(("README", "routing", "sessions", "metrics"),
                              ("routing sessions metrics", "Route tables", "Session owner", "Measurement")):
            (repo / f"{name}.md").write_text(body, encoding="utf8")
        starts = []
        with patch.object(specs, "SPECS", root / "specs"), \
             patch.object(channels, "repo_for", lambda name: repo if name == repo.name else None), \
             served(workspace(repo, starts)) as port, served(workspace(repo, starts, True)) as second:
            url = f"http://127.0.0.1:{port}/"
            maintenance = f"http://127.0.0.1:{second}/"
            if "--preview" in sys.argv:
                print(url, maintenance, flush=True)
                threading.Event().wait()
            else:
                check(url, maintenance, starts)
                print("Passed streaming, stale setup, Map draft, history and Maintenance")
