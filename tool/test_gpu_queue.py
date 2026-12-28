"""The machine's GPU queue and the runner a GPU job is wrapped in (plan 15a)."""

import base64
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import types
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

import gpu_profile
import gpu_queue
import gpu_run
import native_process

pytestmark = pytest.mark.skipif(os.name != "nt", reason="the GPU queue runs on Windows only")
TOOL = Path(__file__).parent
SHELL = shutil.which("pwsh") or shutil.which("powershell")


@pytest.fixture
def queue(tmp_path, monkeypatch):
    """A queue of the test's own, with mutexes of its own, and a machine with room."""

    monkeypatch.setenv("WIKI_AGENT_GPU_HOME", str(tmp_path / "gpu"))
    free(tmp_path)
    monkeypatch.setenv("WIKI_AGENT_LOAD_FILE", str(tmp_path / "load.json"))
    return tmp_path / "gpu"


def free(tmp_path: Path, used: float = 1000) -> None:
    (tmp_path / "load.json").write_text(json.dumps({"cpu": 1.0, "ram": [4, 32], "holders": [], "gpus": [
        {"uuid": "a", "name": "A", "used": used, "total": 10240}]}), encoding="utf-8")


def sleeper() -> subprocess.Popen:
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])


def until(test, seconds: float = 30) -> None:
    deadline = time.monotonic() + seconds
    while not test():
        assert time.monotonic() < deadline, "never happened"
        time.sleep(0.05)


class Lines(list):
    def __call__(self, line: str) -> None:
        self.append(line)


def background(label: str, halt=None, lines=None, floor=True, hold: threading.Event | None = None, order=None,
               **more):
    """A holder on its own thread, holding the lease until `hold` is set; the thread and what it raised."""

    raised: list = []

    def run():
        try:
            with gpu_queue.held(label, halt=halt, say=lines if lines is not None else Lines(), floor=floor, **more):
                if order is not None:
                    order.append(label)
                if hold is not None:
                    hold.wait(60)
        except BaseException as error:  # noqa: BLE001 -- the test reads it
            raised.append(error)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread, raised


# -- The lease and the order ------------------------------------------------------------------------------------

@pytest.mark.parametrize(("repo", "waiting"), [("dub", "serve_check"), ("remote-api", "measure")])
def test_legacy_exclusive_blocks_both_directions_despite_headroom(queue, tmp_path, repo, waiting):
    (tmp_path / "load.json").write_text(json.dumps({"ram": [42.8, 64], "holders": [],
        "gpus": [{"uuid": "a", "used": 2655, "total": 10240}]}), encoding="utf-8")
    order, waits, states = [], [], []
    with gpu_queue.held("smoke", who={"repo": repo}):
        thread, raised = background(waiting, order=order, ahead=waits.append, on_state=states.append)
        until(lambda: 1 in waits and states)
        assert states[0]["reason_code"] == "serial_wait"
        assert not order
        rows = [json.loads(line) for line in (queue / "shadow.jsonl").read_text(encoding="utf-8").splitlines()]
        wait = next(row for row in rows if row["ticket"] == 2)
        assert wait["reason"] == "legacy exclusive" and wait["phase"] == waiting
        assert wait["free_ram_gb"] == pytest.approx(21.2) and wait["free_vram_mib"] == [7585]
    thread.join(30)
    assert order == [waiting] and not raised


def test_a_legacy_launcher_without_version_metadata_drains_new_grants(queue):
    release, order, lines = threading.Event(), [], Lines()
    legacy, errors = background("legacy", hold=release, order=order, version=None)
    until(lambda: (queue / "queue" / "1.who").exists())
    assert "version" not in json.loads((queue / "queue" / "1.who").read_text(encoding="utf-8"))
    newer, newer_errors = background("new", order=order, lines=lines,
                                     request=gpu_queue.Request(compute="none", cpu=0))
    until(lambda: any("protocol" in line for line in lines))
    assert order == ["legacy"]   # conservative serial compatibility until the older holder drains
    assert json.loads((queue / "queue" / "2.who").read_text(encoding="utf-8"))["version"] == gpu_queue.PROTOCOL
    release.set()
    legacy.join(30)
    newer.join(30)
    assert order == ["legacy", "new"] and not errors and not newer_errors


def test_a_version_switch_or_rollback_drains_holders_in_the_same_namespace(queue):
    names = gpu_queue.names(queue)
    release, order, lines = threading.Event(), [], Lines()
    old, first = background("v1", hold=release, order=order, version=1)
    until(lambda: (queue / "queue" / "1.who").exists())
    assert json.loads((queue / "queue" / "1.who").read_text(encoding="utf-8"))["version"] == 1
    new, second = background("v2", order=order, lines=lines, request=gpu_queue.Request(compute="none", cpu=0))
    until(lambda: any("protocol" in line for line in lines))
    assert order == ["v1"] and gpu_queue.names(queue) == names
    assert {p.name for p in queue.iterdir() if p.is_dir()} == {"grants", "queue"}   # one namespace, never two
    release.set()
    old.join(30)
    new.join(30)
    assert order == ["v1", "v2"] and not first and not second


def foreign_grant(queue: Path, n: int, version: int, process: dict) -> Path:
    """A grant record another protocol version wrote, left on disk with its place already gone."""

    grants = queue / "grants"
    grants.mkdir(parents=True, exist_ok=True)
    record = {"ticket": n, "serial": False, "floor": False, "bypasses": 0, "since": time.time(),
              "request": {"compute": "exclusive", "ram_gb": 0, "vram_gb": 0, "ram_peak_gb": 0, "vram_peak_gb": 0,
                          "cpu": 1, "keys": []},
              "holder": process, "root": None, "processes": [process], "inconclusive": False, "proof": {},
              "version": version}
    path = grants / f"{n}.json"
    path.write_text(json.dumps(record), encoding="utf-8")
    return path


def test_a_draining_protocol_holder_keeps_the_legacy_marker_until_it_leaves(queue):
    """The interlock marker stays while another protocol's grant is active: nothing starts behind its back."""

    release, lines, order = threading.Event(), Lines(), []
    old, errors = background("v1", hold=release, version=1, lines=Lines(), order=order)
    until(lambda: order == ["v1"])   # The ticket is published before the grant writes the marker.
    marker = queue / "holder"
    assert marker.exists()   # the grant wrote the legacy marker
    newer, newer_errors = background("v2", lines=lines, request=gpu_queue.Request(compute="none", cpu=0))
    until(lambda: any("protocol" in line for line in lines))
    assert marker.exists(), "the marker went while another protocol still held a grant"
    release.set()
    old.join(30)
    newer.join(30)
    assert not errors and not newer_errors


def test_an_exited_incompatible_grant_is_cleared_so_a_waiter_is_not_stalled(queue):
    """A crashed holder of another protocol settles like our own: its grant goes, and the queue moves on."""

    child = subprocess.Popen([sys.executable, "-c", "pass"])
    gone = native_process.identity(child.pid)
    child.wait(30)
    grant = foreign_grant(queue, 7, version=1, process=gone)
    halt, order, lines = threading.Event(), [], Lines()
    waiter, errors = background("owner", halt=halt, request=gpu_queue.Request(compute="none", cpu=0),
                                order=order, lines=lines)
    try:
        until(lambda: order == ["owner"], 20)
    finally:
        halt.set()
    waiter.join(30)
    assert order == ["owner"] and not errors and not grant.exists()


def test_a_grant_of_another_protocol_schema_is_settled_without_parsing_its_ticket(queue):
    """A rolled-back launcher reads only a foreign grant's exit note: its ticket and request are another's."""

    child = subprocess.Popen([sys.executable, "-c", "pass"])
    gone = native_process.identity(child.pid)
    child.wait(30)
    grants = queue / "grants"
    grants.mkdir(parents=True, exist_ok=True)
    future = grants / "7.json"
    future.write_text(json.dumps({"version": 9, "ticket": 7, "request": {"compute": "exclusive", "future": 1},
                                  "processes": [gone], "inconclusive": False}), encoding="utf-8")
    unnamed = grants / "foreign.json"
    unnamed.write_text(json.dumps({"version": 9, "processes": [gone], "inconclusive": False}), encoding="utf-8")
    halted, order, lines = threading.Event(), [], Lines()
    waiter, errors = background("owner", halt=halted, request=gpu_queue.Request(compute="none", cpu=0),
                                order=order, lines=lines)
    try:
        until(lambda: order == ["owner"], 20)
    finally:
        halted.set()
    waiter.join(30)
    assert order == ["owner"] and not errors and not future.exists() and not unnamed.exists()


def test_settling_another_protocols_grant_never_reads_its_file_again(queue, monkeypatch):
    """The snapshot carries the foreign exit note: two waiters settling it at once never race on the file."""

    child = subprocess.Popen([sys.executable, "-c", "pass"])
    gone = native_process.identity(child.pid)
    child.wait(30)
    grant = foreign_grant(queue, 7, version=1, process=gone)
    seen, real = [], gpu_queue._note

    def note(path, legacy=False):
        seen.append(Path(path).name)
        return real(path, legacy=legacy)

    monkeypatch.setattr(gpu_queue, "_note", note)
    halted, order = threading.Event(), []
    waiter, errors = background("owner", halt=halted, request=gpu_queue.Request(compute="none", cpu=0), order=order)
    try:
        until(lambda: order == ["owner"], 20)
    finally:
        halted.set()
    waiter.join(30)
    assert order == ["owner"] and not errors and grant.name not in seen


def test_a_foreign_grant_this_version_cannot_read_holds_the_queue_with_its_path(queue):
    """Unreadable is never exited: the wait names the path, and removing it lets the queue go on."""

    bad = queue / "grants" / "7.json"
    bad.parent.mkdir(parents=True, exist_ok=True)
    bad.write_text(json.dumps({"version": 9, "processes": "opaque"}), encoding="utf-8")
    halted, order, lines = threading.Event(), [], Lines()
    waiter, errors = background("owner", halt=halted, request=gpu_queue.Request(compute="none", cpu=0),
                                order=order, lines=lines)
    try:
        until(lambda: any(gpu_queue.INCONCLUSIVE in line and str(bad) in line for line in lines), 20)
        assert order == []
        bad.unlink()
        until(lambda: order == ["owner"], 20)
    finally:
        halted.set()
    waiter.join(30)
    assert order == ["owner"] and not errors


def test_queue_storage_check_leaves_the_holder_and_earlier_failures_untouched(queue):
    with gpu_queue.held("smoke") as holder:
        old = holder.grants / "previous.json.part"
        old.write_bytes(b"evidence")
        before = {p: p.read_bytes() for p in holder.grants.iterdir()}
        gpu_queue.check_storage()
        assert {p: p.read_bytes() for p in holder.grants.iterdir()} == before


def test_status_reader_closes_under_the_publication_mutex(queue):
    with gpu_queue.held("smoke") as holder:
        reading, release = threading.Event(), threading.Event()
        read = gpu_queue._read

        def pause(path):
            reading.set()
            assert release.wait(5)
            return read(path)

        with patch.object(gpu_queue, "_read", pause):
            worker = threading.Thread(target=gpu_queue.active_gpu_grant, args=(queue,))
            worker.start()
            assert reading.wait(5)
            mutex = gpu_queue.K.CreateMutexW(None, False, holder.queue_name)
            try:
                assert holder._wait([mutex], 0) is None
            finally:
                gpu_queue.K.CloseHandle(mutex)
                release.set()
                worker.join(5)
        holder.root(holder.me)
        assert gpu_queue.grant_records(queue)[0]["root"] == holder.me
        holder.ended({"clean": True})


