"""Focused checks for local refinement and reusable sessions."""

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from main import refactor, ui_browser, ui_candidates, ui_improve, ui_mockups, ui_sessions, ui_variants


def test_scope_keeps_legacy_and_pinned_requests():
    screens = [{"name": "Home"}, {"name": "Other"}]
    assert ui_mockups.selected(screens, {"request": {"text": "old"}}) == screens
    assert ui_mockups.selected(screens, {"request": {"screen": "Home", "text": "new"}}) == screens[:1]
    assert ui_mockups.selected(screens, {"request": {"pins": [{"screen": "Other"}], "text": "new"}}) == screens[1:]
    assert ui_mockups.selected(screens, {"request": {"scope": "all", "screen": "Home"}}) == screens


def test_patch_whitespace_and_ambiguity():
    patch = [{"target": "<div>\ntext\n</div>", "replacement": "<div>new</div>"}]
    assert ui_mockups.apply_patch("<div>  \r\ntext \r\n</div>\r\n", patch, "Home") == "<div>new</div>\r\n"
    with pytest.raises(ValueError):
        ui_mockups.apply_patch("<div> \ntext \n</div>\n<div> \ntext \n</div>", patch, "Home")


def test_effort_and_delta_prompt():
    assert ui_sessions.refine_effort({"model": "opus", "effort": "high"}) == "low"
    assert ui_sessions.refine_effort({"model": "opus", "effort": "high"}, deep=True) == "high"
    assert ui_sessions.refine_effort({"model": "agy:model", "effort": "high"}) == ""
    assert ui_sessions.refine_effort({"model": "deepseek-flash", "effort": "high"}, multi_screen=True) == "high"
    slot = {"screens": {}}
    text = "Current screen `Home`:\n```html\n<html>hello</html>\n```"
    first, hashes = ui_sessions.prompt(slot, text, False)
    slot["screens"] = hashes
    second, _ = ui_sessions.prompt(slot, text, True)
    assert first == text and "<html>" not in second
    assert ui_sessions.prompt(slot, text.replace("hello", "changed"), True)[0].endswith("```")


def test_pool_never_shares_busy_session_and_invalidation_closes_it():
    class Chat:
        alive = True
        closed = False

        def close(self):
            self.closed = True
            self.alive = False

    ui_sessions.close_all()
    key = ("repo", "run", 1, "model", "low", "system")
    first, warm = ui_sessions.acquire(key, Chat)
    assert not warm
    other, warm = ui_sessions.acquire(key, Chat)
    assert not warm and other["chat"] is not first["chat"]
    ui_sessions.release(key, other, {}, True)
    assert other["chat"].closed
    ui_sessions.release(key, first, {"Home": "hash"}, True)
    same, warm = ui_sessions.acquire(key, Chat)
    assert warm and same is first and same["screens"] == {"Home": "hash"}
    temporary, _ = ui_sessions.acquire(key, Chat)
    ui_sessions.invalidate("repo", "run", 1)
    assert first["chat"].closed and temporary["chat"].closed
    ui_sessions.release(key, same, {}, False)
    ui_sessions.release(key, temporary, {}, False)


def test_batch_keeps_valid_unique_results_for_fallback():
    screen = {"name": "Home", "findings": []}
    run = {"screens": [screen], "candidates": {"screens": ["Home"]}}
    values = [{"k": n, "label": "Label", "summary": "Changed", "answers": [], "folded": [],
               "patches": [{"target": "old", "replacement": value}]}
              for n, value in [(1, "first"), (2, "first"), (3, "third")]]
    said = "```ui-variants\n" + json.dumps(values) + "\n```"
    result = ui_variants.parse_batched_variants(said, "<html>old</html>", screen, run)
    assert [item["k"] for item in result] == [1, 3]


