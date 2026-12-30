"""The oneshot window: the switch from maintenance with its count, the run list grouped by what needs
the owner, the stage spine, a gate sheet's per-item decisions with its folded section, the re-shown sheet, what the
owner gives the outside calls at R1, the feature board by drag and by keys, a stopped run's `[재개]`, the start
form, and an Android run's phone round.

Run after building: python web/tests/oneshot_browser.py
Serves web/dist with synthetic runs; the sheets are short Markdown like the server's, never a real run.
"""

import asyncio
import copy
import json
import os
import re
import sys
import threading
import time
from contextlib import contextmanager

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from playwright.sync_api import expect, sync_playwright

from browser_fixture import page_of, served
from mobile_browser import ROOT, fixture

FOLD = "흐름, 요청·응답, 용어집"
SHEET = f"""# 백엔드 설계 — demo

## 시나리오

- R1: 지출을 적으면 이번 달 합계에 더해진다
- R2: 지난 달을 고르면 그 달 목록이 보인다

![R1 화면](/shot.png) [![R1 원본](/shot.png)](https://example.com/r1) 원본 설명[^r1].

[^r1]: 첫 화면이다.

## 엔드포인트

| id | 요청 |
| --- | --- |
| E1 | `POST /spendings` |

<details><summary>{FOLD}</summary>

- E2: `GET /months/{{month}}` 의 응답
- T1: `test_a_month_lists_its_spendings`

</details>
"""
ITEMS = ["R1", "R2", "E1", "E2", "T1"]
FEATURES = [{"id": f, "name": n, "class": "every", "why": "자주 쓴다", "endpoints": []}
            for f, n in (("record", "지출 적기"), ("export", "내보내기"), ("month", "달 고르기"))]
# The S2 question rides only in `choices`: the server cuts the block from the text.
ASKED = "한 달 예산을 어떻게 정하나?"
TALK = [{"role": "agent", "text": "아래에서 골라라.",
         "choices": {"question": ASKED, "options": [{"label": "달마다 새로 정한다"}, {"label": "한 번 정하면 그대로 간다"}]}}]
REFUSED = "거절될 답"
TREE = "C:/fixture/stopped-demo-worktrees/oneshot-initial"
PNG = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000"
                    "1f15c4890000000d49444154789c6360f8cfc0000003010100c9fe92ef0000000049454e44ae426082")


def run(repo: str, stage: str, **more) -> dict:
    view = {"repo": repo, "stage": stage, "working": None, "stopped": None, "waits": stage in ("r1", "board"),
            "requirements": [], "oneshot": {"sentence": "가계부를 만들고 싶다", "stage": stage}}
    if stage == "r1":
        view |= {"sheet": SHEET, "items": ITEMS}
        view["oneshot"]["r1"] = {"round": 1, "decisions": {}, "marks": {}}
    if stage == "board":
        view["board"] = {"features": FEATURES, "first_screen": "오늘 쓴 돈", "frequency": {f["id"]: "every" for f in FEATURES}}
    for key, value in more.items():
        view[key] = value
    return view


