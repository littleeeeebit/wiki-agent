"""Profile discovery, bounded preview repairs and isolated browser data."""

import json
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import urlsplit
from urllib.request import urlopen

import pytest
from playwright.sync_api import sync_playwright

from common import shell
from http_fixture import serving
from main import oneshot_look as look, refactor, ui_capture, ui_improve as ui, ui_live, ui_mocks, ui_scan, ui_steps

HOME = {"name": "Home", "path": "/"}
PROFILE = {"command": "npm run dev", "routes": [HOME]}
PYTHON = f'& "{sys.executable}"' if os.name == "nt" else f'"{sys.executable}"'


@pytest.mark.skipif(os.name != "nt", reason="PowerShell contract")
def test_refused_targets_repair_before_launch(tmp_path, monkeypatch):
    invalid = {**PROFILE, "command": "Start-Job { param($y) & $y }", "backend": {"command": '& "$env:HOME/python"'}}
    with pytest.raises(ValueError) as e:
        ui.profile_shape(invalid)
    assert str(e.value).count("literal executable") == 2
    for token in ("& $var", "Start-Job", "verification.toml", "conda run", "$env:API_PORT", "$ui.fixture", "mocks"):
        assert token in ui.PROFILE_PROMPT
    valid = {**PROFILE, "backend": {"command": "python api.py"}}
    turn = Mock(side_effect=["\x60\x60\x60ui-profile\n" + json.dumps(p) + "\n\x60\x60\x60" for p in [invalid, valid]])
    monkeypatch.setattr(refactor, "turn", turn)
    w = SimpleNamespace()
    result = ui.asked(w, {}, "profile", ui.PROFILE_PROMPT, "ui-profile", ui.profile_shape, where=tmp_path)
    assert result["backend"]["ready"] == "/" and w.phase == "profile:repair"
    assert "literal executable" in turn.call_args.args[2]


@pytest.mark.parametrize("item", [
    {}, {"ws": " "}, {"ws": "**", "body": ""}, {"url": "**", "body": 1}, {"url": "**", "body": "", "json": []},
    {"url": "**", "file": "../x"}, {"url": "**", "file": "C:x"}, {"url": "**", "file": "/x"},
    {"url": "**", "json": None, "status": 600}, {"url": "**", "json": {}, "method": []},
    {"url": "**", "body": "", "content_type": "\n"}, {"url": "**", "body": "x" * 131073},
])
def test_invalid_mocks(item):
    with pytest.raises(ValueError, match="mocks"):
        ui.profile_shape({**PROFILE, "routes": [{**HOME, "mocks": [item]}]})


def test_listed_layers_use_the_same_legacy_evidence_as_the_builder(tmp_path):
    def screen(name, key):
        return dict(name=name, path="/", ready="menu", composition={"actions": [{"keys": [key]}]})
    run = dict(id="legacy", candidates={"screens": ["Board", "Detail", "Log"]},
               screens=[screen("Board", "feature:order"), screen("Detail", "feature:order"), screen("Log", "feature:audit")])
    listed = ui.live(tmp_path, run)["screens"]
    assert [s.get("state_of") for s in listed] == [None, "Board", None]
    assert "state_of" not in run["screens"][1]


def test_discovery_and_confirmation_budgets(tmp_path, monkeypatch):
    routes = [{"name": str(i), "path": f"/{i}", "mocks": [{"ws": "/events"}]} for i in range(24)]
    profile = ui.profile_shape({**PROFILE, "routes": routes, "backend": {"command": "python server.py"},
                                "mocks": [{"url": "/data", "json": []}]})
    assert ui.profile_shape(ui.Profile(**profile).model_dump()) == profile
    assert ui.MAX_ROUTES == 24
    monkeypatch.setattr(ui, "current_repo", lambda: tmp_path)
    monkeypatch.setattr(ui, "mine", lambda *_: {"phase": "confirm", "state": "waiting"})
    monkeypatch.setattr(ui, "_checked_previews", Mock())
    monkeypatch.setattr(ui, "launch", Mock())
    monkeypatch.setattr(ui, "update", Mock())
    monkeypatch.setattr(ui, "load", Mock())
    names = [r["name"] for r in routes[:17]]
    ui.confirm("example", ui.Profile(**profile, screens=names))
    assert ui.update.call_args.kwargs["candidates"]["screens"] == names
    assert "direct" not in ui.update.call_args.kwargs["candidates"]
    ui.confirm("example", ui.Profile(**profile, screens=names, direct=True))
    assert ui.update.call_args.kwargs["candidates"]["direct"] and ui.update.call_args.kwargs["profile"] == profile
    with pytest.raises(ValueError):
        ui.profile_shape({**PROFILE, "backend": {"command": "x", "ready": "//outside"}})
    with pytest.raises(ValueError):
        ui.profile_shape({**PROFILE, "mocks": [{"ws": "**"}] * 65})


@pytest.fixture
def preview(tmp_path, monkeypatch):
    run = {"proposed": ui.profile_shape(PROFILE), "role": {"effort": "high"}}

    def note(**fields):
        run.update(fields)
        return run

    w = SimpleNamespace(halt=threading.Event(), repo=tmp_path, rid="preview-1", note=note)
    monkeypatch.setattr(ui, "folder_of", lambda *_: tmp_path)
    monkeypatch.setattr(ui, "checkout", lambda *_: tmp_path)
    asked = Mock(side_effect=[{**run["proposed"], "command": c} for c in ("second", "third")])
    monkeypatch.setattr(ui, "asked", asked)
    launch = Mock()
    monkeypatch.setattr(ui, "launched", launch)
    return w, run, launch, asked


