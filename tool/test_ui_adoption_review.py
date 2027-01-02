"""Real local Git, app and Chromium. The review cell and GitHub stay local fixtures."""

import errno
import json
import struct
import subprocess
import sys
import threading
from pathlib import Path
from unittest.mock import Mock

import pytest

import improvement
from main import chat_attachments, review_contract, specs, ui_adopt, ui_adoption_verify as verify, ui_improve, ui_mockups
from test_loop import (  # noqa: F401
    Reviewer, commit, git, looped, no_machine_settings, order, pr_spec, template, world,
)
from test_ui_improve import SERVE


def test_live_review_and_evidence_invalidation(world, monkeypatch):  # noqa: F811
    monkeypatch.setattr(verify.app_paths, "RAW", world.tmp)
    monkeypatch.setattr(ui_improve, "RUNS", world.tmp / "ui" / "runs")
    spec = pr_spec(world, "visual", 1, "theme.css")
    path = Path(spec["worktree"])
    launch_record = world.tmp / "launch.json"
    build = f"""import json, os
from pathlib import Path
data = Path(os.environ['APP_DATA_DIR'])
assert data == Path(os.environ['WIKI_DATA_HOME']) == Path(os.environ['WIKI_USER_HOME'])
assert Path(os.environ['WIKI_ROOT']) == Path.cwd()
Path({str(launch_record)!r}).write_text(json.dumps([str(data), os.environ['PORT']]))
"""
    (path / "serve.py").write_text(build + SERVE, encoding="utf-8")
    (path / "theme.css").write_text(".old { display: none !important }\n", encoding="utf-8")
    (path / "other.html").write_text("<h1>Sibling</h1>", encoding="utf-8")
    head = commit(path, "index.html", """<!doctype html><link rel=stylesheet href=theme.css>
        <nav><button aria-haspopup="menu" onclick="document.querySelector('dialog').showModal()">Menu</button>
        <button role=tab>Dead</button></nav><div class=old>Old</div>
        <dialog><button onclick="this.parentNode.close(); console.error('closing')">Close</button></dialog>""")
    git(path, "push", "-q", "origin", "visual")
    route = dict(name="Home", path="/", ready="document.body.dataset.ready = 'yes'")
    run = dict(id="run1", spent={}, base=head, screens=[route], candidates=dict(screens=["Home"], identity="app"),
               profile=dict(command="python serve.py", routes=[route, dict(name="Other", path="/other.html")]))
    folder = ui_improve.folder_of("proj", "run1")
    improvement.atomic(folder / "kept.json", {"Home": {"1280": {"buttons": [["save", True]]}}})
    html = folder / "approved.html"
    html.write_text('<style id="ui-design-tokens">:root{--ui-bg:red}</style>'
                    '<nav data-ui-shell="nav">Home</nav>', encoding="utf-8")
    item = dict(id=1, preset="layout", mockups={"Home": str(html)})
    item.update(ui_mockups.shoot_mockups(ui_improve.Worker(world.repo, run), run, item, folder))
    files = ui_adopt.adopted_mockups(world.repo, run, item)
    item["problems"] = ["Home · visual-review · Check the menu"]
    fields = ui_adopt.landing_mockup(world.repo, run, item, files, approved_round=0)(spec["done"][0])
    adopted = folder / "adopted"
    manifest = adopted / "manifest.json"
    assert json.loads(manifest.read_bytes())["approved_issues"] == dict(round=0, problems=item["problems"])
    assert "approved_issues.problems" in str(fields["done"])
    source = dict(focus="ui", run="run1", manifest_sha256=improvement.file_hash(manifest))
    specs.update("proj", "visual", source=source, **fields)
    monkeypatch.setattr(verify.secrets, "randbelow", lambda n: 12345678)
    Reviewer.replies = [lambda first, _: first + "\nVision 12345678 — Menu opens the dialog.\n"
                        "View 1 — Desktop navigation opens a modal.\nView 2 — Mobile shows the same controls.\n"
                        "View 3 — Sibling heading visible.\nView 4 — Sibling heading fits.\n새 발견 없음\n머지 허용"]
    done = looped("visual", seconds=100)
    assert done["state"] == "머지 가능", (done["stopped"], done.get("fault"))
    data, port = json.loads(launch_record.read_bytes())
    assert not Path(data).exists() and int(port) > 0
    live = world.tmp / "review" / "proj" / "1" / "ui-adoption" / head
    roots, note = chat_attachments.shared(done, path)
    assert set(roots) == {live, adopted} and all(str(p) in note for p in roots)
    assert Reviewer.made[0].rest["read_roots"] == roots
    report = json.loads((live / "report.json").read_bytes())
    prompt = order(world, 1, 1)
    assert "approved_issues.problems" in prompt
    assert "12345678" not in prompt
    assert "12345678" not in json.dumps(report)
    assert all(x in prompt for x in ("1-1920.png", "1-375.png", "added display: none", "Missing design-system",
                                     "tokens.--ui-bg", "DIV.old", "save", "dead click: Dead", "closing"))
    assert len(report["views"]) == 4
    for row in report["views"]:
        assert row["live"] in prompt
        size = struct.unpack(">II", (live / row["live"]).read_bytes()[16:24])
        assert size in ((1920, 1080), (375, 812))
        if row["name"] == "Home":
            assert [c["label"] for c in row["clicks"]] == ["Menu", "Close", "Dead"]
            assert all(c["image"] in prompt for c in row["clicks"])
    digest = done["rounds"][0]["ui_digest"]
    base = report["base"]
    assert verify.current(done, head, base, digest)
    assert not verify.current(done, "a" * 40, base, digest)
    previous = dict(report, version=1)
    improvement.atomic(live / "report.json", previous)
    assert not verify.current(done, head, base, verify.verification.sha(previous))
    improvement.atomic(live / "report.json", report)
    original = manifest.read_bytes()
    manifest.write_bytes(original + b" ")
    assert not verify.current(done, head, base, digest)
    manifest.write_bytes(original)
    probe = live / report["probe"]
    original_png = probe.read_bytes()
    probe.write_bytes(b"changed")
    assert not verify.current(done, head, base, digest)
    with pytest.raises(ValueError, match="before dispatch"):
        verify.instructions(done, head, base, digest)
    probe.write_bytes(original_png)
    (live / report["views"][0]["clicks"][0]["image"]).unlink()
    assert review_contract.merge_problem(world.repo, path, done, head, base)


