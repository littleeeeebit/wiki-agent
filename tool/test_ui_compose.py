"""Exercise the mockup worker with real captures and controlled builder responses."""

import json
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi import HTTPException

from main import refactor, ui_adopt, ui_compose as compose, ui_consistency, ui_improve, ui_mockups
from test_ui_candidates import _multi_screen_run, mockup_reply

A = ('<!doctype html><style id="ui-design-tokens">:root{--ui-bg:white}</style>'
     '<style id="ui-shell-styles">body{background:var(--ui-bg)}</style>'
     '<body><nav data-ui-shell="nav"><button>Home</button></nav></body>')
B = '<html><body style="background:black">' + ' ' * 21000 + 'END-LAYOUT</body></html>'


def setup_run(tmp_path, monkeypatch, names=("Home", "Other")):
    repo, run, worker, screens, items = _multi_screen_run(tmp_path, monkeypatch, names, "compose-01", 2)
    monkeypatch.setattr(compose, "current_repo", lambda: repo)
    # These tests count composition turns. The independent rendered review has its own worker tests.
    monkeypatch.setattr(ui_mockups.ui_visual, "review", lambda *args: None)
    for i, html in zip(items, (A, B)):
        i["mockups"] = ui_mockups.write_mockups(run, dict.fromkeys(names, html), tmp_path / str(i["id"]))
        i["views"] = {n: {"shots": {str(width): f"{i['id']}-{n}-{width}.png" for width in ui_improve.SEEN}} for n in names}
    ui_improve.update(repo.name, run["id"], candidates=run["candidates"])
    return worker, run


def drive(worker, *responses):
    with patch.object(refactor, "turn", side_effect=responses) as turns:
        refactor.drive(worker)
    saved = ui_improve.load(worker.repo.name, worker.rid)
    return saved, saved["candidates"]["items"][-1], turns


def test_compose_and_adopt(tmp_path, monkeypatch):
    w, run = setup_run(tmp_path, monkeypatch)
    compose.compose(w.rid, compose.ComposeRequest(system=1, screens={"Home": 1, "Other": 2}))
    saved, item, turns = drive(w, mockup_reply(["Other"], A))
    assert saved["state"] == "done", saved.get("stopped")
    assert turns.call_count == 1 and len(turns.call_args.args[5]) == 4
    task = turns.call_args.args[2]
    assert B in task and "ui-design-tokens" in task and "ui-shell-styles" in task and "data-ui-shell" in task
    assert saved["candidates"]["items"][:2] == run["candidates"]["items"]
    assert saved["candidates"]["focus"] == 3 and "auto_focus" not in item
    assert Path(item["mockups"]["Home"]).read_bytes() == A.encode()
    assert item["state"] == "done" and item["consistency"]["ok"]
    assert item["views"]["Home"]["fingerprint"]["1920"]["tokens"]["--ui-bg"] == "white"
    paths = ui_adopt.adopted_mockups(w.repo, saved, item)
    assert Path(paths[-1]).name == "design-system.json"
    assert "ui-design-tokens" in json.loads(Path(paths[-1]).read_text(encoding="utf-8"))["tokens"]
    fields = ui_adopt.landing_mockup(w.repo, saved, item, paths)("gate")
    assert "data-ui-shell" in str(fields["decisions"])


@pytest.mark.parametrize("phone", [False, True])
def test_compose_keeps_a_moved_action_only_with_matching_layout_sources(tmp_path, monkeypatch, phone):
    w, run = setup_run(tmp_path, monkeypatch)
    run["screens"][0]["composition"] = dict(actions=[dict(id=9, keys=["feature:sort"])])
    run["candidates"]["items"][0]["action_destinations"] = {"9": "Other"}
    ui_improve.update(w.repo.name, w.rid, screens=run["screens"], candidates=run["candidates"])
    result = compose.compose(w.rid, compose.ComposeRequest(system=2, screens={"Home": 1, "Other": 1},
                                                         phones={"Other": 2} if phone else {}))
    target = result["candidates"]["items"][-1]
    assert target.get("action_destinations", {}) == ({} if phone else {"9": "Other"})


