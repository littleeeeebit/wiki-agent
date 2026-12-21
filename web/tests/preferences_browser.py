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
             "key_sources": {"DEEPSEEK_API_KEY": "main"},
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
            if path == "onboarding/keys":
                setup["key_sources"].update(dict.fromkeys(body["values"], "local"))
                return {"ok": True}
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
        if path == "astra-guard/settings":
            return body if request.method == "POST" else {
                "enabled": True, "mode": "wait", "fallback_model": "", "fallback_effort": "high", "max_codex_concurrent": 1}
        if path == "astra-guard/status":
            return {"status": "degraded_unverified", "checked_at": 1800000000, "next_probe_at": 1800000180,
                    "expires_at": 0, "reason": "timeout", "probe_in_flight": False}
        if path == "measure/settings":   # heard by default (plan 18)
            return body if request.method == "POST" else {"muted": False}
        if path == "recovery/settings":
            return {"research_seconds": 600, "research_calls": 40, "research_tokens": 200000}
        if path == "loop/settings":
            return loop
        if path == "loops":
            return {"turns": [{"repo": "other-window"}], "loops": [], "answers": 0}
        if path in ("jev", "jev/settings"):
            return {"mode": "off", "mode_source": "app" if path == "jev/settings" else "default", "file_mode": "off", "canary": False,
                    "active_projects": [], "models": ["jev-1.14.0", "gemini-decision-2"],
                    "model": body["model"] if path == "jev/settings" else "jev-1.14.0", "key": False, "key_source": "none", "health": "disabled",
                    "problem": "", "disabled_sources": [], "limits": {"seconds": 30, "calls": 8, "candidates": 40}}
        return fixture(path, request.method)

    fake.mount("/", StaticFiles(directory=ROOT / "web/dist", html=True))
    OUT.mkdir(parents=True, exist_ok=True)
    measurements = []
    update_observations = []
    native = {"prepared": None, "pending": None, "prepareCalls": 0, "actions": []}

    def wait_for_install(page):
        # An async predicate returns a truthy Promise even before the fixture consumes the package.
        page.wait_for_function("window.__updateActions?.includes('package_install')")
        assert native["prepared"] is None

    def update_action(command, version):
        if command == "package_install":
            if native["pending"] is not None:
                raise RuntimeError("fixture busy refusal")
            if native["prepared"] != version:
                raise RuntimeError("fixture version mismatch")
        native["prepared"] = version if command == "package_prepare" else None
        native["pending"] = None
        native["actions"].append(command)

    def start_prepare(version):
        assert native["pending"] is None
        native["pending"] = version
        native["prepareCalls"] += 1

    def fail_prepare():
        native["pending"] = None

    with served(fake) as port, sync_playwright() as p:
        browser = p.chromium.launch()
        errors = []
        context = browser.new_context(viewport={"width": 1040, "height": 760})
        context.expose_function("__fixtureNativeState", lambda: native)
        context.expose_function("__fixtureUpdateAction", update_action)
        context.expose_function("__fixtureStartPrepare", start_prepare)
        context.expose_function("__fixtureFailPrepare", fail_prepare)
        page = page_of(context, errors)
        page.context.tracing.start(screenshots=False, snapshots=True, sources=False)
        origin = f"http://127.0.0.1:{port}"
        page.goto(origin + "/?page=settings")
        page.get_by_text("Installed 1.2.3", exact=True).first.wait_for()
        assert page.get_by_label("Codex 사용").is_checked()
        page.get_by_label("Claude Code 사용").check()
        page.wait_for_function("document.querySelector('input[aria-label=\"Claude Code 사용\"]').checked")
        assert setup["agents"] == ["codex", "claude"]
        page.get_by_role("button", name="서비스 키", exact=True).click()
        row = page.locator("label").filter(has_text="DEEPSEEK_API_KEY")
        expect(row).to_contain_text("메인 앱에서 불러옴")
        def field_style(field):
            return field.evaluate("el => [getComputedStyle(el).borderColor, getComputedStyle(el).backgroundColor]")

        saved_style = field_style(row.locator("input"))
        empty = page.locator("label").filter(has_text="GEMINI_API_KEY")
        expect(empty).to_contain_text("미설정")
        empty_style = field_style(empty.locator("input"))
        assert saved_style[0] != empty_style[0] and saved_style[1] != empty_style[1]
        row.locator("input").fill("fixture-local")
        expect(row).to_contain_text("저장 전")
        assert field_style(row.locator("input"))[0] not in (saved_style[0], empty_style[0])
        page.get_by_role("button", name="서비스 키 저장").click()
        expect(row).to_contain_text("저장됨")
        expect(row.locator("input")).to_have_value("")
        assert field_style(row.locator("input")) == saved_style
        expect(page.get_by_text("✓ 서비스 키를 저장했습니다")).to_be_visible()
        row.scroll_into_view_if_needed()
        page.screenshot(path=str(OUT / "service-keys.png"))
        page.get_by_role("button", name="계정 연결", exact=True).click()
        page.get_by_role("button", name="리뷰", exact=True).click()
        page.get_by_label("라운드 상한").fill("15")
        page.get_by_role("button", name="일반 및 알림", exact=True).click()
        page.get_by_role("button", name="리뷰", exact=True).click()
        assert page.get_by_label("라운드 상한").input_value() == "15"
        page.get_by_role("button", name="일반 및 알림", exact=True).click()
        sound = page.get_by_label("실측 프로그램 소리 끄기")
        times = page.locator(".settings-row").filter(has_text="검증 실패")
        last, upcoming = page.evaluate("[1800000000, 1800000180].map(t => new Date(t * 1000).toLocaleString())")
        expect(times).to_contain_text(f"마지막 검사 {last} · 다음 재검사 {upcoming}")
        assert page.locator(".general-settings").evaluate("""panel => {
            const parts = [...panel.querySelectorAll('.settings-part')].map(el => el.getBoundingClientRect())
            const controls = [...panel.querySelectorAll('select,button,input[type=number]')]
            const left = controls.map(el => el.getBoundingClientRect().left)
            return parts.length === 5 && parts.every((r,i) => !i || r.top - parts[i-1].bottom >= 16)
                && Math.max(...left) - Math.min(...left) <= 1
                && controls.every(el => el.offsetHeight >= 40)
        }""")
        assert not sound.is_checked()   # the owner hears the measured program until they turn it off
        sound.check()
        page.get_by_role("button", name="변경 사항 저장").click()
        page.wait_for_function("[...document.querySelectorAll('button')].some(b => b.textContent === '변경 사항 저장' && b.disabled)")
        assert loop["rounds"] == 15 and ("measure/settings", {"muted": True}) in writes, writes
        limit = page.get_by_label("Codex 최대 동시 실행 수")
        limit.fill("0")
        expect(limit).to_have_value("0")
        limit.fill("")
        save = page.get_by_role("button", name="변경 사항 저장")
        save.click()
        expect(page.get_by_role("alert").filter(has_text="Codex 동시 실행 수")).to_be_visible()
        assert not any(path == "astra-guard/settings" for path, _ in writes)
        limit.fill("2")
        save.click()
        expect(save).to_be_disabled()
        assert any(p == "astra-guard/settings" and b["max_codex_concurrent"] == 2 for p, b in writes)
        for category in ("계정 및 PC 준비", "일반 및 알림", "프로젝트 연결", "질문 · 분류 모델", "리뷰", "휴대폰 연결"):
            page.get_by_role("button", name=category, exact=True).click()
            assert not page.get_by_role("dialog", name="설정", exact=True).count()
            if category == "질문 · 분류 모델":
                picker = page.get_by_label("사용할 모델", exact=True)
                expect(picker).to_have_value("jev-1.14.0")
                picker.select_option("gemini-decision-2")
                page.get_by_role("button", name="변경 사항 저장").click()
                expect(page.get_by_role("button", name="변경 사항 저장")).to_be_disabled()
                assert any(p == "jev/settings" and b["model"] == "gemini-decision-2" for p, b in writes)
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
        page.get_by_role("button", name="프로젝트 추가", exact=True).wait_for()
        blank = False
        page.set_viewport_size({"width": 1040, "height": 760})
        context.add_init_script("""window.__fixtureAvailable = false;
          window.__fixtureError = new URLSearchParams(location.search).has('offline'); window.__fixtureDownloadError = true;
          window.__fixtureVersion = '0.1.7'; window.__fixtureChecks = 0;
          const callbacks = new Map(), listeners = new Map(); let callbackId = 0;
          window.__fixtureEmitPrepared = () => {
            window.__preparedEvents = (window.__preparedEvents ?? 0) + 1;
            for(const [id,event] of listeners) if(event==='package-prepared') callbacks.get(id)?.({event,id,payload:null});
          };
          window.__TAURI_EVENT_PLUGIN_INTERNALS__ = {unregisterListener:(_event,id)=>listeners.delete(id)};
          window.__TAURI_INTERNALS__ = {metadata:{currentWindow:{label:'updates'},currentWebview:{label:'updates'}},
            transformCallback:(fn)=>{callbacks.set(++callbackId,fn); return callbackId},
            unregisterCallback:(id)=>callbacks.delete(id), invoke:async (command,args)=> {
              (window.__updateCalls ??= []).push({command,args});
              if(command==='plugin:event|listen') {
                if(args.event==='package-prepared' && new URLSearchParams(location.search).has('hold-listener'))
                  await new Promise(resolve => window.__resolvePreparedListener = resolve);
                listeners.set(args.handler,args.event); return args.handler;
              }
              if(command==='plugin:event|unlisten') { listeners.delete(args.eventId); return null; }
              if(command==='package_update') {
                const id = ++window.__fixtureChecks;
                const value = {packaged:true,current:'0.1.6',version:window.__fixtureAvailable?window.__fixtureVersion:'0.1.6',available:window.__fixtureAvailable,
                  releases:[null,{version:{},notes:'invalid'}, {version:'0.1.7',notes:'계정 상태와 새 창 개선',date:{}},{version:'0.1.6',notes:'설정과 온보딩 개선'}]};
                const failed = window.__fixtureHoldChecks
                  ? await new Promise(resolve => (window.__pendingChecks ??= []).push({id,resolve}))
                  : window.__fixtureError;
                if(failed) throw Error('fixture network failure');
                return value;
              }
              if(command==='package_prepared') {
                const value = (await window.__fixtureNativeState()).prepared;
                if(new URLSearchParams(location.search).has('hold-prepared') && !window.__resolvePrepared) {
                  await new Promise(resolve => window.__resolvePrepared = resolve);
                }
                return value;
              }
              if(command==='package_prepare' || command==='package_install') {
                if(command==='package_prepare') {
                  await window.__fixtureStartPrepare(args.version);
                  if(window.__fixtureHoldPrepare) await new Promise(resolve => window.__resolveDownload = resolve);
                }
                if(command==='package_prepare' && window.__fixtureDownloadError) {
                  await window.__fixtureFailPrepare(); throw Error('fixture signature failure');
                }
                let failure;
                try { await window.__fixtureUpdateAction(command,args.version); } catch(err) { failure = err; }
                if(command==='package_install' && window.__fixtureHoldInstall)
                  await new Promise(resolve => window.__resolveInstall = resolve);
                if(failure) throw failure;
                (window.__updateActions ??= []).push(command);
                window.__fixtureEmitPrepared();
                if(command==='package_install' && window.__fixtureInstallError) throw Error('fixture consumed refusal');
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
        assert page.evaluate("async () => (await window.__fixtureNativeState()).actions") == ["package_prepare"]
        page.close()
        page = page_of(context, errors)
        page.goto(origin + "/?page=updates&offline=1")
        install = page.get_by_role("button", name="업데이트 설치", exact=True)
        download = page.get_by_role("button", name="업데이트 다운로드", exact=True)
        check = page.get_by_role("button", name="업데이트 확인", exact=True)
        page.get_by_role("alert").filter(has_text="fixture network failure").wait_for()
        expect(install).to_be_visible()
        expect(install).to_be_enabled()
        expect(page.get_by_role("status").filter(has_text="서명 확인을 마친 0.1.7")).to_be_visible()
        assert native["actions"] == ["package_prepare"]
        update_observations.append({"reopenedOffline": True, "preparedVersion": native["prepared"],
                                    "installEnabled": install.is_enabled(), "prepareCalls": native["actions"].count("package_prepare")})
        page.evaluate("window.__fixtureAvailable = true")
        for manual_fails in (False, True):
            for hourly_fails in (False, True):
                for order in ("manual-first", "hourly-first"):
                    before = page.evaluate("window.__fixtureChecks")
                    page.evaluate("window.__fixtureHoldChecks = true; window.__fixtureVersion = '0.1.8'; window.__pendingChecks = []")
                    check.click()
                    page.wait_for_function("window.__pendingChecks.length === 1")
                    page.evaluate("window.__fixtureVersion = '0.1.9'")
                    page.clock.fast_forward(3_600_001)
                    page.wait_for_function("window.__pendingChecks.length === 2")
                    completions = [(before + 1, manual_fails), (before + 2, hourly_fails)]
                    if order == "hourly-first":
                        completions.reverse()
                    for ticket, fails in completions:
                        page.evaluate("({ticket,fails}) => window.__pendingChecks.find(p => p.id === ticket).resolve(fails)",
                                      {"ticket": ticket, "fails": fails})
                    expect(check).to_be_enabled()
                    expect(install).to_be_enabled()
                    if hourly_fails:
                        expect(page.get_by_role("alert").filter(has_text="fixture network failure")).to_be_visible()
                    else:
                        expect(page.get_by_role("alert")).to_have_count(0)
                        expect(page.locator(".preferences-header")).to_contain_text("게시 버전 0.1.9")
                    update_observations.append({"overlap": order, "manualFails": manual_fails,
                                                "hourlyFails": hourly_fails, "checkEnabled": check.is_enabled(),
                                                "installEnabled": install.is_enabled(), "preparedVersion": native["prepared"]})
                    page.evaluate("window.__fixtureHoldChecks = false")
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
            assert page.evaluate("async () => (await window.__fixtureNativeState()).actions") == ["package_prepare"]
            update_observations.append({"trigger": trigger, "discoveryErrorVisible": True,
                                        "installVisible": install.is_visible(), "installEnabled": install.is_enabled(),
                                        "prepareCalls": native["actions"].count("package_prepare")})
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
        assert page.evaluate("async () => (await window.__fixtureNativeState()).actions") == ["package_prepare"]
        page.once("dialog", lambda dialog: dialog.accept())
        install.click()
        wait_for_install(page)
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
        page.close()
        page = page_of(context, errors)
        page.goto(origin + "/?page=updates&offline=1")
        page.get_by_role("alert").filter(has_text="fixture network failure").wait_for()
        expect(page.get_by_role("button", name="업데이트 설치", exact=True)).to_have_count(0)
        assert native["prepared"] is None
        update_observations.append({"reopenedAfterConsumption": True, "installVisible": False})
        for phase in ("prepare", "install", "failed-prepare"):
            page.evaluate("window.__fixtureError = false; window.__fixtureAvailable = true; window.__fixtureDownloadError = false")
            page.get_by_role("button", name="업데이트 확인", exact=True).click()
            baseline_download = page.get_by_role("button", name="업데이트 다운로드", exact=True)
            baseline_download.click()
            page.get_by_role("button", name="업데이트 설치", exact=True).wait_for()
            assert native["prepared"] == "0.1.7"
            page.close()
            page = page_of(context, errors)
            page.goto(origin + "/?page=updates&hold-prepared=1")
            page.wait_for_function("typeof window.__resolvePrepared === 'function'")
            page.evaluate("window.__fixtureAvailable = true; window.__fixtureDownloadError = false; window.__fixtureVersion = '0.1.8'")
            if phase == "failed-prepare":
                page.evaluate("window.__fixtureDownloadError = true")
            page.get_by_role("button", name="업데이트 확인", exact=True).click()
            page.get_by_role("button", name="업데이트 다운로드", exact=True).click()
            newer_install = page.get_by_role("button", name="업데이트 설치", exact=True)
            expect(newer_install).to_be_enabled()
            expected = "0.1.7" if phase == "failed-prepare" else "0.1.8"
            if phase == "failed-prepare":
                page.get_by_role("alert").filter(has_text="fixture signature failure").wait_for()
            expect(page.get_by_role("status").filter(has_text=f"서명 확인을 마친 {expected}")).to_be_visible()
            if phase == "install":
                page.once("dialog", lambda dialog: dialog.accept())
                newer_install.click()
                wait_for_install(page)
            page.evaluate("window.__resolvePrepared()")
            page.clock.run_for(50)
            if phase != "install":
                expect(page.get_by_role("status").filter(has_text=f"서명 확인을 마친 {expected}")).to_be_visible()
                page.once("dialog", lambda dialog: dialog.accept())
                newer_install.click()
                wait_for_install(page)
            expect(newer_install).to_have_count(0)
            update_observations.append({"latePreparedReplyAfter": phase, "staleVersion": "0.1.7",
                                        "preparedAfterAttempt": expected, "staleReplyIgnored": True})
            page.close()
            page = page_of(context, errors)
            page.goto(origin + "/?page=updates&offline=1")
            page.get_by_role("alert").filter(has_text="fixture network failure").wait_for()
        for ordering in ("after-snapshot", "during-subscription"):
            native["prepared"] = None
            page.close()
            page = page_of(context, errors)
            page.goto(origin + "/?page=updates")
            page.evaluate("window.__fixtureAvailable = true; window.__fixtureDownloadError = false; window.__fixtureHoldPrepare = true")
            page.get_by_role("button", name="업데이트 확인", exact=True).click()
            before = native["prepareCalls"]
            page.get_by_role("button", name="업데이트 다운로드", exact=True).click()
            page.wait_for_function("typeof window.__resolveDownload === 'function'")
            assert native["pending"] == "0.1.7" and native["prepared"] is None
            page.close()
            page = page_of(context, errors)
            suffix = "&hold-listener=1" if ordering == "during-subscription" else ""
            page.goto(origin + "/?page=updates&offline=1" + suffix)
            page.get_by_role("alert").filter(has_text="fixture network failure").wait_for()
            if ordering == "during-subscription":
                page.wait_for_function("typeof window.__resolvePreparedListener === 'function'")
            else:
                page.wait_for_function("window.__updateCalls.some(c => c.command === 'package_prepared')")
            expect(page.get_by_role("button", name="업데이트 설치", exact=True)).to_have_count(0)
            update_action("package_prepare", native["pending"])
            page.evaluate("window.__fixtureEmitPrepared()")
            if ordering == "during-subscription":
                page.evaluate("window.__resolvePreparedListener()")
            expect(page.get_by_role("button", name="업데이트 설치", exact=True)).to_be_enabled()
            expect(page.get_by_role("status").filter(has_text="서명 확인을 마친 0.1.7")).to_be_visible()
            assert native["prepareCalls"] == before + 1
            update_observations.append({"verificationAcrossReopen": ordering, "preparedVersion": native["prepared"],
                                        "discoveryOffline": True, "additionalDownloads": 0, "installEnabled": True})
        page.evaluate("window.__fixtureError = false; window.__fixtureAvailable = true; window.__fixtureVersion = '0.1.8'")
        page.get_by_role("button", name="업데이트 확인", exact=True).click()
        replacement = page.get_by_role("button", name="새 버전 0.1.8 다운로드", exact=True)
        expect(replacement).to_be_enabled()
        expect(page.get_by_role("button", name="업데이트 설치", exact=True)).to_be_enabled()
        page.evaluate("window.__fixtureDownloadError = true")
        replacement.click()
        page.get_by_role("alert").filter(has_text="fixture signature failure").wait_for()
        assert native["prepared"] == "0.1.7"
        expect(page.get_by_role("button", name="업데이트 설치", exact=True)).to_be_enabled()
        expect(page.get_by_role("status").filter(has_text="서명 확인을 마친 0.1.7")).to_be_visible()
        page.evaluate("window.__fixtureDownloadError = false")
        replacement.click()
        expect(page.get_by_role("status").filter(has_text="서명 확인을 마친 0.1.8")).to_be_visible()
        expect(replacement).to_have_count(0)
        assert native["prepared"] == "0.1.8"
        page.once("dialog", lambda dialog: dialog.dismiss())
        with page.expect_event("dialog") as prompt:
            page.get_by_role("button", name="업데이트 설치", exact=True).click()
        assert "0.1.8" in prompt.value.message and "도는 작업 1개" in prompt.value.message
        assert native["prepared"] == "0.1.8"
        page.once("dialog", lambda dialog: dialog.accept())
        page.get_by_role("button", name="업데이트 설치", exact=True).click()
        wait_for_install(page)
        assert page.evaluate("window.__updateCalls.filter(c => c.command === 'package_install').map(c => c.args.version)") == ["0.1.8"]
        update_observations.append({"replacementChoice": "0.1.8", "failedReplacementKept": "0.1.7",
                                    "retryPrepared": "0.1.8", "cancelKept": "0.1.8", "installedVersion": "0.1.8", "workContinued": True})
        for outcome in ("busy-retained", "replacement-finished", "stale-confirmation", "consumed-refusal"):
            page.close()
            page = page_of(context, errors)
            page.goto(origin + "/?page=updates")
            page.evaluate("window.__fixtureAvailable = true; window.__fixtureDownloadError = false")
            page.get_by_role("button", name="업데이트 확인", exact=True).click()
            page.get_by_role("button", name="업데이트 다운로드", exact=True).click()
            expect(page.get_by_role("button", name="업데이트 설치", exact=True)).to_be_enabled()
            page.evaluate("window.__fixtureVersion = '0.1.8'; window.__fixtureHoldPrepare = true")
            page.get_by_role("button", name="업데이트 확인", exact=True).click()
            page.get_by_role("button", name="새 버전 0.1.8 다운로드", exact=True).click()
            page.wait_for_function("typeof window.__resolveDownload === 'function'")
            assert native["pending"] == "0.1.8" and native["prepared"] == "0.1.7"
            prepares = native["prepareCalls"]
            page.close()
            page = page_of(context, errors)
            page.goto(origin + "/?page=updates&offline=1")
            install = page.get_by_role("button", name="업데이트 설치", exact=True)
            expect(install).to_be_enabled()
            expect(page.get_by_role("status").filter(has_text="서명 확인을 마친 0.1.7")).to_be_visible()
            checks = page.evaluate("window.__fixtureChecks")
            reads = page.evaluate("window.__updateCalls.filter(c => c.command === 'package_prepared').length")
            events = page.evaluate("window.__preparedEvents ?? 0")
            if outcome == "replacement-finished":
                page.evaluate("window.__fixtureHoldInstall = true")
            elif outcome == "consumed-refusal":
                fail_prepare()
                page.evaluate("window.__fixtureInstallError = true")
            def confirm(dialog):
                if outcome == "stale-confirmation":
                    update_action("package_prepare", native["pending"])
                dialog.accept()

            page.once("dialog", confirm)
            install.click()
            if outcome == "replacement-finished":
                page.wait_for_function("typeof window.__resolveInstall === 'function'")
                update_action("package_prepare", native["pending"])
                page.evaluate("window.__fixtureEmitPrepared()")
                expect(page.get_by_role("status").filter(has_text="서명 확인을 마친 0.1.8")).to_be_visible()
                reads = page.evaluate("window.__updateCalls.filter(c => c.command === 'package_prepared').length")
                page.evaluate("window.__fixtureHoldInstall = false; window.__resolveInstall()")
            message = {"consumed-refusal": "fixture consumed refusal", "stale-confirmation": "fixture version mismatch"}.get(outcome, "fixture busy refusal")
            page.get_by_role("alert").filter(has_text=message).wait_for()
            page.wait_for_function("before => window.__updateCalls.filter(c => c.command === 'package_prepared').length > before", arg=reads)
            if outcome == "consumed-refusal":
                expect(install).to_have_count(0)
                assert native["prepared"] is None
                expected = None
            else:
                expected = "0.1.8" if outcome in ("replacement-finished", "stale-confirmation") else "0.1.7"
                expect(install).to_be_enabled()
                expect(page.get_by_role("status").filter(has_text=f"서명 확인을 마친 {expected}")).to_be_visible()
                if outcome == "busy-retained":
                    assert native["pending"] == "0.1.8"
                    assert page.evaluate("window.__preparedEvents ?? 0") == events
                    fail_prepare()
                    expect(install).to_be_enabled()
                    assert native["prepared"] == "0.1.7"
                    assert page.evaluate("window.__preparedEvents ?? 0") == events
                page.once("dialog", lambda dialog: dialog.accept())
                install.click()
                wait_for_install(page)
                expect(install).to_have_count(0)
            assert page.evaluate("window.__updateCalls.filter(c => c.command === 'package_install').map(c => c.args.version)") == (
                ["0.1.7"] if expected is None else ["0.1.7", expected])
            expect(page.get_by_role("button", name="업데이트 확인", exact=True)).to_be_enabled()
            assert native["prepareCalls"] == prepares
            assert page.evaluate("window.__fixtureChecks") == checks
            update_observations.append({"installRefusal": outcome, "reconciledVersion": expected,
                                        "discoveryOffline": True, "additionalDownloads": 0,
                                        "retryConsumedExactVersion": expected, "cacheAfterScenario": native["prepared"]})
        assert not errors, errors
        page.context.tracing.stop(path=str(OUT / "preferences-trace.zip"))
        browser.close()
    (OUT / "measurements.json").write_text(json.dumps(measurements, indent=2) + "\n", encoding="utf-8")
    (OUT / "update-observations.json").write_text(json.dumps(update_observations, indent=2) + "\n", encoding="utf-8")
    print("PASS: settings, four install-refusal outcomes, verification across reopening, replacement retry, overlapping checks, late replies and exact-version confirmation")


if __name__ == "__main__":
    main()