def test_unconfirmed_vision_never_allows(world, monkeypatch):  # noqa: F811
    spec = pr_spec(world, "blind", 2, review_profile="ui_adoption")
    monkeypatch.setattr(verify, "capture", lambda *args: ("digest", ("12345678", 1)))
    monkeypatch.setattr(verify, "instructions", lambda *args: ["Open the PNG"])
    monkeypatch.setattr(verify, "current", lambda *args: True)
    Reviewer.replies = [lambda first, _: first + "\nVision 12345678 — Inspected.\n새 발견 없음\n머지 허용",
                        lambda first, _: first + "\nVision 87654321 — Done.\nView 1 — Checked.\n머지 허용"]
    done = looped(spec["id"])
    assert not done["rounds"] and "PNG inspection" in str(done["stopped"])


def test_action_marks_distinguish_visible_folded_and_optional():
    target = {"actions": [{"id": i, "do": key, "keys": [key]} for i, key in enumerate(
        ("testid:home", "label:help", "label:old"))]}
    marks = {"0": "keep", "1": "hide", "2": "drop"}
    before = {"elements": [[["testid:home"], True], [["href:/terms"], True]]}
    after = {"elements": [[["testid:home"], False]]}
    findings = verify.actions(target, marks, before, after, {"label:help"}, set())
    assert findings == ["Missing protected selector: href:/terms", "keep action not observed: testid:home"]


def test_cancelled_review_never_launches():
    halt = threading.Event()
    halt.set()
    with pytest.raises(ValueError, match="cancelled"):
        verify.capture(None, None, {}, "", "", [], halt)


def test_review_without_app_bootstrap(tmp_path):
    script = """
import sys
from pathlib import Path
from main import chat_attachments, loop, review_contract, ui_improve

root = Path(sys.argv[1])
chat_attachments.app_paths.RAW = root
ui_improve.RUNS = chat_attachments.ui_runs()
loop.REVIEW = root / "review"
head = "a" * 40
spec = dict(repo="proj", id="task", source=dict(focus="ui", run="run1"),
            review_profile="ui_adoption", pr=dict(number=1, head=head))
approved = ui_improve.RUNS / "proj/run1/adopted"
live = loop.REVIEW / "proj/1/ui-adoption" / head
for folder in (approved, live):
    folder.mkdir(parents=True)
roots, note = chat_attachments.shared(spec, root)
assert set(roots) == {approved, live}
assert all(str(folder) in chat_attachments.spec_note(spec) for folder in roots)
assert "missing or stale" in review_contract.merge_problem(root, root, spec, head, "b"*40)
assert "main.app" not in sys.modules
"""
    result = subprocess.run([sys.executable, "-c", script, str(tmp_path)], cwd=Path(__file__).parent,
                            capture_output=True, encoding="utf-8", errors="replace")
    assert result.returncode == 0, result.stderr