def test_disconnected_warm_session_retries_with_full_html(monkeypatch, tmp_path):
    class Chat:
        alive = True

        def __init__(self, *args, **kwargs):
            pass

        def close(self):
            self.alive = False

    prompts = []
    def turn(w, run, text, system, where, images, write, tools, effort, isolated, git_check, chat):
        prompts.append(text)
        if len(prompts) == 2:
            chat.alive = False
            raise refactor.Stop("host", "disconnected")
        return "ok"

    ui_sessions.close_all()
    monkeypatch.setattr(refactor, "ChatSession", Chat)
    monkeypatch.setattr(refactor, "_turn", turn)
    worker = SimpleNamespace(halt=threading.Event())
    run = {"role": {"model": "opus", "effort": "high"}}
    text = "Current screen `Home`:\n```html\n<html>hello</html>\n```"
    options = {"tools": "", "effort": "low", "isolated": True, "git_check": False, "session_key": ("r", "id", 1)}
    assert refactor.turn(worker, run, text, "system", tmp_path, **options) == "ok"
    assert refactor.turn(worker, run, text, "system", tmp_path, **options) == "ok"
    assert "<html>" in prompts[0] and "<html>" not in prompts[1] and "<html>" in prompts[2]
    ui_sessions.close_all()


def test_partial_batch_fills_missing_variants_in_parallel(monkeypatch, tmp_path):
    screen = {"name": "Home", "path": "/", "findings": []}
    run = {"role": {"model": "opus", "effort": "high"}, "screens": [screen],
           "candidates": {"screens": ["Home"], "identity": "identity"}}
    html = tmp_path / "home.html"
    html.write_text("<html>old</html>", encoding="utf-8")
    variant = {"element": {"tag": "p", "selector": "p", "text": "", "html": ""},
               "move": "quieter", "text": "", "screen": "Home", "items": []}
    item = {"id": 1, "state": "variants", "mockups": {"Home": str(html)}, "variants": variant}
    worker = SimpleNamespace(repo=tmp_path, rid="run", child=lambda run: object(), collect=lambda child: None)
    one = {"k": 1, "label": "One", "summary": "Changed", "answers": [],
           "patches": [{"target": "old", "replacement": "one"}]}
    monkeypatch.setattr(ui_improve, "folder_of", lambda repo, rid: tmp_path)
    monkeypatch.setattr(refactor, "turn", lambda *args, **kwargs: "```ui-variants\n" + json.dumps([one]) + "\n```")
    monkeypatch.setattr(ui_candidates, "put", lambda w, run, item, **changes: (run, {**item, **changes}))
    barrier = threading.Barrier(2)
    def generated(w, run, item, screens, task, path):
        barrier.wait(timeout=10)
        number = "two" if "style direction 2" in task else "three"
        return {"html": {"Home": f"<html>{number}</html>"}, "label": number, "summary": number, "answers": []}
    monkeypatch.setattr(ui_mockups, "generated", generated)
    _, result = ui_variants.mockup_variants(worker, run, item, tmp_path)
    assert [v["k"] for v in result["variants"]["items"]] == [1, 2, 3]


def test_browser_owned_by_one_worker_and_closed(monkeypatch):
    import playwright.sync_api

    ui_browser.close()
    events = []
    class Browser:
        def is_connected(self):
            return True

        def close(self):
            events.append(("close", threading.get_ident()))

    browser = Browser()
    class Playwright:
        chromium = SimpleNamespace(launch=lambda **kwargs: browser)

        def start(self):
            events.append(("start", threading.get_ident()))
            return self

        def stop(self):
            events.append(("stop", threading.get_ident()))

    monkeypatch.setattr(playwright.sync_api, "sync_playwright", Playwright)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: ui_browser.run(lambda b: (b, threading.get_ident())), range(2)))
    ui_browser.close()
    assert all(result[0] is browser and result[1] == events[0][1] for result in results)
    assert [event[0] for event in events] == ["start", "close", "stop"]


def test_browser_close_without_wait_returns_its_thread(monkeypatch):
    import playwright.sync_api

    ui_browser.close()
    entered, release = threading.Event(), threading.Event()
    browser = SimpleNamespace(is_connected=lambda: True, close=lambda: None)
    fake = SimpleNamespace(chromium=SimpleNamespace(launch=lambda **kwargs: browser), stop=lambda: None)
    monkeypatch.setattr(playwright.sync_api, "sync_playwright", lambda: SimpleNamespace(start=lambda: fake))
    def task(browser):
        entered.set()
        assert release.wait(10)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(ui_browser.run, task)
        try:
            assert entered.wait(10)
            thread = ui_browser.close(wait=False)
            assert thread.is_alive()
        finally:
            release.set()
        pending.result()
    thread.join(10)
    assert not thread.is_alive()
