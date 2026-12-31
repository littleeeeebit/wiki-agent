"""Exercise studio turns with controlled replies and real browser captures."""
import json
import threading
from pathlib import Path
from contextlib import nullcontext
from unittest.mock import Mock, call, patch

import pytest
from fastapi import HTTPException

from main import refactor, ui_browser, ui_candidates, ui_fonts, ui_improve, ui_mockup_audit as audit
from main import ui_consistency, ui_mockup_studio as studio, ui_mockups as mock, ui_sessions, ui_visual
import test_ui_candidates

mockup_run = test_ui_candidates.mockup_run
mockup_reply = test_ui_candidates.mockup_reply
STRONG = '```ui-keystone-review\n{"verdict":"pass","keep":"제목","critique":""}\n```'
ART = dict(surface_mode="operate", protagonist_action="직접 입력을 중심에 두고 예시는 작게", aesthetic_thesis="잉크색 활자와 여백")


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


def test_local_transfer_preserves_adjacent_content_and_disclosure_state():
    note = "This action is available in the desktop application."
    before = f"<main><p>{note} Read more here.</p><details><summary>Tools</summary></details></main>"
    after = before.replace("Tools", "Export")
    mock.check_transfer(before, after, "main > details")
    with pytest.raises(ValueError, match="adjacent"):
        mock.check_transfer(before, after.replace("Read more", "Start"), "main > details")
    opened = after.replace("<details>", "<details open>")
    with pytest.raises(ValueError, match="temporary preview"):
        mock.check_transfer(before, opened, "main > details")
    mock.check_transfer(before, opened, "main > details", keep_initial=False)
    pair = '<style>@media (max-width:600px){button {color:red}}</style><button id="a">A</button><button>B</button>'
    with pytest.raises(ValueError, match="shared styles"):
        mock.check_transfer(pair, pair.replace("red", "blue"), "#a")
    mock.check_transfer(pair, pair.replace("</style>", "#a {color:blue}</style>"), "#a")
    body = '<main><button id="a">A</button><button>B</button></main><script>init()</script>'
    styled = body.replace('<button id=', '<style>#a{color:blue}</style>\n<button id=')
    mock.check_transfer(body, styled, "#a")
    with pytest.raises(ValueError, match="adjacent"):
        mock.check_transfer(body, styled.replace("init()", "other()"), "#a")
    with pytest.raises(ValueError, match="shared styles"):
        mock.check_transfer(body, styled.replace("#a{", "button{"), "#a")
    original = '<main><article id="x"><button>A</button></article><p>Keep</p><aside>B</aside></main>'
    moved = '<main><p>Keep</p><article id="x"><button>Go</button></article><aside>C</aside></main>'
    selected = ["#x", "#x button", "aside"]
    mock.check_transfer(original, moved, selected)
    with pytest.raises(ValueError, match="adjacent"):
        mock.check_transfer(original, moved.replace("Keep", "Leak"), selected)
    with pytest.raises(ValueError, match="adjacent"):
        mock.check_transfer(original, moved.replace("Keep", "Leak"), [*selected, "#runtime-only"])


