"""The `[화면 개선]` kept check by actions (`main/ui_actions.py`): placeless keys, the marks, the builder's folded
list, and the reach check that clicks a folded action's opener in a real browser."""

import json
import subprocess
import sys

import pytest

from main import ui_actions, ui_improve

# A menu button that mounts its links only when clicked, a terms link, and a control the project's test names.
MENU = """<!doctype html><html><body>
<button aria-label="Menu" onclick="document.getElementById('m').innerHTML = '<a href=&quot;/out&quot;>Sign out</a>'">
=</button><nav id="m"></nav><a href="/terms">Terms of use</a><button id="hidden-save" style="display:none">Save</button>
<input><input name="query" placeholder="Search orders"></body></html>"""
SERVE = ("import http.server, os\nhttp.server.HTTPServer(('127.0.0.1', int(os.environ['PORT'])),"
         " http.server.SimpleHTTPRequestHandler).serve_forever()\n")
SIGN_OUT = {"id": 1, "do": "Sign out", "keys": ["href:/out", "text:Sign out"]}
SAVE = {"id": 2, "do": "Save", "keys": ["id:hidden-save"]}
SEARCH = {"id": 3, "do": "Search orders", "keys": ["name:query"]}


@pytest.mark.parametrize("tag", ["textarea", "select", "button", "a"])
def test_legacy_label_survives_truncated_control_html(tmp_path, tag):
    picture = tmp_path / "1920.png"
    rows = [[0, 0, 10, 16, "", "label", "Prompt", "<label>Prompt</label>"],
            [0, 20, 80, 32, "", tag, "Prompt", f'<{tag} class="truncated']]
    picture.with_suffix(".boxes.json").write_text(json.dumps(rows), encoding="utf-8")
    assert ui_actions.legacy_boxes(picture)["label:Prompt"] == [0, 20, 80, 32]


def test_legacy_visibility_and_control_priority(tmp_path):
    picture = tmp_path / "shot.png"
    picture.write_bytes(b"\x89PNG\r\n\x1a\n" + bytes(8) + (100).to_bytes(4, "big") * 2)
    rows = [[0, 0, 40, 20, "", "button", "Close", '<button aria-label="Close">Close</button>'],
            [0, 0, 10, 10, "", "a", "Close", '<a href="/">Close</a>'],
            [0, 0, 1, 1, "", "h1", "Close", "<h1>Close</h1>"],
            [0, 0, 1, 1, "", "h1", "Orders", "<h1>Orders</h1>"],
            [0, 0, True, 1, "", "button", "Close", '<button aria-label="Close">']]
    picture.with_suffix(".boxes.json").write_text(json.dumps(rows), encoding="utf-8")
    index = ui_actions.legacy_boxes(picture)
    assert index["label:Close"] == [0, 0, 40, 20]
    assert index["text:Close"] == [0, 0, 10, 10]
    assert "text:Orders" not in index
    keys = ["label:Close", "text:Close"]
    screen = {"shots": {str(w): str(picture) for w in (1920, 375, 800)},
              "composition": {"actions": [{"id": 1, "keys": keys}, {"id": 2, "keys": ["text:Orders"]}]}}
    records = {"1920": {"elements": [[keys, True], [["text:Orders"], True]]},
               "375": {"elements": [[keys, False]]}}
    data = ui_actions.action_boxes(screen, records, (1920, 375, 800), tmp_path.resolve())
    assert data["visible_at"] == {"1": ["1920", "800"], "2": ["1920"]}
    assert data["widths"]["1920"]["actions"] == {"1": [[0, 0, .4, .2]]}
    assert data["widths"]["375"]["actions"] == {}