def posting(page):
    """Waits for the click's request to answer, so `posted` holds it."""
    return page.expect_response(lambda r: r.request.method != "GET" and "/api/oneshot/spec/" in r.url)


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    views = {"demo": run("demo", "r1"), "board-demo": run("board-demo", "board"),
             "stopped-demo": run("stopped-demo", "critique", waits=False,
                                 stopped={"reason": "critique", "detail": "6회차에도 높은 발견이 남았다"}),
             "talk-demo": run("talk-demo", "spec", waits=True),
             "auto-demo": run("auto-demo", "build", working="build", waits=False)}
    views["talk-demo"]["oneshot"]["talk"] = TALK
    # The stopped run's record and worktree: what the screen tracks while a stage runs on its own.
    views["stopped-demo"] |= {"worktree": TREE, "limits": {"attempts": 3, "refusals": 5, "critiques": 6}, "switchable": True}
    views["stopped-demo"]["oneshot"] |= {
        "models": {"spec": {"model": "claude:default", "effort": ""}, "build": {"model": "claude:default", "effort": ""},
                   "review": {"model": "codex:gpt-6.1-sol", "effort": "high"}, "critic": {"model": "", "effort": ""}},
        "spend": {"usd": 12.5, "seconds": 3725, "calls": 9},
        "critiques": [{"look": 5, "head": "a" * 40, "clean": True, "findings": []},
                      {"look": 6, "head": "b" * 40, "clean": False, "findings": [
                          {"route": "/", "viewport": "phone", "state": "empty", "what": "버튼 대비가 낮다", "severity": "high"}]}]}
    tree_turns = [{"role": "user", "text": "Build the screens from the board."},
                  {"role": "assistant", "text": "Built the screens.", "steps": [{"kind": "tool", "text": "npm run build"}]}]
    posted = []
    started: dict = {}
    # A start answer held back, S1 list reads that fail, and spec list answers that are late or carry no list.
    slow = {"start": 0.0, "fail": 0, "bad": False, "hold": False}
    fake = FastAPI()

    @fake.get("/shot.png")
    def shot():
        return Response(PNG, media_type="image/png")

    @fake.api_route("/api/{path:path}", methods=["GET", "POST", "PUT", "DELETE"])
    async def api(path: str, request: Request):
        if path == "oneshot-specs":   # one broken item drops alone; the rest still shows
            if slow["bad"]:   # successful answers that carry no list
                return {"specs": None}
            return {"specs": [None, *({k: v[k] for k in ("repo", "stage", "working", "stopped", "waits")} for v in views.values())]}
        if path == "oneshot" and request.method == "POST":
            await asyncio.sleep(slow["start"])
            body = await request.json()
            posted.append(("", "start", body))
            started.update(id="0123456789abcdef", state="intake", working="intake", stopped=None, picked="",
                           sentence=body["sentence"], models=body["models"], intent=None, profile=None, proposed={},
                           identity=None, steps={}, spec=None, errors=[], warnings=[], schema={}, steps_order=[])
            return started
        if path == "oneshot":
            if slow["fail"]:   # a read that fails once, as a dropped connection would
                slow["fail"] -= 1
                return JSONResponse({"detail": "synthetic-list-failure"}, status_code=500)
            return {"runs": [None, *([started] if started else [])], "unavailable": {"desktop": "PC 앱은 Windows 에서만 만든다"}}
        if path == f"oneshot/{started.get('id')}":
            return started
        if path == "options":
            return {**fixture(path, request.method), "efforts": [{"id": "", "label": "기본", "note": ""},
                                                                  {"id": "high", "label": "high", "note": ""}],
                    "models": [{"id": "claude:default", "label": "Claude 기본", "note": ""}, {"id": "opus", "label": "Opus", "note": ""},
                               {"id": "codex:gpt-6.1-sol", "label": "GPT-6.1-Sol", "note": "Codex", "is_default": True,
                                "efforts": [{"id": "high", "label": "high", "note": ""}]}]}
        if path == "loop/settings":
            return {**fixture(path, request.method), "review_model": "codex:gpt-6.1-sol", "review_effort": "high"}
        if path.startswith("oneshot/spec/"):
            repo, _, act = path.removeprefix("oneshot/spec/").partition("/")
            if repo not in views:   # deleted, as the server answers it
                return JSONResponse({"detail": "원샷 명세가 없다"}, status_code=404)
            if request.method == "DELETE":   # a need taken back or a kept secret removed: what it names is the query
                posted.append((repo, act, dict(request.query_params)))
            if request.method == "POST":
                posted.append((repo, act, await request.json()))
                if act == "say" and posted[-1][2]["text"] == REFUSED:
                    return JSONResponse({"detail": "synthetic-reply-rejected"}, status_code=400)
                if act == "r1":   # the edit of R2 re-shows the sheet, T1 changed with it
                    again = copy.deepcopy(views[repo])
                    again["oneshot"]["r1"] = {"round": 2, "decisions": {i: {"approve": True} for i in ITEMS if i != "R2"},
                                              "marks": {"R2": "edited", "T1": "changed"}}
                    views[repo] = again
                if act == "models":   # a stopped run's switch: the run holds the new models, still stopped
                    views[repo] = {**views[repo], "oneshot": {**views[repo]["oneshot"], "models": posted[-1][2]}}
                if act == "resume":   # the critic's model call, sent 75 seconds ago, reading a file 5 seconds ago
                    views[repo] = {**views[repo], "stopped": None, "working": "critique", "oneshot": {
                        **views[repo]["oneshot"], "inflight": {
                            "role": "critic", "codex": False, "sent": time.time() - 75, "moved": time.time() - 5,
                            "doing": "Read · docs/design/core.md", "wrote": 1234}}}
            return views[repo]
        if path == "mobile/status":
            return {"local": True}
        if path == "work/log" and request.query_params.get("path") == TREE:
            return {"rows": tree_turns, "session_id": "tree", "busy": False, "running": None, "rules": [], "queued": None}
        return fixture(path, request.method)

    fake.mount("/", StaticFiles(directory=ROOT / "web/dist", html=True))
    errors = []
    with served(fake) as port, sync_playwright() as p:
        browser = p.chromium.launch()
        page = page_of(browser, errors, viewport={"width": 1280, "height": 960})
        page.goto(f"http://127.0.0.1:{port}/")
        # Maintenance says a oneshot run waits, on the switch to the oneshot window.
        switch = page.get_by_role("tablist", name="창")
        expect(switch.get_by_role("tab", name="원샷").get_by_label("결정이 필요한 실행 4개")).to_be_visible()
        switch.get_by_role("tab", name="원샷").click()
        expect(page.get_by_role("tab", name="원샷")).to_have_attribute("aria-selected", "true")
        rail = page.get_by_role("navigation", name="원샷 실행")
        need = rail.get_by_role("region", name="결정이 필요한 것")
        expect(need.get_by_role("button").filter(has_text=re.compile(r"^demo"))).to_be_visible()
        expect(need.get_by_role("button").filter(has_text="stopped-demo")).to_contain_text("멈춤 · 화면 비평")
        expect(rail.get_by_role("region", name="도는 중").get_by_role("button").filter(has_text="auto-demo")).to_be_visible()

        # The run opened by default stays when the list reorders under it, with what was typed there.
        expect(page.locator(".oneshot-shell main > header h1")).to_have_text("demo")
        page.get_by_role("region", name="R1 시트").locator("[data-item=R2]").get_by_role("button", name="고침").click()
        page.get_by_label("R2 고칠 내용").fill("합계는 달마다 따로 보여라")
        views["demo"]["waits"] = False   # board-demo is now the first that waits
        page.evaluate("window.dispatchEvent(new Event('spec-changed'))")
        expect(need.get_by_role("button").filter(has_text=re.compile(r"^demo"))).to_have_count(0)
        expect(page.locator(".oneshot-shell main > header h1")).to_have_text("demo")
        expect(page.get_by_label("R2 고칠 내용")).to_have_value("합계는 달마다 따로 보여라")
        views["demo"]["waits"] = True
        page.evaluate("window.dispatchEvent(new Event('spec-changed'))")
        rail.get_by_role("button").filter(has_text="board-demo").click()   # the sheet below starts fresh

        # R1: the stages, per-item decisions, the folded section and its "approve all".
        need.get_by_role("button").filter(has_text=re.compile(r"^demo")).click()
        strip = page.get_by_role("list", name="원샷 단계 6/20")
        expect(strip.locator("[aria-current=step]")).to_contain_text("R1 백엔드 설계")
        # the start's three, the conversation, the backend design
        expect(strip.locator("li li").filter(has_text="— 지남")).to_have_count(5)
        sheet = page.get_by_role("region", name="R1 시트")
        shown, folded = sheet.get_by_role("region", name="펼쳐진 항목"), sheet.get_by_role("region", name="접힌 부분의 항목")
        expect(shown.locator("[data-item]")).to_have_count(3)
        expect(folded.locator("[data-item]")).to_have_count(2)
        submit = sheet.get_by_role("button", name="제출", exact=True)
        for item in ("R1", "E1"):
            shown.locator(f"[data-item={item}]").get_by_role("button", name="승인").click()
        shown.locator("[data-item=R2]").get_by_role("button", name="고침").click()
        edit = shown.get_by_label("R2 고칠 내용")
        edit.press_sequentially("합계는")   # typed key by key, the item stays open where it was, focus and all
        expect(edit).to_be_visible()
        expect(edit).to_be_focused()
        edit.fill("합계는 달마다 따로 보여라")
        for item in ("R1", "E1", "R2"):   # an item decided on this sheet stays in sight
            expect(shown.locator(f"[data-item={item}]")).to_be_visible()
        expect(sheet.get_by_text("정하지 않은 항목 2개")).to_be_visible()
        expect(submit).to_be_disabled()   # the folded section's items are undecided, though nobody opened it

        # The enlarged picture: its own dialog; Escape closes only it, the sheet and its decisions stay.
        linked = sheet.get_by_role("link", name="R1 원본", exact=True)   # a linked picture is the link's content
        expect(linked.get_by_role("img", name="R1 원본")).to_be_visible()
        assert linked.get_by_role("button").count() == 0
        back = sheet.locator("a[data-footnote-backref]").get_attribute("href")   # a footnote returns to its reference
        assert back and sheet.locator(f'[id="{back[1:]}"]').count() == 1, back
        thumb = sheet.get_by_role("button", name="R1 화면")
        thumb.click()
        zoom = page.get_by_role("dialog", name="화면 사진")
        expect(zoom.get_by_role("button", name="닫기")).to_be_focused()
        page.keyboard.press("Tab")
        page.keyboard.press("Escape")
        expect(zoom).to_have_count(0)
        expect(sheet.get_by_text("정하지 않은 항목 2개")).to_be_visible()
        expect(shown.get_by_label("R2 고칠 내용")).to_have_value("합계는 달마다 따로 보여라")
        expect(thumb).to_be_focused()
        sheet.get_by_text(FOLD, exact=True).click()
        folded.get_by_role("button", name="모두 승인 (2)").click()
        expect(submit).to_be_disabled()
        sheet.get_by_role("radio", name="직접 머지").check()
        expect(sheet.get_by_text("모두 정했다")).to_be_visible()
        submit.click()
        expect(sheet.get_by_text("정하지 않은 항목 1개")).to_be_visible()   # the answer, re-shown, has landed
        repo, act, body = posted[-1]
        assert (repo, act, body["slice_merge"]) == ("demo", "r1", False), posted
        expect(sheet.get_by_role("radio", name="직접 머지")).not_to_be_checked()
        assert body["decisions"] == {"R1": {"approve": True}, "R2": {"edit": "합계는 달마다 따로 보여라"}, "E1": {"approve": True},
                                     "E2": {"approve": True}, "T1": {"approve": True}}, body
        assert body["reading"]["opened"] == [FOLD] and body["reading"]["seconds"] > 0, body

        # The re-shown sheet: what needs a decision again is open, what stays approved is collapsed.
        sheet = page.get_by_role("region", name="R1 시트")
        expect(sheet.locator("[data-item=R2]")).to_be_visible()
        expect(sheet.locator("[data-item=T1]").first).to_be_visible()
        expect(sheet.locator("[data-item=R1]")).to_be_hidden()
        expect(sheet.get_by_text("정하지 않은 항목 1개")).to_be_visible()

        # R1 on the brief: its sections first, one decision per confirmation line, the full sheet folded below,
        # and only the items decided there sent beside the lines; the rest are approved with them.
        # E1's edit was saved before a redesign that failed: still the owner's, sent with the brief untouched.
        views["demo"]["oneshot"]["r1"]["decisions"]["E1"] = {"edit": "월 합계를 함께 돌려라"}
        views["demo"]["brief"] = {"source": "s" * 64, "lines": {"R2": ["R2"]},
                                  "confirm": [{"key": "R2", "text": "지난 달은 고를 때만 불러옵니다."}],
                                  "sections": [{"name": "한 줄", "text": "달마다 쓴 돈을 적는 가계부입니다."},
                                               {"name": "알아 두실 것", "text": "이 PC 에서만 돌아갑니다."}]}
        rail.get_by_role("button").filter(has_text="board-demo").click()
        need.get_by_role("button").filter(has_text=re.compile(r"^demo")).click()
        summary = page.get_by_role("region", name="R1 요약")
        expect(summary.get_by_role("region", name="한 줄")).to_contain_text("가계부")
        send = summary.get_by_role("button", name="요약대로 제출")
        expect(send).to_be_disabled()   # the confirmation line is not decided yet
        summary.locator("[data-line=R2]").get_by_role("button", name="고침").click()
        summary.get_by_label("확인 줄 R2 고칠 내용").fill("지난 달도 바로 보여라")
        summary.get_by_text("전체 시트의 항목 5개").click()
        summary.locator("[data-item=R2]").get_by_role("button", name="승인").click()
        summary.get_by_text("전체 설계 시트", exact=True).click()
        expect(send).to_be_disabled()
        summary.get_by_role("radio", name="자동 머지 허용").check()
        expect(send).to_be_enabled()
        with posting(page):
            send.click()
        repo, act, body = posted[-1]
        assert (repo, act, body["source"], body["rest"]) == ("demo", "r1", "s" * 64, True), body
        assert body["slice_merge"] is True
        assert body["lines"] == {"R2": {"edit": "지난 달도 바로 보여라"}}, body
        assert body["decisions"] == {"E1": {"edit": "월 합계를 함께 돌려라"}, "R2": {"approve": True}}, body
        assert body["reading"]["opened"] == ["전체 시트의 항목", "전체 설계 시트"], body
        # What the owner gives the outside calls: a secret typed hidden and sent with the sheet it was given on, a
        # given need taken back with that sheet, and a kept secret no need names removed at its own route.
        views["demo"] |= {"needs": [
            {"id": "N1", "what": "번역 API 키", "kind": "secret", "env": "TRANSLATE_KEY", "calls": ["X1"], "given": False},
            {"id": "N2", "what": "번역 서비스 계정", "kind": "account", "calls": ["X1"], "given": True}],
            "secrets_kept": ["OLD_KEY"]}
        rail.get_by_role("button").filter(has_text="board-demo").click()
        need.get_by_role("button").filter(has_text=re.compile(r"^demo")).click()
        owed = page.get_by_role("region", name="주인이 줄 것")
        expect(owed.get_by_text("1개가 아직 없다.")).to_be_visible()
        key = owed.get_by_label("N1 번역 API 키 값")
        expect(key).to_have_attribute("type", "password")
        key.fill("synthetic-secret")
        with posting(page):
            owed.get_by_role("button", name="N1 번역 API 키 넣기").click()
        assert posted[-1] == ("demo", "needs/N1", {"value": "synthetic-secret", "source": "s" * 64}), posted[-1]
        expect(key).to_have_value("")
        with posting(page):
            owed.get_by_role("button", name="N2 번역 서비스 계정 지우기").click()
        assert posted[-1] == ("demo", "needs/N2", {"source": "s" * 64}), posted[-1]
        with posting(page):
            owed.get_by_role("button", name="OLD_KEY 지우기").click()
        assert posted[-1] == ("demo", "secrets/OLD_KEY", {}), posted[-1]
        # A draft never outlives its sheet: a redesign that makes N1 a program, answered to another removal,
        # shows an empty plain field, never the hidden value typed for the old N1.
        key.fill("unsent-secret")
        redesigned = copy.deepcopy(views["demo"])
        redesigned["brief"]["source"] = "r" * 64
        redesigned["needs"][0] = {"id": "N1", "what": "번역 프로그램", "kind": "tool", "calls": ["X1"], "given": False}
        views["demo"] = redesigned
        with posting(page):
            owed.get_by_role("button", name="OLD_KEY 지우기").click()
        program = owed.get_by_label("N1 번역 프로그램 프로그램 이름 또는 경로")
        expect(program).to_have_attribute("type", "text")
        expect(program).to_have_value("")
        del views["demo"]["needs"], views["demo"]["secrets_kept"]
        del views["demo"]["brief"]

        # R2 on its brief: one line per screen with that screen's pictures, the palette still picked beside it.
        r1_view = copy.deepcopy(views["demo"])
        views["demo"] |= {"stage": "r2", "front_sheet": "# 화면 설계 — demo\n\n![S1 desktop](/shot.png)\n",
                          "front_items": ["S1", "S1.states"],
                          "front_brief": {"source": "f" * 64, "lines": {"S1": ["S1", "S1.states"]},
                                          "pictures": {"S1": ["/shot.png"]},
                                          "confirm": [{"key": "S1", "text": "금액 칸이 맨 위에 있습니다."}],
                                          "sections": [{"name": "한 줄", "text": "그날 쓴 돈을 적는 화면입니다."}]}}
        views["demo"]["oneshot"] |= {"stage": "r2", "r2": {"round": 1, "decisions": {}, "marks": {}, "palette": ""},
                                     "front": {"tokens": {"palettes": [
                                         {"id": "C1", "name": "차분한 초록", "colors": {"primary": "#2f6f4e"}}]}}}
        rail.get_by_role("button").filter(has_text="board-demo").click()
        need.get_by_role("button").filter(has_text=re.compile(r"^demo")).click()
        screens = page.get_by_role("region", name="R2 요약")
        expect(screens.get_by_role("button", name="S1 화면")).to_be_visible()
        send = screens.get_by_role("button", name="요약대로 제출")
        screens.locator("[data-line=S1]").get_by_role("button", name="승인").click()
        expect(send).to_be_disabled()   # no palette picked yet
        screens.get_by_role("radio").check()
        expect(send).to_be_enabled()
        with posting(page):
            send.click()
        repo, act, body = posted[-1]
        assert (repo, act, body["source"], body["palette"]) == ("demo", "r2", "f" * 64, "C1"), body
        assert body["lines"] == {"S1": {"approve": True}} and body["decisions"] == {}, body

        # R3 on its brief: the first screen before and after under its section, each finding's shot by its line,
        # and the screens no finding names approved with the brief.
        views["demo"] = copy.deepcopy(r1_view)
        views["demo"] |= {"stage": "r3", "r3_sheet": "# 완성된 화면 — demo\n", "r3_items": ["S1", "S2"],
                          "r3_brief": {"source": "e" * 64, "lines": {"L1": ["S2"]},
                                       "pictures": {"화면": ["/before.png", "/after.png"], "L1": ["/found.png"]},
                                       "confirm": [{"key": "L1", "text": "달별 화면의 글씨가 작습니다."}],
                                       "sections": [{"name": "한 줄", "text": "완성된 화면입니다."},
                                                    {"name": "화면", "text": "첫 화면의 합계가 커졌습니다."}]}}
        views["demo"]["oneshot"] |= {"stage": "r3", "r3": {"round": 1, "decisions": {}, "marks": {}}}
        rail.get_by_role("button").filter(has_text="board-demo").click()
        need.get_by_role("button").filter(has_text=re.compile(r"^demo")).click()
        finished = page.get_by_role("region", name="R3 요약")
        expect(finished.get_by_role("region", name="화면").get_by_role("button", name="화면 사진 2")).to_be_visible()
        expect(finished.get_by_role("button", name="L1 화면")).to_be_visible()
        finished.locator("[data-line=L1]").get_by_role("button", name="승인").click()
        expect(finished.get_by_role("status").filter(has_text="나머지 항목 1개")).to_be_visible()
        with posting(page):
            finished.get_by_role("button", name="요약대로 제출").click()
        repo, act, body = posted[-1]
        assert (repo, act, body["source"], body["rest"]) == ("demo", "r3", "e" * 64, True), body
        assert body["lines"] == {"L1": {"approve": True}} and "palette" not in body, body
        views["demo"] = r1_view

        # The board: one card dragged, one moved with the arrow keys, the whole map sent once.
        page.get_by_role("navigation", name="원샷 실행").get_by_role("button").filter(has_text="board-demo").click()
        board = page.get_by_role("region", name="기능 보드")
        board.get_by_role("button", name="지출 적기 — 늘 쓴다").drag_to(board.get_by_role("group", name="가끔 쓴다"))
        expect(board.get_by_role("button", name="지출 적기 — 가끔 쓴다")).to_be_visible()
        card = board.get_by_role("button", name="내보내기 — 늘 쓴다")
        card.focus()
        page.keyboard.press("ArrowRight")
        page.keyboard.press("ArrowRight")
        expect(board.get_by_role("button", name="내보내기 — 드물게 쓴다")).to_be_focused()
        with posting(page):
            board.get_by_role("button", name="보드 제출").click()
        assert posted[-1] == ("board-demo", "board", {"frequency": {"record": "sometimes", "export": "rarely", "month": "every"},
                                                       "first_screen": "오늘 쓴 돈"}), posted[-1]

        # Several kinds: a first-screen line for each, the preview one kind's features at a time, a card its kind.
        views["board-demo"]["board"] = {**views["board-demo"]["board"],
                                        "kinds": [{"id": "android", "name": "Android 앱"}, {"id": "webapp", "name": "웹앱"}],
                                        "first_screen": {"android": "오늘 쓴 돈", "webapp": "달마다 본다"},
                                        "features": [{**FEATURES[0], "kinds": ["android"]}, *FEATURES[1:]]}
        page.get_by_role("navigation", name="원샷 실행").get_by_role("button").filter(has_text="stopped-demo").click()
        page.get_by_role("navigation", name="원샷 실행").get_by_role("button").filter(has_text="board-demo").click()
        board = page.get_by_role("region", name="기능 보드")
        expect(board.get_by_role("button", name="지출 적기 — 늘 쓴다")).to_contain_text("Android 앱 만")
        expect(board.get_by_role("button", name="내보내기 — 늘 쓴다")).not_to_contain_text("만")
        preview = board.get_by_role("img", name="보드로 정해지는 첫 화면")
        expect(preview).to_contain_text("지출 적기")
        board.get_by_role("group", name="미리 볼 종류").get_by_role("button", name="웹앱").click()
        expect(preview).not_to_contain_text("지출 적기")
        expect(preview).to_contain_text("달마다 본다")
        line = board.get_by_label("첫 화면에서 바로 하는 일 — 웹앱")
        line.fill("")
        expect(board.get_by_role("button", name="보드 제출")).to_be_disabled()
        line.fill("기록을 본다")
        with posting(page):
            board.get_by_role("button", name="보드 제출").click()
        assert posted[-1] == ("board-demo", "board", {"frequency": {f["id"]: "every" for f in FEATURES}, "first_screen": {
            "android": "오늘 쓴 돈", "webapp": "기록을 본다"}}), posted[-1]

        # A kind held at the board (a PC app before its screens ship): the features stay in view under the stop,
        # with no submission and no `[재개]`.
        views["board-demo"]["stopped"] = {"reason": "kind", "state": "board",
                                          "detail": "이 버전은 여기까지 이어 간다 — 다음 단계는 다음 버전에서 이어진다"}
        page.get_by_role("navigation", name="원샷 실행").get_by_role("button").filter(has_text="stopped-demo").click()
        page.get_by_role("navigation", name="원샷 실행").get_by_role("button").filter(has_text="board-demo").click()
        expect(page.get_by_role("alert").filter(has_text="다음 버전에서")).to_be_visible()
        board = page.get_by_role("region", name="기능 보드")
        expect(board.get_by_role("button", name="지출 적기 — 늘 쓴다")).to_be_visible()
        expect(board.get_by_role("button", name="보드 제출")).to_be_disabled()
        expect(page.get_by_role("button", name="재개")).to_have_count(0)
        views["board-demo"]["stopped"] = None

        # A stopped run: its reason and `[재개]` over what happened — the record beside, the worktree's turns below.
        page.get_by_role("navigation", name="원샷 실행").get_by_role("button").filter(has_text="stopped-demo").click()
        expect(page.get_by_role("alert").filter(has_text="화면 비평이 멈췄다")).to_contain_text("6회차에도")
        lead = page.locator(".oneshot-shell main h2").first
        expect(lead).to_have_text("화면 비평 멈춤")
        record = page.get_by_role("complementary", name="기록")
        expect(record).to_contain_text("$12.50 · 1시간 2분 · 호출 9번")
        looks = record.get_by_role("region", name="화면 비평")
        expect(looks.locator("details").first).to_contain_text("2회차 높은 발견 있음 · 촬영 6")
        expect(looks.get_by_text("버튼 대비가 낮다")).to_be_visible()   # the latest open, the earlier folded
        expect(looks.get_by_text("1회차")).to_be_visible()
        trail = page.get_by_role("region", name="작업 기록")
        expect(trail.get_by_text("npm run build")).to_be_visible()
        expect(trail.get_by_text("서버가 보낸 지시")).to_be_visible()
        # Stopped, its models change in place (plan 21a): the picker opens on the run's own, and closes once saved.
        page.get_by_role("button", name="모델 바꾸기").click()
        build = page.get_by_role("group", name="구현 모델")
        expect(page.get_by_role("group", name="리뷰 모델").get_by_role("combobox", name="모델")).to_contain_text("GPT-6.1-Sol")
        build.get_by_role("combobox", name="모델").click()
        page.get_by_role("option", name="Opus").click()
        # Read again after this save: the run then stops on a lost Codex (plan 21c).
        views["stopped-demo"] |= {
            "stopped": {"reason": "provider", "provider": "codex",
                        "detail": "모델 턴이 실패했다 — unexpected status 401 Unauthorized"},
            "lost": {"provider": "codex", "roles": ["review", "research"], "other": "claude",
                     "suggested": {"review": {"model": "opus", "effort": ""}, "research": {"model": "opus", "effort": ""}}}}
        page.get_by_role("button", name="바꾸기", exact=True).click()
        expect(page.get_by_role("button", name="모델 바꾸기")).to_be_visible()
        assert posted[-1][:2] == ("stopped-demo", "models") and posted[-1][2]["build"]["model"] == "opus", posted[-1]
        assert posted[-1][2]["review"] == {"model": "codex:gpt-6.1-sol", "effort": "high"}, posted[-1]
        # The lost provider's card names it, and the picker opens on the models offered in its place, the deep
        # search's row among them because it ran on Codex too; the owner still presses [바꾸기].
        expect(page.get_by_role("status").filter(has_text="Codex 로그인이 끊겼다")).to_contain_text("리뷰, 딥서칭")
        page.get_by_role("button", name="모델 바꾸기").click()
        expect(page.get_by_role("group", name="리뷰 모델").get_by_role("combobox", name="모델")).to_contain_text("Opus")
        expect(page.get_by_role("group", name="딥서칭 모델").get_by_role("combobox", name="모델")).to_contain_text("Opus")
        views["stopped-demo"]["lost"] = None   # the view this save answers with no longer offers anything
        page.get_by_role("button", name="바꾸기", exact=True).click()
        expect(page.get_by_role("button", name="모델 바꾸기")).to_be_visible()
        assert posted[-1][2]["review"]["model"] == "opus" and posted[-1][2]["research"]["model"] == "opus", posted[-1]
        assert posted[-1][2]["build"]["model"] == "opus", posted[-1]   # the roles not lost stay as they were
        # Once the run holds a deep-search model, a later switch shows its row too, so a save never drops it unseen;
        # the note gone first shows the view read is the one without the offer.
        expect(page.get_by_role("status").filter(has_text="로그인이 끊겼다")).to_have_count(0)
        page.get_by_role("button", name="모델 바꾸기").click()
        expect(page.get_by_role("group", name="딥서칭 모델").get_by_role("combobox", name="모델")).to_contain_text("Opus")
        page.get_by_role("button", name="취소").click()
        page.get_by_role("button", name="재개", exact=True).click()
        expect(lead.get_by_role("status")).to_contain_text("진행 중")
        expect(lead).to_contain_text("화면 비평")
        assert posted[-1][:2] == ("stopped-demo", "resume"), posted[-1]
        # Running: what runs and for how long, and a turn the server starts in the worktree shows up as it comes.
        now = page.get_by_role("region", name="지금")
        expect(now).to_contain_text("화면 비평 모델 호출")
        expect(now.get_by_role("timer")).to_contain_text("1분")
        # A model call shows that it moves, not only how long the server has waited on it.
        expect(now).to_contain_text(re.compile(r"Read · docs/design/core\.md · 답 1,234자 · 마지막 움직임 \d+초 전"))
        tree_turns.append({"role": "assistant", "text": "Fixed the button contrast.", "steps": []})
        page.evaluate(f"window.dispatchEvent(new CustomEvent('work-turn', {{ detail: {{ path: {TREE!r} }} }}))")
        expect(trail.get_by_text("Fixed the button contrast.")).to_be_visible()

        # S2: the question that rides only in `choices` is shown and answered; a refused answer stays.
        page.get_by_role("navigation", name="원샷 실행").get_by_role("button").filter(has_text="talk-demo").click()
        talk = page.get_by_role("region", name="요구 대화")
        expect(talk.get_by_text(ASKED)).to_be_visible()
        reply = talk.get_by_label("답", exact=True)
        reply.fill(REFUSED)
        talk.get_by_role("button", name="보내기").click()
        expect(page.get_by_role("alert").filter(has_text="synthetic-reply-rejected")).to_be_visible()
        expect(reply).to_have_value(REFUSED)
        talk.get_by_label("달마다 새로 정한다").check()
        with posting(page):
            talk.get_by_role("button", name="답하고 이어 가기").click()
        expect(page.get_by_role("alert")).to_have_count(0)
        assert posted[-1] == ("talk-demo", "say", {"text": "달마다 새로 정한다"}), posted[-1]
        expect(reply).to_have_value(REFUSED)   # the choice was sent, not the box
        reply.fill("좋다")
        talk.get_by_role("button", name="보내기").click()
        expect(reply).to_have_value("")
        assert posted[-1] == ("talk-demo", "say", {"text": "좋다"}), posted[-1]

        # The rail follows a spec the server saves, with no focus change: an automatic stage reaching a gate.
        row = (page.get_by_role("navigation", name="원샷 실행").get_by_role("region", name="결정이 필요한 것")
               .get_by_role("button").filter(has_text="auto-demo"))
        expect(row).to_have_count(0)
        views["auto-demo"] = run("auto-demo", "r1")
        page.evaluate("window.dispatchEvent(new Event('spec-changed'))")
        expect(row).to_be_visible()
        views["auto-demo"] = run("auto-demo", "build", working="build", waits=False)   # and a feed resync alone
        page.evaluate("window.dispatchEvent(new Event('server-resync'))")
        expect(row).to_have_count(0)

        # Back to maintenance and in again: the run last shown opens again, with the half-typed answer kept.
        reply.fill("아직 보내지 않은 답")
        page.get_by_role("tab", name="유지보수").click()
        expect(page.locator(".oneshot-shell")).to_be_hidden()
        page.locator(".rail-switch").get_by_text("기능").click()
        page.get_by_role("button", name="프로젝트 · 연결", exact=True).click()
        page.get_by_role("tab", name="원샷").click()
        expect(page.get_by_role("region", name="요구 대화")).to_be_visible()
        expect(reply).to_have_value("아직 보내지 않은 답")

        # A list answer that is not the latest, or that carries no list, deletes nothing: the run and draft stay.
        title = page.locator(".oneshot-shell main > header h1")
        # Every list hook reads on each event, so the older reads are all held in the browser and answered late,
        # with a list from before talk-demo existed.
        late: list = []
        page.route("**/api/oneshot-specs", lambda route: late.append(route) if slow["hold"] else route.continue_())
        slow["hold"] = True
        page.evaluate("window.dispatchEvent(new Event('spec-changed'))")   # the older reads
        page.wait_for_timeout(300)
        slow["hold"] = False
        page.evaluate("window.dispatchEvent(new Event('spec-changed'))")   # the newer reads, answered first
        page.wait_for_timeout(500)
        assert late, "no list read was held"
        older = [{k: v[k] for k in ("repo", "stage", "working", "stopped", "waits")}
                 for name, v in views.items() if name != "talk-demo"]
        for route in late:
            route.fulfill(json={"specs": older})
        page.wait_for_timeout(500)
        page.unroute("**/api/oneshot-specs")
        expect(title).to_have_text("talk-demo")
        expect(reply).to_have_value("아직 보내지 않은 답")
        slow["bad"] = True
        page.evaluate("window.dispatchEvent(new Event('spec-changed'))")
        page.wait_for_timeout(500)
        slow["bad"] = False
        expect(title).to_have_text("talk-demo")
        expect(reply).to_have_value("아직 보내지 않은 답")
        page.get_by_role("tab", name="유지보수").click()

        expect(page.locator(".projects-page")).to_be_visible()
        expect(page.get_by_role("button", name="새 프로젝트", exact=True)).to_have_count(0)
        page.locator(".app-shell").get_by_role("tab", name="원샷").click()
        page.get_by_role("button", name="새 실행", exact=True).click()
        expect(page.locator(".launch-form > fieldset label svg")).to_have_count(3)
        form = page.locator(".oneshot-shell main")
        expect(form.get_by_role("heading", name="새 실행")).to_be_visible()
        group = {role: form.get_by_role("group", name=f"{role} 모델") for role in ("명세", "구현", "리뷰", "루프 평가")}
        expect(group["리뷰"].get_by_role("combobox", name="모델")).to_contain_text("GPT-6.1-Sol")
        expect(group["명세"].get_by_role("combobox", name="모델")).to_contain_text("모델 선택")
        expect(group["루프 평가"].get_by_role("combobox", name="모델")).to_contain_text("자동 · Astra 6.3 또는 Gemini")
        evaluator = group["루프 평가"].get_by_role("combobox", name="모델")
        evaluator.click()
        page.get_by_role("option", name=re.compile("gemini-decision-2")).click()
        expect(group["루프 평가"]).to_contain_text("더빙 누락")
        evaluator.click()
        page.get_by_role("option", name=re.compile("자동 · Astra")).click()
        # A person's press: the list opens on the press and lies over the trigger before the release,
        # so the click lands on what holds both — never read as a click on the backdrop.
        box = group["명세"].get_by_role("combobox", name="모델").bounding_box()
        page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        page.mouse.down()
        expect(page.get_by_role("option", name="Opus")).to_be_visible()
        page.mouse.up()
        expect(form).to_be_visible()
        page.get_by_role("option", name="Opus").click()
        expect(form).to_be_visible()
        group["명세"].get_by_role("combobox", name="추론 강도").click()
        page.get_by_role("option", name="high").click()
        expect(group["구현"].get_by_role("combobox", name="모델")).to_contain_text("모델 선택")
        group["구현"].get_by_role("combobox", name="모델").click()
        page.get_by_role("option", name="Claude 기본").click()
        form.get_by_role("textbox").first.fill("가계부를 만들고 싶다")
        page.set_viewport_size({"width": 375, "height": 812})
        models_toggle = form.get_by_role("button", name="모델 설정", exact=True)
        expect(group["명세"]).to_be_hidden()
        models_toggle.click()
        expect(group["명세"].get_by_role("combobox", name="추론 강도")).to_contain_text("high")
        models_toggle.click()
        expect(form.get_by_role("textbox").first).to_have_value("가계부를 만들고 싶다")
        page.set_viewport_size({"width": 1280, "height": 960})
        # Nothing is preselected: the start waits for the owner's kind, and PC 앱 is shut on this (non-Windows) host.
        expect(form.get_by_role("button", name="원샷 시작", exact=True)).to_be_disabled()
        expect(form.get_by_role("checkbox", name="PC 앱")).to_be_disabled()
        expect(form.get_by_text("PC 앱은 Windows 에서만 만든다")).to_be_visible()
        form.get_by_role("checkbox", name="Android 앱").check()
        form.get_by_role("checkbox", name="웹앱").check()
        expect(form.get_by_text("풀 리퀘스트 하나에 형태마다의 README")).to_be_visible()
        form.get_by_role("checkbox", name="Android 앱").uncheck()
        # A start answer that lands after another run was picked only joins the list; the picked run stays.
        slow["start"] = 1.5
        form.get_by_role("button", name="원샷 시작", exact=True).click()
        rail = page.get_by_role("navigation", name="원샷 실행")
        rail.get_by_role("button").filter(has_text="talk-demo").click()
        new_row = rail.get_by_role("region", name="도는 중").get_by_role("button").filter(has_text="새 실행")
        expect(new_row).to_be_visible(timeout=5000)
        expect(page.get_by_role("region", name="요구 대화")).to_be_visible()
        assert page.url.endswith("#oneshot/spec%3Atalk-demo"), page.url
        slow["start"] = 0.0
        new_row.click()
        models = page.locator(".oneshot-shell main > header dd")
        expect(models).to_have_text(["opus · high", "Claude 기본", "codex:gpt-6.1-sol · high", "opus · high (기본)",
                                     "자동 · Astra 6.3 또는 Gemini"])
        expect(page.get_by_role("list", name="원샷 단계 1/20").locator("[aria-current=step]")).to_contain_text("하고 싶은 것")
        assert page.url.endswith("#oneshot/run%3A0123456789abcdef"), page.url
        assert posted[-1][2]["models"] == {"spec": {"model": "opus", "effort": "high"}, "build": {"model": "claude:default", "effort": ""},
                                           "review": {"model": "codex:gpt-6.1-sol", "effort": "high"},
                                           "critic": {"model": "", "effort": ""}, "evaluator": {"model": "", "effort": ""}}, posted[-1]
        assert posted[-1][2]["kinds"] == ["webapp"], posted[-1]

        # The S1 run's row and the count follow it while another run is open, through a failed list read:
        # running, then waiting for [맞다].
        expect(new_row).to_be_visible()
        expect(page.get_by_role("tab", name="원샷").get_by_label("결정이 필요한 실행 3개")).to_be_visible()   # stopped-demo resumed
        rail.get_by_role("button").filter(has_text="talk-demo").click()
        slow["fail"] = 1
        page.wait_for_timeout(3500)   # one 3s re-read fails
        assert slow["fail"] == 0, slow
        expect(new_row).to_be_visible()
        started.update(working=None, intent={"restated": "가계부", "kind": "webapp", "name": "budget", "users": "나",
                                             "first_screen": "이번 달 합계"})
        waiting = rail.get_by_role("region", name="결정이 필요한 것").get_by_role("button").filter(has_text="budget")
        expect(waiting).to_contain_text("하고 싶은 것", timeout=8000)
        expect(page.get_by_role("tab", name="원샷").get_by_label("결정이 필요한 실행 4개")).to_be_visible()
        waiting.click()
        expect(page.locator(".oneshot-shell main h2").first).to_contain_text("결정 필요")

        # A bootstrap that finishes while maintenance shows stays out of sight, and opens on the way back.
        started.update(state="bootstrap", working="bootstrap", intent=None)
        rail.get_by_role("button").filter(has_text="talk-demo").click()
        page.evaluate("window.dispatchEvent(new Event('focus'))")
        rail.get_by_role("region", name="도는 중").get_by_role("button").filter(has_text="새 실행").click()
        expect(page.locator(".oneshot-shell main h2").first).to_contain_text("저장소 만들기")
        page.get_by_role("tab", name="유지보수").click()
        started.update(state="spec", working=None, spec={"repo": "talk-demo", "id": "s"})
        page.wait_for_timeout(2500)   # the hidden pane's 1.5s read lands
        expect(page.locator(".oneshot-shell")).to_be_hidden()
        assert not page.url.split("#", 1)[-1].startswith("oneshot"), page.url
        page.get_by_role("tab", name="원샷").click()
        expect(page.get_by_role("region", name="요구 대화")).to_be_visible()

        # A deleted run is neither kept nor reopened: picked by hand, the window falls back to the default run;
        # opened by default, it moves on to the next. A failed read is not a deletion.
        title = page.locator(".oneshot-shell main > header h1")
        rail.get_by_role("button").filter(has_text="board-demo").click()
        expect(title).to_have_text("board-demo")
        board_view = views.pop("board-demo")
        page.evaluate("window.dispatchEvent(new Event('server-resync'))")   # what a deletion's `sync` sends
        expect(title).to_have_text("demo")
        expect(page).to_have_url(re.compile(r"#oneshot$"))
        views["board-demo"] = board_view
        demo_view = views.pop("demo")
        page.evaluate("window.dispatchEvent(new Event('spec-changed'))")
        expect(title).not_to_have_text("demo")
        views["demo"] = demo_view

        # Under 1100px the list is a drawer that holds the keyboard: Tab goes round inside it, Escape gives the
        # focus back to its toggle, and a run picked there takes the focus to the run's title.
        page.set_viewport_size({"width": 1000, "height": 800})
        toggle = page.get_by_role("button", name="실행 목록")
        toggle.click()
        inside = "() => !!document.activeElement?.closest('#oneshot-runs')"
        assert page.evaluate(inside)
        for key in ["Shift+Tab"] * 3 + ["Tab"] * 25:
            page.keyboard.press(key)
            assert page.evaluate(inside), key
        page.keyboard.press("Escape")
        expect(toggle).to_be_focused()
        toggle.click()
        page.locator("#oneshot-runs [aria-current=page]").focus()
        page.keyboard.press("Enter")
        expect(page.locator(".oneshot-shell main > header h1")).to_be_focused()
        browser.close()
    assert not errors, errors
    print("PASS: maintenance counts the runs that need the owner on the switch; the oneshot window groups them apart "
          "from the running; a gate sheet needs every item, folded or not, and records the folds opened; an enlarged "
          "picture closes alone; the re-shown sheet opens what needs a decision again; R1 on the brief decides each "
          "confirmation line and sends only the sheet items touched beside them; at R1 a secret is typed hidden and each need given or taken back names that sheet, a draft never outlives its sheet, and a kept secret no need names is removed; R2 on its brief shows each screen's "
          "pictures with its line and still needs a palette; R3 on its brief shows the first screen before and "
          "after and each finding's shot by its line; a kind held at the board shows it without submission; the board moves by drag and by "
          "keys; a stopped run resumes, and a stopped or running stage shows its record and its worktree's turns as they "
          "come; S2 shows its choices and keeps a refused answer; the list follows a saved spec; "
          "the switch keeps the run shown and its draft; [새 실행] opens the start form, which fixes the run models "
          "picked apart; a late start answer leaves the picked run; an S1 run's row and the count follow it through "
          "a failed read; a broken list item drops alone; the run opened by default stays when the list reorders; "
          "a deleted run is neither kept nor reopened, while a late or listless answer deletes nothing; the drawer holds the keyboard")