@pytest.mark.parametrize("verdict,blocked_a,blocked_b,option,suffix,winner", [
    ("pass", False, False, None, "", "a"),
    ("refine", False, False, 1, "", "b"),  # SHA-256(a1920a375b1920b375) has an odd first byte.
    ("pivot", False, False, 1, "1", "a"),
    ("pivot", False, False, 1, "", "b"),
    ("refine", True, True, 2, "1", "b"),
    ("pass", True, False, None, "", "b"),
    ("pivot", False, True, None, "", "a"),
])
def test_keystone_locks_only_the_floor_and_taste_winner(mockup_run, verdict, blocked_a, blocked_b, option, suffix, winner):
    w, run = setup_studio(mockup_run, 2)
    item = run["candidates"]["items"][0]
    item.update(visual_review=True, concept=dict(name="Paper", line="Ledger", pc="Grid", phone="Stack", **ART))
    job = studio.Studio(w, run, item)
    job.draft.mkdir(parents=True)
    views, turns, reviews = {}, [], []
    defect = dict(tier="floor", what="잘림")
    strong = verdict == "pass"
    taste = {"verdict": verdict, "keep": "책 표지", "critique": "" if strong else "예시 축소"}

    def generate(child, run, target, screens, prompt, path, images, tools, *, phase):
        turns.append(phase.removeprefix("studio:"))
        key = "a" if phase == "studio:keystone" else "b"
        assert all(value in prompt for value in ART.values())
        if key == "b":
            assert images[:2] == tuple(studio.pictures(views["a"]["shots"]))
            assert all(taste[k] in prompt for k in ("keep", "critique"))
            assert ("잘림" in prompt) == blocked_a
            if verdict == "pivot":
                assert "Creative Pivot" in prompt and "clean slate" in prompt and "DOM skeleton" in prompt
                assert "Current screen" not in prompt and "ui-patch:Home" not in prompt and not target["mockups"]
            else:
                assert "Current screen" in prompt and "ui-patch:Home" in prompt
                assert Path(target["mockups"]["Home"]).name == "keystone-a.html"
        return dict(html={"Home": GOOD.replace("Order history", key)}, summary=key,
                    answers=[1 if key == "a" else 2], direction=f"style {key}")

    def render(path, meta, prefix):
        key = meta["summary"]
        assert path.name == f"keystone-{key}.html"
        shots = {}
        for size in ("1920", "375"):
            shot = job.draft / f"{prefix}{size}.png"
            shot.write_bytes((key + size + (suffix if key == "b" and size == "375" else "")).encode())
            shots[size] = str(shot)
        views[key] = dict(shots=shots, audits={"375": dict(floor=[defect] if key == "a" and blocked_a else [])})
        return views[key]

    def asked(worker, run, phase, text, tag, validate, images, **opts):
        reviews.append(tag)
        assert opts["isolate"] and not opts["write"] and not opts["tools"] and not opts["git_check"]
        assert "style a" not in text and "style b" not in text
        manifest = json.loads(text)
        assert {k: manifest[k] for k in ART} == ART and "Paper" not in text
        if tag == "ui-keystone-review":
            assert images == tuple(studio.pictures(views["a"]["shots"]))
            return validate(taste)
        assert tag == "ui-pairwise" and option is not None
        order = "ab" if suffix else "ba"
        assert images == tuple(p for key in order for p in studio.pictures(views[key]["shots"]))
        assert [r["option"] for r in json.loads(text)["images"]] == [1, 1, 2, 2]
        return validate(dict(winner=option, reason="입력 강조"))

    with patch.object(mock, "generated", generate), patch.object(job, "render", render), \
            patch.object(ui_sessions, "invalidate") as reset, patch.object(job, "turn", wraps=job.turn) as turn, \
            patch.object(audit, "optional_impeccable_detect", side_effect=[[], [defect] if blocked_b else []]) as lint, \
            patch.object(ui_improve, "asked", asked):
        job.lock([])
        job.lock([])  # Resuming a locked candidate must not repeat generation or either review.
        state = job.state
        assert state["draft_taste"] == {**taste, "pass": strong}
        assert ui_visual.keystone_review(w, run, item, job.key, views["a"], job.folder) == state["draft_taste"]
        if option:
            cached = ui_visual.pairwise_pick(w, run, item, job.key, views["a"], views["b"], job.folder)
            assert cached == state["keystone_pairwise"] == dict(winner=winner, reason="입력 강조")
            assert json.loads(next((job.folder / "visual").glob("pairwise-*.json")).read_bytes()) == cached
    assert reviews == ["ui-keystone-review"] + (["ui-pairwise"] if option else [])
    assert turns == (["keystone"] if strong and not blocked_a else ["keystone", "polish"])
    if len(turns) == 2:
        assert turn.call_args.args[-1] == (None if verdict == "pivot" else Path(state["draft_html"]))
    assert reset.call_count == (verdict == "pivot")
    assert lint.call_count == len(turns)
    assert state["stage"] == "fanout" and state["direction"] == f"style {winner}"
    assert state["keystone_meta"] == state["screen_meta"]["Home"] and state["keystone_meta"]["summary"] == winner
    assert state["keystone_meta"]["answers"] == [1 if winner == "a" else 2]
    assert state["keystone_shots"] == views[winner]["shots"]
    assert Path(state["keystone_html"]).name == f"keystone-{winner}.html"
    assert state["completed_screens"] == {"Home": state["keystone_html"]}