def test_one_screen_two_layouts(tmp_path, monkeypatch):
    w, run = setup_run(tmp_path, monkeypatch, ["Home"])
    for phones in ({"Other": 2}, {"Home": 3}, {"Home": 1}):
        with pytest.raises(HTTPException):
            compose.compose(w.rid, compose.ComposeRequest(system=1, screens={"Home": 1}, phones=phones))
    compose.compose(w.rid, compose.ComposeRequest(system=1, screens={"Home": 1}, phones={"Home": 2}))
    responsive = A.replace("</body>", "<style>@media(max-width:600px){button{width:250px}}</style></body>")
    saved, item, turns = drive(w, mockup_reply(["Home"], responsive))
    assert saved["state"] == "done" and item["composition"]["phones"] == {"Home": 2}
    task = turns.call_args.args[2]
    assert A in task and B in task and "PC layout of candidate 1" in task and "phone layout of candidate 2" in task
    assert Path("2-Home-375.png") in turns.call_args.args[5]
    assert set(item["views"]["Home"]["shots"]) == {"1920", "375"}
    run["screens"][0]["size"] = [400, 300]
    ui_improve.update(w.repo.name, w.rid, screens=run["screens"])
    with pytest.raises(HTTPException, match="휴대폰"):
        compose.compose(w.rid, compose.ComposeRequest(system=1, screens={"Home": 1}, phones={"Home": 2}))


@pytest.mark.parametrize("layout,note", [(1, "  header  "), (2, "")])
def test_single(tmp_path, monkeypatch, layout, note):
    w, run = setup_run(tmp_path, monkeypatch, ["Home"])
    first, second = run["candidates"]["items"]
    first["shots"] = first.pop("views")["Home"]["shots"]
    second["views"]["Home"]["mockup"] = second.pop("mockups")["Home"]
    ui_improve.update(w.repo.name, w.rid, candidates=run["candidates"])
    with pytest.raises(HTTPException) as error:
        compose.compose(w.rid, compose.ComposeRequest(system=1, screens={"Home": 1}, notes={"Home": " "}))
    assert error.value.status_code == 400
    compose.compose(w.rid, compose.ComposeRequest(system=1, screens={"Home": layout}, notes={"Home": note}))
    saved, item, turns = drive(w, mockup_reply(["Home"], A))
    assert saved["state"] == "done" and turns.call_count == 1
    assert item["composition"]["notes"] == ({"Home": "header"} if note else {})
    images = turns.call_args.args[5]
    assert len(images) == len(set(images)) == (2 if layout == 1 else 4)


@pytest.mark.parametrize("failure", [0, 1, None])
def test_repair_once_or_stop(tmp_path, monkeypatch, failure):
    w, _ = setup_run(tmp_path, monkeypatch)
    compose.compose(w.rid, compose.ComposeRequest(system=1, screens={"Home": 1, "Other": 2}))
    responses = [mockup_reply(["Other"], B)] * 2
    if failure is not None:
        responses[failure] = RuntimeError("offline")
    saved, item, turns = drive(w, *responses)
    if failure is not None:
        assert saved["state"] == "stopped" and saved["stopped"]["reason"] == "compose"
        assert "mockups" not in item and not saved["candidates"]["focus"]
    else:
        assert saved["state"] == "done" and turns.call_count == 2
        assert "compose:consistency-repair" in turns.call_args.args[2]
        assert item["consistency"]["repaired"] and item["consistency"]["issues"]
        assert item["rounds"][0]["consistency"] == item["consistency"]


def test_sync_and_legacy(tmp_path, monkeypatch):
    w, run = setup_run(tmp_path, monkeypatch)
    first, second = run["candidates"]["items"]
    first.pop("mockups")
    first["commit"] = "abc"
    second["aim"] = "Original aim"
    previous = {"anchor": "Home", "ok": True, "issues": []}
    second["rounds"] = [{"n": 0, "label": second["aim"], "consistency": previous}]
    for name, path in second.pop("mockups").items():
        second["views"][name]["mockup"] = path
    ui_improve.update(w.repo.name, w.rid, candidates=run["candidates"])
    body = compose.SyncSystemRequest(anchor_screen="Other")
    with pytest.raises(HTTPException) as error:
        compose.sync_system(w.rid, 1, body)
    assert error.value.status_code == 409
    with pytest.raises(HTTPException) as error:
        compose.compose(w.rid, compose.ComposeRequest(system=1, screens={"Home": 1, "Other": 2}))
    assert error.value.status_code == 409
    compose.sync_system(w.rid, 2, body)
    saved, item, turns = drive(w, mockup_reply(["Home"], B))
    assert saved["state"] == "done" and turns.call_count == 1
    assert item["rounds"][-1]["n"] == 1 and ui_mockups.read_mockups(item)["Other"] == B
    assert item["rounds"][-1]["label"] == item["label"] == "Other 스타일·셸 동기화"
    assert item["rounds"][0]["label"] == second["aim"]
    assert item["consistency"]["anchor"] == "Other"
    monkeypatch.setattr(ui_adopt, "current_repo", lambda: w.repo)
    restored = ui_adopt.restore(w.rid, 2, ui_adopt.Back(round=0))
    assert restored["candidates"]["items"][1]["consistency"] == previous


