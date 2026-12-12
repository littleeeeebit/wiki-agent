"""Live-tab scans, partial preview retries and input-bound reuse."""

import contextlib
import json
import threading
from urllib.request import urlopen
from unittest.mock import Mock, patch

import pytest

from main import app as main_app  # noqa: F401
from main import refactor, ui_improve as ui, ui_scan, ui_steps


@pytest.fixture
def survey(tmp_path, monkeypatch):
    monkeypatch.setattr(ui, "RUNS", tmp_path / "runs")
    repo = tmp_path / "project"
    repo.mkdir()
    profile = ui.profile_shape({"command": "start", "routes": [
        {"name": "Home", "path": "/"}, {"name": "Dialog", "path": "/", "ready": "openDialog()"}]})
    record = {"id": "survey-01", "origin": str(repo.resolve()), "base": "abc", "created": 0,
              "spent": {"seconds": 0, "calls": 0, "tokens": 0}, "phase": "preview", "proposed": profile}
    ui.improvement.atomic(ui.file_of(repo.name, record["id"]), record)
    return ui.Worker(repo, record), record


def test_first_unscripted_shot_includes_delayed_save(tmp_path):
    from playwright.sync_api import sync_playwright

    html = tmp_path / "index.html"
    html.write_text("""<main>Loading</main><script>
        setTimeout(() => document.querySelector('main').innerHTML =
          '<button data-testid="save">Save</button>', 600)
        </script>""", encoding="utf-8")
    picture = tmp_path / "first.png"

    def compare(page, load):
        assert page.get_by_test_id("save").is_visible()
        assert picture.read_bytes() == page.screenshot(full_page=True)

    with sync_playwright() as p:
        browser = p.chromium.launch()
        kept, _, _ = ui.shoot(browser, html.as_uri(), {"path": ""}, 375, picture, compare)
        assert kept["buttons"] == [["save", True]] and kept["text"] == ["Save"]
        browser.close()


@pytest.mark.parametrize("parallel", [False, True])
def test_preview_publishes_before_detect_and_retries_only_the_failed_width(survey, monkeypatch, parallel):
    w, record = survey
    first = Mock(port=1)
    second = Mock(port=2)
    monkeypatch.setattr(ui, "checkout", lambda *_: w.repo)
    monkeypatch.setattr(ui, "launched", lambda *_: contextlib.nullcontext((first, "http://local")))
    monkeypatch.setattr(ui_scan, "parallel", lambda: parallel)
    monkeypatch.setattr(ui_scan, "browser", lambda _: second)
    monkeypatch.setattr(ui_scan, "port", lambda browser: browser.port)
    opened, active = [], {}
    together = threading.Barrier(2)

    @contextlib.contextmanager
    def capture(browser, url, route, width, picture):
        assert browser.port not in active
        active[browser.port] = route["name"]
        opened.append((route["name"], width))
        picture.write_bytes(b"png")
        yield {}, [], False
        del active[browser.port]

    def detect(path, port, width, halt):
        name = active[port]
        current = ui.load(w.repo.name, w.rid)["previews"]["screens"][-1]
        assert current["name"] == name and current["pictures"][str(width)]
        if parallel:
            together.wait(timeout=5)
        if name == "Home" and width == 375:
            raise refactor.Stop("detect", "timeout")
        return []

    monkeypatch.setattr(ui, "captured", capture)
    monkeypatch.setattr(ui, "detected", detect)
    result = ui_steps.previewed(w, record)
    home, dialog = result["previews"]["screens"]
    assert not active and set(home["pictures"]) == {"1920", "375"}
    assert home["parts"]["1920"]["done"] and home["fault"] == "timeout"
    assert not dialog["fault"] and dialog["parts"]["375"]["done"]
    assert second.close.call_count == int(parallel)
    opened.clear()
    with patch.object(ui_steps, "current_repo", return_value=w.repo), patch.object(ui, "launch"):
        retry = ui_steps.repreview(w.rid, ui.Profile(**record["proposed"]))
    with patch.object(ui, "captured", side_effect=refactor.Stop("ready", "missing")):
        failed = ui_steps.previewed(w, retry)["previews"]["screens"][0]
        assert failed["parts"]["375"] == {"fault": "missing"}
        assert failed["pictures"] == {"1920": failed["picture"]}
    monkeypatch.setattr(ui, "detected", lambda *a, **kw: [])
    fixed = ui_steps.previewed(w, retry)
    assert opened == [("Home", 375)]
    assert all(not s["fault"] for s in fixed["previews"]["screens"])
    home = fixed["previews"]["screens"][0]
    home["parts"]["1920"].pop("done")
    with patch.object(ui, "captured", side_effect=refactor.Stop("ready", "missing")):
        failed = ui_steps.previewed(w, fixed)["previews"]["screens"][0]
        assert "picture" not in failed and set(failed["pictures"]) == {"375"}