def test_blind_reviews_require_explicit_decisions_and_an_explanation_for_rejection():
    legacy = {"pass": False, "keep": "표지", "critique": "예시 축소"}
    assert ui_visual._taste(legacy, cached=True) == dict(legacy, verdict="refine")
    assert ui_visual._taste({"pass": True, "keep": "제목", "critique": ""}, cached=True)["verdict"] == "pass"
    for value in (legacy, dict(legacy, verdict="redo"), dict(legacy, verdict="pass"), {**legacy, "pass": 0, "verdict": "pivot"},
                  dict(legacy, verdict="refine", critique=" "), dict(legacy, verdict="pivot", critique=""),
                  dict(legacy, verdict="pivot", keep="x" * 601), dict(legacy, verdict="refine", critique=4), {}):
        with pytest.raises(ValueError):
            ui_visual._taste(value)
    with pytest.raises(ValueError):
        ui_visual._taste(dict(legacy, verdict=None), cached=True)
    for winner in (True, 0, 3, "2"):
        with pytest.raises(ValueError):
            ui_visual._pick(dict(winner=winner, reason="표지"))


def test_fixed_keystone_caches_only_valid_decisions_for_the_same_pixels(mockup_run, tmp_path):
    _, run, w = mockup_run
    screen = dict(run["screens"][0], size=[390, 844])
    shot = tmp_path / "window.png"
    shot.write_bytes(b"first")
    view = dict(shots={"1920": str(shot)})

    def review():
        return ui_visual.keystone_review(w, run, {}, screen, view, tmp_path)

    with patch.object(refactor, "turn", return_value=STRONG) as turn:
        assert review() == review() and turn.call_count == 1
        assert turn.call_args.args[5] == (shot,)
        next((tmp_path / "visual").glob("keystone-*.json")).write_bytes(b'{"pass": true}')
        assert review()["pass"] and turn.call_count == 2
        shot.write_bytes(b"other")
        assert review()["pass"] and turn.call_count == 3


def test_legacy_keystone_cache_can_refine_but_cannot_decide_a_new_art_brief(mockup_run, tmp_path):
    _, run, w = mockup_run
    screen = dict(run["screens"][0], size=[390, 844])
    shot = tmp_path / "draft.png"
    shot.write_bytes(b"draft")
    view = dict(shots={"1920": str(shot)})
    with patch.object(refactor, "turn", return_value=STRONG) as turn:
        with patch.object(ui_visual, "KEYSTONE_REVIEW", ui_visual._LEGACY_KEYSTONE):
            ui_visual.keystone_review(w, run, {}, screen, view, tmp_path)
        cache = next((tmp_path / "visual").glob("keystone-*.json"))
        cache.write_bytes(b'{"pass":false,"keep":"type","critique":"reduce presets"}')
        assert ui_visual.keystone_review(w, run, {}, screen, view, tmp_path)["verdict"] == "refine"
        assert turn.call_count == 1
        assert ui_visual.keystone_review(w, run, dict(concept=ART), screen, view, tmp_path)["verdict"] == "pass"
        assert turn.call_count == 2