def test_sync_repairs_navigation_within_original_mode(tmp_path, monkeypatch):
    w, run = setup_run(tmp_path, monkeypatch, ("Home", "Tools", "Logs"))
    root = ui_improve.folder_of(w.repo.name, w.rid)
    for screen in run["screens"]:
        for width in ui_improve.SEEN:
            shot = root / f"{screen['name']}-{width}.png"
            screen["shots"][str(width)] = str(shot)
            menu = "Home" if screen["name"] == "Home" else "Tools\nLogs"
            shot.with_suffix(".boxes.json").write_text(json.dumps(
                [[0, 0, 200, 40, "header > nav", "nav", menu]]), encoding="utf-8")
    ui_improve.update(w.repo.name, w.rid, screens=run["screens"])
    compose.sync_system(w.rid, 1, compose.SyncSystemRequest(anchor_screen="Home"))
    dev = A.replace("Home", "Tools</button><button>Logs")
    extra = dev.replace("</nav>", '<button class="more">Extra</button></nav>'
                                '<style>@media(max-width:600px){.more{display:none}}</style>')
    def reply(child, run, task, *args, **kwargs):
        name = "Tools" if "Return ui-mockup:Tools " in task else "Logs"
        assert "separate navigation" in task and "align typography" in task
        if "consistency-repair" in task:
            assert name == "Tools" and '"width": 1920' in task and '"width": 375' not in task
            assert "extra" in task and "→ ['tools', 'logs']" in task
            return mockup_reply([name], dev)
        return mockup_reply([name], extra if name == "Tools" else dev)
    with patch.object(refactor, "turn", side_effect=reply) as turns:
        refactor.drive(w)
    saved = ui_improve.load(w.repo.name, w.rid)
    assert saved["state"] == "done", saved.get("stopped")
    report = saved["candidates"]["items"][0]["consistency"]
    assert turns.call_count == 3 and report["repaired"] and report["ok"]


def test_mode_needs_repeated_disjoint_original_menus(tmp_path):
    screens = []
    for name, text in (("Home", "Home\nOrders"), ("One", "Tools"), ("Two", "Tools"),
                       ("Three", "Orders\nSettings"), ("Four", "Orders\nSettings")):
        shot = tmp_path / (name + ".png")
        shot.with_suffix(".boxes.json").write_text(json.dumps(
            [[0, 0, 200, 40, "header > nav", "nav", text]]), encoding="utf-8")
        screens.append({"name": name, "shots": {"1920": str(shot)}})
    assert ui_consistency.navigation_modes(screens, "Home", tmp_path) == {
        "One": {1920: {"tools"}}, "Two": {1920: {"tools"}}}
    (tmp_path / "One.boxes.json").write_text("[", encoding="utf-8")
    assert not ui_consistency.navigation_modes(screens, "Home", tmp_path)


def test_resume_revalidates_only_matching_turns(tmp_path, monkeypatch):
    from main import work

    w, run = setup_run(tmp_path, monkeypatch)
    monkeypatch.setattr(work, "LOGS", tmp_path / "work")
    screen = run["screens"][0]
    item = run["candidates"]["items"][0]
    def generate(task):
        return ui_mockups.generated(w, run, item, [screen], task, tmp_path, phase="compose")
    valid = mockup_reply(["Home"], A)
    work.remember(tmp_path, "user", "source\n\nYour previous output was invalid: missing target")
    work.remember(tmp_path, "assistant", valid)
    with patch.object(refactor, "turn", return_value=valid) as turn:
        assert generate("source")["html"]["Home"] == A
        turn.assert_not_called()
        generate("different")
        work.remember(tmp_path, "user", "source")
        work.remember(tmp_path, "assistant", "invalid")
        generate("source")
        work.remember(tmp_path, "user", "source")
        work.remember(tmp_path, "assistant", valid, error="interrupted")
        generate("source")
        assert turn.call_count == 3