def test_actions_name_known_controls_and_every_action_takes_one_mark():
    controls = [["label:Menu", "text:="], ["name:query", "placeholder:Search orders"]]
    assert ui_actions.actions_shape([{"do": "Open the menu", "keys": ["label:Menu"]}], "Home", controls, 4) == [
        {"id": 4, "do": "Open the menu", "keys": ["label:Menu"]}]
    # Where it sits now goes to the person's table, trimmed; a blank one is left out.
    assert ui_actions.actions_shape([{"do": "Search", "keys": ["name:query"], "where": " top bar, right " + "x" * 80},
                                     {"do": "Menu", "keys": ["label:Menu"], "where": "  "}], "Home", controls, 1) == [
        {"id": 1, "do": "Search", "keys": ["name:query"], "where": ("top bar, right " + "x" * 80)[:60]},
        {"id": 2, "do": "Menu", "keys": ["label:Menu"]}]
    for bad in (None, [{"do": "x", "keys": ["#3"]}], [{"do": "x", "keys": []}], [{"do": "", "keys": ["label:Menu"]}]):
        with pytest.raises(ValueError):   # keys come from the list, never a place among its kind
            ui_actions.actions_shape(bad, "Home", controls, 1)
    actions = [SIGN_OUT, SAVE]
    assert ui_actions.marks_shape({"1": "hide", 2: "keep"}, actions) == {"1": "hide", "2": "keep"}
    for bad in ({"1": "hide"}, {"1": "hide", "2": "maybe"}, {"1": "hide", "2": "keep", "3": "drop"},
                {"1": "hide", "2": ["keep"]}):   # a list is refused as a value, never a TypeError
        with pytest.raises(ValueError):
            ui_actions.marks_shape(bad, actions)
    marks = {"1": "hide", "2": "keep"}
    assert ui_actions.folded_shape([{"action": 1, "opener": "label:Menu"}], marks) == [
        {"action": 1, "opener": "label:Menu"}]
    assert ui_actions.folded_shape(None, marks) == []
    for bad in ([{"action": 2, "opener": "label:Menu"}],   # only a `hide` action folds
                [{"action": 1, "opener": "#3"}], [{"action": 1}], [{"action": 1, "opener": "label:"}],
                [{"action": 1, "opener": "text"}]):
        with pytest.raises(ValueError):
            ui_actions.folded_shape(bad, marks)
    with pytest.raises(ValueError, match=r"\[\]"):
        ui_actions.folded_shape([{"action": 2, "opener": "label:Menu"}], {"2": "keep"})


def test_folded_actions_share_one_explicit_panel_opener(monkeypatch):
    from main import ui_browser

    def check(browser):
        page = browser.new_page(viewport={"width": 375, "height": 812})
        try:
            page.set_content("""<button type="button" aria-controls="tools" aria-expanded="false"
                onclick="this.ariaExpanded='true';document.querySelector('aside').hidden=false">Tools</button>
                <aside id="tools" hidden><details><summary id="more">More</summary>
                <button id="edit">Edit</button><button id="copy">Copy</button></details></aside>
                <dialog><button id="help">Help</button></dialog>
                <script>document.querySelector('dialog').showModal()</script>""")
            ui_actions.open_control(page, "id:help")
            assert page.locator("dialog:modal").count() == 1
            reach = ui_actions.reacher(["id:more", "id:more"], ui_improve.KEPT, lambda p: None)
            shown = reach(page, lambda: pytest.fail("same menu was opened twice"))["id:more"]
            assert {"id:edit", "id:copy"} <= set(shown)
            page.locator("aside").evaluate("el => el.hidden = true")
            page.locator("[aria-controls]").evaluate("""el => {
              el.ariaExpanded='false'; el.type='submit'
            }""")
            monkeypatch.setattr(ui_actions, "CLICK_MS", 200)
            assert reach(page, lambda: None)["id:more"] is None
            assert page.locator("aside").is_hidden()
        finally:
            page.close()
    ui_browser.run(check)