@pytest.mark.parametrize("blocked", [False, True])
def test_suspended_root_waits_for_publication_or_rolls_back(queue, tmp_path, blocked):
    import owned_job

    ran = tmp_path / "ran"
    job = owned_job.Job()
    try:
        with gpu_queue.launched("serve_check", threading.Event()) as holder:
            with holder.note.open("rb") as reader, open(os.devnull, "wb") as output:
                if not blocked:
                    threading.Timer(0.1, reader.close).start()
                try:
                    root = job.start([sys.executable, "-B", "-S", "-c", "open('ran', 'wb').close()"],
                                     tmp_path, dict(os.environ), None, output, before_resume=holder.root)
                    assert not blocked and gpu_queue._read(holder.note)["root"] == root
                    assert job.code(root, wait_ms=10000) == 0
                finally:
                    proof = job.end(5)
                    holder.ended(proof)
    except gpu_queue.QueueError as error:
        assert blocked and "ticket" in str(error)
        assert gpu_queue._read(holder.note.with_suffix(".json.part"))["root"] == holder.root_identity
    finally:
        job.close()
    assert proof["clean"] and not proof["active"] and not proof["strays"]
    assert ran.exists() != blocked
    assert not holder.note.exists() and not holder.marker.exists()


def test_long_reader_during_cleanup_does_not_pin_a_finished_job_to_the_live_host(queue):
    from contextlib import ExitStack

    with ExitStack() as readers, pytest.raises(gpu_queue.QueueError), \
            gpu_queue.launched("smoke", threading.Event()) as holder:
        exclusive = gpu_queue.K.CreateFileW(str(holder.note), 0x80000000, 0, None, 3, 0x80, None)
        assert exclusive and exclusive != gpu_queue.BAD
        readers.callback(gpu_queue.K.CloseHandle, exclusive)
        readers.enter_context((queue / "queue" / f"{holder.counter}.who").open("rb"))
        holder.ended({"clean": True})
    assert holder.note.exists() and holder.marker.exists()
    assert not gpu_queue.active_gpu_grant()
    with gpu_queue.held("next"):
        assert not holder.note.exists()
    assert not holder.marker.exists() and not list((queue / "queue").iterdir())


@pytest.mark.parametrize("denied", [".who", ".json"])
def test_either_half_of_interrupted_promotion_is_repaired_only_towards_exclusive(queue, denied):
    with pytest.raises(gpu_queue.Refused, match="exclusive compute"), \
            gpu_queue.held("smoke", request=gpu_queue.Request(compute="none")) as holder:
        save = gpu_queue._save

        def fail(path, record):
            if path.suffix == denied:
                raise PermissionError("denied")
            save(path, record)

        with patch.object(gpu_queue, "_save", fail), pytest.raises(gpu_queue.Refused):
            holder.require_exclusive()
        tickets, grants, *_ = holder._locked(holder._snapshot)
        assert tickets[holder.counter]["request"] == grants[holder.counter]["request"]
        assert grants[holder.counter]["request"]["compute"] == "unknown"
        for path in (holder.note, queue / "queue" / f"{holder.counter}.who"):
            assert gpu_queue._read(path)["request"]["compute"] == "unknown"


def test_both_records_locked_cannot_keep_a_revoked_permission_to_overlap(queue):
    order, lines = [], Lines()
    with pytest.raises(gpu_queue.Refused, match="exclusive compute"), \
            gpu_queue.held("verified", request=gpu_queue.Request(compute="none", cpu=0)) as holder:
        assert not gpu_queue.active_gpu_grant()
        with holder.note.open("rb"), (queue / "queue" / f"{holder.counter}.who").open("rb"), \
                pytest.raises(gpu_queue.Refused):
            holder.require_exclusive()
        assert gpu_queue.active_gpu_grant()
        assert holder.ticket["request"]["compute"] == "none"
        thread, errors = background("gpu", request=gpu_queue.Request(compute="exclusive", cpu=0),
                                    order=order, lines=lines)
        until(lambda: order or any("exclusive compute" in line for line in lines))
        assert not order
        holder.require_exclusive()
        assert gpu_queue._read(holder.note)["request"]["compute"] == "unknown"
    thread.join(30)
    assert order == ["gpu"] and not errors and not gpu_queue.active_gpu_grant()


def test_a_product_failure_cannot_hide_a_failed_promotion(queue):
    with pytest.raises(gpu_queue.QueueError, match="exclusive compute"), \
            gpu_queue.launched("smoke", threading.Event(), request=gpu_queue.Request(compute="none")) as holder:
        with patch.object(gpu_queue, "_save", side_effect=PermissionError()), pytest.raises(gpu_queue.Refused):
            holder.require_exclusive()
        raise ValueError("health failed")


def test_denied_status_mutex_does_not_lose_the_session_or_authorize_app_closure(queue):
    import external_apps
    import gate_resources

    with patch.object(gpu_queue.K, "CreateMutexW", return_value=0):
        assert gpu_queue.active_gpu_grant()
        assert gate_resources.adaptive_workers({"cpu": 0, "ram": [2, 64]}) <= 2
        with patch.object(external_apps, "snapshot_apps", return_value=[
                {"app_key": "candidate", "protected": False, "pids": [1]}]), \
                patch.object(external_apps, "_force_kill") as kill:
            assert not external_apps.close_app_groups(["candidate"], force=True)["closed_pids"]
            kill.assert_not_called()


def test_a_downgraded_grant_admits_no_new_conflicting_grant(queue):
    with gpu_queue.held("verified", request=gpu_queue.Request(compute="none", cpu=0), say=Lines()) as holder:
        order = []
        beside, beside_errors = background("beside", request=gpu_queue.Request(compute="exclusive", cpu=0), order=order)
        beside.join(30)
        assert order == ["beside"] and not beside_errors   # a `compute: none` grant holds no compute device
        holder.require_exclusive()
        for path in (queue / "grants" / "1.json", queue / "queue" / "1.who"):
            assert json.loads(path.read_text(encoding="utf-8"))["request"]["compute"] == "unknown"
        lines, blocked = Lines(), []
        thread, raised = background("gpu", request=gpu_queue.Request(compute="exclusive", cpu=0), order=blocked,
                                    lines=lines)
        until(lambda: any("exclusive compute" in line for line in lines))
        assert blocked == []   # the downgraded grant now holds the compute device: no conflicting grant
    thread.join(30)
    assert blocked == ["gpu"] and not raised


def test_a_failed_queue_mutex_wait_promotes_nothing(queue):
    """A wait that failed holds no mutex: the records are left as they are and no handle is released."""

    with gpu_queue.held("verified", request=gpu_queue.Request(compute="none", cpu=0), say=Lines()) as holder:
        before = [path.read_text(encoding="utf-8") for path in (queue / "grants" / "1.json", queue / "queue" / "1.who")]
        ran = []
        with patch.object(gpu_queue.K, "WaitForMultipleObjects", return_value=gpu_queue.WAIT_FAILED), \
                patch.object(gpu_queue.K, "ReleaseMutex", side_effect=AssertionError("released an unowned mutex")):
            with pytest.raises(gpu_queue.Refused):
                holder._locked_any(lambda: ran.append(True))
        assert not ran
        assert before == [path.read_text(encoding="utf-8")
                          for path in (queue / "grants" / "1.json", queue / "queue" / "1.who")]


def test_safe_metadata_and_grant_before_ack_cancellation(queue):
    halt, pending, acknowledge = threading.Event(), threading.Event(), threading.Event()
    ran = []
    request = gpu_queue.Request(compute="exclusive", ram_peak_gb=10, vram_peak_gb=3,
                                keys=gpu_queue.conflicts(ports=[8123], roots=[queue / "secret"], caches=["secret"]))
    owner = dict(repo="project", slice="s1", build=1, mode="auto", phase="smoke", attempt=2)

    def ahead(value):
        if value is None:
            pending.set()
            assert acknowledge.wait(15)

    thread, errors = background("job --secret", halt, request=request, ahead=ahead, order=ran,
                                who={**owner, "argv": ["secret"]})
    try:
        assert pending.wait(15)
        for path in (queue / "queue" / "1.who", queue / "grants" / "1.json"):
            raw = path.read_text(encoding="utf-8")
            assert "secret" not in raw and json.loads(raw)["owner"] == owner
        halt.set()
    finally:
        acknowledge.set()
        thread.join(15)
    assert not ran and len(errors) == 1 and isinstance(errors[0], gpu_queue.Stopped)
    assert not list((queue / "grants").iterdir()) and not list((queue / "queue").iterdir())
    with gpu_queue.held("next", request=request) as holder:
        assert holder.counter == 2


def test_interprocess_disjoint_overlap_and_exclusive_fifo(queue):
    command = """
import sys
sys.path.insert(0, sys.argv[1])
import gpu_queue
with gpu_queue.held("child", request=gpu_queue.Request(compute="exclusive", cpu=0)) as holder:
    (holder.folder / "ready").touch()
    sys.stdin.readline()
"""
    child = subprocess.Popen([sys.executable, "-c", command, str(TOOL)], stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, text=True)
    order, lines = [], Lines()
    try:
        until(lambda: (queue / "ready").exists() or child.poll() is not None)
        assert child.poll() is None
        first, e1 = background("older", request=gpu_queue.Request(compute="exclusive", cpu=0), order=order, lines=lines)
        until(lambda: any("exclusive compute" in line for line in lines))
        second, e2 = background("later", request=gpu_queue.Request(cpu=0), order=order, lines=lines)
        until(lambda: any("exclusive FIFO" in line for line in lines))
        with gpu_queue.held("disjoint", request=gpu_queue.Request(compute="none")):
            assert not order and sorted(p.name for p in (queue / "grants").iterdir()) == ["1.json", "4.json"]
            assert json.loads((queue / "holder").read_text(encoding="utf-8"))["inconclusive"]
    finally:
        child.communicate(input="done\n", timeout=20)
    first.join(20)
    second.join(20)
    assert child.returncode == 0 and not e1 and not e2 and order == ["older", "later"]


@pytest.mark.parametrize(("one", "two"), [
    ({"ports": [8080]}, {"ports": [8080]}),
    ({"roots": [r"C:\Data"]}, {"roots": ["c:/data/sub"]}),
    ({"desktop": True}, {"capture": True}),
    ({"caches": ["models"]}, {"caches": ["MODELS"]}),
])
def test_shared_keys_remain_reserved_through_stop_and_teardown(queue, one, two):
    order, waits, halt = [], [], threading.Event()
    a = gpu_queue.Request(compute="none", cpu=0, keys=gpu_queue.conflicts(**one))
    b = gpu_queue.Request(compute="none", cpu=0, keys=gpu_queue.conflicts(**two))
    with gpu_queue.held("first", request=a, halt=halt) as holder:
        halt.set()
        thread, errors = background("other", request=b, order=order, ahead=waits.append)
        until(lambda: waits)
        assert order == [] and holder.note.exists()
        holder.ended({"clean": True})
    thread.join(15)
    assert order == ["other"] and not errors