def tracking():
    """A running stage's turn streams while its run is shown and its stream closes when another run is, however
    often the owner goes back and forth; a stopped check counts the failed checks; critiques count by sequence,
    their shots apart, against the cap since it restarted; a failed record read says so; partial translation
    leaves progress in English, and the switch set elsewhere is followed at once."""
    trees = {name: f"C:/fixture/{name}-worktrees/oneshot-initial" for name in ("a-run", "b-run", "c-run", "d-run", "e-run", "f-run", "g-run")}
    limits = {"attempts": 3, "refusals": 5, "critiques": 6}

    def look(n, clean):
        return {"look": n, "head": "c" * 40, "clean": clean, "findings": [] if clean else [
            {"route": "/", "viewport": "phone", "state": "empty", "what": "글자가 잘린다", "severity": "high"}]}

    views = {
        "a-run": run("a-run", "build", working="build", waits=False),
        "b-run": run("b-run", "build", waits=False, stopped={"reason": "build", "detail": "검사가 세 번 실패했다"}),
        "c-run": run("c-run", "critique", working="critique", waits=False),
        # After an R3 fix, the first critique call failed: the same reason as a cap stop, and no critique.
        "d-run": run("d-run", "critique", waits=False, stopped={"reason": "critique", "detail": "비평이 그림을 받지 못했다"}),
        "e-run": run("e-run", "critique", waits=False, stopped={"reason": "critique", "detail": "6회차에도 높은 발견이 남았다",
                                                               "counted": 6}),
        # The same cap stop as a server before `counted` saved it: the count only in its detail.
        "f-run": run("f-run", "critique", waits=False, stopped={"reason": "critique",
                                                               "detail": "6회차에도 높은 발견이 남았다 — / phone empty: 글자가 잘린다"}),
        # The measurement's repair asked: its stop shows as any stage's, so the work log's form answers it.
        "g-run": run("g-run", "measure", waits=False, measure={"plan": None, "error": "", "runs": [], "pr": None,
                                                               "head": "c" * 40, "next": "owner"},
                     stopped={"reason": "asked", "detail": "구현 에이전트가 묻는다 — 작업 로그에서 답한다", "turn": "q1"}),
    }
    for name, view in views.items():
        view |= {"worktree": trees[name], "limits": limits}
    views["a-run"]["oneshot"] |= {"attempts": 1, "inflight": {"role": "build", "model": "agy:gemini-4-neon-high", "sent": time.time(), "turn": "t1"}}
    views["b-run"]["oneshot"] |= {"attempts": 3}
    views["g-run"]["oneshot"] |= {"fix": "measure", "built_head": "c" * 40}
    repaired = "재시도 간격을 어떻게 할까?"
    asks = {"question": repaired, "options": [{"label": "1초마다"}, {"label": "점점 늘린다"}]}
    # Two clean looks at shot 1 (a second look at the same shots), then an R3 fix restarted the count.
    views["c-run"]["oneshot"] |= {"critiques": [look(1, True), look(1, True), look(2, False)], "critique_base": 2}
    views["d-run"]["oneshot"] |= {"critiques": [look(1, True), look(1, True)], "critique_base": 2}
    for name in ("e-run", "f-run"):
        views[name]["oneshot"] |= {"critiques": [look(n, False) for n in range(1, 7)], "critique_base": 6}
    # `times`: each stream's open (+) and close (-), seconds from the start, for a failure to show its order.
    state = {"open": 0, "opened": 0, "fail": 1, "mode": "partial", "times": []}
    began = time.monotonic()
    translations: list = []
    fake = FastAPI()

    @fake.get("/api/work/events")
    async def events(path: str, turn: str):
        async def stream():
            state["open"] += 1
            state["opened"] += 1
            state["times"].append(f"+{time.monotonic() - began:.2f}")
            try:
                yield ('data: {"kind": "delta", "text": "Working on the build.", "turn": "t1", "session_id": "s", '
                       '"seq": 0}\n\n')
                if state["opened"] == 1:
                    burst = [
                        ("approval", "write", {"id": "a", "tool": "Write", "input": {"file_path": "file.txt"}}),
                        ("approval", "ask", {"id": "q", "tool": "AskUserQuestion", "input": {"questions": [asks]}}),
                        *(("tool", f"step-{i}", {"diff": "+change"}) for i in range(118)),
                        *(("delta", f"[{i}]", {}) for i in range(200)),
                    ]
                    for seq, (kind, text, meta) in enumerate(burst, 1):
                        event = dict(kind=kind, text=text, meta=meta, turn="t1", session_id="s", seq=seq)
                        yield f"data: {json.dumps(event)}\n\n"
                while True:   # a turn awaiting an answer: the stream stays open until the browser lets go
                    await asyncio.sleep(0.1)
            finally:
                state["open"] -= 1
                state["times"].append(f"-{time.monotonic() - began:.2f}")
        assert path == trees["a-run"] and turn == "t1", (path, turn)
        return StreamingResponse(stream(), media_type="text/event-stream")

    @fake.api_route("/api/{path:path}", methods=["GET", "POST", "PUT"])
    async def api(path: str, request: Request):
        if path == "oneshot-specs":
            return {"specs": [{k: v[k] for k in ("repo", "stage", "working", "stopped", "waits")} for v in views.values()]}
        if path.startswith("oneshot/spec/"):
            return views[path.removeprefix("oneshot/spec/").partition("/")[0]]
        if path == "switch":
            return {"translate": state["mode"] != "off", "mode": state["mode"], "usage": {"month": "2026-11", "usd": 0, "limit": 10}}
        if path == "translate":
            texts = (await request.json())["texts"]
            translations.extend(texts)
            mapping = {"Built the screens.": "화면을 만들었다.", "Reading the board.": "보드를 읽는다."}
            return {"texts": [mapping.get(t, t) for t in texts], "statuses": ["translated"] * len(texts)}
        if path == "mobile/status":
            return {"local": True}
        if path == "work/log":
            where = request.query_params.get("path")
            if where == trees["a-run"]:
                return {"rows": [], "session_id": "s", "busy": True, "rules": [], "queued": None,
                        "running": {"turn": "t1", "session_id": "s", "seq": 0}}
            if where == trees["c-run"]:
                if state["fail"]:
                    state["fail"] -= 1
                    return JSONResponse({"detail": "synthetic-log-failure"}, status_code=500)
                return {"rows": [{"role": "assistant", "text": "Built the screens.",
                                  "steps": [{"kind": "progress", "text": "Reading the board."}]}],
                        "session_id": "c", "busy": False, "running": None, "rules": [], "queued": None}
            if where == trees["g-run"]:
                return {"rows": [{"role": "assistant", "turn": "q1",
                                  "text": "고칠 방향을 묻는다.\n\n```choices\n" + json.dumps(asks, ensure_ascii=False) + "\n```\n"}],
                        "session_id": "g", "busy": False, "running": None, "rules": [], "queued": None}
            if where in (trees["b-run"], trees["d-run"], trees["e-run"], trees["f-run"]):
                return {"rows": [], "session_id": "", "busy": False, "running": None, "rules": [], "queued": None}
        return fixture(path, request.method)

    fake.mount("/", StaticFiles(directory=ROOT / "web/dist", html=True))
    errors = []

    def settled(want: int):
        for _ in range(40):
            if state["open"] == want:
                return
            time.sleep(0.1)
        raise AssertionError(f"{state['open']} streams open, {want} wanted ({state['opened']} opened)")

    with served(fake) as port, sync_playwright() as p:
        browser = p.chromium.launch()
        page = page_of(browser, errors, viewport={"width": 1600, "height": 960})
        page.goto(f"http://127.0.0.1:{port}/#oneshot")
        rail = page.get_by_role("navigation", name="원샷 실행")

        def pick(name):
            rail.get_by_role("button").filter(has_text=name).click()

        trail, record = page.get_by_role("region", name="작업 기록"), page.get_by_role("complementary", name="기록")

        pick("a-run")
        expect(trail).to_contain_text("Working on the build.")
        expect(trail).to_contain_text("".join(f"[{i}]" for i in range(200)))
        tools = trail.locator("details.tool-output summary")
        expect(tools).to_have_text([f"step-{i}" for i in range(78, 118)])
        expect(trail.get_by_role("button", name="허용", exact=True)).to_be_enabled()
        expect(trail.get_by_text(repaired)).to_be_visible()
        trail.get_by_role("button", name="앞선 단계 78개 보기").click()
        expect(tools).to_have_text([f"step-{i}" for i in range(118)])
        expect(record).to_contain_text("시도2 / 3")
        settled(1)
        pick("b-run")
        expect(record).to_contain_text("검사 실패3 / 3")   # three checks failed: no fourth try
        settled(0)
        # Each visit is looked at, as the owner does: the running turn read again, its stream open while it shows,
        # and closed once another run does — however often.
        for name in ("a-run", "b-run", "a-run", "b-run", "a-run"):
            pick(name)
            if name == "a-run":
                expect(trail).to_contain_text("Working on the build.")
                expect(record).to_contain_text("시도2 / 3")
            else:
                expect(record).to_contain_text("검사 실패3 / 3")
            settled(1 if name == "a-run" else 0)
        time.sleep(1)
        assert state["open"] == 1 and state["opened"] == 4, state   # the one shown stays open

        pick("c-run")
        settled(0)
        expect(trail.get_by_role("alert")).to_contain_text("작업 기록을 읽지 못했다")
        trail.get_by_role("button", name="다시 읽기").click()
        expect(trail.get_by_text("화면을 만들었다.")).to_be_visible()
        expect(trail.get_by_text("Reading the board.")).to_be_visible()   # partial: progress stays as it came
        assert "Reading the board." not in translations, translations
        state["mode"] = "full"   # set in maintenance's settings, which tells every record
        page.evaluate("window.dispatchEvent(new CustomEvent('switch', { detail: { translate: true, mode: 'full' } }))")
        expect(trail.get_by_text("보드를 읽는다.")).to_be_visible()
        state["mode"] = "partial"   # set in another window: this one hears only the feed's `sync`, a resync
        page.evaluate("window.dispatchEvent(new Event('server-resync'))")
        expect(trail.get_by_text("Reading the board.")).to_be_visible()

        expect(record).to_contain_text("화면 비평1 / 6 · 모두 3회")
        looks = record.get_by_role("region", name="화면 비평")
        expect(looks.locator("details summary")).to_have_text([
            re.compile(r"^3회차 높은 발견 있음 · 촬영 2"), re.compile(r"^2회차 높은 발견 없음 · 촬영 1$"),
            re.compile(r"^1회차 높은 발견 없음 · 촬영 1$")])
        pick("d-run")   # a failed call is no critique: nothing counted against the fresh cap
        expect(record).to_contain_text("화면 비평0 / 6 · 모두 2회")
        pick("e-run")   # the cap reached: the count restarted at once, the stop keeps what it reached
        expect(record).to_contain_text("화면 비평6 / 6")
        expect(record).not_to_contain_text("모두")
        pick("f-run")   # saved before `counted`: read off the stop's own words, never as none
        expect(page.locator(".oneshot-shell main > header h1")).to_have_text("f-run")
        expect(record).to_contain_text("화면 비평6 / 6")
        expect(record).not_to_contain_text("모두")
        pick("g-run")   # a measurement repair's question: answered in the work log, never the measurement screen
        expect(trail).to_contain_text(repaired)
        expect(trail.get_by_text("점점 늘린다")).to_be_visible()
        expect(page.get_by_role("button", name="재개")).to_be_visible()
        expect(page.get_by_text("리뷰 전에 진짜 서비스에 붙여 돌려 본다")).to_have_count(0)   # the measurement screen's own
        browser.close()
    assert not errors, errors
    print("PASS: a run's stream closes when another run is shown, however often; a stopped check shows the checks "
          "that failed; critiques count by sequence with their shots apart, against the cap since it restarted; a "
          "failed record read says so and reads again; partial translation leaves progress, and the switch is followed")


