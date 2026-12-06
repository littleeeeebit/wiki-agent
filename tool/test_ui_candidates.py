"""`[화면 개선]` candidates (`docs/plans/ui-improve/0-overview.md`, step 2): the identity and candidate blocks, the
kept check, and three candidates built, committed on their own branches, shot and repaired until nothing they must
keep is lost."""

import json
import re
import subprocess
import sys
from unittest.mock import patch

import pytest

from main import query, ui_candidates, ui_improve
from test_main import _repo, client, no_machine_settings  # noqa: F401 — the fixture is autouse
from test_ui_improve import PAGE, SERVE


def test_an_identity_names_three_different_axes_and_a_candidate_answers_known_findings():
    axes = [{"axis": a, "brief": "b", "label": "l"} for a in ("hierarchy", "density", "colour")]
    good = {"identity": " A dark gallery ", "label": "Dark gallery", "axes": axes}
    assert ui_candidates.identity_shape(good)["identity"] == "A dark gallery"
    for bad in ({**good, "identity": ""}, {**good, "axes": axes[:2]}, {**good, "label": ""},
                {**good, "axes": [*axes[:2], {"axis": "hierarchy", "brief": "b", "label": "l"}]},
                {**good, "axes": [*axes[:2], {"axis": "quieter", "brief": "b", "label": "l"}]},   # a move is no axis
                {**good, "axes": [*axes[:2], {"axis": "colour", "brief": "b"}]}):   # each axis says it for a person
        with pytest.raises(ValueError):
            ui_candidates.identity_shape(bad)
    assert ui_candidates.candidate_shape({"summary": "s", "label": "l", "answers": [2, 1, 2]}, 2) == {
        "summary": "s", "label": "l", "answers": [1, 2]}
    for bad in ({"summary": "s", "label": "l", "answers": [3]}, {"summary": "s", "answers": []}):
        with pytest.raises(ValueError):
            ui_candidates.candidate_shape(bad, 2)


def test_an_element_is_lost_when_it_is_gone_or_empty_never_when_its_wording_changes():
    before = {"buttons": [["go", True], ["#2", True]], "fields": [["q", False]], "headings": [["#1", True]],
              "text": ["Orders", "Search"]}
    reworded = {"buttons": [["go", True], ["#2", True]], "fields": [["q", False]], "headings": [["#1", True]],
                "text": ["Your orders", "Find"]}
    assert ui_improve.lost(before, reworded) == []
    assert ui_improve.lost(before, {**reworded, "buttons": [["#2", True]]}) == ["버튼 `go` 이(가) 사라졌다"]
    assert ui_improve.lost(before, {**reworded, "headings": [["#1", False]]}) == ["제목 `#1` 이(가) 비었다"]


BUTTON = '<button data-testid="go">Search</button>'
# The one finding each builder answers by number; the detector is a stand-in.
FOUND = {"source": "detect", "tier": "reflex", "rule": "flat", "name": "flat", "what": "flat hierarchy", "where": "",
         "widths": [375]}


def diagnosed(w, repo, rid: str = "run-0001", both: bool = False) -> dict:
    """Run `rid`'s base commit diagnosed on its `Orders` route, ready for the identity turn; `both` picks a second
    screen, `Again` (the same page at another address), to change together with it."""

    routes = [{"name": "Orders", "path": "/"}] + ([{"name": "Again", "path": "/?again"}] if both else [])
    ui_improve.based(w, ui_improve.load(repo.name, rid))
    ui_improve.update(repo.name, rid, phase="shoot", profile={
        "command": f'& "{sys.executable}" serve.py', "routes": routes, "note": ""})
    ui_improve.shot(w, ui_improve.load(repo.name, rid))
    return ui_improve.update(repo.name, rid, phase="identity", candidates={
        **({"screens": ["Orders", "Again"]} if both else {"screen": "Orders"}),   # one as a run from before has it
        "depth": "polish", "identity": "", "items": []})