@pytest.mark.parametrize(("pool", "demand"), [("RAM", {"ram_peak_gb": 15}), ("VRAM", {"vram_peak_gb": 5})])
def test_concurrent_reservations_revalidate_after_slow_sample(queue, monkeypatch, pool, demand):
    barrier = threading.Barrier(2)
    original = gpu_queue._sample
    seen, release, lines, order = set(), threading.Event(), Lines(), []

    def sample(grants):
        reading = original(grants)
        if threading.get_ident() not in seen:
            seen.add(threading.get_ident())
            assert not grants
            barrier.wait(10)   # both workers sampled an empty pool, neither holds the mutex
        return reading

    monkeypatch.setattr(gpu_queue, "_sample", sample)
    request = gpu_queue.Request(compute="none", cpu=0, **demand)
    workers = [background(str(i), request=request, order=order, lines=lines, hold=release) for i in range(2)]
    try:
        until(lambda: any(f"{pool} free" in line for line in lines))
        assert len(order) == 1 and len(list((queue / "grants").iterdir())) == 1
    finally:
        release.set()
        for thread, errors in workers:
            thread.join(15)
            assert not errors
    assert sorted(order) == ["0", "1"]


@pytest.mark.parametrize(("running", "older", "younger"), [
    ({"cpu": 2}, {"cpu": 4}, {"cpu": 1}),
    ({"ram_peak_gb": 10}, {"ram_peak_gb": 20}, {"ram_peak_gb": 1}),
    ({"ram_peak_gb": 10}, {"ram_peak_gb": 20}, {"ram_gb": 10}),
    ({"vram_peak_gb": 4}, {"vram_peak_gb": 5}, {"vram_gb": 2}),
], ids=["cpu", "ram-peak", "ram-minimum", "vram-minimum"])
@pytest.mark.parametrize("aging", [False, True], ids=["bypasses", "age"])
def test_bounded_bypass_stops_small_arrivals_but_allows_disjoint(queue, monkeypatch, running, older, younger, aging):
    monkeypatch.setattr(gpu_queue.os, "cpu_count", lambda: 4)
    if aging:
        monkeypatch.setattr(gpu_queue, "AGING", 0)

    def demand(values):
        return gpu_queue.Request(compute="none", **{"cpu": 0, **values})

    order, waits, lines = [], [], Lines()
    with gpu_queue.held("running", request=demand(running)):
        large, errors = background("large", request=demand(older), order=order, ahead=waits.append)
        until(lambda: waits)
        for count in range(0 if aging else 3):
            with gpu_queue.held("small", request=demand(younger)):
                assert not order
                ticket = json.loads((queue / "queue" / "2.who").read_text(encoding="utf-8"))
                assert ticket["bypasses"] == count + 1
        small, small_errors = background("small", request=demand(younger), order=order, lines=lines)
        until(lambda: lines or order)
        assert any("reserved for older" in line for line in lines)
        with gpu_queue.held("other", request=gpu_queue.Request(compute="exclusive", cpu=0)):
            assert order == []
    large.join(20)
    small.join(20)
    assert order == ["large", "small"] and not errors and not small_errors


def test_unreadable_legacy_holder_blocks_even_owner_and_is_never_aged_out(queue):
    queue.mkdir()
    note = queue / "holder"
    note.write_text("{", encoding="utf-8")
    os.utime(note, (1000000000, 1000000000))
    order, lines = [], Lines()
    t, errors = background("owner", floor=False, request=gpu_queue.Request(compute="none"), order=order, lines=lines)
    until(lambda: any(gpu_queue.INCONCLUSIVE in line and "holder" in line for line in lines))
    assert not order and note.read_text(encoding="utf-8") == "{"
    note.write_text(json.dumps({"inconclusive": False, "processes": [native_process.identity(os.getpid())]}),
                    encoding="utf-8")
    until(lambda: any(str(os.getpid()) in line for line in lines))
    note.unlink()
    t.join(15)
    assert order == ["owner"] and not errors


def test_inconclusive_quarantine_is_per_grant(queue):
    request = gpu_queue.Request(compute="exclusive", cpu=0)
    with gpu_queue.held("unproven", request=request, say=Lines()) as holder:
        holder.ended(gpu_queue.UNREAD)
    lines, order = Lines(), []
    t, errors = background("gpu", request=request, lines=lines, order=order)
    until(lambda: any(gpu_queue.INCONCLUSIVE in line for line in lines))
    with gpu_queue.held("other", request=gpu_queue.Request(compute="none")):
        assert holder.note.exists() and not order
    holder.note.unlink()
    t.join(15)
    assert order == ["gpu"] and not errors


def assert_waits(**options):
    with patch.object(gpu_queue.Holder, "_pause", side_effect=gpu_queue.Stopped), pytest.raises(gpu_queue.Stopped):
        with gpu_queue.held("next", **options):
            pytest.fail("unexpected grant")


def test_cpu_probe_skips_only_external_vram_pressure_and_carries_the_host_budget(queue, tmp_path, monkeypatch):
    monkeypatch.setattr(gpu_profile, "ROOT", tmp_path / "profiles")
    monkeypatch.setattr(gpu_profile, "owned", lambda roots: [{"pid": 1}])
    monkeypatch.setattr(gpu_profile, "modules", lambda pid: ["kernel32.dll"])
    monkeypatch.setattr(gpu_profile.machine, "resident_ram", lambda pid: 2 ** 30)
    monkeypatch.setattr(gpu_profile.machine, "dedicated_usage", lambda: {})
    free(tmp_path, used=9800)
    tree = tmp_path / "project"
    tree.mkdir()
    manifest = tree / "build.gradle.kts"
    manifest.write_text("implementation(a)", encoding="utf-8")

    def key(head, command="java -jar worker.jar"):
        return ("demo", "serve", gpu_profile.fingerprint(command=command, head=head, tree=str(tree)))

    declared = {"compute": "none"}
    first, second = key("one"), key("two")
    assert first != second
    for resources in ({}, {"compute": "exclusive"}, {**declared, "vram_peak_gb": 1}, {**declared, "ram_gb": 30}):
        assert_waits(request=gpu_profile.request(resources, *first))
    for cmd in ("python train.py --cuda", "run --gpu", "python -m torch.distributed.run"):
        assert_waits(request=gpu_profile.request(declared, *key("one", cmd)))
    with patch.object(gpu_queue.Holder, "_pause", side_effect=AssertionError("unexpected wait")):
        with gpu_queue.held("serve_check", request=gpu_profile.request(declared, *first)) as holder:
            assert holder.request.compute == "unknown" and not gpu_queue._limits(holder.ticket)["check_vram"]
            assert gpu_queue._conflict(holder.ticket["request"], {"compute": "exclusive"}) == "exclusive compute"
            clean = gpu_profile.Watch(*first, holder=holder)
            clean.stop(bounded=True)
        assert gpu_profile.request({}, *first).compute == "none"
        req = gpu_profile.request({}, *second)
        assert req.compute == "none" and not req.cpu_probe and req.ram_peak_gb == gpu_profile.budget(1)
        with gpu_queue.held("serve_check", request=req) as holder:
            watch = gpu_profile.Watch(*second, holder=holder)
            assert watch.profile["fingerprint"] == first[2]
            watch.stop(bounded=True)
        assert gpu_profile.verified(*second) and not gpu_profile.verified(*first)
    assert_waits(request=gpu_profile.request({"compute": "exclusive"}, *second))
    assert_waits(request=gpu_profile.request({}, "demo", "smoke", second[2]))
    assert_waits(request=gpu_profile.request({}, "other", *second[1:]))
    assert_waits(request=gpu_profile.request(declared, *key("three", "other command")))
    manifest.write_text("implementation(b)", encoding="utf-8")
    assert_waits(request=gpu_profile.request(declared, *key("three")))
    manifest.write_text("implementation(torch)", encoding="utf-8")
    assert_waits(request=gpu_profile.request(declared, "fresh", *key("three")[1:]))
    manifest.unlink()
    (tree / "node_modules").mkdir()
    (tree / "node_modules" / ".package-lock.json").write_text('{"name":"onnxruntime-node"}', encoding="utf-8")
    assert_waits(request=gpu_profile.request(declared, "fresh", *key("three")[1:]))


def test_graphics_probe_reserves_the_measured_peak_and_keeps_other_floors(queue, tmp_path, monkeypatch):
    monkeypatch.setattr(gpu_profile, "ROOT", tmp_path / "profiles")
    a, b = [("demo", "serve", gpu_profile.fingerprint(command="viewer", head=head)) for head in "ab"]
    record = {"repo": a[0], "phase": a[1], "fingerprint": a[2], "compute": "none", "ram_peak_gb": 1,
              "vram_peak_gb": 0.32, "measured": {"vram_gb": 0.056, "samples": 112}}
    gpu_profile.save(record)
    free(tmp_path, used=8500)
    for key in (a, b):
        req = gpu_profile.request({}, *key)
        assert req.compute == "unknown" and req.cpu_probe and req.vram_peak_gb == 0.32
        with patch.object(gpu_queue.Holder, "_pause", side_effect=AssertionError("unexpected wait")), \
                gpu_queue.held("serve_check", request=req) as holder:
            assert holder.ticket["graphics_probe"] and "cpu_probe" not in holder.ticket
            limits = gpu_queue._limits(holder.ticket)
            assert limits["check_vram"] and gpu_queue._conflict(holder.ticket["request"], {"compute": "exclusive"})
            found = {"ram": [4, 32], "gpus": [{"used": 8500, "total": 10240}]}
            assert "VRAM" in gpu_queue.machine.shortages(found, reserved=(0, 1.5), **limits)
            assert "VRAM" in gpu_queue.machine.shortages({**found, "gpus": None}, **limits)
            assert "RAM" in gpu_queue.machine.shortages({**found, "ram": [28, 32]}, **limits)
            assert "VRAM" in gpu_queue.machine.shortages({**found, "gpus": [{"used": 640, "total": 1024}]}, **limits)
    for demand in ({"compute": "exclusive"}, {"vram_peak_gb": 0.1}, {"ram_gb": 30}):
        assert_waits(request=gpu_profile.request(demand, *b))
    free(tmp_path, used=10000)
    states = []
    assert_waits(request=req, on_state=states.append)
    assert states[0]["reason_code"] == "low_vram"
    gpu_profile.save({**record, "vram_peak_gb": 0.5, "measured": {"vram_gb": 0.2, "samples": 1}})
    with pytest.raises(gpu_queue.QueueError):
        gpu_profile.Watch(*b, holder=Mock(request=req)).start()
    for invalid in ({"samples": 0, "vram_gb": 0.056}, {"samples": 1, "vram_gb": 0.5}, {"samples": 2}):
        gpu_profile.save({**record, "measured": invalid})
        assert not gpu_profile.request({"compute": "none"}, *b).cpu_probe


def test_compute_indicators_and_prior_revocation_always_require_normal_admission(queue, tmp_path, monkeypatch):
    monkeypatch.setattr(gpu_profile, "ROOT", tmp_path / "profiles")
    free(tmp_path, used=8500)
    clean = {"repo": "demo", "phase": "serve", "compute": "none", "ram_peak_gb": 1,
             "vram_peak_gb": 0, "measured": {"vram_gb": 0, "samples": 2}}
    for hint in ("torch", "cuda", "onnx", "onnxruntime", "DirectML", "OpenCL"):
        fp = gpu_profile.fingerprint(command=f"run --provider {hint}", head="a")
        gpu_profile.save({**clean, "fingerprint": fp})
        assert_waits(request=gpu_profile.request({"compute": "none"}, "demo", "serve", fp))
    gpu_profile.mismatch("demo", "serve", fp, "OpenCL.dll")
    changed = gpu_profile.fingerprint(command="viewer", head="b")
    gpu_profile.save({**clean, "fingerprint": changed})
    assert_waits(request=gpu_profile.request({}, "demo", "serve", changed))