@contextmanager
def oneshot_window(fake: FastAPI):
    """`fake` serving the built app, and a page open on the oneshot window; no uncaught page error may be left."""

    fake.mount("/", StaticFiles(directory=ROOT / "web/dist", html=True))
    errors = []
    with served(fake) as port, sync_playwright() as p:
        browser = p.chromium.launch()
        page = page_of(browser, errors, viewport={"width": 1600, "height": 960})
        page.goto(f"http://127.0.0.1:{port}/#oneshot")
        yield page
        browser.close()
    assert not errors, errors


def phone_round():
    """An Android run's phone round: its spine holds the round, the phones are looked up on request, an
    unauthorized one cannot be picked, the pick sends its serial and whether to keep the app, a running round
    can be stopped, an empty list says another ADB server may hold the phone, and an unfinished cleanup is
    shown on the run."""
    # A run of several kinds whose first is the web app: an Android app among its kinds still owes the phone round.
    android = run("phone-demo", "phone", waits=True, kind="webapp") | {"kinds": ["webapp", "android"]}
    android["oneshot"] |= {"intent": {"kind": "webapp", "kinds": ["webapp", "android"]}, "phone": {
        "status": "waiting", "detail": "휴대폰이 잠겨 있다 — 잠금을 풀고 화면을 켠 채로 다시 시작한다", "findings": [
            {"screen": "S1", "state": "full", "what": "앱이 죽거나 응답하지 않았다", "severity": "high"}]}}
    android["phone_owned"] = [{"serial": "OLD1", "model": "", "packages": ["com.example.app.oneshot01"], "state": "pending",
                               "left": ["com.example.app.oneshot01"], "digests": {}},
                              {"serial": "OLD2", "model": "", "packages": ["com.example.app.oneshot02"], "state": "unsure",
                               "left": [], "unsure": ["com.example.app.oneshot02"], "digests": {}}]
    views = {"phone-demo": android}
    phones = {"devices": [{"serial": "R5CR10ABCDE", "state": "device", "model": "SM G991N"},
                          {"serial": "ZY22", "state": "unauthorized", "model": ""}]}
    posted: list = []
    listed: list = []
    fake = FastAPI()

    @fake.api_route("/api/{path:path}", methods=["GET", "POST", "PUT"])
    async def api(path: str, request: Request):
        if path == "oneshot-specs":
            return {"specs": [{k: v[k] for k in ("repo", "stage", "working", "stopped", "waits", "kind", "kinds")}
                              for v in views.values()]}
        if path == "oneshot/spec/phone-demo/phone/devices":
            listed.append(views["phone-demo"]["stage"])
            return phones
        if path.startswith("oneshot/spec/phone-demo"):
            if request.method == "POST":
                act = path.removeprefix("oneshot/spec/phone-demo/")
                posted.append((act, await request.json()))
                if act == "phone":
                    pick = posted[-1][1]
                    views["phone-demo"] = {**android, "working": "phone", "waits": False, "worktree": "C:/fixture/phone",
                                           "oneshot": {**android["oneshot"], "phone": {"status": "running", **pick}}}
                elif act == "phone/stop":
                    views["phone-demo"] = android
            return views["phone-demo"]
        if path == "mobile/status":
            return {"local": True}
        if path == "work/log":
            return {"rows": [], "session_id": "", "busy": False, "running": None, "rules": [], "queued": None}
        return fixture(path, request.method)

    with oneshot_window(fake) as page:
        strip = page.get_by_role("list", name="원샷 단계 18/21")
        expect(strip.locator("[aria-current=step]")).to_contain_text("휴대폰 회차")
        expect(page.get_by_role("status").filter(has_text="OLD1")).to_contain_text("com.example.app.oneshot01")
        expect(page.get_by_role("status").filter(has_text="OLD2")).to_contain_text("직접 지우고")
        expect(page.get_by_role("alert").filter(has_text="잠겨 있다")).to_be_visible()
        expect(page.get_by_role("region", name="지난 휴대폰 회차")).to_contain_text("앱이 죽거나 응답하지 않았다")
        side = page.get_by_role("complementary", name="연결된 휴대폰")
        go = side.get_by_role("button", name="이 휴대폰에서 검사")
        expect(go).to_be_disabled()
        running = page.get_by_role("region", name="휴대폰 회차", exact=True)
        with page.expect_response(lambda r: r.request.method == "POST"):
            side.get_by_role("button", name="휴대폰 대신 에뮬레이터로 검사").click()
        assert not listed and posted[-1] == ("phone", {"serial": "", "keep": False, "emulator": True}), posted
        expect(running).to_contain_text("관리 에뮬레이터에서 화면과 시나리오를 검사하는 중이다.")
        running.get_by_role("button", name="멈춤").click()
        expect(go).to_be_disabled()
        phones["devices"] = []
        side.get_by_role("button", name="휴대폰 찾기").click()
        expect(side).to_contain_text("다른 ADB 서버")
        phones["devices"] = [{"serial": "R5CR10ABCDE", "state": "device", "model": "SM G991N"},
                             {"serial": "ZY22", "state": "unauthorized", "model": ""}]
        side.get_by_role("button", name="다시 찾기").click()
        unauthorized = side.get_by_role("radio", name=re.compile("ZY22"))
        expect(unauthorized).to_be_disabled()
        expect(unauthorized).to_have_accessible_name(re.compile("USB ZY22 휴대폰 화면에서 디버깅을 허용한다"))
        side.get_by_role("radio", name=re.compile("SM G991N")).check()
        side.get_by_role("checkbox", name="통과하면 앱을 휴대폰에 남긴다").check()
        expect(go).to_be_enabled()
        with page.expect_response(lambda r: r.request.method == "POST"):
            go.click()
        assert posted[-1] == ("phone", {"serial": "R5CR10ABCDE", "keep": True, "emulator": False}), posted
        expect(running).to_contain_text("R5CR10ABCDE")
        running.get_by_role("button", name="멈춤").click()
        page.wait_for_timeout(300)
        assert posted[-1] == ("phone/stop", {}), posted
        # A passed round whose cleanup was left pending: at R3 the notice itself looks the phones up.
        views["phone-demo"] = {**android, "stage": "r3", "waits": False, "stopped": {
            "reason": "kind", "state": "r3", "detail": "R3 시트가 들어오면 이어 간다"}}
        page.reload()
        notice = page.get_by_role("status").filter(has_text="OLD1")
        expect(notice).to_be_visible()
        with page.expect_response(lambda r: r.url.endswith("/phone/devices")):
            page.get_by_role("button", name="휴대폰 찾기").click()
        assert listed[-1] == "r3", listed
    print("PASS: an Android run's spine holds the phone round; phones are looked up on request, an unauthorized one "
          "cannot be picked, and an empty list names another ADB server; the pick sends the serial and the keep choice; "
          "a running round stops on request; an unfinished cleanup is shown on the run and finished from it at R3")


def host_kinds():
    """The start form's PC app on a host the server answers for: shut while the answer is held, then shut with
    the reason off Windows, where a web-only start sends only `webapp`; shut when the answer fails or comes from a
    server that does not say; open on Windows, where it is sent."""
    host = {"mode": "held"}
    posted: list = []
    fake = FastAPI()

    @fake.api_route("/api/{path:path}", methods=["GET", "POST", "PUT"])
    async def api(path: str, request: Request):
        if path == "oneshot" and request.method == "POST":
            posted.append((await request.json())["kinds"])
            return JSONResponse({"detail": "synthetic-start-refusal"}, status_code=409)
        if path == "oneshot":
            if host["mode"] == "fail":
                return JSONResponse({"detail": "synthetic-list-failure"}, status_code=500)
            if host["mode"] == "old":   # a server from before PC apps: no `unavailable`
                return {"runs": []}
            if host["mode"] == "held":
                await asyncio.sleep(2)
            return {"runs": [], "unavailable": {} if host["mode"] == "windows" else {"desktop": "PC 앱은 Windows 에서만 만든다"}}
        if path == "oneshot-specs":
            return {"specs": []}
        if path == "mobile/status":
            return {"local": True}
        return fixture(path, request.method)

    with oneshot_window(fake) as page:
        form = page.locator(".oneshot-shell main")
        pc = form.get_by_role("checkbox", name="PC 앱")
        expect(form.get_by_text("확인하는 중")).to_be_visible()
        expect(pc).to_be_disabled()
        expect(form.get_by_text("PC 앱은 Windows 에서만 만든다")).to_be_visible(timeout=5000)
        expect(pc).to_be_disabled()
        form.get_by_role("textbox").first.fill("가계부를 만들고 싶다")
        form.get_by_role("checkbox", name="웹앱").check()
        for role in ("명세", "구현"):
            form.get_by_role("group", name=f"{role} 모델").get_by_role("combobox", name="모델").click()
            page.get_by_role("option", name="Claude 기본").click()
        form.get_by_role("button", name="원샷 시작", exact=True).click()
        page.wait_for_timeout(500)
        assert posted == [["webapp"]], posted
        for mode in ("fail", "old"):
            host["mode"] = mode
            page.reload()
            expect(form.get_by_text("확인하지 못했다")).to_be_visible()
            expect(pc).to_be_disabled()
        host["mode"] = "windows"
        page.reload()
        expect(pc).to_be_enabled()
        pc.check()
        form.get_by_role("textbox").first.fill("화면 번역기")
        for role in ("명세", "구현"):
            form.get_by_role("group", name=f"{role} 모델").get_by_role("combobox", name="모델").click()
            page.get_by_role("option", name="Claude 기본").click()
        form.get_by_role("button", name="원샷 시작", exact=True).click()
        page.wait_for_timeout(500)
        assert posted[-1] == ["desktop"], posted
    print("PASS: the start form's PC app stays shut until the host is known, and when the answer fails or does not "
          "say; off Windows it shows why and a web-only start sends only webapp; on Windows it opens and is sent")


