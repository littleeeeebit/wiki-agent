"""Exercise studio turns with controlled replies and real browser captures."""
import json
import threading
from pathlib import Path
from contextlib import nullcontext
from unittest.mock import patch

import pytest
from fastapi import HTTPException

from main import refactor, ui_browser, ui_candidates, ui_fonts, ui_improve, ui_mockup_audit as audit
from main import ui_consistency, ui_mockup_studio as studio, ui_mockups as mock, ui_visual
import test_ui_candidates

mockup_run = test_ui_candidates.mockup_run
mockup_reply = test_ui_candidates.mockup_reply


GOOD = """<!doctype html><html><head><style id="ui-design-tokens">
:root{--ui-bg:white;--ui-surface:white;--ui-ink:black;--ui-accent:blue;--ui-font-sans:Arial}
</style><style id="ui-shell-styles">body{margin:0;font:16px Arial}</style></head>
<body><main data-ui-shell="main"><h1>Order history</h1>
<p style="margin-top:30vh">Review your orders and returns</p></main></body></html>"""


def test_shell_keeps_main_and_section_headers_and_handles_missing_body():
    def check(browser):
        page = browser.new_page(viewport={"width": 1920, "height": 1080})
        try:
            page.set_content(GOOD.replace("<body>", "<body><header>App title</header>").replace(
                "<h1>Order history</h1>", '<section><header style="height:48px">Order history</header></section>'))
            result = audit.audit_page(page, dict(name="Orders"), 1920)
            assert not result["floor"]
            assert result["metrics"]["main_text_chars"] == len("Order historyReview your orders and returns")
            page.set_content('<canvas width="0" height="0" style="width:1600px;height:900px"></canvas>')
            result = audit.audit_page(page, dict(name="Empty"), 1920, mode="app")
            assert result["metrics"]["blank_canvas_only"] and result["floor"][0]["rule"] == "blank-canvas"
            page.goto('data:image/svg+xml,<svg xmlns="http://www.w3.org/2000/svg"/>')
            assert page.evaluate("document.body === null")
            result = audit.audit_page(page, dict(name="SVG"), 1920, mode="app")
            assert result["metrics"]["main_leaves"] == 0 and result["floor"][0]["rule"] == "blank-canvas"
        finally:
            page.close()
    ui_browser.run(check)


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


def test_legacy_roles_prefer_a_shared_workflow_over_the_landing_page():
    base = dict(name="Orders", path="/orders", kept=dict(links=3),
                composition=dict(actions=[dict(keys=["href:/", "href:/orders", "feature:filter"])]))
    layer = dict(name="Layer", path="/layer", kept=dict(links=0, fields=0, buttons=0),
                 composition=dict(actions=[]))
    screens = list(ui_consistency.screen_roles([
        dict(name="Landing", path="/"), base, dict(base, name="Edit", ready="edit()"),
        dict(base, name="Other", composition=dict(actions=[dict(keys=["feature:other"])])),
        layer, dict(layer, name="Reader", kept=dict(links=0, fields=0, buttons=2))]))
    assert studio.select_keystone(screens) is base
    assert screens[2]["state_of"] == "Orders" and "state_of" not in screens[3]
    assert [s["surface"] for s in screens[4:]] == ["passive", "standalone"]
    assert "surface" not in layer


