"""Focused checks for local refinement and reusable sessions."""

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from agent.chat_session import ChatSession

from main import refactor, ui_adopt, ui_browser, ui_candidates, ui_improve, ui_mockups, ui_sessions, ui_variants


def test_scope_keeps_legacy_and_pinned_requests():
    screens = [{"name": "Home"}, {"name": "Other"}]
    assert ui_mockups.selected(screens, {"request": {"text": "old"}}) == screens
    assert ui_mockups.selected(screens, {"request": {"screen": "Home", "text": "new"}}) == screens[:1]
    assert ui_mockups.selected(screens, {"request": {"pins": [{"screen": "Other"}], "text": "new"}}) == screens[1:]
    assert ui_mockups.selected(screens, {"request": {"scope": "all", "screen": "Home"}}) == screens
    assert ui_mockups.selected(screens, {"request": {"take": {"source": 2, "part": "x", "screen": "Other"}}}) == screens[1:]
    assert ui_mockups.selected(screens, {"request": {"take": {"source": 2, "part": "x"}, "screen": "Other"}}) == screens[1:]
    assert ui_mockups.selected(screens, {"request": {"take": {"source": 2, "part": "x"}}}) == screens
    assert ui_mockups.selected(screens, {"request": {"take": {"source": 2, "part": "x", "screen": "Other"}, "scope": "all"}}) == screens
    three = [{"name": "Settings"}, {"name": "Watch"}, {"name": "Library"}]
    assert ui_mockups.selected(three, {"request": {
        "pins": [{"screen": "Settings"}], "targets": [{"screen": "Watch"}], "scope": "current"}}) == three[:2]
    assert ui_mockups.selected(screens, {"request": {"screen": "Missing", "pins": [{"screen": ""}]}}) == screens[:1]
    assert ui_mockups.selected(screens, {"request": {"pins": [{"screen": "Missing"}]}}) == screens
    assert ui_mockups.selected(screens, {"request": {
        "take": {"source": 2, "part": "x", "screen": "Home"}, "pins": [{"screen": ""}], "screen": "Missing"}}) == screens[:1]


def test_patch_whitespace_and_ambiguity():
    patch = [{"target": "<div>\ntext\n</div>", "replacement": "<div>new</div>"}]
    assert ui_mockups.apply_patch("<div>  \r\ntext \r\n</div>\r\n", patch, "Home") == "<div>new</div>\r\n"
    with pytest.raises(ValueError):
        ui_mockups.apply_patch("<div> \ntext \n</div>\n<div> \ntext \n</div>", patch, "Home")


def test_stale_noop_between_real_patches():
    patches = [{"target": "old", "replacement": "new"},
               {"target": ".absent{}", "replacement": ".absent{}"},
               {"target": "new", "replacement": "final"}]
    assert ui_mockups.apply_patch("old", patches, "Home") == "final"
    patches[1]["replacement"] = ""
    with pytest.raises(ValueError, match="patch 2, found 0"):
        ui_mockups.apply_patch("old", patches, "Home")
    with pytest.raises(ValueError, match="patch 1, found 2"):
        ui_mockups.apply_patch("old old", patches, "Home")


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
    def turn(w, run, text, system, where, images, write, tools, effort, isolated, git_check, chat, role, role_slot):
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


