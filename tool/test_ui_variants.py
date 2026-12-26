"""`[화면 개선]` step 6, Live B (`docs/plans/ui-improve/0-overview.md`): an element picked on a candidate's live
screen, three variants of it switched in the live worktree, one accepted as the candidate's next round, or all
given up."""

import json
import subprocess
import urllib.request
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import HTTPException

from main import ui_candidates, ui_improve, ui_live, ui_variants
from test_main import _repo, client, no_machine_settings  # noqa: F401 — the fixture is autouse
from test_ui_adopt import PAGE, committed, stood
from test_ui_candidates import concepts, diagnosed
from test_ui_improve import SERVE
from test_ui_live import waited

ASK = {"element": {"tag": "h1", "selector": "h1", "text": "Orders", "html": "<h1>Orders</h1>"}, "move": "bolder",
       "text": "louder"}


def git(cwd, *args) -> str:
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True,
                          encoding="utf-8").stdout.strip()


def page(url: str) -> str:
    with urllib.request.urlopen(url, timeout=10) as answer:
        return answer.read().decode()


def test_three_variants_of_a_picked_element_switch_live_and_one_becomes_a_round(tmp_path):
    """The model and the detector are stand-ins; git, the app, the relay and the browser are real."""

    repo = _repo(tmp_path)
    committed(repo, "serve.py", SERVE, "server")
    committed(repo, "index.html", PAGE, "page")
    asked = []

    def turn(w, run, text, system, where, images=(), write=False, tools="", **options):
        if "ui-concepts" in text:
            return concepts(text)
        mark = text.split(" ", 3)[2] if text.startswith("Make variant") else where.name[-1]
        asked.append(text)
        body = (where / "index.html").read_text(encoding="utf-8")
        (where / "index.html").write_text(body.replace("<h1", f'<h1 data-v="{mark}"', 1), encoding="utf-8")
        return '```ui-candidate\n{"label": "line ' + mark + '", "answers": [], "summary": "variant ' + mark + '"}\n```'

    run = {"id": "run-0001", "spent": {"seconds": 0.0, "calls": 0, "tokens": 0, "unknown": False},
           "created": 0, "state": "running", "phase": "base", "role": {"model": "opus", "effort": "high"}}
    web, url = client(), "/api/ui/runs/run-0001/candidates/1"

    def drive(run):
        while run["phase"] in ui_improve.PHASES and run["phase"] != "done" or run["phase"] == "presets":
            if run["phase"] == "presets":   # the person confirms the concepts
                run = web.post("/api/ui/runs/run-0001/candidates/concepts").json()
                continue
            run = ui_improve.PHASES[run["phase"]](w, ui_improve.load(repo.name, "run-0001"))
        return run

    def first():
        return ui_improve.load(repo.name, "run-0001")["candidates"]["items"][0]

    with stood(tmp_path, repo, turn, ui_live, ui_variants):
        ui_improve.improvement.atomic(ui_improve.file_of(repo.name, run["id"]), run)
        w = ui_improve.Worker(repo, run)
        drive(diagnosed(w, repo))
        assert web.post(url + "/variants", json=ASK).status_code == 409   # nothing live to pick on
        try:
            ui_live.start("run-0001", 1, SimpleNamespace(headers={}))
            live = waited("ready")["url"]
            assert '<script src="/__ui_pick.js"></script>' in page(live)   # the relay carries the picker
            assert "ui-picked" in page(live.rsplit("/", 1)[0] + "/__ui_pick.js")
            tree = tmp_path / "wt" / "cand-1"

            run = drive(web.post(url + "/variants", json=ASK).json())
            v = first()["variants"]
            assert [m["k"] for m in v["items"]] == [1, 2, 3] and len({m["commit"] for m in v["items"]}) == 3
            assert v["shown"] == 1 and 'data-v="1"' in page(live) and ui_live.held("run-0001", 1)
            made = [t for t in asked if t.startswith("Make variant")]
            assert "`bolder`" in made[0] and "louder" in made[0] and "1. variant 1" in made[2]
            assert web.post(url + "/revise", json={"text": "x"}).status_code == 409   # it stands on a variant

            web.post(url + "/variants/2")
            assert git(tree, "rev-parse", "HEAD") == v["items"][1]["commit"] and 'data-v="2"' in page(live)

            rounds = len(first()["rounds"])
            run = drive(web.post(url + "/variants/2/accept").json())
            item = first()
            assert item["state"] == "done" and item["variants"] is None and item["commit"] == v["items"][1]["commit"]
            assert len(item["rounds"]) == rounds + 1 and item["rounds"][-1]["request"]["element"]["selector"] == "h1"
            assert item["label"] == item["rounds"][-1]["label"] == v["items"][1]["label"] == "line 2"
            assert git(repo, "rev-parse", item["branch"]) == item["commit"]

            # A whole list's rows at once, moved: the selector finds every row.
            drive(web.post(url + "/variants", json={**ASK, "move": "move", "element": {
                **ASK["element"], "selector": "ul > li", "count": 4}}).json())
            whole = [t for t in asked if t.startswith("Make variant")][-1]
            assert "whole run of 4 like elements" in whole and "`ul > li`" in whole and "`move`" in whole
            assert "Move those elements to where the task needs them" in whole and "that element" not in whole
            assert git(tree, "rev-parse", "HEAD") != item["commit"]
            web.post(url + "/variants/discard")
            assert first()["variants"] is None and git(tree, "rev-parse", "HEAD") == item["commit"]
            assert git(tree, "symbolic-ref", "--short", "HEAD") == item["branch"]
        finally:
            ui_live.stop()