def test_a_folded_action_is_reached_through_its_opener_and_the_rest_by_their_marks(tmp_path):
    """The page as a candidate left it: sign out folded behind the menu, save hidden with no opener, the search
    field in place. The app and the browser are real."""

    from playwright.sync_api import sync_playwright

    (tmp_path / "index.html").write_text(MENU, encoding="utf-8")
    (tmp_path / "serve.py").write_text(SERVE, encoding="utf-8")
    route = {"name": "Home", "path": "/"}
    reach = ui_actions.reacher(["label:Menu", "label:Nothing"], ui_improve.KEPT, ui_improve.settled)
    with ui_improve.tempfile.TemporaryDirectory() as data, sync_playwright() as p, \
            ui_improve.oneshot_look.served(tmp_path, f'& "{sys.executable}" serve.py', ui_improve.Path(data)) as url:
        browser = p.chromium.launch()
        try:
            after, _, _ = ui_improve.shoot(browser, url, route, 375, tmp_path / "a.png", reach)
        finally:
            browser.close()
    assert ["label:Menu", "text:="] in [keys for keys, _ in after["elements"]]
    assert [["id:hidden-save", "text:Save"], False] in after["elements"]   # in the page, not shown
    assert len(after["elements"]) == len(after["element_boxes"]) == 4
    assert after["element_boxes"][2] is None
    assert after["element_boxes"][3][2] > 0
    assert "href:/out" in after["reached"]["label:Menu"] and after["reached"]["label:Nothing"] is None
    marks = {"1": "hide", "2": "keep", "3": "keep"}
    folded = [{"action": 1, "opener": "label:Menu"}]
    before = {"elements": [[["href:/out", "text:Sign out"], True], [["id:hidden-save", "text:Save"], False],
                           [["name:query"], True], [["name:gone"], True]]}
    assert ui_actions.missed([SIGN_OUT, SAVE, SEARCH], marks, folded, before, after, set()) == []
    # Folded behind a control that is not there, or not said at all: out of reach.
    assert ui_actions.missed([SIGN_OUT], marks, [{"action": 1, "opener": "label:Nothing"}], before, after, set()) == [
        "접은 일 「Sign out」 이(가) `label:Nothing` 를 눌러도 나오지 않는다"]
    assert "닿을 수 없다" in ui_actions.missed([SIGN_OUT], marks, [], before, after, set())[0]
    # Shown before, hidden by CSS now with no opener named: out of reach; hidden before as well: as it was.
    hidden = {**SAVE, "do": "Save draft"}
    assert "닿을 수 없다" in ui_actions.missed([hidden], {"2": "hide"}, [], {"elements": [
        [["id:hidden-save"], True]]}, after, set())[0]
    assert ui_actions.missed([hidden], {"2": "hide"}, [], before, after, set()) == []
    # A `keep` action gone, a `drop` one gone freely, and a key that stays whatever the marks.
    gone = {**SEARCH, "keys": ["name:gone"]}
    assert ui_actions.missed([gone], {"3": "keep"}, [], before, after, set()) == ["남길 일 「Search orders」 이(가) 페이지에 없다"]
    assert ui_actions.missed([gone], {"3": "drop"}, [], before, after, {"href:/terms", "testid:go"}) == [
        "`testid:go` 이(가) 사라졌다 (표시와 상관없이 남는다)"]


def test_duplicates_keep_contextual_links_and_repeated_row_actions():
    nav = [["href:/prefs", "text:Preferences"], True]
    edit = [["href:/prefs", "text:Change"], True]
    row = [["text:Remove"], True]
    before = {"elements": [nav, edit, row, row]}
    after = {"elements": [nav, edit, [nav[0], False], row, row, row]}
    assert not ui_actions.duplicates(before, after)
    after["elements"].append(nav)
    assert ui_actions.duplicates(before, after) == ["중복 조작 preferences (href:/prefs) · 2개"]
    assert not ui_actions.duplicates(after, after)
    shortcut = [["href:/prefs", "text:Manage preferences"], True]
    assert ui_actions.duplicates(before, {"elements": [nav, edit, shortcut]}) == [
        "중복 링크 href:/prefs · 3개 (기존 2개)"]
    assert not ui_actions.duplicates(before, {"elements": [shortcut, edit]})
    toggles = [[[f"id:{key}", "controls:filters", "label:Filter"], True] for key in ("top", "bottom")]
    assert ui_actions.duplicates({}, {"elements": toggles}) == ["중복 조작 filter (controls:filters) · 2개"]
    actions = [dict(id=1, do="Preferences", keys=["href:/prefs"]), dict(id=2, do="Change", keys=edit[0])]
    after = {"elements": [nav, [edit[0], False]]}
    missing, = ui_actions.missed(actions, {"1": "keep", "2": "keep"}, [], before, after, set())
    assert "Change" in missing and "보이지 않는다" in missing