def test_progressive_rounds_keep_the_selected_html_and_expand_only_the_requested_branch(mockup_run):
    from main import ui_adopt, ui_refine

    w, run = setup_studio(mockup_run, 2, 2)
    screens = run["screens"]
    screens.extend(dict(screens[1], name=name, state_of=parent) for name, parent in (
        ("Panel", "Settings"), ("Picker", "Panel"), ("Warning", "Home")))
    group = run["candidates"]
    group.update(progressive=True, screens=[s["name"] for s in screens])
    for i in group["items"]:
        i.update(visual_review=True, concept=dict(line=f"Direction {i['id']}", name="Design", pc="Grid", phone="Stack", **ART))
    run = ui_improve.update(w.repo.name, w.rid, screens=screens, candidates=group)
    turns, reviewed = [], []
    entries = threading.Barrier(2, timeout=30)

    def turn(child, run, text, system, where, images, **opts):
        if child.phase == "studio:keystone-review":
            return STRONG
        if child.phase == "studio:visual":
            reviewed.extend(r["screen"] for r in json.loads(text)["images"])
            return "```ui-visual\n" + json.dumps([
                dict(image=r["image"], first="Orders", keep="Titles", fix="") for r in json.loads(text)["images"]]) + "\n```"
        if child.phase.startswith("build"):
            assert "open=true" in text and "color: red" in text and "ui-patch" in text
            assert images == ui_candidates.seen([first["views"]["Settings"], second["views"]["Settings"]])
            return ('```ui-patch:Settings\n[{"target":"Order history","replacement":"New orders"}]\n```\n'
                    '```ui-candidate\n{"label":"New orders","summary":"New title","answers":[],"folded":[]}\n```')
        name = text.split("Design only ")[1].split(" at ")[0]
        turns.append((child.phase, name))
        assert all(value in text for value in ART.values())
        assert not opts.get("tools")
        if child.phase == "studio:keystone":
            assert "Other design directions" in text
            entries.wait()
        elif child.phase == "studio:workflow":
            cid = 2 if "Candidate 2." in text else 1
            assert "data-studio" in mock.mockup(w.rid, cid, screen="Home", studio=True).body.decode()
            assert b"ui/pick.js" not in mock.mockup(w.rid, cid, screen="Home").body
        if name == "Panel":
            assert "New orders" in text
        if name == "Picker":
            assert "Owned panel" in text
        title = "Owned panel" if name == "Panel" else "Order history"
        if "Candidate 2." in text:
            title = "New orders"
        return mockup_reply([name], GOOD.replace("Order history", title))

    def build(run):
        with patch.object(refactor, "turn", side_effect=turn), patch.object(audit, "optional_impeccable_detect", return_value=[]):
            return mock.built(w, mock.built(w, run))["candidates"]["items"]

    first, second = build(run)
    assert set(first["mockups"]) == set(second["mockups"]) == {"Home", "Settings"}
    assert turns.count(("studio:keystone", "Home")) == 2 and turns.count(("studio:workflow", "Settings")) == 2
    assert not any(phase == "studio:polish" for phase, _ in turns)
    assert not first["problems"]
    with pytest.raises(HTTPException, match="나머지"):
        ui_visual.require_review(first, screens)
    with pytest.raises(HTTPException):
        ui_candidates.revise(w.rid, 1, ui_candidates.Revision(screen="Picker", text="edit"))
    point = ui_refine.Target(tag="h1", selector="main h1", screen="Settings", context="open=true")
    origin = point.model_copy(update=dict(context="color: red", text="New orders"))
    take = ui_refine.Take(source=2, part="Title", screen="Settings", round=0, element=origin)
    change = ui_candidates.Revision(round=0, targets=[point], screen="Settings", take=take)
    for bad in [change.model_copy(update=dict(round=1)), change.model_copy(update=dict(scope="all")),
                change.model_copy(update=dict(take=take.model_copy(update=dict(round=1))))]:
        with pytest.raises(HTTPException):
            ui_candidates.revise(w.rid, 1, bad)
    working = ui_candidates.revise(w.rid, 1, change)
    assert not working["candidates"]["items"][0]["request"]["take"]["diff"]
    edited, _ = build(working)
    original = mock.read_mockups(edited)
    assert "New orders" in original["Settings"] and original["Home"] == GOOD
    with pytest.raises(HTTPException):
        ui_candidates.expand(w.rid, 1, ui_candidates.Expand(screen="Picker", round=0))
    turns.clear()
    reviewed.clear()
    expanded, other = build(ui_candidates.expand(w.rid, 1, ui_candidates.Expand(screen="Picker", round=1)))
    assert turns == [("studio:fanout", "Panel"), ("studio:fanout", "Picker")]
    assert reviewed == ["Panel", "Panel", "Picker", "Picker"]
    assert other == second and expanded["rounds"][:2] == edited["rounds"]
    assert all(mock.read_mockups(expanded)[k] == v for k, v in original.items())
    assert set(expanded["mockups"]) == {"Home", "Settings", "Panel", "Picker"}
    full, _ = build(ui_candidates.expand(w.rid, 1, ui_candidates.Expand(round=2)))
    ui_visual.require_review(full, screens)
    assert "Warning" in full["views"] and len(full["rounds"]) == 4
    restored = ui_adopt.restore(w.rid, 1, ui_adopt.Back(round=1))["candidates"]["items"][0]
    assert mock.read_mockups(restored) == original and restored["studio"]["screens_done"] == 2
    with pytest.raises(HTTPException):
        ui_visual.require_review(restored, screens)


