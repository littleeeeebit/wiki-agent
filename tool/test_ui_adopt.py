"""`[화면 개선]` step 4 (`docs/plans/ui-improve/0-overview.md`): a candidate adopted as an ordinary task, one in
flight per screen, the merged adoption reverted as another task, a stale base refused and moved onto, a candidate
back to an earlier round, and one dropped."""

import contextlib
import json
import re
import subprocess
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from main import query, release_repair, specs, ui_adopt, ui_candidates, ui_concepts, ui_improve, work
from test_main import _repo, client, no_machine_settings  # noqa: F401 — the fixture is autouse
from test_ui_candidates import concepts, diagnosed, unshot
from test_ui_candidates import verification_run  # noqa: F401 — fixture
from test_ui_improve import SERVE


CELL = {"model": "codex:gpt-6.3-astra", "effort": "medium", "fast": True}


def git(cwd, *args) -> str:
    return subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t", *args], check=True,
                          capture_output=True, text=True, encoding="utf-8").stdout.strip()


@contextlib.contextmanager
def stood(tmp_path, repo, turn, *routes):
    """A run under `tmp_path`: stand-in model and detector, real git and app; `routes` read `repo` as current."""

    with contextlib.ExitStack() as stack:
        for args in [(ui_improve, "RUNS", tmp_path / "runs"), (ui_improve, "WIDTHS", (375, 1280)),
                     (ui_improve, "SEEN", (1280, 375)), (ui_improve, "place", lambda r, rid: tmp_path / "wt" / rid),
                     (ui_candidates, "place", lambda r, rid, item: tmp_path / "wt" / f"cand-{item['id']}"),
                     (ui_candidates, "referenced", unshot)]:
            stack.enter_context(patch.object(*args))
        stack.enter_context(patch.object(ui_improve, "detected", return_value=[]))
        stack.enter_context(patch.object(ui_improve.refactor, "turn", side_effect=turn))
        stack.enter_context(patch.object(ui_improve, "launch"))
        stack.enter_context(patch.dict(ui_improve.PHASES, build=ui_candidates.legacy_built))
        for module in (query, ui_candidates, *routes):
            stack.enter_context(patch.object(module, "current_repo", return_value=repo))
        yield


def committed(repo, name: str, text: str, message: str) -> str:
    (repo / name).write_text(text, encoding="utf-8")
    git(repo, "add", name)
    git(repo, "commit", "-qm", message)
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def adopting(tmp_path, monkeypatch):
    """A project with a GitHub-like remote, the task machinery's outside edges stood in, and `make(rid, text)`: a
    finished run whose one candidate changed `index.html` to `text` on its own branch."""

    repo = _repo(tmp_path)
    base = committed(repo, "index.html", "<h1>Orders</h1>\n", "page")
    subprocess.run(["git", "init", "-q", "--bare", str(tmp_path / "origin.git")], check=True)
    git(repo, "remote", "add", "origin", str(tmp_path / "origin.git"))
    git(repo, "push", "-q", "origin", "main")
    monkeypatch.setattr(ui_improve, "RUNS", tmp_path / "runs")
    monkeypatch.setattr(specs, "SPECS", tmp_path / "specs")
    monkeypatch.setattr(specs, "gate_of", lambda repo, path=None: "python -m pytest -q" if path and path != repo else "")
    monkeypatch.setattr(release_repair.channels, "repo_for", lambda name: repo)
    begun = []

    def begin(path, chat, text, release, run, decide=False):
        assert chat.cell == CELL
        begun.append(path)
        release()
        return run

    monkeypatch.setattr(work, "forget", lambda path: None)
    monkeypatch.setattr(work, "session", lambda path, model, effort, fast=False: SimpleNamespace(id=None, parent_id=None, cell=dict(model=model, effort=effort, fast=fast)))
    monkeypatch.setattr(work, "begin", begin)
    for module in (query, ui_candidates, ui_adopt):
        monkeypatch.setattr(module, "current_repo", lambda: repo)

    def make(rid: str, text: str) -> dict:
        item = {"id": 1, "preset": "hierarchy", "brief": "b", "state": "done", "repairs": 0, "summary": "bigger title",
                "answers": [], "files": ["index.html"], "branch": f"ui-improve/{rid}/1-hierarchy"}
        git(repo, "branch", item["branch"], base)
        tree = repo.parent / f"tree-{rid}"
        git(repo, "worktree", "add", "-q", str(tree), item["branch"])
        item["commit"] = committed(tree, "index.html", text, "candidate")
        git(repo, "worktree", "remove", str(tree))
        item["rounds"] = [{"n": 0, "commit": item["commit"], "summary": "bigger title", "answers": [],
                           "request": None, "shots": {}, "findings": [], "files": ["index.html"], "structural": []}]
        run = {"id": rid, "created": 0, "state": "done", "phase": "done", "base": base, "branch": "main",
               "screens": [{"name": "Orders", "path": "/", "shots": {}, "findings": [], "kept": {}}],
               "candidates": {"screen": "Orders", "depth": "polish", "identity": "A plain page", "items": [item]}}
        ui_improve.improvement.atomic(ui_improve.file_of(repo.name, rid), run)
        return run

    return repo, base, make, begun