@pytest.mark.parametrize("fail", [False, True])
def test_single_reference_repair_and_resume(tmp_path, monkeypatch, fail):
    w, _ = setup_run(tmp_path, monkeypatch, ["Home"])
    compose.compose(w.rid, compose.ComposeRequest(system=1, screens={"Home": 2}))
    drift = mockup_reply(["Home"], B)
    with patch.object(ui_mockups, "measure_reference", wraps=ui_mockups.measure_reference) as measured:
        saved, item, turns = drive(w, drift, RuntimeError("offline") if fail else drift)
    assert measured.call_count == 1 and turns.call_count == 2
    assert "compose:consistency-repair" in turns.call_args.args[2]
    if fail:
        assert saved["state"] == "stopped" and saved["stopped"]["reason"] == "compose"
        assert not item.get("rounds")
        saved, item, turns = drive(w, mockup_reply(["Home"], A))
        assert saved["state"] == "done" and item["consistency"]["ok"] and len(item["rounds"]) == 1
    else:
        assert saved["state"] == "done" and item["consistency"]["repaired"]
        assert item["consistency"]["critical_count"] and not item["consistency"]["ok"]
        assert {i["screen"] for i in item["consistency"]["issues"]} == {"Home"}


def test_all_layouts_drift_from_original_system(tmp_path, monkeypatch):
    w, _ = setup_run(tmp_path, monkeypatch)
    compose.compose(w.rid, compose.ComposeRequest(system=1, screens={"Home": 2, "Other": 2}))
    def reply(child, run, task, *args, **kwargs):
        name = "Home" if "content of Home." in task else "Other"
        return mockup_reply([name], A if "consistency-repair" in task else B)
    with patch.object(refactor, "turn", side_effect=reply) as turns:
        refactor.drive(w)
    saved = ui_improve.load(w.repo.name, w.rid)
    item = saved["candidates"]["items"][-1]
    assert saved["state"] == "done" and turns.call_count == 4
    assert item["consistency"]["repaired"] and item["consistency"]["ok"]
    assert ui_mockups.read_mockups(item) == {"Home": A, "Other": A}


def test_cancellation_wins_over_turn_error(tmp_path, monkeypatch):
    w, _ = setup_run(tmp_path, monkeypatch)
    run = compose.compose(w.rid, compose.ComposeRequest(system=1, screens={"Home": 1, "Other": 2}))
    def interrupted(*args, **kwargs):
        w.halt.set()
        raise RuntimeError("disconnected")
    with patch.object(refactor, "turn", side_effect=interrupted), pytest.raises(refactor.Stop) as error:
        compose.build_compose(w, run, run["candidates"]["items"][-1])
    assert error.value.reason == "cancelled"


def test_fixed_window_cannot_supply_shared_shell(tmp_path, monkeypatch):
    w, run = setup_run(tmp_path, monkeypatch, ["Dialog", "Home"])
    run["screens"][0]["size"] = [400, 300]
    item = run["candidates"]["items"][0]
    item["consistency"] = {"anchor": "Dialog"}
    Path(item["mockups"]["Dialog"]).write_text(B, encoding="utf-8")
    for view in item["views"].values():
        for width in view["shots"]:
            view["shots"][width] = str(tmp_path / "shot.png")
    (tmp_path / "shot.png").write_bytes(b"image")
    ui_improve.update(w.repo.name, w.rid, screens=run["screens"], candidates=run["candidates"])
    with pytest.raises(HTTPException) as error:
        compose.sync_system(w.rid, 1, compose.SyncSystemRequest(anchor_screen="Dialog"))
    assert error.value.status_code == 400
    contract = Path(ui_adopt.adopted_mockups(w.repo, run, item)[-1])
    system = json.loads(contract.read_text(encoding="utf-8"))
    assert system["anchor"] == "Home" and "nav" in system["shell"]