@pytest.mark.parametrize("rule", ["blank-canvas", "sparse-content"])
def test_profile_rejects_sparse_cached_preview(preview, monkeypatch, rule):
    w, run, _, asked = preview
    old = dict(id="prior", origin=str(w.repo.resolve()), preview_base="abc", proposed=run["proposed"],
               previews={"screens": [{"pictures": {"1920": "shot.png"}, "findings": [{"rule": rule}]}]})
    monkeypatch.setattr(ui, "listing", lambda _: [old])
    ui.profiled(w, {**run, "base": "abc"})
    asked.assert_called_once()


def test_repair_progress_from_capture_failure_to_sparse_content(preview, monkeypatch):
    w, run, _, asked = preview

    def card(part):
        return {"fault": "", "screens": [{"name": "Home", "parts": {"1920": part}}]}

    run["roles"] = {"main": run["role"], "fast": {"model": "agy:helper", "effort": ""}}
    failed = card({"fault": "timeout"})
    sparse = card({"picture": "shot.png", "findings": [{"rule": "blank-canvas"}]})
    for previous in (1, [1, 1], (1, 1)):
        assert ui_steps._preview_failure(sparse, previous)[0] == (0, 1)
    assert ui_steps._preview_failure(sparse, [0, 1]) == (None, None)
    monkeypatch.setattr(ui_steps, "_preview", Mock(side_effect=[failed, sparse, card({"picture": "fixed.png"})]))
    result = ui_steps.previewed(w, run)
    assert asked.call_count == 2 and result["proposed"]["command"] == "third"
    assert "For blank-canvas screens" in asked.call_args.args[3]
    assert [(c.kwargs["slot"], c.kwargs["effort"]) for c in asked.call_args_list] == [("fast", ""), ("main", "low")]


def test_empty_trace_accepts_only_small_successful_utf8_json():
    trace = []
    for body, status in [(b"[]", 404), (None, 200), ([], 200), (b"\xff", 200),
                         (b" " * 262144 + b"[]", 200), ('{"key":"' + "é" * 140000 + '","items":[]}', 200)]:
        ui_mocks.trace_empty(trace, "GET", "/items", dict(body=body, status=status, content_type="application/json"))
    assert trace == []
    ui_mocks.trace_empty(trace, "GET", "/items", dict(body=b'{"items":[]}', content_type="application/json"))
    assert trace == [{"endpoint": "GET /items", "empty_fields": ["items"]}]


def test_repair_bound_and_failure_context(preview):
    w, run, launch, asked = preview
    launch.side_effect = [refactor.Stop("app", k + " log", k) for k in ("exited", "setup", "seed")]
    result = ui_steps.previewed(w, run)
    assert result["phase"] == "confirm" and result["previews"]["fault"] == "seed log"
    assert asked.call_count == 2 and launch.call_count == 3
    for call, kind in zip(asked.call_args_list, ("exited", "setup")):
        assert kind + " log" in call.args[3] and call.kwargs["effort"] == "low"
    assert run["proposed"]["command"] == "third"


@pytest.mark.parametrize("case", ["same", "unchanged", "ready", "manual", "cancel"])
def test_stops_without_progress_or_permission(preview, case, monkeypatch):
    w, run, launch, asked = preview
    launch.side_effect = refactor.Stop("app", "bind", "bind")
    if case == "ready":
        launch.side_effect = None
        launch.return_value = nullcontext((Mock(), "http://local"))
        monkeypatch.setattr(ui_scan, "parallel", lambda: False)
        monkeypatch.setattr(ui, "captured", Mock(side_effect=refactor.Stop("ready", "GET /data 500")))
    if case == "unchanged":
        asked.side_effect = [run["proposed"]]
    if case == "cancel":
        w.halt.set()
        with pytest.raises(refactor.Stop, match="cancelled"):
            ui_steps.previewed(w, run)
        assert not launch.called and not asked.called
        return
    if case == "manual":
        run.update(state="waiting", phase="confirm")
        monkeypatch.setattr(ui_steps, "current_repo", lambda: w.repo)
        monkeypatch.setattr(ui, "mine", lambda *_: run)
        monkeypatch.setattr(ui, "update", lambda *_, **kw: w.note(**kw))
        monkeypatch.setattr(ui, "launch", Mock())
        monkeypatch.setattr(ui, "load", lambda *_: run)
        ui_steps.repreview(w.rid, ui.Profile(**PROFILE))
    assert ui_steps.previewed(w, run)["state"] == "waiting"
    assert asked.call_count == int(case != "manual")
    assert launch.call_count == (1 if case in ("manual", "unchanged") else 2)
    if case == "ready":
        assert "GET /data 500" in asked.call_args.args[3]


