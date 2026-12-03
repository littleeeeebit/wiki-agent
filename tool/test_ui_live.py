"""`[화면 개선]` step 5, Live A (`docs/plans/ui-improve/0-overview.md`): a candidate's worktree runs its dev server,
one at a time, until it is stopped, replaced, dropped or idle; its worktree goes with it."""

import subprocess
import sys
import time
import urllib.request

import pytest

from main import ui_adopt, ui_candidates, ui_improve, ui_live
from test_main import _repo, client, no_machine_settings  # noqa: F401 — the fixture is autouse
from test_ui_improve import SERVE


def git(cwd, *args) -> str:
    return subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t", *args], check=True,
                          capture_output=True, text=True, encoding="utf-8").stdout.strip()


def waited(state: str, seconds: float = 60) -> dict:
    deadline = time.monotonic() + seconds
    while (now := ui_live.status())["state"] != state:
        assert time.monotonic() < deadline and now["state"] not in {"failed"} - {state}, now
        time.sleep(0.3)
    return now


@pytest.fixture
def run(tmp_path, monkeypatch):
    """A finished run with two finished candidates, each a page of its own on its own branch."""

    repo = _repo(tmp_path)
    (repo / "serve.py").write_text(SERVE, encoding="utf-8")
    (repo / "index.html").write_text("<h1>Orders</h1>\n", encoding="utf-8")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "page")
    base = git(repo, "rev-parse", "HEAD")
    monkeypatch.setattr(ui_improve, "RUNS", tmp_path / "runs")
    monkeypatch.setattr(ui_candidates, "place", lambda r, rid, item: tmp_path / "wt" / f"cand-{item['id']}")
    for module in (ui_candidates, ui_live, ui_adopt):
        monkeypatch.setattr(module, "current_repo", lambda: repo)
    items = []
    for n in (1, 2):
        item = {"id": n, "preset": "hierarchy", "brief": "b", "state": "done", "repairs": 0,
                "branch": f"ui-improve/run-0001/{n}-hierarchy"}
        git(repo, "branch", item["branch"], base)
        tree = tmp_path / f"made-{n}"
        git(repo, "worktree", "add", "-q", str(tree), item["branch"])
        (tree / "index.html").write_text(f"<h1>Candidate {n}</h1>\n", encoding="utf-8")
        git(tree, "commit", "-qam", f"candidate {n}")
        item["commit"] = git(tree, "rev-parse", "HEAD")
        git(repo, "worktree", "remove", str(tree))
        items.append(item)
    ui_improve.improvement.atomic(ui_improve.file_of(repo.name, "run-0001"), {
        "id": "run-0001", "created": 0, "state": "done", "phase": "done", "base": base, "branch": "main",
        "profile": {"command": f'& "{sys.executable}" serve.py', "routes": [{"name": "Orders", "path": "/"}]},
        "screens": [{"name": "Orders", "path": "/", "shots": {}, "findings": [], "kept": {}}],
        "candidates": {"screen": "Orders", "depth": "polish", "identity": "A plain page", "items": items}})
    yield repo, tmp_path / "wt"
    ui_live.stop()


def page(url: str) -> str:
    with urllib.request.urlopen(url + "/index.html", timeout=10) as answer:
        return answer.read().decode()


def test_one_candidate_runs_live_at_a_time_and_its_worktree_goes_when_it_stops(run, monkeypatch):
    repo, trees = run
    web = client()
    assert web.get("/api/ui/live").json() == {"state": "off"}
    first = web.post("/api/ui/runs/run-0001/candidates/1/live").json()
    assert first["state"] == "starting" and first["cid"] == 1
    url = waited("ready")["url"]
    assert "Candidate 1" in page(url) and ui_live.held("run-0001", 1)

    web.post("/api/ui/runs/run-0001/candidates/2/live")   # the second replaces the first
    second = waited("ready")
    assert second["cid"] == 2 and "Candidate 2" in page(second["url"])
    assert not (trees / "cand-1").exists() and (trees / "cand-2").exists()
    with pytest.raises(OSError):
        page(url)   # the first's app is gone with it

    dropped = web.post("/api/ui/runs/run-0001/candidates/2/drop")   # its worktree held the branch
    assert dropped.status_code == 200 and dropped.json()["candidates"]["items"][1]["state"] == "dropped"
    assert web.get("/api/ui/live").json() == {"state": "off"} and not (trees / "cand-2").exists()
    assert not git(repo, "branch", "--list", "ui-improve/run-0001/2-*")
    assert web.post("/api/ui/runs/run-0001/candidates/2/live").status_code == 409   # dropped is not done

    monkeypatch.setattr(ui_live, "IDLE", 2)
    web.post("/api/ui/runs/run-0001/candidates/1/live")
    url = waited("ready")["url"]
    deadline = time.monotonic() + 30
    while ui_live._now is not None:   # nobody reads its status: it goes idle
        assert time.monotonic() < deadline
        time.sleep(0.5)
    assert not (trees / "cand-1").exists()
    with pytest.raises(OSError):
        page(url)