def test_phone_missing_top_navigation():
    views = {name: {"fingerprint": {"375": {"shell": dict(nav_layout=layout, has_bottom_nav=False)}}}
             for name, layout in (("Home", "top-bar"), ("Other", "none"))}
    issue, = ui_consistency.audit([{"name": n} for n in views], views)["issues"]
    assert issue["kind"] == "shell" and issue["severity"] == "critical" and issue["width"] == 375


def test_related_states_compare_layout_type_and_navigation_order_only_within_app():
    screens = [dict(name="A"), dict(name="B", state_of="A"), dict(name="Reader", surface="standalone")]
    def view(x, size, menu):
        return {"fingerprint": {"375": dict(parts={"search": dict(rect=[x, 10, 200, 40], font_size=size)},
                                            shell=dict(nav_items=menu))}}
    views = {"A": view(20, "16px", ["one", "two"]), "B": view(120, "12px", ["two", "one"]),
             "Reader": view(90, "13px", [])}
    findings = ui_consistency.audit(screens, views)["issues"]
    assert {f["screen"] for f in findings} == {"B"}
    assert {f["kind"] for f in findings} == {"state_layout", "state_type", "nav_items"}


def test_content_sized_parts_can_grow_but_not_drift_or_change_type():
    screens = [dict(name="List"), dict(name="More", state_of="List")]
    def view(content, x=16, height=70, weight=400):
        part = dict(rect=[x, 100, 343, height], weight=weight, content=content)
        return {"fingerprint": {"375": {"parts": {"items": part}}}}
    def issues(other):
        return [i["kind"] for i in ui_consistency.audit(screens, {"List": view([1, 9]), "More": other})["issues"]]
    assert not issues(view([5, 86], height=600))
    assert issues(view([1, 9], height=600)) == ["state_layout"]
    assert issues(view([5, 86], x=60, height=600, weight=600)) == ["state_layout", "state_type"]


def test_chromium_marks_content_sized_regions_only():
    from main import ui_browser

    def check(browser):
        page = browser.new_page()
        try:
            html = ('<section data-ui-part="feed"><p>Report</p></section>'
                    '<section data-ui-part="fixed" style="height:70px"><p>Report</p></section>'
                    '<button data-ui-part="next"><span>Next</span></button>')
            page.set_content(html)
            parts = ui_consistency.fingerprint(page, html)["parts"]
            assert parts["feed"]["content"] == [1, 6]
            assert "content" not in parts["fixed"] and "content" not in parts["next"]
        finally:
            page.close()
    ui_browser.run(check)


@pytest.mark.parametrize("surface", ["standalone", "passive"])
def test_independent_screens_share_tokens_without_copying_app_chrome(surface):
    screens = [dict(name="Reader", surface=surface), dict(name="Home")]
    def view(bg, layout):
        return {"fingerprint": {"1920": dict(body=dict(bg=bg), shell=dict(nav_layout=layout),
                                              tokens={"--ui-accent": "#abc", "--ui-font-sans": "Inter"})}}
    views = {"Home": view("rgb(255,255,255)", "top-bar"), "Reader": view("rgba(0,0,0,0)", "none")}
    report = ui_consistency.audit(screens, views)
    assert report["ok"] and report["shell_screens"] == ["Home"]
    assert set(report["checked_screens"]) == {"Reader", "Home"}
    views["Reader"]["fingerprint"]["1920"]["tokens"] = {"--ui-accent": "#fff"}
    issue, = ui_consistency.audit(screens, views)["issues"]
    assert issue["kind"] == "tokens" and issue["screen"] == "Reader" and issue["severity"] == "critical"
    assert "--ui-accent" in issue["detail"] and "--ui-font-sans" in issue["detail"]


def test_core_tokens_ignore_case_but_detect_missing_keys():
    screens = [{"name": "Home"}, {"name": "Other"}]
    tokens = {"--ui-bg": "#fff", "--ui-accent": "#abc"}
    other = {**tokens, "--ui-bg": " #FFF "}
    views = {name: {"fingerprint": {"1920": dict(body={}, has_token_block=True, tokens=values)}}
             for name, values in (("Home", tokens), ("Other", other))}
    assert ui_consistency.audit(screens, views)["ok"]
    del other["--ui-accent"]
    for anchor in ("Home", "Other"):
        issue, = ui_consistency.audit(screens, views, anchor)["issues"]
        assert issue["severity"] == "critical" and issue["kind"] == "tokens" and "--ui-accent" in issue["detail"]