def build_confirmation():
    """A PC app's S2: the build part's tools show each setup as stored, spaces and line breaks kept; its button
    sends exactly that offer, and while a question waits it is replaced by a note to answer first. The choice
    itself shows as stored too."""
    CHOICE = 'cargo tauri build --out "dist/Team  Tools"\n  then NSIS'   # noqa: N806 — this scenario's constant
    tools = [{"name": "npm", "setup": {"uses": "actions/setup-node@v4", "with": {"region": "east  wing", "empty": ""}}},
             {"name": "cargo", "setup": {"run": "rustup default stable\n  cargo --version"}},
             # A preinstalled tool and a command that reads `preinstalled` must not look alike.
             {"name": "node", "setup": "preinstalled"}, {"name": "rustup", "setup": {"run": "preinstalled"}},
             {"name": "git"}]
    parts = [("language", "Rust"), ("ui", "Tauri 2"), ("core", "Rust 크레이트"), ("data_store", "SQLite"), ("tests", "cargo test")]
    stack = [*({"part": p, "choice": c, "why": "주인이 골랐다", "status": "confirmed"} for p, c in parts),
             {"part": "build", "choice": CHOICE, "why": "주인이 골랐다", "status": "assumed", "tools": tools}]
    view = run("pc-demo", "spec", waits=True, kind="desktop", kinds=["desktop"])
    view["oneshot"] |= {"run": "0123456789abcdef", "intent": {"kind": "desktop", "kinds": ["desktop"]}, "stack": stack,
                        "talk": [{"role": "agent", "text": "빌드와 도구는 옆의 버튼으로 확정한다.", "choices": None}]}
    posted: list = []
    fake = FastAPI()

    @fake.api_route("/api/{path:path}", methods=["GET", "POST", "PUT"])
    async def api(path: str, request: Request):
        if path == "oneshot-specs":
            return {"specs": [{k: view[k] for k in ("repo", "stage", "working", "stopped", "waits", "kind", "kinds")}]}
        if path.startswith("oneshot/spec/pc-demo"):
            if request.method == "POST":
                posted.append((path.removeprefix("oneshot/spec/pc-demo/"), await request.json()))
                if path.endswith("/exclusions"):
                    view["oneshot"]["source_exclusions"] = [{"ts": 5, "terms": posted[-1][1]["terms"], "env": ["OLD_TOKEN"]}]
                    view["exclusion_conflict"] = "R2에 이전 서비스가 남아 있습니다."
            return view
        if path == "mobile/status":
            return {"local": True}
        return fixture(path, request.method)

    with oneshot_window(fake) as page:
        page.goto(page.url.split("#")[0] + "#oneshot/spec%3Apc-demo")
        listed = page.get_by_role("list", name="도구").get_by_role("listitem")
        expect(listed).to_have_count(5)
        assert listed.all_inner_texts() == [
            'npm — 액션: actions/setup-node@v4, region="east  wing", empty=""',
            "cargo — 명령: rustup default stable\n  cargo --version",
            "node — CI 이미지에 있음", "rustup — 명령: preinstalled", "git — CI 설치 방법 없음"], listed.all_inner_texts()
        with posting(page):
            page.get_by_role("button", name="이 빌드와 도구로 확정").click()
        shown = page.get_by_text("cargo tauri build", exact=False).first
        assert shown.inner_text() == CHOICE, shown.inner_text()   # the quoted path's two spaces and the second line
        assert posted == [("build", {"part": "build", "choice": CHOICE, "tools": tools})], posted
        page.get_by_text("프로젝트 전체 제외", exact=True).click()
        register = page.get_by_role("button", name="전체 제외 등록")
        expect(register).to_be_disabled()
        page.get_by_label("제외할 이름").fill("이전 서비스, old.example")
        with posting(page):
            register.click()
        assert posted[-1] == ("exclusions", {"run": "0123456789abcdef", "terms": ["이전 서비스", "old.example"]})
        expect(page.get_by_text("함께 차단된 환경 변수 · OLD_TOKEN")).to_be_visible()
        expect(page.get_by_text("R2에 이전 서비스가 남아 있습니다.", exact=False)).to_be_visible()
        expect(register).to_be_disabled()
        view["oneshot"]["talk"] = [{"role": "agent", "text": "하나 더 묻는다.", "choices": {
            "question": "창을 늘 맨 위에 둘까?", "options": [{"label": "예"}, {"label": "아니오"}]}}]
        page.reload()
        expect(page.get_by_text("질문에 먼저 답하면 확정할 수 있다")).to_be_visible()
        expect(page.get_by_role("button", name="이 빌드와 도구로 확정")).to_have_count(0)
    print("PASS: a PC app's build shows each tool's setup as stored, spaces and line breaks kept; its button sends "
          "exactly that offer, and while a question waits the button gives way to a note to answer first")


STEP = {"window": "브라우저 — Google Cloud 콘솔", "url": "https://console.cloud.google.com/auth/overview/personal",
        "do": "「새 프로젝트」를 누르고 「만들기」를 누른다", "see": "위쪽에 새 프로젝트 이름이 보인다"}
PLAN = {"serve": {"command": "uv run serve", "health": "http://127.0.0.1:8100/health"},
        "measure": {"command": "uv run measure {out}"}, "clips": True,
        "episodes": [{"id": "live", "what": "생방송 10분을 받아 더빙한다", "metrics": ["live_delay_s"], "minutes": 30}],
        "inputs": [{"id": "M1", "what": "Google 데스크톱 클라이언트 ID", "kind": "secret", "env": "GOOGLE_CLIENT_ID", "given": False,
                    "guide": [STEP, {**STEP, "do": "「클라이언트 만들기」를 누른다"}, {**STEP, "do": "대화상자를 본다", "copy": "클라이언트 ID"}]},
                   {"id": "M2", "what": "지금 하는 일본 버튜버 생방송 주소", "kind": "text", "env": "LIVE_URL", "given": True,
                    "guide": [STEP, STEP, {**STEP, "copy": "주소"}]}],
        "during": [{"window": "브라우저 — Google 로그인", "do": "계정을 고르고 「허용」을 누른다", "see": "‘인증 완료’ 가 보인다"}],
        "metrics": [{"id": "live_delay_s", "what": "방송보다 늦은 시간", "unit": "초", "requirements": ["R8"], "calls": ["X2"],
                     "pass": {"op": "<=", "value": 65}}]}


