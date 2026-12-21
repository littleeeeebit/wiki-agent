"""The built OneShot window against the slice tests' temporary Git remote and real HTTP routers."""

import json
import re
from pathlib import Path

import pytest
from fastapi import Request
from playwright.sync_api import expect

from tool.conftest import oneshot_base  # noqa: F401 — isolate the home before importing the app
from main import oneshot, oneshot_measure, oneshot_review, oneshot_spec
from oneshot_browser import fixture, oneshot_window, posting
from oneshot_fixtures import o, write
from test_main import no_machine_settings  # noqa: F401
from test_oneshot_build import measure_plan
from test_oneshot_fix_rescue import REPO, active, commit, monolith, prepare, project, start_owner_fix  # noqa: F401
from test_oneshot_slice import save_slice, slice_checkout, sliced  # noqa: F401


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
    elif entry == "fix":
        prepare(project)
        start_owner_fix(project)
    else:
        save_slice(REPO, "S1", stage="tests", working="tests")
    with oneshot_window(app) as page:
        if entry == "rescued":
            page.get_by_role("button", name=re.compile("조각 나누기 · 미리보기")).click()
            with posting(page) as result:
                page.get_by_role("button", name="확인하고 조각 나누기").click()
            assert result.value.ok, result.value.text()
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
