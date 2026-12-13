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
                "text": source, "editing": "needed", "scope": "plan"}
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
                if path.endswith("/apply") and calls[-1][1].get("ts") == 125:
                    return run("proposal-demo", "tests", stopped={"reason": "maintenance", "detail": short},
                               maintenance={"can_resume": False, "can_confirm_ready": True,
                                            "needs_server_update": True, "handoff_id": 789})
                if path.endswith("/apply") and (mode := calls[-1][1].get("mode")):
                    return run("proposal-demo", "build", stopped={"reason": "maintenance", "detail": short},
                               maintenance={"can_resume": mode == "build", "can_confirm_ready": mode == "maintenance",
                                            "handoff_id": 456, "reason": "환경 확인 대기"})
                if path.endswith("/apply"):
                    return {**view, "proposal": {"ts": 124, "text": short, "scope": "maintenance"}}
                if path.endswith("/resume"):
                    if calls[-1][1].get("handoff_id") == 789:
                        return {**view, "proposal": {"ts": 126, "text": short, "scope": "maintenance"}}
                    return {**view, "proposal": {"ts": 125, "text": short, "scope": "maintenance", "kind": "server"}}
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
        expect(page.get_by_text("상위 모델이 설계를 바꾸자고 제안했다", exact=True)).to_be_visible()
        expect(page.get_by_text(source, exact=True)).to_be_visible()
        page.get_by_role("button", name="설계 모델 수정본 보기").click()
        expect(field).to_have_value(short)
        expect(page.get_by_text("프로젝트 실측 계획 수정", exact=True)).to_be_visible()
        with posting(page):
            apply.click()
        assert calls == [("shorten", {"ts": 123, "retry": False}), ("apply", {"ts": 123, "text": short})], calls
        resume = page.get_by_role("button", name="재개", exact=True)
        with posting(page):
            page.get_by_role("button", name="유지보수 대기로 기록").click()
        assert calls[-1][1]["mode"] == "maintenance"
        expect(page.get_by_text("환경 확인 대기", exact=True)).to_be_visible()
        expect(page.get_by_text("유지보수 또는 환경 확인이 필요합니다", exact=True)).to_be_visible()
        expect(resume).to_have_count(0)
        expect(field).to_have_count(0)
        with posting(page):
            page.get_by_role("button", name="환경 조치 완료 · 재개").click()
        assert calls[-1] == ("resume", {"confirm_ready": True, "handoff_id": 456})
        force = page.get_by_role("button", name="서버 업데이트 없이 강제 재개")
        expect(force).to_be_visible()
        with posting(page):
            page.get_by_role("button", name="유지보수 대기로 기록").click()
        expect(field).to_have_count(0)
        expect(page.get_by_text("업데이트 없이 재개하면", exact=False)).to_be_visible()
        with posting(page):
            force.click()
        assert calls[-1] == ("resume", {"confirm_ready": True, "handoff_id": 789})
        field.fill("환경 확인 후 진행")
        with posting(page):
            page.get_by_role("button", name="환경 확인됨 · 바로 재개").click()
        assert calls[-1][1]["mode"] == "build"
        expect(resume).to_be_visible()
    print("PASS: automatic proposal edit, preserved local draft and original, explicit approval of the edited text")


if __name__ == "__main__":
    main()