def standing(tmp_path):
    """A candidate branch `cand` with one commit, and its worktree; no app, no browser."""

    repo = _repo(tmp_path)
    committed(repo, "style.css", "h1 { color: black }\n", "style")
    git(repo, "branch", "cand")
    tree = tmp_path / "wt"
    git(repo, "worktree", "add", "-q", str(tree), "cand")
    item = {"id": 1, "preset": "quieter", "commit": git(tree, "rev-parse", "HEAD"), "rounds": [{}],
            "shots": {str(width): f"{width}.png" for width in ui_improve.SEEN}, "summary": "", "state": "variants",
            "variants": {**ASK, "items": [], "shown": None}}
    return repo, tree, item


def test_discard_that_git_refuses_keeps_the_variants(tmp_path):
    repo, tree, item = standing(tmp_path)
    (tree / "style.css").write_text("h1 { color: red }\n", encoding="utf-8")
    git(tree, "commit", "-qam", "variant 1")
    variant = git(tree, "rev-parse", "HEAD")
    git(tree, "checkout", "-q", "--detach", variant)
    git(repo, "branch", "-f", "cand", item["commit"])
    (tree / "style.css").write_text("h1 { color: blue }\n", encoding="utf-8")   # the dev server wrote it, say
    with patch.object(ui_variants, "current_repo", return_value=repo), \
         patch.object(ui_candidates, "finished", return_value=({}, item)), \
         patch.object(ui_candidates, "place", return_value=tree), \
         patch.object(ui_candidates, "branch_of", return_value="cand"), \
         patch.object(ui_live, "held", return_value=True), patch.object(ui_variants, "changed") as changed:
        with pytest.raises(HTTPException) as refused:
            ui_variants.discard("run-0001", 1)
    assert refused.value.status_code == 409 and not changed.called
    assert git(tree, "rev-parse", "HEAD") == variant


def test_a_variant_whose_turns_change_nothing_stops_the_run_and_keeps_those_made(tmp_path):
    repo, tree, item = standing(tmp_path)
    turns = []

    def asked(w, run, label, text, *rest, **kw):
        turns.append(label)
        if label.endswith(".1"):
            (tree / "style.css").write_text("h1 { color: red }\n", encoding="utf-8")
        return {"summary": label, "label": label, "answers": []}

    folder = tmp_path / "runs"
    folder.mkdir()
    (folder / "kept.json").write_text(json.dumps({"s": {str(ui_improve.KEPT_AT): {}}}), encoding="utf-8")
    saved = {}

    def put(w, run, item, **kw):
        saved.update(kw)
        return run, {**item, **kw}

    with patch.object(ui_improve, "folder_of", return_value=folder), patch.object(ui_improve, "asked", asked), \
         patch.object(ui_candidates, "screens_of", return_value=[{"name": "s", "path": "/", "findings": []}]), \
         patch.object(ui_candidates, "put", put):
        with pytest.raises(ui_improve.refactor.Stop) as stopped:
            ui_variants.varied(SimpleNamespace(repo=repo, rid="run-0001"), {"candidates": {"identity": "x"}}, item,
                               tree)
    assert stopped.value.reason == "variant" and turns == ["variant 1.1", "variant 1.2", "variant 1.2"]
    assert [m["k"] for m in saved["variants"]["items"]] == [1]   # `[재개]` goes on from variant 2
