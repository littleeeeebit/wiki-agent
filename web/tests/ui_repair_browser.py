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
from fastapi.staticfiles import StaticFiles
from playwright.sync_api import expect, sync_playwright

from browser_fixture import fixture, page_of, served

ROOT = Path(__file__).resolve().parents[2]
LONG_PATH = "C:/Users/fixture/" + "video-translate-overlay/" * 12
PROBLEMS = [f"Build failed: {LONG_PATH}src/Library.svelte:516:10\n"
            + "\n".join(f"    at file:///{LONG_PATH}node_modules/rolldown/dist/shared/index.mjs:{i}:10"
                        for i in range(12)), "Second independent failure"]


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
    box = cards.locator("div.h-80")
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
        assert c["right"] <= adjacent["x"] + 1, measured
        assert b["right"] <= c["right"] + 1 and b["left"] >= c["left"] - 1, measured
        assert abs(b["height"] - 320) <= 1 and m["top"] >= b["top"] - 1, measured
        assert b["bottom"] <= row["top"] + 1, measured
        no_overflow(box)
        return measured

    folded = geometry()
    scroll = output(box, problems)
    expanded = geometry()
    print(json.dumps({"compare": {"folded": folded, "expanded": expanded, "log": scroll}}))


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
    mimetypes.add_type("application/javascript", ".js")

    @app.api_route("/api/{path:path}", methods=["GET", "POST", "PUT"])
    async def api(path: str, request: Request):
        if path == "mobile/status":
            return {"local": True}
        if path == "channels":
            rows = fixture(path, request.method)
            return [{**rows[0], "id": "ui", "label": "화면 개선"}, *rows]
        if path == "ui/runs":
            return {"repo": "fixture", "runs": [run]}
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
                page.get_by_role("navigation", name="화면", exact=True).get_by_role("button", name="대화", exact=True).click()
            page.get_by_role("navigation", name="초점", exact=True).get_by_role("button", name="화면 개선", exact=True).click()
            expect(page.get_by_role("region", name="화면 개선", exact=True)).to_be_visible()

        load()
        comparison(page, problems)
        candidates["focus"] = 1
        for width in (1280, 1920, 2560, 600):
            page.set_viewport_size({"width": width, "height": 900})
            load()
            aside = page.get_by_role("region", name="화면 개선", exact=True).locator("aside")
            print(json.dumps({"refine": {"viewport": width, "width": no_overflow(aside), "log": output(aside, problems)}}))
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
        browser.close()
    assert not errors, errors
    print(f"PASS: {len(chr(10).join(problems))}-character output, compare/refine/live/stopped/preview, extra and single problems")


if __name__ == "__main__":
    main()
