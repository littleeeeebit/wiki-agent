"""Live-tab scans, partial preview retries and input-bound reuse."""

import contextlib
import json
import os
import threading
from urllib.request import urlopen
from unittest.mock import Mock, patch

import pytest

from main import app as main_app  # noqa: F401
from main import refactor, ui_improve as ui, ui_scan, ui_steps
from http_fixture import serving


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
    def capture(browser, url, route, width, picture, *, halt):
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


@pytest.mark.parametrize("failure", [
    {"stopped": {"reason": "ready"}}, {"stopped": {"reason": "app"}},
    {"diagnosis": {"Home": {"375": {"done": True}, "1440": {"fault": "failed"}}}},
])
def test_profile_reuse_skips_failed_diagnoses(survey, failure):
    w, current = survey
    good = {**current, "id": "older", "preview_base": current["base"],
            "previews": {"screens": [{"pictures": {"1920": "picture.png"}}]}}
    bad = {**good, "id": "newer", "phase": "shoot", "state": "stopped", **failure}
    with patch.object(ui, "listing", side_effect=[[bad, good], [bad]]), \
         patch.object(ui, "asked", return_value=current["proposed"]) as ask:
        assert ui.profiled(w, current)["reused_profile"] == good["id"]
        ask.assert_not_called()
        ui.profiled(w, current)
        ask.assert_called_once()


@pytest.mark.parametrize("reason", ["app", "ready", "broken"])
def test_cancelled_resume_cannot_reuse_failed_shoot(survey, monkeypatch, reason):
    w, record = survey
    monkeypatch.setattr(ui, "current_repo", lambda: w.repo)
    monkeypatch.setattr(ui, "checkout", lambda *_: w.repo)
    monkeypatch.setattr(ui, "launched", lambda *_: contextlib.nullcontext((Mock(), "http://local")))
    monkeypatch.setattr(ui, "removed", Mock())
    w.note(state="running", phase="shoot", profile=record["proposed"], preview_base=record["base"],
           previews={"screens": [{"pictures": {"1920": "picture.png"}}]})
    # Launch failures have no checkpoint. A capture fault is persisted before shot catches it.
    with patch.object(ui, "captured" if reason == "broken" else "opened", side_effect=refactor.Stop(reason, "failed")):
        refactor.drive(w)
    failed = ui.load(w.repo.name, w.rid)
    assert failed["stopped"]["reason"] == reason and failed["diagnosis_failed"]

    # A legacy failure must survive launch clearing stopped and taken replacing the faulty part.
    w.note(diagnosis_failed=None)
    started = threading.Event()

    def interrupted(*args, halt):
        started.set()
        halt.wait(5)
        raise refactor.Stop("cancelled")

    monkeypatch.setattr(ui, "captured", interrupted)
    ui.resume(w.rid)
    assert started.wait(5)
    worker = ui._workers[w.repo.name, w.rid]
    ui.cancel(w.rid)
    worker.thread.join(5)
    assert not worker.thread.is_alive()
    saved = ui.load(w.repo.name, w.rid)
    assert saved["stopped"]["reason"] == "cancelled" and saved["diagnosis_failed"]
    assert not ui.diagnosis_failed({**saved, "diagnosis_failed": None})
    current = {**record, "id": "survey-02", "created": 1}
    ui.improvement.atomic(ui.file_of(w.repo.name, current["id"]), current)
    with patch.object(ui, "asked", return_value=current["proposed"]) as ask:
        ui.profiled(ui.Worker(w.repo, current), current)
        ask.assert_called_once()