def test_independent_surfaces_and_responsive_warnings():
    def check(browser):
        page = browser.new_page(viewport={"width": 1920, "height": 1080})
        try:
            surface = dict(name="Layer", surface="passive")
            layer = GOOD.split('<style id="ui-shell-styles">')[0] + """</head><body>
                <h2 style="position:absolute;clip:rect(0,0,0,0);width:1px;overflow:hidden">Screen reader</h2>
                <div style="clip-path:inset(50%)"><div style="width:1px;overflow:hidden">Hidden title</div></div>
                <main><canvas width="1400" height="850"></canvas><p>Current caption</p></main>"""
            page.set_content(layer)
            assert not audit.audit_page(page, surface, 1920)["floor"]
            page.set_content(layer.replace("Current caption", ""))
            assert "blank-canvas" in {f["rule"] for f in audit.audit_page(page, surface, 1920)["floor"]}
            page.set_content(layer + '<nav data-ui-shell="nav"><button>Tools</button></nav>')
            assert {f["rule"] for f in audit.audit_page(page, surface, 1920)["floor"]} == {
                "passive-controls", "unexpected-navigation"}
            page.set_content("""<style>@media(width:768px){button{margin-left:850px}}</style>
                <div style="overflow:auto"><button>Actions</button></div>""")
            issue, = audit.responsive_checks(page, surface)
            assert issue["rule"] == "scroll-hidden-control" and issue["widths"] == [768]
            page.set_content("""<style>@media(width < 768px) or (width > 1024px){main a{display:none}}
              @media(width:768px){button{display:none}}</style>
              <nav><a href="/work">Work</a></nav><main><a href="/work">Browse work</a></main>
              <button id="add">Add</button>""")
            before = {"elements": [[["href:/work", "text:Work"], True], [["id:add"], True]]}
            screen = dict(name="Work", composition=dict(actions=[dict(id=1, do="Add", keys=["id:add"])]))
            issues = audit.responsive_checks(page, screen, {str(w): before for w in ui_improve.WIDTHS}, {"1": "keep"})
            assert [(x["rule"], x["widths"]) for x in issues] == [
                ("duplicate-action", [768]), ("missing-keep-actions", [768]), ("duplicate-action", [1024])]
            page.set_content("""<nav><a href="/work">Work</a></nav><main><a href="/item">Item</a></main>
              <div hidden data-ui-shell="nav"><a href="/desktop">Desktop</a></div>
              <div hidden data-ui-shell="bottom-nav"><a href="/phone">Phone</a></div>
              <dialog><nav><a href="/detail?id=4">Example</a><a href="#top">Top</a></nav></dialog>""")
            assert page.evaluate(ui_improve.KEPT)["nav_links"] == ["/work", "/desktop", "/phone", "/detail?id=4", "#top"]
            screen["composition"]["actions"] = [dict(id=1, do="Work", keys=["href:/work"]),
                                                dict(id=2, do="Change", keys=["href:/work", "text:Change"])]
            before = {"links": [["/work", True]], "elements": [
                [["href:/work", "text:Work"], True], [["href:/work", "text:Change"], True]]}
            issues = audit.responsive_checks(page, screen, {"768": before}, {"1": "hide", "2": "keep"})
            assert [x["rule"] for x in issues] == ["unexpected-navigation", "missing-keep-actions"]
            assert "3개" in issues[0]["what"] and "/phone" in issues[0]["what"] and "Change" in issues[1]["what"]
            page.set_content("""<style>@media(width:768px){main button{display:none}}
                nav button{display:none}
                @media(width:1024px){nav button{display:block}}</style>
                <nav><button data-feature="open">Start</button></nav>
                <main><button data-feature="open">Open</button></main>
                <article><button data-feature="open">Open row</button></article>""")
            fresh = dict(name="Desk", features=["open"], composition=dict(actions=[
                dict(id=1, do="Open", keys=["feature:open"])]))
            issues = audit.responsive_checks(page, fresh, {}, {"1": "keep"})
            assert [(i["rule"], i["widths"]) for i in issues] == [("duplicate-action", [1024])]
            page.locator("article").evaluate("el=>el.remove()")
            issues = audit.responsive_checks(page, fresh, {}, {"1": "keep"})
            assert [(i["rule"], i["widths"]) for i in issues] == [
                ("missing-keep-actions", [768]), ("duplicate-action", [1024])]
            page.set_content("""<style>@media(min-width:1100px) and (max-height:750px) {
                main {min-width:2000px} }</style><main>Work</main>""")
            issue, = audit.responsive_checks(page, screen)
            assert issue["rule"] == "horizontal-overflow" and issue["widths"] == [ui_improve.KEPT_AT]
        finally:
            page.close()
    ui_browser.run(check)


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
            hero = ('<div style="overflow:hidden;width:180px;white-space:nowrap">'
                    '<h1>Title</h1><svg aria-hidden="true" width="320" height="48"></svg></div>')
            page.set_content(hero)
            assert not audit.audit_page(page, screen, 375)["metrics"].get("clipped")
            page.set_content(hero.replace("Title", "A headline too long for this screen"))
            assert "A headline" in audit.audit_page(page, screen, 375)["metrics"]["clipped"]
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


