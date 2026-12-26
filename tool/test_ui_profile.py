"""Regression coverage for shared app initialization and bounded UI block repairs."""

import json
import os
import threading
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from main import refactor, ui_actions, ui_candidates, ui_capture, ui_critic, ui_improve as ui
from main import ui_live, ui_mockups, ui_sessions

GOOD = {"command": "start", "routes": [{"name": "Home", "path": "/"}]}


def test_surface_and_state_contract_roundtrip():
    base = dict(name="Reader", path="/read", surface="standalone")
    state = dict(base, name="Contents", ready="openContents()", state_of="Reader")
    routes = [base, state, dict(name="Layer", path="/layer", surface="passive")]
    assert ui.profile_shape(ui.Profile(**{**GOOD, "routes": routes}).model_dump())["routes"] == routes
    for change in (dict(state_of="Missing"), dict(state_of="Contents"), dict(surface="app"),
                   dict(size=[500, 400]), dict(surface="unknown")):
        with pytest.raises(ValueError):
            ui.profile_shape({**GOOD, "routes": [base, {**state, **change}]})


@pytest.mark.parametrize("command", [
    "node ../../other/node_modules/tool/bin/start.js", r'cd frontend; node --config="..\..\some dir\cfg"',
    "npm --prefix web run dev; node ../outside", "Push-Location web; Pop-Location; node '../other/app.js'",
])
def test_command_paths_stay_inside_worktree(command):
    with pytest.raises(ValueError) as error:
        ui.profile_shape({**GOOD, "command": command, "backend": {"command": command}})
    assert str(error.value).count("워크트리 밖 경로") == 2


@pytest.mark.skipif(os.name != "nt", reason="PowerShell gate")
def test_command_collects_path_and_executable_errors():
    with pytest.raises(ValueError) as error:
        ui.profile_shape({**GOOD, "command": "& $cmd ../outside/tool.js"})
    assert "워크트리 밖 경로" in str(error.value) and "literal executable" in str(error.value)


@pytest.mark.parametrize("option", ["-Path", "-LiteralPath"])
def test_set_location_with_equals_tracks_directory(option):
    command = f"Set-Location {option}=frontend; node ../shared/tool.js"
    assert ui.profile_shape({**GOOD, "command": command})["command"] == command
    with pytest.raises(ValueError, match="워크트리 밖 경로"):
        ui.profile_shape({**GOOD, "command": command.replace("../", "../../")})


@pytest.mark.parametrize("command", [
    "pnpm --dir frontend dev -- --config ../shared/config.js",
    "pnpm -C frontend dev -- --config ../shared/config.js",
    "sl frontend; node ../shared/tool.js", "chdir frontend; node ../shared/tool.js",
    "Set-Location -Path:frontend; node ../shared/tool.js",
])
def test_package_and_shell_directories(command):
    assert ui.profile_shape({**GOOD, "command": command})["command"] == command
    with pytest.raises(ValueError, match="워크트리 밖 경로"):
        ui.profile_shape({**GOOD, "command": command.replace("../", "../../")})


@pytest.mark.parametrize("command", [
    "Set-Location -Path:../../other; npm run dev", "sl -LiteralPath:../other; npm run dev",
    '$env:NODE_OPTIONS="--require=../../outside.js"; npm run dev',
    'node "$PSScriptRoot/../outside.js"', 'node "$env:PWD/../outside.js"',
    "pnpm -C frontend dev; node ../outside.js", "node -c frontend ../outside.js", "node pnpm -C frontend ../outside.js",
])
def test_nested_command_paths_cannot_escape(command):
    with pytest.raises(ValueError, match="워크트리 밖 경로"):
        ui.profile_shape({**GOOD, "command": command})


