"""The `[화면 개선]` diagnosis (`docs/plans/ui-improve/0-overview.md`, step 1): the profile and critique blocks a
model writes, the detector's findings in Hallmark's tiers, and the shots served only to their own repository."""

import json
import subprocess
import sys
import threading
from unittest.mock import Mock, patch

import pytest

from main import app as main_app
from main import channels as chat_channels
from main import refactor, runtime, ui_candidates, ui_critic, ui_improve, ui_steps
from test_main import _repo, client, no_machine_settings  # noqa: F401 — the fixture is autouse


def test_a_profile_names_one_command_and_distinct_routes_on_the_apps_own_origin():
    got = ui_improve.profile_shape({"command": " npm run dev -- --port $env:PORT ",
                                    "routes": [{"name": "Home", "path": "/"}, {"name": "Settings", "path": "/settings"}]})
    assert got == {"command": "npm run dev -- --port $env:PORT", "note": "", "seed": "",
                   "routes": [{"name": "Home", "path": "/"}, {"name": "Settings", "path": "/settings"}]}
    # One page, two screens: the panel its button opens is the same path with a `ready` script.
    panel = ui_improve.profile_shape({"command": "x", "seed": "e2e/seed.json", "routes": [
        {"name": "Watch", "path": "/"}, {"name": "Summary", "path": "/", "ready": " document.body.click() "}]})
    assert panel["seed"] == "e2e/seed.json" and panel["routes"][1] == {
        "name": "Summary", "path": "/", "ready": "document.body.click()"}
    refused = [
        {"command": "a\nb", "routes": [{"name": "Home", "path": "/"}]},              # two commands
        {"command": "x", "routes": []},                                                # no screen
        {"command": "x", "routes": [{"name": "Out", "path": "//evil.test/"}]},        # another origin
        {"command": "x", "routes": [{"name": "Out", "path": "http://evil.test/"}]},
        {"command": "x", "routes": [{"name": "A", "path": "/"}, {"name": "A", "path": "/b"}]},   # the critic keys by name
        {"command": "x", "routes": [{"name": "A", "path": "/"}, {"name": "B", "path": "/"}]},
        {"command": "x", "routes": [{"name": str(n), "path": f"/{n}"} for n in range(ui_improve.MAX_ROUTES + 1)]},
        {"command": "x", "routes": [{"name": "A", "path": "/", "ready": "x" * (ui_improve.READY + 1)}]},
        {"command": "x", "routes": [{"name": "A", "path": "/", "ready": "a()"}, {"name": "B", "path": "/", "ready": "a()"}]},
        *({"command": "x", "seed": s, "routes": [{"name": "A", "path": "/"}]}
          for s in ("../seed.json", "C:/seed.json", "e2e/seed.txt", 3,   # the repository's own JSON file
                    "\\Users\\x\\seed.json", "C:seed.json", "/etc/seed.json", "e2e\\..\\..\\seed.json")),
        *({"command": "x", "routes": [{"name": "A", "path": "/", "size": s}]}   # the host's window, `[width, height]`
          for s in ([800], [800, 64, 1], ["800", 64], [800.5, 64], [True, 64], [100, 64], [800, 10], "800x64")),
    ]
    assert ui_improve.profile_shape({"command": "x", "routes": [{"name": "A", "path": "/", "size": [800, 64]}]})[
        "routes"] == [{"name": "A", "path": "/", "size": [800, 64]}]
    for value in refused:
        with pytest.raises(ValueError):
            ui_improve.profile_shape(value)


def test_a_critique_judges_each_screens_composition_and_a_finding_names_a_shot_screen_width_and_tier():
    assert f"shots at {ui_improve.SEEN[0]} px" in ui_improve.SYSTEM and "1440 px" not in ui_improve.SYSTEM
    names = {"Home": [["testid:save", "text:Save"]]}   # each screen's controls by their keys
    verdict = [{"screen": "Home", "wrong": True, "label": "Leads with settings", "why": "The orders sit below",
                "actions": [{"do": "Save the order", "keys": ["testid:save"]}]}]
    good = [{"screen": "Home", "width": 1920, "tier": "reflex", "label": "Headings carry a needless eyebrow",
             "what": "Eyebrow over every heading", "fix": "Drop it"}]
    assert ui_critic.critique_shape({"composition": verdict, "findings": good}, names) == (
        {"Home": {"wrong": True, "label": "Leads with settings", "why": "The orders sit below",
                  "actions": [{"id": 1, "do": "Save the order", "keys": ["testid:save"]}]}},
        [{"source": "critic", "tier": "reflex", "screen": "Home", "widths": [1920],
          "label": "Headings carry a needless eyebrow", "what": "Eyebrow over every heading", "fix": "Drop it"}])
    for bad in ({**good[0], "screen": "Nope"}, {**good[0], "width": 1000}, {**good[0], "tier": "high"},
                {**good[0], "fix": ""}, {**good[0], "label": ""}, {**good[0], "label": "x" * 200}):
        with pytest.raises(ValueError):
            ui_critic.critique_shape({"composition": verdict, "findings": [bad]}, names)
    for bad in ([], [{**verdict[0], "wrong": "yes"}], [{**verdict[0], "why": ""}], [*verdict, *verdict],
                [{**verdict[0], "actions": None}], [{**verdict[0], "actions": [{"do": "Save", "keys": ["#2"]}]}]):
        with pytest.raises(ValueError):   # a verdict for every screen, plainly wrong or not
            ui_critic.critique_shape({"composition": bad, "findings": []}, names)
    with pytest.raises(ValueError):
        ui_critic.critique_shape(good, names)   # the findings alone, as before the verdict
    assert ui_critic.critique_shape({"composition": verdict, "findings": []}, names)[1] == []


def test_detector_findings_take_hallmarks_tiers_and_merge_across_widths():
    assert ui_improve.tier("low-contrast", "warning") == "floor"   # contrast is Floor whatever its severity
    assert ui_improve.tier("script-error", "error") == "floor"
    assert ui_improve.tier("kicker-above-heading", "warning") == "reflex"
    assert ui_improve.tier("straggler", "advisory") == "finish"
    rows = [{"source": "detect", "tier": "reflex", "rule": "r", "what": "w", "where": "s", "widths": [1920]},
            {"source": "detect", "tier": "reflex", "rule": "r", "what": "w", "where": "s", "widths": [375]},
            {"source": "page", "tier": "floor", "what": "overflow", "widths": [320]}]
    assert ui_improve.merged(rows) == [rows[2], {**rows[0], "widths": [375, 1920]}]
    detected = dict(rows[0], rule="low-contrast", tier="floor", widths=[375, 1920])
    audit = dict(detected, source="audit", what="poor contrast", widths=[375])
    assert ui_improve.merged([detected, audit]) == [audit, dict(detected, widths=[1920])]


