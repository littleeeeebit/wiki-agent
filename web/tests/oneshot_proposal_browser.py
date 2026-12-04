"""An already held proposal is edited automatically and reviewed on the stopped run. Run after building web."""

from threading import Event

from fastapi import FastAPI, Request
from playwright.sync_api import expect

from oneshot_browser import fixture, oneshot_window, posting, run


def main():
    app, calls, requested = FastAPI(), [], Event()
    source = "🎧" + "가" * 30000
    short = "T129에서 현재 빌드의 증거를 확인한다."
    proposal = {"ts": 123, "limit": 30000, "condition": "계약 검사", "blocks_resume": True,
                "text": source, "editing": "needed"}
    view = run("proposal-demo", "build", stopped={"reason": "block", "detail": "설계 결정 대기"}, proposal=proposal)

    @app.api_route("/api/{path:path}", methods=["GET", "POST"])
    async def api(path: str, request: Request):
        if path == "mobile/status":
            return {"local": True}
        if path == "oneshot-specs":
            return {"specs": [view]}
        if path.startswith("oneshot/spec/proposal-demo"):
            if request.method == "POST":
                calls.append((path.rsplit("/", 1)[-1], await request.json()))
                if path.endswith("/shorten"):
                    proposal["editing"] = "running"
                    requested.set()
                    return {"proposal": proposal}
            return view
        return fixture(path, request.method)

    with oneshot_window(app) as page:
        field = page.get_by_role("textbox", name="적용할 설계 변경")
        apply = page.get_by_role("button", name="제안 적용", exact=True)
        expect(field).to_have_value(source)
        expect(apply).to_be_disabled()
        for length in (29999, 30000, 30001):
            field.fill("🎧" + "가" * (length - 1))
            if length <= 30000:
                expect(apply).to_be_enabled()
            else:
                expect(apply).to_be_disabled()
        field.fill("먼저 입력한 지시")
        expect(page.get_by_role("status").filter(has_text="원문과 대조")).to_be_visible()
        assert requested.wait(5), calls
        proposal.update(editing="ready", text=short, original=source)
        page.get_by_text("설계 모델 수정 전 원문 보기", exact=True).click()
        expect(field).to_have_value("먼저 입력한 지시")
        expect(page.get_by_text(source, exact=True)).to_be_visible()
        page.get_by_role("button", name="설계 모델 수정본 보기").click()
        expect(field).to_have_value(short)
        with posting(page):
            apply.click()
        assert calls == [("shorten", {"ts": 123, "retry": False}), ("apply", {"ts": 123, "text": short})], calls
    print("PASS: automatic proposal edit, preserved local draft and original, explicit approval of the edited text")


if __name__ == "__main__":
    main()