@pytest.mark.parametrize("ready", ["await new Promise(() => {})", "document.querySelector('#missing').click()"])
def test_bundle_boot_failure_stops_after_two_screens_and_reports_masked_log(tmp_path, monkeypatch, ready):
    # The fixture only needs the standard library. Avoid site hooks and DNS lookups inside the boot budget.
    (tmp_path / "server.py").write_text("""
import http.server, os, socketserver, sys
class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        script = self.path.startswith('/assets/app.js')
        self.send_response(500 if script else 200)
        self.send_header('Content-Type', 'text/javascript' if script else 'text/html')
        self.end_headers()
        if script:
            print('bundle unavailable token=private-value', file=sys.stderr, flush=True)
        else:
            self.wfile.write(b'<script src="/assets/app.js?key=secret"></script>')
socketserver.ThreadingTCPServer(('127.0.0.1', int(os.environ['PORT'])), Handler).serve_forever()
""", encoding="utf-8")
    routes = [{"name": f"page{i}", "path": f"/{i}", "size": [800, 600],
               "ready": ready} for i in range(5)]
    run = {"id": "bundle-test", "spent": {}, "proposed": {"command": f"{PYTHON} -S server.py", "routes": routes}}
    worker = ui.Worker(tmp_path, run)
    published, browsers = [], []

    def publish(previews, **fields):
        if previews.get("kind") == "bundle":
            published.append((time.monotonic(), browsers[0].is_connected(), previews["fault"]))
        return {**run, **fields, "previews": previews}

    worker.note = publish

    # Bundle failure precedes the CLI audit. Use real headless Chromium without the desktop DevTools profile.
    def launch(chromium):
        browser = chromium.launch()
        browsers.append(browser)
        return browser

    monkeypatch.setattr(ui_scan, "browser", launch)
    monkeypatch.setattr(ui, "checkout", lambda *_: tmp_path)
    monkeypatch.setattr(ui, "folder_of", lambda *_: tmp_path)
    began = time.monotonic()
    previews = ui_steps._preview(worker, run)
    assert len(previews["screens"]) == 2 and previews["kind"] == "bundle", previews
    # Check the deadline when the second failure reaches the UI. Driver teardown can outlast both captures.
    assert len(published) == 1 and published[0][0] - began < 25, previews
    assert published[0][1:] == (True, previews["fault"])
    assert len(browsers) == 1 and not browsers[0].is_connected()
    assert all("초 안에 끝나지 않았다" not in part["fault"]
               for card in previews["screens"] for part in card["parts"].values())
    assert "/assets/app.js (500)" in previews["fault"] and "bundle unavailable" in previews["fault"]
    assert "private-value" not in str(previews) and "key=secret" not in str(previews)
    assert not ui_scan.app_log()
    failure, report = ui_steps._preview_failure(previews, "exited")
    assert isinstance(failure, str) and 0 < len(report["server_log"]) <= 2000
    assert ui_steps._preview_failure(previews, failure) == (None, None)
    run.update(preview_repairs=1, preview_failure="exited")
    monkeypatch.setattr(ui_steps, "_preview", lambda *_: previews)
    monkeypatch.setattr(ui, "asked", Mock(return_value=run["proposed"]))
    ui_steps.previewed(worker, run)
    assert ui.asked.call_args.kwargs["slot"] == "main"
    prompt = ui.asked.call_args.args[3]
    assert '"server_log"' in prompt and "bundle unavailable" in prompt and "private-value" not in prompt


@pytest.mark.parametrize("fields", [{}, {"kind": None}])
def test_legacy_preview_fault_without_kind(fields):
    previews = {"fault": "broken", **fields}
    failure, report = ui_steps._preview_failure(previews, None)
    assert report == {"kind": "", "app": "broken"}
    assert ui_steps._preview_failure(previews, failure) == (None, None)


def test_bundle_fault_without_server_log(preview, monkeypatch):
    w, run, launch, _ = preview
    run["proposed"]["routes"] = [dict(HOME, name=str(n), size=[800, 600]) for n in range(2)]
    launch.return_value = nullcontext((Mock(), "http://local"))
    monkeypatch.setattr(ui_scan, "port", lambda _: 1234)
    monkeypatch.setattr(ui_scan, "app_log", lambda: "")
    bad = refactor.Stop("ready", "broken")
    bad.fatal_scripts = ["/app.js (500)"]
    monkeypatch.setattr(ui, "captured", Mock(side_effect=bad))
    assert ui_steps._preview(w, run)["fault"].endswith("/app.js (500)")


def test_fixture_route_is_opt_in_for_capture(tmp_path):
    page = Mock()
    origin, api = "http://localhost:3000", "http://localhost:3001"
    with ui_mocks.session(tmp_path, [], api):
        for script in (None, "", "await fetch('/api')"):
            assert not ui_mocks.uses_fixture(script)
            assert ui_mocks.install(page, origin, fixture=ui_mocks.uses_fixture(script)) == api
        ui_mocks.install(page, origin, [{"ws": "/events"}], fixture=False)
        page.route_web_socket.assert_called_once()
        page.route.assert_not_called()
        for script in ("await $ui.fixture('a')", "fetch('/__ui_fixture__/a')"):
            ui_mocks.install(page, origin, fixture=ui_mocks.uses_fixture(script))
            assert page.route.call_args.args[0] == origin + ui_mocks.FIXTURE + "**"
        ui_mocks.install(page, origin, [{"url": "/api", "body": ""}], fixture=False)
        assert page.route.call_count == 3 and page.route.call_args.args[0].match(origin + "/api")


@pytest.fixture
def image_page():
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            path = urlsplit(self.path).path
            self.send_response({"/404": 404, "/500": 500}.get(path, 200))
            if path == "/":
                mime, body = "text/html", b"<body>Images</body>"
            elif path == "/ok":
                time.sleep(0.15)
                mime, body = "image/svg+xml", b'<svg xmlns="http://www.w3.org/2000/svg" width="32" height="32"/>'
            else:
                mime, body = "image/webp", b"corrupt" if path == "/broken" else b""
            self.send_header("Content-Type", mime)
            self.end_headers()
            self.wfile.write(body)

    with serving(ThreadingHTTPServer(("127.0.0.1", 0), Handler)) as server, sync_playwright() as p:
        with p.chromium.launch() as browser:
            page = browser.new_page()
            page.route("**/__ui_fixture__/**", lambda route: route.fallback())
            page.add_init_script("window.originalDecode = HTMLImageElement.prototype.decode")
            page.goto(f"http://127.0.0.1:{server.server_port}")
            yield page


