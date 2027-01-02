"""`[화면 개선]` step 5, Live A (`docs/plans/ui-improve/0-overview.md`): a candidate's worktree runs its dev server,
one at a time, until it is stopped, replaced, dropped or idle; its worktree goes with it."""

import socket
import subprocess
import sys
import threading
import time
import urllib.request
from types import SimpleNamespace

import pytest

from common import worktree_home
from main import release_repair, ui_adopt, ui_candidates, ui_improve, ui_live
from test_main import _repo, client, no_machine_settings  # noqa: F401 — the fixture is autouse
from test_ui_improve import SERVE
from workspace import worktrees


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
    trees = worktree_home(repo)
    monkeypatch.setattr(ui_candidates, "place", lambda r, rid, item: trees / f"cand-{item['id']}")
    for module in (ui_candidates, ui_live, ui_adopt):
        monkeypatch.setattr(module, "current_repo", lambda: repo)
    items = []
    for n in (1, 2):
        item = {"id": n, "preset": "hierarchy", "brief": "b", "state": "done", "repairs": 0,
                "branch": f"ui-improve/run-0001/{n}-hierarchy"}
        git(repo, "branch", item["branch"], base)
        tree = tmp_path / f"made-{n}"
        git(repo, "worktree", "add", "-q", str(tree), item["branch"])
        (tree / "orders.html").write_text(f"<h1>Candidate {n}</h1>\n", encoding="utf-8")
        git(tree, "add", "orders.html")
        git(tree, "commit", "-qm", f"candidate {n}")
        item["commit"] = git(tree, "rev-parse", "HEAD")
        git(repo, "worktree", "remove", str(tree))
        items.append(item)
    ui_improve.improvement.atomic(ui_improve.file_of(repo.name, "run-0001"), {
        "id": "run-0001", "created": 0, "state": "done", "phase": "done", "base": base, "branch": "main",
        "profile": {"command": f'& "{sys.executable}" serve.py', "routes": [{"name": "Orders", "path": "/orders.html"}]},
        "screens": [{"name": "Orders", "path": "/orders.html", "shots": {}, "findings": [], "kept": {}}],
        "candidates": {"screen": "Orders", "depth": "polish", "identity": "A plain page", "items": items}})
    yield repo, trees
    ui_live.stop()


def page(url: str) -> str:
    with urllib.request.urlopen(url, timeout=10) as answer:
        return answer.read().decode()


def test_one_candidate_runs_live_at_a_time_and_its_worktree_goes_when_it_stops(run, monkeypatch):
    repo, trees = run
    web = client()
    assert web.get("/api/ui/live").json() == {"state": "off"}
    first = web.post("/api/ui/runs/run-0001/candidates/1/live").json()
    assert first["state"] == "starting" and first["cid"] == 1
    url = waited("ready")["url"]
    assert url.endswith("/orders.html") and "Candidate 1" in page(url) and ui_live.held("run-0001", 1)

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
    idle = ui_live._now["thread"]
    idle.join(30)   # nobody reads its status: it goes idle, and its worktree with it
    assert not idle.is_alive() and ui_live._now is None
    assert not (trees / "cand-1").exists()
    with pytest.raises(OSError):
        page(url)


def test_result_uses_implementation_not_candidate_and_routes_pins(run, monkeypatch):
    repo, trees = run
    rid = "run-0001"
    web = client()
    record = ui_improve.load(repo.name, rid)
    candidates = record["candidates"]
    candidates["adopted"] = {"id": 1, "task": "ui-orders"}
    ui_improve.update(repo.name, rid, candidates=candidates)
    (repo / "orders.html").write_text("<h1 id='title'>Implementation</h1>", encoding="utf-8")
    git(repo, "add", "orders.html")
    git(repo, "commit", "-qm", "implementation")
    head = git(repo, "rev-parse", "HEAD")
    spec = dict(id="ui-orders", state="작업 중", worktree=str(repo), cell={"model": "opus"},
                source=dict(focus="ui", run=rid, candidate=1, screens=["/orders.html"]),
                pr=dict(number=12, head=head))
    monkeypatch.setattr(ui_adopt.specs, "load", lambda *args: spec)
    monkeypatch.setattr(ui_adopt.specs, "owner", lambda path: spec)
    monkeypatch.setattr(release_repair.work, "ours", lambda path, repo: repo)
    orders = []
    monkeypatch.setattr(release_repair.work, "say", orders.append)
    url = f"/api/ui/runs/{rid}/result/{head}"
    assert web.post(url).status_code == 409
    spec["state"] = "PR #12"
    assert ui_improve.live(repo, record)["implementation"] == head
    assert web.post(url).json()["head"] == head
    ready = waited("ready")
    assert web.post(url).json()["url"] == ready["url"]
    assert "Implementation" in page(ready["url"]) and "__ui_pick.js" in page(ready["url"])
    assert [row["path"] for row in worktrees(repo, details=False)] == [repo.resolve()]
    assert not (trees / "cand-1").exists()
    data = dict(screen="Orders", pins=[dict(screen="Orders", width=375, side="after", x=.25, y=.5,
                                           selector="h1#title", note="Fix wrapping")])
    assert web.post(url + "/feedback", json=data).status_code == 200
    assert len(orders) == 1 and orders[0].path == str(repo)
    assert all(part in orders[0].text for part in (head, "Orders", "375x812", "25.00%", "h1#title", "Fix wrapping"))
    spec.update(state="머지됨", merge={"commit": record["base"]})
    assert web.post(url + "/feedback", json=data).status_code == 409 and len(orders) == 1
    ui_live.stop()
    assert not list(trees.rglob(".git")) and (repo / "orders.html").exists()


