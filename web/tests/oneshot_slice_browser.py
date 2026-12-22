"""The built OneShot window against the slice tests' temporary Git remote and real HTTP routers."""

import json
import re
from pathlib import Path

import pytest
from fastapi import Request
from playwright.sync_api import expect

from tool.conftest import oneshot_base, slice_base  # noqa: F401 — isolate the home before importing the app
from main import oneshot, oneshot_measure, oneshot_review, oneshot_spec
from oneshot_browser import fixture, oneshot_window, posting
from oneshot_fixtures import o, write
from test_main import no_machine_settings  # noqa: F401
from test_oneshot_build import measure_plan
from test_oneshot_fix_rescue import REPO, active, commit, monolith, prepare, project, running, start_owner_fix  # noqa: F401
from test_oneshot_slice import save_slice, slice_checkout, sliced  # noqa: F401


def rescue_controls(page, ns, turn):
    panel = page.get_by_role("region", name="체크포인트로 조각 분리")
    panel.get_by_role("button", name=re.compile("조각 나누기 · 미리보기")).click()
    stop = panel.get_by_role("button", name="현재 턴 중단하고 지금 나누기")
    pause = panel.get_by_role("button", name="이번 턴이 끝나면 멈추기")
    expect(stop).to_be_enabled(timeout=20000)
    for width in (1920, 1440, 1000, 400):
        page.set_viewport_size({"width": width, "height": 900})
        assert panel.evaluate("""el => el.scrollWidth <= el.clientWidth &&
            [...el.querySelectorAll('button,select')].every(b => b.getBoundingClientRect().right <= innerWidth &&
                b.scrollWidth <= b.clientWidth && b.offsetHeight >= 36)"""), width
    for label in ("리뷰와 검사를 통과한 백엔드 조각 PR 자동 머지", "기존 PR #1에 S1 링크를 남기고 닫기"):
        expect(panel.get_by_label(label)).to_be_checked()
    pause.click()
    panel.get_by_role("button", name="멈춤 예약 확인").click()
    cancel = panel.get_by_role("button", name="멈춤 예약 취소")
    expect(cancel).to_be_enabled(timeout=20000)
    assert o()["pause_for_rescue"] and not turn.halt.is_set()
    cancel.click()
    expect(pause).to_be_enabled(timeout=20000)
    assert not o()["pause_for_rescue"]
    panel.get_by_label("P2", exact=True).check()
    expect(stop).to_be_enabled(timeout=20000)
    expect(panel.get_by_text("모듈 P1, P2", exact=False)).to_be_visible()
    panel.get_by_text("계약 파일 배치", exact=False).click()
    panel.get_by_role("combobox", name="tests/contract_2.rs", exact=True).select_option("S1")
    expect(stop).to_be_enabled(timeout=20000)
    panel.get_by_text("S1에 가져올 파일", exact=False).click()
    panel.get_by_label("src/p1/worker.rs", exact=True).uncheck()
    expect(stop).to_be_enabled(timeout=20000)
    panel.get_by_label(".wiki/measure.json", exact=True).check()
    expect(stop).to_be_enabled(timeout=20000)
    panel.get_by_label("추적하지 않은 파일", exact=False).check()
    panel.get_by_label("리뷰와 검사를 통과한", exact=False).uncheck()
    panel.get_by_label("기존 PR #1", exact=False).uncheck()
    stop.click()
    assert not turn.halt.is_set()
    with posting(page) as result:
        panel.get_by_role("button", name="중단하고 분리 확인").click()
    assert result.value.ok and turn.halt.is_set(), result.value.text()
    assert not o()["auto_merge"] and not o()["rescue"]["close_pr1"]
    assert active()["modules"] == ["P1", "P2"] and "tests/contract_2.rs" in active()["contract"]
    tree = Path(active()["worktree"])
    assert (tree / ".wiki/measure.json").exists() and not (tree / "src/p1/worker.rs").exists()
    assert not (tree / "scratch.txt").exists() and ns.sent == [("S1", "build")]
    page.set_viewport_size({"width": 1600, "height": 960})


@pytest.mark.parametrize("entry", ["fresh", "rescued", "fix"])
def test_slice_owner_controls(project, monkeypatch, entry):  # noqa: F811
    app = project.client.app
    app.include_router(oneshot_review.router)
    write(oneshot.RUNS, "run.json", json.dumps({"spec": {"repo": REPO}}))

    @app.api_route("/api/{path:path}", methods=["GET", "POST"])
    def other(path: str, request: Request):
        return {"local": True} if path == "mobile/status" else fixture(path, request.method)

    # Stop at worker dispatch. The server still checks the submitted head, plan and ruling.
    def launch(repo, spec, plan):
        oneshot_spec.saved(repo, oneshot={"working": "measure"})

    monkeypatch.setattr(oneshot_measure, "launch", launch)
    monkeypatch.setattr(oneshot_review, "begin", lambda repo: None)
    if entry == "rescued":
        monolith(project)
        write(project.tree, "scratch.txt", "uncommitted")
        turn, _ = running(project, monkeypatch)
    elif entry == "fix":
        prepare(project)
        start_owner_fix(project)
    else:
        save_slice(REPO, "S1", stage="tests", working="tests")
    with oneshot_window(app) as page:
        if entry == "rescued":
            rescue_controls(page, project, turn)
            expect(page.get_by_role("region", name="백엔드 빌드 진행")).to_be_visible()
        elif entry == "fix":
            expect(page.get_by_role("group", name="S1 수정 후 S2 재개")).to_be_visible()
        else:
            expect(page.get_by_role("region", name="계약 테스트 진행")).to_be_visible()

        sid = active()["id"]
        tree = Path(active()["worktree"])
        write(tree, ".wiki/measure.json", json.dumps(measure_plan(8123)))
        head = commit(tree, "Build the candidate")
        save_slice(REPO, sid, stage="measure", working=None, head=head, verify={"measure": ["R1"]})
        page.evaluate("window.dispatchEvent(new Event('spec-changed'))")
        expect(page.get_by_role("heading", name=f"{sid} · 진짜 환경 실측")).to_be_visible()
        expect(page.get_by_text(head[:12], exact=True)).to_be_visible()
        start = page.get_by_role("button", name="자동 실측 시작")
        expect(start).to_be_disabled()
        page.get_by_label("M1 합계를 받을 주소 값").fill("http://127.0.0.1:8123")
        with posting(page) as result:
            page.get_by_role("button", name="M1 합계를 받을 주소 넣기").click()
        assert result.value.ok, result.value.text()
        expect(start).to_be_enabled()
        with posting(page) as result:
            start.click()
        assert result.value.ok and active()["working"] == "measure", result.value.text()
        if entry == "rescued":
            assert o()["measures"][0]["n"] == 47 and active()["measures"] == []
        save_slice(REPO, sid, stage="conflict", working=None,
                   reviews=[{"head": head, "verdict": "refuse", "findings": []}],
                   conflicts=[{"key": "sum", "area": "Monthly sum", "why": "answered", "findings": [], "answers": []}])
        page.evaluate("window.dispatchEvent(new Event('spec-changed'))")
        page.get_by_role("radio", name=re.compile("빌더 쪽")).check()
        with posting(page) as result:
            page.get_by_role("button", name="결정 보내기").click()
        assert result.value.ok and active()["rulings"]["sum"]["keep"] == "build", result.value.text()
        assert not o().get("rulings", {}).get("sum")
