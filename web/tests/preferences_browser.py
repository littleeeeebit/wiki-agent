"""Render desktop preferences with synthetic accounts and updater IPC; no paid calls."""

import json
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles
from playwright.sync_api import expect, sync_playwright

from browser_fixture import page_of, served
from mobile_browser import fixture

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "artifacts/settings-redesign-after"


def main():
    fake = FastAPI()
    writes = []
    setup = {"packaged": True, "complete": True, "agents": ["codex"], "version": "0.1.6",
             "data": "C:/Users/example/AppData/Local/wiki-agent-data", "restart_required": False,
             "task": {"running": False, "action": "", "output": "", "error": ""}}
    loop = {"rounds": 12, "concurrent": 2}
    blank = False

    @fake.api_route("/api/{path:path}", methods=["GET", "POST"])
    async def api(path: str, request: Request):
        if path == "channels" and blank:
            return []
        if request.method == "POST":
            body = await request.json()
            writes.append((path, body))
            if path == "loop/settings":
                loop.update(body)
            if path == "onboarding/configure":
                setup["agents"] = body["agents"]
        if path == "onboarding":
            return setup
        if path == "onboarding/configure":
            return setup
        if path == "onboarding/detect":
            return {"tools": {n: {"ready": True, "version": "Installed 1.2.3"} for n in ("git", "pwsh", "gh", "fd", "jq", "codex", "claude")},
                    "accounts": {n: {"authenticated": n == "codex", "error": ""} for n in ("codex", "claude", "gh")}}
        if path == "mobile/status":
            return {"local": True, "enabled": False, "starting": False, "apk_available": False}
        if path == "options":
            return {**fixture(path, request.method), "packaged": True,
                    "models": [{"id": "codex:example", "label": "Codex"}], "efforts": [{"id": "high", "label": "High"}]}
        if path == "connect":
            return {"rows": [], "hub": {"name": "wiki-agent", "needed": False, "refused": ""},
                    "settings": {"survey": True, "survey_tokens": 400000, "survey_minutes": 30, "survey_model": "codex:example", "survey_effort": "high"}}
        if path == "architecture/settings":
            return {"omm_model": "", "omm_effort": ""}
        if path == "net/settings":
            return {"download_mbps": 50}
        if path == "measure/settings":   # heard by default (plan 18)
            return body if request.method == "POST" else {"muted": False}
        if path == "recovery/settings":
            return {"research_seconds": 600, "research_calls": 40, "research_tokens": 200000}
        if path == "loop/settings":
            return loop
        if path == "loops":
            return {"turns": [{"repo": "other-window"}], "loops": [], "answers": 0}
        if path == "jev":
            return {"mode": "off", "mode_source": "default", "file_mode": "off", "canary": False,
                    "active_projects": [], "model": "Jev", "key": False, "key_source": "none", "health": "disabled",
                    "problem": "", "disabled_sources": [], "limits": {"seconds": 30, "calls": 8, "candidates": 40}}
        return fixture(path, request.method)

    fake.mount("/", StaticFiles(directory=ROOT / "web/dist", html=True))
    OUT.mkdir(parents=True, exist_ok=True)
    measurements = []
    update_observations = []
    with served(fake) as port, sync_playwright() as p:
        browser = p.chromium.launch()
        errors = []
        page = page_of(browser, errors, viewport={"width": 1040, "height": 760})
        page.context.tracing.start(screenshots=False, snapshots=True, sources=False)
        origin = f"http://127.0.0.1:{port}"
        page.goto(origin + "/?page=settings")
        page.get_by_text("Installed 1.2.3", exact=True).first.wait_for()
        assert page.get_by_label("Codex 사용").is_checked()
        page.get_by_label("Claude Code 사용").check()
        page.wait_for_function("document.querySelector('input[aria-label=\"Claude Code 사용\"]').checked")
        assert setup["agents"] == ["codex", "claude"]
        page.get_by_role("button", name="리뷰", exact=True).click()
        page.get_by_label("라운드 상한").fill("15")
        page.get_by_role("button", name="일반 및 알림", exact=True).click()
        page.get_by_role("button", name="리뷰", exact=True).click()
        assert page.get_by_label("라운드 상한").input_value() == "15"
        page.get_by_role("button", name="일반 및 알림", exact=True).click()
        sound = page.get_by_label("실측 프로그램 소리 끄기")
        assert not sound.is_checked()   # the owner hears the measured program until they turn it off
        sound.check()
        page.get_by_role("button", name="변경 사항 저장").click()
        page.wait_for_function("[...document.querySelectorAll('button')].some(b => b.textContent === '변경 사항 저장' && b.disabled)")
        assert loop["rounds"] == 15 and ("measure/settings", {"muted": True}) in writes, writes
        for category in ("계정 및 PC 준비", "일반 및 알림", "프로젝트 연결", "질문 · Jev", "리뷰", "휴대폰 연결"):
            page.get_by_role("button", name=category, exact=True).click()
            assert not page.get_by_role("dialog", name="설정", exact=True).count()
        page.get_by_role("button", name="계정 및 PC 준비", exact=True).click()
        for screen in ("settings", "onboarding"):
            if screen == "onboarding":
                setup["complete"] = False
                page.goto(origin)
                page.get_by_role("heading", name="이 PC에서 시작하기").wait_for()
            for width, height in ((1920, 1080), (1440, 900), (1040, 760), (800, 560), (400, 800)):
                page.set_viewport_size({"width": width, "height": height})
                row = page.evaluate("""() => {
                  const controls = [...document.querySelectorAll('button,input,select')].filter(e=>e.getBoundingClientRect().width);
                  return {viewport:[innerWidth,innerHeight], documentHeight:document.documentElement.scrollHeight,
                    overflow:document.documentElement.scrollWidth>innerWidth,
                    clipped:controls.filter(e=>{const r=e.getBoundingClientRect();return r.left<0||r.right>innerWidth}).length,
                    actionTop:document.querySelector('.setup-footer,.preferences-footer')?.getBoundingClientRect().top,
                    contentWidth:document.querySelector('main').getBoundingClientRect().width};
                }""")
                assert not row["overflow"] and not row["clipped"], (screen, row)
                if width >= 800:
                    assert row["actionTop"] < height and row["documentHeight"] == height, (screen, row)
                measurements.append({"screen": screen, **row})
                page.screenshot(path=str(OUT / f"{screen}-{width}.png"))
        setup["complete"] = True
        blank = True
        page.goto(origin)
        try:
            page.get_by_role("region", name="모든 프로젝트", exact=True).wait_for(timeout=5000)
        except Exception:
            print(json.dumps({"errors": errors, "body": page.locator('body').inner_text()}, ensure_ascii=True))
            raise
        page.get_by_role("button", name="폴더 찾기", exact=True).wait_for()
        blank = False
        page.set_viewport_size({"width": 1040, "height": 760})
        page.add_init_script("""window.__fixtureAvailable = false; window.__fixtureError = false; window.__fixtureDownloadError = true;
          window.__fixtureVersion = '0.1.7'; window.__fixtureChecks = 0;
          window.__TAURI_INTERNALS__ = {metadata:{currentWindow:{label:'updates'},currentWebview:{label:'updates'}},
            transformCallback:()=>1, unregisterCallback:()=>{}, invoke:async (command,args)=> {
              (window.__updateCalls ??= []).push({command,args});
              if(command==='package_update') {
                window.__fixtureChecks++;
                if(window.__fixtureError) throw Error('fixture network failure');
                return {packaged:true,current:'0.1.6',version:window.__fixtureAvailable?window.__fixtureVersion:'0.1.6',available:window.__fixtureAvailable,
                  releases:[null,{version:{},notes:'invalid'}, {version:'0.1.7',notes:'계정 상태와 새 창 개선',date:{}},{version:'0.1.6',notes:'설정과 온보딩 개선'}]};
              }
              if(command==='package_prepare' || command==='package_install') {
                if(command==='package_prepare' && window.__fixtureDownloadError) throw Error('fixture signature failure');
                (window.__updateActions ??= []).push(command);
                return null;
              }
              if(command==='package_terminals') return 2;
              if(command==='package_recovery') return null;
              return 1;
            }};""")
        page.clock.install()
        page.goto(origin + "/?page=updates")
        page.get_by_role("status").filter(has_text="최신 버전을 사용하고 있다").wait_for()
        page.get_by_role("heading", name="v0.1.6", exact=True).wait_for()
        page.evaluate("window.__fixtureAvailable = true")
        page.get_by_role("button", name="업데이트 확인", exact=True).click()
        download = page.get_by_role("button", name="업데이트 다운로드", exact=True)
        download.click()
        page.get_by_role("alert").filter(has_text="fixture signature failure").wait_for()
        page.evaluate("window.__fixtureDownloadError = false")
        download.click()
        install = page.get_by_role("button", name="업데이트 설치", exact=True)
        install.wait_for()
        assert page.evaluate("window.__updateActions") == ["package_prepare"]
        for trigger in ("manual", "hourly"):
            checks = page.evaluate("window.__fixtureChecks")
            page.evaluate("window.__fixtureError = true")
            if trigger == "manual":
                page.get_by_role("button", name="업데이트 확인", exact=True).click()
            else:
                page.clock.fast_forward(3_600_001)
            page.wait_for_function("before => window.__fixtureChecks > before", arg=checks)
            page.get_by_role("alert").filter(has_text="fixture network failure").wait_for()
            expect(install).to_be_visible()
            expect(install).to_be_enabled()
            expect(download).to_have_count(0)
            assert page.evaluate("window.__updateActions") == ["package_prepare"]
            update_observations.append({"trigger": trigger, "discoveryErrorVisible": True,
                                        "installVisible": install.is_visible(), "installEnabled": install.is_enabled(),
                                        "prepareCalls": page.evaluate("window.__updateActions.filter(a => a === 'package_prepare').length")})
        page.evaluate("window.__fixtureError = false; window.__fixtureVersion = '0.1.8'")
        page.get_by_role("button", name="업데이트 확인", exact=True).click()
        page.wait_for_function("!document.querySelector('[role=alert]')")
        expect(install).to_be_visible()
        expect(page.get_by_role("status").filter(has_text="서명 확인을 마친 0.1.7")).to_be_visible()
        page.once("dialog", lambda dialog: dialog.dismiss())
        with page.expect_event("dialog") as prompt:
            install.click()
        message = prompt.value.message
        assert "도는 작업 1개" in message and "터미널 2개" in message and "모든 창" in message
        assert "0.1.7" in message and "0.1.8" not in message
        assert page.evaluate("window.__updateActions") == ["package_prepare"]
        page.once("dialog", lambda dialog: dialog.accept())
        install.click()
        page.wait_for_function("window.__updateActions.includes('package_install')")
        install_calls = page.evaluate("window.__updateCalls.filter(c => c.command === 'package_install')")
        assert install_calls == [{"command": "package_install", "args": {"version": "0.1.7"}}]
        update_observations.append({"discoveredVersion": "0.1.8", "installedVersion": "0.1.7",
                                    "cancelPreservedPreparedInstaller": True, "installCalls": install_calls})
        page.screenshot(path=str(OUT / "updates-1040.png"))
        page.evaluate("window.__fixtureError = true")
        page.get_by_role("button", name="업데이트 확인", exact=True).click()
        page.get_by_role("alert").filter(has_text="fixture network failure").wait_for()
        page.evaluate("window.__fixtureError = false")
        page.get_by_role("button", name="업데이트 확인", exact=True).click()
        page.wait_for_function("!document.querySelector('[role=alert]')")
        assert not errors, errors
        page.context.tracing.stop(path=str(OUT / "preferences-trace.zip"))
        browser.close()
    (OUT / "measurements.json").write_text(json.dumps(measurements, indent=2) + "\n", encoding="utf-8")
    (OUT / "update-observations.json").write_text(json.dumps(update_observations, indent=2) + "\n", encoding="utf-8")
    print("PASS: settings, version history, verified-download handoff, manual/hourly feed failures, all-window confirmation, cancel, install request and retry")


if __name__ == "__main__":
    main()