def test_integrated_launcher_and_monorepo_paths():
    for token in ("0.0.0.0", "integrated launcher", "outside the worktree", "--host 127.0.0.1"):
        assert token in ui.PROFILE_PROMPT
    for command in ("Set-Location frontend; node ../shared/tool.js", "npm --prefix web run dev -- --config=../cfg"):
        assert ui.profile_shape({**GOOD, "command": command})["command"] == command


def test_profile_reports_every_length_and_line_violation():
    with pytest.raises(ValueError) as error:
        ui.profile_shape({"command": "x" * 2200 + "\n", "setup": "y" * 9120,
                          "routes": [{"name": f"Gallery{i}", "path": f"/{i}", "ready": "x" * (4512 + i)}
                                     for i in range(3)]})
    lines = str(error.value).splitlines()
    assert len(lines) == 6
    assert "2201" in lines[0] and "800" in lines[0] and "개행" in lines[1]
    assert "9120" in lines[2] and "8000" in lines[2]
    for i, line in enumerate(lines[3:]):
        assert all(part in line for part in (f"Gallery{i}", "ready", str(4512 + i), "4000"))


def test_legacy_ready_and_longer_per_screen_scripts():
    routes = [{"name": "Home", "path": "/", "ready": None}, {"name": "Panel", "path": "/", "ready": "x" * 2698}]
    profile = ui.profile_shape({"command": "c" * 397, "routes": routes, "note": None})
    assert profile["routes"][0] == GOOD["routes"][0]
    assert profile["routes"][1] == routes[1]
    assert profile["note"] == "" and "setup" not in profile


def test_prompt_contracts_and_saved_profile_round_trip():
    for key, limit in ui.PROFILE_LIMITS.items():
        assert f"`{key}`" in ui.PROFILE_PROMPT and str(limit) in ui.PROFILE_PROMPT.replace(",", " ").replace(".", " ").split()
    for text in (f"1 to {ui.MAX_ROUTES}", "--host 127.0.0.1", "once per app start", "[160..3840, 32..2160]",
                 "$ui.sleep", "$ui.waitFor", "$ui.json", "$ui.byText", "$ui.clickText", "$ui.setValue"):
        assert text in ui.PROFILE_PROMPT
    for script in ("", "await init()"):
        saved = ui.profile_shape({**GOOD, "setup": script})
        assert ("setup" in saved) == bool(script)
        assert ui.profile_shape(ui.Profile(**saved).model_dump()) == saved
    prompt = ui_critic.critique_text([], [], {})
    for key, limit in {"label": ui.LABEL, "why": ui_critic.WHY, "what": ui_critic.DETAIL,
                       "fix": ui_critic.DETAIL, "do": ui_actions.DO}.items():
        assert f"`{key}` {limit}" in prompt