def test_three_candidates_are_built_on_their_branches_shot_and_repaired_until_they_keep_everything(tmp_path):
    """The base commit's diagnosis, then the identity turn and three builder turns. The first builder drops the
    search button and edits a test; the test file is put back and the candidate goes back until the button is on
    the page again, reworded. The model and the detector are stand-ins; git, the app and the browser are real."""

    repo = _repo(tmp_path)
    (repo / "index.html").write_text(PAGE, encoding="utf-8")
    (repo / "serve.py").write_text(SERVE, encoding="utf-8")
    (repo / "tests").mkdir()
    (repo / "tests" / "page.test.js").write_text("// the page's test\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-qm", "page"], check=True)
    head = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    calls = []

    def turn(w, run, text, system, where, images=(), write=False, tools=""):
        calls.append({"write": write, "tools": tools, "images": len(images), "where": where.name,
                      "text_repair": text if "지켜야 할 것을 잃었다" in text else ""})
        if "ui-identity" in text:
            return '```ui-identity\n' + json.dumps({"identity": "A plain order search page", "label": "l", "axes": [
                {"axis": a, "label": "l", "brief": f"{a} brief"} for a in ("hierarchy", "density", "typography")]}) + "\n```"
        page = (where / "index.html").read_text(encoding="utf-8")
        if text.startswith("Revise candidate"):
            page = page.replace('style="margin:0"', 'style="margin:0;background:#f5f5f5"')
        elif where.name.endswith("-1") and "not finished" not in text:
            page = page.replace(BUTTON, "")
            (where / "tests" / "page.test.js").write_text("// loosened\n", encoding="utf-8")
        elif where.name.endswith("-1"):
            page = page.replace("</body>", '<button data-testid="go">Find</button></body>')
        else:
            page = page.replace("<h1>", f'<h1 style="letter-spacing:{where.name[-1]}px">')
        (where / "index.html").write_text(page, encoding="utf-8")
        return '```ui-candidate\n{"label": "l", "answers": [1], "summary": "changed"}\n```'

    run = {"id": "run-0001", "spent": {"seconds": 0.0, "calls": 0, "tokens": 0, "unknown": False},
           "created": 0, "state": "running", "phase": "base", "role": dict(ui_improve.ROLE)}
    with patch.object(ui_improve, "RUNS", tmp_path / "runs"), \
         patch.object(ui_improve, "detected", return_value=[FOUND]), \
         patch.object(ui_improve, "WIDTHS", (375, 1280, 1440)), \
         patch.object(ui_improve.refactor, "turn", side_effect=turn), \
         patch.object(ui_improve, "place", lambda r, rid: tmp_path / "wt" / rid), \
         patch.object(ui_candidates, "place", lambda r, rid, item: tmp_path / "wt" / f"cand-{item['id']}"):
        ui_improve.improvement.atomic(ui_improve.file_of(repo.name, run["id"]), run)
        w = ui_improve.Worker(repo, run)
        run = ui_candidates.identified(w, diagnosed(w, repo, both=True))
        assert (run["phase"], run["state"], run["candidates"]["items"]) == ("presets", "waiting", [])
        assert [a["axis"] for a in run["candidates"]["recommended"]] == ["hierarchy", "density", "typography"]
        with patch.object(ui_candidates, "current_repo", return_value=repo), patch.object(ui_improve, "launch"), \
             patch.object(ui_improve, "current_repo", return_value=repo):
            stopped = ui_improve.cancel("run-0001")   # stopped at the question, then resumed: the question again
            assert (stopped["state"], stopped["stopped"]["detail"]) == ("stopped", "프리셋을 고르기 전에 멈췄다")
            with pytest.raises(ui_candidates.HTTPException):
                ui_candidates.picked("run-0001", ui_candidates.Axes(axes=["hierarchy"]))
            run = ui_improve.resume("run-0001")
            assert (run["phase"], run["state"], run["stopped"]) == ("presets", "waiting", None)
            assert len(run["candidates"]["recommended"]) == 3
            for bad in ([], ["hierarchy", "hierarchy"], ["quieter"], ["hierarchy", "density", "colour", "layout"]):
                with pytest.raises(ui_candidates.HTTPException):
                    ui_candidates.picked("run-0001", ui_candidates.Axes(axes=bad))
            run = ui_candidates.picked("run-0001", ui_candidates.Axes(axes=["hierarchy", "density", "typography"]))
        while run["phase"] == "build":
            run = ui_candidates.built(w, run)
        built = run
        with patch.object(ui_candidates, "current_repo", return_value=repo), patch.object(ui_improve, "launch"):
            run = ui_candidates.revise("run-0001", 2, ui_candidates.Revision(text="calmer", pins=[
                ui_candidates.Pin(side="after", width=1440, x=0.1, y=0.05, note="this title, larger")]))
        assert run["phase"] == "build" and run["candidates"]["items"][1]["state"] == "revise"
        while run["phase"] == "build":
            run = ui_candidates.built(w, run)
    run, before = built, run   # the set as the build left it, then the same after one round on candidate 2
    revised = before["candidates"]["items"][1]
    assert [r["n"] for r in revised["rounds"]] == [0, 1] and revised["rounds"][0]["request"] is None
    assert revised["rounds"][1]["request"]["pins"][0]["note"] == "this title, larger"
    assert revised["rounds"][1]["commit"] == revised["commit"] != revised["rounds"][0]["commit"]
    assert ui_improve.Path(revised["request"]["drawn"][0]).is_file()
    assert revised["shots"]["1440"].endswith(str(ui_improve.Path("candidates", "2", "1", "1440.png")))
    log = subprocess.run(["git", "-C", str(repo), "log", "--format=%s", f"{run['base']}..{revised['branch']}"],
                         capture_output=True, text=True).stdout.splitlines()
    assert log == ["ui-improve candidate 2: density, round 1", "ui-improve candidate 2: density"]
    assert calls[-1]["images"] == 1   # the one pinned picture, pins drawn
    assert run["state"] == "done" and run["candidates"]["identity"] == "A plain order search page"
    first, *rest = run["candidates"]["items"]
    assert [i["preset"] for i in run["candidates"]["items"]] == ["hierarchy", "density", "typography"]
    assert first["repairs"] == 1 and first["reverted"] == ["tests/page.test.js"] and first["problems"] == []
    # Both screens were held to what they keep: the lost button was named on each.
    repair = next(c for c in calls if c["write"] and c["text_repair"])
    assert "`Orders` " in repair["text_repair"] and "`Again` " in repair["text_repair"]
    shown = subprocess.run(["git", "-C", str(repo), "show", f"{first['branch']}:index.html"], capture_output=True,
                           text=True).stdout
    assert "Find" in shown and "Search" not in shown   # reworded, kept
    assert subprocess.run(["git", "-C", str(repo), "show", f"{first['branch']}:tests/page.test.js"],
                          capture_output=True, text=True).stdout == "// the page's test\n"
    for item in run["candidates"]["items"]:
        assert item["state"] == "done" and item["files"] == ["index.html"] and item["structural"] == []
        assert sorted(map(int, item["shots"])) == [375, 1280, 1440]
        assert all(ui_improve.Path(p).is_file() for p in item["shots"].values())
        # Each picked screen shot apart; the first's at the top, where a card from before reads it.
        assert list(item["views"]) == ["Orders", "Again"] and item["views"]["Orders"]["shots"] == item["shots"]
        again = item["views"]["Again"]["shots"]
        assert all(ui_improve.Path(p).is_file() and "screen-2" in p for p in again.values())
        assert re.fullmatch(r"ui-improve/run-0001/\d-\w+", item["branch"])
    writes = [c for c in calls if c["write"]]   # three builds, one repair, one revision
    assert len(writes) == 5 and all(c["tools"] == ui_candidates.TOOLS for c in writes)
    assert [c["images"] for c in writes[:4]] == [4, 4, 4, 4]   # both screens, as they are now
    assert not any((tmp_path / "wt").iterdir())   # every worktree went; the branches stay
    assert subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True,
                          text=True).stdout.strip() == head