@pytest.mark.parametrize("failure", [False, True])
def test_partial_batch_fills_missing_variants_in_parallel(monkeypatch, tmp_path, failure):
    screen = {"name": "Home", "path": "/", "findings": []}
    run = {"role": {"model": "opus", "effort": "high"}, "screens": [screen],
           "candidates": {"screens": ["Home"], "identity": "identity"}}
    run["roles"] = {"main": run["role"], "fast": {"model": "agy:helper", "effort": ""}}
    html = tmp_path / "home.html"
    html.write_text("<html>old</html>", encoding="utf-8")
    variant = {"element": {"tag": "p", "selector": "p", "text": "", "html": ""},
               "move": "quieter", "text": "", "screen": "Home", "items": []}
    item = {"id": 1, "state": "variants", "mockups": {"Home": str(html)}, "variants": variant}
    cancelled = []
    worker = SimpleNamespace(repo=tmp_path, rid="run", child=lambda run: object(), collect=lambda child: None,
                             cancel=lambda: cancelled.append(True))
    one = {"k": 1, "label": "One", "summary": "Changed", "answers": [],
           "patches": [{"target": "old", "replacement": "one"}]}
    monkeypatch.setattr(ui_improve, "folder_of", lambda repo, rid: tmp_path)
    def batch(*args, **kwargs):
        assert kwargs["role_slot"] == "fast" and kwargs["effort"] == "" and not kwargs["isolated"]
        assert "Make variant 1 of 3" not in args[2] and "ui-candidate" not in args[2] + args[3]
        return "```ui-variants\n" + json.dumps([one]) + "\n```"
    monkeypatch.setattr(refactor, "turn", batch)
    monkeypatch.setattr(ui_candidates, "put", lambda w, run, item, **changes: (run, {**item, **changes}))
    barrier = threading.Barrier(2)
    def generated(w, run, item, screens, task, path):
        barrier.wait(timeout=10)
        number = "two" if "style direction 2" in task else "three"
        if failure and number == "two":
            raise RuntimeError("failed")
        return {"html": {"Home": f"<html>{number}</html>"}, "label": number, "summary": number, "answers": []}
    monkeypatch.setattr(ui_mockups, "generated", generated)
    if failure:
        with pytest.raises(RuntimeError, match="failed"):
            ui_variants.mockup_variants(worker, run, item, tmp_path)
        assert cancelled == [True]
    else:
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


def test_codex_image_turn_uses_tool_free_app_server(monkeypatch, tmp_path):
    role = {"model": "codex:m", "effort": "high"}
    monkeypatch.setattr(ui_sessions.channels, "efforts_of", lambda model: {"low", "high"})
    chat = ChatSession(tmp_path, model=role["model"], tools="", isolated=ui_sessions.isolated_for(role))
    assert chat.app and chat.source_only
    calls = []
    def call(method, params):
        calls.append((method, params))
        return {"config": {"mcp_servers": {"private": {}}}} if method == "config/read" else {"thread": {"id": "1"}}
    monkeypatch.setattr(chat, "_call", call)
    monkeypatch.setattr(chat, "_send", lambda msg: None)
    chat._open_thread()
    params = next(params for method, params in calls if method == "thread/start")
    assert params["config"]["mcp_servers.private.enabled"] is False and "dynamicTools" not in params
    run = {"role": role, "candidates": {}, "screens": []}
    monkeypatch.setattr(ui_improve, "asked", lambda *args, **kwargs: {**kwargs, "images": args[6]})
    monkeypatch.setattr(ui_mockups, "read_mockups", lambda item: {"Home": "<html/>"})
    worker = SimpleNamespace(repo=tmp_path, rid="run")
    opts = ui_mockups.generated(worker, run, {"id": 1, "mockups": {"Home": "x"}}, [], "", tmp_path, (tmp_path / "pin.png",))
    assert opts["effort"] == "low"
    assert opts["isolate"] is True and opts["tools"] == "" and opts["images"] == (tmp_path / "pin.png",)


def test_agy_pool_reuses_nonisolated_session(monkeypatch, tmp_path):
    role = {"model": "agy:neon", "effort": ""}
    assert not ui_sessions.isolated_for(role)
    created = []
    class Chat:
        alive = True
        def __init__(self, *args, **kwargs):
            created.append(kwargs)
        def close(self):
            self.alive = False
    monkeypatch.setattr(refactor, "ChatSession", Chat)
    monkeypatch.setattr(refactor, "_turn", lambda *args: "ok")
    worker = SimpleNamespace(halt=threading.Event())
    options = {"tools": "", "isolated": ui_sessions.isolated_for(role), "session_key": ("r", "id", 1)}
    for _ in range(2):
        assert refactor.turn(worker, {"role": role}, "text", "system", tmp_path, **options) == "ok"
    assert len(created) == 1 and created[0]["isolated"] is False
    ui_sessions.close_all()