def test_helpers_in_real_pages_and_setup_diagnostics(monkeypatch):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        page.set_content("<button onclick='window.hit=true'> Go </button><input><textarea></textarea>"
                         "<select><option>x</option></select>")
        page.route("**/*", lambda route: route.fulfill(status=int(route.request.url.split("/")[-1]),
                                                      headers={"Access-Control-Allow-Origin": "*"}))
        ui.readied(page, {"name": "Home", "ready": """
          const wait = 1, json = 2, sleep = 3;
          let n = 0, events = 0;
          await $ui.sleep(1);
          await $ui.waitFor(async () => {if (!n++) throw Error(); return true}, 1000, 1);
          await $ui.clickText('button', 'Go');
          if (!window.hit || !Object.isFrozen($ui)) throw Error('click');
          for (const event of ['input','change']) document.addEventListener(event, () => events++);
          for (const el of document.querySelectorAll('input, textarea, select')) {
            Object.defineProperty(el, 'value', {set() {throw Error('own setter')}});
            $ui.setValue(el, 'x');
          }
          if (events !== 6) throw Error('events');
          for (const status of [200, 201, 204, 205]) {
            if (await $ui.json('https://example.test/' + status) !== null) throw Error('json');
          }
        """})
        with pytest.raises(refactor.Stop) as error:
            ui.readied(page, {"name": "Home", "ready": "await $ui.waitFor(() => false, 20)"})
        assert "timed out" in error.value.detail
        page.close()

        def new_page():
            root = browser.new_page()
            root.route("**/*", lambda r: r.fulfill(status=403, body="denied token=secret")
                       if r.request.url.endswith("/api") else r.fulfill(content_type="text/html", body="<p>ok</p>"))
            return root

        source = SimpleNamespace(new_page=new_page)
        ui_capture.setup_app(source, "http://app.test", "await $ui.waitFor(() => $ui.byText('p','ok'))")
        with pytest.raises(ValueError) as failed:
            ui_capture.setup_app(source, "http://app.test", "console.error('context'); await $ui.json('/api')")
        assert all(word in str(failed.value) for word in ("403", "/api", "denied", "context"))
        assert "secret" not in str(failed.value)
        monkeypatch.setattr(ui_capture, "SETUP_MS", 100)
        with pytest.raises(ValueError):
            ui_capture.setup_app(source, "http://app.test", "await new Promise(() => {})")
        halt = Mock()
        halt.is_set.side_effect = [False, True]
        with pytest.raises(refactor.Stop) as cancelled:
            ui_capture.setup_app(source, "http://app.test", "await new Promise(() => {})", halt)
        assert cancelled.value.reason == "cancelled"
        assert not browser.contexts
        browser.close()


@pytest.mark.parametrize("failure", [None, ValueError("setup failed")])
def test_launch_runs_setup_once_after_seed(monkeypatch, tmp_path, failure):
    import playwright.sync_api

    worker = SimpleNamespace(halt=threading.Event())
    browser = Mock()
    monkeypatch.setattr(playwright.sync_api, "sync_playwright", lambda: nullcontext(Mock()))
    monkeypatch.setattr(ui.ui_scan, "browser", lambda _: browser)
    monkeypatch.setattr(ui.ui_scan, "served", lambda *args: nullcontext("url"))
    calls = Mock()
    calls.setup.side_effect = failure
    monkeypatch.setattr(ui.oneshot_look, "seeded", calls.seed)
    monkeypatch.setattr(ui_capture, "setup_app", calls.setup)
    with pytest.raises(refactor.Stop) if failure else nullcontext() as stop:
        with ui.launched(worker, tmp_path, {**GOOD, "seed": "s.json", "setup": "init()"}) as pair:
            assert pair == (browser, "url")
    assert [c[0] for c in calls.mock_calls] == ["seed", "setup"]
    calls.setup.assert_called_once_with(browser, "url", "init()", halt=worker.halt)
    if failure:
        assert stop.value.reason == "app" and "setup failed" in stop.value.detail
    browser.close.assert_called_once()


def block(value):
    return "```ui-profile\n" + json.dumps(value) + "\n```"


def ask(monkeypatch, tmp_path, replies):
    turn = Mock(side_effect=replies)
    monkeypatch.setattr(refactor, "turn", turn)
    result = ui.asked(SimpleNamespace(), {"role": {"model": "deepseek-flash", "effort": "max"}},
                      "profile", "request", "ui-profile", ui.profile_shape, where=tmp_path)
    assert result == ui.profile_shape(GOOD)
    assert all(c.kwargs["effort"] == "low" for c in turn.call_args_list[1:])
    return turn


@pytest.mark.parametrize("first", ["missing", "```ui-profile\nbroken\n```"])
def test_repair_missing_fence_or_bad_json(monkeypatch, tmp_path, first):
    turn = ask(monkeypatch, tmp_path, [first, block(GOOD)])
    assert first in turn.call_args.args[2]


def test_other_stops_are_never_repaired(monkeypatch, tmp_path):
    with pytest.raises(refactor.Stop) as stop:
        ask(monkeypatch, tmp_path, [refactor.Stop("cancelled")])
    assert stop.value.reason == "cancelled"
    refactor.turn.assert_called_once()


