"""Both native approval editors preserve synthetic settings across a real browser save."""

import copy
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles
from playwright.sync_api import sync_playwright

from browser_fixture import page_of, served
from mobile_browser import fixture

ROOT = Path(__file__).resolve().parents[2]


def main():
    fake, writes = FastAPI(), []
    spec = {"id": "fixture-task", "repo": "fixture", "rev": 1, "goal": "Synthetic native acceptance",
            "done": ["Synthetic check"], "out": [], "state": "멈춤", "worktree": "fixture-task",
            "grounds": {"pages": [], "files": [], "rules": []}, "decisions": [], "history": [],
            "source": {"plan": None}, "missing": [],
            "stopped": {"reason": "CI 검증 대기", "detail": "", "retry_at": 0},
            "branch": "fixture", "implementation_environment": "claude-cloud", "rounds": [],
            "pr": {"number": 7, "url": "https://example.test/pr/7", "base": "main", "head": "a" * 40}}
    base = {"environment_id": "fixture", "test_scope": "disposable", "env_file": "C:/fixtures/.env",
            "browser_tool": "fixture", "allowed_origins": ["http://127.0.0.1:8136"],
            "revisions": {"api": "one"}, "setup": "", "cleanup": ""}
    win32 = {"version": 1, "host": "windows-win32", "application": "fixture", "executable": "C:/fixtures/app.exe",
             "executable_sha256": "1" * 64, "profile": "disposable", "ownership": "launch-disposable", "desktop": "attempt-owned"}
    built = {"version": 1, "host": "windows-webview2", "application": "built", "runner": "C:/fixtures/node.exe",
             "runner_sha256": "2" * 64, "profile": "disposable"}
    asset = {"path": "C:/fixtures/app.exe", "sha256": "3" * 64}
    owned = {"version": 2, "host": "webview", "node": {"path": "C:/fixtures/node.exe", "sha256": "2" * 64},
             "applications": {"owned": {"platform": "windows", "binary": asset, "profile": "disposable", "renderer": "auto"}}}
    cases = [
        (2, win32, [{"driver": "win32", "application": "fixture"}], [win32]),
        (3, [win32, built], [{"driver": "win32", "application": "fixture"},
                           {"driver": "webview", "application": "built", "platform": "windows", "build": "fixture-build"}], [win32, built]),
        (2, owned, [{"driver": "webview", "application": "owned", "platform": "windows"}], owned),
    ]
    config = {}

    @fake.api_route("/api/{path:path}", methods=["GET", "POST", "PUT"])
    async def api(path: str, request: Request):
        if path == "mobile/status":
            return {"local": True, "enabled": False, "starting": False, "apk_available": False}
        if path == "specs":
            return {"project": "fixture", "specs": [spec]}
        if path == "specs/fixture-task/halt":
            assert request.method == "POST" and request.headers.get("x-project") == spec["repo"]
            spec["stopped"] = {"reason": "사람이 멈춤", "detail": ""}
            return spec
        if path == "specs/fixture-task/review/log":
            return {"rows": [], "running": None}
        if path == "verification/config":
            assert request.headers.get("x-project") == "fixture"
            if request.method == "PUT":
                body = await request.json()
                writes.append(body)
                config["settings"] = body
            return config
        return fixture(path, request.method)

    fake.mount("/", StaticFiles(directory=ROOT / "web/dist", html=True))
    with served(fake) as port, sync_playwright() as p:
        browser = p.chromium.launch()
        errors = []
        page = page_of(browser, errors, viewport={"width": 1440, "height": 900})
        for version, approved, targets, expected in cases:
            config.clear()
            config.update(settings={**base, "version": version, "native": copy.deepcopy(approved)}, manifest_digest="0" * 64,
                manifest={"version": 2, "contracts": ["api.md"], "flows": [
                    {"id": f"save-{i}", "title": "Synthetic save", "kind": "desktop", "command": "wiki-agent-native",
                     "paths": ["*"], "environments": ["api"], "assertions": [{"id": "saved", "expected": "Saved"}],
                     "native": target} for i, target in enumerate(targets)]})
            page.goto(f"http://127.0.0.1:{port}")
            row = page.get_by_role("navigation", name="작업", exact=True).get_by_role("button").filter(has_text="fixture-task")
            try:
                row.click(timeout=10000)
            except Exception:
                raise AssertionError({"errors": errors, "screen": page.locator("body").inner_text()}) from None
            page.get_by_role("tab", name="리뷰", exact=True).click()
            cancel = page.get_by_role("button", name="CI 자동 재개 취소", exact=True)
            if approved is win32:
                cancel.click()
                page.get_by_text("멈춤 — 사람이 멈춤", exact=True).wait_for()
                spec["stopped"] = {"reason": "CI 검증 대기", "detail": "", "retry_at": None}
            else:
                page.get_by_text("멈춤 — CI 검증 대기", exact=True).wait_for()
            assert cancel.count() == 0
            page.get_by_role("button", name="프로젝트 검증 설정", exact=True).click()
            save = page.get_by_role("button", name="명령 확인 후 설정 저장", exact=True)
            save.click()
            save.wait_for(state="detached")
            assert writes[-1]["version"] == (2 if approved is owned else 3)
            assert writes[-1]["native"] == expected
            assert writes[-1]["revisions"] == base["revisions"]
            assert not any(k.startswith("native:") or k == "native_scope" for k in writes[-1])
        page.route("**/api/verify/main", lambda route: route.fulfill(json={"maintenance": True}))
        head = spec["pr"]["head"]
        approved = {"n": 1, "head": head, "verdict": "allow", "findings": {"P0": 0, "P1": 0, "P2": 0}}
        spec.update(implementation_environment="local", stopped=None, approved=head,
                    rounds=[approved, {**approved, "n": 2, "verdict": "deny", "stale": True}])
        merges = []
        def merge(route):
            merges.append(route.request.post_data_json)
            route.fulfill(json=spec)
        page.route("**/api/specs/fixture-task/merge", merge)
        url = "https://example.test/run/10"
        for running in (True, False):
            jobs = [{"name": "identity", "status": "completed", "conclusion": "success"},
                    {"name": "python (2)", "status": "in_progress" if running else "completed",
                     "conclusion": "" if running else "failure"}]
            final = {"head": head, "backend": "ci", "ok": False,
                     "verification": {"backend": "ci", "url": url, "jobs": jobs,
                                      "conclusion": "" if running else "failure"}}
            spec.update(state="리뷰 R1" if running else "고치는 중 R1",
                        validation={"phase": "final_running" if running else None, "final": final})
            page.goto(f"http://127.0.0.1:{port}")
            row.click(timeout=10000)
            page.get_by_text("GitHub CI 1/2 통과", exact=False).wait_for()
            page.get_by_role("tab", name="리뷰", exact=True).click()
            page.get_by_text("최종 검증을 모두 통과하면" if running else "실패한 검사를 자동으로 수정", exact=False).wait_for()
            link = page.get_by_role("link", name="CI 진행 보기" if running else "CI 결과")
            assert link.get_attribute("href") == url
            checks = page.get_by_role("list", name="GitHub CI 검사")
            assert ("python (2) · 진행 중" if running else "python (2) · 실패") in checks.inner_text()
            assert not page.get_by_role("button", name="머지 ▸").count()
            skip = page.get_by_role("button", name="CI 없이 머지", exact=True)
            skip.click()
            dialog = page.get_by_role("dialog", name="CI 없이 머지할까요?")
            assert "커밋 aaaaaaa" in dialog.inner_text() and "다른 작업은 계속 CI" in dialog.inner_text()
            dialog.get_by_role("button", name="취소").click()
            assert not merges
            if not running:
                skip.click()
                with page.expect_response("**/api/specs/fixture-task/merge"):
                    dialog.get_by_role("button", name="이번만 CI 없이 머지").click()
                assert merges == [{"head": head, "skip_ci": True}]
        spec.update(state="머지 가능", unproven="", validation={"phase": None, "final": {**final, "ok": True}})
        page.goto(f"http://127.0.0.1:{port}")
        row.click(timeout=10000)
        page.get_by_role("tab", name="리뷰", exact=True).click()
        with page.expect_response("**/api/specs/fixture-task/merge"):
            page.get_by_role("button", name="머지 ▸", exact=True).click()
        assert not skip.count() and merges[-1] == {"head": head}
        spec.update(state="멈춤", unproven=None, validation={"phase": None, "final": final})
        for reason in ("검토하지 않은 base 에 머지됨", "머지 대기에서 빠짐", "저장소 없음", "작업트리 없음"):
            spec["stopped"] = {"reason": reason, "detail": ""}
            page.goto(f"http://127.0.0.1:{port}")
            row.click(timeout=10000)
            page.get_by_role("tab", name="리뷰", exact=True).click()
            page.get_by_text(f"멈춤 — {reason}", exact=True).wait_for()
            assert not skip.count() and not page.get_by_text("리뷰는 통과했지만 머지 절차가 멈췄습니다", exact=False).count()

        newer = "b" * 40
        spec.update(state="고치는 중 R2", stopped=None, approved=newer, pr={**spec["pr"], "head": newer},
                    rounds=[approved, {**approved, "n": 2, "head": newer}])
        page.goto(f"http://127.0.0.1:{port}")
        row.click(timeout=10000)
        page.get_by_role("tab", name="리뷰", exact=True).click()
        page.get_by_text("에이전트가 문제를 수정한 뒤", exact=False).wait_for()
        banner = page.get_by_role("status").filter(has_text="리뷰 통과 후 수정 중입니다")
        banner.wait_for()
        assert not banner.get_by_role("link").count() and not skip.count()
        assert link.get_attribute("href") == url
        assert not page.get_by_text("에이전트가 CI 실패 원인을 수정하는 중", exact=False).count()
        assert not errors, errors
        browser.close()
    print("PASS: native approval settings, one-time CI confirmation, stopped PRs and previous-head CI status")


if __name__ == "__main__":
    main()