def measurement():
    """The real measurement: each input's steps window by window with what to copy, a secret's box masked, the start
    held until every input is given, the running steps with a stop, the result with its clip, and the owner's
    verdict sent with the HEAD; a refusal needs words. Then the owner's ruling between the builder and the review."""
    head = "a" * 40
    view = run("measure-demo", "measure", waits=True)
    # The owner's one measurement (plan 13): the server's own pass is in, so the next one is the owner's.
    view["measure"] = {"plan": copy.deepcopy(PLAN), "error": "", "runs": [], "head": head, "next": "owner", "tracks": [],
                       "pr": {"number": 1, "url": "https://github.com/o/r/pull/1"}}
    view["secrets_kept"] = ["OLD_KEY"]   # a secret an earlier design held, the plan does not list
    view["measure"]["plan"]["dev_ui"] = {"mode": "route"}
    view["measure"]["plan"]["pre_measure"] = [dict(id="M8", what="검색 평가", env=["OPENAI_API_KEY"])]
    evaluation = dict(id="M8", missing=["OPENAI_API_KEY"], run=None)
    view["measure"]["pre_measure"] = [evaluation]
    view["dev_lock"] = {"required": True, "configured": False}
    inspection = {"open": False, "url": None, "attached_to_measurement": False, "head": head}
    views = {"measure-demo": view}
    chapter = dict(id="first", title="입력 확인", state="root_cause", failed_metrics=["sample_ok"], owns=["first.py"],
                   artifacts=[dict(name="sample", kind="text", summary="일부 결과")])
    def flow(parent, *rows):
        return dict(parent=parent, episode="live", title="실측 흐름", ids=list(rows), nodes={k: k for k in rows},
                    diagram="graph TD\n" + "\n".join(f'  {k}["{titles[k]}\\n{k}.py"]' for k in rows)
                    + (f'\n  {rows[0]} -->|"처리 결과"| {rows[1]}' if len(rows) > 1 else ""))
    titles = {"first": "입력 확인", "output": "결과 내보내기", "read": "원본 읽기", "parse": "내용 분석"}
    nodes = [dict(id=k, title=titles[k], artifacts=[], owns=[k + ".py"], state=s,
                  parent="first" if k != "output" else None, failed_metrics=[], percent=45)
             for k, s in (("output", "cascaded"), ("read", "resolved"), ("parse", "running"))]
    checklist = dict(chapters=[chapter, *nodes], root_cause="first", resolved_count=1, total_count=4, derived=False,
                     pages=[flow(None, "first", "output"), flow("first", "read", "parse")],
                     head=head, run_n=1, focus_cases=[], feedback=[dict(ts=1, text="음성 누락", chapter_id="first")],
                     last_diagnosis=dict(ambiguous=False, root_cause="first", why="원본에 음성이 없습니다.",
                                         checked_upstream=[dict(node="first", evidence="sample.txt", verdict="fault")]))
    chapter_calls, chapter_reads = [], []
    fail_poll = threading.Event()
    posted: list = []
    # The next read of the run: what it read when asked, held until released (`taken` once it has it), marked late.
    slow: list[tuple[threading.Event, threading.Event]] = []
    fake = FastAPI()

    @fake.api_route("/api/{path:path}", methods=["GET", "POST", "PUT", "DELETE"])
    async def api(path: str, request: Request):
        if path == "oneshot-specs":
            return {"specs": [{k: v.get(k) for k in ("repo", "stage", "working", "stopped", "waits")} for v in views.values()]}
        if path.startswith("oneshot/spec/measure-demo/measure/1/clips/"):
            return Response(b"RIFF", media_type="audio/wav")
        if path.startswith("oneshot/spec/measure-demo/dev-ui"):
            if request.method == "POST":
                inspection["open"] = path.endswith("/open")
            return inspection
        if path == "oneshot/spec/measure-demo/chapters/1/first/artifact/sample":
            return Response("일부 결과 [hidden]", media_type="text/plain")
        if path.startswith("oneshot/spec/measure-demo/chapters"):
            chapter_calls.append(request.method)
            if request.method == "GET":
                chapter_reads.append(request.query_params.get("run_n"))
            if request.method == "GET" and fail_poll.is_set():
                fail_poll.clear()
                return JSONResponse({"detail": "일시적 조회 오류"}, status_code=503)
            if path.endswith("/focus"):
                case = await request.json()
                if case["title"] == "invalid":
                    return JSONResponse({"detail": [{"loc": ["body", "title"], "msg": "제목을 확인하세요."}]}, status_code=422)
                checklist["focus_cases"].append(dict(case, id="fc_01", status="active"))
            return checklist
        if path == "oneshot/spec/measure-demo" and request.method == "GET" and slow:
            (taken, release), read = slow.pop(), copy.deepcopy(views["measure-demo"])
            taken.set()
            await asyncio.to_thread(release.wait, 10)
            return read
        if path.startswith("oneshot/spec/measure-demo"):
            v = views["measure-demo"]
            if request.method in ("POST", "DELETE"):
                act = path.removeprefix("oneshot/spec/measure-demo/")
                posted.append((act, await request.json() if request.method == "POST" else None))
                if act == "measure/inputs/M1":
                    v["measure"]["plan"]["inputs"][0]["given"] = True
                if act == "measure/ai-eval":
                    v["oneshot"]["ai_eval"] = posted[-1][1]["policy"]
                if act == "pre-measure/start":
                    v["working"] = "pre_measure"
                    evaluation["run"] = dict(n=2, head=head, status="running", artifacts=[])
                if act == "pre-measure/stop":
                    v["working"] = None
                    evaluation["run"].update(status="stopped", summary="부분 결과", dataset_version="v29",
                                             metrics={"score": 0.8}, artifacts=[dict(id="data", path="data.json", bytes=21)])
                if act == "measure/start":
                    v["working"] = "measure"
                    v["measure"]["running"] = {"n": 1, "mode": "owner", "ts": time.time() - 75, "cut": time.time() + 900,
                                                 "ended": False, "episode": "live"}
                if act == "measure/stop":
                    v["working"] = None
                    v["measure"]["runs"] = [{"n": 1, "head": head, "ts": 0, "status": "owner", "mode": "owner", "clips": ["s1.wav"],
                                             "notes": "18분 동안 끊김 없이 받았다", "metrics": [
                                                 {**PLAN["metrics"][0], "value": 41, "ok": True}]}]
                if act == "measure/decide":
                    views["measure-demo"] = v = {**v, "stage": "conflict", "measure": None, "oneshot": {**v["oneshot"],
                        "reviews": [{"verdict": "refuse", "head": head, "findings": []}], "conflicts": [
                        {"key": "chunking", "area": "chunking", "why": "answered",
                         "arbiter_options": [
                             {"label": "중복 제거", "summary": "겹친 부분을 없앤다", "keep": "review", "note": "중복 제거"},
                             {"label": "지연 최소화", "summary": "기존 간격을 유지한다", "keep": "build", "note": "간격 유지"}],
                         "findings": [{"location": "ingest.py:40", "severity": "P1", "reason": "조각이 겹친다"}],
                         "answers": [{"round": 2, "location": "ingest.py:40", "evidence": "겹침은 R8 지연 때문이다",
                                      "test": "tests/test_ingest.py::test_overlap", "breaks": ["R8"]}]}]}}
            return v
        return {"local": True} if path == "mobile/status" else {
            "rows": [], "session_id": "", "busy": False, "running": None, "rules": [], "queued": None,
        } if path == "work/log" else fixture(path, request.method)

    with oneshot_window(fake) as page:
        page.get_by_role("button").filter(has_text="measure-demo").first.click()
        expect(page.get_by_role("list", name="원샷 단계 9/20").locator("[aria-current=step]")).to_contain_text("진짜 환경 실측")
        page.get_by_role("button", name="개발자 점검 창 열기").click()
        with page.expect_response("**/api/oneshot/spec/measure-demo/dev-ui/close"):
            page.get_by_role("button", name="개발자 점검 창 닫기").click()
        expect(page.get_by_label("출시용 개발자 PIN")).to_have_attribute("type", "password")
        panel = page.get_by_role("region", name="사전 측정 평가")
        start = panel.get_by_role("button", name="평가 시작")
        expect(start).to_be_disabled()
        expect(panel).to_contain_text("입력 필요")
        evaluation["missing"].clear()
        page.evaluate("window.dispatchEvent(new Event('spec-changed'))")
        with page.expect_response("**/api/oneshot/spec/measure-demo/pre-measure/start"):
            start.click()
        assert posted[-1] == ("pre-measure/start", {"id": "M8", "head": head})
        with page.expect_response("**/api/oneshot/spec/measure-demo/pre-measure/stop"):
            panel.get_by_role("button", name="평가 중단").click()
        assert posted[-1] == ("pre-measure/stop", {"n": 2, "head": head})
        expect(panel.get_by_role("link")).to_have_attribute("href", "/api/oneshot/spec/measure-demo/pre-measure/2/artifacts/data")
        for value in ("부분 결과", "v29", "0.8"):
            expect(panel).to_contain_text(value)
        cause = "X10 GENERATE 실패 (X10 gpt-6-luna failed (SocketTimeoutException))"
        files = ["golden-dataset", "retrieval-report", "generation-report"]
        legacy = " · ".join(["명령 종료 코드 1", cause, *(f"필수 파일을 확인할 수 없습니다 — {f}" for f in files)])
        evaluation["run"] = dict(n=3, head=head, status="failed", error=legacy, metrics={}, artifacts=[])
        page.evaluate("window.dispatchEvent(new Event('spec-changed'))")
        expect(panel.get_by_role("alert")).to_have_text(cause)
        expect(panel).not_to_contain_text("평가 지표")
        expect(panel.get_by_text("명령 종료 코드 1", exact=True)).to_be_visible()
        expect(panel.get_by_text("확인하지 못한 필수 파일")).to_contain_text(", ".join(files))
        for width in (400, 1600):
            page.set_viewport_size({"width": width, "height": 960})
            assert panel.evaluate("e => e.scrollWidth <= e.clientWidth")
        evaluation["run"].update(error="입력 오류", exit_code=2, unverified_artifacts=["eval-report"])
        page.evaluate("window.dispatchEvent(new Event('spec-changed'))")
        expect(panel.get_by_role("alert")).to_have_text("입력 오류")
        expect(panel.get_by_text("명령 종료 코드 2", exact=True)).to_be_visible()
        expect(panel.get_by_text("확인하지 못한 필수 파일")).to_contain_text("eval-report")
        del view["measure"]["plan"]["pre_measure"], view["measure"]["pre_measure"]
        secret = {"id": "M3", "env": "GEMINI_API_KEY", "what": "번역 키", "kind": "secret", "given": True, "guide": []}
        views["measure-demo"] = {**view, "stage": "build", "working": "build", "measure": None,
                                 "measure_secrets": {"head": head, "inputs": [secret]},
                                 "secrets_kept": ["GEMINI_API_KEY"]}
        page.evaluate("window.dispatchEvent(new Event('spec-changed'))")
        page.get_by_text("API 키 · 비밀 값 입력 및 교체").click()
        key = page.get_by_label("M3 번역 키 값")
        expect(key).to_have_attribute("type", "password")
        expect(page.get_by_role("button", name="GEMINI_API_KEY 지우기")).to_have_count(0)
        key.fill("synthetic-replacement")
        with posting(page):
            page.get_by_role("button", name="M3 번역 키 넣기").click()
        assert posted[-1] == ("measure/inputs/M3", {"head": head, "env": "GEMINI_API_KEY", "kind": "secret",
                                                   "value": "synthetic-replacement"})
        expect(key).to_have_value("")
        views["measure-demo"].update(working=None, stopped={"reason": "block", "detail": "HTTP 402"})
        page.evaluate("window.dispatchEvent(new Event('spec-changed'))")
        expect(page.get_by_text("HTTP 402")).to_be_visible()
        page.get_by_text("API 키 · 비밀 값 입력 및 교체").click()
        expect(key).to_be_editable()
        # A changed contract adds missing design keys ahead of the saved measurement inputs.
        views["measure-demo"].update(brief={"source": "s" * 64}, needs=[
            {"id": "N8", "env": "OPENAI_API_KEY", "what": "OpenAI", "kind": "secret", "calls": ["X4", "X10"],
             "given": False, "launch": True},
            {"id": "N9", "env": "GEMINI_API_KEY", "what": "Gemini", "kind": "secret", "calls": ["X10"], "given": True}])
        page.evaluate("window.dispatchEvent(new Event('spec-changed'))")
        fields = page.get_by_role("region", name="주인이 줄 것").locator("input[type=password]")
        expect(fields).to_have_count(2)
        expect(fields.first).to_have_attribute("aria-label", "N8 OpenAI 값")
        fields.first.fill("synthetic-openai")
        with posting(page):
            page.get_by_role("button", name="N8 OpenAI 넣기").click()
        assert posted[-1] == ("needs/N8", {"source": "s" * 64, "value": "synthetic-openai"})
        # The field clears when the page applies the save. Earlier refreshes can be discarded as stale.
        expect(fields.first).to_have_value("")
        del views["measure-demo"]["needs"], views["measure-demo"]["brief"]
        # A repair may offer the new commit's inputs before the measurement sheet is ready.
        views["measure-demo"].update(stage="measure", stopped=None, measure={**view["measure"], "plan": None},
                                     measure_secrets={"head": head, "inputs": [{**secret, "given": False}]})
        page.evaluate("window.dispatchEvent(new Event('spec-changed'))")
        expect(fields).to_have_count(1)
        expect(page.get_by_text("입력 필요", exact=True)).to_be_visible()
        expect(key).to_be_editable()
        repair = copy.deepcopy(view["measure"])
        repair["plan"]["episodes"].append({"id": "later", "what": "다음 부문", "metrics": [], "minutes": 5})
        repair.update(
            tracks=[{"index": 1, "id": "live", "what": "생방송 지연", "status": "failed", "metrics_total": 1,
                     "metrics_passed": 0, "owner_gate_summary": "전체 자동 실측 통과 후 확인"},
                    {"index": 2, "id": "later", "what": "다음 부문", "status": "queued",
                                           "metrics_total": 0, "metrics_passed": 0}],
            eval_spend={"measured_usd": 2, "eval_usd": 0.25, "subscription_calls": 3},
            smoke_status=[{"id": "receive", "owns": 2, "minutes": 5, "cached": True}],
            cut_measures=[{"n": 2, "ts": 2, "head": head, "reason": "직접 중단"}],
            owner_approval={"n": 1, "head": "b" * 40, "stale": True},
            runs=[{"n": n, "ts": n, "head": head, "status": "failed", "episode": "live",
                   "metrics": [{**PLAN["metrics"][0], "value": delay, "ok": False}],
                   "episodes": [{"id": "live", "ok": False, "ear": {"majors": 1, "major": [
                       {"start": 4, "end": 7, "kind": "timing", "original": "hello", "output": "안녕"}]}}]}
                  for n, delay in [(3, 80), (4, 72)]])
        repair["runs"][:0] = [{"n": n, "head": head, "status": "failed", "error": "이전 기동 실패"}
                              for n in (1, 2)]
        spend = {"measured_usd": 2.1, "legacy_usd": 20, "calls": 2}
        views["measure-demo"].update(working="build", measure=repair, oneshot={**view["oneshot"], "spend": spend})
        page.evaluate("window.dispatchEvent(new Event('spec-changed'))")
        board = page.get_by_role("region", name="평가 관제 보드")
        record = page.get_by_role("complementary", name="기록")
        expect(record).to_contain_text("에이전트 API (평가 턴 포함) $2.10")
        expect(record).to_contain_text("이전 비용 구분 불가")
        page.set_viewport_size({"width": 1920, "height": 1280})
        panel = board.get_by_role("region", name="파이프라인 챕터")
        first = panel.locator("g[data-node=first]")
        expect(first).to_have_attribute("data-state", "root_cause", timeout=15000)
        expect(first).to_contain_text("지표 1개 실패")
        hint = first.locator(".detail-hint")
        expect(hint).to_contain_text("세부")
        expect(hint).to_be_visible()
        assert first.evaluate("""node => {
            const card = node.querySelector('rect.label-container').getBoundingClientRect()
            const hint = node.querySelector('.detail-hint').getBoundingClientRect()
            return hint.top >= card.top && hint.right <= card.right &&
                hint.bottom < node.querySelector('g.label').getBoundingClientRect().top
        }""")
        expect(panel.locator("g[data-node=output] .detail-hint")).to_have_count(0)
        expect(panel.locator("path[data-from=first][data-to=output]")).to_have_css("stroke-width", "3.6px")
        assert chapter_reads[-1] == "4", chapter_reads
        expect(board.get_by_role("button", name="개발자 점검 창 열기", exact=True)).to_be_disabled()
        expect(panel).to_contain_text("음성 누락")
        panel.get_by_text("최근 진단", exact=False).click()
        expect(panel.get_by_text("원본에 음성이 없습니다.")).to_be_visible()
        for width in (400, 1100, 1440, 1920):
            page.set_viewport_size({"width": width, "height": 1280})
            expect(first if width == 1920 else panel).to_be_visible()
            assert board.evaluate("e => e.scrollWidth <= e.clientWidth"), width
        svg = panel.locator(".architecture-diagram svg").first
        previous_id = svg.get_attribute("id")
        page.evaluate("""() => {
          localStorage.setItem('theme', document.documentElement.classList.contains('light') ? 'dark' : 'light')
          window.dispatchEvent(new Event('theme-changed'))
        }""")
        expect(svg).not_to_have_attribute("id", previous_id)
        expect(first).to_be_visible()
        assert panel.locator(".architecture-diagram").bounding_box()["x"] < panel.get_by_role("complementary").bounding_box()["x"]
        panel.locator("g[data-node=output]").click()
        expect(panel.get_by_role("complementary")).to_contain_text("결과 내보내기")
        first.click()
        expect(panel.get_by_role("button", name="세부 보기")).to_be_visible()
        if folder := os.getenv("PIPELINE_SCREENSHOTS"):
            board.evaluate("e => e.scrollIntoView({block: 'center'})")
            board.screenshot(path=f"{folder}/pipeline.png")
        first.dblclick()
        expect(panel.locator("g[data-node=parse]")).to_contain_text("진행 중 45%")
        if folder:
            panel.screenshot(path=f"{folder}/detail.png")
        panel.get_by_role("button", name="전체 흐름").click()
        expect(first).to_be_visible()
        board.get_by_text("사전 테스트 · 평가 근거 · 주인 승인 기록").click()
        for phrase in ("캐시 재사용", "유료·외부", "구현 실측 API $2.00", "평가 실비용 $0.25", "이후 코드 변경됨", "m3 대비 -8초", "4–7초"):
            expect(board).to_contain_text(phrase)
        expect(board.get_by_text("원본 “hello”").first).to_be_visible()
        page.set_viewport_size({"width": 390, "height": 844})
        expect(panel.locator("button[data-node=first]")).to_contain_text("원인 지점")
        panel.locator("button[data-node=output]").click()
        expect(panel.get_by_role("complementary")).to_contain_text("결과 내보내기")
        assert board.evaluate("e => e.scrollWidth <= e.clientWidth")
        page.set_viewport_size({"width": 1600, "height": 960})
        board.get_by_text("중단된 실측", exact=False).click()
        expect(board.get_by_text("직접 중단", exact=False)).to_be_visible()
        board.get_by_role("button", name="2. later").click()
        expect(board.get_by_text("다음 부문")).to_be_visible()
        expect(board.get_by_text("이전 기동 실패")).to_have_count(0)
        expect(board.get_by_text("지난 회차와 비교", exact=False)).to_have_count(0)
        views["measure-demo"].update(working="research")
        page.evaluate("window.dispatchEvent(new Event('spec-changed'))")
        expect(page.get_by_text("서버가 딥서칭으로", exact=False)).to_be_visible()
        board.get_by_role("button", name="1. live").click()
        expect(first).to_be_visible()
        expect(board.get_by_text("출력 “안녕”").first).to_be_visible()
        last = repair["runs"][-1]
        ear = last["episodes"][0]["ear"]
        ear["scores"] = {}
        eye = {"majors": 1, "major": [{"start": 1, "end": 2, "watched": "자막", "seen": "잘림", "expected": "전체"}]}
        last["episodes"][0]["eye"] = eye
        views["measure-demo"].update(working="build", measure={**repair, "plan": None, "tracks": [],
                                                               "runs": [{**last, "ear": ear, "eye": eye}]})
        page.evaluate("window.dispatchEvent(new Event('spec-changed'))")
        expect(board.get_by_role("group", name="평가 부문")).to_have_count(0)
        expect(board.get_by_text("관찰한 내용 · 잘림")).to_have_count(1)
        expect(board.get_by_text("원본 “hello”")).to_have_count(1)
        expect(board.locator("p:empty")).to_have_count(0)
        # A stopped repair can already show a new plan while the failure belongs to the preceding build.
        for stage in ("build", "review"):
            stopped = {**repair, "head": "c" * 40, "runs": [{**last, "n": 22}], "tracks": []}
            views["measure-demo"] = {**view, "stage": stage, "working": None, "measure": stopped,
                                     "stopped": {"reason": "gate", "detail": "멈춤"}}
            page.evaluate("window.dispatchEvent(new Event('spec-changed'))")
            expect(panel).to_contain_text("이전 빌드")
            expect(first).to_have_attribute("data-state", "root_cause")
            expect(first).to_be_visible()
            assert chapter_reads[-1] == "22"
            expect(board.get_by_role("button", name="개발자 점검 창 열기")).to_have_count(0)
            views["measure-demo"]["measure"] = {**stopped, "runs": [], "plan": None}
            page.evaluate("window.dispatchEvent(new Event('spec-changed'))")
            expect(panel).to_have_count(0)
        # A committed plan can precede the first successful build. There is no built HEAD to query yet.
        reads = len(chapter_reads)
        for stage in ("tests", "build"):
            initial = {**view["measure"], "plan": PLAN, "runs": [], "running": None,
                       "smoke_status": [{"id": f"pre-{stage}", "owns": 1, "minutes": 5}]}
            views["measure-demo"] = {**view, "stage": stage, "working": stage, "measure": initial}
            page.evaluate("window.dispatchEvent(new Event('spec-changed'))")
            expect(board.get_by_text(f"pre-{stage}", exact=True)).to_be_visible()
            expect(panel).to_have_count(0)
            assert len(chapter_reads) == reads
        for stage, status, label, reason in [
            ("measure", "ready", "실측 대기", None), ("measure", "stopped", "멈춤", "measure"),
            ("measure", "stale", "재실측 필요", "measure"), ("build", "stopped", "멈춤", "gate"),
        ]:
            repair["tracks"][0]["status"] = status
            views["measure-demo"] = {**view, "stage": stage, "stopped": reason and {"reason": reason, "detail": label},
                                     "measure": {**repair, "runs": [], "next": "auto"}}
            page.evaluate("window.dispatchEvent(new Event('spec-changed'))")
            expect(board.get_by_role("button", name="1. live")).to_contain_text(label)
            expect(board.get_by_text("진행 중")).to_have_count(0)
        views["measure-demo"] = run("measure-demo", "done", summary={"spend": spend, "gates": [], "looks": 0, "critiques": 0})
        page.evaluate("window.dispatchEvent(new Event('spec-changed'))")
        summary = page.get_by_role("region", name="실행 요약")
        expect(summary).to_contain_text("에이전트 API (평가 턴 포함, 이전 비용 제외)")
        expect(summary).to_contain_text("$2.10")
        views["measure-demo"] = view
        page.evaluate("window.dispatchEvent(new Event('spec-changed'))")
        expect(page.get_by_role("link", name="PR #1")).to_have_attribute("href", "https://github.com/o/r/pull/1")
        policy = page.get_by_role("combobox", name="눈·귀 AI 평가")
        expect(policy).to_have_value("auto")
        for choice in ("off", "on", "auto"):
            with posting(page):
                policy.select_option(choice)
            assert posted[-1] == ("measure/ai-eval", {"head": head, "policy": choice})
            expect(policy).to_have_value(choice)
        inputs = page.get_by_role("region", name="넣을 값")
        expect(inputs).to_contain_text("창: 브라우저 — Google Cloud 콘솔")
        expect(inputs).to_contain_text("그러면: 위쪽에 새 프로젝트 이름이 보인다")
        expect(inputs).to_contain_text("이 화면의 「클라이언트 ID」를 복사해 아래 칸에 붙여 넣는다.")
        with posting(page):   # a kept secret is removable on the measurement's screen too
            page.get_by_role("button", name="OLD_KEY 지우기").click()
        assert posted[-1] == ("secrets/OLD_KEY", None), posted
        start = page.get_by_role("button", name="실측 시작")
        expect(start).to_be_disabled()
        box = page.get_by_label("M1 Google 데스크톱 클라이언트 ID 값")
        expect(box).to_have_attribute("type", "password")
        box.fill("123.apps.googleusercontent.com")
        with posting(page):
            page.get_by_role("button", name="M1 Google 데스크톱 클라이언트 ID 넣기").click()
        assert posted[-1] == ("measure/inputs/M1", {"value": "123.apps.googleusercontent.com", "head": head,
                                                    "env": "GOOGLE_CLIENT_ID", "kind": "secret"}), posted
        expect(box).to_have_value("")
        for ts in (1, 2):
            views["measure-demo"]["measure"]["stage_test"] = dict(head=head, ts=ts, chapter_id="first", stage_passed=True)
            with page.expect_response(lambda response: response.url.endswith("/chapters")):
                page.evaluate("window.dispatchEvent(new Event('spec-changed'))")
            expect(board).to_contain_text("최근 단독 테스트")
        views["measure-demo"]["measure"].pop("stage_test")
        # The server starts a measurement of its own while this screen polls nothing (it last read an idle run):
        # the feed alone takes the start button away, and gives it back when that run ends. While the idle
        # read is held, notifications queue one follow-up so the idle reply cannot arrive after a newer one.
        taken, release = threading.Event(), threading.Event()
        polls = []

        def track_read(request):
            if request.url.endswith("/api/oneshot/spec/measure-demo"):
                polls.append(release.is_set())

        page.on("request", track_read)
        slow.append((taken, release))
        page.evaluate("window.dispatchEvent(new Event('spec-changed'))")
        assert taken.wait(10)   # that read has the idle run in hand
        views["measure-demo"]["working"] = "measure"
        views["measure-demo"]["measure"]["running"] = {"n": 1, "mode": "auto", "ts": time.time() - 20,
                                                       "cut": time.time() + 900, "ended": False}
        page.evaluate("""() => {
            window.dispatchEvent(new Event('spec-changed'))
            window.dispatchEvent(new Event('spec-changed'))
            return new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))
        }""")
        release.set()
        expect(page.get_by_role("region", name="실측 중")).to_be_visible()
        expect(board.get_by_role("button", name="실측 멈추고 개발자 점검 창 열기")).to_be_enabled()
        expect(start).to_have_count(0)
        page.remove_listener("request", track_read)
        assert polls == [False, True], polls
        # Automatic PC measurements open on the owner's screen and follow the owner's sound setting.
        views["measure-demo"]["measure"]["plan"]["app"] = {"run": {"program": "app.exe"}}
        page.evaluate("window.dispatchEvent(new Event('spec-changed'))")
        running = page.get_by_role("region", name="실측 중")
        expect(running).to_contain_text("내 화면에 실제 PC 프로그램을 띄워 자동 실측 중이다")
        expect(running).to_contain_text("실측 프로그램 소리 끄기")
        expect(page.get_by_role("button", name="보기", exact=True)).to_have_count(0)
        views["measure-demo"]["working"] = None
        views["measure-demo"]["measure"].pop("running")
        page.evaluate("window.dispatchEvent(new Event('spec-changed'))")
        expect(start).to_be_enabled()
        with posting(page):
            start.click()
        assert posted[-1] == ("measure/start", {"head": head, "n": 0}), posted   # no result shown yet
        expect(running).to_contain_text("화면에 뜬 프로그램을 보고 소리를 듣는다")
        expect(running).to_contain_text("「허용」")
        expect(page.get_by_text("실시간 체크포인트", exact=False)).to_be_visible()
        expect(running).to_contain_text("1회차 주인 실측 중")   # which one, since when, and what follows
        expect(running).to_contain_text(re.compile(r"에 시작 · 1분 1\d초 지났다 · 에피소드 live — 생방송 10분을 받아 더빙한다"))
        expect(running).not_to_contain_text("프로그램을 띄우는 중")   # its script started
        expect(running).to_contain_text("끝날 때까지 기다린다. 출력이 ")   # no clock, only silence, cuts an episode
        expect(running).to_contain_text("결과와 클립이 이 화면에 뜨고")
        fail_poll.set()
        expect(panel).to_contain_text("일시적 조회 오류", timeout=10000)
        expect(panel).not_to_contain_text("일시적 조회 오류", timeout=10000)
        expect(page.get_by_role("button", name="OLD_KEY 지우기")).to_be_visible()   # while it runs as well
        page.get_by_text("API 키 · 비밀 값 입력 및 교체").click()
        expect(box).to_be_editable()
        with posting(page):
            running.get_by_role("button", name="멈춤").click()
        result = page.get_by_role("region", name="실측 결과")
        expect(result).to_contain_text("18분 동안 끊김 없이 받았다")
        panel = page.get_by_role("region", name="파이프라인 챕터")
        expect(panel).to_contain_text("현재 원인 지점 · 입력 확인")
        expect(panel.locator("pre")).to_have_text("일부 결과 [hidden]")
        panel.get_by_role("button", name="집중 테스트 따기").click()
        chapter_calls.clear()
        save = panel.get_by_role("button", name="집중 테스트 저장")
        panel.get_by_label("제목").fill("   ")
        panel.get_by_label("증상 설명").fill("결과가 비었습니다")
        save.click()
        expect(panel.get_by_role("alert")).to_contain_text("제목과 증상 설명")
        assert chapter_calls == []
        panel.get_by_label("제목").fill("invalid")
        save.click()
        expect(panel.get_by_role("alert")).to_contain_text("title — 제목을 확인하세요.")
        panel.get_by_label("제목").fill("빈 입력")
        save.click()
        expect(panel.get_by_role("article")).to_contain_text("결과가 비었습니다")
        expect(panel.get_by_role("alert")).to_have_count(0)
        page.evaluate("new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")
        assert chapter_calls == ["POST", "POST"], chapter_calls
        expect(result.locator("audio")).to_have_count(1)
        expect(page.get_by_role("button", name="거절 — 빌드가 고친다")).to_be_disabled()
        result.get_by_role("textbox").fill("목소리가 자연스럽다")
        with posting(page):
            page.get_by_role("button", name="승인 — 리뷰로").click()
        assert posted[-1] == ("measure/decide", {"head": head, "n": 1, "approve": True, "note": "목소리가 자연스럽다"}), posted
        send = page.get_by_role("button", name="결정 보내기")
        page.get_by_text("기술 근거 보기", exact=False).click()
        expect(page.get_by_text("겹침은 R8 지연 때문이다")).to_be_visible()
        expect(send).to_be_disabled()
        page.get_by_role("radio", name=re.compile("직접 방향 지시")).check()
        expect(send).to_be_disabled()   # the owner's own ruling needs words
        page.get_by_label("chunking 메모").fill("겹침을 반으로 줄인다")
        with posting(page):
            send.click()
        assert posted[-1] == ("conflict", {"head": head, "rulings": {"chunking": {"keep": "owner", "note": "겹침을 반으로 줄인다"}}}), posted
    print("PASS: the measurement shows each input's steps window by window and what to copy, masks a secret, holds the "
          "start until every input is given, keeps the owner's steps in view while it runs, plays the clip, and sends "
          "the verdict with its HEAD; the owner's ruling shows both sides and needs words for their own")