def test_back_preserves_failure_until_edited_and_previewed(survey, monkeypatch):
    w, record = survey
    profile = record["proposed"]
    previews = {"screens": [{"pictures": {"1920": "picture.png"}}]}
    w.note(phase="shoot", state="stopped", stopped={"reason": "ready"}, preview_base=record["base"], previews=previews)
    monkeypatch.setattr(ui_steps, "current_repo", lambda: w.repo)
    monkeypatch.setattr(ui, "launch", Mock())
    back = ui_steps.back(w.rid, ui_steps.Back(to="confirm"))
    assert back["diagnosis_failed"] and back["stopped"] is None and back["diagnosis"] is None
    current = {**record, "id": "survey-02", "created": 1}
    ui.improvement.atomic(ui.file_of(w.repo.name, current["id"]), current)
    worker = ui.Worker(w.repo, current)
    with patch.object(ui, "asked", return_value=profile) as ask:
        ui.profiled(worker, current)
        ask.assert_called_once()
        assert ui_steps.repreview(w.rid, ui.Profile(**profile))["diagnosis_failed"]
        w.note(phase="confirm", state="waiting", preview_base=record["base"], previews=previews)
        ui.profiled(worker, current)
        assert ask.call_count == 2
        edited = {**profile, "routes": [{**profile["routes"][0], "ready": "await $ui.imagesReady()"}]}
        assert ui_steps.repreview(w.rid, ui.Profile(**edited))["diagnosis_failed"] is None
        w.note(phase="confirm", state="waiting", preview_base=record["base"], previews=previews)
        assert ui.profiled(worker, current)["reused_profile"] == w.rid
        assert ask.call_count == 2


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


def test_self_preview_scopes_the_graph_and_populates_only_temporary_suite_logs(tmp_path, monkeypatch):
    from main import onboarding, suite, work

    repo, data = tmp_path / "checkout", tmp_path / "data"
    (repo / "tool/main").mkdir(parents=True)
    (repo / "tool/main/suite.py").touch()
    (repo / "tool/graph.py").touch()
    monkeypatch.setenv("WIKI_ROOT", "original")
    with patch.object(ui.oneshot_look, "served") as serve:
        ui_scan.application(repo, "start", data, lambda: False)
    env = serve.call_args.args[-1]
    assert os.environ["WIKI_ROOT"] == "original" and env["WIKI_ROOT"] == str(repo.resolve())
    assert env["WIKI_DATA_HOME"] == env["WIKI_USER_HOME"] == str(data.resolve())
    monkeypatch.setattr(onboarding, "FILE", data / "onboarding.json")
    with patch.object(work, "provider_usage", side_effect=AssertionError("real quota")):
        assert work.all_provider_usage() == {"providers": []}
    root = data / "raw/work"
    rows = [r for f in (root / repo.name).glob("*.jsonl")
            for r in suite.transcript("work", f.stem, suite.records(f, root))]
    assert {r["status"] for r in rows} == {"completed", "failed", "stopped", "interrupted"}
    assert not (repo / "raw").exists()


def test_diagnosis_resume_reuses_only_complete_unchanged_pairs(survey, monkeypatch):
    w, record = survey
    monkeypatch.setattr(ui, "checkout", lambda *_: w.repo)
    monkeypatch.setattr(ui, "launched", lambda *_: contextlib.nullcontext((Mock(), "http://local")))
    monkeypatch.setattr(ui_scan, "port", lambda _: 1)
    monkeypatch.setattr(ui, "WIDTHS", (320, 1280))
    calls = []

    @contextlib.contextmanager
    def capture(browser, url, route, width, picture, reach, *, halt):
        calls.append((route["name"], width))
        picture.write_bytes(b"png")
        yield {"text": [route["name"]]}, [], width == 320

    monkeypatch.setattr(ui, "captured", capture)
    run = w.note(profile=record["proposed"], phase="shoot", diagnosis_failed=True)
    with patch.object(ui, "detected", side_effect=[[], [], [], refactor.Stop("detect", "timeout")]):
        with pytest.raises(refactor.Stop):
            ui.shot(w, run)
    run = ui.load(w.repo.name, w.rid)
    assert run["diagnosis_failed"]
    assert run["phase"] == "shoot" and run["diagnosis"]["Dialog"]["1280"]["fault"] == "timeout"
    assert run["diagnosis"]["Home"]["320"]["done"]
    run["diagnosis"]["Home"]["320"]["fault"] = "previous record save failed"
    monkeypatch.setattr(ui, "detected", lambda *a, **kw: [])
    calls.clear()
    result = ui.shot(w, run)
    assert result["diagnosis_failed"] is None
    assert "fault" not in result["diagnosis"]["Home"]["320"]
    assert calls == [("Dialog", 1280)]
    assert result["phase"] == "critique" and result["screens"][0]["findings"][0]["widths"] == [320]
    folder = ui.folder_of(w.repo.name, w.rid)
    assert json.loads((folder / "kept.json").read_text(encoding="utf-8"))["Home"]["320"]["text"] == ["Home"]
    calls.clear()
    result["diagnosis"]["Dialog"]["1280"]["fault"] = "save error after last capture"
    result = w.note(diagnosis=result["diagnosis"])
    assert ui.diagnosis_failed(result)
    result = ui.shot(w, result)
    assert not calls and not ui.diagnosis_failed(ui.load(w.repo.name, w.rid))
    for damaged in (None, b"{", b"{}"):
        if damaged is None:
            (folder / "kept.json").unlink()
        else:
            (folder / "kept.json").write_bytes(damaged)
        with patch.object(ui, "opened", side_effect=AssertionError("unexpected relaunch")):
            screens, kept = ui.critique_evidence(w, result)
        assert screens == result["screens"] and kept["Home"]["320"]["text"] == ["Home"]
        assert json.loads((folder / "kept.json").read_bytes()) == kept
    (folder / "shots/1-320.png").unlink()
    (folder / "shots/2-320.json").write_bytes(b"bad")
    ui.critique_evidence(w, result)
    assert calls == [("Home", 320), ("Dialog", 320)]
    calls.clear()
    ui.shot(w, {**result, "base": "changed"})
    assert len(calls) == 4