def test_missing_tag_preserves_schema_and_quotes_unrelated_fences(monkeypatch, tmp_path):
    said = "```json\n{}\n```"
    turn = ask(monkeypatch, tmp_path, [said, block(GOOD)])
    prompt = turn.call_args.args[2]
    assert prompt.startswith("request\n") and "`ui-profile`" in prompt
    assert f"\n````\n{said}\n````\n" in prompt


def test_setup_survives_empty_data_alert_while_ready_still_stops():
    from playwright.sync_api import sync_playwright

    html = """<div role="alert">Empty data</div>
    <script>const req = new XMLHttpRequest(); req.open('GET', '/data', false); req.send();</script>"""
    with sync_playwright() as p:
        browser = p.chromium.launch()

        def new_page():
            page = browser.new_page()
            page.route("**/*", lambda r: r.fulfill(status=404) if r.request.url.endswith("/data")
                       else r.fulfill(content_type="text/html", body=html))
            return page

        url = "http://app.test"
        ui_capture.setup_app(SimpleNamespace(new_page=new_page), url, "await $ui.sleep(250)")
        page = new_page()
        pending, failures = ui_capture._watch(page, url, [])
        page.goto(url)
        assert failures and "404" in failures[0]
        with pytest.raises(refactor.Stop) as stopped:
            ui.readied(page, {"name": "Home", "ready": "await $ui.sleep(1000)"}, pending=pending, failures=failures)
        assert "Empty data" in stopped.value.detail
        browser.close()


def test_host_mockup_has_helpers(tmp_path):
    from playwright.sync_api import sync_playwright

    path = tmp_path / "popup.html"
    path.write_text("<script>window.report = value => document.body.textContent = value</script>", encoding="utf-8")
    with sync_playwright() as p:
        browser = p.chromium.launch()
        with ui_mockups._loaded(browser, {"ready": "await $ui.sleep(1); window.report('OK')"}, path, 800, 64) as (page, _):
            assert page.inner_text("body") == "OK"
        browser.close()


@pytest.mark.parametrize("failure", [None, ValueError("failed setup")])
def test_live_setup_runs_once_before_framing(monkeypatch, tmp_path, failure):
    calls, browser, stop = Mock(), Mock(), Mock()
    stop.is_set.return_value = False
    stop.wait.return_value = True
    calls.setup.side_effect = failure
    monkeypatch.setattr(ui_candidates, "place", lambda *args: tmp_path)
    monkeypatch.setattr(ui_candidates, "checkout", Mock())
    monkeypatch.setattr(ui_candidates, "screens_of", lambda run: GOOD["routes"])
    monkeypatch.setattr(ui, "load", Mock(return_value=None))
    monkeypatch.setattr(ui_live.ui_scan, "application", lambda *args: nullcontext("origin"))
    monkeypatch.setattr(ui_live, "Relay", lambda origin: Mock(origin="relay"))
    monkeypatch.setattr(ui_live, "framed", calls.framed)
    monkeypatch.setattr(ui_live.ui_browser, "run", lambda fn: fn(browser))
    monkeypatch.setattr(ui_live.oneshot_look, "seeded", calls.seed)
    monkeypatch.setattr(ui_capture, "setup_app", calls.setup)
    entry = {"stop": stop, "parent": "app"}
    ui_live.served(entry, tmp_path, {"id": "r", "profile": {**GOOD, "seed": "data.json", "setup": "init()"}}, {"id": 1})
    calls.setup.assert_called_once_with(browser, "origin", "init()", halt=stop)
    assert [c[0] for c in calls.mock_calls] == (["seed", "setup"] if failure else ["seed", "setup", "framed"])
    assert entry["state"] == ("failed" if failure else "ready")


