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
    second["rounds"] = [{"n": 0, "label": second["aim"]}]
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
        finally:
            page.close()
    ui_browser.run(check)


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