@pytest.mark.parametrize("rejected, progressive", [(False, False), (True, False), (True, True)])
def test_rendered_review_repairs_and_guards_adoption(mockup_run, rejected, progressive):
    w, run = setup_studio(mockup_run, 1)
    run["candidates"]["progressive"] = progressive
    run["candidates"]["items"][0]["visual_review"] = True
    run["screens"][0]["shots"] = {}
    run["screens"][0]["findings"] = [dict(tier="floor", what="Original layout defect")]
    run = ui_improve.update(w.repo.name, w.rid, screens=run["screens"], candidates=run["candidates"])
    phases = []
    repair_keys = []
    long_page = GOOD.replace("<main ", '<main style="min-height:200vh" ')

    def turn(child, run, text, system, where, images, **opts):
        phases.append(child.phase)
        if child.phase == "studio:keystone-review":
            return STRONG
        if child.phase == "studio:visual":
            assert opts["role_slot"] == "main" and not opts["write"] and not opts["tools"]
            assert len(images) == 2 and all(p.is_file() for p in images)
            assert [p.name for p in images] == ["first-1920.png", "first-375.png"]
            assert "Clear grouping" not in text and "Order history" not in text
            assert "unavailable" in system and "working recovery" in system
            assert [r["image"] for r in json.loads(text)["images"]] == [1, 2]
            bad = rejected or phases.count("studio:visual") == 1
            rows = [dict(image=i, first="주문 내역", keep="제목", fix="큰 버튼" if bad and i == 1 else "")
                    for i in (1, 2)]
            return "```ui-visual\n" + json.dumps(rows) + "\n```"
        if child.phase == "studio:gate-repair":
            assert "큰 버튼" in text and "visual-review" in text
            assert "Original layout defect" not in text
            repair_keys.append(opts["session_key"])
            return mockup_reply(["Home"], long_page.replace("30vh", "28vh"))
        if child.phase == "studio:keystone":
            assert "Original layout defect" in text
        return mockup_reply(["Home"], long_page)

    with patch.object(refactor, "turn", side_effect=turn), patch.object(audit, "optional_impeccable_detect", return_value=[]):
        built = mock.built(w, run)
        item = built["candidates"]["items"][0]
    first_review = phases.index("studio:visual")
    retry = ["studio:gate-repair"] if rejected and not progressive else []
    assert phases[first_review:] == ["studio:visual", "studio:gate-repair", "studio:visual"] + retry
    assert item["visual_review"] and bool(item["problems"]) == rejected
    screens = ui_candidates.screens_of(run)
    if rejected:
        with pytest.raises(HTTPException, match="수정"):
            ui_visual.require_review(item, screens)
        with pytest.raises(HTTPException, match="최신 회차"):
            ui_visual.require_review(item, screens, approved_round=1)
        ui_visual.require_review(item, screens, approved_round=0)
        visual = item["views"]["Home"]["visual"]
        missing = visual.pop("375")
        with pytest.raises(HTTPException, match="검증"):
            ui_visual.require_review(item, screens, approved_round=0)
        visual["375"] = missing
        if progressive:
            mock.built(w, built)
            with pytest.raises(HTTPException):
                ui_candidates.revise(w.rid, 1, ui_candidates.Revision(scope="problems", round=1))
            retry_run = ui_candidates.revise(w.rid, 1, ui_candidates.Revision(scope="problems", round=0))
            phases.clear()
            with patch.object(refactor, "turn", side_effect=turn):
                retried = mock.built(w, retry_run)["candidates"]["items"][0]
            assert phases == ["studio:gate-repair", "studio:visual"]
            assert repair_keys[0] == repair_keys[1]
            assert retried["rounds"][0] == item["rounds"][0] and retried["problems"]
    else:
        ui_visual.require_review(item, screens)
        with pytest.raises(HTTPException, match="최신 회차"):
            ui_visual.require_review(item, screens, approved_round=0)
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