def test_detect_reads_findings_from_exit_2_and_stops_on_a_scan_that_failed(tmp_path):
    found = [{"antipattern": "gradient-text", "name": "Gradient text", "description": "d", "severity": "warning",
              "snippet": "s"}]

    popen = subprocess.Popen

    def ran(code, out):
        return patch.object(ui_improve.subprocess, "Popen", side_effect=lambda argv, **kwargs: popen(
            [sys.executable, "-c", "import sys; print(sys.argv[1]); sys.stderr.write('boom'); sys.exit(int(sys.argv[2]))",
             out, str(code)], **kwargs))

    with patch.object(ui_improve.ui_scan, "engine", return_value=["npx", "--yes", ui_improve.IMPECCABLE]):
        with ran(2, json.dumps(found)) as run:
            got = ui_improve.detected(tmp_path, 12345, 375)
        argv, env = run.call_args.args[0], run.call_args.kwargs["env"]
        assert argv[-4:] == ["detect", "--json", "--cdp", "12345"]
        assert env["DO_NOT_TRACK"] == "1"
        assert got == [{"source": "detect", "tier": "reflex", "rule": "gradient-text", "name": "Gradient text",
                        "what": "d", "where": "s", "widths": [375]}]
        with ran(1, ""), pytest.raises(refactor.Stop):   # a page it could not scan is never a clean page
            ui_improve.detected(tmp_path, 12345, 375)


@pytest.mark.parametrize("cancel", [True, False])
@pytest.mark.parametrize("fallback", [False, True])
def test_detect_ends_its_process_tree_and_reaps_the_child_on_cancel_or_timeout(tmp_path, monkeypatch, cancel, fallback):
    halt = threading.Event()
    child = Mock()
    child.poll.return_value = None
    job = object()

    def waited(timeout=None):
        if timeout is not None and timeout < 1:
            halt.set()
            raise subprocess.TimeoutExpired("detect", timeout)
        if timeout == 1 and fallback:
            raise subprocess.TimeoutExpired("detect", timeout)

    child.wait.side_effect = waited
    child.kill.side_effect = PermissionError("already terminating")
    monkeypatch.setattr(ui_improve, "DETECT_SECONDS", 180 if cancel else 0)
    with patch.object(ui_improve.ui_scan.shutil, "which", return_value="npx"), \
         patch.object(ui_improve.subprocess, "Popen", return_value=child), \
         patch.object(ui_improve.process, "contained", return_value=job), \
         patch.object(ui_improve.process, "resumed"), \
         patch.object(ui_improve.process, "terminated") as terminated, \
         pytest.raises(refactor.Stop) as stopped:
        ui_improve.detected(tmp_path, 12345, 375, halt=halt)
    assert stopped.value.reason == ("cancelled" if cancel else "detect")
    terminated.assert_called_once_with(job)
    assert child.kill.call_count == int(fallback)
    assert child.wait.call_args.kwargs == {}, "The child is reaped after its tree is killed"
    if cancel:
        assert child.wait.call_args_list[0].kwargs["timeout"] <= 0.1


@pytest.mark.parametrize("stage", ["uncontained", "contained", "waited"])
def test_detect_cleans_up_when_containment_fails_or_a_stop_arrives_at_a_boundary(tmp_path, stage):
    halt, child, job = threading.Event(), Mock(), object()
    child.kill.side_effect = PermissionError("already terminating")

    def contained(proc):
        if stage == "contained":
            halt.set()
        return None if stage == "uncontained" else job

    def waited(timeout=None):
        if stage == "waited" and timeout is not None and timeout < 1:
            halt.set()

    child.wait.side_effect = waited
    with patch.object(ui_improve.ui_scan.shutil, "which", return_value="npx"), \
         patch.object(ui_improve.subprocess, "Popen", return_value=child), \
         patch.object(ui_improve.process, "contained", side_effect=contained), \
         patch.object(ui_improve.process, "resumed") as resumed, \
         patch.object(ui_improve.process, "terminated") as terminated, \
         pytest.raises(refactor.Stop) as stopped:
        ui_improve.detected(tmp_path, 12345, 375, halt=halt)
    assert stopped.value.reason == ("detect" if stage == "uncontained" else "cancelled")
    assert resumed.call_count == int(stage == "waited")
    terminated.assert_called_once_with(None if stage == "uncontained" else job)
    assert child.kill.call_count == int(stage == "uncontained")
    assert child.wait.call_args.kwargs == {}, "Even a failed kill must reap the child"


def test_detect_starts_nothing_after_a_stop(tmp_path):
    halt = threading.Event()
    halt.set()
    with patch.object(ui_improve.subprocess, "Popen") as popen, pytest.raises(refactor.Stop) as stopped:
        ui_improve.detected(tmp_path, 12345, 375, halt=halt)
    assert stopped.value.reason == "cancelled"
    popen.assert_not_called()


def test_a_repositorys_shots_are_served_to_it_and_to_no_other(tmp_path):
    repo, other = _repo(tmp_path), tmp_path / "other"
    other.mkdir()
    png = b"\x89PNG\r\n\x1a\n"
    runs = tmp_path / "runs"
    shot = runs / repo.name / "r1" / "shots" / "1-1920.png"
    shot.parent.mkdir(parents=True)
    shot.write_bytes(png)
    web = client()
    # pytest's folders sit in the system's temporary folder, which `/api/image` serves for agents' captures.
    with patch.object(chat_channels, "repo_for", side_effect=lambda n: {"proj": repo, "other": other}.get(n)), \
         patch.object(ui_improve, "RUNS", runs), patch.object(main_app.tempfile, "gettempdir", lambda: str(other)):
        assert web.get("/api/image", params={"repo": "proj", "path": str(shot)}).content == png
        assert web.get("/api/image", params={"repo": "other", "path": str(shot)}).status_code == 404


