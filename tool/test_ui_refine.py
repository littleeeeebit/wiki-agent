"""The `[화면 개선]` tab's compare and refine stages (`main/ui_refine.py`, plan step 10): the element boxes a shot
keeps, the element and the run of like siblings under a right-click, what a round dropped and folded, the targets
a request carries, and the candidate opened to refine."""

import json
import sys
from unittest.mock import patch

import pytest

from main import ui_improve, ui_refine
from test_ui_actions import SERVE

# Four like rows, one row of another class, and a lone button, under a policy that refuses inline scripts.
LIST = """<!doctype html><html><head>
<meta http-equiv="Content-Security-Policy" content="script-src 'self'"></head><body style="margin:0">
<ul id="orders" style="margin:0;padding:0">
<li class="row"><span>Order 1</span></li><li class="row"><span>Order 2</span></li>
<li class="row"><span>Order 3</span></li><li class="row"><span>Order 4</span></li>
<li class="total">Total</li></ul>
<button style="display:block;margin-top:40px;width:200px;height:40px">Save</button></body></html>"""


def test_picks_follow_unique_actions_across_widths_in_either_direction(tmp_path):
    shots = {}
    for width, selector, y in [(1920, "#rail", 5), (375, "#tray", 710)]:
        path = tmp_path / f"{width}.png"
        shots[str(width)] = str(path)
        row = [0, y, 82, 42, selector, "button", "Save", '<button data-feature="save">']
        other = [0, 240, 98, 42, "#other", "button", "Save", '<button data-feature="other">']
        path.with_suffix(".boxes.json").write_text(json.dumps([row, other]), encoding="utf-8")
    screens = [dict(name="Orders"), dict(name="Fixed", size=[840, 540])]
    views = {s["name"]: dict(shots=shots) for s in screens}
    target = dict(screen="Orders", selector="#rail", tag="button", text="Save", note="Align", width=1920)
    request = dict(targets=[target, dict(target, selector="#tray", width=375), dict(target, screen="Fixed")])
    left, right, fixed = ui_refine.paired_targets(request, screens, views)
    assert left["layouts"] == right["layouts"] == {
        1920: ("#rail", [0, 5, 82, 42]), 375: ("#tray", [0, 710, 82, 42])}
    assert "layouts" not in fixed and "layouts" not in target
    prompt = ui_refine.targeted(dict(targets=[left]))
    assert "picked at 1920px" in prompt and "375px `#tray`" in prompt
    path.with_suffix(".boxes.json").write_text(json.dumps([row, [*row[:4], "#another", *row[5:]]]), encoding="utf-8")
    assert next(ui_refine.paired_targets(request, screens, views))["layouts"][375] is None
    path.with_suffix(".boxes.json").write_text(json.dumps([[*other[:4], "#rail", *other[5:]]]), encoding="utf-8")
    assert next(ui_refine.paired_targets(request, screens, views))["layouts"][375] is None
    pick = dict(target, width=375)
    phone, = ui_refine.paired_targets(dict(targets=[pick]), screens, views)
    assert phone["layouts"][1920][0] == "#other" and phone["picked_feature"] == "other"
    path.with_suffix(".boxes.json").write_text(json.dumps([row, [*other[:4], "#rail", *other[5:]]]), encoding="utf-8")
    assert next(ui_refine.paired_targets(request, screens, views))["layouts"][375][0] == "#tray"