def test_selected_action_follows_a_unique_move_without_weakening_other_candidates():
    from main import ui_candidates, ui_adoption_verify

    keys = ["feature:sort", "name:order"]
    action = dict(id=5, do="Order results", keys=keys)
    screens = [dict(name="Tools", composition=dict(actions=[action])), dict(name="Results", composition=dict(actions=[]))]
    target = dict(screen="Tools", picked_feature="sort", note="Move to results")
    control = '<select data-feature="sort" name="order"></select>'
    before = {"Tools": control, "Results": ""}
    after = {"Tools": "", "Results": control}
    marks = {"5": "keep"}
    def moves(source, result):
        return ui_actions.moved_actions([target], screens, marks, source, result)
    assert not moves(before, before) and not moves(before, dict.fromkeys(before, control))
    assert not moves(dict.fromkeys(before, control), after)
    assert not ui_actions.moved_actions([], screens, marks, before, after)
    assert moves(before, after) == {"5": "Results"}
    run = dict(screens=screens, candidates=dict(screens=list(before)))
    old, new = ui_candidates.screens_of(run, dict(action_destinations=moves(before, after)))
    assert not ui_actions.of(old) and ui_actions.of(ui_candidates.screens_of(run)[0]) == [action]
    required = ui_actions.of(new)
    assert required == [dict(action, moved_from="Tools")]
    baseline = dict(elements=[])
    for observed, shown, fails in [(keys, True, False), (keys, False, True), (keys[:1], True, True)]:
        record = dict(elements=[[observed, shown]])
        assert bool(ui_actions.missed(required, marks, [], baseline, record, set())) == fails
        assert bool(ui_adoption_verify.actions(dict(actions=required), marks, baseline, record, set(), set())) == fails


@pytest.mark.parametrize("width", [375, 1920])
def test_responsive_actions_are_checked_only_where_the_before_page_had_them(width):
    mobile = {"id": 1, "do": "Collapse", "keys": ["label:Collapse"]}
    desktop = {"id": 2, "do": "Export", "keys": ["label:Export"]}
    actions, marks = [mobile, desktop], {"1": "hide", "2": "keep"}
    before = {"elements": [[mobile["keys"] if width == 375 else desktop["keys"], True],
                           [["testid:save", "name:save"], False], [["href:/terms"], True]]}
    stays = {"name:save"}
    assert ui_actions.missed(actions, marks, [], before, before, ui_actions.always(before, stays)) == []
    absent = {"elements": []}
    assert ui_actions.missed([desktop if width == 375 else mobile], marks, [], before, absent, set()) == []
    assert len(ui_actions.missed(actions, marks, [], before, absent, set())) == 1
    if width == 375:
        hidden = {"elements": [[mobile["keys"], False]]}
        assert "닿을 수 없다" in ui_actions.missed(actions, marks, [], before, hidden, set())[0]
        folded = [{"action": 1, "opener": "label:Menu"}]
        assert "눌러도 나오지 않는다" in ui_actions.missed(actions, marks, folded, before, hidden, set())[0]
        assert ui_actions.missed(actions, marks, folded, before, {
            **hidden, "reached": {"label:Menu": mobile["keys"]}}, set()) == []


def test_test_ids_terms_links_and_what_the_projects_tests_name_stay_whatever_the_marks(tmp_path):
    repo = tmp_path / "repo"
    (repo / "e2e").mkdir(parents=True)
    (repo / "src").mkdir()
    (repo / "e2e" / "home.spec.ts").write_text("await page.fill('[name=query]', 'x')\n"
                                               "await page.fill('[name=\"email\"]', 'a@b.c')\n", encoding="utf-8")
    (repo / "src" / "app.ts").write_text("const ok = 'hidden-save'\n", encoding="utf-8")   # source, not a test
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    record = {"elements": [[["testid:go", "text:Search"], True], [["href:/terms", "text:Terms of use"], True],
                           [["href:/help", "text:Help"], True], [["name:query"], True], [["id:hidden-save"], False],
                           [["name:email", "id:email"], True]]}   # one value, two keys: both stay
    stays = ui_actions.queried(repo, {"375": record})
    assert stays == {"name:query", "name:email", "id:email"}
    assert ui_actions.always(record, stays) == {"testid:go", "href:/terms", *stays}


def test_only_a_run_diagnosed_with_actions_is_marked_and_a_change_to_one_screen_keeps_the_others_folds():
    home = {"name": "Home", "composition": {"actions": [SIGN_OUT]}}
    keys = {"375": {"elements": []}, "1920": {"elements": []}}
    assert ui_actions.marked([home], {"Home": keys})
    # Diagnosed before the actions, or shot before the controls' keys: the old check of every element.
    assert not ui_actions.marked([{"name": "Home", "composition": {"wrong": True}}], {"Home": keys})
    assert not ui_actions.marked([home], {"Home": {**keys, "375": {"links": []}}})
    other = {"action": 7, "opener": "label:More"}
    assert ui_actions.refolded([{"action": 1, "opener": "label:Menu"}, other],
                               [{"action": 1, "opener": "label:Account"}], home) == [
        other, {"action": 1, "opener": "label:Account"}]