PAGE = """<!doctype html><html><body style="margin:0">
<h1>Orders</h1><a href="/new">New order</a><input name="q"><button data-testid="go">Search</button>
<div style="width:360px">wider than the smallest phone</div></body></html>"""
SERVE = ("import http.server, os\nhttp.server.HTTPServer(('127.0.0.1', int(os.environ['PORT'])),"
         " http.server.SimpleHTTPRequestHandler).serve_forever()\n")


FED = ("import http.server, os\n"
       "class H(http.server.SimpleHTTPRequestHandler):\n"
       "    def do_POST(self):\n"
       "        n = int(self.headers.get('Content-Length') or 0)\n"
       "        open('posted.log', 'ab').write(self.rfile.read(n) + b'\\n')\n"
       "        self.send_response(200); self.end_headers()\n"
       "http.server.HTTPServer(('127.0.0.1', int(os.environ['PORT'])), H).serve_forever()\n")
WINDOW = ("<!doctype html><title>companion</title><main id='out'></main><script>"
          "window.report = (r) => { document.getElementById('out').innerHTML = '<h1>' + r.text + '</h1>' }</script>")


def test_a_screen_its_host_fills_is_seeded_then_made_ready_before_its_shot(tmp_path):
    """A window a path alone leaves empty: the seed file goes to the app once it answers, the route's `ready`
    script calls what the host would, and the shot and its kept record show what it filled. A script that throws
    stops the run naming the screen. The app and the browser are real."""

    import sys

    from playwright.sync_api import sync_playwright

    (tmp_path / "serve.py").write_text(FED, encoding="utf-8")
    (tmp_path / "companion.html").write_text(WINDOW, encoding="utf-8")
    (tmp_path / "e2e").mkdir()
    (tmp_path / "e2e" / "fill.json").write_text(json.dumps(
        [{"method": "POST", "path": "/jobs", "body": {"title": "Attention"}}]), encoding="utf-8")
    profile = ui_improve.profile_shape({"command": f'& "{sys.executable}" serve.py', "seed": "e2e/fill.json",
                                        "routes": [{"name": "Explain", "path": "/companion.html",
                                                    "ready": "window.report({text: 'Why attention scales'})"}]})
    route = profile["routes"][0]
    with ui_improve.tempfile.TemporaryDirectory() as data, sync_playwright() as p, \
            ui_improve.oneshot_look.served(tmp_path, profile["command"], ui_improve.Path(data)) as url:
        ui_improve.oneshot_look.seeded(tmp_path, url, profile["seed"])
        browser = p.chromium.launch()
        try:
            kept, errors, _ = ui_improve.shoot(browser, url, route, 375, tmp_path / "filled.png")
            # An API's "none yet" 404 is the app's answer, not a fault; a picture that cannot load is, by its address.
            _, broken, _ = ui_improve.shoot(browser, url, {**route, "ready": route["ready"] + (
                "; await fetch('/summary-not-yet'); const i = new Image(); i.src = '/gone.png'; document.body.append(i);"
                " await new Promise((r) => { i.onerror = r })")}, 375, tmp_path / "broken.png")
            assert broken == [f"그림을 불러오지 못했다 (404) {url}/gone.png"]
            # One with no answer at all, from a port nothing listens on, names its address and why.
            import socket

            with socket.socket() as closed:
                closed.bind(("127.0.0.1", 0))
                away = f"http://127.0.0.1:{closed.getsockname()[1]}/away.png"
                _, refused, _ = ui_improve.shoot(browser, url, {**route, "ready": route["ready"] + (
                    f"; const i = new Image(); i.src = '{away}'; document.body.append(i);"
                    " await new Promise((r) => { i.onerror = r })")}, 375, tmp_path / "refused.png")
            assert refused == [f"그림을 불러오지 못했다 (net::ERR_CONNECTION_REFUSED) {away}"]
            with pytest.raises(refactor.Stop) as stop:
                ui_improve.shoot(browser, url, {"name": "Gone", "path": "/no-such.html?user=private"}, 375,
                                 tmp_path / "missing.png")
            assert stop.value.detail == f"화면 주소가 응답하지 않았다 (404) {url}/no-such.html"
            assert not (tmp_path / "missing.png").exists()
            with pytest.raises(ui_improve.refactor.Stop) as stop:
                ui_improve.shoot(browser, url, {**route, "ready": "window.nothing()"}, 375, tmp_path / "x.png")
            assert stop.value.reason == "ready" and "`Explain` 의 준비 단계가 실패했다" in stop.value.detail
            with pytest.raises(ui_improve.refactor.Stop) as stop:   # an error whose message reads like success
                ui_improve.shoot(browser, url, {**route, "ready": "throw new Error('ok')"}, 375, tmp_path / "w.png")
            assert stop.value.detail.endswith("— ok")
            with patch.object(ui_improve, "READY_MS", 500), pytest.raises(ui_improve.refactor.Stop) as stop:
                ui_improve.shoot(browser, url, {**route, "ready": "await new Promise(() => {})"}, 375,
                                 tmp_path / "y.png")   # a promise that never settles
            assert "준비 단계가 실패했다" in stop.value.detail and "끝나지 않았다" in stop.value.detail
            with patch.object(ui_improve, "READY_MS", 500), pytest.raises(ui_improve.refactor.Stop) as stop:
                ui_improve.shoot(browser, url, {**route, "ready": "while (true) {}"}, 375,
                                 tmp_path / "z.png")   # a script that never yields: the deadline is outside it
            assert "끝나지 않았다" in stop.value.detail
            script = ("console.error('console crash'); console.error('console crash');"
                      "setTimeout(() => { throw new Error('page crash') }, 0); await new Promise(() => {})")
            with patch.object(ui_improve, "READY_MS", 500), pytest.raises(refactor.Stop) as stop:
                ui_improve.shoot(browser, url, {**route, "ready": script}, 375, tmp_path / "crash.png")
            assert "page crash" in stop.value.detail and stop.value.detail.count("console crash") == 1
            assert sum(len(c.pages) for c in browser.contexts) == 0   # the pages closed with them
        finally:
            browser.close()
        with pytest.raises(ValueError, match="저장소 밖"):   # however the name was let through, never read
            ui_improve.oneshot_look.seeded(tmp_path / "e2e", url, "../serve.py.json")
    assert json.loads((tmp_path / "posted.log").read_text(encoding="utf-8")) == {"title": "Attention"}
    assert "Why attention scales" in kept["text"] and kept["headings"] == [["#1", True]] and not errors
    assert (tmp_path / "filled.png").is_file()