def test_a_shot_keeps_its_boxes_and_a_right_click_finds_the_element_and_its_run(tmp_path):
    """The app and the browser are real: the boxes come from the page, the selectors from the live picker."""

    from playwright.sync_api import sync_playwright

    (tmp_path / "index.html").write_text(LIST, encoding="utf-8")
    (tmp_path / "serve.py").write_text(SERVE, encoding="utf-8")
    with ui_improve.tempfile.TemporaryDirectory() as data, sync_playwright() as p, \
            ui_improve.oneshot_look.served(tmp_path, f'& "{sys.executable}" serve.py', ui_improve.Path(data)) as url:
        browser = p.chromium.launch()
        try:
            _, errors, _ = ui_improve.shoot(browser, url, {"name": "Home", "path": "/"}, 375, tmp_path / "375.png")
            assert errors == []   # the boxes are read past the page's policy, and nothing is said in its console
            ui_improve.shoot(browser, url, {"name": "Home", "path": "/"}, 768, tmp_path / "768.png")
            page = browser.new_page()
            page.goto(url + "/")
            page.evaluate("() => {\n" + ui_refine.PICK.read_text(encoding="utf-8") + "\n}")
            assert page.evaluate("window.__uiPath(document.body)") == "body"   # empty space has a selector too
        finally:
            browser.close()
    assert not (tmp_path / "768.boxes.json").exists()   # only the two widths a person sees keep them
    width, height = ui_refine.size_of(tmp_path / "375.png")
    boxes = json.loads((tmp_path / "375.boxes.json").read_text(encoding="utf-8"))
    row = next(b for b in boxes if b[6] == "Order 2" and b[5] == "span")
    found = ui_refine.under(tmp_path / "375.png", (row[0] + 2) / width, (row[1] + 2) / height)
    assert (found["tag"], found["text"]) == ("span", "Order 2")
    assert found["run"] == {"count": 4, "selector": "ul#orders > li.row"}   # the rows, not the total line
    request = {"pins": [{"screen": "Orders", "side": "after", "width": 375,
                         "x": (row[0] + 2) / width, "y": (row[1] + 2) / height}]}
    layout = ui_refine.pin_layout(request, {"Orders": {"shots": {"375": str(tmp_path / "375.png")}}})
    assert "Pin 1 on `Orders` at 375px" in layout and row[4] in layout and str(round(row[2], 2)) in layout
    button = next(b for b in boxes if b[5] == "button")
    alone = ui_refine.under(tmp_path / "375.png", (button[0] + 5) / width, (button[1] + 5) / height)
    assert alone["tag"] == "button" and alone["run"] is None
    assert ui_refine.under(tmp_path / "768.png", 0.5, 0.5) is None   # no boxes: the menu offers a pin


def test_fates_name_what_a_round_dropped_and_folded():
    actions = [{"id": 1, "do": "Sign out", "keys": ["href:/out"]}, {"id": 2, "do": "Search", "keys": ["name:q"]},
               {"id": 3, "do": "Export", "keys": ["text:Export"]}, {"id": 4, "do": "Save", "keys": ["id:save"]}]
    shown = {"elements": [[["name:q"], True], [["text:Export"], False], [["id:save"], True]], "text": ["a"]}
    phone = {"elements": [[["name:q"], True], [["text:Export"], False], [["id:save"], False]], "text": ["a"]}
    before = {"1920": {"text": ["a", "b", "c"]}}
    got = ui_refine.fates(actions, [{"action": 2, "opener": "label:Menu"}], before, {"1920": shown, "375": phone})
    # Sign out is on neither width; search is named folded; export is hidden at both; save is hidden on the phone.
    assert got == {"dropped": ["Sign out"], "folded": ["Search", "Export", "Save"], "lines": 2}
    # Sign out mounted only once the menu is clicked: folded, not dropped.
    reached = {**shown, "reached": {"label:Menu": ["href:/out", "text:Sign out"]}}
    assert ui_refine.fates(actions[:1], [{"action": 1, "opener": "label:Menu"}], before,
                           {"1920": reached, "375": {**phone, "reached": reached["reached"]}})["folded"] == ["Sign out"]
    screens = [{"name": "Home", "composition": {"actions": actions}}]
    after = {"Home": ({}, [], {"1920": shown, "375": phone})}
    assert ui_refine.fated(screens, {"marks": {}}, [], {"Home": before}, after)["Home"]["dropped"] == ["Sign out"]
    assert ui_refine.fated(screens, {}, [], {"Home": before}, after) == {}   # a run from before the marks


