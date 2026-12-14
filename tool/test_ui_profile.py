"""Regression coverage for shared app initialization and bounded UI block repairs."""

import json
import threading
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from main import refactor, ui_actions, ui_candidates, ui_capture, ui_critic, ui_improve as ui

GOOD = {"command": "start", "routes": [{"name": "Home", "path": "/"}]}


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
        page.route("**/*", lambda route: route.fulfill(status=204, headers={"Access-Control-Allow-Origin": "*"}))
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
          if (events !== 6 || await $ui.json('https://example.test/') !== null) throw Error('events or json');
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
