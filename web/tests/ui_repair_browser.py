"""Repair and failed-command logs stay inside their panels, folded or open.

Run after building: python web/tests/ui_repair_browser.py [--problems-json PATH]
The optional JSON string array replays a command failure without copying a user's run.
"""

import argparse
import json
import mimetypes
from pathlib import Path
import sys

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from playwright.sync_api import expect, sync_playwright

from browser_fixture import fixture, page_of, served

ROOT = Path(__file__).resolve().parents[2]
LONG_PATH = "C:/Users/fixture/" + "video-translate-overlay/" * 12
PROBLEMS = [f"Build failed: {LONG_PATH}src/Library.svelte:516:10\n"
            + "\n".join(f"    at file:///{LONG_PATH}node_modules/rolldown/dist/shared/index.mjs:{i}:10"
                        for i in range(12)), "Second independent failure"]


def model_choices(page, load, records, posted):
    def pick(group, option):
        page.get_by_role("group", name=group, exact=True).get_by_role("combobox").first.click()
        page.get_by_role("option", name=option).click()

    load()
    start = page.get_by_role("button", name="화면 진단 시작", exact=True)
    expect(start).to_be_disabled()
    pick("메인 모델", "Text only")
    page.get_by_role("group", name="보조 모델").get_by_role("combobox").first.click()
    expect(page.get_by_role("option", name="Secondary")).to_be_visible()
    expect(page.get_by_role("option", name="Text only")).to_have_count(0)
    page.keyboard.press("Escape")
    pick("메인 모델", "Primary")
    expect(page.get_by_role("group", name="보조 모델").get_by_text("메인 모델 사용")).to_be_visible()
    main = {"model": "planner", "effort": ""}
    fast = {"model": "helper", "effort": ""}
    with page.expect_response("**/api/ui/runs"):
        start.click()
    switch = page.get_by_role("button", name="모델 바꾸기", exact=True)
    expect(switch).to_be_visible()
    assert posted[-1]["role"] == main and posted[-1]["roles"] == {"main": main}
    page.get_by_role("button", name="새 진단", exact=True).click()
    pick("보조 모델", "Secondary")
    with page.expect_response("**/api/ui/runs"):
        start.click()
    expect(switch).to_be_visible()
    assert posted[-1]["roles"] == {"main": main, "fast": fast} and posted[-1]["role"] == main
    expect(page.get_by_text("메인 planner · 보조 helper", exact=True)).to_be_visible()
    editor = page.locator(".survey-models")
    switch.click()
    expect(switch.locator("..").locator(".survey-models")).to_have_count(0)
    expect(page.locator("div:has(> button[aria-expanded=true]) + .survey-models")).to_be_visible()
    pick("보조 모델", "Alternate")
    editor.get_by_role("button", name="취소").click()
    expect(editor).to_have_count(0)
    switch.click()
    expect(editor.get_by_text("Secondary", exact=True)).to_be_visible()
    pick("보조 모델", "Alternate")
    with page.expect_response("**/models"):
        page.get_by_role("button", name="바꾸기", exact=True).click()
    expect(page.get_by_text("메인 planner · 보조 alternate", exact=True)).to_be_visible()
    assert posted[-1] == {"main": main, "fast": {"model": "alternate", "effort": ""}}
    expect(switch).to_be_visible()
    for state in ("waiting", "done"):
        roles = {"main": {**main, "effort": "high"}, "fast": {**main, "effort": "low"}}
        records[0].update(state=state, roles=roles, role=roles["main"])
        load()
        expect(page.get_by_text("메인 planner (high) · 보조 planner (low)", exact=True)).to_be_visible()
        switch.click()
        expect(editor).to_be_visible()
        pick("보조 모델", "Alternate")
        with page.expect_response("**/models"):
            editor.get_by_role("button", name="바꾸기", exact=True).click()
        expect(editor).to_have_count(0)
        assert posted[-1]["fast"]["model"] == "alternate"
    records[0].update(state="running", live={"phase": "studio:fanout", "slot": "fast",
                                            "model": "alternate", "effort": "low"})
    load()
    expect(page.get_by_text("보조 · alternate (low)", exact=True)).to_be_visible()
    expect(switch).to_have_count(0)
    print("PASS: role filtering, editor reset, stopped/waiting/done changes and live effort")