def board_and_ui_reuse():
    """A tall research history in `<Tell>` never crushes the Feature Board (`Split`), and submitting the board
    opens the reused `[화면 개선]` studio without a before column."""

    view = run("ui-demo", "board", waits=True)
    view["board"]["interactive"] = True
    view["oneshot"]["research"] = {
        "direction": "백엔드 수정 딥서칭", "ts": 1, "state": "applied", "converged": True,
        "rounds": [{"n": i, "word": ("긴 딥서칭 결과 " * 80) + f"라운드 {i}", "verdict": {"converged": i == 4, "items": []}}
                   for i in range(1, 5)],
    }
    ui_run = {
        "id": "u1234567890abcde", "repo": "ui-demo", "base": "a" * 40, "state": "done", "phase": "done",
        "oneshot": {"repo": "ui-demo"}, "role": {"model": "deepseek-flash", "effort": ""},
        "screens": [{"name": "메인", "path": "/", "primary": True, "shots": {}, "findings": [], "kept": {},
                     "composition": {"wrong": True, "label": "첫 화면", "why": "백지",
                                     "actions": [{"id": 1, "do": "지출 적기", "keys": ["feature:record"]}]}}],
        "candidates": {
            "screens": ["메인"], "depth": "fresh", "identity": "`메인`: 첫 화면", "marks": {"1": "keep"}, "focus": None,
            "items": [
                {"id": 1, "preset": "concept", "state": "done", "repairs": 0, "brief": "시안 A",
                 "label": "간결한 입력 바", "summary": "첫 화면에 입력을 바로 둔다",
                 "concept": {"name": "간결한 입력", "label": "간결한 입력 바", "line": "입력 중심", "pc": "2단", "phone": "1단",
                             "analogy_domain": "ledger", "references": []},
                 "mockups": {"메인": "/m1.html"}, "shots": {"1920": "/s1.png", "375": "/s1p.png"},
                 "views": {"메인": {"mockup": "/m1.html", "shots": {"1920": "/s1.png", "375": "/s1p.png"}, "findings": [],
                                    "fates": {"dropped": [], "folded": [], "lines": 0}}},
                 "rounds": [{"n": 0, "summary": "초안", "label": "초안", "answers": [], "request": None,
                             "shots": {"1920": "/s1.png", "375": "/s1p.png"}, "findings": [], "files": [], "structural": []}]},
                {"id": 2, "preset": "concept", "state": "done", "repairs": 0, "brief": "시안 B",
                 "label": "타임라인 중심", "summary": "시간순 흐름으로 보여준다",
                 "concept": {"name": "타임라인", "label": "타임라인 중심", "line": "흐름 중심", "pc": "레일", "phone": "피드",
                             "analogy_domain": "logbook", "references": []},
                 "mockups": {"메인": "/m2.html"}, "shots": {"1920": "/s2.png", "375": "/s2p.png"},
                 "views": {"메인": {"mockup": "/m2.html", "shots": {"1920": "/s2.png", "375": "/s2p.png"}, "findings": [],
                                    "fates": {"dropped": [], "folded": [], "lines": 0}}},
                 "rounds": [{"n": 0, "summary": "초안", "label": "초안", "answers": [], "request": None,
                             "shots": {"1920": "/s2.png", "375": "/s2p.png"}, "findings": [], "files": [], "structural": []}]},
            ],
        },
    }
    state = {"view": view, "adopted": []}
    fake = FastAPI()

    @fake.api_route("/api/{path:path}", methods=["GET", "POST", "PUT", "DELETE"])
    async def api(path: str, request: Request):
        if path == "mobile/status":
            return {"local": True}
        if path == "image":
            return Response(PNG, media_type="image/png")
        if path.startswith("ui/runs/") and path.endswith("/mockup"):
            return Response("<!doctype html><html><body><button data-feature='record'>지출 적기</button></body></html>",
                            media_type="text/html")
        if path.startswith("ui/runs/") and path.endswith("/candidates/focus"):
            ui_run["candidates"]["focus"] = (await request.json()).get("id")
            state["view"] = {**state["view"], "ui_run": ui_run}
            return ui_run
        if path == "oneshot-specs":
            v = state["view"]
            return {"specs": [{k: v[k] for k in ("repo", "stage", "working", "stopped", "waits")}]}
        if path == "oneshot":
            return {"runs": [], "unavailable": {}}
        if path == "oneshot/spec/ui-demo":
            return state["view"]
        if path == "oneshot/spec/ui-demo/board" and request.method == "POST":
            assert (await request.json())["direct"] is True
            state["view"] = {**view, "stage": "r2", "ui_run": ui_run}
            return state["view"]
        if path == "oneshot/spec/ui-demo/ui/adopt" and request.method == "POST":
            state["adopted"].append((await request.json())["cid"])
            state["view"] = {**state["view"], "stage": "build-front", "working": "build-front", "ui_run": None}
            return state["view"]
        return fixture(path, request.method)

    fake.mount("/", StaticFiles(directory=ROOT / "web/dist", html=True))
    errors = []
    with served(fake) as port, sync_playwright() as p:
        browser = p.chromium.launch()
        page = page_of(browser, errors, viewport={"width": 1440, "height": 900})
        page.goto(f"http://127.0.0.1:{port}/#oneshot/spec%3Aui-demo")
        board = page.get_by_role("region", name="기능 보드")
        expect(board).to_be_visible()
        rect = board.bounding_box()
        assert rect and rect["height"] >= 500, f"Feature board collapsed under tall Tell block: {rect}"
        manual = page.get_by_role("checkbox", name="설계 방향 직접 고르기")
        manual.check()
        expect(page.get_by_role("button", name="보드 제출", exact=True)).to_be_visible()
        manual.uncheck()
        with posting(page):
            page.get_by_role("button", name="보드 제출하고 시안 만들기").click()
        studio = page.get_by_role("region", name="인터랙티브 시안")
        expect(studio.locator('iframe[title="후보 A · 메인"]')).to_be_visible()
        expect(studio.get_by_role("tab", name="원본 캡처")).to_have_count(0)
        studio.get_by_role("tab", name=re.compile("^B")).click()
        expect(studio.locator('iframe[title="후보 B · 메인"]')).to_be_visible()
        studio.get_by_role("tab", name=re.compile("^A")).click()
        studio.get_by_role("button", name="다음 · 제작").click()
        adopt = page.get_by_role("button", name="이 디자인으로 프런트엔드 만들기 →")
        expect(adopt).to_be_visible()
        expect(page.locator("iframe")).to_have_count(1)
        with posting(page):
            adopt.click()
        assert state["adopted"] == [1], state["adopted"]
        assert not errors, errors
        browser.close()
    print("PASS: a tall Tell/research block never crushes the Feature Board, and submitting the board opens the reused "
          "[화면 개선] studio without a before column")


def redesign():
    """Only a confirmed redesign returns to the existing board. A worker starting closes a stale dialog."""
    fake = FastAPI()
    posted = []

    def stage(name, **fields):
        result = run("demo", name, waits=True, **fields)
        result["oneshot"]["features"] = FEATURES
        return result

    view = stage("phone")

    @fake.api_route("/api/{path:path}", methods=["GET", "POST"])
    async def api(path: str, request: Request):
        nonlocal view
        if path == "mobile/status":
            return {"local": True}
        if path == "oneshot-specs":
            return {"specs": [{k: view[k] for k in ("repo", "stage", "working", "stopped", "waits")}]}
        if path == "oneshot/spec/demo":
            return view
        if path == "oneshot/spec/demo/ui/redesign" and request.method == "POST":
            posted.append(await request.json())
            view = stage("board")
            view["board"]["frequency"]["export"] = "rarely"
            return view
        return fixture(path, request.method)

    with oneshot_window(fake) as page:
        def show(next_view):
            nonlocal view
            view = next_view
            page.evaluate("window.dispatchEvent(new Event('spec-changed'))")

        button = page.get_by_role("button", name="화면 설계부터 다시 하기")
        modal = page.get_by_role("dialog", name="기능 보드로 돌아갈까요?")
        expect(page.get_by_role("complementary", name="연결된 휴대폰").get_by_role(
            "button", name="화면 설계부터 다시 하기")).to_be_visible()
        button.click()
        expect(modal).to_contain_text("백엔드와 핵심 기능")
        modal.get_by_role("button", name="취소").click()
        expect(modal).to_have_count(0)
        show(stage("pc", pc_plan={"checks": [], "starts": [], "captures": []}))
        expect(page.get_by_role("complementary", name="승인")).to_be_visible()
        expect(button).to_be_visible()
        sheet = stage("r3", r3_sheet="# 완성된 화면", r3_items=["S1"])
        sheet["oneshot"]["r3"] = {"round": 1, "decisions": {}, "marks": {}}
        show(sheet)
        expect(page.get_by_role("region", name="R3 시트")).to_be_visible()
        expect(button).to_be_visible()
        show({**sheet, "oneshot": {**sheet["oneshot"], "features": []}})
        expect(button).to_have_count(0)
        show(stage("build-front", stopped={"reason": "gate", "detail": "빌드 실패"}))
        button.click()
        expect(modal).to_be_visible()
        show(stage("build-front", working="build-front"))
        expect(modal).to_have_count(0)
        expect(button).to_have_count(0)
        assert not posted
        show(stage("critique", stopped={"reason": "critique", "detail": "화면 검토 중단"}))
        button.click()
        with posting(page):
            modal.get_by_role("button", name="기능 보드로 돌아가기").click()
        board = page.get_by_role("region", name="기능 보드")
        expect(board.get_by_role("button", name="내보내기 — 드물게 쓴다")).to_be_visible()
        expect(page.get_by_role("img", name="보드로 정해지는 첫 화면")).to_contain_text("오늘 쓴 돈")
        expect(button).to_have_count(0)
        assert posted == [{}]