@pytest.fixture
def sampled_profile(tmp_path, monkeypatch):
    state = {"pdh": {}, "modules": ([], False), "ram": 2**30}
    monkeypatch.setattr(gpu_profile, "ROOT", tmp_path / "profiles")
    monkeypatch.setattr(gpu_profile, "owned", lambda roots: [{"pid": 7}])
    monkeypatch.setattr(gpu_profile, "loaded", lambda tree: state["modules"])
    monkeypatch.setattr(gpu_profile.machine, "resident_ram", lambda pid: state["ram"])
    monkeypatch.setattr(gpu_profile.machine, "dedicated_usage", lambda: state["pdh"])
    key = "demo", "measure.core", gpu_profile.fingerprint(command="viewer", head="a")
    assert gpu_profile.Watch(*key).stop(bounded=True)
    return key, state


@pytest.mark.parametrize("compute", ["exclusive", "unknown"])
def test_rebuilt_app_shares_only_with_zero_vram_and_unchanged_runtime(queue, tmp_path, monkeypatch, sampled_profile, compute):
    _, state = sampled_profile
    monkeypatch.setattr(gpu_queue.machine, "cpu_slots", lambda: 4)
    tree = tmp_path / "viewer"
    tree.mkdir()
    exe, lock = tree / "app.exe", tree / "Cargo.lock"
    exe.write_bytes(b"MZ1")
    lock.write_text("graphics", encoding="utf-8")
    plan = {"app": {"run": {"program": exe.name}}}

    def key(head):
        return "demo", "serve", gpu_profile.product(plan, head, tree=str(tree))

    old = key("a")
    gpu_profile.Watch(*old).stop(bounded=True)
    owner = Mock(request=gpu_profile.request({}, *old, owner=True))
    exe.write_bytes(b"MZ-rebuilt")
    new = key("b")
    keys = gpu_queue.conflicts(ports=[9000], roots=[tree])
    req = gpu_profile.request({"cpu_slots": 2}, *new, keys=keys)
    assert req == gpu_queue.Request(compute="none", cpu=2, ram_peak_gb=gpu_profile.budget(1), keys=keys)
    assert not gpu_profile.verified(*new)
    active = gpu_queue.Request(compute=compute, cpu=2, ram_peak_gb=4, keys=gpu_queue.conflicts(ports=[9001], desktop=True))
    with gpu_queue.held("other", request=active):
        states, lines = [], Lines()
        with patch.object(gpu_queue.Holder, "_pause", side_effect=AssertionError("unexpected wait")), \
                gpu_queue.held("serve_check", request=req, on_state=states.append, say=lines) as holder, \
                gpu_profile.watch(*new, holder=holder) as watch:
            assert len(list((queue / "grants").glob("*.json"))) == 2
            assert watch.profile["fingerprint"] == old[2]
            watch.bounded = True
        assert not lines and [s["phase"] for s in states] == ["executing", "closing"]
        refreshed = gpu_profile.verified(*new)
        assert refreshed and not gpu_profile.verified(*old)
        with pytest.raises(gpu_queue.QueueError), gpu_profile.watch(*old, holder=owner, owner=True):
            pytest.fail("the owner lost the exact build's approval while waiting")
        owner.require_exclusive.assert_called_once_with()

        later = key("c")
        gpu_profile.save({**refreshed, "ram_peak_gb": req.ram_peak_gb + 1})
        with pytest.raises(gpu_queue.QueueError):
            gpu_profile.Watch(*later, holder=Mock(request=req)).start()
        for demand, tags, reason in [({"cpu_slots": 3}, (), "low_cpu"), ({"ram_gb": 25}, (), "low_ram"),
                                     ({}, ("desktop",), "shared_desktop"), ({}, ("port:9001",), "shared_port")]:
            states = []
            assert_waits(request=gpu_profile.request(demand, *later, keys=tags), on_state=states.append)
            assert states[0]["reason_code"] == reason
        assert_waits(request=gpu_profile.request({}, *later, owner=True))
        assert_waits(request=gpu_profile.request({"compute": "exclusive"}, *later))
        assert_waits(request=gpu_profile.request({"vram_peak_gb": 0.5}, *later))
        assert_waits(request=gpu_profile.request({"compute": "none"}, "fresh", *later[1:]))
        for content in ("new dependency", "torch"):
            lock.write_text(content, encoding="utf-8")
            assert_waits(request=gpu_profile.request({}, *key("c")))
        lock.write_text("graphics", encoding="utf-8")
        state["pdh"] = {7: 1}  # Even sub-MiB graphics allocations must not round down to a CPU-only approval.
        gpu_profile.Watch("demo", "dev_ui", new[2]).stop(bounded=True)
        graphics = gpu_profile.request({}, "demo", "dev_ui", later[2])
        assert graphics.cpu_probe and graphics.vram_peak_gb > 0
        assert_waits(request=graphics)
        with gpu_queue.held("measure", request=gpu_profile.request({}, *later)) as holder:
            gpu_profile.Watch(*later, holder=holder)._sample()
            assert holder.request.compute == "unknown"
        assert gpu_profile.path(*later).with_suffix(".revoked").exists()
        assert gpu_profile.load(*later)["mismatch"]["observed"]["vram_gb"] == 1 / 2 ** 30
        assert_waits(request=gpu_profile.request({}, *key("d")))


@pytest.mark.parametrize(("source", "missing"), [("pdh", None), ("modules", ([], True))])
def test_one_miss_preserves_approval_but_consecutive_misses_revoke(sampled_profile, source, missing):
    key, state = sampled_profile
    holder = Mock(request=gpu_profile.request({}, *key))
    watch = gpu_profile.Watch(*key, holder=holder)
    good = state[source]
    for _ in range(103):
        watch._sample()
    state[source] = missing
    watch._sample()
    state[source] = good
    watch._sample()
    assert gpu_profile.verified(*key) and not watch.downgraded
    state[source] = missing
    watch._sample()
    assert gpu_profile.verified(*key)
    watch._sample()
    holder.require_exclusive.assert_called_once_with()
    assert not gpu_profile.verified(*key)
    reason = json.loads((gpu_profile.ROOT / gpu_profile.MISMATCHES).read_text(encoding="utf-8"))["reason"]
    assert ("GPU memory" if source == "pdh" else "module list") in reason


@pytest.mark.parametrize("readings", [(None, None), ({}, None, {})])
def test_unreadable_ticks_never_create_a_new_approval(sampled_profile, readings):
    key, state = sampled_profile
    cold = "cold", *key[1:]
    watch = gpu_profile.Watch(*cold)
    for reading in readings:
        state["pdh"] = reading
        watch._sample()
    assert watch.stop(bounded=True) is None and not gpu_profile.verified(*cold)


def test_unreadable_modules_cannot_hide_a_cuda_child(monkeypatch):
    monkeypatch.setattr(gpu_profile, "cuda_environment", lambda exe: True)
    monkeypatch.setattr(gpu_profile, "modules", lambda pid: None)
    monkeypatch.setattr(native_process, "identity", lambda pid: None)
    found, _ = gpu_profile.loaded([{"pid": 7, "exe": "python.exe"}])
    assert found == ["child Python CUDA environment (python.exe)"]


@pytest.mark.parametrize(("changes", "reason"), [
    ({"pdh": None, "modules": (["DirectML.dll"], False)}, "DirectML.dll"),
    ({"pdh": None, "ram": 3 * 2**30}, "GiB RAM"),
    ({"pdh": {7: 2**20}, "modules": ([], True)}, "GiB GPU memory"),
])
def test_missed_read_never_delays_a_real_violation(sampled_profile, changes, reason):
    key, state = sampled_profile
    holder = Mock(request=gpu_profile.request({}, *key))
    state.update(changes)
    gpu_profile.Watch(*key, holder=holder)._sample()
    holder.require_exclusive.assert_called_once_with()
    assert reason in gpu_profile.load(*key)["mismatch"]["reason"]


@pytest.mark.parametrize("command", ["viewer", "rebuilt"])
def test_clean_exclusive_run_recovers_only_after_confirmation_and_publication(queue, tmp_path, sampled_profile, command):
    old, _ = sampled_profile
    gpu_profile.mismatch(*old, "GPU memory of the owned process tree could not be read")
    key = *old[:2], gpu_profile.fingerprint(command=command, head="a")
    marker = gpu_profile.path(*old).with_suffix(".revoked")
    legacy = marker.with_name("old.revoked")
    legacy.touch()
    req = gpu_profile.request({}, *key)
    assert req.compute == "unknown" and not req.cpu_probe
    assert gpu_profile.requires_floor(req, key[0], "serve", key[1])
    with pytest.raises(gpu_queue.QueueError):
        gpu_profile.Watch(*key, holder=Mock(request=req, use_floor=False)).start()
    free(tmp_path, used=8500)
    assert_waits(request=req)
    free(tmp_path)
    with gpu_queue.held("measure", request=req) as holder:
        watch = gpu_profile.Watch(*key, holder=holder)
        watch.deferred = True
        watch.stop(bounded=True)
        assert watch.pending and marker.exists() and not gpu_profile.verified(*key)
        publish = gpu_profile.swap

        def checked(part, target):
            publish(part, target)
            assert marker.exists() and not gpu_profile.verified(*key)

        with patch.object(gpu_profile, "swap", checked):
            assert watch.confirm()
    assert not marker.exists() and not legacy.exists() and gpu_profile.request({}, *key).compute == "none"
    assert not gpu_profile.requires_floor(req, key[0], "serve", key[1])
    assert (gpu_profile.ROOT / gpu_profile.MISMATCHES).is_file()


@pytest.mark.parametrize("case", ["no_floor", "exclusive", "unbounded", "drop", "gap", "unreadable",
                                  "compute", "write_failure", "newer_mismatch"])
def test_incomplete_or_superseded_recovery_keeps_the_revocation(sampled_profile, case):
    key, state = sampled_profile
    gpu_profile.mismatch(*key, "GPU memory of the owned process tree could not be read")
    marker = gpu_profile.path(*key).with_suffix(".revoked")
    stamp = marker.stat().st_mtime_ns
    resources = {"compute": "exclusive"} if case == "exclusive" else {}
    holder = Mock(request=gpu_profile.request(resources, *key), use_floor=case != "no_floor")
    watch = gpu_profile.Watch(*key, holder=holder, resources=resources)
    watch.deferred = True
    if case in ("gap", "unreadable"):
        state["pdh"] = None
        watch._sample()
        if case == "gap":
            state["pdh"] = {}
    if case == "compute":
        state["modules"] = (["OpenCL.dll"], False)
        watch._sample()
        holder.require_exclusive.assert_called_once_with()
        assert "OpenCL.dll" in gpu_profile.load(*key)["mismatch"]["reason"]
    watch.stop(bounded=case != "unbounded")
    if case == "drop":
        watch.drop()
    if case == "newer_mismatch":
        gpu_profile.mismatch(*key, "compute runtime loaded: nvcuda.dll")
        os.utime(marker, ns=(stamp, stamp))
    if case == "write_failure":
        with patch.object(gpu_profile, "swap", side_effect=PermissionError()), pytest.raises(gpu_queue.QueueError):
            watch.confirm()
    else:
        assert watch.confirm() is None
    assert marker.exists()
    assert gpu_profile.request({}, *key).compute == "unknown"


def test_an_external_python_tool_with_a_cuda_package_needs_the_floor(tmp_path, monkeypatch):
    monkeypatch.setattr(gpu_profile, "ROOT", tmp_path / "profiles")
    python = tmp_path / "runtime" / "python.exe"
    python.parent.mkdir()
    python.touch()

    def probe():
        fp = gpu_profile.fingerprint(command="run", head="a", tools=[python])
        return gpu_profile.request({"compute": "none"}, "demo", "serve", fp).cpu_probe

    assert probe()
    (python.parent / "Lib" / "site-packages" / "nvidia").mkdir(parents=True)
    assert not probe()