def test_profile_reuse_requires_same_origin_base_and_success(survey):
    w, record = survey
    current = {**record, "id": "survey-02", "created": 1}
    ui.improvement.atomic(ui.file_of(w.repo.name, current["id"]), current)
    worker = ui.Worker(w.repo, current)
    with patch.object(ui, "asked", return_value=current["proposed"]) as ask:
        for origin, base, fault in (("elsewhere", "abc", ""), (record["origin"], "def", ""),
                                    (record["origin"], "abc", "failed"), (record["origin"], "abc", "")):
            w.note(origin=origin, preview_base=base, previews={"screens": [
                {"fault": fault, "pictures": {} if fault else {"1920": "picture.png"}}]})
            result = ui.profiled(worker, current)
        assert ask.call_count == 3 and result["reused_profile"] == w.rid
        ui.profiled(worker, {**current, "rediscover": True})
        assert ask.call_count == 4


def test_only_a_matching_intact_web_build_is_reused(tmp_path):
    command = "$env:WIKI_DATA_HOME=$env:APP_DATA_DIR;npm.cmd --prefix web run build;if($LASTEXITCODE){exit 1};start"
    web = tmp_path / "web"
    (web / "dist").mkdir(parents=True)
    (web / "src").mkdir()
    (web / "package.json").write_text('{"scripts":{"build":"tsc -b && vite build"}}', encoding="utf-8")
    assert not ui_scan.build_stamp(tmp_path, command)
    index = web / "dist/index.html"
    index.write_bytes(b"first")
    stamp = ui_scan.build_stamp(tmp_path, command)
    assert stamp and stamp == ui_scan.build_stamp(tmp_path, command)
    assert not ui_scan.build_stamp(tmp_path, "other; " + command)
    index.write_bytes(b"wrong")
    assert stamp != ui_scan.build_stamp(tmp_path, command)
    index.write_bytes(b"first")
    (web / "src/view.tsx").write_bytes(b"change")
    assert stamp != ui_scan.build_stamp(tmp_path, command)


def test_busy_or_low_memory_machines_stay_serial(monkeypatch):
    import psutil

    monkeypatch.setattr(ui_scan.os, "cpu_count", lambda: 8)
    monkeypatch.setattr(psutil, "virtual_memory", lambda: Mock(available=8 * 1024**3))
    monkeypatch.setattr(psutil, "cpu_percent", lambda interval: 95)
    assert not ui_scan.parallel()
    monkeypatch.setattr(psutil, "cpu_percent", lambda interval: 20)
    assert ui_scan.parallel()
    monkeypatch.setattr(psutil, "virtual_memory", lambda: Mock(available=1024**3))
    assert not ui_scan.parallel()


def test_relaunch_skips_only_the_proven_build(survey, monkeypatch, tmp_path):
    w, _ = survey
    prefix = "$env:WIKI_DATA_HOME=$env:APP_DATA_DIR;"
    rest = "python tool/graph.py --project .;start"
    command = prefix + "npm.cmd --prefix web run build;if($LASTEXITCODE){exit 1};" + rest
    monkeypatch.setattr(ui, "place", lambda *_: tmp_path)
    server = Mock(side_effect=lambda *_: contextlib.nullcontext("http://localhost"))
    monkeypatch.setattr(ui.oneshot_look, "served", server)
    with patch.object(ui_scan, "build_stamp", side_effect=["", "ok", "ok", "changed", "changed"]):
        for expected in [command, prefix + rest, command]:
            with ui_scan.served(w, tmp_path, command, tmp_path):
                assert server.call_args.args[1] == expected


def test_scan_sees_the_prepared_tab_while_the_feed_remains_open(survey, monkeypatch, tmp_path):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from playwright.sync_api import sync_playwright

    w, _ = survey
    release = threading.Event()
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append(self.path)
            feed = self.path == "/events"
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream" if feed else "text/html")
            self.end_headers()
            if feed:
                self.wfile.write(b"data: feed\n\n")
                release.wait(40)
            else:
                self.wfile.write(b"<title>Initial</title><main>Home</main><script>"
                                 b"window.feed = fetch('/events')</script>")

    def check(path, port, width, halt):
        with urlopen(f"http://127.0.0.1:{port}/json/list", timeout=5) as reply:
            tabs = [t for t in json.load(reply) if t["type"] == "page"]
        assert len(tabs) == 1 and tabs[0]["title"] == "Dialog"
        assert not release.is_set() and requests.count("/") == requests.count("/events") == 1
        return []

    monkeypatch.setattr(ui, "detected", check)
    monkeypatch.setattr(ui, "WIDTHS", (375,))
    monkeypatch.setattr(ui.oneshot_look, "PAGE_MS", 5000)
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server, sync_playwright() as p:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        browser = ui_scan.browser(p.chromium)
        try:
            route = {"name": "Dialog", "path": "/", "ready": "await window.feed; document.title = 'Dialog'"}
            ui.taken(w, browser, f"http://127.0.0.1:{server.server_port}", tmp_path, route, lambda _: tmp_path / "a.png")
            assert not browser.contexts
        finally:
            release.set()
            browser.close()
            server.shutdown()
