"""Workflow ownership is exclusive across processes and released after a crash."""

from pathlib import Path
import asyncio
import http.client
import socket
import subprocess
import sys
import threading

import pytest
import uvicorn

from main.runtime import server_owner
from main import app, loop, runtime, specs


def test_a_killed_server_releases_ownership_without_removing_the_lock_file(tmp_path):
    child = subprocess.Popen(
        [sys.executable, "-X", "utf8", "-u", "-c",
         "from pathlib import Path\nfrom main.runtime import server_owner\nimport sys\n"
         "with server_owner(Path(sys.argv[1])):\n print('owned', flush=True)\n sys.stdin.read()\n",
         str(tmp_path)], cwd=Path(__file__).parent, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True, encoding="utf-8")
    try:
        assert child.stdout.readline().strip() == "owned"
        with pytest.raises(RuntimeError, match="이미 실행 중"):
            with server_owner(tmp_path):
                pytest.fail("A second process took the running server's workflows")
    finally:
        child.kill()
        child.communicate(timeout=10)
    assert (tmp_path / "server.lock").is_file()
    with server_owner(tmp_path):
        pass


def test_shutdown_keeps_server_ownership_until_its_review_driver_stops(tmp_path, monkeypatch):
    monkeypatch.setattr(runtime, "stopping", threading.Event())
    entered, requested, stopping, release, finished = (threading.Event() for _ in range(5))
    errors = []
    monkeypatch.setattr(specs, "SPECS", tmp_path / "raw/specs")
    monkeypatch.setattr(specs, "load", lambda *_: {"state": "리뷰 R1"})
    monkeypatch.setattr(loop, "recover", lambda: [])
    monkeypatch.setattr(loop, "_loops", {})
    monkeypatch.setattr(loop, "_cells", {})
    monkeypatch.setattr(loop, "_review_runs", {})
    monkeypatch.setattr(loop, "_seated", 0)
    monkeypatch.setattr(loop, "poll", lambda halt: halt.wait())
    for module in (app.planning, app.survey):
        monkeypatch.setattr(module, "recover", lambda: None)
    for module in (app.planning, app.query, app.work):
        monkeypatch.setattr(module, "close_all", lambda wait=True: [])
    monkeypatch.setattr(app.mobile.companion, "stop", lambda: None)

    def held_step(_loop):
        entered.set()
        assert release.wait(120), "The held driver was not released"
        return False

    monkeypatch.setattr(loop, "step", held_step)
    driver = loop.Loop("fixture", "review")
    original_stop = driver.stop

    def stop(*args, **kwargs):   # `close_all` passes `settle=False`
        original_stop(*args, **kwargs)
        stopping.set()

    monkeypatch.setattr(driver, "stop", stop)

    async def server():
        async with app.lifespan(app.app):
            loop._loops[(driver.repo, driver.sid)] = driver
            driver.thread = threading.Thread(target=loop.drive, args=(driver,), daemon=True)
            driver.thread.start()
            assert requested.wait(10)

    def own():
        try:
            asyncio.run(server())
        except BaseException as exc:
            errors.append(exc)
        finally:
            finished.set()

    owner = threading.Thread(target=own, daemon=True)
    owner.start()
    try:
        assert entered.wait(120)
        requested.set()
        assert stopping.wait(120)
        assert not finished.wait(.2), "Server ownership was released while a review driver was alive"
        assert driver.thread.is_alive()
        with pytest.raises(RuntimeError, match="이미 실행 중"):
            with server_owner(specs.SPECS.parent):
                pytest.fail("A replacement server acquired ownership before the old driver stopped")
    finally:
        requested.set()
        release.set()
        owner.join(10)
        if driver.thread:
            driver.thread.join(10)
    assert not owner.is_alive() and not driver.thread.is_alive() and not errors
    with server_owner(specs.SPECS.parent):
        pass