def test_ready_errors_are_deduplicated_and_bounded():
    page = Mock()
    page.evaluate.side_effect = [None, "ready failed"]
    errors = ["first error", "first error", "\x1b[31m" + "x" * 600, "third", "fourth", "fifth", "sixth"]
    with pytest.raises(refactor.Stop) as stop:
        ui_improve.readied(page, {"name": "Home", "ready": ""}, errors)
    assert stop.value.reason == "ready" and stop.value.kind == ""
    assert stop.value.detail.count("first error") == 1 and stop.value.detail.endswith("third\nfourth\nfifth")
    assert "sixth" not in stop.value.detail and "\x1b[" not in stop.value.detail
    assert stop.value.detail.count("x") == 395 and "\n...\n" in stop.value.detail


def test_a_reloaded_shot_reports_only_its_current_load_and_ready_errors(tmp_path, monkeypatch):
    monkeypatch.setattr("main.ui_page_audit.audit_page", Mock(return_value={}))
    page, handlers, loads = Mock(), {}, []
    page.on.side_effect = handlers.__setitem__

    def goto(*args, **kwargs):
        loads.append(True)
        for error in ([f"old load error {i}" for i in range(6)] if len(loads) == 1 else ["current load error"]):
            handlers["pageerror"](error)

    def evaluate(script):
        if script.startswith("() => { window.__uiReady"):
            handlers["console"](Mock(type="error", text="old ready error" if len(loads) == 1 else "current ready error"))
        elif script == "() => window.__uiReady":
            return True if len(loads) == 1 else "readiness failed"
        return {} if script == ui_improve.KEPT else 0

    def reach(current, load):
        assert current is page
        for i in range(6):
            handlers["pageerror"](f"old reach error {i}")
        load()

    page.goto.side_effect, page.evaluate.side_effect = goto, evaluate
    with pytest.raises(refactor.Stop) as stop:
        ui_improve.shoot(Mock(new_page=Mock(return_value=page)), "http://scope.test",
                         {"name": "Home", "path": "/", "ready": "prepare()"}, 1280, tmp_path / "shot.png", reach)
    assert len(loads) == 2 and stop.value.reason == "ready"
    assert "current load error" in stop.value.detail and "current ready error" in stop.value.detail
    assert "old " not in stop.value.detail
    page.close.assert_called_once()


@pytest.mark.parametrize("cancelled", [False, True])
def test_launch_failure_classification_reaches_the_stop_unless_cancelled(tmp_path, cancelled):
    worker = Mock(halt=threading.Event())
    if cancelled:
        worker.halt.set()
    failure = ui_improve.oneshot_look.LaunchFailed("exited", "compiler error")
    with patch.object(ui_improve.oneshot_look, "served", side_effect=failure), pytest.raises(refactor.Stop) as stop:
        with ui_improve.launched(worker, tmp_path, {"command": "unused"}):
            pytest.fail("the launch must fail")
    assert stop.value.reason == ("cancelled" if cancelled else "app")
    assert stop.value.kind == ("" if cancelled else "exited") and stop.value.detail == "compiler error"


