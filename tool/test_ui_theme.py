import json
import threading
from types import SimpleNamespace

from main import ui_browser, ui_candidates, ui_capture, ui_improve, ui_mockups


def test_rendered_background_composites_css_colors_and_full_viewport_wrappers():
    def check(browser):
        page = browser.new_page()
        try:
            for css, expected in [("", "light"), ("html{background:#14161a}", "dark"),
                                  ("html{background:black}body{background:#f5f4f1}", "light"),
                                  ("body{background:#14161a}", "dark"),
                                  ("body{background:oklch(0.145 0 0)}", "dark"),
                                  ("body{background:color(display-p3 0.05 0.05 0.08)}", "dark"),
                                  ("body{background:rgba(0,0,0,0.05)}", "light"),
                                  ("html{background:#14161a}body{background:rgba(255,255,255,0.05)}", "dark"),
                                  ("html{color-scheme:dark}", "dark"),
                                  ("#root{height:100vh;background:#14161a}", "dark"),
                                  ("#root{height:120px;background:black}", "light")]:
                page.set_content(f"<style>{css}</style><div id='root'></div>")
                record = page.evaluate(ui_capture.KEPT)
                assert record["theme"] == expected, css
                assert "theme" not in ui_capture.counts(record)
            page.set_content("<style>html{color-scheme:light dark}</style>")
            for scheme in ("light", "dark"):
                page.emulate_media(color_scheme=scheme)
                assert page.evaluate(ui_capture.KEPT)["theme"] == scheme
        finally:
            page.close()
    ui_browser.run(check)


def test_theme_contract_in_concept_and_builder_only_when_preserving_a_known_theme():
    item = dict(id=1, preset="concept", concept=dict(name="list", line="l", pc="p", phone="f", references=[]))
    for depth in ("polish", "recompose", "fresh"):
        run = {"candidates": {"depth": depth, "identity": "plain"}}
        for theme in ("light", "dark", None):
            screens = [dict(name="Home", path="/", theme=theme, findings=[], shots={})]
            contract = ui_candidates.theme_contract(screens, depth)
            expected = depth != "fresh" and theme is not None
            assert bool(contract) == expected
            if expected:
                assert f"({theme})" in contract and "html.light / html.dark" in contract
            for prompt in (ui_candidates.concept_text(screens, depth), ui_candidates.build_text(run, screens, item, {})):
                assert ("html.light / html.dark" in prompt) == expected


def test_mockups_and_reference_follow_captured_theme_except_fresh(tmp_path, monkeypatch):
    monkeypatch.setattr(ui_improve, "RUNS", tmp_path)
    w = SimpleNamespace(repo=tmp_path, rid="run", halt=threading.Event(), note=lambda **kw: None)
    screen = {"name": "Home", "size": [320, 200]}
    run = {"base": "abc", "profile": {"routes": [screen], "command": ""}, "candidates": {"screens": ["Home"]}}
    monkeypatch.setattr(ui_improve.ui_scan, "build_stamp", lambda *args: "")
    record = {}
    def take(route, path, progress):
        return {}, [], {str(ui_improve.KEPT_AT): record}
    screens, kept = ui_improve._diagnosis(w, run, tmp_path, take)
    assert screens[0]["theme"] is None and ui_mockups._scheme(run, screen, kept) is None
    record["theme"] = "dark"
    run["screens"], kept = ui_improve._diagnosis(w, run, tmp_path, take)
    assert run["screens"][0]["theme"] == "dark"
    path = tmp_path / "home.html"
    path.write_text("<style>body{background:#14161a}@media(prefers-color-scheme:light)"
                    "{body{background:#f5f4f1}}</style>", encoding="utf-8")
    observed = []
    def fingerprint(page, html):
        observed.append(page.evaluate(ui_capture.KEPT)["theme"])
        return {}
    monkeypatch.setattr(ui_mockups.ui_consistency, "fingerprint", fingerprint)
    for depth, expected in [("polish", "dark"), ("fresh", "light"), ("recompose", "dark")]:
        run["candidates"]["depth"] = depth
        if depth == "recompose":
            run["screens"][0].pop("theme")
            folder = ui_improve.folder_of(w.repo.name, w.rid)
            (folder / "kept.json").write_text(json.dumps(kept), encoding="utf-8")
        ui_mockups.measure_reference(w, run, run["screens"][0], path, [1920])
        ui_mockups.shoot_mockups(w, run, {"id": 1, "mockups": {"Home": str(path)}}, tmp_path)
        assert observed == [expected, expected]
        observed.clear()