def test_shutdown_marks_every_workflow_stopped_before_it_ends_the_remaining_providers(monkeypatch):
    # Marked before killed, or a review saves a format stop; queries close after, or stdin blocks on a stalled write.
    order = []
    monkeypatch.setattr(runtime, "stopping", threading.Event())
    def closed(name, wait):
        assert runtime.stopping.is_set() and wait is False
        order.append(name)
        return [type("Thread", (), {"join": lambda self: order.append(f"join:{name}")})()]

    names = ("loop", "planning", "oneshot", "refactor", "ui_improve", "work")
    for name in names:
        monkeypatch.setattr(getattr(app, name), "close_all", lambda wait=True, n=name: closed(n, wait))
    monkeypatch.setattr(app.query, "close_all", lambda: order.append("query"))
    monkeypatch.setattr(app.agent, "end_all", lambda: order.append("end_all"))
    app.close_turns()
    assert order == [*names, "end_all", "query", *(f"join:{name}" for name in names)]


@pytest.mark.parametrize("name", ["refactor", "ui_improve"])
@pytest.mark.parametrize("shutdown", ["server", "workflow"])
def test_shutdown_waits_for_the_worker_cleanup_and_restart_record(tmp_path, monkeypatch, name, shutdown):
    module = getattr(app, name)
    monkeypatch.setattr(runtime, "stopping", threading.Event())
    monkeypatch.setattr(module, "RUNS", tmp_path / "runs")
    monkeypatch.setattr(module, "_workers", {})
    entered, cleaning, release, finished = (threading.Event() for _ in range(4))
    errors = []
    repo = tmp_path / "repo"
    run = {"id": "run-0001", "kind": "survey", "phase": "held", "state": "running",
           "spent": {"seconds": 0, "calls": 0, "tokens": 0}}

    def phase(w, run):
        entered.set()
        assert w.halt.wait(10)
        raise app.refactor.Stop("cancelled")

    def ended(w, stop):
        cleaning.set()
        assert release.wait(10)

    monkeypatch.setattr(module, "PHASES", {"held": phase})
    monkeypatch.setattr(module.Worker, "ended", ended)
    module.improvement.atomic(module.file_of(repo.name, run["id"]), run)
    module.launch(repo, run)
    worker = module._workers[(repo.name, run["id"])]
    assert entered.wait(10)
    for other in (app.loop, app.planning, app.oneshot, app.work,
                  app.ui_improve if name == "refactor" else app.refactor):
        monkeypatch.setattr(other, "close_all", lambda wait=True: [])
    for obj, method in ((app.agent, "end_all"), (app.query, "close_all"), (app.ui_live, "stop"),
                        (app.release_api, "close_all"), (app.agent.deepseek, "close")):
        monkeypatch.setattr(obj, method, lambda: None)

    def close():
        try:
            if shutdown == "server":
                app.close_turns()
            else:
                runtime.stopping.set()
                assert module.close_all() == [worker.thread]
        except BaseException as exc:
            errors.append(exc)
        finally:
            finished.set()

    closer = threading.Thread(target=close, daemon=True)
    closer.start()
    try:
        assert cleaning.wait(10) and worker.halt.is_set()
        assert not finished.wait(0.1), "Shutdown returned before the worker cleaned up and saved its run"
        assert worker.thread.is_alive()
    finally:
        release.set()
        worker.cancel()
        closer.join(10)
        worker.thread.join(10)
    assert not closer.is_alive() and not worker.thread.is_alive() and not errors
    stopped = module.load(repo.name, run["id"])
    assert stopped["state"] == "stopped" and stopped["stopped"]["reason"] == "restart"
    assert stopped["stopped"]["detail"] == "서버가 다시 시작됐다 — [재개] 로 잇는다"
    assert not module._workers


@pytest.fixture(params=["refactor", "ui_improve"])
def workflow(tmp_path, monkeypatch, request):
    module = getattr(app, request.param)
    monkeypatch.setattr(runtime, "stopping", threading.Event())
    monkeypatch.setattr(module, "RUNS", tmp_path / "runs")
    monkeypatch.setattr(module, "_workers", {})
    monkeypatch.setattr(module.Worker, "ended", lambda *_: None)
    repo = tmp_path / "repo"
    run = {"id": "run-0001", "kind": "survey", "phase": "held", "state": "stopped",
           "spent": {"seconds": 0, "calls": 0, "tokens": 0}}
    module.improvement.atomic(module.file_of(repo.name, run["id"]), run)
    return module, repo, run