def test_a_diagnosis_shoots_every_width_keeps_the_wiring_and_hands_the_critic_two_widths(tmp_path):
    """The base commit's app, started from its own worktree: eight shots a screen, the kept record, the page's own
    findings, then the critic's turn with the desktop and phone shots; the worktree goes when the run is done.
    The detector and the model are stand-ins; the app, the browser and git are real."""

    import sys

    repo = _repo(tmp_path)
    (repo / "index.html").write_text(PAGE, encoding="utf-8")
    (repo / "serve.py").write_text(SERVE, encoding="utf-8")
    (repo / "web" / "node_modules" / "dep").mkdir(parents=True)
    (repo / "web" / "node_modules" / "dep" / "index.js").write_text("installed\n", encoding="utf-8")
    (repo / "web" / "package.json").write_text("{}", encoding="utf-8")
    (repo / ".gitignore").write_text("node_modules/\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-qm", "page"], check=True)
    runs, sent = tmp_path / "runs", []

    def turn(w, run, text, system, where, images=(), **options):
        sent.append(images)
        assert (where / "index.html").is_file() and system == ui_improve.SYSTEM
        assert "testid:go · text:Search" in text   # the controls the actions are named by
        return ('```ui-critique\n{"composition": [{"screen": "Orders", "wrong": true, "label": "c", "why": "y", '
                '"actions": [{"do": "search", "keys": ["testid:go"]}]}], '
                '"findings": [{"screen": "Orders", "width": 1920, "tier": "reflex", "label": "l", "what": "w", '
                '"fix": "f"}]}\n```')

    run = {"id": "run-0001", "spent": {"seconds": 0.0, "calls": 0, "tokens": 0, "unknown": False},
           "created": 0, "state": "running", "phase": "base", "role": {"model": "opus", "effort": "high"}}
    with patch.object(ui_improve, "RUNS", runs), patch.object(ui_improve, "detected", return_value=[]), \
         patch.object(ui_improve.refactor, "turn", side_effect=turn), \
         patch.object(ui_improve, "place", lambda r, rid: tmp_path / "wt" / rid):
        ui_improve.improvement.atomic(ui_improve.file_of(repo.name, run["id"]), run)
        w = ui_improve.Worker(repo, run)
        run = ui_improve.based(w, ui_improve.load(repo.name, run["id"]))
        taken = tmp_path / "wt" / "run-0001" / "web" / "node_modules"
        assert (taken / "dep" / "index.js").read_text(encoding="utf-8") == "installed\n"   # installed, not fresh
        # What the app writes there stays there: a dev server's cache once landed in the checkout's own install.
        (taken / ".vite").mkdir()
        assert not (repo / "web" / "node_modules" / ".vite").exists()
        # Before the pick, every proposed screen as it is now: a picture, or the error its script met in its place.
        band = {"name": "Band", "path": "/", "size": [400, 64], "ready": "document.body.style.background = 'red'"}
        run = ui_improve.update(repo.name, run["id"], phase="preview", manual_profile=True, proposed=ui_improve.profile_shape({
            "command": f'& "{sys.executable}" serve.py', "note": "", "routes": [
                {"name": "Orders", "path": "/"}, band, {"name": "Broken", "path": "/", "ready": "throw new Error('nope')"}]}))
        # The detector at PC and phone width, once for a host-sized screen: one finding with the widths it showed at.
        side = {"source": "detect", "tier": "reflex", "rule": "r", "name": "n", "what": "w", "where": ""}
        with patch.object(ui_improve, "detected", side_effect=lambda where, port, width, halt: [
                {**side, "widths": [width]}]):
            run = ui_steps.previewed(w, run)
        assert run["phase"] == "confirm" and run["state"] == "waiting" and run["previews"]["fault"] == ""
        orders, shown_band, broken = run["previews"]["screens"]
        assert {**side, "widths": [375, 1920]} in orders["findings"]
        assert {**side, "widths": [400]} in shown_band["findings"]
        assert ui_improve.Path(orders["picture"]).is_file() and "picture" not in broken
        assert "`Broken` 의 준비 단계가 실패했다" in broken["fault"] and broken["fault"].endswith("— nope")
        header = ui_improve.Path(shown_band["picture"]).read_bytes()[16:24]   # the PNG's IHDR width and height
        assert (int.from_bytes(header[:4], "big"), int.from_bytes(header[4:], "big")) == (400, 64)   # the host's size
        with ui_improve.opened(w, tmp_path / "wt" / "run-0001", run["proposed"]) as take:
            shots, _, _ = take(band, lambda width: tmp_path / f"band-{width}.png")
        assert set(shots.values()) == {str(tmp_path / "band-320.png")}   # one shot stands for every width
        assert sorted(map(int, shots)) == list(ui_improve.WIDTHS)
        run = ui_improve.update(repo.name, run["id"], phase="shoot", profile={
            "command": f'& "{sys.executable}" serve.py', "note": "",
            "routes": [{"name": "Orders", "path": "/"}, {"name": "Help", "path": "/no-such-page"}]},
            candidates={"screen": "Orders", "depth": "", "identity": "", "items": []})
        run = ui_improve.shot(w, run)
        assert all(ui_improve.Path(p).is_file() for p in orders["pictures"].values())   # the pick's previews stay
        [screen] = run["screens"]   # only the screen picked at the profile is shot
        assert sorted(map(int, screen["shots"])) == list(ui_improve.WIDTHS)
        assert all(ui_improve.Path(p).is_file() for p in screen["shots"].values())
        # The link, the field and the button are inline: one rendered line between the heading and the box.
        assert screen["kept"] == {"links": 1, "fields": 1, "buttons": 1, "testids": 1, "headings": 1, "text": 3}
        kept = json.loads((runs / repo.name / "run-0001" / "kept.json").read_text(encoding="utf-8"))
        assert kept["Orders"]["375"]["testids"] == [["go", True]] and kept["Orders"]["375"]["links"] == [["/new", True]]
        assert [f["widths"] for f in screen["findings"] if f.get("rule") == "horizontal-overflow"] == [[320]]
        run = ui_critic.critiqued(w, run)
        # The depth question comes next, not a report, with no worktree held while the person reads the verdicts.
        assert (run["phase"], run["state"]) == ("depth", "waiting")
        # A run whose depth was picked with its screens, after a diagnosis, goes on to the concepts in this worktree.
        run = ui_critic.critiqued(w, ui_improve.update(repo.name, "run-0001", candidates={
            **run["candidates"], "depth": "recompose"}, screens=[{**screen, "findings": []}]))
        assert run["phase"] == "identity" and (tmp_path / "wt" / "run-0001").exists()
        ui_improve.removed(repo, "run-0001")
    assert [len(images) for images in sent] == [2, 2]   # 1920 and 375
    assert any(f["source"] == "critic" and f["label"] == "l" for f in run["screens"][0]["findings"])
    assert run["screens"][0]["composition"] == {"wrong": True, "label": "c", "why": "y",
                                                "actions": [{"id": 1, "do": "search", "keys": ["testid:go"]}]}
    assert not (tmp_path / "wt" / "run-0001").exists()
    assert (repo / "web" / "node_modules" / "dep" / "index.js").read_text(encoding="utf-8") == "installed\n"


def test_a_resume_arriving_while_the_concepts_are_confirmed_leaves_the_build_alone(tmp_path):
    """Two windows, or a request sent twice: a resume of a run stopped at the concept question reads and writes
    under the records lock, so one that waited on a confirmation sees the build and is refused rather than undoing
    it."""

    import threading

    repo = tmp_path / "repo"
    repo.mkdir()
    record = {"id": "run-0001", "created": 0, "state": "stopped", "phase": "presets", "stopped": {"reason": "cancelled"},
              "candidates": {"screen": "Home", "depth": "polish", "identity": "A page", "items": [], "concepts": []}}
    answers = []

    def late():
        try:
            answers.append(ui_improve.resume("run-0001")["state"])
        except ui_improve.HTTPException as exc:
            answers.append(exc.status_code)

    with patch.object(ui_improve, "RUNS", tmp_path / "runs"), patch.object(ui_improve, "current_repo", return_value=repo):
        ui_improve.improvement.atomic(ui_improve.file_of(repo.name, "run-0001"), record)
        with ui_improve._files:   # the concepts route's transition, under way when the resume arrives
            waiting = threading.Thread(target=late)
            waiting.start()
            waiting.join(0.5)
            assert waiting.is_alive()   # it waits for the lock rather than acting on what it read
            ui_improve.update(repo.name, "run-0001", state="running", phase="build", stopped=None)
        waiting.join(10)
        final = ui_improve.load(repo.name, "run-0001")
    assert answers == [409] and (final["state"], final["phase"]) == ("running", "build")