def test_diagnosis_uses_the_build_after_launch(survey, monkeypatch):
    w, record = survey
    profile = record["proposed"]
    profile["command"] = "npm --prefix web run build; if ($LASTEXITCODE) { exit 1 }; start"
    profile["routes"] = [{**profile["routes"][0], "size": [800, 64]}]
    web = w.repo / "web"
    (web / "dist").mkdir(parents=True)
    (web / "package.json").write_text('{"scripts":{"build":"vite build"}}', encoding="utf-8")
    monkeypatch.setattr(ui, "checkout", lambda *_: w.repo)
    monkeypatch.setattr(ui, "place", lambda *_: w.repo)
    monkeypatch.setattr(ui_scan, "port", lambda _: 1)
    monkeypatch.setattr(ui, "detected", lambda *a, **kw: [])
    calls = []

    @contextlib.contextmanager
    def launch(*args):
        (web / "dist/index.html").write_bytes(b"built")
        yield Mock(), "http://local"

    @contextlib.contextmanager
    def capture(browser, url, route, width, picture, reach, *, halt):
        calls.append(width)
        picture.write_bytes(b"png")
        yield {}, [], False

    monkeypatch.setattr(ui, "launched", launch)
    monkeypatch.setattr(ui, "captured", capture)
    monkeypatch.setenv("VITE_THEME", "light")
    run = ui.shot(w, w.note(profile=profile, phase="shoot"))
    run = ui.shot(w, run)
    assert calls == [320]
    monkeypatch.setenv("VITE_THEME", "dark")
    screens, _ = ui.critique_evidence(w, run)
    assert calls == [320, 320] and len(set(screens[0]["shots"].values())) == 1
    restored = ui.load(w.repo.name, w.rid)
    legacy = {k: v for k, v in restored.items() if k not in ("diagnosis", "diagnosis_base")}
    assert ui.critique_evidence(w, legacy)[0] == screens
    (ui.folder_of(w.repo.name, w.rid) / "shots/1-320.png").unlink()
    with patch.object(ui, "shot", return_value=restored) as repair, pytest.raises(refactor.Stop) as stop:
        ui.critique_evidence(w, restored)
    assert stop.value.reason == "broken" and repair.call_count == 1


@pytest.mark.parametrize("preview", [True, False])
def test_cancel_during_ready_reaches_worker_cleanup(survey, monkeypatch, preview):
    from playwright.sync_api import TimeoutError as Late

    w, record = survey
    page, handlers = Mock(), {}
    page.on.side_effect = handlers.__setitem__

    def goto(*args, **kwargs):
        handlers["request"](Mock(resource_type="fetch", method="GET", url="http://local/api/slow"))
        return Mock(status=200)

    def wait(check, timeout):
        w.halt.set()
        raise Late("timeout")

    page.goto.side_effect = goto
    page.wait_for_function.side_effect = wait
    browser = Mock(new_page=Mock(return_value=page))
    monkeypatch.setattr(ui, "checkout", lambda *_: w.repo)
    monkeypatch.setattr(ui, "launched", lambda *_: contextlib.nullcontext((browser, "http://local")))
    monkeypatch.setattr(ui_scan, "parallel", lambda: False)
    profile = record["proposed"]
    profile["routes"] = profile["routes"][1:]
    w.note(proposed=profile, profile=profile, phase="preview" if preview else "shoot")
    with patch.object(ui, "removed") as removed:
        refactor.drive(w)
    assert ui.load(w.repo.name, w.rid)["stopped"]["reason"] == "cancelled"
    removed.assert_called_once_with(w.repo, w.rid)
    page.wait_for_function.assert_called_once()
    page.close.assert_called_once()