IMAGES = """
    document.body.innerHTML = `
      <img loading="lazy" width="32" height="32" src="/ok">
      <img loading="lazy" width="32" height="32" src="/ok?second">
      <img loading="lazy" width="32" height="32" style="position:absolute;top:50000px" src="/far">
      <img loading="lazy" style="display:none" src="/hidden"><img>`;
"""


def test_settled_waits_for_visible_lazy_images(image_page, monkeypatch):
    monkeypatch.setattr(look, "PAGE_MS", 3500)
    page = image_page
    page.evaluate("() => {" + IMAGES + "}")
    ui_scan.settled(page)
    assert page.evaluate("[...document.images].slice(0,2).every(i => i.complete && i.naturalWidth === 32)")
    assert not page.evaluate("document.images[2].complete")


@pytest.mark.parametrize("style", ["width:100%;height:auto", ""])
def test_images_ready_includes_unsized_lazy_images(image_page, style):
    page = image_page
    script = f"""
        document.body.innerHTML = '<img style="{style}" loading="lazy" src="/ok">';
        await $ui.imagesReady();
        if (!document.images[0].complete || !document.images[0].naturalWidth) throw Error('returned early');
    """
    ui_capture.readied(page, {**HOME, "ready": script})
    with pytest.raises(refactor.Stop) as stop:
        ui_capture.readied(page, {**HOME, "ready": script.replace("/ok", "/404")})
    assert stop.value.reason == "ready" and "Image failed to load: /404" in stop.value.detail


def test_zero_size_lazy_image_at_viewport_origin(image_page):
    page = image_page
    mount = """
        document.body.style.margin = '0';
        document.body.innerHTML = '<img loading="lazy" src="/ok">';
        const {top, left, bottom, right} = document.images[0].getBoundingClientRect();
        if (top || left || bottom || right) throw Error('expected a zero-size image at the origin');
    """
    page.evaluate("() => {" + mount + "}")
    ui_scan.settled(page)
    assert page.evaluate("document.images[0].complete && document.images[0].naturalWidth === 32")
    script = mount.replace("/ok", "/ok?again") + """
        await $ui.imagesReady();
        if (!document.images[0].complete || !document.images[0].naturalWidth) throw Error('returned early');
    """
    ui_capture.readied(page, {**HOME, "ready": script})


def test_ready_helpers_are_private_and_overlapping_guards_restore_once(image_page):
    page = image_page
    script = """
        loaded = 1; stopped = true; hasSource = 2; inViewport = 3;
        window.patched = HTMLImageElement.prototype.decode;
        window.innerDone = guardedReady(() => new Promise(resolve => { window.finishInner = resolve }));
    """
    ui_capture.readied(page, {**HOME, "ready": script})
    assert page.evaluate("[loaded, stopped, hasSource, inViewport]") == [1, True, 2, 3]
    assert page.evaluate("patched !== originalDecode && HTMLImageElement.prototype.decode === patched")
    page.evaluate("() => { finishInner(); return innerDone }")
    assert page.evaluate("HTMLImageElement.prototype.decode === originalDecode")


def test_visible_broken_image_outranks_deferred_images(image_page):
    script = """
        document.body.innerHTML =
          '<img loading="lazy" style="display:none" src="/hidden">'.repeat(2) +
          '<img loading="lazy" style="position:absolute;top:50000px" src="/far">'.repeat(2) +
          '<img loading="lazy" id="visible" src="/404?token=private">';
        await $ui.imagesReady('#visible');
    """
    with pytest.raises(refactor.Stop) as stop:
        ui_capture.readied(image_page, {**HOME, "ready": script})
    images = ui_capture._unfinished_images(image_page)
    assert len(images) == 3 and "/404 (loading=lazy, complete=true, 0x0, in-view)" in images[0]
    assert images[0] in stop.value.detail and "private" not in stop.value.detail


def test_ready_guards_parallel_decode_and_images_ready(image_page):
    page = image_page
    script = IMAGES + "await Promise.all([...document.images].slice(0,2).map(i => i.decode()))"
    ui_capture.readied(page, {**HOME, "ready": script})
    assert page.evaluate("HTMLImageElement.prototype.decode === originalDecode && document.images[0].loading === 'lazy'")
    script = IMAGES.replace("/ok", "/ok?new") + """
        document.body.insertAdjacentHTML('beforeend', '<img src="/ok?eager">');
        const side = document.body.appendChild(new Image(32, 32));
        side.style.cssText = 'position:absolute; left:50000px';
        side.loading = 'lazy';
        side.src = '/side';
        await $ui.imagesReady('img', 2000);
    """
    ui_capture.readied(page, {**HOME, "ready": script})
    assert page.evaluate("[0,1,5].every(n => document.images[n].naturalWidth === 32)")
    assert page.evaluate("[2,3,6].every(n => !document.images[n].complete)")


def test_images_ready_bounds_decode_and_ignores_detached_images(image_page):
    script = """
        const img = document.body.appendChild(new Image());
        img.src = '/ok';
        const pending = $ui.imagesReady();
        img.remove();
        await pending;
        document.body.appendChild(img);
        img.decode = () => new Promise(() => {});
        await $ui.imagesReady('img', 500);
    """
    with pytest.raises(refactor.Stop) as stop:
        ui_capture.readied(image_page, {**HOME, "ready": script}, timeout=3000)
    assert stop.value.reason == "ready" and "imagesReady timed out" in stop.value.detail


