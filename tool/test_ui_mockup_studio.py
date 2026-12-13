"""Exercise studio turns with controlled replies and real browser captures."""
import threading
from unittest.mock import patch

import pytest
from fastapi import HTTPException

from main import refactor, ui_browser, ui_candidates, ui_fonts, ui_improve, ui_mockup_audit as audit
from main import ui_mockup_studio as studio, ui_mockups as mock
from test_ui_candidates import mockup_reply, mockup_run


GOOD = """<!doctype html><html><head><style id="ui-design-tokens">
:root{--ui-bg:white;--ui-surface:white;--ui-ink:black;--ui-accent:blue;--ui-font-sans:Arial}
</style><style id="ui-shell-styles">body{margin:0;font:16px Arial}</style></head>
<body><main data-ui-shell="main"><h1>Order history</h1>
<p style="margin-top:30vh">Review your orders and returns</p></main></body></html>"""


def test_select_keystone():
    fixed = dict(path="/", size=[400, 300])
    a = dict(path="/a", findings=[{}])
    b = dict(path="/b", composition={"actions": [{}]})
    assert studio.select_keystone([fixed, a, b]) is a
    b["findings"] = [{}]
    assert studio.select_keystone([a, b]) is b
    root = dict(path="/")
    assert studio.select_keystone([b, root, fixed]) is root
    assert studio.select_keystone([fixed]) is fixed


def test_offline_fonts_and_preview(mockup_run, tmp_path, monkeypatch):
    repo, run, w = mockup_run
    entries = ui_fonts.registry()
    assert all("malgun" not in e.path.stem.lower() for e in entries.values())
    if not entries:
        path = tmp_path / "Pretendard.ttf"
        path.write_bytes(b"test")
        entries = {"sans": ui_fonts.FontEntry(path, "font/ttf", ("UI Sans",), "400")}
        monkeypatch.setattr(ui_fonts, "registry", lambda: entries)
    slug = next(iter(entries))
    assert ui_fonts.font_response("../bad") is None
    with pytest.raises(HTTPException) as exc:
        mock.font("unknown")
    assert exc.value.status_code == 404
    response = mock.font(slug)
    assert response.body == entries[slug].path.read_bytes() and "3600" in response.headers["cache-control"]
    root = ui_improve.folder_of(repo.name, w.rid)
    path = root / "screen.html"
    path.write_bytes(GOOD.encode())
    item = run["candidates"]["items"][0]
    ui_candidates.put(w, run, item, mockups={"Home": str(path)})
    preview = mock.mockup(w.rid, 1)
    assert "font-src 'self' data:" in preview.headers["content-security-policy"]
    assert b"ui-offline-fonts" in preview.body and path.read_bytes() == GOOD.encode()

    def check(browser):
        with mock._loaded(browser, {}, path, 375, 812) as (page, _):
            assert page.evaluate("url=>fetch(url).then(r=>r.status)", mock.OFFLINE_FONT_ORIGIN + "/" + slug) == 200
            assert page.evaluate("()=>fetch('https://example.com').then(()=>false,()=>true)")
    ui_browser.run(check)


def test_browser_audit(tmp_path):
    screen = dict(name="Home", composition={"actions": [{"do": "save", "id": 1, "keys": ["id:save"]}]})
    path = tmp_path / "audit.html"
    path.write_text("""<body style="font-size:14px"><h1 style="font-size:15px">Heading</h1>
        <div style="width:2500px;background:#aaa;color:#999">Low contrast sample</div>
        <select><option>Choose</option></select><button style="height:20px">Tap</button>
        <div style="overflow:hidden;width:8px;white-space:nowrap">Clipped text</div>
        <script>throw new Error('broken')</script></body>""", encoding="utf-8")

    def check(browser):
        with mock._loaded(browser, screen, path, 375, 812) as (page, _):
            result = audit.audit_page(page, screen, 375, page_errors=page._ui_errors,
                                      marks={"1": "keep"}, kept_record={})
            assert {i["rule"] for i in result["floor"]} >= {
                "horizontal-overflow", "low-contrast", "page-error", "missing-design-contract",
                "text-overflow", "missing-keep-actions"}
            assert {i["rule"] for i in result["craft"]} >= {
                "native-form-control", "flat-type-hierarchy", "undersized-touch-target", "undersized-ui-text"}
            page.set_content("<body><div>hi</div></body>")
            assert "blank-canvas" in {i["rule"] for i in audit.audit_page(page, screen, 375)["floor"]}
            page.set_viewport_size({"width": 1920, "height": 1080})
            page.set_content(GOOD)
            assert not audit.audit_page(page, screen, 1920)["floor"]
    ui_browser.run(check)