def test_mockup_manifest_keeps_confirmed_routes_and_action_baseline(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    monkeypatch.setattr(ui_improve, "RUNS", tmp_path / "runs")
    route = {"name": "Orders", "path": "/orders", "ready": "await document.fonts.ready"}
    profile = {"command": "python serve.py", "routes": [route, {"name": "Admin", "path": "/admin"}]}
    run = dict(id="approved", base="a" * 40, screens=[route], profile=profile,
               candidates={"screens": ["Orders"], "identity": "Store"})
    folder = ui_improve.folder_of(repo.name, run["id"])
    baseline = {"Orders": {"1280": {"buttons": [["open", True]]}}}
    ui_improve.improvement.atomic(folder / "kept.json", baseline)
    fields = ui_adopt.landing_mockup(repo, run, dict(id=1, preset="layout"), ["orders.html"])("gate")
    manifest = json.loads((folder / "adopted/manifest.json").read_bytes())
    assert manifest["profile"] == profile and manifest["targets"][0]["route"] == route
    assert manifest["kept"] == baseline and manifest["artifacts"] == ["orders.html"]
    assert fields["review_profile"] == "ui_adoption"
    assert fields["review"] == {"criteria": [], "evidence": ["browser"], "flows": []}
    assert fields["done"][0] == "gate"
    assert all(word in " ".join(fields["done"]) for word in ("1920×1080", "375×812", "Click", "sibling"))
    assert "Changes to other screens or modes" not in " ".join(fields["out"])


def test_an_adopted_candidate_is_a_task_once_per_screen_and_its_merge_reverts_as_another(adopting, monkeypatch):
    repo, base, make, begun = adopting
    web, first = client(), make("run-0001", "<h1 style='font-size:2em'>Orders</h1>\n")
    committed(repo, "notes.txt", "elsewhere\n", "an unrelated change on main")
    git(repo, "push", "-q", "origin", "main")
    for endpoint in ("candidates/1/adopt", "revert"):
        for model in ("", "  ", "invalid:worker"):
            assert web.post(f"/api/ui/runs/run-0001/{endpoint}", json={"model": model}).status_code == 400
    assert not begun and not work.work_model(repo.name)
    run = web.post("/api/ui/runs/run-0001/candidates/1/adopt", json=CELL).json()   # main moved, but not the candidate's files
    sid = run["candidates"]["adopted"]["task"]
    spec = specs.load(repo.name, sid)
    assert spec["cell"] == work.work_model(repo.name) == CELL
    assert not work.work_model("other")
    assert spec["source"]["focus"] == "ui" and spec["source"]["screen"] == "/" and spec["state"] == "작업 중"
    assert spec["start_head"] == base and spec["base"] == "main" and "bigger title" in json.dumps(spec["decisions"])
    tree = ui_improve.Path(spec["worktree"])
    assert git(tree, "rev-parse", "HEAD") == first["candidates"]["items"][0]["commit"] and begun == [tree]
    assert not git(repo, "branch", "--list", "ui-improve/run-0001/*")   # the task's branch holds the commit now
    listed = next(r for r in web.get("/api/ui/runs").json()["runs"] if r["id"] == "run-0001")
    # The apply stage's steps come from the task's own states and times, and its pull request once one is open.
    assert listed["task"] == "작업 중" and listed["worktree"] == spec["worktree"] and listed["pr"] is None
    assert [h["state"] for h in listed["history"]] == [h["state"] for h in spec["history"] if "state" in h]
    assert web.post("/api/ui/runs/run-0001/candidates/1/adopt", json=CELL).status_code == 409   # adopted once
    make("run-0002", "<h1 style='color:#333'>Orders</h1>\n")
    refused = web.post("/api/ui/runs/run-0002/candidates/1/adopt", json=CELL)
    assert refused.status_code == 409 and sid in refused.json()["detail"]   # one in flight per screen
    assert web.post("/api/ui/runs/run-0001/revert", json=CELL).status_code == 409   # not merged yet

    git(repo, "merge", "-q", "--squash", sid)   # what GitHub's squash merge leaves on main
    git(repo, "commit", "-qm", "adopted (#7)")
    merged = git(repo, "rev-parse", "HEAD")
    git(repo, "push", "-q", "origin", "main")
    specs.save({**specs.load(repo.name, sid), "state": "머지됨", "pr": {"number": 7}})
    real = specs.sh
    monkeypatch.setattr(specs, "sh", lambda argv, *a, **k: SimpleNamespace(
        returncode=0, stdout=json.dumps({"mergeCommit": {"oid": merged}}), stderr="") if argv[0] == "gh"
        else real(argv, *a, **k))
    work.work_model(repo.name, {})
    run = web.post("/api/ui/runs/run-0001/revert", json=CELL).json()
    back = specs.load(repo.name, run["candidates"]["adopted"]["revert"])
    assert back["cell"] == work.work_model(repo.name) == CELL
    tree = ui_improve.Path(back["worktree"])
    assert back["source"]["revert"] == sid and back["start_head"] == merged == git(tree, "rev-parse", "HEAD~1")
    assert (tree / "index.html").read_text(encoding="utf-8") == "<h1>Orders</h1>\n"
    assert web.post("/api/ui/runs/run-0001/revert", json=CELL).status_code == 409   # reverted once
    listed = next(r for r in web.get("/api/ui/runs").json()["runs"] if r["id"] == "run-0001")
    assert listed["task"] == "머지됨" and listed["pr"] == 7 and listed["reverting"] == back["state"]   # the revert, on the card

    stale = web.post("/api/ui/runs/run-0002/candidates/1/adopt", json=CELL)   # main changed the file this candidate changed
    assert stale.status_code == 409 and "index.html" in stale.json()["detail"]
    assert ui_improve.load(repo.name, "run-0002")["stale"] == {"tip": merged, "files": ["index.html"]}


def test_feedback_after_merge_creates_one_followup_at_latest_base(adopting):
    repo, _, make, begun = adopting
    web = client()
    make("run-0001", "<h1>New orders</h1>")
    root = "/api/ui/runs/run-0001"
    adopted = web.post(root + "/candidates/1/adopt", json=CELL).json()["candidates"]["adopted"]
    sid = adopted["task"]
    git(repo, "merge", "--ff-only", sid)
    merged = git(repo, "rev-parse", "HEAD")
    specs.update(repo.name, sid, state="머지됨", merge={"commit": merged}, pr={"number": 7})
    tip = committed(repo, "notes.txt", "next", "another change")
    git(repo, "push", "-q", "origin", "main")
    url = f"{root}/result/{merged}/feedback"
    body = {"text": "Fix the title", "screen": "Orders"}
    result = web.post(url, json=body)
    assert result.status_code == 200, result.text
    task = specs.load(repo.name, result.json()["task"])
    assert task["start_head"] == tip and task["source"]["previous"] == sid and "Fix the title" in task["goal"]
    assert ui_improve.load(repo.name, "run-0001")["candidates"]["adopted"]["task"] == task["id"]
    assert web.post(url, json=body).status_code == 409 and len(begun) == 2


def test_two_adoptions_of_one_screen_at_once_start_one_task(adopting, monkeypatch):
    """Each request waits after its in-flight check, where the other used to pass the same check."""

    repo, _, make, begun = adopting
    make("run-0001", "<h1 style='font-size:2em'>Orders</h1>\n")
    make("run-0002", "<h1 style='color:#333'>Orders</h1>\n")
    checked = ui_adopt.active

    def slow(repo, path):
        found = checked(repo, path)
        time.sleep(1)
        return found

    monkeypatch.setattr(ui_adopt, "active", slow)
    outcomes = []

    def adopt(rid):
        try:
            outcomes.append(ui_adopt.adopt(rid, 1, specs.Start(**CELL))["candidates"]["adopted"]["task"])
        except ui_adopt.HTTPException as exc:
            outcomes.append(exc.status_code)

    threads = [threading.Thread(target=adopt, args=(rid,)) for rid in ("run-0001", "run-0002")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(outcomes, key=str)[0] == 409 and len(begun) == 1, outcomes


PAGE = """<!doctype html><html><body style="margin:0">
<!-- a -->
<!-- b -->
<!-- c -->
<h1>Orders</h1><a href="/new">New order</a><input name="q"><button data-testid="go">Search</button>
<!-- d -->
<!-- e -->
<!-- f -->
<div style="width:360px">wider than the smallest phone</div>
<!-- g -->
<!-- h -->
<!-- i -->
<p>footer</p></body></html>
"""


@pytest.mark.parametrize("only_last", [False, True])
def test_rebase_uses_diagnosis_order_with_picked_picture_paths(verification_run, monkeypatch, only_last):  # noqa: F811 — fixture
    worker, run, state, records = verification_run
    records["Again"]["theme"] = "dark"
    if only_last:
        run["candidates"]["screens"] = ["Again"]
    run["stale"] = {"tip": run["base"]}
    run["candidates"]["items"][0].update(state="done", commit=run["base"])
    monkeypatch.setattr(ui_improve, "removed", lambda *args: None)
    monkeypatch.setattr(ui_improve, "checkout", lambda *args: worker.repo)
    rebased = ui_adopt.rebased(worker, run)
    assert [(e[2], e[3], e[4]) for e in state.events if e[0] == "shot"] == (
        [] if only_last else [("Orders", "screen-2", False)]) + [("Again", run["base"][:12], False)]
    assert [e[:3] for e in state.events] == [
        ("prepare" if only_last else "shot", 1, "Orders"), ("shot", 1, "Again")]
    assert [s["name"] for s in rebased["screens"]] == ["Orders", "Again"]
    assert rebased["screens"][1]["theme"] == "dark"
    assert rebased["candidates"]["screens"] == (["Again"] if only_last else ["Again", "Orders"])
    assert rebased["candidates"]["items"][0]["state"] == "rebuild" and rebased["stale"] is None


def test_a_candidate_goes_back_a_round_is_dropped_or_moves_onto_the_latest_base(tmp_path):
    """Three candidates; the first is revised, then sent back to its first round; the third is dropped. Main then
    changes the line the second candidate changed: adopting is refused, and the run moves onto main's latest commit.
    The first candidate's commits pick onto it cleanly; the second's conflict and its builder rebuilds it. The
    model and the detector are stand-ins; git, the app and the browser are real."""

    repo = _repo(tmp_path)
    committed(repo, "serve.py", SERVE, "server")
    committed(repo, "index.html", PAGE, "page")
    calls = []

    def turn(w, run, text, system, where, images=(), write=False, tools="", **options):
        calls.append((where.name, text.split(" ", 2)[:2]))
        if "ui-concepts" in text:
            return concepts(text)
        page = (where / "index.html").read_text(encoding="utf-8")
        if text.startswith("Revise candidate"):
            page = page.replace("<p>footer</p>", '<p style="color:#555">footer</p>')
        elif text.startswith("Rebuild candidate"):
            assert "```diff" in text and "wider than any phone" in text
            page = re.sub(r'(<div style="width:360px">)[^<]*', r"\1wider than any phone, today", page)
        elif where.name.endswith("-1"):
            page = page.replace("<h1>", '<h1 style="letter-spacing:1px">')
        elif where.name.endswith("-2"):
            page = page.replace("wider than the smallest phone", "wider than any phone")
        else:
            page = page.replace("<h1>", '<h1 style="color:#333">')
        (where / "index.html").write_text(page, encoding="utf-8")
        mark = "revised" if "softer footer" in text else "first"
        return '```ui-candidate\n{"label": "' + mark + '", "answers": [], "summary": "changed"}\n```'

    run = {"id": "run-0001", "spent": {"seconds": 0.0, "calls": 0, "tokens": 0, "unknown": False},
           "created": 0, "state": "running", "phase": "base", "role": {"model": "opus", "effort": "high"}}
    web = client()
    url = "/api/ui/runs/run-0001/candidates"

    def drive(run):
        while run["phase"] in ui_improve.PHASES and run["phase"] != "done" or run["phase"] == "presets":
            if run["phase"] == "presets":   # the person confirms the concepts
                run = web.post(url + "/concepts").json()
                continue
            run = ui_improve.PHASES[run["phase"]](w, ui_improve.load(repo.name, "run-0001"))
        return run

    with (stood(tmp_path, repo, turn, ui_adopt), patch.object(ui_candidates, "CONCEPTS", 3),
          patch.object(ui_concepts, "CONCEPTS", 3)):
        ui_improve.improvement.atomic(ui_improve.file_of(repo.name, run["id"]), run)
        w = ui_improve.Worker(repo, run)
        drive(diagnosed(w, repo))
        drive(web.post(url + "/1/revise", json={"text": "softer footer"}).json())
        assert web.post(url + "/1/restore", json={"round": 1}).status_code == 400   # the latest is no way back
        run = drive(web.post(url + "/1/restore", json={"round": 0}).json())
        first = run["candidates"]["items"][0]
        assert [r["n"] for r in first["rounds"]] == [0, 1, 2] and first["rounds"][2]["request"]["back"] == 0
        assert [r["label"] for r in first["rounds"]] == ["first", "revised", "first"] == [
            *[r["label"] for r in first["rounds"][:2]], first["label"]]   # round 0's line comes back with it
        assert git(repo, "rev-parse", f"{first['commit']}^{{tree}}") == git(
            repo, "rev-parse", f"{first['rounds'][0]['commit']}^{{tree}}")   # round 2 is round 0 again
        run = web.post(url + "/3/drop").json()
        assert run["candidates"]["items"][2]["state"] == "dropped"
        assert not git(repo, "branch", "--list", "ui-improve/run-0001/3-*")

        old = run["base"]
        page = (repo / "index.html").read_text(encoding="utf-8")
        tip = committed(repo, "index.html", page.replace("the smallest phone", "the smallest phone, today"), "main moved")
        refused = web.post(url + "/2/adopt", json=CELL)
        assert refused.status_code == 409 and "index.html" in refused.json()["detail"]
        assert web.post(url + "/2/revise", json={"text": "x"}).status_code == 409   # stale for a revision too
        assert ui_improve.load(repo.name, "run-0001")["stale"] == {"tip": tip, "files": ["index.html"]}
        run = drive(web.post("/api/ui/runs/run-0001/rebuild").json())
    assert run["state"] == "done" and run["base"] == tip and not run.get("stale")
    first, second, third = run["candidates"]["items"]
    assert [r["n"] for r in first["rounds"]] == [0, 1, 2, 3] and first["since"] == 3 and third["state"] == "dropped"
    for item, line in ((first, '<h1 style="letter-spacing:1px">'), (second, "wider than any phone, today")):
        shown = git(repo, "show", f"{item['branch']}:index.html")
        assert line in shown and git(repo, "merge-base", "--is-ancestor", tip, item["commit"]) == ""
    assert "the smallest phone, today" in git(repo, "show", f"{first['branch']}:index.html")
    rebuilt = [name for name, words in calls if words == ["Rebuild", "candidate"]]
    assert rebuilt == ["cand-2"]   # the first moved by a clean pick, with no turn
    assert git(repo, "rev-parse", "HEAD") == tip and old != tip
    assert not any((tmp_path / "wt").iterdir())
