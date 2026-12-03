"""`[화면 개선]` step 6, Live B (`docs/plans/ui-improve/0-overview.md`): an element picked on a candidate's live
screen, three variants of it switched in the live worktree, one accepted as the candidate's next round, or all
given up."""

import json
import subprocess
import urllib.request
from types import SimpleNamespace

from main import ui_improve, ui_live, ui_variants
from test_main import _repo, client, no_machine_settings  # noqa: F401 — the fixture is autouse
from test_ui_adopt import PAGE, committed, stood
from test_ui_candidates import diagnosed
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

    def turn(w, run, text, system, where, images=(), write=False, tools=""):
        if "ui-identity" in text:
            return '```ui-identity\n' + json.dumps({"identity": "A plain order page", "axes": [
                {"axis": a, "brief": f"{a} brief"} for a in ("hierarchy", "density", "colour")]}) + "\n```"
        mark = text.split(" ", 3)[2] if text.startswith("Make variant") else where.name[-1]
        asked.append(text)
        body = (where / "index.html").read_text(encoding="utf-8")
        (where / "index.html").write_text(body.replace("<h1", f'<h1 data-v="{mark}"', 1), encoding="utf-8")
        return '```ui-candidate\n{"answers": [], "summary": "variant ' + mark + '"}\n```'

    run = {"id": "run-0001", "spent": {"seconds": 0.0, "calls": 0, "tokens": 0, "unknown": False},
           "created": 0, "state": "running", "phase": "base", "role": dict(ui_improve.ROLE)}
    web, url = client(), "/api/ui/runs/run-0001/candidates/1"

    def drive(run):
        while run["phase"] in ui_improve.PHASES and run["phase"] != "done":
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
            assert git(repo, "rev-parse", item["branch"]) == item["commit"]

            drive(web.post(url + "/variants", json=ASK).json())
            assert git(tree, "rev-parse", "HEAD") != item["commit"]
            web.post(url + "/variants/discard")
            assert first()["variants"] is None and git(tree, "rev-parse", "HEAD") == item["commit"]
            assert git(tree, "symbolic-ref", "--short", "HEAD") == item["branch"]
        finally:
            ui_live.stop()