@pytest.mark.parametrize("rejected", [False, True])
def test_rendered_review_repairs_and_guards_adoption(mockup_run, rejected):
    w, run = setup_studio(mockup_run, 1)
    run["candidates"]["items"][0]["visual_review"] = True
    run["screens"][0]["shots"] = {}
    phases = []
    long_page = GOOD.replace("<main ", '<main style="min-height:200vh" ')

    def turn(child, run, text, system, where, images, **opts):
        phases.append(child.phase)
        if child.phase == "studio:visual":
            assert opts["role_slot"] == "main" and not opts["write"] and not opts["tools"]
            assert len(images) == 2 and all(p.is_file() for p in images)
            assert [p.name for p in images] == ["first-1920.png", "first-375.png"]
            assert "Clear grouping" not in text and "Order history" not in text
            assert [r["image"] for r in json.loads(text)["images"]] == [1, 2]
            bad = rejected or phases.count("studio:visual") == 1
            rows = [dict(image=i, first="주문 내역", keep="제목", fix="큰 버튼" if bad and i == 1 else "")
                    for i in (1, 2)]
            return "```ui-visual\n" + json.dumps(rows) + "\n```"
        if child.phase == "studio:gate-repair":
            assert "큰 버튼" in text and "visual-review" in text
            return mockup_reply(["Home"], long_page.replace("30vh", "28vh"))
        return mockup_reply(["Home"], long_page)

    with patch.object(refactor, "turn", side_effect=turn), patch.object(audit, "optional_impeccable_detect", return_value=[]):
        item = mock.built(w, run)["candidates"]["items"][0]
    assert phases[-3:] == ["studio:visual", "studio:gate-repair", "studio:visual"]
    assert phases.count("studio:gate-repair") == (2 if rejected else 1)
    assert item["visual_review"] and bool(item["problems"]) == rejected
    screens = ui_candidates.screens_of(run)
    if rejected:
        with pytest.raises(HTTPException, match="수정"):
            ui_visual.require_review(item, screens)
    else:
        ui_visual.require_review(item, screens)
        view = item["views"]["Home"]
        first = Path(view["first_shots"]["375"])
        assert first.read_bytes() != Path(view["shots"]["375"]).read_bytes()
        verdict = view["visual"]["375"].pop("first")
        with pytest.raises(HTTPException, match="검증"):
            ui_visual.require_review(item, screens)
        view["visual"]["375"]["first"] = verdict
        original = first.read_bytes()
        first.write_bytes(b"changed")
        with pytest.raises(HTTPException, match="검증"):
            ui_visual.require_review(item, screens)
        first.write_bytes(original)
    item["problems"] = []
    Path(item["shots"]["375"]).write_bytes(b"changed")
    with pytest.raises(HTTPException, match="검증"):
        ui_visual.require_review(item, screens)


def test_recheck_siblings_after_repair_without_recapturing_them(mockup_run):
    w, run = setup_studio(mockup_run, 2)
    run["candidates"]["items"][0]["visual_review"] = True
    repairs, reviews = [], []

    def turn(child, run, text, system, where, images, **opts):
        if child.phase == "studio:visual":
            rows = json.loads(text)["images"]
            reviews.append([r["screen"] for r in rows])
            rejected = ["Home", "Settings", None][len(reviews) - 1]
            return "```ui-visual\n" + json.dumps([
                dict(image=r["image"], first="Content", keep="Type",
                     fix="Match spacing" if r["screen"] == rejected else "") for r in rows]) + "\n```"
        name = text.split("Design only ")[1].split(" at ")[0]
        if child.phase == "studio:gate-repair":
            repairs.append(name)
            return mockup_reply([name], GOOD.replace("30vh", "28vh"))
        return mockup_reply([name], GOOD)

    with patch.object(refactor, "turn", side_effect=turn), patch.object(audit, "optional_impeccable_detect", return_value=[]), \
            patch.object(mock, "_screenshots", wraps=mock._screenshots) as shots:
        item = mock.built(w, run)["candidates"]["items"][0]
    assert reviews == [["Home", "Home", "Settings", "Settings"]] * 3
    assert repairs == ["Home", "Settings"] and not item["problems"]
    assert shots.call_count == 12  # Two drafts, two initial screens and one changed screen per repair, at both widths.
    ui_visual.require_review(item, ui_candidates.screens_of(run))