OFFSCREEN_DECODE = IMAGES + """
    const offscreen = document.images[2];
    const remove = offscreen.removeEventListener.bind(offscreen);
    window.removed = [];
    offscreen.removeEventListener = (type, fn) => { removed.push(type); remove(type, fn) };
    await offscreen.decode();
"""


def test_ready_timeout_restores_decode_and_reports_unfinished_images(image_page):
    page = image_page
    with pytest.raises(refactor.Stop) as stop:
        ui_capture.readied(page, {**HOME, "ready": OFFSCREEN_DECODE}, timeout=600)
    assert page.evaluate("window.removed") == ["load", "error"]
    assert "/far (loading=lazy, complete=false, 0x0, offscreen)" in stop.value.detail
    assert "/hidden (loading=lazy, complete=false, 0x0, hidden)" in stop.value.detail
    assert page.evaluate("HTMLImageElement.prototype.decode === originalDecode")


def test_decode_rejects_broken_lazy_images_with_masked_diagnostics(image_page):
    page = image_page
    for path in ("404", "500", "empty", "broken"):
        mount = f"""document.body.innerHTML = '<img loading="lazy" width="32" height="32" src="/{path}?token=private">';"""
        for call, message in (("document.images[0].decode()", "cannot be decoded"),
                              ("$ui.imagesReady()", "Image failed to load")):
            with pytest.raises(refactor.Stop) as stop:
                ui_capture.readied(page, {**HOME, "ready": mount + "await " + call})
            assert stop.value.reason == "ready" and message in stop.value.detail
            assert f"이미지 미완료 · /{path} (loading=lazy, complete=true, 0x0, in-view)" in stop.value.detail
            assert "private" not in stop.value.detail
            assert page.evaluate("HTMLImageElement.prototype.decode === originalDecode")


def _load_picker(page, script):
    route = {**HOME, "ready": script}
    picker = ui_live.result_picker({"profile": {"routes": [route]}, "screens": [HOME], "candidates": {"screens": ["Home"]}})
    page.add_init_script("""window.name = 'ui-result-0';
        addEventListener('message', e => { if (e.data.type === 'ui-ready-failed') window.failed = true });
    """ + picker.decode())
    page.reload()
    page.wait_for_function("window.prepared || window.failed", timeout=3000)


def test_live_picker_guards_lazy_decode(image_page):
    page = image_page
    _load_picker(page, IMAGES + "await document.images[0].decode(); window.prepared = true")
    assert page.evaluate("window.prepared && !window.failed && HTMLImageElement.prototype.decode === originalDecode")


def test_live_picker_releases_offscreen_decode_on_timeout(image_page, monkeypatch):
    monkeypatch.setattr(ui, "READY_MS", 300)
    _load_picker(image_page, OFFSCREEN_DECODE)
    assert image_page.evaluate("window.failed && HTMLImageElement.prototype.decode === originalDecode")
    assert image_page.evaluate("window.removed") == ["load", "error"]


def test_external_script_failure_is_not_a_bundle_failure():
    origin = "http://app.test"
    html = '<script src="https://analytics.invalid/tag.js"></script>'
    with sync_playwright() as p, p.chromium.launch() as browser:
        page = browser.new_page()
        page.route("**/*", lambda r: r.fulfill(status=500) if r.request.resource_type == "script"
                   else r.fulfill(content_type="text/html", body=html))
        scripts, errors = [], []
        pending, failures = ui_capture._watch(page, origin, errors, scripts=scripts)
        page.goto(origin)
        assert errors and not scripts and not failures and not pending
        assert not ui_capture._boot_failed(page, scripts, pending)
        with pytest.raises(refactor.Stop) as stopped:
            ui_capture.readied(page, {**HOME, "ready": "throw Error('missing')"}, scripts=scripts)
        assert not hasattr(stopped.value, "fatal_scripts")


def test_local_script_in_flight_delays_boot_failure():
    events = {}
    page = Mock()
    page.on.side_effect = lambda name, handler: events.setdefault(name, handler)
    scripts = [(time.monotonic() - 5, "/broken.js (500)")]
    pending, failures = ui_capture._watch(page, "http://app.test", [], scripts=scripts)
    request = Mock(resource_type="script", url="http://app.test/slow.js", method="GET")
    events["request"](request)
    assert request in pending and not ui_capture._boot_failed(page, scripts, pending)
    events["requestfinished"](request)
    assert not failures and ui_capture._boot_failed(page, scripts, pending)


def test_setup_fails_early_on_broken_script(tmp_path):
    mocks = [{"url": "/", "body": '<script src="/app.js"></script>', "content_type": "text/html"},
             {"url": "/app.js", "body": "broken", "status": 500, "content_type": "application/javascript"}]
    with sync_playwright() as p, ui_mocks.session(tmp_path, mocks):
        with p.chromium.launch() as browser:
            started = time.monotonic()
            with pytest.raises(look.LaunchFailed, match=r"/app.js \(500\)") as error:
                ui_capture.setup_app(browser, "http://127.0.0.1:32101", "await new Promise(() => {})")
            assert error.value.kind == "setup" and time.monotonic() - started < 12