@pytest.mark.parametrize("windows", [1, 6])
def test_review_pairs_related_states_with_their_window_even_when_the_batch_is_full(mockup_run, tmp_path, windows):
    w, run = setup_studio(mockup_run, 1)
    paths = {}
    for width in ui_visual.SEEN:
        file = tmp_path / f"{width}.png"
        file.write_bytes(str(width).encode())
        paths[str(width)] = str(file)
    screens = [dict(name=f"Panel {i}", state_of=f"Window {i % windows}", shots=paths) for i in range(6)]
    screens[0]["composition"] = dict(actions=[dict(id=1, keys=["text:Save changes"]),
                                             dict(id=2, keys=["id:cancel", "text:Cancel"]),
                                             dict(id=3, keys=["text:Forgotten"])])
    run["candidates"]["marks"] = {"1": "keep", "2": "hide", "3": "drop"}
    views = {s["name"]: dict(shots=paths, findings=[]) for s in screens}
    views.update({s["state_of"]: dict(shots=paths) for s in screens}, Other=dict(shots=paths))
    views["Window 0"].update(reviewed=["parent"], fingerprint={"375": dict(parts={
        "task": dict(rect=[0, 0, 200, 44]), "search": dict(rect=[0, 64, 200, 44])})})
    views["Panel 0"]["fingerprint"] = {"375": dict(parts={
        "task": dict(rect=[0, 96, 200, 44]), "search": dict(rect=[0, 128, 200, 44])})}
    item = dict(mockups={name: paths["1920"] for name in views}, sync_anchor="Other")
    item["request"] = dict(targets=[dict(screen="Panel 0", width=375, note="Align search", tag="input",
                                         html="private markup", context="private state")])
    counts = []

    def turn(child, run, prompt, system, where, images, **opts):
        req = json.loads(prompt)
        assert len(images) <= ui_improve.MAX_IMAGES
        if any(row["screen"] == "Panel 0" for row in req["images"]):
            assert req["required_labels"] == {"Panel 0": ["Save changes"]}
            assert req["requested_edits"][0]["note"] == "Align search" and "private" not in prompt
        else:
            assert "required_labels" not in req and "requested_edits" not in req
        parents = sorted({v["state_of"] for v in req["images"]})
        assert [v["screen"] for v in req["related_reference_images_do_not_grade"]] == [
            name for name in parents for _ in ui_visual.SEEN]
        counts.append(len(req["images"]))
        return "```ui-visual\n" + json.dumps([dict(image=row["image"], first="Title", keep="Art",
                                                fix="Restore search" if row.get("measured_changes") else "",
                                                role_changes={"task": "Now available", "invented": "Not measured"})
                                            for row in req["images"]]) + "\n```"

    with patch.object(refactor, "turn", side_effect=turn):
        ui_visual.review(w, run, item, screens, views, tmp_path)
    assert sum(counts) == len(screens) * len(ui_visual.SEEN)
    assert all("visual" not in v for name, v in views.items() if not name.startswith("Panel"))
    assert views["Panel 0"]["visual"]["375"]["role_changes"] == {"task": "Now available"}
    assert any(mock.blocking(f) and "Restore search" in f["what"] for f in views["Panel 0"]["findings"])
    assert ui_consistency.audit(screens, views, "Window 0")["critical_count"] == 1
    views["Window 0"]["reviewed"] = ["different render"]
    assert ui_consistency.audit(screens, views, "Window 0")["critical_count"] == 2