def test_visual_review_cannot_skip_a_width_or_return_an_implicit_pass():
    row = dict(image=1, first="Content", keep="Type", fix="")
    for response in [[row], [row, row], [row, {**row, "image": 2, "fix": None}]]:
        with pytest.raises(ValueError):
            ui_visual.verdicts(response, [1, 2])
    assert studio.select_keystone([dict(name="Other", path="/"), dict(name="Work", primary=True)])["name"] == "Work"


def test_wide_command_rows_use_rendered_content_and_keep_real_media():
    def check(browser):
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        try:
            def measure(inner, size=False):
                source = '<style>button{width:40vw;height:7em;font:inherit}</style>' + inner
                page.set_content(GOOD.replace("</main>", source + "</main>"))
                screen = dict(name="Options", size=[1440, 900] if size else None)
                issues = audit.audit_page(page, screen, 1440)["craft"]
                return any(f["rule"] == "stretched-commands" for f in issues)

            actions = "<button>Browse</button><button>Import</button>"
            assert measure(actions)
            assert not measure(actions, size=True)
            assert not measure(actions.replace("Import", "<svg width='350' height='80'></svg>Import"))
            assert not measure("<button>Browse</button>")
        finally:
            page.close()
    ui_browser.run(check)


def test_reviewed_variant_uses_resumable_worker_and_rechecks_only_the_edit(mockup_run):
    from main import ui_variants

    w, run = setup_studio(mockup_run, 2)
    item = dict(run["candidates"]["items"][0], summary="before", label="old", answers=[], folded=[], visual_review=True)
    turns = []

    def turn(child, run, prompt, system, where, images, **options):
        assert child.phase == "studio:visual"
        request = json.loads(prompt)
        turns.append([entry["screen"] for entry in request["images"]])
        if len(turns) == 2:
            assert [r["screen"] for r in request["related_reference_images_do_not_grade"]] == ["Settings"] * 2
        return "```ui-visual\n" + json.dumps([dict(image=r["image"], first="Next", keep="Type", fix="")
                                            for r in request["images"]]) + "\n```"

    with patch.object(refactor, "turn", side_effect=turn):
        _, item = mock.save_round(w, run, item, {"Home": GOOD, "Settings": GOOD})
        file = Path(item["mockups"]["Home"]).parent / "choice.html"
        file.write_bytes(GOOD.replace("Order history", "Current orders").encode())
        choices = [dict(k=i, mockup=str(file), mockups={**item["mockups"], "Home": str(file)},
                        label="choice", answers=[], summary="new", folded=[]) for i in range(1,4)]
        run = ui_improve.update(w.repo.name, w.rid, state="done")
        ui_variants.changed(w.repo, w.rid, run, dict(item, variants=dict(items=choices, screen="Home",
                            move="bolder", text="", element=dict(tag="h1", selector="h1"))))
        pending = ui_variants.accept(w.rid, 1, 1)
        assert pending["candidates"]["items"][0]["state"] == "built" and len(turns) == 1
        done = mock.built(w, pending)["candidates"]["items"][0]
    assert turns == [["Home", "Home", "Settings", "Settings"], ["Home", "Home"]]
    assert "Current orders" in mock.read_mockups(done)["Home"]
    assert done["views"]["Settings"]["reviewed"] == item["views"]["Settings"]["reviewed"]
    ui_visual.require_review(done, ui_candidates.screens_of(run))


def test_additional_concept_is_chosen_once_and_states_reuse_locked_html(mockup_run):
    w, run = setup_studio(mockup_run, 2)
    group = run["candidates"]
    group["items"][0]["preset"] = "concept"
    run["screens"][1].update(state_of="Home", surface="app")
    run = ui_improve.update(w.repo.name, w.rid, screens=run["screens"], candidates=group)
    shortcut = '<button style="height:44px" aria-controls="filters">Filters</button>'

    def turn(child, run, text, system, where, images, **opts):
        assert "design-pass for the screen studio" in system
        assert ("Explore a new spatial metaphor" in text) == (child.phase == "studio:keystone")
        if child.phase != "studio:keystone":
            assert "Locked visual direction: illuminated map" in text
        if child.phase == "studio:polish":
            assert "second selected tab" in text and "thumbnail size" in text
        if child.phase == "studio:fanout":
            assert "State of Home" in text and GOOD in text
            return mockup_reply(["Settings"], GOOD.replace("</main>", shortcut * 2 + "</main>"))
        if child.phase == "studio:gate-repair":
            assert "duplicate-action" in text and "State of Home" in text
            return mockup_reply(["Settings"], GOOD.replace("</main>", shortcut + "</main>"))
        result = mockup_reply(["Home"], GOOD)
        if child.phase == "studio:keystone":
            return result.replace('"answers":[]', '"answers":[],"direction":"illuminated map"')
        return result

    with patch.object(refactor, "turn", side_effect=turn), patch.object(audit, "optional_impeccable_detect", return_value=[]):
        item = mock.built(w, run)["candidates"]["items"][0]
    assert item["studio"]["direction"] == "illuminated map"
    assert "illuminated map" in ui_candidates.aim(item)
    assert item["studio"]["repaired"] and not item["problems"]
    assert mock.read_mockups(item)["Settings"].count(shortcut) == 1