@pytest.mark.parametrize("restart", [False, True])
def test_budget_cancellation_saves_a_readable_stop(workflow, monkeypatch, restart):
    module, repo, run = workflow

    def phase(w, run):
        w.cancel()
        if restart:
            runtime.stopping.set()
        app.refactor.turn(w, run, "unused", "unused", repo)

    monkeypatch.setattr(module, "PHASES", {"held": phase})
    app.refactor.drive(module.Worker(repo, run))
    stopped = module.load(repo.name, run["id"])["stopped"]
    assert stopped["reason"] == ("restart" if restart else "cancelled")
    assert stopped["detail"] == ("서버가 다시 시작됐다 — [재개] 로 잇는다" if restart else "사람이 멈췄다")


@pytest.mark.parametrize("restart", [False, True])
def test_worker_start_records_without_the_global_lock_and_rechecks_shutdown(workflow, monkeypatch, restart):
    module, repo, run = workflow
    note = module.Worker.note
    acquired = threading.Event()

    def probe():
        with app.refactor._lock:
            acquired.set()

    def recorded(w, **fields):
        thread = threading.Thread(target=probe, daemon=True)
        thread.start()
        try:
            assert acquired.wait(2), "Recording a run holds the server's global lock"
        finally:
            thread.join(2)
        if restart:
            runtime.stopping.set()
        return note(w, **fields)

    monkeypatch.setattr(module.Worker, "note", recorded)
    monkeypatch.setattr(module, "PHASES", {})
    if restart:
        with pytest.raises(app.refactor.HTTPException) as error:
            module.launch(repo, run)
        assert error.value.status_code == 503
        stopped = module.load(repo.name, run["id"])
        assert stopped["state"] == "stopped" and stopped["stopped"]["reason"] == "restart"
    else:
        module.launch(repo, run)
    module.close_all()
    assert not module._workers


@pytest.mark.parametrize("failure", ["note", "thread"])
def test_worker_start_failure_leaves_no_worker_or_unstarted_thread(workflow, monkeypatch, failure):
    module, repo, run = workflow
    workers = []
    note = module.Worker.note

    def recorded(w, **fields):
        workers.append(w)
        assert not module._workers
        if failure == "note" and fields["state"] == "running":
            raise OSError("record failed")
        return note(w, **fields)

    def failed_start(thread):
        raise RuntimeError("thread failed")

    monkeypatch.setattr(module.Worker, "note", recorded)
    if failure == "thread":
        monkeypatch.setattr(threading.Thread, "start", failed_start)
    with pytest.raises((OSError, RuntimeError), match="failed"):
        module.launch(repo, run)
    assert not module._workers and all(w.thread is None for w in workers)
    assert module.close_all() == []
    stopped = module.load(repo.name, run["id"])
    assert stopped["state"] == "stopped" and stopped["stopped"]["reason"] == "start"


def test_a_shutdown_ends_running_turns_before_it_waits_for_their_streams(monkeypatch):
    # Ctrl+C reaches no provider, which leads its own group; an unbounded drain keeps a merge request owned.
    ended = threading.Event()
    monkeypatch.setattr(app, "close_turns", ended.set)

    async def turn_stream(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        while not ended.is_set():
            await send({"type": "http.response.body", "body": b"data: running\n\n", "more_body": True})
            await asyncio.sleep(0.05)
        await send({"type": "http.response.body", "body": b""})

    server, sock = uvicorn.Server(uvicorn.Config(turn_stream, lifespan="off", log_level="error")), socket.socket()
    sock.bind(("127.0.0.1", 0))
    app.ended_first(server)
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    try:
        client = http.client.HTTPConnection(*sock.getsockname(), timeout=10)
        client.request("GET", "/")
        assert client.getresponse().readline().startswith(b"data:")
        server.should_exit = True
        thread.join(10)
        assert ended.is_set() and not thread.is_alive()
    finally:
        ended.set()
        thread.join(10)
        sock.close()