@pytest.mark.parametrize("head", ["a", "b"])
def test_a_mismatch_while_queued_blocks_a_stale_approval(tmp_path, monkeypatch, head):
    monkeypatch.setattr(gpu_profile, "ROOT", tmp_path / "profiles")
    original = gpu_profile.fingerprint(command="run", head="a")
    gpu_profile.save({"repo": "demo", "phase": "serve", "fingerprint": original, "compute": "none",
                      "ram_peak_gb": 1, "vram_peak_gb": 0, "measured": {"samples": 1, "vram_gb": 0}})
    key = "demo", "serve", gpu_profile.fingerprint(command="run", head=head)
    holder = Mock(request=gpu_profile.request({}, *key))
    assert holder.request.compute == "none" and not holder.request.cpu_probe
    gpu_profile.mismatch("demo", "serve", original, "nvcuda.dll")
    with pytest.raises(gpu_queue.QueueError), gpu_profile.watch(*key, holder=holder):
        pytest.fail("a revoked approval launched the process")
    holder.require_exclusive.assert_called_once_with()


@pytest.mark.parametrize("change", ["nvcuda64.dll", "cudart64_12.dll", "cublasLt64_12.dll",
                                    "onnxruntime_providers_cuda.dll", "DirectML.dll", "OpenCL.dll", "RAM", "VRAM"])
def test_new_head_downgrades_immediately_and_revocation_follows_the_runtime(tmp_path, monkeypatch, change):
    monkeypatch.setattr(gpu_profile, "ROOT", tmp_path / "profiles")
    monkeypatch.setattr(gpu_profile, "owned", lambda roots: [{"pid": 1}])
    monkeypatch.setattr(gpu_profile, "modules", lambda pid: ["kernel32.dll"])
    monkeypatch.setattr(gpu_profile.machine, "resident_ram", lambda pid: 2 ** 30)
    monkeypatch.setattr(gpu_profile.machine, "dedicated_usage", lambda: {})
    a, b, c = [("demo", "smoke", gpu_profile.fingerprint(command="serve", head=h)) for h in "abc"]
    gpu_profile.Watch(*a).stop(bounded=True)
    holder = Mock(request=gpu_profile.request({}, *b))
    assert holder.request.compute == "none" and not holder.request.cpu_probe
    watch = gpu_profile.Watch(*b, holder=holder)
    if change == "RAM":
        monkeypatch.setattr(gpu_profile.machine, "resident_ram", lambda pid: 3 * 2 ** 30)
    elif change == "VRAM":
        monkeypatch.setattr(gpu_profile.machine, "dedicated_usage", lambda: {1: 1})
    else:
        monkeypatch.setattr(gpu_profile, "modules", lambda pid: [change])
    watch._sample()
    holder.require_exclusive.assert_called_once_with()
    assert gpu_profile.load(*b)["mismatch"]["reason"]
    assert gpu_profile.Watch(*c).unknown
    for key in (a, b, c):
        req = gpu_profile.request({"compute": "none"}, *key)
        assert req.compute == "unknown" and not req.cpu_probe


@pytest.mark.parametrize(("used", "floor"), [(2560, True), (9800, True), (9800, False), (None, True), (None, False)])
def test_cpu_only_work_ignores_gpu_pressure_but_keeps_ram_checks(queue, tmp_path, used, floor):
    gpu = gpu_queue.Request(compute="exclusive", cpu=0, vram_peak_gb=6)
    with gpu_queue.held("active", request=gpu):
        if used is None:
            (tmp_path / "load.json").write_text('{"ram":[4,32],"gpus":null}', encoding="utf-8")
        else:
            free(tmp_path, used=used)
        with patch.object(gpu_queue.Holder, "_pause", side_effect=AssertionError("unexpected wait")):
            with gpu_queue.held("cpu", floor=floor, request=gpu_queue.Request(compute="none", ram_peak_gb=2)):
                assert len(list((queue / "grants").glob("*.json"))) == 2
        for demand in ({"ram_gb": 30}, {"vram_gb": 2}, {"vram_peak_gb": 2}):
            assert_waits(floor=floor, request=gpu_queue.Request(compute="none", **demand))


@pytest.mark.parametrize("resource", ["cpu", "ram_peak_gb", "vram_peak_gb"])
def test_quarantined_capacity_cannot_make_a_waiter_feasible(queue, monkeypatch, resource):
    monkeypatch.setattr(gpu_queue.machine, "cpu_slots", lambda: 8)
    monkeypatch.setattr(gpu_queue, "AGING", 0)
    blocked = gpu_queue.Request(compute="exclusive", cpu=4, ram_peak_gb=15, vram_peak_gb=5)
    with gpu_queue.held("unproven", request=blocked, say=Lines()) as holder:
        holder.ended(gpu_queue.UNREAD)
    amount = {"cpu": 6, "ram_peak_gb": 20, "vram_peak_gb": 4}[resource]
    halt, waits, order = threading.Event(), [], []
    older = gpu_queue.Request(compute="none", **{resource: amount})
    thread, errors = background("older", request=older, halt=halt, ahead=waits.append, order=order)
    try:
        until(lambda: waits)
        small = gpu_queue.Request(compute="none", ram_peak_gb=1, vram_peak_gb=1)
        with gpu_queue.held("small", request=small, ahead=lambda reason: pytest.fail(reason) if reason else None):
            assert holder.note.exists() and not order
            assert json.loads((queue / "queue" / "2.who").read_text(encoding="utf-8"))["bypasses"] == 0
    finally:
        halt.set()
        thread.join(15)
    assert isinstance(errors[0], gpu_queue.Stopped)


@pytest.mark.parametrize(("proof", "blind"), [
    (None, True),
    (gpu_queue.UNREAD, True),
    ({"clean": False, "joined": "unreadable"}, True),
    ({"clean": False, "terminated": True, "total": 2, "joined": 1, "unnamed": 0, "members": []}, False),
], ids=["absent", "unread", "malformed", "gap"])
def test_empty_final_members_preserve_live_root(queue, proof, blind):
    child = sleeper()
    try:
        root = native_process.identity(child.pid)
        with gpu_queue.held("running", say=Lines()) as holder:
            holder.root(root)
            if proof is not None:
                holder.ended(proof)
        note = json.loads(holder.note.read_text(encoding="utf-8"))
        assert note["processes"] == [root]
        assert note["inconclusive"] is blind
        assert_waits()
    finally:
        child.kill()
        child.wait(15)
    if blind:
        assert_waits()
    else:
        with gpu_queue.held("next"):
            assert not holder.note.exists()


def test_no_reservation_behind_unrelated_external_blocker(queue, tmp_path, monkeypatch):
    monkeypatch.setattr(gpu_queue, "AGING", 0)
    free(tmp_path, used=9800)
    halt, lines, order = threading.Event(), Lines(), []
    with gpu_queue.held("active", request=gpu_queue.Request(compute="none", cpu=0, ram_peak_gb=10)):
        large = gpu_queue.Request(compute="exclusive", ram_peak_gb=20, cpu=0)
        t, errors = background("large", request=large, halt=halt, lines=lines, order=order)
        try:
            until(lambda: any("VRAM free" in line for line in lines))
            with gpu_queue.held("other", request=gpu_queue.Request(compute="none", ram_peak_gb=1)):
                assert not order
        finally:
            halt.set()
            t.join(15)
    assert isinstance(errors[0], gpu_queue.Stopped)


def test_owner_skips_default_floors_but_cannot_spend_an_active_peak(queue):
    order, lines = [], Lines()
    with gpu_queue.held("active", request=gpu_queue.Request(compute="none", cpu=0, ram_peak_gb=15)):
        owner = gpu_queue.Request(compute="none", cpu=0, ram_gb=14)
        t, errors = background("owner", floor=False, request=owner, lines=lines, order=order)
        until(lambda: any("needs 14 GB" in line for line in lines))
        assert not order
    t.join(15)
    assert order == ["owner"] and not errors


def test_impossible_peaks_and_cpu_are_refused_even_behind_a_live_job(queue):
    with gpu_queue.held("running") as holder, patch.object(gpu_queue.Holder, "_pause", side_effect=AssertionError):
        for demand in ({"cpu": (os.cpu_count() or 1) + 1}, {"ram_peak_gb": 28}, {"vram_peak_gb": 9}):
            with pytest.raises(gpu_queue.Refused):
                with gpu_queue.held("invalid", request=gpu_queue.Request(**demand)):
                    pytest.fail("impossible request granted")
            assert list((queue / "grants").iterdir()) == [holder.note]
            assert len(list((queue / "queue").glob("*.who"))) == 1


def test_only_verified_root_residency_reduces_remaining_peak(queue, monkeypatch):
    root = native_process.identity(os.getpid())
    pid = root["pid"]
    grants = {1: {"root": root, "inconclusive": False, "request": {"ram_peak_gb": 6, "vram_peak_gb": 4}}}
    found = {"gpus": [{"uuid": "a", "used": 4096}], "holders": [{"gpu": "a", "pid": pid}]}
    monkeypatch.delenv("WIKI_AGENT_LOAD_FILE")
    monkeypatch.setattr(gpu_queue.machine, "sample", lambda fresh: found)
    monkeypatch.setattr(gpu_queue.machine, "resident_ram", lambda pid: 3 * 2**30)
    monkeypatch.setattr(gpu_queue.machine, "dedicated_usage", lambda: None)
    assert gpu_queue._sample(grants)[1] == [3, 4]
    monkeypatch.setattr(gpu_queue.machine, "dedicated_usage", lambda: {pid: 2**31})
    assert gpu_queue._sample(grants)[1] == [3, 2]
    found["holders"] = None
    assert gpu_queue._sample(grants)[1] == [3, 4]
    found["holders"] = [{"gpu": "a", "pid": pid}]
    grants[1]["root"] = {**root, "created": root["created"] - 1}
    assert gpu_queue._sample(grants)[1] == [6, 4]
    grants[1]["root"] = {**root, "exe": "other.exe"}
    assert gpu_queue._sample(grants)[1] == [6, 4]


def test_corrupt_grant_quarantines_the_queue_and_counter_survives_reset(queue):
    grants = queue / "grants"
    grants.mkdir(parents=True)
    bad = grants / "19.json"
    bad.write_text("{}", encoding="utf-8")
    lines, order = Lines(), []
    thread, errors = background("owner", floor=False, lines=lines, order=order)
    until(lambda: any(str(bad) in line for line in lines))
    assert order == [] and (queue / "queue" / "20").exists()
    bad.unlink()
    thread.join(15)
    assert order == ["owner"] and not errors


def test_legacy_mutex_prevents_commit_until_released(queue):
    mutex = gpu_queue.K.CreateMutexW(None, True, gpu_queue.names(queue)[0])
    assert mutex
    order, waits = [], []
    try:
        t, errors = background("other", request=gpu_queue.Request(compute="none"), order=order, ahead=waits.append)
        until(lambda: waits)
        assert not order and not list((queue / "grants").iterdir())
    finally:
        gpu_queue.K.ReleaseMutex(mutex)
        gpu_queue.K.CloseHandle(mutex)
    t.join(15)
    assert order == ["other"] and not errors