def test_one_open_diagnosis_a_repository_and_the_profile_is_confirmed_only_while_it_waits(tmp_path, monkeypatch):
    monkeypatch.setattr(ui_improve.ui_roles, "check_provider_ready", Mock())
    repo = _repo(tmp_path)
    web = client()
    with patch.object(ui_improve, "RUNS", tmp_path / "runs"), patch.object(ui_improve, "launch") as launch, \
         patch.object(main_app.query, "current_repo", return_value=repo), \
         patch.object(ui_improve, "current_repo", return_value=repo):
        for role in (None, {"model": "", "effort": "high"}, {"model": "fable; rm", "effort": "high"},
                     {"model": "fable", "effort": "High!"}):   # the card's model is named and runnable
            assert web.post("/api/ui/runs", json={"request_id": "run-0009", "role": role}).status_code == 400
        first = web.post("/api/ui/runs", json={"request_id": "run-0001",
                                               "role": {"model": " fable ", "effort": "high"}}).json()
        assert first["phase"] == "base" and launch.call_count == 1
        assert first["role"] == {"model": "fable", "effort": "high"}   # every turn of the run takes it
        ui_improve.update(repo.name, "run-0001", state="waiting", phase="confirm")
        assert web.post("/api/ui/runs", json={"request_id": "run-0001"}).json()["id"] == "run-0001"   # the same request
        assert web.post("/api/ui/runs", json={"request_id": "run-0002"}).status_code == 409
        routes = [{"name": "Home", "path": "/"}, {"name": "Band", "path": "/band.html"}, {"name": "Help", "path": "/h"}]
        profile = {"command": "npm run dev", "routes": routes, "screens": ["Band", "Home"]}
        for bad in ({**profile, "routes": []}, {**profile, "screens": ["Nope"]}, {**profile, "screens": []},
                    {**profile, "screens": ["Home", "Home"]}):
            assert web.put("/api/ui/runs/run-0001/profile", json=bad).status_code == 400
        endpoint = "/api/ui/runs/run-0001/profile"
        assert web.put(endpoint, json=profile).status_code == 409
        folder = ui_improve.folder_of(repo.name, "run-0001") / "previews"
        folder.mkdir(parents=True)
        cards = []
        for n, route in enumerate(routes, 1):
            parts = {}
            for width in ui_improve.SEEN:
                image = folder / f"{n}-{width}.png"
                image.write_bytes(b"photo")
                parts[str(width)] = {"picture": str(image), "done": True}
            cards.append({"name": route["name"], "parts": parts})
        cards[-1]["fault"] = "failed"
        cards[0]["parts"]["375"]["errors"] = ["화면 주소가 응답하지 않았다 (404) /gone"]
        ui_improve.update(repo.name, "run-0001", proposed=ui_improve.profile_shape(profile),
                          base="abc", preview_base="abc", previews={"screens": cards})
        assert web.put(endpoint, json=profile).status_code == 409
        old = web.get("/api/ui/runs").json()["runs"][0]["previews"]["screens"][0]
        assert "404" in old["fault"] and not old["parts"]["375"].get("done")
        cards[0]["parts"]["375"]["errors"] = ["그림을 불러오지 못했다 (404) /optional.png"]
        ui_improve.update(repo.name, "run-0001", previews={"screens": cards})
        for change in ({"screens": ["Help"]}, {"command": "other"}, {"routes": routes[::-1]}):
            assert web.put(endpoint, json={**profile, **change}).status_code == 409
        (folder / "1-375.png").unlink()
        assert web.put(endpoint, json=profile).status_code == 409
        (folder / "1-375.png").write_bytes(b"photo")
        done = web.put("/api/ui/runs/run-0001/profile", json={**profile, "depth": "polish"}).json()   # a page from before
        assert done["phase"] == "shoot" and done["profile"]["routes"] == routes and launch.call_count == 2
        # Several screens, in the order picked: each candidate changes them together. The depth is asked after the
        # diagnosis, so the one a page from before sent is not taken here.
        assert done["candidates"] == {"screens": ["Band", "Home"], "depth": "", "identity": "", "items": []}
        assert ui_improve.picked({"candidates": {"screen": "Home"}}) == ["Home"]   # a run from before
        assert web.put("/api/ui/runs/run-0001/profile", json=profile).status_code == 409


def test_the_pick_shoots_again_on_request_and_a_question_steps_back_until_a_candidate_is_built(tmp_path, monkeypatch):
    monkeypatch.setattr(ui_improve.ui_roles, "check_provider_ready", Mock())
    repo = _repo(tmp_path)
    web = client()
    with patch.object(ui_improve, "RUNS", tmp_path / "runs"), patch.object(ui_improve, "launch") as launch, \
         patch.object(main_app.query, "current_repo", return_value=repo), \
         patch.object(ui_improve, "current_repo", return_value=repo), patch.object(ui_steps, "current_repo", return_value=repo):
        web.post("/api/ui/runs", json={"request_id": "run-0001", "role": {"model": "fable", "effort": "high"}})
        began = ui_improve.load(repo.name, "run-0001")["at"]["base"]
        ui_improve.update(repo.name, "run-0001", state="waiting", phase="confirm", previews={"screens": [], "fault": "x"})
        at = ui_improve.load(repo.name, "run-0001")["at"]
        assert at["base"] == began and at["confirm"] >= began   # each phase keeps when it began, for the card's times
        ui_improve.update(repo.name, "run-0001", state="waiting")
        assert ui_improve.load(repo.name, "run-0001")["at"] == at   # the same phase again is no new start
        profile = {"command": "npm run dev -- --port $env:PORT", "routes": [{"name": "Home", "path": "/"}]}
        assert web.post("/api/ui/runs/run-0001/preview", json={**profile, "routes": []}).status_code == 400
        shot = web.post("/api/ui/runs/run-0001/preview", json=profile).json()
        assert shot["phase"] == "preview" and shot["previews"] is None and launch.call_count == 2
        assert shot["proposed"]["command"] == profile["command"]
        assert web.post("/api/ui/runs/run-0001/preview", json=profile).status_code == 409   # only at the pick
        assert web.post("/api/ui/runs/run-0001/back", json={"to": "confirm"}).status_code == 409   # nothing to step back from
        ui_improve.update(repo.name, "run-0001", state="waiting", phase="depth", screens=[{"name": "Home"}],
                          candidates={"screens": ["Home"], "depth": "", "identity": "", "items": []})
        back = web.post("/api/ui/runs/run-0001/back", json={"to": "confirm"}).json()
        assert back["phase"] == "confirm" and back["candidates"] is None and back["screens"] is None
        ui_improve.update(repo.name, "run-0001", state="waiting", phase="presets", candidates={
            "screens": ["Home"], "depth": "recompose", "identity": "x", "concepts": [{"name": "c"}], "items": []})
        assert web.post("/api/ui/runs/run-0001/back", json={"to": "confirm"}).status_code == 409   # one question at a time
        back = web.post("/api/ui/runs/run-0001/back", json={"to": "depth"}).json()
        assert back["phase"] == "depth" and back["candidates"] == {"screens": ["Home"], "depth": "", "identity": "", "items": []}
        ui_improve.update(repo.name, "run-0001", phase="presets", candidates={**back["candidates"], "items": [{"id": 1}]})
        assert web.post("/api/ui/runs/run-0001/back", json={"to": "depth"}).status_code == 409   # a candidate was built