def test_cancelled_live_setup_skips_browser_start(monkeypatch):
    stop = threading.Event()
    stop.set()
    run = Mock()
    monkeypatch.setattr(ui_live.ui_browser, "run", run)
    ui_live._setup("origin", "init()", stop)
    run.assert_not_called()


@pytest.mark.parametrize("failure", [RuntimeError, OSError])
def test_offline_effort_lookup_keeps_saved_role(monkeypatch, failure):
    monkeypatch.setattr(ui_sessions.channels, "efforts_of", Mock(side_effect=failure("offline")))
    assert ui_sessions.refine_effort({"model": "codex:custom", "effort": "high"}) == "high"


def test_unsupported_medium_keeps_supported_base_for_multiple_screens(monkeypatch):
    monkeypatch.setattr(ui_sessions.channels, "efforts_of", lambda model: {"", "minimal", "high"})
    assert ui_sessions.refine_effort({"model": "codex:custom", "effort": "high"}, multi_screen=True) == "high"


def test_effort_falls_back_to_supported_model_level(monkeypatch):
    monkeypatch.setattr(ui_sessions.channels, "efforts_of", lambda model: {"medium", "high"})
    assert ui_sessions.refine_effort({"model": "codex:custom", "effort": "high"}) == "medium"


def test_parsing_progress_allows_repair_of_multiple_schema_errors(monkeypatch, tmp_path):
    turn = ask(monkeypatch, tmp_path, ["```ui-profile\n{bad json}\n```", block({}), block(GOOD)])
    assert turn.call_count == 3
    reason = turn.call_args.args[2].split("The refused block")[0]
    assert "`command`" in reason and "`routes`" in reason


def test_length_refusal_reports_actual_and_allowed_counts():
    with pytest.raises(ValueError) as error:
        ui._text("x" * 809, "why", 800)
    assert str(error.value) == "`why` 는 809자다 (800자 이하로 줄여라)"


@pytest.mark.parametrize("name", ["", None])
def test_invalid_name_uses_only_route_number(name):
    with pytest.raises(ValueError) as error:
        ui.profile_shape({"command": "start", "routes": [{"name": name, "path": "bad"}]})
    assert "1번째 화면의 `path`" in str(error.value)


def test_second_repair_only_after_progress(monkeypatch, tmp_path):
    turn = ask(monkeypatch, tmp_path, [block({}), block({"command": "start"}), block(GOOD)])
    assert turn.call_count == 3
    for replies in ([block({})] * 2, [block({"setup": 1}), block({}), block({"command": "start"})]):
        with pytest.raises(refactor.Stop) as stop:
            ask(monkeypatch, tmp_path, replies)
        assert stop.value.reason == "format" and "routes" in stop.value.detail
        assert refactor.turn.call_count == len(replies)


@pytest.mark.parametrize(("validator", "args", "fields"), [
    (ui_actions.marks_shape, ({"1": "bad", "3": []}, [{"id": 1}, {"id": 2}]), ["marks.1", "marks.2", "marks.3"]),
    (ui_actions.actions_shape, ([{}, {}], "A", [], 1), ["[1].do", "[1].keys", "[2].do", "[2].keys"]),
    (ui_actions.folded_shape, ([{}, {}], {}), ["[1].action", "[1].opener", "[2].action", "[2].opener"]),
    (ui_candidates.candidate_shape, ({"answers": [0, 2], "folded": [{}]}, 1, {}),
     ["summary", "label", "answers[1]", "answers[2]", "opener", "action"]),
    (ui_critic.critique_shape, ({"composition": [{"screen": "A", "actions": [{}]}], "findings": [{}, {}]},
                                {"A": [], "B": []}), ["A.wrong", "A.label", "A.why", "B", "keys", "do", "1.what", "2.fix"]),
])
def test_nested_refusals(validator, args, fields):
    with pytest.raises(ValueError) as error:
        validator(*args)
    assert all(field in str(error.value) for field in fields)