def test_vision_probe_renders_fresh_digits_without_screenshot(tmp_path, monkeypatch):
    from playwright.sync_api import Page, sync_playwright

    monkeypatch.setattr(Page, "screenshot", lambda *a, **kw: pytest.fail("probe used screenshot"))
    monkeypatch.setattr(verify.secrets, "randbelow", Mock(side_effect=[1234567, 98765432]))
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        first, second = tmp_path / "first.png", tmp_path / "second.png"
        assert verify._vision_probe(browser, first) == ("01234567", improvement.file_hash(first))
        assert verify._vision_probe(browser, second) == ("98765432", improvement.file_hash(second))
        assert not browser.contexts
        assert first.read_bytes() != second.read_bytes()
        page = browser.new_page()
        page.goto(first.as_uri())
        assert page.evaluate("""() => {
          const img = document.images[0], canvas = document.createElement('canvas')
          canvas.width = img.naturalWidth
          canvas.height = img.naturalHeight
          const ctx = canvas.getContext('2d')
          ctx.drawImage(img, 0, 0)
          const pixels = ctx.getImageData(0, 0, canvas.width, canvas.height).data
          const ink = Array.from({length:canvas.width}, (_, x) =>
            Array.from({length:canvas.height}, (_, y) => pixels[(y*canvas.width+x)*4]).some(v => v < 128))
          return [canvas.width, canvas.height, ink.filter((v,i) => v && !ink[i-1]).length]
        }""") == [360, 90, 8]
        browser.close()


def test_retry_transient_capture_on_same_page(tmp_path, monkeypatch):
    from playwright.sync_api import Error, sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        page.set_content("<button onclick='this.textContent += 1'>Clicked </button>")
        page.locator("button").click()
        capture = page.screenshot
        attempts = []

        def transient(**kwargs):
            attempts.append(kwargs["timeout"])
            if len(attempts) == 1:
                raise Error("Protocol error (Page.captureScreenshot): Unable to capture screenshot")
            return capture(**kwargs)

        monkeypatch.setattr(page, "screenshot", transient)
        path = tmp_path / "after.png"
        verify._screenshot(page, path, threading.Event())
        assert len(attempts) == 2 and 0 < attempts[1] <= attempts[0] == 5000
        assert page.locator("button").inner_text() == "Clicked 1" and path.stat().st_size > 0
        browser.close()


@pytest.mark.parametrize("failure, attempts", [("Target closed", 1), ("Screenshot timeout", 1),
                                               ("Protocol error (Page.captureScreenshot): Unable to capture screenshot", 2)])
def test_capture_retry_is_bounded(tmp_path, failure, attempts):
    from playwright.sync_api import Error

    page = Mock()
    page.screenshot.side_effect = Error(failure)
    with pytest.raises(Error) as caught:
        verify._screenshot(page, tmp_path / "view.png", threading.Event())
    assert str(caught.value) == failure and page.screenshot.call_count == attempts


def test_capture_skips_retry_after_deadline_or_cancellation(tmp_path, monkeypatch):
    from playwright.sync_api import Error

    page, halt, path = Mock(), threading.Event(), tmp_path / "view.png"
    page.screenshot.side_effect = Error("Protocol error (Page.captureScreenshot): Unable to capture screenshot")
    monkeypatch.setattr(verify, "time", Mock(monotonic=Mock(side_effect=[0, 1, 5, 6, 7])))
    with pytest.raises(Error, match="Unable to capture"):
        verify._screenshot(page, path, halt)
    assert page.screenshot.call_count == 1
    page.wait_for_function.side_effect = lambda *args, **kwargs: halt.set()
    with pytest.raises(ValueError, match="cancelled"):
        verify._screenshot(page, path, halt)
    assert page.screenshot.call_count == 2 and not path.exists()


def test_evidence_rejects_blank_truncated_changed_and_wrong_size(tmp_path):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport=dict(width=375, height=812))
        inspector = browser.new_page()
        path = tmp_path / "live.png"
        halt = threading.Event()
        blank = verify._screenshot(page, path, halt)
        with pytest.raises(ValueError, match="Blank"):
            verify._check_image(inspector, path, (375, 812), blank)
        page.set_content("<main style='height:1200px'>Test</main>")
        digest = verify._screenshot(page, path, halt)
        verify._check_image(inspector, path, (375, 812), digest)
        with pytest.raises(ValueError, match="Changed"):
            verify._check_image(inspector, path, (375, 812), blank)
        with pytest.raises(ValueError, match="viewport"):
            verify._check_image(inspector, path, (1920, 1080), digest)
        full = verify._store(path, page.screenshot(full_page=True))
        verify._check_image(inspector, path, (375, 812), full, scrolling=True)
        with pytest.raises(ValueError, match="viewport"):
            verify._check_image(inspector, path, (375, 812), full)
        truncated = verify._store(path, path.read_bytes()[:-1])
        with pytest.raises(ValueError, match="Invalid"):
            verify._check_image(inspector, path, (375, 812), truncated)
        browser.close()