def recover_shoot(page, load, records, posted):
    profile = {"command": "start", "routes": [
        {"name": "Home", "path": "/", "ready": "openView()"},
        {"name": "Detail", "path": "/detail", "ready": "openView()"},
        {"name": "Help", "path": "/help", "ready": "openHelp()"}]}
    records[:] = [dict(id="recover-run", state="stopped", phase="shoot", profile=profile,
                      stopped={"reason": "ready"}, candidates={"items": [], "screens": ["Home"]})]
    load()
    expect(page.get_by_role("button", name="재개", exact=True)).to_be_visible()
    with page.expect_response("**/recover-run/back"):
        page.get_by_role("button", name="← 화면·설정으로 돌아가기").click()
    assert posted[-1] == {"to": "confirm"}
    page.get_by_text("실행 명령과 앱 초기화, 화면 목록 고치기", exact=True).click()
    ready = page.get_by_role("textbox", name="준비 1")
    expect(ready).to_have_value("openView()")
    expect(page.get_by_role("textbox", name="준비 3")).to_have_count(0)
    edited = "openView();\nawait $ui.imagesReady()"
    ready.fill(edited)
    page.get_by_role("textbox", name="준비 2").fill("  ")
    expect(page.get_by_text("수정한 설정으로 다시 찍어 주세요.", exact=True)).to_be_visible()
    with page.expect_response("**/recover-run/preview"):
        page.get_by_role("button", name="이 설정으로 다시 찍기").click()
    routes = posted[-1]["routes"]
    assert [r["ready"] for r in routes[:2]] == [edited, edited] and "ready" not in routes[2]
    print("PASS: stopped shoot returns to settings, edits shared ready scripts and clears blank scripts")


def mockup_preview(page, run, candidates, load, requests, pictures):
    shot = page.context.browser.new_page(viewport={"width": 1920, "height": 1080})
    shot.goto(page.url.split("#", 1)[0].rstrip("/") + "/api/ui/runs/repair-fixture/candidates/1/mockup")
    pictures["full-page.png"] = shot.screenshot(full_page=True)
    shot.close()
    shots = {"1920": "full-page.png"}
    item = candidates["items"][0]
    item.update(state="done", mockups={"Library": "fixture.html"}, shots=shots, findings=[],
                request={"text": "Stale request from the previous round", "pins": []},
                views={"Library": {"mockup": "fixture.html", "shots": shots, "findings": []}},
                rounds=[{"n": 0, "summary": "Approved", "answers": [], "request": None,
                         "mockups": {"Library": "fixture.html"}, "shots": shots, "findings": [], "files": [], "structural": []}])
    candidates.update(focus=1)
    run.update(state="done", phase="done", stopped=None)
    page.set_viewport_size({"width": 1920, "height": 1080})
    load()
    iframe = page.locator('iframe[src*="/mockup?"]')
    expect(iframe).to_be_visible()
    expect(page.get_by_text('클릭·호버: 목업 조작 · 우클릭: 요소 수정·변형·핀', exact=True)).to_be_visible()
    assert iframe.get_attribute("sandbox") == "allow-scripts"
    assert iframe.evaluate("e => [e.offsetWidth,e.offsetHeight]") == [1920, 1080]
    box = iframe.locator("..").bounding_box()
    assert abs(box["width"] / box["height"] - 16 / 9) < 0.01
    frame = page.frame_locator('iframe[src*="/mockup?"]')
    modes = page.get_by_role('tablist', name='전후', exact=True)
    modes.get_by_role('tab', name='후 그림 (핀)', exact=True).click()
    expect(page.get_by_text('우클릭: 대상 지정 · 클릭: 핀 찍기', exact=True)).to_be_visible()
    modes.get_by_role('tab', name='전', exact=True).click()
    expect(page.get_by_text('클릭: 핀 찍기', exact=True)).to_be_visible()
    modes.get_by_role('tab', name='실시간 목업', exact=False).click()
    frame.get_by_role("button", name="Toggle").click()
    expect(frame.get_by_text("Opened", exact=True)).to_be_visible()
    frame.locator("li").nth(1).click(button="right")
    page.get_by_role("menuitem", name="이 목록 전체를 세 가지로", exact=False).click()
    aside = page.get_by_role("region", name="화면 개선", exact=True).locator("aside")
    expect(aside.get_by_text("목록 전체 (같은 모양 3행)", exact=True)).to_be_visible()
    page.get_by_role("button", name="세 가지 만들기", exact=True).click()
    expect(aside.get_by_text("변형 1", exact=False)).to_be_visible()
    expect(aside.locator("ol")).to_have_count(1)
    expect(aside.get_by_text("1회차 만드는 중", exact=True)).to_have_count(0)
    expect(aside.get_by_text("Stale request from the previous round", exact=False)).to_have_count(0)
    expect(aside.get_by_text("목업 HTML 작성 중", exact=True)).to_have_count(0)
    item["variants"].update(shown=1, items=[{"k": k, "summary": f"Variant {k}", "mockup": f"{k}.html"} for k in (1, 2, 3)])
    item["state"], run["state"] = "done", "done"
    expect(page.get_by_role("tablist", name="변형", exact=True)).to_be_visible(timeout=15_000)
    page.get_by_role("tablist", name="변형", exact=True).get_by_role("tab").nth(1).click()
    expect(frame.get_by_role("heading", name="Variant 2")).to_be_visible()
    page.get_by_role("button", name="2번으로 1회차 확정", exact=True).click()
    expect(page.get_by_role("tablist", name="변형", exact=True)).to_have_count(0)
    assert requests[0][1]["element"]["count"] == 3
    deep = frame.locator("#deep")
    deep.scroll_into_view_if_needed()
    deep.evaluate("""() => addEventListener('contextmenu', e => { window.__pinPoint = {
      y: e.clientY, scroll: scrollY, height: Math.max(innerHeight, document.documentElement.scrollHeight)
    } }, {once:true})""")
    deep.click(button="right")
    point = deep.evaluate("() => window.__pinPoint")
    assert point["scroll"] > 0 and point["height"] > 1080, point
    fraction = (point["y"] + point["scroll"]) / point["height"]
    page.get_by_role("menuitem", name="여기에 핀 찍기", exact=True).click()
    expect(page.get_by_label("핀 1 메모")).to_be_visible()
    modes.get_by_role('tab', name='후 그림 (핀 1)', exact=True).click()
    board = page.locator('button.cursor-crosshair')
    dot = board.locator(':scope > span[aria-hidden="true"]')
    expect(dot).to_have_count(1)
    dot.scroll_into_view_if_needed()
    expect(dot).to_be_in_viewport()
    placed = dot.evaluate("""e => { const p=e.parentElement.getBoundingClientRect(), r=e.getBoundingClientRect();
      return (r.top+r.height/2-p.top)/p.height }""")
    assert abs(placed - fraction) < 0.001, (placed, fraction, point)
    modes.get_by_role('tab', name='실시간 목업', exact=False).click()
    page.get_by_role("tablist", name="화면비", exact=True).get_by_role("tab", name="휴대폰", exact=False).click()
    expect(iframe).to_have_attribute("title", "실시간 화면 · 375px")
    assert iframe.evaluate("e => [e.offsetWidth,e.offsetHeight]") == [375, 812]
    box = iframe.locator("..").bounding_box()
    assert abs(box["width"] / box["height"] - 375 / 812) < 0.01
    worker = aside.get_by_role("group", name="구현 워커 모델")
    apply = aside.get_by_role("button", name="이대로 적용 →")
    expect(worker.get_by_text("모델 선택")).to_be_visible()
    expect(apply).to_be_disabled()
    worker.get_by_role("combobox").first.click()
    page.get_by_role("option", name="Astra").click()
    worker.get_by_role("combobox").last.click()
    page.get_by_role("option", name="medium").click()
    worker.get_by_role("switch").click()
    with page.expect_response("**/candidates/1/adopt"):
        apply.click()
    assert requests[-1] == ("adopt", {"model": "codex:gpt-6.3-astra", "effort": "medium", "fast": True})
    aside.get_by_role("checkbox", name="이 시안에 필요한 백엔드·API 변경 허용").check()
    with page.expect_response("**/candidates/1/adopt"):
        apply.click()
    assert requests[-1] == ("adopt", {**requests[-2][1], "backend": True})
    print("PASS: live mockup PC/phone ratios, sandbox, interaction, single variant progress, switch/accept and scrolled single-screen pin geometry")