def test_the_lease_is_exclusive_under_racing_takers(queue):
    inside, most, lock = [0], [0], threading.Lock()

    def job(holder):
        with lock:
            inside[0] += 1
            most[0] = max(most[0], inside[0])
        time.sleep(0.02)
        with lock:
            inside[0] -= 1

    threads = []
    for i in range(8):
        raised: list = []

        def run(raised=raised):
            try:
                with gpu_queue.held(f"t{i}", say=Lines()) as holder:
                    job(holder)
            except BaseException as error:  # noqa: BLE001
                raised.append(error)
        threads.append((threading.Thread(target=run), raised))
    for t, _ in threads:
        t.start()
    for t, raised in threads:
        t.join(60)
        assert not t.is_alive()
        if raised:
            raise raised[0]
    assert most[0] == 1 and not list((queue / "queue").iterdir()) and not (queue / "holder").exists()


def test_a_stopped_holder_removes_its_place_under_the_queue_mutex(queue, monkeypatch):
    halt = threading.Event()
    holder = gpu_queue.Holder("leaving", halt=halt)
    place = queue / "queue" / str(holder.take())
    who = place.with_suffix(".who")
    contenders = []
    unlink = Path.unlink

    def try_scan():
        reader = gpu_queue.Holder("scanner")
        mutex = gpu_queue.K.CreateMutexW(None, False, reader.queue_name)
        try:
            result = reader._wait([mutex], 0)
            contenders.append(result)
            if result == 0:
                gpu_queue.K.ReleaseMutex(mutex)
        finally:
            gpu_queue.K.CloseHandle(mutex)

    def checked_unlink(path, *args, **kwargs):
        if path == who:
            scanner = threading.Thread(target=try_scan)
            scanner.start()
            scanner.join(30)
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", checked_unlink)
    halt.set()
    holder.drop()
    assert contenders == [None] and not who.exists() and not place.exists()


def test_places_go_in_counter_order_and_a_paused_taker_keeps_its_turn(queue):
    order, first = [], threading.Event()
    a, _ = background("a", hold=first, order=order)
    until(lambda: order == ["a"])
    paused, go = threading.Event(), threading.Event()
    real = gpu_queue.Holder._locked

    def slow(self, step, **kwargs):   # the taker of place 2 stops inside the queue mutex, before its file exists
        if self.label == "b" and step.__name__ == "taken":
            def step_after(step=step):
                paused.set()
                go.wait(30)
                return step()
            return real(self, step_after)
        return real(self, step, **kwargs)

    gpu_queue.Holder._locked = slow
    try:
        b, _ = background("b", order=order)
        paused.wait(30)
        c, _ = background("c", order=order)   # its counter waits on the mutex: it can only be 3
        time.sleep(0.3)
        go.set()
        until(lambda: sorted(p.name for p in (queue / "queue").iterdir() if p.name.isdigit()) == ["1", "2", "3"])
    finally:
        gpu_queue.Holder._locked = real
    first.set()
    for t in (a, b, c):
        t.join(30)
    assert order == ["a", "b", "c"]


def test_a_stale_place_is_removed_and_an_unreadable_one_stops_the_queue(queue):
    (queue / "queue").mkdir(parents=True)
    (queue / "next").write_text("3", encoding="utf-8")
    (queue / "queue" / "1").write_text("", encoding="utf-8")   # opens: no one holds it
    (queue / "queue" / "1.who").write_text("{}", encoding="utf-8")
    (queue / "queue" / "2.who").write_text("{}", encoding="utf-8")   # its place is gone
    with gpu_queue.held("x", say=Lines()) as holder:
        assert holder.counter == 4
    assert not list((queue / "queue").iterdir())
    (queue / "queue" / "4").mkdir()   # a place Windows will not open: never decided by guessing
    halt, lines = threading.Event(), Lines()
    t, raised = background("y", halt=halt, lines=lines)
    until(lambda: any("GPU queue stopped" in line for line in lines))
    halt.set()
    t.join(30)
    assert isinstance(raised[0], gpu_queue.Stopped)
    (queue / "queue" / "4").rmdir()
    with gpu_queue.held("z", say=Lines()):
        pass


def test_ram_reservation_waits_even_above_the_percentage_floor(queue, tmp_path):
    lines, order = Lines(), []
    t, raised = background("reserved", lines=lines, order=order, ram_gb=30)
    until(lambda: any("needs 30 GB" in line for line in lines))
    assert order == []
    (tmp_path / "load.json").write_text('{"ram":[2,32]}', encoding="utf-8")
    t.join(30)
    assert order == ["reserved"] and not raised


def test_explicit_only_floor_and_impossible_requests_release_the_lease(queue, tmp_path):
    (tmp_path / "load.json").write_text(json.dumps({"ram": [29, 32], "gpus": [
        {"total": 10240, "used": 10000}]}), encoding="utf-8")
    with patch.object(gpu_queue.Holder, "_pause", side_effect=AssertionError("unexpected wait")):
        for limits in ({"ram_gb": 32}, {"ram_gb": 33}, {"vram_gb": 10}):
            with pytest.raises(gpu_queue.Refused, match="RAM request"):
                with gpu_queue.held("impossible", floor=False, **limits):
                    pytest.fail("impossible reservation admitted")
        with gpu_queue.held("explicit", floor=False, ram_gb=3):
            pass


def test_the_floor_holds_the_head_until_there_is_room(queue, tmp_path):
    free(tmp_path, used=9800)
    lines, order = Lines(), []
    t, raised = background("x", lines=lines, order=order)
    until(lambda: any("waits for free memory" in line for line in lines))
    assert order == []
    free(tmp_path)
    t.join(30)
    assert order == ["x"] and not raised
    free(tmp_path, used=9800)
    with gpu_queue.held("owner", floor=False, say=Lines()):   # the owner's round skips it
        pass


def test_the_servers_launch_waits_in_line_and_stops_there(queue):
    first = threading.Event()
    a, _ = background("agent job", hold=first)
    until(lambda: (queue / "holder").exists())
    counts, halt = [], threading.Event()
    done: list = []

    def launch():
        try:
            with gpu_queue.launched("measure 1", halt, ahead=counts.append):
                done.append("ran")
        except ValueError as error:
            done.append(str(error))

    t = threading.Thread(target=launch)
    t.start()
    until(lambda: 1 in counts)
    halt.set()
    t.join(30)
    assert done == ["사람이 멈췄다"]
    halt.clear()
    t = threading.Thread(target=launch)
    t.start()
    until(lambda: counts.count(1) >= 2)
    first.set()
    t.join(30)
    a.join(30)
    assert done[-1] == "ran" and counts[-1] is None   # the card's wait goes once the launch may go


# -- The holder note ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize("held", [False, True])
def test_a_note_left_by_an_unproven_end_holds_the_next_holder(queue, held):
    proc = sleeper()
    try:
        member = native_process.identity(proc.pid)
        with gpu_queue.held("server", say=Lines()) as holder:   # a server holder whose job did not end cleanly
            holder.root(member)
            holder.ended({"clean": False, "terminated": True, "total": 1, "joined": 1, "members": [member],
                          **({"held_members": [member], "held_left": 1} if held else {})})
        note = json.loads(holder.note.read_text(encoding="utf-8"))
        assert note["processes"] == [member] and note["inconclusive"] is False
        lines, order, waits = Lines(), [], []
        t, _ = background("next", lines=lines, order=order, ahead=waits.append)
        until(lambda: any(f"{proc.pid}" in line for line in lines))
        assert order == []
        proc.kill()
        t.join(30)
        assert order == ["next"] and not (queue / "holder").exists()
        # the card's wait at the head names the processes, and goes only when the launch may go
        assert any(isinstance(w, str) and str(proc.pid) in w for w in waits) and waits[-1] is None
    finally:
        proc.kill()


def test_a_held_process_that_exited_before_finish_releases_only_a_fully_tracked_job(queue):
    proc = sleeper()
    try:
        member = native_process.identity(proc.pid)
        proof = {"clean": False, "terminated": True, "total": 1, "joined": 1, "members": [member],
                 "held_left": 1, "held_members": [member]}
        with gpu_queue.held("server", say=Lines()) as holder:
            holder.ended(proof)
            proc.kill()
            proc.wait(10)
        assert not (queue / "holder").exists()
        assert gpu_queue.unproven(proof, [{**member, "parent": -1}])[1] is False
        assert gpu_queue.unproven(proof, [{**member, "created": 1}])[1] is True
        for missing in ({"held_members": []}, {"held_members": None}, {"held_left": 2}, {"terminated": False},
                        {"port_error": 5}, {"strays": 1}, {"total": 0}, {"total": None}):
            assert gpu_queue.unproven({**proof, **missing}, [member])[1] is True
        assert gpu_queue.unproven(proof, [])[1] is True
    finally:
        proc.kill()


def test_a_holder_stopped_while_it_waits_on_an_earlier_note_leaves_that_note(queue):
    proc = sleeper()
    try:
        member = native_process.identity(proc.pid)
        with gpu_queue.held("server", say=Lines()) as holder:
            holder.root(member)
            holder.ended({"clean": False, "terminated": True, "total": 1, "joined": 1, "members": [member]})
        note = holder.note.read_text(encoding="utf-8")
        lines, halt = Lines(), threading.Event()
        t, raised = background("next", halt=halt, lines=lines)
        until(lambda: any(f"{proc.pid}" in line for line in lines))
        halt.set()
        t.join(30)
        assert isinstance(raised[0], gpu_queue.Stopped)
        assert holder.note.read_text(encoding="utf-8") == note   # still the earlier holder's, unresolved
    finally:
        proc.kill()


def test_a_member_is_gone_only_when_its_exit_is_proven(queue, monkeypatch):
    proc = sleeper()
    try:
        member = native_process.identity(proc.pid)
        assert not gpu_queue.gone(member)
        assert gpu_queue.gone({**member, "created": member["created"] + 1})   # the pid is another process's now
        real = native_process._kernel

        def unopenable():
            k, w = real()
            return types.SimpleNamespace(OpenProcess=lambda *a: 0, CloseHandle=k.CloseHandle), w
        with monkeypatch.context() as m:
            m.setattr(native_process, "_kernel", unopenable)
            m.setattr(native_process.ctypes, "get_last_error", lambda: 5)   # ERROR_ACCESS_DENIED: still unresolved
            assert not gpu_queue.gone(member)
            m.setattr(native_process.ctypes, "get_last_error", lambda: 87)   # no process has the pid
            assert gpu_queue.gone(member)
    finally:
        proc.kill()
    proc.wait(30)
    assert gpu_queue.gone(member)


def test_a_place_anyone_can_see_already_has_its_stop_event_and_its_session(queue, monkeypatch):
    seen, real = [], gpu_queue.K.CreateFileW

    def creating(path, *rest):   # the moment the place file appears
        counter = int(Path(path).name)
        event = gpu_queue.K.OpenEventW(0x0002, False, gpu_queue.stop_event(counter))
        seen.append((bool(event), Path(path).with_name(f"{counter}.who").exists()))
        if event:
            gpu_queue.K.CloseHandle(event)
        return real(path, *rest)
    monkeypatch.setattr(gpu_queue.K, "CreateFileW", creating)
    holder = gpu_queue.Holder("job", say=Lines())
    try:
        holder.take()
    finally:
        holder.finish()
    assert seen == [(True, True)]


def test_a_lost_counter_never_hands_out_a_live_places_number(queue):
    hold = threading.Event()
    a, _ = background("first", hold=hold)
    until(lambda: (queue / "holder").exists())
    who = (queue / "queue" / "1.who").read_text(encoding="utf-8")
    (queue / "next").unlink()
    holder = gpu_queue.Holder("second", say=Lines())
    try:
        assert holder.take() == 2
    finally:
        holder.finish()
    assert (queue / "queue" / "1.who").read_text(encoding="utf-8") == who   # the first place can still be stopped
    hold.set()
    a.join(30)