def test_repair_preserves_metadata_and_uses_low_effort(monkeypatch, tmp_path):
    calls = []
    said = "HEAD" + "x" * 5000 + "TAIL ui-candidate"
    def turn(*args, **kwargs):
        calls.append((args[2], kwargs["effort"]))
        return said if len(calls) == 1 else "fixed"
    def shape(value):
        if value != "fixed":
            raise ValueError("invalid")
        return value
    monkeypatch.setattr(refactor, "turn", turn)
    worker = SimpleNamespace(repo=tmp_path, rid="r", phase="")
    assert ui_improve.asked(worker, {"role": {"model": "opus", "effort": "high"}}, "build", "request", "tag", shape,
                            where=tmp_path, whole=True, effort="high") == "fixed"
    assert calls[1][1] == "low" and "HEAD" in calls[1][0] and "TAIL ui-candidate" in calls[1][0]
    assert len(calls[1][0]) < 2500


@pytest.mark.parametrize("route", ["adopt", "restore", "drop"])
def test_refused_adoption_routes_keep_session(monkeypatch, tmp_path, route):
    monkeypatch.setattr(ui_adopt, "current_repo", lambda: tmp_path)
    closed = []
    monkeypatch.setattr(ui_sessions, "invalidate", lambda *args: closed.append(args))
    monkeypatch.setattr(ui_adopt, "owned", lambda *args: (_ for _ in ()).throw(HTTPException(409)))
    monkeypatch.setattr(ui_candidates, "finished", lambda *args: (_ for _ in ()).throw(HTTPException(409)))
    monkeypatch.setattr(ui_adopt.ui_live, "stop", lambda *args: None)
    with pytest.raises(HTTPException):
        getattr(ui_adopt, route)("r", 1, *([ui_adopt.Back(round=0)] if route == "restore" else []))
    assert not closed


@pytest.mark.parametrize("state", ["revise", "variants"])
def test_existing_mockups_never_create_worktrees(monkeypatch, tmp_path, state):
    screen = {"name": "Home"}
    item = {"id": 1, "state": state, "mockups": {"Home": "x"}, "request": {"pins": []}}
    run = {"base": "base", "candidates": {"items": [item]}, "screens": [screen]}
    folder = tmp_path / "run"
    folder.mkdir()
    (folder / "kept.json").write_text(json.dumps({"Home": {str(ui_improve.KEPT_AT): {}}}), encoding="utf-8")
    monkeypatch.setattr(ui_improve, "folder_of", lambda *args: folder)
    monkeypatch.setattr(ui_improve, "load", lambda *args: run)
    monkeypatch.setattr(ui_mockups, "bare_checkout", lambda *args: pytest.fail("unexpected worktree"))
    monkeypatch.setattr(ui_candidates, "screens_of", lambda run: [screen])
    monkeypatch.setattr(ui_candidates, "revise_text", lambda *args: "request")
    monkeypatch.setattr(ui_mockups, "generated", lambda *args: {"html": {"Home": "<html/>"}})
    monkeypatch.setattr(ui_mockups, "read_mockups", lambda item: {"Home": "<html/>"})
    monkeypatch.setattr(ui_mockups, "save_round", lambda *args: None)
    monkeypatch.setattr(ui_variants, "varied", lambda *args: None)
    worker = SimpleNamespace(repo=tmp_path, rid="r", child=lambda run: worker, collect=lambda child: None, note=lambda: None)
    assert ui_mockups.built(worker, run) is run