def no_overflow(locator):
    measured = locator.evaluate("e => ({width: e.clientWidth, scroll: e.scrollWidth})")
    assert measured["scroll"] <= measured["width"] + 1, measured
    return measured


def output(panel, problems):
    details = panel.locator("details").filter(has=panel.page.get_by_text("출력 보기", exact=True))
    expect(details).to_have_count(1)
    assert details.get_attribute("open") is None
    no_overflow(panel)
    details.locator("summary").click()
    log = details.locator("pre")
    expected = "\n".join(problems).split("\n", 1)[1].strip()
    assert log.text_content() == expected
    no_overflow(log)
    no_overflow(panel)
    measured = log.evaluate("e => ({height: e.clientHeight, scroll: e.scrollHeight})")
    assert measured["height"] <= 192 and measured["scroll"] > measured["height"], measured
    log.evaluate("e => e.scrollTop = e.scrollHeight")
    assert log.evaluate("e => e.scrollTop > 0")
    return measured


def comparison(page, problems):
    cards = page.get_by_role("heading", name="후보 A", exact=False).locator("xpath=ancestor::section[1]")
    box = cards.locator("div[style*=\"aspect-ratio\"]").first
    expect(box).to_be_visible()
    other = page.get_by_role("heading", name="후보 B", exact=False).locator("xpath=ancestor::section[1]")

    def geometry():
        # Check at the scroll origin, including after opening a details control below the fold.
        box.evaluate("e => e.scrollTop = 0")
        measured = box.evaluate("""e => {
          const rect = x => {const r=x.getBoundingClientRect(); return {left:r.left, right:r.right, top:r.top, bottom:r.bottom, height:r.height}};
          const card=e.closest('section');
          return {box:rect(e), card:rect(card), making:rect(e.querySelector('ol')), metrics:rect(e.nextElementSibling)};
        }""")
        b, c, m, row = (measured[k] for k in ("box", "card", "making", "metrics"))
        adjacent = other.bounding_box()
        measured["nextLeft"] = adjacent["x"]
        assert c["right"] <= adjacent["x"] + 1 or c["bottom"] <= adjacent["y"] + 1, measured
        assert b["right"] <= c["right"] + 1 and b["left"] >= c["left"] - 1, measured
        assert abs(b["height"] - (b["right"] - b["left"]) * 9 / 16) <= 1 and m["top"] >= b["top"] - 1, measured
        assert b["bottom"] <= row["top"] + 1, measured
        no_overflow(box)
        return measured

    folded = geometry()
    scroll = output(box, problems)
    expanded = geometry()
    print(json.dumps({"compare": {"folded": folded, "expanded": expanded, "log": scroll}}))