@pytest.mark.parametrize("preview", [True, False])
def test_capture_exceptions_are_safe_in_both_records(survey, monkeypatch, preview):
    w, record = survey
    page = Mock()
    page.goto.side_effect = RuntimeError("GET https://me:private@host/api?name=private token=private (403)")
    browser = Mock(new_page=Mock(return_value=page))
    monkeypatch.setattr(ui, "checkout", lambda *_: w.repo)
    monkeypatch.setattr(ui, "launched", lambda *_: contextlib.nullcontext((browser, "http://local")))
    monkeypatch.setattr(ui_scan, "parallel", lambda: False)
    w.note(profile=record["proposed"], phase="preview" if preview else "shoot")
    refactor.drive(w)
    saved = ui.file_of(w.repo.name, w.rid).read_text(encoding="utf-8")
    assert "private" not in saved and "https://host/api" in saved and "(403)" in saved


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

    inspected = []

    def check(path, port, width, halt):
        with urlopen(f"http://127.0.0.1:{port}/json/list", timeout=5) as reply:
            tabs = [t for t in json.load(reply) if t["type"] == "page"]
        assert len(tabs) == 1 and tabs[0]["title"] == "Dialog"
        assert not release.is_set() and requests.count("/") == requests.count("/events") == 1
        inspected.append(width)
        return []

    monkeypatch.setattr(ui, "detected", check)
    monkeypatch.setattr(ui, "WIDTHS", (375,))
    monkeypatch.setattr(ui.oneshot_look, "PAGE_MS", 5000)
    with serving(ThreadingHTTPServer(("127.0.0.1", 0), Handler)) as server, sync_playwright() as p:
        browser = ui_scan.browser(p.chromium)
        try:
            route = {"name": "Dialog", "path": "/", "ready": "await window.feed; document.title = 'Dialog'"}
            picture = tmp_path / "a.png"
            shots, _, _ = ui.taken(w, browser, f"http://127.0.0.1:{server.server_port}", tmp_path, route, lambda _: picture)
            assert inspected == [375] and shots == {"375": str(picture)}
            assert picture.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
            assert not browser.contexts
        finally:
            release.set()
            browser.close()


def test_ready_waits_for_data_and_reports_an_alert_without_query_values(monkeypatch):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from playwright.sync_api import sync_playwright

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/slow":
                threading.Event().wait(1.5)
            self.send_response(404 if self.path.startswith("/api/") else 200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<main>Loaded</main>")

    with serving(ThreadingHTTPServer(("127.0.0.1", 0), Handler)) as server, sync_playwright() as p:
        browser = p.chromium.launch()
        url = f"http://127.0.0.1:{server.server_port}"
        route = {"name": "Map", "path": "/"}
        try:
            monkeypatch.setattr(ui, "READY_MS", 1000)
            script = "await fetch('/api/optional'); await fetch('/slow')"
            _, errors, _ = ui.shoot(browser, url, {**route, "ready": script}, 375, None)
            assert not errors
            monkeypatch.setattr(ui, "READY_MS", 5000)
            script = """console.error('GET /api/page?name=private (403) token=private');
                setTimeout(() => { throw Error('https://user:private@host/path?a=private') }, 0);
                await new Promise(resolve => setTimeout(resolve, 100))"""
            _, errors, _ = ui.shoot(browser, url, {**route, "ready": script}, 375, None)
            assert "private" not in str(errors) and "/api/page (403)" in str(errors) and "host/path" in str(errors)
            script = """await fetch('/api/graph?token=private');
                document.body.innerHTML = '<p role="alert">Graph unavailable /api/graph?token=private&user=private password=private</p>';
                await new Promise(() => {})"""
            with pytest.raises(refactor.Stop) as stop:
                ui.shoot(browser, url, {**route, "ready": script}, 375, None)
            detail = stop.value.detail
            assert "GET /api/graph (404)" in detail.splitlines()[0] and "Graph unavailable" in detail
            assert "private" not in detail and "끝나지 않았다" not in detail
        finally:
            browser.close()