def test_a_stop_that_cannot_signal_a_live_place_says_so_at_once(queue, monkeypatch):
    me = native_process.identity(os.getpid())
    hold = threading.Event()
    a, raised = background("job", hold=hold, who={"session": me})
    until(lambda: (queue / "holder").exists())
    try:
        for failing in ("OpenEventW", "SetEvent"):
            with monkeypatch.context() as m:
                m.setattr(gpu_queue.K, failing, lambda *args: 0)
                lines, started = Lines(), time.monotonic()
                assert gpu_queue.stop(1, me, lines) == 4 and time.monotonic() - started < 5
                assert "not stopped" in lines[-1], failing
        assert a.is_alive()
    finally:
        hold.set()
        a.join(30)
    assert not raised


def test_a_store_shells_command_runs_through_an_installed_shell_in_its_own_syntax(monkeypatch):
    from common import shell as shells

    store = r"C:\Program Files\WindowsApps\Microsoft.PowerShell_7.5.0.0_x64__8wekyb3d8bbwe\pwsh.exe"
    classic = shells.PowerShell(r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe", "5.1.26100", 5)
    monkeypatch.setattr(shells, "detect", lambda **k: (shells.PowerShell(store, "7.5.0", 7), classic))
    exe, text = gpu_run.runnable(store, "ps", "python a.py && python b.py")
    assert exe == classic.executable and "&&" not in shells.command_syntax(text)[0] and not shells.seven_only(text)
    with pytest.raises(ValueError, match="5.1"):
        gpu_run.runnable(store, "ps", "$x = $y ?? 1")
    installed = r"C:\Program Files\PowerShell\7\pwsh.exe"
    assert gpu_run.runnable(installed, "ps", "a && b") == (installed, "a && b")
    for opening in ("using namespace System.IO\n[Path]::GetTempPath()", "param($n = 1)\npython train.py $n"):
        assert gpu_run.shell_argv(installed, "ps", opening)[-1].startswith(opening)   # nothing goes before it


def test_members_never_held_but_proven_gone_leave_no_inconclusive_note(queue):
    # Seen live on 12-01: 2027 joined, 20 held, the late one gone since; the queue waited 43 minutes on the note.
    proc = sleeper()
    member = native_process.identity(proc.pid)
    proc.kill()
    proc.wait()
    with gpu_queue.held("measure", say=Lines()) as holder:
        holder.root(member)
        holder.ended({"clean": False, "terminated": True, "total": 2027, "joined": 2027, "unnamed": 0,
                      "members": [member]})
    assert not (queue / "holder").exists()
    assert gpu_queue.unproven({"total": 2, "joined": 2, "unnamed": 1, "members": [member]}, [member]) == \
        ([], True, ["1 member(s) never held have no proven exit"])   # a proof that does not say it terminated


def test_a_gap_alone_after_a_terminated_job_releases_the_lease_and_is_recorded(queue, monkeypatch):
    # Seen live on 12-03: an agent's smoke ended exit 0, the note said only `inconclusive`,
    # and the oneshot waited 43 minutes. The owner chose to let a gap alone go, recorded, once the job was terminated.
    import owned_job

    job = owned_job.Job()
    messages = job._messages

    def lost(wait_ms, most=64):   # every child's join message lost, as Windows may: only the root's arrives
        root = {r["pid"] for r in job.roots}
        return [(m, pid) for m, pid in messages(wait_ms, most) if m != owned_job.NEW or pid in root]
    monkeypatch.setattr(job, "_messages", lost)
    lines = Lines()
    try:
        with gpu_queue.held("agent job", say=lines) as holder:
            assert json.loads(holder.note.read_text(encoding="utf-8"))["root"] is None

            def suspended(identity):
                holder.root(identity)
                assert json.loads(holder.note.read_text(encoding="utf-8"))["root"] == identity

            with open(os.devnull, "wb") as log:
                job.start([sys.executable, "-B", "-S", "-c",
                           "import subprocess, sys; subprocess.run([sys.executable, '-B', '-S', '-c', 'pass'])"],
                          os.getcwd(), dict(os.environ), None, log, before_resume=suspended)
            assert job.k.WaitForSingleObject(job.roots[0]["handle"], 30000) == 0
            proof = job.end(1)
            assert proof["terminated"] and proof["total"] > proof["joined"] and not proof["clean"]
            holder.ended(proof)
    finally:
        job.close()
    assert not (queue / "holder").exists()
    record = json.loads((queue / "gaps.jsonl").read_text(encoding="utf-8").splitlines()[-1])
    assert record["label"] == "agent job" and record["gap"][0].startswith("the job counted")
    assert record["proof"]["total"] == proof["total"] and record["proof"]["joined"] == proof["joined"]
    assert any("not holding the lease" in line for line in lines)
    order = []
    t, _ = background("next", order=order)
    t.join(30)
    assert order == ["next"]


def test_a_gap_whose_record_cannot_be_written_holds_the_lease_until_it_is(queue):
    (queue / "gaps.jsonl").mkdir(parents=True)   # the record's write fails as a real PermissionError
    lines = Lines()

    def first():
        with gpu_queue.held("first", floor=False, say=lines) as holder:
            holder.root({"pid": 999999, "created": 1, "exe": "gone.exe"})
            holder.ended({"clean": False, "terminated": True, "total": 2, "joined": 1, "unnamed": 0, "members": []})
    t = threading.Thread(target=first, daemon=True)
    t.start()
    until(lambda: any("gap record could not be written" in line for line in lines))
    order = []
    nxt, _ = background("next", order=order, floor=False)
    time.sleep(1)
    assert order == []   # the lease is still held
    (queue / "gaps.jsonl").rmdir()
    t.join(30)
    nxt.join(30)
    assert order == ["next"] and json.loads((queue / "gaps.jsonl").read_text(encoding="utf-8"))["label"] == "first"


def test_a_gap_record_drops_a_tail_an_earlier_write_cut_short(queue):
    queue.mkdir(parents=True, exist_ok=True)
    (queue / "gaps.jsonl").write_bytes(b'{"previous": true}\n{"at": 1, "lab')   # a write cut short by a full disk
    with gpu_queue.held("after", floor=False, say=Lines()) as holder:
        holder.ended({"clean": False, "terminated": True, "total": 2, "joined": 1, "unnamed": 0, "members": []})
    lines = [json.loads(line) for line in (queue / "gaps.jsonl").read_text(encoding="utf-8").splitlines()]
    assert lines[0] == {"previous": True} and lines[1]["label"] == "after" and len(lines) == 2


def test_a_count_below_the_members_that_joined_is_a_failed_proof():
    proof = {"clean": False, "terminated": True, "total": 0, "joined": 1, "unnamed": 0, "members": []}
    assert gpu_queue.unproven(proof, [])[1] is True


def test_a_failed_termination_keeps_the_note_with_its_reason(queue, monkeypatch):
    import ctypes
    import owned_job

    job = owned_job.Job()
    try:
        with gpu_queue.held("test", floor=False, say=Lines()) as holder:
            with open(os.devnull, "wb") as log:
                job.start([sys.executable, "-B", "-S", "-c", "pass"], os.getcwd(), dict(os.environ), None, log,
                          before_resume=holder.root)
            assert job.k.WaitForSingleObject(job.roots[0]["handle"], 5000) == 0

            def denied(*args):
                ctypes.set_last_error(5)
                return 0
            with monkeypatch.context() as patch:
                patch.setattr(job.k, "TerminateJobObject", denied)
                proof = job.end(2)
            assert proof["reasons"] == ["cannot terminate the job: Windows error 5"]
            holder.ended(proof)
    finally:
        job.close()
    note = json.loads(holder.note.read_text(encoding="utf-8"))
    assert note["inconclusive"] is True and note["proof"]["terminate_error"] == 5
    lines = Lines()
    t, _ = background("next", lines=lines)
    until(lambda: any("cannot terminate the job: Windows error 5" in line for line in lines))
    holder.note.unlink()
    t.join(30)


def test_an_inconclusive_end_stops_the_queue_until_the_owner_deletes_the_note(queue):
    with gpu_queue.held("job", say=Lines()) as holder:   # Windows refused to terminate the job
        holder.root({"pid": 999999, "created": 1, "exe": "x.exe"})
        holder.ended({"clean": False, "terminated": False, "terminate_error": 5, "total": 3, "joined": 1,
                      "members": []})
    assert json.loads(holder.note.read_text(encoding="utf-8"))["inconclusive"] is True
    lines, order = Lines(), []
    t, _ = background("next", lines=lines, order=order)
    until(lambda: any(gpu_queue.INCONCLUSIVE in line for line in lines))
    time.sleep(1)
    assert order == []
    holder.note.unlink()
    t.join(30)
    assert order == ["next"]
    with gpu_queue.held("rolled back", say=Lines()) as holder:   # a proof that never says it terminated: too
        holder.root({"pid": 999998, "created": 1, "exe": "x.exe"})
        holder.ended({"clean": False, "total": 1, "joined": 1, "members": []}, [])
    assert json.loads(holder.note.read_text(encoding="utf-8"))["inconclusive"] is True
    holder.note.unlink()
    for proof in ({"clean": False, "total": 1, "joined": 0, "members": [],   # rolled back before `root`, unconfirmed
                   "reasons": ["1 root(s) refused at start not proven ended"]}, gpu_queue.UNREAD):   # or end unread
        with gpu_queue.held("identity unread", say=Lines()) as holder:
            holder.ended(proof)
        assert json.loads(holder.note.read_text(encoding="utf-8"))["inconclusive"] is True
        holder.note.unlink()
    write, failed, lines = gpu_queue.Holder._write_note, [], Lines()

    def flaky(self, processes, inconclusive=False):   # the end note's first write fails, the next goes through
        if inconclusive:
            failed.append((self.note.exists(), gpu_queue.probe(queue / "queue" / str(self.counter))))
            if len(failed) == 1:
                raise OSError("disk busy")
        write(self, processes, inconclusive)
    with patch.object(gpu_queue.Holder, "_write_note", flaky):
        with gpu_queue.held("unwritten", say=lines) as holder:
            holder.root({"pid": 999997, "created": 1, "exe": "x.exe"})
            holder.ended(gpu_queue.UNREAD)
    assert failed == [(True, "live")] * 2 and any("lease stays held" in line for line in lines)
    assert json.loads(holder.note.read_text(encoding="utf-8"))["inconclusive"] is True
    holder.note.unlink()
    failed.clear()

    def closed(line):   # the session's output is gone: telling the failure raises
        if "could not be written" in line:
            raise BrokenPipeError()
    with patch.object(gpu_queue.Holder, "_write_note", flaky):
        with gpu_queue.held("unwritten, unheard", say=closed) as holder:
            holder.root({"pid": 999996, "created": 1, "exe": "x.exe"})
            holder.ended(gpu_queue.UNREAD)
    assert failed == [(True, "live")] * 2 and json.loads(holder.note.read_text(encoding="utf-8"))["inconclusive"] is True


CRASH = """
import os, subprocess, sys, time
sys.path.insert(0, sys.argv[1])
import gpu_queue, native_process
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"], stdout=subprocess.DEVNULL,
                         creationflags=0x00000008)   # DETACHED: it outlives this holder
holder = gpu_queue.Holder("crash", say=lambda line: None)
holder.take(); holder.lead(); holder.take_lease()
holder.root(native_process.identity(child.pid))
print(child.pid, flush=True)
time.sleep(float(sys.argv[2]))
os._exit(1)   # no finish, the durable grant remains
"""


@pytest.mark.parametrize("waiter", [True, False], ids=["already-waiting", "restart"])
def test_a_crashed_holders_note_is_acted_on(queue, waiter):
    crash = subprocess.Popen([sys.executable, "-c", CRASH, str(TOOL), "1.5" if waiter else "0"], stdout=subprocess.PIPE,
                             text=True, env=os.environ.copy())
    child = int(crash.stdout.readline())
    try:
        lines, order = Lines(), []
        if not waiter:
            crash.wait(30)   # gone before anyone waits: the mutex no longer exists, only the note
        t, raised = background("next", lines=lines, order=order)
        until(lambda: any(str(child) in line for line in lines))
        assert order == []
        subprocess.run(["taskkill", "/PID", str(child), "/F"], capture_output=True)
        t.join(30)
        assert order == ["next"] and not raised
    finally:
        subprocess.run(["taskkill", "/PID", str(child), "/F"], capture_output=True)
        crash.kill()


# -- Whose queue, and where --------------------------------------------------------------------------------------

def test_one_folder_whatever_temp_says(monkeypatch, tmp_path):
    monkeypatch.delenv("WIKI_AGENT_GPU_HOME", raising=False)
    first = gpu_queue.home()
    for key in ("TEMP", "TMP", "LOCALAPPDATA"):
        monkeypatch.setenv(key, str(tmp_path / key))
    assert gpu_queue.home() == first and first.parts[-2:] == ("wiki-agent-data", "gpu")
    assert gpu_queue.names(first)[0] == "Local\\wiki-agent-gpu"


def test_a_checkout_the_administrators_group_owns_is_refused_to_every_account(monkeypatch):
    monkeypatch.setattr(gpu_queue, "owner_sid", lambda folder=gpu_queue.HUB: "S-1-5-32-544")   # BUILTIN\Administrators
    monkeypatch.setattr(gpu_queue, "user_sid", lambda: "S-1-5-21-0-0-0-500")
    monkeypatch.setattr(gpu_queue.ctypes.windll.shell32, "IsUserAnAdmin", lambda: 1)   # elevated, whatever pytest is
    assert gpu_queue.UNJOINABLE in gpu_queue.joinable()


def test_another_account_runs_nothing_and_creates_nothing(queue, monkeypatch, capsys):
    monkeypatch.setattr(gpu_queue, "owner_sid", lambda folder=gpu_queue.HUB: "S-1-5-21-0-0-0-1")
    with pytest.raises(gpu_queue.Refused, match=gpu_queue.UNJOINABLE):
        gpu_queue.Holder("x")
    assert not queue.exists()
    encoded = base64.b64encode(b"echo ran").decode()
    assert gpu_run.main(["--hold", "--session", "1:1", "--codex", "--ask", encoded]) == 1
    said = capsys.readouterr().out
    assert "nothing ran" in said and "require_escalated" in said and not queue.exists()
    assert gpu_run.main(["--stop", "1"]) == 2 and not queue.exists()


# -- The runner ----------------------------------------------------------------------------------------------------

def runner(queue: Path, command: str, session: int, *flags: str) -> subprocess.Popen:
    """`gpu_run.py --hold` as the hook writes it for PowerShell, run by a PowerShell of its own."""

    encoded = base64.b64encode(command.encode()).decode()
    created = native_process.identity(session)["created"]
    line = (f"& '{sys.executable}' '{TOOL / 'gpu_run.py'}' --hold --shell $PID --session {session}:{created} "
            f"--dialect ps {' '.join(flags)} {encoded}; exit $LASTEXITCODE")
    return subprocess.Popen([SHELL, "-NoLogo", "-NoProfile", "-Command", line], stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
                            env=os.environ.copy())


def marker(tmp_path: Path) -> tuple[Path, str]:
    """A command that writes its pid to a file, then sleeps."""

    pid = tmp_path / "pid.txt"
    return pid, (f"& '{sys.executable}' -c \"import os, time; open(r'{pid}', 'w').write(str(os.getpid())); "
                 "time.sleep(120)\"")


def same_session(monkeypatch, pid: int) -> None:
    """`--stop` run in-process as though from the session `pid` (in the field, the Codex program above it)."""

    identity = native_process.identity(pid)
    monkeypatch.setattr(gpu_queue, "ancestry", lambda pid=None: (identity, []))


def alive(pid: int) -> bool:
    return native_process.identity(pid) is not None


@pytest.mark.parametrize("value", ["nan", "inf", "0", "-1", "invalid", "32.5"])
def test_runner_checks_declared_ram_before_launch(queue, monkeypatch, value):
    monkeypatch.setenv("WIKI_AGENT_GPU_RAM_GB", value)
    run = runner(queue, "Write-Output launched", os.getpid())
    text, _ = run.communicate(timeout=60)
    reason = "32.5 GB" if value == "32.5" else "finite positive"
    assert run.returncode != 0 and reason in text and "launched" not in text, text


def test_current_runner_reserves_compute_and_tree_without_serializing_cpu_work(queue, tmp_path, monkeypatch, sampled_profile):
    original, _ = sampled_profile
    monkeypatch.setenv("WIKI_AGENT_GPU_RAM_GB", "6")
    monkeypatch.setattr(gpu_queue.machine, "cpu_slots", lambda: 4)
    ready, release = tmp_path / "ready", tmp_path / "release"
    command = (f"New-Item -ItemType File -Path '{ready}' | Out-Null; "
               f"while (-not (Test-Path -LiteralPath '{release}')) {{ Start-Sleep -Milliseconds 50 }}")
    run = runner(queue, command, os.getpid(), "--protocol", str(gpu_queue.PROTOCOL))
    try:
        until(lambda: ready.exists() or run.poll() is not None)
        assert ready.exists()
        grant = gpu_queue._read(next((queue / "grants").glob("*.json")))
        assert not grant["serial"] and grant["request"]["compute"] == "exclusive" and grant["request"]["ram_gb"] == 6
        key = *original[:2], gpu_profile.fingerprint(command="viewer", head="b")
        with patch.object(gpu_queue.Holder, "_pause", side_effect=AssertionError("unexpected serial wait")), \
                gpu_queue.held("measure", request=gpu_profile.request({}, *key)) as holder:
            assert holder.request.compute == "none"
        assert_waits(request=gpu_profile.request({}, *key, keys=gpu_queue.conflicts(roots=[Path.cwd()])))
        assert_waits(request=gpu_queue.Request(compute="exclusive"))
    finally:
        release.touch()
        output, _ = run.communicate(timeout=60)
    assert run.returncode == 0, output


def test_the_runner_passes_the_output_and_the_exit_code_and_leaves_nothing(queue, monkeypatch):
    monkeypatch.setenv("WIKI_AGENT_GPU_RAM_GB", "12.5")
    run = runner(queue, f"& '{sys.executable}' -c \"print('hello'); raise SystemExit(3)\"", os.getpid())
    text, _ = run.communicate(timeout=60)
    assert "hello" in text and "[gpu queue] running" in text and run.returncode == 3, text
    assert not (queue / "holder").exists() and not [p for p in (queue / "queue").iterdir()]


@pytest.mark.parametrize("ends", ["shell", "session", "stop"])
def test_the_runner_ends_its_job_when_its_shell_its_session_or_a_stop_ends_it(queue, tmp_path, ends, monkeypatch):
    session = sleeper()
    same_session(monkeypatch, session.pid)
    pid, command = marker(tmp_path)
    run = runner(queue, command, session.pid, "--codex")
    try:
        until(lambda: pid.exists() and pid.read_text())
        job = int(pid.read_text())
        if ends == "shell":
            subprocess.run(["taskkill", "/PID", str(run.pid), "/F"], capture_output=True)
        elif ends == "session":
            session.kill()
        else:
            assert gpu_run.main(["--stop", "1"]) == 0
        until(lambda: not alive(job))
        until(lambda: not (queue / "queue" / "1").exists())
        if ends != "shell":
            text, _ = run.communicate(timeout=30)
            assert f"{gpu_run.AFTER} ({ends})" in text and "--stop 1" in text, text
        assert not (queue / "holder").exists()
    finally:
        session.kill()
        run.kill()


def test_a_stop_while_waiting_for_a_place_runs_nothing(queue, tmp_path, monkeypatch):
    same_session(monkeypatch, os.getpid())
    hold = threading.Event()
    a, _ = background("ahead", hold=hold)
    until(lambda: (queue / "holder").exists())
    pid, command = marker(tmp_path)
    run = runner(queue, command, os.getpid(), "--codex")
    try:
        until(lambda: (queue / "queue" / "2").exists())
        assert gpu_run.main(["--stop", "2"]) == 0
        text, _ = run.communicate(timeout=30)
        assert f"{gpu_run.BEFORE} (stop)" in text and not pid.exists(), text
    finally:
        hold.set()
        a.join(30)
        run.kill()


def test_a_stop_for_another_sessions_place_is_refused(queue, tmp_path, monkeypatch, capsys):
    session = sleeper()
    pid, command = marker(tmp_path)
    run = runner(queue, command, session.pid)
    try:
        until(lambda: pid.exists() and pid.read_text())
        monkeypatch.setattr(gpu_queue, "ancestry", lambda pid=None: (native_process.identity(os.getpid()), []))
        assert gpu_run.main(["--stop", "1"]) == 3 and "another session" in capsys.readouterr().out
        assert alive(int(pid.read_text()))
    finally:
        session.kill()
        run.kill()


def test_a_shell_that_is_not_the_runners_runs_nothing(queue):
    encoded = base64.b64encode(b"echo ran").decode()
    created = native_process.identity(os.getpid())["created"]
    done = subprocess.run([sys.executable, str(TOOL / "gpu_run.py"), "--hold", "--shell", str(os.getpid()),
                           "--session", f"{os.getpid()}:{created}", "--dialect", "ps", encoded],
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 1 and "cannot find the shell" in done.stdout and "ran\n" not in done.stdout


def test_agy_in_sessions_sequential_clean_roots_and_on_state_events(queue, tmp_path):
    assert "agy.exe" in gpu_queue.SESSIONS
    states = []
    root_a = tmp_path / "a"
    root_b = tmp_path / "b"
    root_a.mkdir()
    root_b.mkdir()
    holder_gpu = gpu_queue.Request(compute="exclusive", cpu=1, vram_peak_gb=1.0, keys=gpu_queue.conflicts(roots=[root_a]))
    non_gpu = gpu_queue.Request(compute="none", cpu=1, ram_peak_gb=1.0, keys=gpu_queue.conflicts(roots=[root_b]))
    with gpu_queue.held("measure 1", request=holder_gpu, say=Lines()):
        with gpu_queue.held("smoke", request=non_gpu, say=Lines(), on_state=states.append) as holder:
            me = native_process.identity(os.getpid())
            holder.root(me)
            holder.ended({"clean": True, "reasons": [], "total": 1, "joined": 1, "terminated": True})
            holder.root(me)
            holder.ended({"clean": True, "reasons": [], "total": 1, "joined": 1, "terminated": True})
    phases = [st["phase"] for st in states]
    assert phases == ["executing", "closing"]
    # Reverse direction: active non-GPU grant permits an exclusive GPU grant when headroom fits.
    with gpu_queue.held("pre-measure", request=non_gpu, say=Lines()):
        with gpu_queue.held("measure 2", request=holder_gpu, say=Lines()):
            assert len(list((queue / "grants").glob("*.json"))) == 2
    # Second exclusive GPU job waits behind the first.
    with gpu_queue.held("measure 1", request=holder_gpu, say=Lines()):
        assert_waits(request=gpu_queue.Request(compute="exclusive", cpu=1, keys=gpu_queue.conflicts(roots=[root_b])))