def fallback(box, problems):
    # Bring the thumbnail above the composer before measuring either state.
    box.scroll_into_view_if_needed()

    def geometry():
        box.evaluate("e => e.scrollTop = 0")
        measured = box.evaluate("""e => {
          const rect = x => {const r=x.getBoundingClientRect(); return {left:r.left, right:r.right, top:r.top, bottom:r.bottom, height:r.height}};
          const style=getComputedStyle(e);
          return {box:rect(e), card:rect(e.parentElement), content:rect(e.firstElementChild), next:rect(e.nextElementSibling),
            overflowX:style.overflowX, overflowY:style.overflowY, height:e.clientHeight, scroll:e.scrollHeight};
        }""")
        b, c, content, row = (measured[k] for k in ("box", "card", "content", "next"))
        assert abs(b["height"] - (b["right"] - b["left"]) * 9 / 16) <= 1, measured
        assert b["left"] >= c["left"] - 1 and b["right"] <= c["right"] + 1, measured
        assert b["top"] >= c["top"] - 1 and b["bottom"] <= row["top"] + 1, measured
        assert content["top"] >= b["top"] - 1, measured
        assert measured["overflowX"] == "hidden" and measured["overflowY"] == "auto", measured
        no_overflow(box)
        return measured

    folded = geometry()
    output(box, problems)
    expanded = geometry()
    assert folded["box"] == expanded["box"], (folded, expanded)
    assert expanded["scroll"] > expanded["height"], expanded
    box.evaluate("e => e.scrollTop = e.scrollHeight")
    assert box.evaluate("e => e.scrollTop > 0")
    # The final line stays reachable even when both the log and its thumbnail scroll.
    expect(box.locator("pre")).to_be_in_viewport()
    print(json.dumps({"fallback": {"folded": folded, "expanded": expanded}}))