def test_a_revision_accepted_while_the_live_server_stops_keeps_its_worktree(run, monkeypatch):
    """The stop reads the candidate as finished and waits; meanwhile a revision starts and its builder edits."""

    repo, trees = run
    web, real, loaded = client(), ui_improve.load, threading.Event()

    def load(name, rid):
        found = real(name, rid)
        if threading.current_thread().name.startswith("ui-live-"):
            loaded.set()
            time.sleep(1.5)
        return found

    web.post("/api/ui/runs/run-0001/candidates/1/live")
    waited("ready")
    monkeypatch.setattr(ui_improve, "load", load)
    monkeypatch.setattr(ui_improve, "launch", lambda repo, run: None)
    stopping = threading.Thread(target=ui_live.stop)
    stopping.start()
    assert loaded.wait(30)
    now = ui_candidates.revise("run-0001", 1, ui_candidates.Revision(text="calmer"))
    item = now["candidates"]["items"][0]
    assert item["state"] == "revise"
    tree = ui_candidates.checkout(SimpleNamespace(repo=repo, rid="run-0001"), now, item)   # the round's builder
    (tree / "pending.txt").write_text("the builder's edit\n", encoding="utf-8")
    stopping.join()
    assert (tree / "pending.txt").exists()


def test_two_starts_at_once_leave_one_server_and_a_stop_ends_it(run, monkeypatch):
    repo, trees = run
    real = ui_live.stopping

    def slow(*args):
        real(*args)
        time.sleep(1)   # where the other start used to find nothing to stop as well

    monkeypatch.setattr(ui_live, "stopping", slow)
    starts = [threading.Thread(target=ui_live.start, args=("run-0001", n, SimpleNamespace(headers={})))
              for n in (1, 2)]
    for thread in starts:
        thread.start()
    for thread in starts:
        thread.join()
    waited("ready")
    ui_live.stop()
    deadline = time.monotonic() + 30
    while any(t.name.startswith("ui-live-") for t in threading.enumerate()):
        assert time.monotonic() < deadline, [t.name for t in threading.enumerate()]
        time.sleep(0.3)
    assert not any(trees.iterdir())


def test_a_dev_server_that_exits_is_a_failure_not_ready(run):
    repo, trees = run
    command = f'& "{sys.executable}" -c "import threading, os; threading.Timer(3, os._exit, [0]).start(); exec(open(\'serve.py\').read())"'
    profile = {**ui_improve.load(repo.name, "run-0001")["profile"], "command": command}
    ui_improve.update(repo.name, "run-0001", profile=profile)
    client().post("/api/ui/runs/run-0001/candidates/1/live")
    waited("ready")
    thread = ui_live._now["thread"]
    thread.join(40)   # the failure is shown before its worktree goes
    assert not thread.is_alive() and "멈췄다" in ui_live.status()["detail"]
    assert not (trees / "cand-1").exists()


def test_a_frame_is_refused_only_where_the_app_refuses_this_origin():
    parent = "http://127.0.0.1:8790"
    assert ui_live.allows({}, parent)
    assert ui_live.allows({"Content-Security-Policy": "default-src 'self'; frame-ancestors *"}, parent)
    assert ui_live.allows({"Content-Security-Policy": f"frame-ancestors {parent}"}, parent)
    assert ui_live.allows({"Content-Security-Policy": "frame-ancestors http:"}, parent)
    assert not ui_live.allows({"Content-Security-Policy": "frame-ancestors 'self'"}, parent)
    assert not ui_live.allows({"Content-Security-Policy": "frame-ancestors 'none'"}, "")
    assert not ui_live.allows({"X-Frame-Options": "SAMEORIGIN"}, parent)


def test_an_event_stream_passes_the_relay_as_it_comes_and_a_page_carries_the_picker():
    """The relay holds only a page whole; an answer that stays open reaches the frame part by part."""

    release, upstream = threading.Event(), socket.create_server(("127.0.0.1", 0))

    def serve():
        while True:
            try:
                conn, _ = upstream.accept()
            except OSError:
                return
            with conn:
                if b"/events" in conn.recv(65536).split(b"\r\n")[0]:
                    conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n\r\ndata: ready\n\n")
                    release.wait(10)
                else:
                    body = b"<html><head></head><body>hi</body></html>"
                    conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nContent-Length: %d\r\n\r\n"
                                 % len(body) + body)

    threading.Thread(target=serve, daemon=True).start()
    relay = ui_live.Relay(f"http://127.0.0.1:{upstream.getsockname()[1]}")
    try:
        with urllib.request.urlopen(relay.origin + "/events", timeout=3) as answer:
            assert answer.readline() == b"data: ready\n"   # while the upstream still holds its connection
        release.set()
        assert ui_live.SCRIPT.decode() in page(relay.origin + "/")
    finally:
        release.set()
        relay.close()
        upstream.close()