def test_browser_crash_retries_pins_without_duplicate_paths(monkeypatch, tmp_path):
    import playwright.sync_api

    ui_browser.close()
    browsers = []
    class Browser:
        alive = True
        screenshots = 0
        def is_connected(self):
            return self.alive
        def close(self):
            self.alive = False
        def new_page(self):
            def screenshot(**kwargs):
                self.screenshots += 1
                if len(browsers) == 1 and self.screenshots == 2:
                    self.alive = False
                    raise RuntimeError("browser disconnected")
            return SimpleNamespace(set_content=lambda html: None, locator=lambda selector: SimpleNamespace(screenshot=screenshot),
                                   close=lambda: None)
    def launch(**kwargs):
        browser = Browser()
        browsers.append(browser)
        return browser
    fake = SimpleNamespace(chromium=SimpleNamespace(launch=launch), stop=lambda: None)
    monkeypatch.setattr(playwright.sync_api, "sync_playwright", lambda: SimpleNamespace(start=lambda: fake))
    picture = tmp_path / "source.png"
    picture.write_bytes(b"image")
    shots = {"1": str(picture), "2": str(picture)}
    screens = [{"name": "Home", "shots": shots}]
    pins = [{"side": "before", "width": width, "x": 0.5, "y": 0.5} for width in (1, 2)]
    result = ui_candidates.drawn(SimpleNamespace(phase=""), screens, {"shots": shots, "request": {"pins": pins}}, tmp_path)
    ui_browser.close()
    assert len(browsers) == 2 and len(result) == len(set(result)) == 2


def test_variant_state_changes_invalidate_session(monkeypatch, tmp_path):
    run = {"id": "r", "candidates": {"screens": ["Home"]}, "screens": [{"name": "Home"}]}
    one = {"k": 1, "mockup": "source", "summary": "s", "label": "l", "answers": []}
    variant = {"items": [one, {"k": 2}, {"k": 3}], "move": "quieter", "text": "", "element": {}}
    item = {"id": 1, "mockups": {"Home": "source"}, "variants": variant, "rounds": []}
    closed, committed = [], []
    monkeypatch.setattr(ui_variants, "current_repo", lambda: tmp_path)
    monkeypatch.setattr(ui_candidates, "finished", lambda *args: (run, item))
    monkeypatch.setattr(ui_candidates, "place", lambda *args: tmp_path)
    monkeypatch.setattr(ui_variants, "changed", lambda *args: committed.append(True) or run)
    monkeypatch.setattr(ui_sessions, "invalidate", lambda *args: closed.append((args, len(committed))))
    ui_variants.discard("r", 1)
    assert closed[-1] == ((tmp_path.name, "r", 1), 1)
    monkeypatch.setattr(ui_improve, "folder_of", lambda *args: tmp_path)
    monkeypatch.setattr(ui_improve, "Worker", lambda *args: object())
    monkeypatch.setattr(ui_mockups, "write_mockups", lambda run, html, folder: {"Home": str(folder / "home.html")})
    monkeypatch.setattr(ui_mockups, "captured_round", lambda w, run, item, folder, screens: (
        {"mockups": item["mockups"], "views": {"Home": {"shots": {}}}}, {}))
    monkeypatch.setattr(ui_variants, "picked", lambda *args: (run, item, tmp_path))
    (tmp_path / "candidates" / "1").mkdir(parents=True)
    ui_variants.accept_mockup(tmp_path, run, item, one, run["screens"][0], {"Home": "<html/>"}, (0, "source"))
    assert closed[-1] == ((tmp_path.name, "r", 1), 2)


def test_invalid_restore_does_not_invalidate(monkeypatch, tmp_path):
    monkeypatch.setattr(ui_adopt, "current_repo", lambda: tmp_path)
    monkeypatch.setattr(ui_adopt, "owned", lambda *args: None)
    monkeypatch.setattr(ui_candidates, "finished", lambda *args: ({}, {"rounds": [{}]}))
    closed = []
    monkeypatch.setattr(ui_sessions, "invalidate", lambda *args: closed.append(args))
    with pytest.raises(HTTPException) as exc:
        ui_adopt.restore("r", 1, ui_adopt.Back(round=0))
    assert exc.value.status_code == 400 and not closed


def test_pool_lru_ties_do_not_compare_keys(monkeypatch):
    class Chat:
        alive = True
        def close(self):
            self.alive = False
    ui_sessions.close_all()
    monkeypatch.setattr(ui_sessions.time, "monotonic", lambda: 100.0)
    for key in [("repo", "r", n) for n in (None, 1, 2, 3, 4)]:
        slot, _ = ui_sessions.acquire(key, Chat)
        ui_sessions.release(key, slot, {}, True)
    assert len(ui_sessions._slots) == ui_sessions.MAX_SESSIONS
    ui_sessions.close_all()