def test_one_success_keeps_remaining_screens(preview, monkeypatch):
    w, run, launch, _ = preview
    run["proposed"]["routes"] = [dict(HOME, name=str(n), size=[800, 600]) for n in range(5)]
    launch.return_value = nullcontext((Mock(), "http://local"))
    monkeypatch.setattr(ui_scan, "port", lambda _: 1234)
    monkeypatch.setattr(ui, "detected", lambda *a, **kw: [])
    bad = refactor.Stop("ready", "broken")
    bad.fatal_scripts = ["/app.js (500)"]
    good = nullcontext(({}, [], False))
    monkeypatch.setattr(ui, "captured", Mock(side_effect=[bad, good, bad, bad, good]))
    previews = ui_steps._preview(w, run)
    assert not previews["fault"] and len(previews["screens"]) == 5


def test_two_owned_servers(tmp_path):
    (tmp_path / "serve.py").write_text("""
from http.server import HTTPServer, BaseHTTPRequestHandler
import os, sys, pathlib, urllib.request
port, api = int(os.environ['PORT']), int(os.environ['API_PORT'])
backend = sys.argv[1] == 'backend'
if backend:
    assert port == api
else:
    assert port != api
    assert urllib.request.urlopen(f'http://127.0.0.1:{api}/health').status == 200
    pathlib.Path('api').write_text(str(api))
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200 if not backend or self.path == '/health' else 404)
        self.end_headers()
HTTPServer(('127.0.0.1', port), Handler).serve_forever()
""", encoding="utf8")
    profile = {"backend": {"command": PYTHON + " serve.py backend", "ready": "/health"}}
    with ui_scan.application(tmp_path, PYTHON + " serve.py front", tmp_path, look.never, profile) as url:
        first = ui_scan.app_log()
        assert "/health" in first and "GET / HTTP" in first
        with urlopen(url + "/another") as response:
            assert response.status == 200
        assert first in ui_scan.app_log() and "/another" in ui_scan.app_log()
        ports = [urlsplit(url).port, int((tmp_path / "api").read_text())]
        assert all(look.listeners(p) for p in ports)
    deadline = time.monotonic() + 10
    while any(look.listeners(p) for p in ports) and time.monotonic() < deadline:
        time.sleep(0.2)
    assert not any(look.listeners(p) for p in ports)


def test_ipv6_only_early_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(look, "READY_SECONDS", 20)
    with pytest.raises(look.LaunchFailed, match="--host 127.0.0.1") as err:
        port = "$env:PORT" if os.name == "nt" else "$PORT"
        with look.served(tmp_path, PYTHON + f" -m http.server {port} --bind ::1", tmp_path):
            pytest.fail("IPv6-only server accepted")
    assert err.value.kind == "bind"


def test_real_browser_overlays_and_fixture_boundary(tmp_path):
    root = tmp_path / "tree"
    root.mkdir()
    (root / "demo.txt").write_text("sample", encoding="utf8")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "private").write_text("secret", encoding="utf8")
    try:
        (root / "link").symlink_to(outside, target_is_directory=True)
    except OSError:
        import _winapi
        _winapi.CreateJunction(str(outside), str(root / "link"))
    origin = "http://127.0.0.1:32101"
    api = "http://127.0.0.1:32102"
    mocks = [{"url": "/", "body": "<p>Home</p>", "content_type": "text/html"},
             {"url": "**/items", "json": [1]}, {"url": "/file", "file": "demo.txt"},
             {"url": "/blocked", "file": "link/private"}, {"ws": "**/events"},
             {"url": "/save*", "method": "POST", "body": "saved", "status": 201}]
    script = """
        if ((await $ui.json('/items'))[0] !== 1) throw Error('setup');
        if (await (await $ui.fixture('demo.txt')).text() !== 'sample') throw Error('fixture');
    """
    route = {**HOME, "mocks": [{"url": "/items", "json": [2]}], "ready": """
        if ((await $ui.json('/items'))[0] !== 2) throw Error('priority');
        if (await (await fetch('/file')).text() !== 'sample') throw Error('file');
        for (const path of ['..','../outside/private','link/private','C:/x','/absolute']) {
            if ((await $ui.fixture(path)).status !== 403) throw Error(path);
        }
        if ((await fetch('/blocked')).status !== 403) throw Error('escaped');
        const r = await fetch('http://localhost:32102/save?x=1', {
            method:'POST', headers:{'Content-Type':'application/json'}, body:'{}', credentials:'include'
        });
        if (r.status !== 201 || await r.text() !== 'saved') throw Error('CORS');
        await new Promise((resolve,reject) => {
            const ws = new WebSocket('ws://127.0.0.1:32102/events');
            ws.onopen = resolve;
            ws.onerror = () => reject(Error('socket'));
        });
    """}
    with sync_playwright() as p, ui_mocks.session(root, mocks, api):
        browser = p.chromium.launch()
        ui_capture.setup_app(browser, origin + "/", script)
        with ui_capture.captured(browser, origin, route, 375, None) as (kept, errors, _):
            assert kept["text"] == ["Home"] and not errors
        page = browser.new_page()
        page.route("https://outside.invalid/**", lambda r: r.fulfill(body="outside"))
        ui_mocks.install(page, origin)
        assert page.goto("https://outside.invalid/items").text() == "outside"
        page.close()
        page = browser.new_page()
        ui_mocks.install(page, origin, [{"url": "/bad", "status": 503, "body": "error"}])
        page.goto(origin)
        pending, failures = ui_capture._watch(page, origin, [], api + "/")
        page.evaluate("fetch('http://localhost:32102/bad').then(r=>r.text())")
        assert not pending and "503" in failures[-1]
        browser.close()


