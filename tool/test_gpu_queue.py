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
from unittest.mock import patch

import pytest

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
            with gpu_queue.held(label, halt=halt, say=lines if lines is not None else Lines(), floor=floor, **more) as holder:
                if order is not None:
                    order.append(label)
                if hold is not None:
                    hold.wait(60)
                more.get("inside", lambda h: None)(holder)
        except BaseException as error:  # noqa: BLE001 -- the test reads it
            raised.append(error)

    more.pop("inside", None)
    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread, raised


# -- The lease and the order ------------------------------------------------------------------------------------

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
        note = json.loads((queue / "holder").read_text(encoding="utf-8"))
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
        note = (queue / "holder").read_text(encoding="utf-8")
        lines, halt = Lines(), threading.Event()
        t, raised = background("next", halt=halt, lines=lines)
        until(lambda: any(f"{proc.pid}" in line for line in lines))
        halt.set()
        t.join(30)
        assert isinstance(raised[0], gpu_queue.Stopped)
        assert (queue / "holder").read_text(encoding="utf-8") == note   # still the earlier holder's, unresolved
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
            with open(os.devnull, "wb") as log:
                job.start([sys.executable, "-B", "-S", "-c",
                           "import subprocess, sys; subprocess.run([sys.executable, '-B', '-S', '-c', 'pass'])"],
                          os.getcwd(), dict(os.environ), None, log, before_resume=holder.root)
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
    note = json.loads((queue / "holder").read_text(encoding="utf-8"))
    assert note["inconclusive"] is True and note["proof"]["terminate_error"] == 5
    lines = Lines()
    t, _ = background("next", lines=lines)
    until(lambda: any("cannot terminate the job: Windows error 5" in line for line in lines))
    (queue / "holder").unlink()
    t.join(30)


def test_an_inconclusive_end_stops_the_queue_until_the_owner_deletes_the_note(queue):
    with gpu_queue.held("job", say=Lines()) as holder:   # Windows refused to terminate the job
        holder.root({"pid": 999999, "created": 1, "exe": "x.exe"})
        holder.ended({"clean": False, "terminated": False, "terminate_error": 5, "total": 3, "joined": 1,
                      "members": []})
    assert json.loads((queue / "holder").read_text(encoding="utf-8"))["inconclusive"] is True
    lines, order = Lines(), []
    t, _ = background("next", lines=lines, order=order)
    until(lambda: any(gpu_queue.INCONCLUSIVE in line for line in lines))
    time.sleep(1)
    assert order == []
    (queue / "holder").unlink()
    t.join(30)
    assert order == ["next"]
    with gpu_queue.held("rolled back", say=Lines()) as holder:   # a proof that never says it terminated: too
        holder.root({"pid": 999998, "created": 1, "exe": "x.exe"})
        holder.ended({"clean": False, "total": 1, "joined": 1, "members": []}, [])
    assert json.loads((queue / "holder").read_text(encoding="utf-8"))["inconclusive"] is True
    (queue / "holder").unlink()
    for proof in ({"clean": False, "total": 1, "joined": 0, "members": [],   # rolled back before `root`, unconfirmed
                   "reasons": ["1 root(s) refused at start not proven ended"]}, gpu_queue.UNREAD):   # or end unread
        (queue / "holder").unlink(missing_ok=True)
        with gpu_queue.held("identity unread", say=Lines()) as holder:
            holder.ended(proof)
        assert json.loads((queue / "holder").read_text(encoding="utf-8"))["inconclusive"] is True
    (queue / "holder").unlink()
    write, failed, lines = gpu_queue.Holder._write_note, [], Lines()

    def flaky(self, processes, inconclusive=False):   # the end note's first write fails, the next goes through
        if inconclusive:   # another thread cannot take the lease at the failure, nor while it is retried
            other = threading.Thread(target=lambda: failed.append(gpu_queue.K.WaitForSingleObject(self.lease, 0)))
            other.start()
            other.join()
            if len(failed) == 1:
                raise OSError("disk busy")
        write(self, processes, inconclusive)
    with patch.object(gpu_queue.Holder, "_write_note", flaky):
        with gpu_queue.held("unwritten", say=lines) as holder:
            holder.root({"pid": 999997, "created": 1, "exe": "x.exe"})
            holder.ended(gpu_queue.UNREAD)
    assert failed == [258, 258] and any("lease stays held" in line for line in lines)   # WAIT_TIMEOUT: still held
    assert json.loads((queue / "holder").read_text(encoding="utf-8"))["inconclusive"] is True
    (queue / "holder").unlink()
    failed.clear()

    def closed(line):   # the session's output is gone: telling the failure raises
        if "could not be written" in line:
            raise BrokenPipeError()
    with patch.object(gpu_queue.Holder, "_write_note", flaky):
        with gpu_queue.held("unwritten, unheard", say=closed) as holder:
            holder.root({"pid": 999996, "created": 1, "exe": "x.exe"})
            holder.ended(gpu_queue.UNREAD)
    assert failed == [258, 258] and json.loads((queue / "holder").read_text(encoding="utf-8"))["inconclusive"] is True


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
os._exit(1)   # no finish: the lease abandoned, the note left
"""


@pytest.mark.parametrize("waiter", [True, False], ids=["abandoned", "destroyed"])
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