def setup_studio(fixture, count, candidates=1):
    repo, run, w = fixture
    screens = run["screens"]
    screens[0]["path"] = "/"
    screens[1]["name"] = "Settings"
    screens.append(dict(screens[1], name="Dialog", size=[400, 300]))
    screens = screens[:count]
    group = run["candidates"]
    group.update(screens=[s["name"] for s in screens], items=group["items"][:candidates])
    return w, ui_improve.update(repo.name, w.rid, screens=screens, candidates=group)


@pytest.mark.parametrize("count,candidates,expected", [(1, 1, 2), (3, 2, 10)])
def test_render_polish_spread_and_repair(mockup_run, count, candidates, expected):
    w, run = setup_studio(mockup_run, count, candidates)
    phases = []
    first = threading.Event()

    def turn(child, run, text, system, where, images, **opts):
        child.budget.call()
        child.budget.charge({"input_tokens": 3, "output_tokens": 4})
        name = text.split("Design only ")[1].split(" at ")[0]
        phase = child.phase
        phases.append((phase, name))
        html = GOOD
        if phase == "studio:keystone":
            assert name == "Home" and opts["tools"] == "Read,Glob,Grep"
            if "Candidate 2." in text:
                assert first.is_set() and "Locked Home" in text
                assert images[-1].name == "keystone-locked-375.png" and images[-1].is_file()
        elif phase == "studio:polish":
            assert opts["tools"] == "" and GOOD in text and "content_coverage" in text
            assert [p.name for p in images[:2]] == ["keystone-1920.png", "keystone-375.png"]
            assert all(p.is_file() for p in images[:2])
            first.set()
        elif phase == "studio:fanout":
            assert "ui-design-tokens" in text and images[0].name == "keystone-locked-1920.png"
            if name == "Settings":
                assert "ui-shell-styles" in text
                html = GOOD.replace("margin:0", "margin:0;width:2200px")
            else:
                assert name == "Dialog" and "ui-shell-styles" not in text
        else:
            assert phase == "studio:gate-repair" and name == "Settings"
            assert "horizontal-overflow" in text and opts["tools"] == "" and len(images) == 4
        reply = mockup_reply([name], html)
        return reply.replace("Clear grouping", "Locked Home") if phase == "studio:polish" else reply

    with patch.object(refactor, "turn", side_effect=turn), patch.object(audit, "optional_impeccable_detect", return_value=[]):
        saved = mock.built(w, run)
    assert len(phases) == saved["spent"]["calls"] == w.budget.used["calls"] == expected
    assert saved["spent"]["tokens"] == w.budget.used["tokens"] == 7 * expected
    for item in saved["candidates"]["items"]:
        assert item["state"] == "done" and item["studio"]["screens_done"] == count
        assert item["studio"]["repaired"] == (count > 1)
        assert item["consistency"]["anchor"] == "Home"
        assert not any(v["findings"] for v in item["views"].values())


def test_resume_after_one_fanout_screen(mockup_run, monkeypatch):
    w, run = setup_studio(mockup_run, 3)
    monkeypatch.setattr(studio, "FANOUT_WORKERS", 1)
    replies = [mockup_reply([name], GOOD) for name in ("Home", "Home", "Settings")]
    with patch.object(refactor, "turn", side_effect=[*replies, RuntimeError("pause")]), \
         patch.object(audit, "optional_impeccable_detect", return_value=[]), pytest.raises(RuntimeError, match="pause"):
        mock.built(w, run)
    saved = ui_improve.load(w.repo.name, w.rid)
    checkpoint = saved["candidates"]["items"][0]["studio"]
    assert checkpoint["polished"] and set(checkpoint["completed_screens"]) == {"Home", "Settings"}
    with patch.object(refactor, "turn", return_value=mockup_reply(["Dialog"], GOOD)) as turn:
        done = mock.built(ui_improve.Worker(w.repo, saved), saved)
    assert turn.call_count == 1 and done["candidates"]["items"][0]["state"] == "done"


def test_anchor_failure_releases_waiter(mockup_run):
    _, run, w = mockup_run
    with patch.object(refactor, "turn", side_effect=RuntimeError("failed")) as turn, pytest.raises(RuntimeError, match="failed"):
        mock.built(w, run)
    assert turn.call_count == 1 and w.halt.is_set()


def test_optional_detector_stays_offline_and_honors_stop(tmp_path):
    halt = threading.Event()
    with patch.object(audit.ui_scan, "engine", return_value=["npx", "--yes", "package"]), \
         patch.object(ui_improve, "detected") as detector:
        assert audit.optional_impeccable_detect(tmp_path, None, {}, [1920], halt) == []
        detector.assert_not_called()
        halt.set()
        with pytest.raises(refactor.Stop) as stopped:
            audit.optional_impeccable_detect(tmp_path, None, {}, [1920], halt)
        assert stopped.value.reason == "cancelled"