def slice_workflow():
    """The brief, screen lane and rescue preview use the same fields as the isolated HTTP fixtures."""
    plan = [{"id": f"S{n}", "title": title, "walking_skeleton": n == 1, "modules": [f"P{n}"],
             "requirements": [f"R{n}"], "depends_on": [f"S{i}" for i in range(1, n)],
             "verify": {"smoke": ["save"] if n == 1 else [], "measure": ["R2"] if n == 2 else []}}
            for n, title in enumerate(("지출 등록", "월별 조회", "내보내기"), 1)]
    review = run("budget", "r1", items=["S1", "S2", "S3"])
    review["oneshot"].update(run="first", design={"slices": plan})
    review["brief"] = {"source": "a" * 64, "lines": {"skeleton": ["S1"], "slice_merge": []},
                       "confirm": [{"key": "skeleton", "text": "첫 조각에서 지출을 등록합니다."},
                                   {"key": "slice_merge", "text": "백엔드 조각의 머지 방식을 정합니다."}]}
    legacy = run("legacy", "build", stopped={"reason": "gate", "detail": "계약 검사 실패"})
    views = {"budget": review, "legacy": legacy}
    preview = {"digest": "old", "checkpoint": "b" * 40, "reason": "built_head", "blockers": [],
               "active_turn": {"running": False, "working": None, "turn": "", "can_stop": False, "pause_pending": False},
               "checkpoints": ["b" * 40, "a" * 40], "modules": ["P1", "P2", "P3"],
               "available_files": ["api.yaml", "test_core.rs", "other.rs"], "placements": {"test_core.rs": "S1"},
               "warnings": {"dirty": [], "blob_diffs": [], "unmapped_cases": [], "unassigned_tests": []},
               "defaults": {"slice_merge": True, "close_pr1": True}, "needs_repin": False,
               "core": plan[0], "follow_ups": [{**plan[1], "tests": ["T2"], "contract": ["test_month.rs"]}, plan[2]],
               "files": ["api.yaml", "test_core.rs"]}
    posted = []
    hold = threading.Event()
    hold.set()
    saving = threading.Event()
    finish = threading.Event()
    fake = FastAPI()

    def started(repo):
        rows = [{**s, "status": "queued"} for s in plan]
        rows[0].update(status="active", stage="build")
        view = run(repo, "build", active_slice="S1")
        view["oneshot"].update(slices=rows, active_slice="S1", run="first")
        views[repo] = view
        return view

    @fake.api_route("/api/{path:path}", methods=["GET", "POST"])
    async def api(path: str, request: Request):
        if path == "mobile/status":
            return {"local": True}
        if path == "oneshot-specs":
            fields = ("repo", "stage", "working", "stopped", "waits", "active_slice", "slice_stopped")
            return {"specs": [{k: v[k] for k in fields if k in v} for v in views.values()]}
        if path.startswith("oneshot/spec/"):
            repo, _, action = path.removeprefix("oneshot/spec/").partition("/")
            assert request.headers["x-project"] == repo
            if request.method == "GET":
                if action == "rescue":
                    data = copy.deepcopy(preview)
                    if "adopt_drift" not in request.query_params:
                        await asyncio.to_thread(hold.wait, 10)
                    return data
                return views[repo]
            body = await request.json()
            posted.append((repo, action, body))
            if action == "r1":
                view = started(repo)
                view["oneshot"].update(auto_merge={"run": "first", "r1_round": 1})
                return view
            if action == "resume":
                views[repo]["slice_stopped"] = False
                views[repo]["oneshot"]["slices"][1].update(status="active", stopped=None)
                return run(repo, "build")
            if action == "rescue":
                accepted = body["digest"] == "new"
                if accepted:
                    started(repo)
                else:
                    legacy["oneshot"]["built_head"] = "c" * 40
                saving.set()
                assert await asyncio.to_thread(finish.wait, 15)
                if accepted:
                    view = views[repo]
                    view["oneshot"]["slices"][0]["pr"] = pr(204)
                    view["oneshot"]["rescue"] = {"pr1_close_error": "기존 PR을 닫지 못했습니다."}
                    return view
            return JSONResponse({"detail": "체크포인트가 바뀌었습니다. 다시 확인하세요."}, status_code=409)
        return fixture(path, request.method)

    def pr(n):
        return {"number": n, "url": f"https://github.com/o/budget/pull/{n}"}

    with oneshot_window(fake) as page:
        rail = page.get_by_role("navigation", name="원샷 실행")
        budget = rail.get_by_role("button").filter(has_text="budget")
        old = rail.get_by_role("button").filter(has_text="legacy")

        def refresh():
            page.evaluate("window.dispatchEvent(new Event('spec-changed'))")

        sheet = page.get_by_role("region", name="R1 요약")
        dag = sheet.get_by_role("list", name="조각 계획")
        expect(dag.get_by_text("모듈 P1 · 요구 R1")).to_be_visible()
        expect(dag.get_by_text("선행 조각 S1, S2")).to_be_visible()
        dag.locator("summary").nth(1).click()
        expect(dag.get_by_text("실측 R2")).to_be_visible()
        automatic = sheet.get_by_role("radio", name="자동 머지 허용")
        automatic.check()
        old.click()
        rescue = page.get_by_role("region", name="체크포인트로 조각 분리")
        inspect = rescue.get_by_role("button", name=re.compile("미리보기"))
        confirm = rescue.get_by_role("button", name="확인하고 조각 나누기")
        inspect.click()
        expect(confirm).to_be_visible()
        budget.click()
        expect(automatic).not_to_be_checked()
        sheet.locator("[data-line=skeleton]").get_by_role("button", name="승인").click()
        submit = sheet.get_by_role("button", name="요약대로 제출")
        expect(submit).to_be_disabled()
        automatic.check()
        with posting(page):
            submit.click()
        repo, action, body = posted[-1]
        assert (repo, action, body["slice_merge"], body["rest"]) == ("budget", "r1", True, True)
        assert body["lines"] == {"skeleton": {"approve": True}, "slice_merge": {"approve": True}}
        progress = page.get_by_role("region", name="백엔드 조각")
        rows = progress.get_by_role("listitem")
        expect(rows).to_have_text([re.compile(r"S1.*진행 중"), re.compile(r"S2.*대기"), re.compile(r"S3.*대기")])
        expect(progress).to_contain_text("백엔드 전체 머지 후 화면 작업 시작")
        expect(progress).to_contain_text("자동 머지")
        view = views["budget"]
        o = view["oneshot"]
        first, second, third = o["slices"]
        first.update(status="merged", pr=pr(201))
        second.update(status="active")
        o.update(stage="tests", active_slice="S2")
        view.update(stage="tests", active_slice="S2", working="tests")
        refresh()
        expect(rows.nth(1)).to_contain_text("진행 중")
        expect(progress).to_contain_text("백엔드 전체 머지 후 화면 작업 시작")
        expect(progress).not_to_contain_text("화면 작업 열림")
        # Older runs can still have an open screen while a backend slice runs.
        o.update(stage="split", active_slice="", screen={"branch": "oneshot-initial"})
        view.update(stage="split", active_slice="S2", working="split")
        refresh()
        expect(budget).to_contain_text("S2 · 기능 나누기")
        expect(progress).to_contain_text("화면 작업 열림")
        expect(rows.nth(0).get_by_role("link", name="PR #201")).to_have_attribute("href", pr(201)["url"])
        expect(rows.nth(1)).to_contain_text("진행 중")
        second.update(status="paused", paused="F1")
        o.update(fixes=[{"id": "F1", "slice": "S1", "title": "S1 수정 · 지출 등록", "resume_slice": "S2",
                         "status": "review", "pr": pr(202)}])
        view.update(active_slice="F1")
        refresh()
        expect(rows.nth(1)).to_contain_text("수정 대기")
        expect(rows.nth(1).get_by_role("link", name="PR #202")).to_have_attribute("href", pr(202)["url"])
        for width in (1600, 400):
            page.set_viewport_size({"width": width, "height": 960})
            assert progress.evaluate("el => el.scrollWidth <= el.clientWidth")
            assert len(set(rows.evaluate_all("els => els.map(el => el.getBoundingClientRect().left)"))) == 1
        page.set_viewport_size({"width": 1600, "height": 960})
        o["fixes"][0].update(status="merged")
        second.update(status="stopped", paused=None, stopped={"reason": "gate", "detail": "월별 검사 실패"})
        view.update(active_slice="S2", slice_stopped=True)
        refresh()
        expect(budget).to_contain_text("S2 멈춤 · 기능 나누기")
        expect(progress.get_by_text("월별 검사 실패")).to_be_visible()
        expect(progress.get_by_role("link", name="PR #202")).to_have_count(0)
        progress.get_by_role("button", name="S2 재개").click()
        expect(rows.nth(1)).to_contain_text("진행 중")
        expect(page.get_by_role("region", name="기능 나누기 진행")).to_be_visible()
        second.update(status="merged", pr=pr(203))
        third.update(status="active")
        view.update(active_slice="S3")
        refresh()
        expect(rows.nth(1).get_by_role("link", name="PR #203")).to_have_attribute("href", pr(203)["url"])
        expect(rows.nth(2)).to_contain_text("진행 중")

        old.click()
        expect(confirm).to_have_count(0)
        hold.clear()
        with page.expect_request("**/legacy/rescue"):
            inspect.click()
        legacy["oneshot"]["built_head"] = "b" * 40
        refresh()
        expect(inspect).to_be_visible()
        with page.expect_response("**/legacy/rescue"):
            hold.set()
        preview["blockers"] = ["계약 변경"]
        inspect.click()
        expect(rescue.get_by_role("alert")).to_have_text("계약 변경")
        expect(confirm).to_have_count(0)
        # The older option read finishes last. It must not restore a blocked proposal.
        hold.clear()
        with page.expect_request("**/legacy/rescue?checkpoint=*"):
            rescue.get_by_role("combobox", name="체크포인트").select_option("a" * 40)
        preview["blockers"] = []
        with page.expect_request("**/legacy/rescue?*adopt_drift=true"):
            rescue.get_by_label("체크포인트의 계약을 채택", exact=False).check()
        expect(confirm).to_be_enabled()
        with page.expect_response("**/legacy/rescue?checkpoint=*"):
            hold.set()
        expect(confirm).to_be_enabled()
        rescue.get_by_role("button", name="취소").click()
        inspect.click()
        rescue.get_by_text("S1에 가져올 파일", exact=False).click()
        expect(rescue.get_by_role("checkbox", name="test_core.rs")).to_be_checked()
        rescue.locator("summary").nth(1).click()
        expect(rescue.get_by_text("계약 파일 test_month.rs")).to_be_visible()
        assert not any(repo == "legacy" for repo, _, _ in posted)
        # A refresh that sees a changed target cannot unlock a pending write or replace its answer.
        for digest, event in (("old", "spec-changed"), ("new", "focus")):
            saving.clear()
            finish.clear()
            with posting(page):
                confirm.click()
                try:
                    assert saving.wait(5)
                    with page.expect_event("requestfinished", predicate=lambda req: req.url.endswith("/spec/legacy")):
                        page.evaluate("name => window.dispatchEvent(new Event(name))", event)
                    page.evaluate("() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
                    assert inspect.count() == 1 and inspect.is_disabled()
                finally:
                    finish.set()
            assert posted[-1] == ("legacy", "rescue", {"digest": digest, "turn": "", "mode": "now",
                                                       "slice_merge": True, "close_pr1": True})
            if digest == "old":
                fault = page.get_by_text("체크포인트가 바뀌었습니다. 다시 확인하세요.")
                expect(fault).to_be_visible()
                with page.expect_event("requestfinished", predicate=lambda req: req.url.endswith("/spec/legacy")):
                    refresh()
                expect(fault).to_be_visible()
                expect(confirm).to_have_count(0)
                preview["digest"] = "new"
                inspect.click()
        expect(rescue).to_have_count(0)
        expect(progress).to_contain_text("직접 머지")
        expect(progress.get_by_role("link", name="PR #204")).to_be_visible()
        expect(progress).to_contain_text("기존 PR을 닫지 못했습니다.")
        assert sum(repo == "legacy" for repo, _, _ in posted) == 2
    print("PASS: R1 slice DAG and grant, ordered PRs, S5, targeted fix, resume, rescue cancellation, blockers, 409 and retry")


def resource_guard_and_phases():
    head = "c" * 40
    view = run(
        "res-demo", "measure", working="pre_measure", waits=False,
        worktree=TREE,
        measure={
            "plan": {
                "serve": {"command": "python -m http.server", "health": "http://127.0.0.1:9001/health"},
                "measure": {"command": "python m.py"},
                "pre_measure": [{"id": "P1", "what": "사전 평가", "env": [], "calls": []}],
                "inputs": [], "during": [], "metrics": [], "clips": False, "episodes": [],
            },
            "error": "", "runs": [], "pr": None, "head": head, "next": "auto", "running": None,
            "pre_measure": [{
                "id": "P1", "missing": [],
                "live": {"attempt": 1, "generation": 1, "phase": "queued", "queue_seconds": 12.0,
                         "exec_seconds": 0.0, "reason_code": "busy_device", "reason": "exclusive",
                         "ahead": 1, "holders": [{"repo": "other", "phase": "measure", "compute": "exclusive"}],
                         "at": time.time()},
                "run": {"n": 1, "head": head, "status": "running", "artifacts": []},
            }],
        },
    )
    view["oneshot"]["built_head"] = head
    resources = {
        "load": {"cpu": 25.0, "ram": [58.0, 64.0], "gpus": [{"uuid": "g0", "name": "RTX", "used": 8000, "total": 10240}]},
        "paging": {"recommended": True, "commit_pct": 91.0, "page_reads_per_sec": 120.0, "sustained_seconds": 80.0,
                   "reason": "컴퓨터 메모리가 디스크로 계속 넘치고 있습니다. 지금 작업이 끝나면 PC를 한 번 재시작하는 것을 권장합니다."},
        "grants": [],
        "incidents": [{
            "id": "inc-1", "status": "open", "repo": "res-demo", "sid": "", "kind": "gate",
            "workload": "res-demo 최종 검사", "resource_kind": "vram", "required_gb": 5.0,
            "free_gb": 1.5, "capacity_gb": 10.0, "shortfall_gb": 3.5, "external_reclaimable_gb": 5.0,
            "exceeds_hardware": False,
            "apps": [
                {"app_key": "chrome.exe", "display_name": "크롬 브라우저", "exe_name": "chrome.exe",
                 "ram_gb": 4.2, "vram_gb": 4.0, "process_count": 12, "pids": [101, 102], "titles": [], "protected": False},
                {"app_key": "explorer.exe", "display_name": "Windows 탐색기", "exe_name": "explorer.exe",
                 "ram_gb": 0.3, "vram_gb": 0.2, "process_count": 1, "pids": [4], "titles": [], "protected": True},
            ],
        }],
    }
    closed_calls = []
    app = FastAPI()

    @app.api_route("/api/{path:path}", methods=["GET", "POST", "DELETE"])
    async def api(path: str, request: Request):
        if path == "mobile/status":
            return {"local": True}
        if path == "oneshot":
            return {"runs": [], "unavailable": {}}
        if path == "oneshot-specs":
            return {"specs": [{"repo": "res-demo", "stage": "measure", "working": view["working"],
                               "stopped": None, "waits": False, "sentence": "자원 테스트"}]}
        if path == "oneshot/spec/res-demo":
            return view
        if path == "system/resources":
            return resources
        if path == "system/resources/paging/dismiss":
            resources["paging"]["recommended"] = False
            return {"ok": True}
        if path == "system/resources/relief/close":
            body = await request.json()
            closed_calls.append(body)
            if not body.get("force"):
                return {"closed_pids": [], "still_running": [{"app_key": "chrome.exe", "display_name": "크롬 브라우저", "exe_name": "chrome.exe", "pids": [101]}],
                        "needs_force_confirm": True, "reclaimed_ram_gb": 0.0, "reclaimed_vram_gb": 0.0,
                        "resumed": False, "remaining_shortfall_gb": 3.5, "apps": resources["incidents"][0]["apps"]}
            resources["incidents"] = []
            return {"closed_pids": [101], "still_running": [], "needs_force_confirm": False,
                    "reclaimed_ram_gb": 4.2, "reclaimed_vram_gb": 4.0, "resumed": True,
                    "remaining_shortfall_gb": 0.0, "apps": []}
        return fixture(path, request.method)

    app.mount("/", StaticFiles(directory=ROOT / "web/dist", html=True))
    errors = []
    with served(app) as port, sync_playwright() as p:
        browser = p.chromium.launch()
        page = page_of(browser, errors)
        page.goto(f"http://127.0.0.1:{port}/#oneshot/spec%3Ares-demo")
        # 1. Queued pre_measure shows 자원 대기 중 + reason, Stop enabled.
        pre_section = page.get_by_role("region", name="사전 측정 평가")
        expect(pre_section).to_contain_text("자원 대기 중")
        expect(pre_section).to_contain_text("다른 GPU 작업이 끝나기를 기다리는 중")
        expect(pre_section.get_by_role("button", name="평가 중단")).to_be_enabled()
        # 2. Non-blocking paging banner is visible behind the modal.
        expect(page.get_by_text("PC 재시작 권장")).to_be_visible()
        # 3. Relief modal protects system apps, recalculates shortfall live, and confirms force close.
        dialog = page.get_by_role("dialog")
        expect(dialog).to_contain_text("크롬 브라우저")
        expect(dialog).to_contain_text("보호됨 (종료 불가)")
        checkboxes = dialog.locator('input[type="checkbox"]')
        expect(checkboxes.nth(1)).to_be_disabled()
        checkboxes.nth(0).check()
        expect(dialog).to_contain_text("충분히 확보됨 — 닫으면 자동 재개")
        dialog.get_by_role("button", name="선택한 앱 안전하게 닫기").click()
        expect(dialog).to_contain_text("5초가 지나도 닫히지 않은 앱이 있습니다")
        dialog.get_by_role("button", name="강제 종료").click()
        expect(page.get_by_text("자동으로 다시 시작했습니다")).to_be_visible()
        assert len(closed_calls) == 2 and closed_calls[0]["force"] is False and closed_calls[1]["force"] is True
        # Now that the modal has closed, dismiss the background paging banner cleanly.
        page.get_by_role("button", name="나중에 보기").click()
        expect(page.get_by_text("PC 재시작 권장")).to_have_count(0)
        # 4. Measuring phase badge drops stale out-of-generation updates.
        view["working"] = "measure"
        view["measure"]["running"] = {
            "n": 1, "mode": "auto", "ts": time.time(), "cut": None, "ended": False,
            "live": {"attempt": 1, "generation": 5, "phase": "executing", "queue_seconds": 12.0,
                     "exec_seconds": 4.0, "reason_code": "", "reason": "", "ahead": 0, "holders": [],
                     "at": time.time()},
        }
        page.evaluate("() => window.dispatchEvent(new Event('spec-changed'))")
        expect(page.get_by_role("region", name="실측 중")).to_contain_text("실행 중")
        view["measure"]["running"]["live"] = {
            **view["measure"]["running"]["live"], "generation": 2, "phase": "queued", "reason_code": "busy_device",
        }
        page.evaluate("() => window.dispatchEvent(new Event('spec-changed'))")
        expect(page.get_by_role("region", name="실측 중")).to_contain_text("실행 중")
        browser.close()
    assert not errors, errors
    print("PASS: live phases (queued/executing + generation guard), RAM paging banner, external-app relief modal")


def test_oneshot_browser():
    main()
    tracking()
    phone_round()
    host_kinds()
    build_confirmation()
    measurement()
    board_and_ui_reuse()
    redesign()
    slice_workflow()
    resource_guard_and_phases()


if __name__ == "__main__":
    test_oneshot_browser()
