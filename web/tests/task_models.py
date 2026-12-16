"""Work model choices across task starts, reopens and review resumes."""

import time

from playwright.sync_api import expect
from browser_fixture import fixture


def feature(page, label):
    page.locator(".rail-switch").get_by_text("기능", exact=True).click()
    nav = page.get_by_role("navigation", name="기능", exact=True)
    if label in ("위키", "회고", "앱 구조", "스위트", "지도") and not nav.locator("details").evaluate("el => el.open"):
        nav.locator("summary").click()
    nav.get_by_role("button", name=label, exact=True).click()
    page.locator(".rail-switch").get_by_text("작업", exact=True).click()


def check_task_models(page, base, spec):
    # Whatever empty agent pane the model is picked in — a spec card not started, or a
    # selection whose task is gone (the hidden primary checkout a started card lands on) —
    # it is what any card's start sends; reopening a task keeps the task's own model.
    started = []
    draft = {**spec, "id": "draft-task", "state": "정리됨", "worktree": None, "report": []}
    survey_roles ={"survey": {"model": "opus", "effort": ""}, "worker": {"model": "sonnet", "effort": ""}, "reviewer": {"model": "opus", "effort": ""}}
    cards = [draft, {**draft, "id": "draft-refactor", "refactor": {"mode": "preserve", "survey": "abcd1234", "roles": survey_roles}},   # starts on its fixed worker
             {**spec, "id": "existing-task", "born": 1, "state": "PR #9", "pr": {"number": 9}, "worktree": None,
              "branch": "existing-task", "cell": {"model": "sonnet", "effort": "", "fast": False},
              "gating": {"kind": "final", "since": time.time() - 200, "eta": {"total": 600, "low": 300, "high": 900}}}]
    rows = [{"path": "fixture-task", "name": "fixture-task", "branch": "fixture", "dirty": False,
             "primary": True, "merged": False, "live": False, "busy": False}]
    page.route("**/api/worktrees", lambda route: route.fulfill(json={"project": "fixture", "repo": "fixture", "rows": rows}))
    listing = {"project": "fixture", "specs": cards}
    page.route("**/api/specs", lambda route: route.fulfill(json=listing))
    page.route("**/api/log/next*", lambda route: route.fulfill(json=[
        {"role": "assistant", "text": "Synthetic specification",
         "blocks": [{"name": "spec", "id": card["id"]} for card in cards]}]))
    page.route("**/api/specs/*/start", lambda route: (
        started.append((route.request.url.split("/")[-2], route.request.post_data_json)),
        route.fulfill(json={"path": "fixture-task", "turn": "t"})))
    def checkout(route):
        # Reopening checks the PR's branch out: from here the task has a worktree row.
        started.append((route.request.url.split("/")[-2], None))
        cards[2].update(worktree="existing-wt", born=1, state="멈춤", gating=None,
                        stopped={"reason": "모델 할당량 초과", "detail": ""})
        rows.append({**rows[0], "path": "existing-wt", "name": "existing-wt", "branch": "existing-task", "primary": False})
        route.fulfill(json={"path": "existing-wt"})
    page.route("**/api/specs/*/checkout", checkout)
    # The checkout's history ran on Codex; that is no pick for the next start. Its last
    # question cannot be answered from a pane with no worktree.
    asked = '```choices\n{"question": "Continue old task?", "options": [{"label": "Continue"}]}\n```'
    page.route("**/api/work/log*", lambda route: route.fulfill(json={
        "rows": [{"role": "assistant", "text": f"Old turn\n\n{asked}", "model": "codex:fixture-fast",
                  "steps": [{"kind": "tool", "text": "Edit · a.py", "diff": " a\n-b\n+B"}]}],
        "session_id": "fixture", "busy": False, "running": None, "rules": [], "queued": None}))
    page.set_viewport_size({"width": 1440, "height": 900})
    page.goto(base)
    page.get_by_role("tab", name="함께", exact=True).click()
    agent = page.get_by_label("에이전트 세션", exact=True)
    expect(agent).to_be_visible()
    first, last = (page.get_by_role("button", name="시작 ▸", exact=True).first,
                   page.get_by_role("button", name="시작 ▸", exact=True).last)

    research = {"model": "opus", "effort": ""}
    setup = "**/api/specs/existing-task/review/setup"
    page.route(setup, lambda route: route.fulfill(json={
        "repo": "fixture", "born": cards[2]["born"], "pr": 9, "identity": "test",
        "reviewer": {"model": "opus", "effort": ""}, "research": research}))

    def pick(model):
        agent.locator(".model-trigger").click()
        page.locator(".compose-pop").get_by_role("combobox").first.click()
        page.get_by_role("option", name=model, exact=True).click()
        page.keyboard.press("Escape")

    def press(button):
        count = len(started)
        button.click()
        for _ in range(50):
            if len(started) > count:
                break
            page.wait_for_timeout(100)

    # Nothing picked yet: the empty pane shows what [시작] would send, not a past turn's
    # model on the stale primary checkout, nor a selected PR's own model.
    feature(page, "다음 작업")
    expect(first).to_be_disabled()
    pick("Claude 기본")
    expect(page.get_by_label("시작 모델", exact=True).first).to_have_text("구현 Claude 기본")
    press(first)
    agent.get_by_text("Old turn", exact=True).wait_for()
    # A file edit shows what it takes out in red and what it puts in in green, as it streams.
    agent.locator(".tool-output summary").first.click()
    edit = agent.get_by_label("Edit · a.py 변경", exact=True)
    expect(edit.locator("div.text-del")).to_have_text("-b")
    expect(edit.locator("div.text-add")).to_have_text("+B")
    # A running final gate keeps its time left whole on the rail, and takes the state's place in the header.
    gate = page.locator('nav[aria-label="작업"] .task-state.text-primary')
    expect(gate).to_contain_text("남음 (")
    assert gate.evaluate("e => e.scrollWidth <= e.clientWidth"), gate.inner_text()
    agent.get_by_text("Continue old task?", exact=False).first.wait_for()
    assert page.get_by_label("선택한 작업 모델", exact=True).inner_text() == "Claude 기본"
    assert agent.locator('[data-question-pending="true"]').count() == 0
    page.get_by_role("navigation", name="작업", exact=True).get_by_role("button").filter(has_text="existing-task").click()
    agent.get_by_text("명세에서 [시작]을", exact=False).wait_for()
    expect(page.locator('section.task-pane header [role="status"]')).to_contain_text("최종 게이트")
    assert page.get_by_label("선택한 작업 모델", exact=True).inner_text() != "sonnet"
    page.get_by_role("navigation", name="작업", exact=True).get_by_role("button").filter(has_text="draft-task").click()
    pick("codex:fixture-fast")
    feature(page, "다음 작업")
    press(last)
    press(first)
    pick("opus")
    press(last)
    # A started PR not checked out shows the same empty pane.
    page.get_by_role("navigation", name="작업", exact=True).get_by_role("button").filter(has_text="existing-task").click()
    pick("codex:fixture-standard")
    press(last)
    press(page.get_by_role("button", name="브랜치 열기", exact=True))
    assert [(sid, body and body["model"]) for sid, body in started] == [
        ("draft-task", "claude:default"), ("draft-refactor", "sonnet"), ("draft-task", "codex:fixture-fast"),
        ("draft-refactor", "sonnet"), ("draft-refactor", "sonnet"), ("existing-task", None)], started
    expect(page.get_by_label("선택한 작업 모델", exact=True)).to_have_text("sonnet")
    # The same open PR can be adopted again under the same ID after deletion.
    resumes = []

    def resume(route):
        resumes.append(route.request.post_data_json)
        cards[2].update(born=2, cell={"model": "opus", "effort": ""}, stopped={"reason": "게이트", "detail": ""})
        if len(resumes) == 2:
            cards[2].update(stopped={"reason": "반복 발견 재조사", "detail": "F7"}, recovery={"F7": {
                "issue_id": "F7", "phase": "quota", "cycles_started": 2, "attempts": [],
                "active": {"cycle": 2, "round": 8, "status": "researching", "researcher_source": "spec_author",
                           "researcher": {"model": "agy:gemini-test", "effort": ""}}}})
        route.fulfill(json=cards[2])

    page.route("**/api/specs/existing-task/resume", resume)
    pick("codex:fixture-fast")
    page.get_by_role("tab", name="리뷰", exact=True).click()
    page.get_by_role("button", name="계속", exact=True).click()
    page.get_by_text("멈춤 — 게이트", exact=True).first.wait_for()
    page.get_by_role("tab", name="에이전트", exact=True).click()
    expect(page.get_by_label("선택한 작업 모델", exact=True)).to_have_text("opus")
    assert resumes[0]["born"] == 1 and resumes[0]["cell"]["model"] == "codex:fixture-fast"
    pick("Claude 기본")
    expect(page.get_by_label("선택한 작업 모델", exact=True)).to_have_text("Claude 기본")
    page.get_by_role("tab", name="리뷰", exact=True).click()
    with page.expect_response("**/api/specs/existing-task/resume"):
        page.get_by_role("button", name="계속", exact=True).click()
    assert resumes[1]["born"] == 2 and resumes[1]["cell"]["model"] == "claude:default"
    # A quota stop on the researcher leaves the worker and reviewer alone.
    pending = []
    page.route("**/api/loop/settings", lambda route: pending.append(route))
    page.get_by_role("tab", name="에이전트", exact=True).click()
    project = page.get_by_role("group", name="프로젝트 재조사 모델")
    project.get_by_role("combobox").first.click()
    with page.expect_request("**/api/loop/settings"):
        page.get_by_role("option", name="sonnet", exact=True).click()
    inherit = page.get_by_role("button", name="계속", exact=True)
    expect(project.get_by_role("combobox").first).to_be_disabled()
    page.get_by_role("tab", name="리뷰", exact=True).click()
    expect(inherit).to_be_disabled(timeout=1500)
    inherit.evaluate("button => button.click()")
    page.get_by_role("tab", name="에이전트", exact=True).click()
    expect(inherit).to_have_count(0)
    pending.pop().fulfill(status=400, json={"detail": "Research save failed"})
    failure = page.get_by_text("Research save failed", exact=False)
    expect(failure).to_be_visible()
    project.get_by_role("combobox").first.click()
    with page.expect_request("**/api/loop/settings"):
        page.get_by_role("option", name="sonnet", exact=True).click()
    expect(failure).to_have_count(0)
    route, = pending
    body = route.request.post_data_json
    assert body["repo"] == "fixture" and body["research_model"]["model"] == "sonnet"
    research.update(body["research_model"])
    route.fulfill(json={"rounds": 3, "concurrent": 1, "research_models": {"fixture": body["research_model"]}})
    expect(project.get_by_role("combobox").first).to_contain_text("sonnet")
    page.get_by_role("tab", name="리뷰", exact=True).click()
    expect(inherit).to_be_enabled()
    task = page.get_by_role("group", name="이 작업의 재조사 모델")
    expect(task.get_by_role("combobox").first).to_contain_text("프로젝트 기본 · sonnet")
    task.get_by_role("button", name="다른 제공자 추천 · codex:fixture-fast").click()
    assert len(resumes) == 2
    with page.expect_response("**/api/specs/existing-task/resume"):
        page.get_by_role("button", name="모델 변경 후 계속").click()
    assert resumes[2]["research_model"]["model"] == "codex:fixture-fast" and "cell" not in resumes[2]
    page.unroute("**/api/loop/settings")
    page.unroute("**/api/specs/existing-task/resume")
    # A legacy cell cannot lock the toolbar or shadow the saved worker.
    cards[2].update(cell={"model": "", "effort": ""}, refactor=cards[1]["refactor"], recovery=None,
                    stopped={"reason": "게이트", "detail": ""})
    listing["worker"] = {"model": "sonnet", "effort": ""}
    channels = fixture("channels", "GET")
    page.route("**/api/channels", lambda route: route.fulfill(json=[{**c, "model": ""} for c in channels]))
    page.reload()
    page.get_by_role("navigation", name="작업", exact=True).get_by_role("button").filter(has_text="existing-task").click()
    expect(page.get_by_label("선택한 작업 모델", exact=True)).to_have_text("sonnet")
    agent.locator(".model-trigger").click()
    expect(page.locator(".compose-pop").get_by_role("combobox").first).to_be_enabled()
    page.keyboard.press("Escape")
    page.unroute(setup)
    expect(agent.get_by_role("textbox", name="질문 또는 지시")).to_be_enabled()
    expect(page.get_by_placeholder("대화 모델을 먼저 선택하세요")).to_be_disabled()
    page.unroute("**/api/channels")
    page.unroute("**/api/specs/*/start")
    page.unroute("**/api/specs/*/checkout")
    page.unroute("**/api/work/log*")
    page.unroute("**/api/log/next*")
    page.unroute("**/api/worktrees")