def test_stopped_diagnosis_returns_to_editable_pick(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    web = client()
    monkeypatch.setattr(ui_improve, "RUNS", tmp_path / "runs")
    monkeypatch.setattr(ui_steps, "current_repo", lambda: repo)
    monkeypatch.setattr(main_app.query, "current_repo", lambda: repo)
    monkeypatch.setattr(ui_improve, "launch", Mock())
    rid = "run-0001"
    url = f"/api/ui/runs/{rid}"
    profile = {"command": "start", "routes": [{"name": "Home", "path": "/"}]}
    previews = {"screens": [{"name": "Home", "pictures": {"375": "home.png"}}]}
    run = dict(id=rid, phase="shoot", state="stopped", stopped={"reason": "ready"}, profile=profile,
               previews=previews, diagnosis={"Home": {"375": {"fault": "failed"}}}, diagnosis_base="old",
               screens=[{"name": "Home"}], candidates={"items": []})

    def back(**changes):
        ui_improve.improvement.atomic(ui_improve.file_of(repo.name, rid), {**run, **changes})
        return web.post(url + "/back", json={"to": "confirm"})

    with patch.dict(ui_improve._workers, {(repo.name, rid): Mock()}):
        assert back().status_code == 409
    assert back(oneshot={"id": "run"}).status_code == 409
    assert back(candidates={"items": [{"id": 1}]}).status_code == 409
    assert back(profile=None).status_code == 409
    assert back(state="running").status_code == 409
    for phase in ("shoot", "critique"):
        proposed = None if phase == "shoot" else {**profile, "command": "other"}
        result = back(phase=phase, proposed=proposed).json()
        assert result["phase"] == "confirm" and result["state"] == "waiting"
        assert result["proposed"] == (proposed or profile) and result["previews"] == previews
        assert all(result[key] is None for key in ("stopped", "screens", "candidates", "diagnosis", "diagnosis_base"))
        edited = {**profile, "routes": [{**profile["routes"][0], "ready": "await $ui.imagesReady()"}]}
        assert web.post(url + "/preview", json=edited).json()["proposed"]["routes"] == edited["routes"]


def test_each_proposed_screen_is_shot_at_pc_and_phone_and_one_its_host_sizes_once(tmp_path, monkeypatch):
    import contextlib

    monkeypatch.setattr(ui_improve.runtime, "stopping", threading.Event())
    repo = tmp_path / "repo"
    repo.mkdir()
    run = {"id": "run-0001", "repo": repo.name, "phase": "preview", "state": "running",
           "spent": {"seconds": 0, "calls": 0, "tokens": 0},
           "proposed": {"command": "x", "routes": [{"name": "Home", "path": "/"},
                                                   {"name": "Overlay", "path": "/o", "size": [400, 300]}]}}
    w = ui_improve.Worker(repo, run)

    @contextlib.contextmanager
    def launched(*_):
        yield object(), "http://unused"

    @contextlib.contextmanager
    def shoot(_browser, _url, route, width, _picture, *, halt):
        yield {}, [f"{route['name']} warns"] if width == ui_improve.SEEN[1] else [], False

    with patch.object(ui_improve, "RUNS", tmp_path / "runs"), patch.object(ui_improve, "checkout", return_value=repo), \
         patch.object(ui_improve, "launched", launched), patch.object(ui_improve, "captured", shoot), \
         patch.object(ui_improve.ui_scan, "port", return_value=12345), \
         patch.object(ui_improve, "detected", return_value=[]), patch.object(ui_improve, "removed"):
        ui_improve.improvement.atomic(ui_improve.file_of(repo.name, run["id"]), run)
        refactor.drive(w)
        got = ui_improve.load(repo.name, run["id"])
    home, overlay = got["previews"]["screens"]
    assert set(home["pictures"]) == {str(width) for width in ui_improve.SEEN} and home["errors"] == ["Home warns"]
    # The page's own error is a Floor finding on the card, at the width it showed at.
    assert home["findings"] == [{"source": "page", "tier": "floor", "what": "Home warns", "widths": [375]}]
    assert home["picture"] == home["pictures"][str(ui_improve.SEEN[0])]   # the pick's first picture is the PC one
    assert list(overlay["pictures"]) == [str(ui_improve.SEEN[0])] and overlay["errors"] == []


def test_a_cargo_build_folder_passes_from_worktree_to_worktree_one_holder_at_a_time(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    (repo / "한글").mkdir()   # git quotes such a name unless asked for `-z`
    (repo / "한글" / "Cargo.lock").write_text("# lock\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "lock"],
                   check=True)
    monkeypatch.setattr(ui_improve, "CARGO", tmp_path / "cargo")

    def made(name):
        tree = tmp_path / name
        subprocess.run(["git", "-C", str(repo), "worktree", "add", "-q", "--detach", str(tree)], check=True)
        ui_improve.installed(repo, tree)
        return tree, tree / "한글" / "target"

    first, built = made("wt-1")
    assert not built.exists()   # nothing kept yet: the first builds from scratch
    built.mkdir()
    (built / "dep.rlib").write_text("x", encoding="utf-8")
    ui_improve.dropped(repo, first)
    assert not first.exists() and (tmp_path / "cargo" / repo.name / "한글" / "dep.rlib").exists()

    second, taken = made("wt-2")
    third, cold = made("wt-3")
    assert (taken / "dep.rlib").read_text(encoding="utf-8") == "x" and not cold.exists()   # one holder at a time
    (second / "page.css").write_text("body {}\n", encoding="utf-8")   # the project ignores no `target`
    commit, _ = ui_candidates.committed(second, {"id": 1, "preset": "colour"})
    changed = subprocess.run(["git", "-C", str(second), "show", "--name-only", "--format=", commit],
                             check=True, capture_output=True, text=True, encoding="utf-8").stdout.split()
    assert changed == ["page.css"]   # the build folder it took never enters the candidate's commit
    # A project that ignores it, as most do, even with a file in it tracked from before: git refuses an `add` that
    # names an ignored folder, so the commit stopped there (video-translate-overlay-2, 2026-12-06).
    (taken / ".gitkeep").write_text("", encoding="utf-8")
    subprocess.run(["git", "-C", str(second), "add", "-f", "한글/target/.gitkeep"], check=True)
    (second / ".gitignore").write_text("target/\n", encoding="utf-8")
    (second / "page.css").write_text("body { margin: 0 }\n", encoding="utf-8")
    commit, _ = ui_candidates.committed(second, {"id": 1, "preset": "colour", "rounds": [{}]})
    (taken / ".gitkeep").write_text("built\n", encoding="utf-8")   # a build that touches the tracked file
    (second / "page.css").write_text("body { margin: 1px }\n", encoding="utf-8")
    again, _ = ui_candidates.committed(second, {"id": 1, "preset": "colour", "rounds": [{}, {}]})
    changed = [subprocess.run(["git", "-C", str(second), "-c", "core.quotepath=false", "show", "--name-only",
                               "--format=", c], check=True,
                              capture_output=True, text=True, encoding="utf-8").stdout.split() for c in (commit, again)]
    assert sorted(changed[0]) == [".gitignore", "page.css", "한글/target/.gitkeep"]   # only what was added by hand
    assert changed[1] == ["page.css"]   # the build folder stays out, its tracked file too
    # A root's own glob characters match as themselves: a class for `[ * ?`, a doubled backslash (a POSIX name).
    from pathlib import PurePosixPath as posix
    assert ui_improve.kept_out(posix("a[1]/x*y?")) == ":(exclude,glob)a[[]1]/x[*]y[?]/[t]arget/**"
    assert ui_improve.kept_out(posix("a" + chr(92) + "b")) == ":(exclude,glob)a" + chr(92) * 2 + "b/[t]arget/**"
    assert ui_improve.kept_out(posix(".")) == ":(exclude,glob)[t]arget/**"
    ui_improve.dropped(repo, third)
    ui_improve.dropped(repo, second)
    assert (tmp_path / "cargo" / repo.name / "한글" / "dep.rlib").exists()


def test_a_codex_builder_changes_files_it_names_inside_its_tree_and_nothing_else(tmp_path):
    from agent.chat_events import Event
    from main import refactor_api, work

    repo = _repo(tmp_path)
    role = refactor_api.runnable("진단", refactor_api.Role(model="codex:test-model", effort="high")).model_dump()
    run = {"id": "run-codex", "role": role, "spent": {"seconds": 0, "calls": 0, "tokens": 0}}
    replies = []

    def say(chat, text, halt, images):
        chat._proc = object()
        chat._changes.update(inside=[str(repo / "page.tsx")], outside=[str(tmp_path / "x.txt")])
        with patch.object(chat, "_send", side_effect=lambda p, *a: replies.append(p) or True):
            for n, item in enumerate(("inside", "unnamed", "outside")):
                yield chat._codex_asks(n, "item/fileChange/requestApproval", {"itemId": item})
        yield Event("done", "finished", {"usage": {"in": 1, "out": 1}})

    try:
        with patch.object(refactor.ChatSession, "say", say), patch.object(refactor.ChatSession, "close"), \
             patch.object(work, "remember"), patch.object(work, "notice"):
            refactor.turn(ui_improve.Worker(repo, run), run, "edit", "", repo,
                          write=True, tools="Read,Glob,Grep,Edit,Write")
    finally:
        with work._lock:
            work._runs.pop(str(repo), None)
    assert [r["result"]["decision"] for r in replies] == ["accept", "decline", "decline"]


@pytest.mark.parametrize("restart", [False, True])
def test_a_stop_during_the_last_preview_stops_the_run_rather_than_waiting_at_the_pick(tmp_path, monkeypatch, restart):
    import contextlib

    monkeypatch.setattr(ui_improve.runtime, "stopping", threading.Event())
    repo = tmp_path / "repo"
    repo.mkdir()
    run = {"id": "run-0001", "repo": repo.name, "phase": "preview", "state": "running",
           "spent": {"seconds": 0, "calls": 0, "tokens": 0},
           "proposed": {"command": "x", "routes": [{"name": "Last", "path": "/"}]}}
    w = ui_improve.Worker(repo, run)

    @contextlib.contextmanager
    def launched(*_):
        yield object(), "http://unused"

    @contextlib.contextmanager
    def shoot(*_, halt):
        if restart:
            runtime.stopping.set()
        w.cancel()   # the person's stop arrives while the only screen is shot
        yield {}, [], False

    with patch.object(ui_improve, "RUNS", tmp_path / "runs"), patch.object(ui_improve, "checkout", return_value=repo), \
         patch.object(ui_improve, "launched", launched), patch.object(ui_improve, "captured", shoot), \
         patch.object(ui_improve, "removed") as removed:
        ui_improve.improvement.atomic(ui_improve.file_of(repo.name, run["id"]), run)
        refactor.drive(w)
        got = ui_improve.load(repo.name, run["id"])
    assert got["state"] == "stopped" and got["stopped"]["reason"] == ("restart" if restart else "cancelled")
    assert got["stopped"]["detail"] == ("서버가 다시 시작됐다 — [재개] 로 잇는다" if restart else "사람이 멈췄다")
    assert removed.called is not restart


def test_removing_a_run_cleans_bare_mockup_worktrees_and_leaves_other_runs(tmp_path):
    from main import ui_live

    home = tmp_path / "trees"
    home.mkdir()
    paths = [home / name for name in ("ui-cand-run-0001-1", "ui-mock-run-0001-1", "ui-mock-run-0001-2")]
    other = home / "ui-mock-run-0002-1"
    for path in [*paths, other]:
        path.mkdir()
    base = home / "base-run-0001"
    with patch.object(ui_improve, "worktree_home", return_value=home), \
         patch.object(ui_improve, "place", return_value=base), patch.object(ui_improve, "dropped") as dropped, \
         patch.object(ui_live, "stop") as stop:
        ui_improve.removed(tmp_path, "run-0001")
    stop.assert_called_once_with("run-0001")
    assert {entry.args[1] for entry in dropped.call_args_list} == {base, *paths}
    assert other not in {entry.args[1] for entry in dropped.call_args_list} and other.is_dir()