def test_render_cache_is_scoped_to_the_evidence_and_validated_on_resume(mockup_run, tmp_path):
    w, run = setup_studio(mockup_run, 1)
    page, shot, before = [tmp_path / name for name in ("mock.html", "after.png", "before.png")]
    for p in (page, shot, before):
        p.write_bytes(b"first")
    run["screens"][0].update(size=[300, 400], shots={"1920": str(before)})
    item = dict(mockups={"Home": str(page)})
    views = dict(Home=dict(shots={"1920": str(shot)}, findings=[]))
    def review():
        ui_visual.review(w, run, item, run["screens"], views, tmp_path)
    with patch.object(refactor, "turn", return_value='```ui-visual\n[{"image":1,"first":"title","keep":"heading","fix":"padding"}]\n```') as turn:
        review()
        review()
        assert turn.call_count == 1 and len(views["Home"]["findings"]) == 1
        next((tmp_path / "visual").glob("*.json")).write_bytes(b"[]")
        review()
        for p in (page, shot, before):
            p.write_bytes(b"next")
            review()
        run["role"]["effort"] = "low"
        review()
        assert turn.call_count == 6 and len(views["Home"]["findings"]) == 1
        first = tmp_path / "prior-render.png"
        first.write_bytes(b"approved preview")
        edit = dict(screen="Home", targets=[dict(note="Align the controls", context="private")])
        repair = dict(scope="problems")
        item.update(request=repair, rounds=[dict(request=edit), dict(request=repair,
                    views={"Home": {"first_shots": {"1920": str(first)}}})])
        review()
        task = json.loads(turn.call_args.args[2])
        assert task["requested_edits"][0]["note"] == "Align the controls"
        assert task["images"][0]["before_edit"] == 2 and turn.call_args.args[5][1] == first
        edit["targets"][0]["note"] = "Keep alignment"
        review()
        assert turn.call_count == 8


def test_recheck_siblings_after_repair_without_recapturing_them(mockup_run):
    w, run = setup_studio(mockup_run, 2)
    run["candidates"]["items"][0]["visual_review"] = True
    repairs, reviews = [], []

    def turn(child, run, text, system, where, images, **opts):
        if child.phase == "studio:keystone-review":
            return STRONG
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
    assert shots.call_count == 10  # One draft, two initial screens and one changed screen per repair, at both widths.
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


@pytest.mark.parametrize("omitted", [False, True])
def test_sibling_states_share_one_parent_and_only_an_omission_is_retried(mockup_run, tmp_path, omitted):
    w, run = setup_studio(mockup_run, 2)
    parent = tmp_path / "window.html"
    source = '<html>\n<svg><path d="' + 'M1 2 ' * 1200 + '"/></svg>\n' + '<br>\n' * 60 + '<p>Original</p>\n</html>'
    parent.write_bytes(source.encode())
    screens = run["screens"]
    states = [dict(screens[0], name=n, state_of="Home") for n in ("Open", "Closed", "Nested")]
    states[-1]["state_of"] = "Open"
    screens.extend(states)
    group = run["candidates"]
    group.update(progressive=True, screens=[s["name"] for s in screens])
    run = ui_improve.update(w.repo.name, w.rid, screens=screens, candidates=group)
    job = studio.Studio(w, run, group["items"][0])
    job.draft.mkdir(parents=True, exist_ok=True)
    job.state.update(keystone_shots={"1920": "unrelated.png"}, completed_screens={"Home": str(parent)}, screen_meta={})
    job.name = "Settings"
    job.item["views"] = {"Home": {"mockup": str(parent), "shots": {"1920": "parent.png", "375": "phone.png"}}}
    job.item["mockups"] = {"Home": str(parent)}
    calls = []

    def turn(child, run, text, system, where, images, **opts):
        calls.append(text)
        assert text.count("<!--ui-art-") == 1 and "M1 2 " not in text
        name = ("Open", "Closed", "Nested")[len(calls) - 1] if omitted else ("Open", "Nested")[len(calls) - 1]
        if name == "Open":
            assert "ui-patch:Open" in text and "ui-patch:Closed" in text and "ui-patch:Nested" not in text
            assert len(images) == 6 and images[:2] == (Path("parent.png"), Path("phone.png"))
        elif name == "Closed":
            assert "Open" in job.state["completed_screens"] and "ui-patch:Open" not in text
            assert len(images) == 4 and images[0] == Path("parent.png")
        assert Path("unrelated.png") not in images
        old = "Open" if name == "Nested" else "Original"
        assert f"<p>{old}</p>" in text
        names = ["Open", "Closed"] if name == "Open" and not omitted else [name]
        edits = "".join(f"```ui-patch:{n}\n" + json.dumps([dict(target=old, replacement=n)]) + "\n```\n" for n in names)
        return edits + '```ui-candidate\n{"label":"Panel","summary":"Updated","answers":[]}\n```'

    with patch.object(refactor, "turn", side_effect=turn):
        job.spread(states)
    assert len(calls) == 2 + omitted
    for s in states:
        saved = Path(job.state["completed_screens"][s["name"]])
        assert saved.read_bytes() == source.replace("Original", s["name"]).encode()
    failing = {n: (dict(mockup=job.state["completed_screens"][n], shots={"1920": f"{n}.png"}), [{"what": n}])
               for n in ("Open", "Closed")}
    job.repair_only = True
    job.rounds = [dict(views={n: dict(reviewed=["old"], reviewed_parent=[n], visual={"375": dict(fix=f"Keep {n} aligned")})
                              for n in failing}), dict(request={"scope": "problems"})]
    for n, (view, _) in failing.items():
        view.update(reviewed=["new"], reviewed_parent=[n] if n == "Open" else ["changed"])
    edits = "".join(f"```ui-patch:{n}\n" + json.dumps([dict(target=n, replacement=f"Fixed {n}")]) + "\n```\n"
                    for n in failing)
    with patch.object(refactor, "turn", return_value=edits + '```ui-candidate\n{"label":"Panel","summary":"Fix","answers":[]}\n```') as repair:
        job.spread(states[:2], failing)
    assert repair.call_count == 1 and repair.call_args.args[5][:2] == (Path("Open.png"), Path("Closed.png"))
    text = repair.call_args.args[2]
    assert "Keep Open aligned" in text and "Keep Closed aligned" not in text
    assert text.count("<!--ui-art-") == 1 and "M1 2 " not in text and "+<p>Closed</p>" in text
    for n in failing:
        assert Path(job.state["completed_screens"][n]).read_bytes() == source.replace("Original", f"Fixed {n}").encode()
    assert parent.read_bytes() == source.encode()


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