def test_phone_bottom_navigation_after_breadcrumb():
    from main import ui_browser

    def check(browser):
        page = browser.new_page(viewport={"width": 375, "height": 812})
        try:
            html = '<nav>Home</nav><div role="navigation" style="position:fixed;bottom:0"><button>Orders</button></div>'
            page.set_content(html)
            shell = ui_consistency.fingerprint(page, html)["shell"]
            assert shell["has_bottom_nav"] and shell["nav_items"] == ["orders"]
            page.set_viewport_size({"width": 1920, "height": 1080})
            html = ('<nav data-ui-shell="nav" style="width:180px;height:100vh"><button>Orders</button></nav>'
                    '<nav style="position:fixed;bottom:0"><button>Next</button></nav>')
            page.set_content(html)
            shell = ui_consistency.fingerprint(page, html)["shell"]
            assert shell["nav_layout"] == "left-sidebar" and shell["nav_items"] == ["orders"]
            html = ('<nav data-ui-shell="bottom-nav" style="position:fixed;top:0"><button>Orders</button></nav>'
                    '<style>@media(max-width:600px){nav{top:auto!important;bottom:0}}</style>')
            page.set_content(html)
            assert ui_consistency.fingerprint(page, html)["shell"]["nav_layout"] == "top-bar"
            page.set_viewport_size({"width": 375, "height": 812})
            assert ui_consistency.fingerprint(page, html)["shell"]["nav_layout"] == "bottom-bar"
        finally:
            page.close()
    ui_browser.run(check)


def test_cached_nav_uses_the_saved_position_without_changing_an_old_round(tmp_path):
    shot = tmp_path / "desktop.png"
    row = [0, 0, 500, 60, ".menu", "nav", "Orders", '<nav data-ui-shell="bottom-nav">']
    old = dict(nav_layout="bottom-bar", has_bottom_nav=True)
    view = dict(fingerprint={"1920": dict(shell=old)}, shots={"1920": str(shot)})
    for rows, layout in (([row], "top-bar"), ([row, row], "bottom-bar"), ([], "bottom-bar")):
        shot.with_suffix(".boxes.json").write_text(json.dumps(rows), encoding="utf-8")
        assert ui_consistency.fingerprints({}, view)["1920"]["shell"]["nav_layout"] == layout
    assert view["fingerprint"]["1920"]["shell"]["nav_layout"] == "bottom-bar"


def test_audit_fixed_and_responsive():
    screens = [dict(name="Home"), dict(name="Other"), dict(name="Dialog", size=[400, 300])]
    def view(color, layout, bottom):
        fp = dict(tokens={"--ui-bg": color}, body=dict(bg=color, font=color),
                  shell=dict(nav_layout=layout, has_bottom_nav=bottom))
        return {"fingerprint": {"1920": fp, "375": fp}}
    other = view("rgb(100,0,0)", "top-bar", False)
    result = ui_consistency.audit(screens, dict(Home=view("rgb(0,0,0)", "left-sidebar", True), Other=other, Dialog=other))
    assert result["skipped_fixed"] == ["Dialog"] and result["critical_count"] == 8
    assert {i["kind"] for i in result["issues"] if i["screen"] == "Dialog"} == {"background", "font", "tokens"}
    assert {i["width"] for i in result["issues"] if i["kind"] == "shell"} == {1920, 375}


def test_warning_only_and_nested_shell_contract():
    nav = '<div data-ui-shell="nav"><div>nested</div></div>'
    contract = ui_consistency.extract_system_contract(nav + '<main data-ui-shell="main">private layout</main>')
    assert contract["shell"]["nav"] == nav and "private layout" not in str(contract)
    a = dict(body={"font": "Arial"}, heading={"font": "Times"}, button_radius=2, shell={"nav_items": ["home"]})
    b = dict(a, heading={"font": "Arial"}, button_radius=9, shell={"nav_items": []})
    views = {n: {"fingerprint": {"1920": fp}} for n, fp in (("A", a), ("B", b))}
    report = ui_consistency.audit([{"name": n} for n in views], views)
    assert not report["critical_count"] and report["warning_count"] == 3
    assert {i["kind"] for i in report["issues"]} == {"radius", "heading_font", "nav_items"}