def test_success_after_repair_and_halt_during_repair(preview, monkeypatch):
    w, run, launch, asked = preview
    launch.side_effect = [refactor.Stop("app", "setup failure", "setup"), nullcontext((Mock(), "http://local"))]
    monkeypatch.setattr(ui_scan, "parallel", lambda: False)
    monkeypatch.setattr(ui_scan, "port", lambda _: 1234)
    monkeypatch.setattr(ui, "captured", lambda *a, **kw: nullcontext(({}, [], False)))
    monkeypatch.setattr(ui, "detected", lambda *a, **kw: [])
    result = ui_steps.previewed(w, run)
    assert result["proposed"]["command"] == "second"
    assert result["previews"]["screens"][0]["parts"]["375"]["done"]
    assert launch.call_count == 2 and asked.call_count == 1
    launch.side_effect = refactor.Stop("app", "different failure", "bind")
    asked.side_effect = lambda *a, **kw: w.halt.set()
    with pytest.raises(refactor.Stop, match="cancelled"):
        ui_steps.previewed(w, run)
    assert launch.call_count == 3 and run["proposed"]["command"] == "second"


def test_backend_failure_keeps_log(tmp_path):
    (tmp_path / "fail.py").write_text("print('api crashed')\nraise SystemExit(2)", encoding="utf8")
    profile = {"backend": {"command": PYTHON + " fail.py"}}
    with pytest.raises(look.LaunchFailed, match="backend") as error:
        with ui_scan.application(tmp_path, "unused", tmp_path, look.never, profile):
            pytest.fail("frontend started")
    assert error.value.kind == "exited" and "api crashed" in str(error.value)


def test_optional_backend_ready_defaults_only_for_empty_strings_and_null():
    for ready in (None, ""):
        profile = ui.profile_shape({**PROFILE, "backend": {"command": "python api.py", "ready": ready}})
        assert profile["backend"]["ready"] == "/"
    with pytest.raises(ValueError, match="backend ready"):
        ui.profile_shape({**PROFILE, "backend": {"command": "python api.py", "ready": 0}})


@pytest.mark.skipif(os.name != "nt", reason="PowerShell contract")
def test_install_refusal_has_no_literal_target_hint(monkeypatch):
    monkeypatch.setattr(shell, "resolve", Mock(side_effect=shell.Refusal(shell.INSTALL_CONTROL)))
    with pytest.raises(ValueError, match=shell.INSTALL_CONTROL) as error:
        ui.profile_shape(PROFILE)
    assert "literal executable" not in str(error.value)


def test_new_setup_failure_after_ready_repair_uses_remaining_attempt(preview, monkeypatch):
    w, run, launch, asked = preview
    active = nullcontext((Mock(), "http://local"))
    launch.side_effect = [active, refactor.Stop("app", "setup typo", "setup"), active]
    monkeypatch.setattr(ui_scan, "parallel", lambda: False)
    monkeypatch.setattr(ui_scan, "port", lambda _: 1234)
    monkeypatch.setattr(ui, "detected", lambda *a, **kw: [])
    monkeypatch.setattr(ui, "captured", Mock(side_effect=[
        refactor.Stop("ready", "missing"), refactor.Stop("ready", "missing"),
        nullcontext(({}, [], False)), nullcontext(({}, [], False))]))
    result = ui_steps.previewed(w, run)
    assert asked.call_count == 2 and "setup typo" in asked.call_args.args[3]
    assert result["previews"]["screens"][0]["parts"]["375"]["done"]


@pytest.mark.skipif(os.name != "nt", reason="PowerShell contract")
def test_literal_start_job_is_refused_by_profile():
    command = "Start-Job { python api.py }; npm run dev"
    shell.resolve("gate", command=command)
    with pytest.raises(ValueError, match="별도 프로세스"):
        ui.profile_shape({**PROFILE, "command": command})


def test_live_setup_keeps_mock_session_across_browser_thread(tmp_path, monkeypatch):
    origin = "http://localhost:3000"
    api = "http://localhost:3001"
    page = Mock()

    def setup(*args, **kwargs):
        assert ui_mocks.install(page, origin) == api

    monkeypatch.setattr(ui_capture, "setup_app", setup)
    with ThreadPoolExecutor(1) as pool, ui_mocks.session(tmp_path, [{"ws": "/events"}], api):
        monkeypatch.setattr(ui_live.ui_browser, "run", lambda fn: pool.submit(fn, Mock()).result())
        ui_live._setup(origin, "init()", threading.Event())
    page.route_web_socket.assert_called_once()


def test_null_mocks_are_omitted_and_invalid_json_keeps_prior_errors():
    body = ui.Profile(**{**PROFILE, "mocks": None, "routes": [{**HOME, "mocks": None}]})
    assert ui.profile_shape(body.model_dump()) == ui.profile_shape(PROFILE)
    for value in (float("nan"), float("inf"), object()):
        with pytest.raises(ValueError) as error:
            ui.profile_shape({**PROFILE, "command": "", "mocks": [{"url": "/x", "json": value}]})
        assert "command" in str(error.value) and "mocks" in str(error.value)


def test_relaunch_resets_phase_and_reports_capture_fault_over_detection(preview, monkeypatch):
    w, run, launch, asked = preview
    phases = []

    def start(*args):
        phases.append(w.phase)
        return nullcontext((Mock(), "http://local"))

    launch.side_effect = start
    monkeypatch.setattr(ui_scan, "parallel", lambda: False)
    monkeypatch.setattr(ui_scan, "port", lambda _: 1234)
    monkeypatch.setattr(ui, "detected", Mock(side_effect=refactor.Stop("detect", "scanner unavailable")))
    captured = [nullcontext(({}, [], False)), refactor.Stop("ready", "missing control")]
    monkeypatch.setattr(ui, "captured", Mock(side_effect=captured * 2))
    ui_steps.previewed(w, run)
    assert phases == ["preview", "preview"]
    prompt = asked.call_args.args[3]
    assert "missing control" in prompt and "scanner unavailable" not in prompt