def main():
    sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
    sys.stderr.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser()
    parser.add_argument("--problems-json", type=Path)
    args = parser.parse_args()
    problems = json.loads(args.problems_json.read_text(encoding="utf-8")) if args.problems_json else PROBLEMS
    assert isinstance(problems, list) and all(isinstance(p, str) for p in problems)
    assert len("\n".join(problems)) >= 1500
    screen = {"name": "Library", "path": "/", "shots": {}, "findings": [], "kept": {}}
    candidates = {"depth": "recompose", "identity": "Library", "screens": ["Library"], "items": [
        {"id": 1, "preset": "layout", "brief": "Repair layout", "state": "repair", "repairs": 1, "problems": problems},
        {"id": 2, "preset": "hierarchy", "brief": "Other layout", "state": "queued", "repairs": 0}]}
    run = {"id": "repair-fixture", "phase": "build", "state": "running", "screens": [screen], "candidates": candidates}
    live = {"state": "off"}
    app = FastAPI()
    requests = []
    saved_worker = {}
    records, posted = [], []
    pictures = {}
    mimetypes.add_type("application/javascript", ".js")

    @app.api_route("/api/{path:path}", methods=["GET", "POST", "PUT"])
    async def api(path: str, request: Request):
        if path == "specs":
            return {**fixture(path, request.method), "worker": saved_worker or None}
        if path == "options":
            return {**fixture(path, request.method),
                    "models": [{"id": "codex:gpt-6.3-astra", "label": "Astra", "supports_fast": True},
                               {"id": "planner", "label": "Primary"}, {"id": "helper", "label": "Secondary"},
                               {"id": "alternate", "label": "Alternate"},
                               {"id": "text", "label": "Text only", "supports_images": False}],
                    "efforts": [{"id": "", "label": "기본"}, {"id": "medium", "label": "medium"}]}
        if path.endswith(("/candidates/1/adopt", "/revert")):
            body = await request.json()
            saved_worker.update({k: v for k, v in body.items() if k != "backend"})
            requests.append((path.rsplit("/", 1)[1], body))
            return run
        if path == "ui/pick.js":
            return Response((ROOT / "tool/main/ui_pick.js").read_bytes(), media_type="text/javascript")
        if path == "ui/implementation":
            return HTMLResponse('<script src="/api/ui/pick.js"></script><button id="live">Implemented</button>')
        if path.endswith("/feedback"):
            requests.append(("feedback", await request.json()))
            return {"task": "fixture"}
        if "/result/" in path:
            live.update(state="ready", rid=run["id"], cid=1, head=path.split("/")[-1], url=str(request.base_url))
            return live
        if path == "image":
            return Response(pictures[request.query_params["path"]], media_type="image/png")
        if path.endswith("/mockup"):
            variant = request.query_params.get("variant", "Original")
            return HTMLResponse('<!doctype html><html><head><meta charset="utf-8">'
                                '<script src="/api/ui/pick.js"></script></head><body style="margin:0;min-height:2600px">'
                                f'<h1>Variant {variant}</h1><ul><li class="row">One</li><li class="row">Two</li>'
                                '<li class="row">Three</li></ul><button onclick="this.textContent=\'Opened\'">Toggle</button>'
                                '<button id="deep" style="position:absolute;top:1800px;left:100px">Deep action</button>'
                                '</body></html>', headers={"Content-Security-Policy": "sandbox allow-scripts; "
                                "default-src 'none'; script-src 'self' 'unsafe-inline'; style-src 'unsafe-inline'"})
        if path.endswith("/candidates/3/drop"):
            candidates["items"][2]["state"] = "dropped"
            return run
        if path.endswith("/candidates/1/sync-system"):
            requests.append(("sync-system", await request.json()))
            return run
        if path.endswith("/candidates/compose"):
            requests.append(("compose", await request.json()))
            return run
        if "/candidates/1/variants" in path:
            item = candidates["items"][0]
            tail = path.split("/candidates/1/", 1)[1]
            body = await request.json() if tail == "variants" else {}
            requests.append((tail, body))
            if tail == "variants":
                item["state"], run["state"] = "variants", "running"
                item["variants"] = {**body, "shown": None, "items": []}
            elif tail.endswith("/accept"):
                item["rounds"].append({**item["rounds"][0], "n": 1})
                item["variants"] = None
            else:
                item["variants"]["shown"] = int(tail.rsplit("/", 1)[1])
            return run
        if path == "mobile/status":
            return {"local": True}
        if path == "channels":
            rows = fixture(path, request.method)
            return [{**rows[0], "id": "ui", "label": "화면 개선"}, *rows]
        if path in ("ui/runs/recover-run/back", "ui/runs/recover-run/preview"):
            assert request.method == "POST"
            posted.append(await request.json())
            record = records[0]
            if path.endswith("/back"):
                record.update(phase="confirm", state="waiting", proposed=record["profile"], stopped=None, candidates=None)
            else:
                record.update(phase="preview", state="running", proposed=posted[-1])
            return record
        if path == "ui/runs" and request.method == "POST":
            body = await request.json()
            posted.append(body)
            records[:] = [dict(id=body["request_id"], state="stopped", phase="profile",
                               role=body["role"], roles=body["roles"])]
            return records[0]
        if path.endswith("/models") and path.startswith("ui/runs/"):
            assert path == f'ui/runs/{records[0]["id"]}/models'
            body = await request.json()
            posted.append(body)
            records[0].update(roles=body, role=body["main"])
            return records[0]
        if path == "ui/runs":
            return {"repo": "fixture", "runs": records}
        if path == "ui/live":
            return live
        if path == "log/ui":
            return []
        return fixture(path, request.method)

    app.mount("/", StaticFiles(directory=ROOT / "web/dist", html=True))
    errors = []
    with served(app) as port, sync_playwright() as p:
        browser = p.chromium.launch()
        page = page_of(browser, errors, viewport={"width": 1280, "height": 900})

        def load():
            page.goto(f"http://127.0.0.1:{port}")
            if page.viewport_size["width"] <= 1100:
                page.get_by_role("navigation", name="화면", exact=True).get_by_role("button", name="작업 목록", exact=True).click()
            page.locator(".rail-switch").get_by_text("기능").click()
            page.get_by_role("navigation", name="기능", exact=True).get_by_role("button", name="화면 개선", exact=True).click()
            expect(page.get_by_role("region", name="화면 개선", exact=True)).to_be_visible()

        model_choices(page, load, records, posted)
        recover_shoot(page, load, records, posted)
        records[:] = [run]
        load()
        comparison(page, problems)
        bar = page.get_by_role("button", name="멈추기", exact=True).locator("..")
        expect(bar.get_by_text("다시 짜기", exact=True)).to_be_visible()
        candidates["focus"] = 1
        for width in (1280, 1920, 2560, 600):
            page.set_viewport_size({"width": width, "height": 900})
            load()
            aside = page.get_by_role("region", name="화면 개선", exact=True).locator("aside")
            print(json.dumps({"refine": {"viewport": width, "width": no_overflow(aside), "log": output(aside, problems)}}))
        run["role"] = {"model": "opus", "effort": "high"}
        live.update(state="failed", rid=run["id"], cid=1, detail="\n".join(problems))
        load()
        alert = page.get_by_role("alert").filter(has_text="띄우지 못했다")
        output(alert, problems)
        print(json.dumps({"live": no_overflow(alert)}))
        live["state"] = "refused"
        load()
        expect(page.get_by_role("alert")).to_have_text("이 앱은 다른 화면 안에 띄우는 것을 막는다 — 그림으로 고친다")
        live["state"] = "off"
        run.update(state="stopped", stopped={"reason": "failure", "detail": "\n".join(problems)})
        load()
        output(page.get_by_role("alert"), problems)
        print(json.dumps({"stopped": no_overflow(page.get_by_role("alert"))}))
        run.update(state="waiting", phase="confirm", stopped=None,
                   proposed={"command": "npm run dev", "routes": [{"name": "Library", "path": "/"}]},
                   previews={"screens": [], "fault": "\n".join(problems)})
        load()
        output(page.get_by_role("alert"), problems)
        print(json.dumps({"preview": no_overflow(page.get_by_role("alert"))}))
        # A second one-line problem must remain available even without a stack trace in the first.
        run.update(state="running", phase="build")
        candidates["items"][0]["problems"] = ["First failure", "Second failure"]
        load()
        aside = page.get_by_role("region", name="화면 개선", exact=True).locator("aside")
        aside.get_by_text("출력 보기", exact=True).click()
        expect(aside.locator("pre")).to_have_text("Second failure")
        candidates["items"][0]["problems"] = ["Single failure"]
        load()
        expect(page.get_by_text("Single failure", exact=True)).to_be_visible()
        expect(page.get_by_text("출력 보기", exact=True)).to_have_count(0)
        # Normalize leading blank lines/items and all newline styles before choosing the summary.
        for rows, head, log in ((["\nActual error\nLine 2"], "Actual error", "Line 2"),
                                (["   ", "Real error"], "Real error", ""),
                                (["\r\nActual error\rLine 2\r\nLine 3"], "Actual error", "Line 2\nLine 3"),
                                ([], "", ""), (["   "], "", "")):
            candidates["items"][0]["problems"] = rows
            load()
            aside = page.get_by_role("region", name="화면 개선", exact=True).locator("aside")
            expect(aside.locator("p.font-semibold")).to_have_count(1 if head else 0)
            expect(aside.locator("details")).to_have_count(1 if log else 0)
            if head:
                expect(aside.locator("p.font-semibold")).to_have_text(head)
            else:
                expect(aside.locator(":scope > *")).to_have_count(2)
            if log:
                aside.locator("summary").click()
                expect(aside.locator("pre")).to_have_text(log)

        pictures["preview.png"] = page.screenshot()
        card = {"name": "Library", "pictures": {"1920": "preview.png"}, "parts": {"1920": {}}, "findings": []}
        run.update(state="running", phase="preview", live={"phase": "preview Library"},
                   previews={"screens": [card], "fault": ""})
        load()
        group = page.get_by_role("group", name="고칠 화면", exact=True)
        expect(group.locator("img")).to_be_visible()
        expect(group.get_by_text("정적 규칙 위반 없음")).to_have_count(0)
        group.get_by_role("checkbox").uncheck()
        card.update(fault="Timed out", parts={"1920": {"done": True}, "375": {"fault": "Timed out"}})
        run.update(state="waiting", phase="confirm")
        expect(page.get_by_role("button", name="실패한 화면 크기만 다시 검사")).to_be_visible(timeout=10000)
        expect(group.get_by_role("checkbox")).not_to_be_checked()
        expect(group.get_by_text("정적 규칙 위반 없음")).to_have_count(0)
        expect(group.get_by_text("375px · 촬영 실패", exact=False)).to_be_visible()
        group.get_by_role("checkbox").check()
        confirm = page.get_by_role("button", name="선택한 1개 진단 →")
        expect(confirm).to_be_disabled()
        card.update(fault="", pictures={"1920": "preview.png", "375": "preview.png"},
                    parts={"1920": {"done": True}, "375": {"done": True}})
        load()
        expect(confirm).to_be_enabled()
        expect(group.get_by_text("정적 규칙 위반 없음")).to_be_visible()
        card["findings"] = [dict(source="audit", tier="floor", rule="blank-canvas", what="Sparse", widths=[1920])]
        load()
        expect(group.get_by_text("화면 구성 부족 1")).to_be_visible()
        card["findings"] = []
        page.get_by_text("실행 명령과 앱 초기화, 화면 목록 고치기").click()
        page.locator("#repair-fixture-command").fill("changed")
        expect(confirm).to_be_disabled()
        run.update(state="stopped", phase="shoot", diagnosis={"Library": {
            "320": {"done": True}, "375": {"fault": "GET /api/graph (404)"}}})
        load()
        expect(page.get_by_text("375px · 촬영 실패 — GET /api/graph (404)")).to_be_visible()
        expect(page.get_by_role("button", name="재개", exact=True)).to_be_visible()
        run.pop("diagnosis")
        run.pop("live")
        routes = [{"name": f"Page {i}", "path": f"/{i}"} for i in range(17)]
        run.update(state="waiting", phase="confirm", stopped=None,
                   proposed={"command": "npm run dev", "routes": routes},
                   previews={"screens": [{**card, **route} for route in routes], "fault": ""})
        load()
        boxes = group.get_by_role("checkbox")
        expect(boxes).to_have_count(17)
        for box in boxes.all():
            box.check()
        expect(page.get_by_role("button", name="선택한 17개 진단 →")).to_be_enabled()
        fault = "Ready failed: " + "x" * 500 + "\n" + "\n".join(problems)
        assert len(fault) > 2000
        routes = [{"name": name, "path": f"/{name.lower()}"} for name in ("Library", "Settings", "Queue")]
        run.update(state="waiting", phase="confirm", stopped=None,
                   proposed={"command": "npm run dev", "routes": routes},
                   previews={"screens": [{**route, "fault": fault} for route in routes]})
        for width in (1280, 600):
            page.set_viewport_size({"width": width, "height": 900})
            load()
            group = page.get_by_role("group", name="고칠 화면", exact=True)
            boxes = group.locator("div[style*=\"aspect-ratio\"]")
            expect(boxes).to_have_count(3)
            fallback(boxes.first, [fault])
            bounds = [box.locator("..").bounding_box() for box in boxes.all()]
            for i, a in enumerate(bounds):
                for b in bounds[i + 1:]:
                    assert a["x"] + a["width"] <= b["x"] + 1 or a["y"] + a["height"] <= b["y"] + 1, bounds
            no_overflow(group)

        reference_fault = "Reference failed: https://example.com/" + "u" * 500 + "\n" + "\n".join(problems)
        candidates["concepts"] = [{"name": "Reference concept", "label": "Reference layout", "line": "Layout idea",
                                  "pc": "Two columns", "phone": "One column", "references": [
                                      {"url": "https://example.com/library", "take": "Hierarchy", "fault": reference_fault},
                                      {"url": "https://example.org/settings", "take": "Spacing", "fault": "Short failure"},
                                      {"url": "https://example.net/queue", "take": "Rhythm"}]}]
        run.update(state="waiting", phase="presets")
        for width in (1280, 600):
            page.set_viewport_size({"width": width, "height": 900})
            load()
            concept = page.get_by_role("heading", name="후보 A · Reference concept", exact=True).locator("xpath=ancestor::section[1]")
            boxes = concept.locator("div[style*=\"aspect-ratio\"]")
            expect(boxes).to_have_count(3)
            fallback(boxes.first, [reference_fault])
            expect(boxes.nth(1)).to_have_text("찍지 못했다 — Short failure")
            expect(boxes.nth(1).locator("details")).to_have_count(0)
            expect(boxes.nth(2)).to_have_text("찍은 그림이 없다")
            no_overflow(concept)
        mockup_preview(page, run, candidates, load, requests, pictures)
        candidates["adopted"] = {"id": 1, "task": "fixture"}
        del run["role"]
        run["task"] = "작업 중"
        screen["path"] = "/api/ui/implementation"
        load()
        expect(page.get_by_text("적용 전 · 채택 시안", exact=True)).to_be_visible()
        expect(page.locator("iframe")).to_have_count(0)
        run.update(task="PR #12", implementation="b" * 40)
        result = page.get_by_role("region", name="구현 결과", exact=True)
        iframe = result.locator("iframe")
        expect(iframe).to_be_visible(timeout=15000)
        expect(page.get_by_text("미사용 30분 후 자동 종료", exact=True)).to_be_visible()
        assert iframe.evaluate("e => [e.offsetWidth,e.offsetHeight]") == [1920, 1080]
        result.get_by_role("tab", name="휴대폰").click()
        expect(iframe).to_have_attribute("title", "실시간 화면 · 375px")
        result.frame_locator("iframe").get_by_role("button", name="Implemented").click(button="right")
        page.get_by_role("menuitem", name="여기에 핀 찍기", exact=True).click()
        result.get_by_label("핀 1 메모").fill("Fix wrapping")
        with page.expect_response("**/feedback"):
            result.get_by_role("button", name="구현 수정 요청").click()
        kind, data = requests.pop()
        pin = data["pins"][0]
        assert kind == "feedback" and pin["note"] == "Fix wrapping" and pin["screen"] == "Library"
        assert pin["width"] == 375 and pin["selector"] == "button#live" and 0 < pin["x"] < 1 and 0 < pin["y"] < 1
        print("PASS: implementation starts at publication and sends a right-click phone pin")
        live.update(state="off")
        screen["path"] = "/"
        del run["implementation"]
        run["task"] = "머지됨"
        load()
        worker = page.get_by_role("group", name="구현 워커 모델")
        expect(worker.get_by_text("Astra", exact=True)).to_be_visible()
        expect(worker.get_by_role("switch")).to_be_checked()
        with page.expect_response("**/revert"):
            page.get_by_role("button", name="머지 되돌리기").click()
        assert requests[-1] == ("revert", requests[-3][1])
        del candidates["adopted"], run["task"]
        first = candidates["items"][0]
        first["problems"] = ["Current issue"]
        first["rounds"][0]["problems"] = ["Earlier issue"]
        first.update(state="done", consistency={"issues": [
            {"screen": "Settings", "width": 375, "kind": "shell", "severity": "critical", "detail": "bottom-nav"}]})
        first["views"]["Settings"] = first["views"]["Library"]
        first.pop("mockups")
        candidates.update(focus=None, screens=["Library", "Settings"], items=[first])
        run.update(state="done", phase="done", screens=[screen, {**screen, "name": "Settings"}])
        load()
        warning = page.get_by_text("⚠ 불일치 1건", exact=True)
        expect(warning).to_be_visible()
        column = page.locator("section.grid-rows-subgrid").filter(has_text="Current issue").first
        expect(column.locator(":scope > *")).to_have_count(11)
        expect(page.get_by_role("button", name="전체 A", exact=True)).to_have_count(0)
        warning.press("Enter")
        expect(page.get_by_text("Settings · 375px · shell · bottom-nav", exact=True)).to_be_visible()
        candidates["items"].append({**first, "id": 2, "consistency": {"issues": []}})
        load()
        expect(page.get_by_role("button", name="전체 A", exact=True)).to_be_visible()
        page.get_by_role("tab", name="Settings · A", exact=True).click()
        customize = page.get_by_role("button", name="A + B 맞춤 조합", exact=True)
        customize.click()
        note = page.get_by_placeholder("헤더와 필터는 A, 본문 카드 배치는 B")
        note.fill("Keep the filter")
        page.get_by_role("tab", name="Library · A", exact=True).click()
        summary = page.get_by_text("작성된 메모 · Settings", exact=True)
        expect(summary).to_be_visible()
        page.get_by_role("button", name="전체 A", exact=True).click()
        customize.click()
        expect(summary).to_have_count(0)
        page.get_by_role("tab", name="Settings · A", exact=True).click()
        expect(note).to_have_value("")
        customize.click()
        page.get_by_role("button", name="B 선택", exact=True).click()
        page.get_by_role("tab", name="Library · A", exact=True).click()
        expect(page.get_by_role("tab", name="Settings · B", exact=True)).to_be_visible()
        submit = page.get_by_role("button", name="선택 조합으로 합치고 일관성 맞추기 →", exact=True)
        with page.expect_response("**/candidates/compose"):
            submit.click()
        assert requests[-1] == ("compose", {"screens": {"Library": 1, "Settings": 2}, "phones": {"Settings": 1}, "system": 1})
        candidates.update(focus=1)
        run["screens"][1]["size"] = [400, 300]
        load()
        alert = page.get_by_role("alert").filter(has_text="화면 일관성")
        expect(alert).to_contain_text("Settings · 375px · shell · bottom-nav")
        tabs = page.get_by_role("tablist", name="회차", exact=True).get_by_role("tab")
        expect(page.get_by_text("Current issue", exact=True)).to_be_visible()
        tabs.first.click()
        expect(page.get_by_text("Earlier issue", exact=True)).to_be_visible()
        expect(page.get_by_text("Current issue", exact=True)).to_have_count(0)
        tabs.last.click()
        page.get_by_role("tab", name="Settings", exact=True).click()
        expect(alert.get_by_role("button")).to_have_count(0)
        page.get_by_role("tab", name="Library", exact=True).click()
        with page.expect_response("**/candidates/1/sync-system"):
            alert.get_by_role("button", name="이 화면(Library) 스타일·셸을 나머지 화면에도 맞추기").click()
        assert requests[-1] == ("sync-system", {"anchor_screen": "Library"})
        candidates.update(focus=None)
        run.update(screens=[screen])
        candidates.update(screens=["Library"])
        load()
        expect(column.locator(":scope > *")).to_have_count(10)
        page.get_by_role("button", name="A + B 맞춤 조합", exact=True).click()
        expect(submit).to_be_disabled()
        page.get_by_role("tablist", name="레이아웃·구성 기준").get_by_role("tab", name="후보 B").click()
        with page.expect_response("**/candidates/compose"):
            submit.click()
        assert requests[-1] == ("compose", {"screens": {"Library": 2}, "phones": {"Library": 1}, "system": 1, "notes": {}})
        ratios = page.get_by_role("tablist", name="화면비", exact=True)
        ratios.get_by_role("tab", name="휴대폰").click()
        expect(page.get_by_role("button", name="B 선택", exact=True)).to_be_visible()
        page.get_by_role("button", name="B 선택", exact=True).click()
        page.get_by_role("button", name="A + B 맞춤 조합", exact=True).click()
        expect(submit).to_have_count(0)
        candidates.update(screens=["Library", "Settings"], items=[
            {**first, "commit": "legacy", "views": {}}, {**first, "id": 2}, {**first, "id": 3}])
        run.update(screens=[screen, {**screen, "name": "Settings"}])
        load()
        expect(page.get_by_role("tab", name="Library · B", exact=True)).to_be_visible()
        page.get_by_role("button", name="C 선택", exact=True).click()
        page.get_by_role("button", name="B + C 맞춤 조합", exact=True).click()
        expect(note).to_be_visible()
        with page.expect_response("**/candidates/3/drop"):
            page.get_by_role("button", name="버리기", exact=True).last.click()
        expect(page.get_by_role("tab", name="Library · B", exact=True)).to_be_visible()
        expect(note).to_have_count(0)
        expect(submit).to_have_count(0)
        page.close()
        browser.close()
    assert not errors, errors
    print(f"PASS: {len(chr(10).join(problems))}-character output, compare/refine/live/stopped/preview, "
          "pick/reference fallbacks, normalized/empty problems")


if __name__ == "__main__":
    main()