@pytest.mark.parametrize("count,candidates,expected", [(1, 1, 2), (3, 2, 10)])
def test_render_polish_spread_and_repair(mockup_run, count, candidates, expected):
    w, run = setup_studio(mockup_run, count, candidates)
    fast = {"model": "agy:helper", "effort": ""}
    run = ui_improve.update(w.repo.name, w.rid, roles={"main": run["role"], "fast": fast})
    phases = []
    first = threading.Event()

    def turn(child, run, text, system, where, images, **opts):
        child.budget.call()
        child.budget.charge({"input_tokens": 3, "output_tokens": 4})
        name = text.split("Design only ")[1].split(" at ")[0]
        phase = child.phase
        phases.append((phase, name))
        if phase in ("studio:fanout", "studio:gate-repair"):
            assert opts["role_slot"] == "fast" and opts["role"] == fast and opts["effort"] == ""
        else:
            assert opts["role_slot"] == "main" and opts["role"] == run["role"]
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


def test_detector_cleanup_after_deadline_keeps_completed_result(tmp_path):
    (tmp_path / "DevToolsActivePort").write_bytes(b"1234")
    status = {}
    with patch.object(audit, "time") as clock, patch.object(audit.ui_scan, "engine", return_value=["engine"]), \
         patch.object(audit.tempfile, "TemporaryDirectory", return_value=nullcontext(tmp_path)), \
         patch("playwright.sync_api.sync_playwright") as playwright, patch.object(mock, "_loaded"), \
         patch.object(ui_improve, "detected", return_value=[{"rule": "test"}]):
        clock.monotonic.return_value = 0
        context = playwright.return_value.__enter__.return_value.chromium.launch_persistent_context.return_value
        context.close.side_effect = lambda: setattr(clock.monotonic, "return_value", 16)
        found = audit.optional_impeccable_detect(tmp_path, None, {}, [1920, 375], threading.Event(), status=status)
        assert len(found) == 2 and status["impeccable_status"] == "done"


def test_optional_detector_stays_offline_and_honors_stop(tmp_path):
    halt = threading.Event()
    with patch.object(audit.ui_scan, "engine", return_value=["npx", "--yes", "package"]), \
         patch.object(ui_improve, "detected") as detector:
        status = {}
        assert audit.optional_impeccable_detect(tmp_path, None, {}, [1920], halt, status=status) == []
        assert status["impeccable_status"] == "unavailable"
        detector.assert_not_called()
        halt.set()
        with pytest.raises(refactor.Stop) as stopped:
            audit.optional_impeccable_detect(tmp_path, None, {}, [1920], halt)
        assert stopped.value.reason == "cancelled"


def test_spread_cancels_running_and_queued_siblings(mockup_run, monkeypatch):
    w, run = setup_studio(mockup_run, 3)
    job = studio.Studio(w, run, run["candidates"]["items"][0])
    job.state.update(keystone_shots={}, contract={"tokens": "", "shell_styles": "", "shell": {}})
    monkeypatch.setattr(studio, "FANOUT_WORKERS", 2)
    started = threading.Event()
    calls = []

    def turn(phase, screen, *args):
        calls.append(screen["name"])
        if screen["name"] == "Home":
            assert started.wait(5)
            raise RuntimeError("failed")
        started.set()
        assert w.halt.wait(5)
        raise refactor.Stop("cancelled")

    monkeypatch.setattr(job, "turn", turn)
    with pytest.raises(RuntimeError, match="failed"):
        job.spread(job.screens)
    assert sorted(calls) == ["Home", "Settings"] and w.halt.is_set()