def test_external_frame_without_headers_cannot_read_loopback_data(tmp_path):
    origin = "http://127.0.0.1:32101"
    external = "https://outside.invalid/frame"
    paths = ["/__ui_fixture__/sample.js", "/mock.js"]
    (tmp_path / "sample.js").write_text("// sample", encoding="utf8")
    mocks = [{"url": "/mock.js", "body": "// mock", "content_type": "application/javascript"},
             {"url": "/", "body": f'<iframe src="{external}"></iframe>', "content_type": "text/html"}]
    scripts = "".join(f'<script referrerpolicy="no-referrer" src="{origin}{path}"></script>' for path in paths)
    rejected = []

    def fallback(route):
        req = route.request
        rejected.append((urlsplit(req.url).path, req.headers.get("origin"), req.headers.get("referer")))
        route.fulfill(status=403)

    with sync_playwright() as p, ui_mocks.session(tmp_path, mocks):
        browser = p.chromium.launch()
        page = browser.new_page()
        page.route(origin + "/**", fallback)
        page.route(external, lambda r: r.fulfill(body=scripts, content_type="text/html"))
        ui_mocks.install(page, origin)
        page.goto(origin)
        assert sorted(rejected) == [(path, None, None) for path in paths]
        assert page.goto(origin + paths[0]).status == 403
        browser.close()


def test_mock_request_checks_headers_and_blank_frame_owner():
    local = "http://localhost:3000"
    owner = SimpleNamespace(url=local)
    req = SimpleNamespace(url=local + "/items", headers={}, is_navigation_request=lambda: False,
                          frame=SimpleNamespace(url="about:blank", parent_frame=owner))
    assert ui_mocks._local_request(req, False)
    for key in ("origin", "referer"):
        req.headers = {key: "https://outside.invalid"}
        assert not ui_mocks._local_request(req, False)
    req.headers = {}
    owner.url = "https://outside.invalid"
    assert not ui_mocks._local_request(req, False)
    del req.frame
    assert not ui_mocks._local_request(req, False)


def test_sparse_preview_and_shoot_include_live_audit_and_only_used_empty_mocks(preview, tmp_path, monkeypatch):
    w, run, launch, asked = preview
    html = ("<style>main{width:400px}p{height:44px;margin:0 0 40px;color:#eee}span{display:inline-block;"
            "width:80px;overflow:hidden;white-space:nowrap}</style>"
            "<header><button>One</button><button>Two</button><button>Three</button></header>"
            "<main><p>" + "a"*32 + "</p><p>" + "b"*32 + "</p><span>" + "c"*20 +
            "</span><span>" + "d"*20 + "</span><button>Test</button></main>")
    mocks = [{"url": "/", "body": html, "content_type": "text/html"},
             {"url": "/unused", "json": []}, {"url": "/another", "json": []},
             {"url": "**/comic-choice-comparisons", "json": {"comparisons": []}}]
    route = {**HOME, "ready": "await $ui.json('/comic-choice-comparisons'); await $ui.json('/another')"}
    run["proposed"] = ui.profile_shape({**PROFILE, "routes": [route], "mocks": mocks})
    asked.side_effect = None
    asked.return_value = run["proposed"]
    monkeypatch.setattr(ui_scan, "parallel", lambda: False)
    monkeypatch.setattr(ui_scan, "port", lambda _: 1)
    monkeypatch.setattr(ui, "detected", lambda *a, **kw: [])
    monkeypatch.setattr(ui, "WIDTHS", ui.SEEN)
    with sync_playwright() as p, ui_mocks.session(tmp_path, mocks):
        browser = p.chromium.launch()
        url = "http://127.0.0.1:32101"
        launch.return_value = nullcontext((browser, url))
        card = ui_steps.previewed(w, run)["previews"]["screens"][0]
        _, findings, kept = ui.taken(w, browser, url, tmp_path, route, lambda width: tmp_path / f"{width}.png")
        browser.close()
    assert asked.call_count == 1 and asked.call_args.args[2] == "preview:repair"
    prompt = asked.call_args.args[3]
    assert "For blank-canvas screens" in prompt and "realistic sample items or use ready" in prompt
    diagnostics = json.loads(prompt.splitlines()[-1])["diagnostics"]["screens"][0]
    pc = diagnostics["sparse"]["1920"]
    assert pc["empty_mocks"] == [{"endpoint": "GET /comic-choice-comparisons", "empty_fields": ["comparisons"]},
                                 {"endpoint": "GET /another", "empty_fields": ["$"]}]
    m = pc["metrics"]
    assert m["main_leaves"] == 5 and m["main_controls"] == 1 and m["main_inputs"] == 0
    assert m["main_text_chars"] == 108  # Plus 11 header characters and three header buttons.
    assert .017 < m["main_area_ratio"] < .021 and .034 < m["main_bbox_coverage"] < .04
    assert "metrics" not in kept["1920"]
    for rows in (card["findings"], findings):
        assert {f["rule"] for f in rows if f["source"] == "audit"} >= {
            "blank-canvas", "low-contrast", "text-overflow", "undersized-touch-target"}
        assert rows[0]["tier"] == "floor" and rows[0]["rule"] == "blank-canvas" and rows[0]["widths"] == [1920]
        assert not any(f.get("rule") in ("missing-design-contract", "fallback-system-font") for f in rows)