def test_a_request_carries_right_clicked_elements_and_a_run_asks_for_every_member():
    run = {"candidates": {"screens": ["Home", "Again"]}}
    whole = ui_refine.Target(tag="li", selector="ul#orders > li.row:nth-of-type(2)", text="Order 2", whole=4,
                             run_selector="ul#orders > li.row", note=" tighter ", screen="Again")
    targets = ui_refine.targets_of([whole, ui_refine.Target(tag="button", selector="body > button")], run)
    assert targets[0]["note"] == "tighter" and targets[1]["whole"] == 0
    text = ui_refine.targeted({"targets": targets})
    assert "on `Again`, `<li>` at `ul#orders > li.row:nth-of-type(2)`" in text
    assert "one of a run of 4 like siblings at `ul#orders > li.row` — change every member" in text
    assert "2. `<button>` at `body > button`: (no note; see the request)" in text
    assert ui_refine.targeted({"pins": []}) == ""   # a request from before the right-click
    for bad in (ui_refine.Target(tag="li", selector="li", screen="Elsewhere"),
                ui_refine.Target(tag="li", selector=" "),
                ui_refine.Target(tag="li", selector="li", whole=2, run_selector="li"),   # two are not a run
                ui_refine.Target(tag="li", selector="li", whole=4)):
        with pytest.raises(ui_refine.HTTPException):
            ui_refine.targets_of([bad], run)


def test_the_element_route_reads_only_the_runs_own_pictures_and_focus_opens_one_built_candidate(tmp_path):
    repo = tmp_path / "proj"
    repo.mkdir()
    run = {"id": "run-0001", "state": "done", "phase": "done", "candidates": {"items": [
        {"id": 1, "state": "done"}, {"id": 2, "state": "built"}]}}
    folder = tmp_path / "runs" / "proj" / "run-0001"
    (folder / "shots").mkdir(parents=True)
    picture = folder / "shots" / "375.png"
    picture.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\0\0\0\rIHDR" + (100).to_bytes(4, "big") + (200).to_bytes(4, "big"))
    picture.with_suffix(".boxes.json").write_text(json.dumps([
        [0, 0, 100, 200, "body", "body", "", "", 0, ""], [10, 10, 20, 20, "a#x", "a", "Go", "<a>", 0, ""]]))
    outside = tmp_path / "other.png"
    outside.write_bytes(picture.read_bytes())
    with patch.object(ui_refine, "current_repo", return_value=repo), patch.object(ui_improve, "RUNS", tmp_path / "runs"):
        ui_improve.improvement.atomic(ui_improve.file_of("proj", "run-0001"), {**run, "candidates": None})
        with pytest.raises(ui_refine.HTTPException):   # a diagnosis with no candidates yet has none to open
            ui_refine.focused("run-0001", ui_refine.Focus(id=None))
        ui_improve.improvement.atomic(ui_improve.file_of("proj", "run-0001"), run)
        assert ui_refine.element("run-0001", str(picture), 0.15, 0.075)["selector"] == "a#x"
        assert ui_refine.element("run-0001", str(picture), 0.9, 0.9)["tag"] == "body"
        for path in (str(outside), str(folder / "shots" / ".." / ".." / ".." / ".." / "other.png")):
            with pytest.raises(ui_refine.HTTPException) as refused:
                ui_refine.element("run-0001", path, 0.1, 0.1)
            assert refused.value.status_code == 404
        assert ui_refine.focused("run-0001", ui_refine.Focus(id=1))["candidates"]["focus"] == 1
        with pytest.raises(ui_refine.HTTPException):   # one still being built is not opened
            ui_refine.focused("run-0001", ui_refine.Focus(id=2))
        assert ui_refine.focused("run-0001", ui_refine.Focus(id=None))["candidates"]["focus"] is None