def test_resume_gate_preserves_repaired_keystone_and_rebuilds_missing_shots(mockup_run, monkeypatch):
    w, run = setup_studio(mockup_run, 2)
    monkeypatch.setattr(studio, "FANOUT_WORKERS", 1)
    broken = GOOD.replace("margin:0", "margin:0;width:2300px")
    calls = []

    def turn(child, run, text, system, where, images, **opts):
        name = text.split("Design only ")[1].split(" at ")[0]
        if child.phase != "studio:gate-repair":
            return mockup_reply([name], broken)
        calls.append(name)
        if name == "Home":
            assert len(images) == 2
            return mockup_reply([name], GOOD).replace("Clear orders", "Repaired home")
        if len(calls) == 2:
            raise RuntimeError("pause")
        assert len(images) == 4 and all(path.is_file() for path in images)
        return mockup_reply([name], GOOD)

    with patch.object(refactor, "turn", side_effect=turn), patch.object(audit, "optional_impeccable_detect", return_value=[]):
        with pytest.raises(RuntimeError, match="pause"):
            mock.built(w, run)
        assert w.halt.is_set()
        saved = ui_improve.load(w.repo.name, w.rid)
        checkpoint = saved["candidates"]["items"][0]["studio"]
        assert checkpoint["repaired_screens"] == ["Home"]
        checkpoint["keystone_shots"] = {}
        done = mock.built(ui_improve.Worker(w.repo, saved), saved)
    item = done["candidates"]["items"][0]
    assert calls == ["Home", "Settings", "Settings"]
    assert item["label"] == "Repaired home" and item["state"] == "done"


def test_font_priority_variable_weights_and_latin_aliases(tmp_path, monkeypatch):
    user, system = tmp_path / "user", tmp_path / "system"
    user.mkdir()
    system.mkdir()
    monkeypatch.setattr(ui_fonts, "roots", lambda: (user, system))
    for name in ("segoeui.ttf", "CascadiaMono.ttf", "Pretendard-Regular.woff2"):
        (system / name).touch()
    (user / "Pretendard-Regular.ttf").touch()
    (user / "JetBrainsMono.ttf").write_bytes(bytes(5) + b"\x01" + bytes(6) + b"fvar" + bytes(12))
    ui_fonts.registry.cache_clear()
    try:
        fonts = ui_fonts.registry()
        assert fonts["sans"].path == user / "Pretendard-Regular.ttf"
        assert fonts["mono"].path.parent == user and fonts["mono"].weight == "100 900"
        (user / "Pretendard-Regular.woff2").touch()
        ui_fonts.registry.cache_clear()
        assert ui_fonts.registry()["sans"].path == user / "Pretendard-Regular.woff2"
        for path in [*user.iterdir(), system / "Pretendard-Regular.woff2"]:
            path.unlink()
        ui_fonts.registry.cache_clear()
        fonts = ui_fonts.registry()
        assert fonts["mono"].weight == "100 900"
        assert fonts["sans"].families == ("UI Sans",)
    finally:
        ui_fonts.registry.cache_clear()


def test_audit_compact_forms_nontext_controls_and_complex_backgrounds():
    def check(browser):
        page = browser.new_page(viewport={"width": 375, "height": 812})
        try:
            page.set_content("""<body style="font-size:16px"><label style="display:block;height:44px">
                <input type="checkbox" style="appearance:none;height:16px;width:16px;font-size:8px;background:black">
                Remember this account</label>
                <button style="height:44px;font-size:16px;color:white;background:linear-gradient(black,navy)">
                <span>Continue</span></button><p style="color:transparent">Masked</p></body>""")
            metrics = audit.audit_page(page, dict(name="Form"), 375)["metrics"]
            assert not any(metrics[k] for k in ("undersized_targets", "undersized_text", "low_contrast_count"))
            page.set_viewport_size({"width": 1920, "height": 1080})
            page.set_content('<main style="width:300px;margin:auto">' + "Account details " * 8 +
                             '<input><button>Confirm</button></main>')
            result = audit.audit_page(page, dict(name="Form"), 1920)
            assert result["metrics"]["content_coverage"] < .15
            assert "blank-canvas" not in {i["rule"] for i in result["floor"]}
            page.set_content('<main><canvas width="1600" height="900"></canvas>Lots of explanatory text</main>')
            result = audit.audit_page(page, dict(name="Canvas"), 1920, mode="app")
            assert result["metrics"]["blank_canvas_only"] and result["floor"][0]["rule"] == "blank-canvas"
            page.evaluate("""() => {
                const ctx = document.querySelector('canvas').getContext('2d')
                ctx.fillRect(0,0,800,900)
            }""")
            assert not audit.audit_page(page, dict(name="Canvas"), 1920, mode="app")["floor"]
            page.set_content('<main aria-busy="true" style="height:800px">Still preparing your data</main>')
            assert audit.audit_page(page, dict(name="Busy"), 1920)["metrics"]["loading_or_empty"]
            page.set_content("<body>Done</body>")
            result = audit.audit_page(page, dict(name="Dialog", size=[300, 200]), 1920)
            assert "blank-canvas" not in {i["rule"] for i in result["floor"]}
        finally:
            page.close()
    ui_browser.run(check)