def test_candidates_start_on_a_finished_diagnosis_once_and_more_takes_an_unused_preset(tmp_path):
    repo = _repo(tmp_path)
    web = client()
    screens = [{"name": n, "path": p, "shots": {}, "findings": [], "kept": {}} for n, p in (("Home", "/"), ("Band", "/b"))]
    with patch.object(ui_improve, "RUNS", tmp_path / "runs"), patch.object(ui_improve, "launch") as launch, \
         patch.object(query, "current_repo", return_value=repo), \
         patch.object(ui_candidates, "current_repo", return_value=repo):
        head = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True).stdout
        ui_improve.improvement.atomic(ui_improve.file_of(repo.name, "run-0001"), {
            "id": "run-0001", "created": 0, "state": "running", "phase": "shoot", "screens": screens,
            "base": head.strip(), "branch": "main"})
        url = "/api/ui/runs/run-0001/candidates"
        assert web.post(url, json={"screen": "Home"}).status_code == 409   # the diagnosis is not done
        ui_improve.update(repo.name, "run-0001", state="done", phase="done")
        assert web.post(url, json={"screen": "Nope"}).status_code == 400
        assert web.post(url, json={"screen": "Home", "depth": "loud"}).status_code == 400
        for bad in ([], ["Home", "Home"], ["Home", "Nope"]):
            assert web.post(url, json={"screens": bad}).status_code == 400
        assert web.post(url + "/more", json={"preset": "bolder"}).status_code == 409   # no set yet
        got = web.post(url, json={"screens": ["Band", "Home"], "depth": "restyle"}).json()
        assert got["phase"] == "identity" and got["candidates"]["depth"] == "restyle" and launch.call_count == 1
        assert got["candidates"]["screens"] == ["Band", "Home"]   # changed together, in the order picked
        assert [s["name"] for s in ui_candidates.screens_of(got)] == ["Band", "Home"]
        assert web.post(url, json={"screen": "Home"}).status_code == 409   # still building
        ui_improve.update(repo.name, "run-0001", state="done", phase="done", candidates={
            **got["candidates"], "items": [{"id": 1, "preset": "hierarchy", "state": "done"}]})
        assert web.post(url, json={"screen": "Home"}).status_code == 409   # one set a diagnosis
        assert web.post(url + "/more", json={"preset": "hierarchy"}).status_code == 400
        more = web.post(url + "/more", json={"preset": "bolder"}).json()
        assert more["phase"] == "build" and more["candidates"]["items"][-1]["preset"] == "bolder"
        assert launch.call_count == 2
        pin = {"side": "after", "width": 1440, "x": 0.5, "y": 0.5, "note": " bigger "}
        assert web.post(url + "/1/revise", json={"text": "x"}).status_code == 409   # still building
        ui_improve.update(repo.name, "run-0001", state="done", phase="done", candidates={
            **more["candidates"], "items": [{"id": 1, "preset": "hierarchy", "state": "done", "commit": "c1"},
                                            {"id": 2, "preset": "bolder", "state": "queued"}]})
        assert web.post(url + "/2/revise", json={"text": "x"}).status_code == 409   # not built yet
        assert web.post(url + "/1/revise", json={"text": "  "}).status_code == 400   # nothing asked
        assert web.post(url + "/1/revise", json={"pins": [{**pin, "width": 999}]}).status_code == 400
        assert web.post(url + "/1/revise", json={"pins": [{**pin, "x": 1.5}]}).status_code == 422
        assert web.post(url + "/1/revise", json={"pins": [{**pin, "screen": "Nope"}]}).status_code == 400
        got = web.post(url + "/1/revise", json={"pins": [pin]}).json()
        item = got["candidates"]["items"][0]
        assert item["state"] == "revise" and item["from"] == "c1" and launch.call_count == 3
        assert item["request"] == {"text": "", "pins": [{**pin, "note": "bigger", "screen": ""}]}