@pytest.mark.parametrize("fault", ["disk", "memory", "short", "cancel"])
def test_failed_writes_never_supply_a_digest(tmp_path, monkeypatch, fault):
    path, page, halt = tmp_path / "live.png", Mock(), threading.Event()
    page.screenshot.return_value = b"image"
    if fault == "cancel":
        page.screenshot.side_effect = lambda **kwargs: halt.set()
        failure = ValueError
    else:
        error = {"disk": OSError(errno.ENOSPC, "disk full"), "memory": MemoryError(), "short": None}[fault]
        monkeypatch.setattr(Path, "write_bytes", Mock(side_effect=error, return_value=2))
        failure = type(error) if error else OSError
    with pytest.raises(failure):
        verify._screenshot(page, path, halt)
    assert not path.exists() and page.screenshot.call_count == 1


def test_walk_never_swallows_a_missing_frame_after_a_click(tmp_path, monkeypatch):
    from playwright.sync_api import Error, sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        page.set_content("<button onclick='this.textContent+=1'>Click</button><button>Other</button>")
        capture = Mock(side_effect=Error("Protocol error (Page.captureScreenshot): Unable to capture screenshot"))
        monkeypatch.setattr(page, "screenshot", capture)
        images = {}
        with pytest.raises(Error, match="Unable to capture"):
            verify.walk(page, None, threading.Event(), tmp_path, "view", [], images)
        assert capture.call_count == 2 and not images
        assert page.locator("button").first.inner_text() == "Click1"
        browser.close()


def test_walk_preserves_shared_data_and_allows_setup_and_mocks(tmp_path):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        writes = []

        def server(route):
            if route.request.method != "GET":
                writes.append(route.request.method)
            route.fulfill(content_type="text/html", body="""
                <button onclick="fetch('/state', {method:'PUT'}).catch(()=>{})">Change</button>
                <button onclick="fetch('/mock', {method:'POST'}).then(()=>this.textContent='Done')">Preview</button>
            """)

        page.context.route("**/*", server)
        page.route("**/mock", lambda route: route.fulfill(body="ok"))

        def load():
            page.goto("http://localhost/")
            page.evaluate("fetch('/prepare', {method:'POST'})")

        load()
        findings = []
        clicks, _ = verify.walk(page, load, threading.Event(), tmp_path, "view", findings, {})
        assert writes == ["POST", "POST"]
        assert [c["label"] for c in clicks] == ["Preview"]
        assert page.locator("button").last.inner_text() == "Done"
        assert len(findings) == 1 and "PUT" in findings[0] and "Change" in findings[0]
        browser.close()


def test_walk_handles_navigation_and_invalid_links(tmp_path, monkeypatch):
    from playwright.sync_api import Error, sync_playwright

    html = """<nav><a href="http://[">Invalid</a>
        <svg width="160" height="30"><a href="https://outside.invalid/" aria-label="Outside">
          <text y="20">Outside</text></a></svg>
        <a href="/next">Next</a>
        <button>Interrupted</button><button>Reload</button><button>Last</button></nav>"""
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        requests = []

        def serve(route):
            requests.append(route.request.url)
            route.fulfill(content_type="text/html", body=html if route.request.url.endswith("/") else "<h1>Next</h1>")

        page.route("**/*", serve)

        def load():
            page.goto("http://localhost/")

        load()
        screenshot, evaluate = page.screenshot, page.evaluate
        attempts = []

        def shot(**kwargs):
            attempts.append(page.url)
            return screenshot(**kwargs)

        def inspect(expression, *args):
            if len(attempts) == 2 and expression == verify.ui_capture.KEPT:
                raise Error("Execution context was destroyed")
            if len(attempts) == 2 and expression == verify.CONTROLS and not reload_errors:
                reload_errors.append("Reload interrupted")
                raise Error(reload_errors[0])
            return evaluate(expression, *args)

        monkeypatch.setattr(page, "screenshot", shot)
        monkeypatch.setattr(page, "evaluate", inspect)
        findings, reload_errors = [], []
        images = {}
        clicks, _ = verify.walk(page, load, threading.Event(), tmp_path, "view", findings, images)
        assert attempts[0] == "http://localhost/next"
        assert all(url.startswith("http://localhost/") for url in requests)
        assert [c["label"] for c in clicks] == ["Next", "Interrupted", "Last"]
        assert images == {c["image"]: improvement.file_hash(tmp_path / c["image"]) for c in clicks}
        assert any("Execution context" in f for f in findings)
        assert any("Reload interrupted" in f for f in findings)
        browser.close()