@pytest.mark.parametrize("progressive, failure", [
    (False, None), (False, RuntimeError("failed")), (False, refactor.Stop("cancelled")), (True, None)])
def test_build_queued_invalidates_candidate_before_drop(mockup_run, progressive, failure):
    w, run = setup_studio(mockup_run, 1)
    run["candidates"]["progressive"] = progressive
    items = run["candidates"]["items"]
    items[0]["studio"] = {"keystone_meta": {"summary": "Home"}, "keystone_shots": {}}
    cleanup = Mock()
    with (patch.object(mock, "bare_checkout"), patch.object(studio.Studio, "lock"),
          patch.object(studio.Studio, "finish", side_effect=failure),
          patch.object(ui_sessions, "invalidate", cleanup.invalidate),
          patch.object(ui_improve, "dropped", cleanup.dropped),
          pytest.raises(type(failure), match=str(failure)) if failure else nullcontext()):
        studio.build_queued(w, run, items)
    expected = [call.invalidate(w.repo.name, w.rid, 1)]
    if not progressive:
        expected.append(call.dropped(w.repo, mock.worktree_home(w.repo) / f"ui-mock-{w.rid}-1"))
    assert cleanup.mock_calls == expected


def test_build_queued_failed_close_skips_drop_and_releases_waiter(mockup_run):
    repo, run, w = mockup_run
    events = [threading.Event(), threading.Event()]
    with (patch.object(studio, "threading", Event=Mock(side_effect=events)),
          patch.object(mock, "bare_checkout"), patch.object(studio.Studio, "lock", side_effect=RuntimeError("anchor")),
          patch.object(ui_sessions, "invalidate", side_effect=RuntimeError("lease held")) as invalidate,
          patch.object(ui_improve, "dropped") as dropped, pytest.raises(RuntimeError, match="lease held")):
        studio.build_queued(w, run, run["candidates"]["items"])
    invalidate.assert_called_once_with(repo.name, w.rid, 1)
    dropped.assert_not_called()
    assert all(event.is_set() for event in events) and w.halt.is_set()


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
        assert "local('Cascadia Mono'),local('CascadiaMono'),url('/fonts/mono')" in ui_fonts.offline_css("/fonts")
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
    blank = [p for p in item["problems"] if "blank-canvas" in p]
    assert all(any(f"{width}px" in p for p in blank) for width in ui_improve.SEEN)
    assert item["rounds"][0]["problems"] == item["problems"]