def test_short_card_row_and_drawing_tools_are_real_content():
    def check(browser):
        page = browser.new_page(viewport={"width": 1920, "height": 1080})
        header = "<header><button>Home</button><button>Account</button><button>Help</button></header>"
        card = '<article style="width:400px">' + '<div style="height:28px">Character detail</div>' * 7 + '</article>'
        canvas = '<canvas width="1600" height="900"></canvas>'
        tools = "".join(f"<button>{name}</button>" for name in ("Pen", "Rub", "Size", "Undo", "Use"))

        def measure(body):
            page.set_content(header + "<main>" + body + "</main>")
            return audit.audit_page(page, dict(name="Workspace"), 1920, mode="app")

        try:
            row = measure('<section style="display:flex">' + card * 3 + '</section>')
            m = row["metrics"]
            assert .11 < m["main_bbox_coverage"] < .12 and m["main_leaves"] == 21 and not m["main_inputs"]
            assert not row["floor"]
            editor = measure("<div>" + tools + "</div>" + canvas)
            assert editor["metrics"]["main_controls"] == 5 and not editor["metrics"]["blank_canvas_only"]
            assert not editor["floor"]
            empty = measure(canvas)
            assert empty["metrics"]["blank_canvas_only"] and empty["floor"][0]["rule"] == "blank-canvas"
        finally:
            page.close()

    ui_browser.run(check)


def test_actions_respect_baseline_and_protected_keys():
    screen = dict(name="Home", composition={"actions": [
        dict(id=1, do="desktop", keys=["id:desktop"]), dict(id=2, do="hidden", keys=["id:hidden"])]})
    result = {"floor": []}
    record = {"elements": [(["id:hidden"], False)]}
    marks = {"1": "keep", "2": "hide"}
    audit.check_actions(result, screen, 375, marks, record, record)
    assert not result["floor"]
    before = {"elements": [(["testid:terms", "href:/privacy", "text:Privacy"], True)]}
    audit.check_actions(result, screen, 375, marks, record, before)
    message = result["floor"][0]["what"]
    assert "testid:terms" in message and "href:/privacy" in message


def test_studio_theme_contract_and_missing_baseline(mockup_run):
    w, run = setup_studio(mockup_run, 1)
    (ui_improve.folder_of(w.repo.name, w.rid) / "kept.json").unlink()
    screen = run["screens"][0]
    screen["theme"] = "dark"
    job = studio.Studio(w, run, run["candidates"]["items"][0])
    with patch.object(refactor, "turn", return_value=mockup_reply(["Home"], GOOD)) as turn:
        job.turn("keystone", screen, "Build", [])
    contract = ui_candidates.theme_contract([screen], "recompose")
    assert contract and contract in turn.call_args.args[2]


def test_studio_reports_remaining_floor_after_repair(mockup_run):
    w, run = setup_studio(mockup_run, 1)
    empty = GOOD.replace("Order history", "").replace("Review your orders and returns", "Empty")
    with patch.object(refactor, "turn", return_value=mockup_reply(["Home"], empty)), \
         patch.object(audit.ui_scan, "engine", side_effect=RuntimeError("offline")):
        mock.built(w, run)
    item = ui_improve.load(w.repo.name, w.rid)["candidates"]["items"][0]
    assert item["studio"]["repaired"] and item["studio"]["impeccable_status"] == "failed"
    assert any("blank-canvas" in p for p in item["problems"])
    assert item["rounds"][0]["problems"] == item["problems"]
