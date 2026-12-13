import json
import threading
from types import SimpleNamespace

from main import ui_browser, ui_capture, ui_improve, ui_mockups


def test_rendered_background_uses_body_then_root_then_white():
    def check(browser):
        page = browser.new_page()
        try:
            for css, expected in [("", "light"), ("html{background:#14161a}", "dark"),
                                  ("html{background:black}body{background:#f5f4f1}", "light"),
                                  ("body{background:#14161a}", "dark")]:
                page.set_content(f"<style>{css}</style>")
                record = page.evaluate(ui_capture.KEPT)
                assert record["theme"] == expected
                assert "theme" not in ui_capture.counts(record)
        finally:
            page.close()
    ui_browser.run(check)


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
