"""One server owns a hub's persisted workflows, including startup recovery."""

from contextlib import contextmanager
from contextvars import ContextVar
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time

import gpu_profile
import gpu_queue
import owned_job
from common import masked, process, process_activity, shell
from common.budget import Budget


stopping = threading.Event()
LOCAL_SECONDS, CLEANUP_SECONDS = 19 * 60, 30
FLOW_SECONDS = LOCAL_SECONDS
# A slow run and a stuck one look alike by the clock; only one keeps writing. A gate whose
# output has not grown this long is stuck, however long it has run (its tests are each shorter).
IDLE_SECONDS = 10 * 60
STUCK = f"검증 실행이 {IDLE_SECONDS // 60}분째 출력 없이 멈췄다"
verification_budget = ContextVar("verification_budget", default=None)
# Called about once a second with the running gate's last output bytes, by a screen that shows it.
gate_output = ContextVar("gate_output", default=None)


def completed_receipt(record):
    """Recover completed evidence behind interruptions, retaining every attempt."""
    history = [*record.get("attempts", []), record]
    for row in reversed(history):
        if row.get("blocked") or "finished_at" in row and row["finished_at"] is None:
            continue
        if row is record:
            return record
        return {**row, "attempts": [*record.get("attempts", []),
                                   {k: v for k, v in record.items() if k != "attempts"}]}
    return record


@contextmanager
def unbounded_gate_scope():
    """Temporarily clear an enclosing wall-clock verification budget for liveness-monitored gates."""
    token = verification_budget.set(None)
    try:
        yield
    finally:
        verification_budget.reset(token)


@contextmanager
def verification_scope(halt, seconds=None, budget=None):
    budget = budget or verification_budget.get() or Budget(
        seconds=LOCAL_SECONDS if seconds is None else min(LOCAL_SECONDS, seconds),
        calls=None, candidates=0, cancel=halt)
    token = verification_budget.set(budget)
    try:
        yield budget
    finally:
        verification_budget.reset(token)


def prepare(repo, path, settings):
    from .verification import private_file, sha

    source = Path(settings["env_file"])
    if not source.is_absolute() or not source.is_file():
        raise ValueError("로컬 .env 의 절대 경로를 설정해야 한다")
    content = source.read_bytes()
    content.decode("utf-8")
    if content.startswith(b"\xef\xbb\xbf"):
        raise ValueError("로컬 .env 는 BOM 없는 UTF-8 이어야 한다")
    destination = private_file(path, ".env")
    copied = private_file(path, ".wiki/verification.env.sha256")
    owned = destination.is_file() and copied.is_file() and copied.read_text(encoding="utf-8").strip() == sha(destination.read_bytes())
    changed = False
    if destination.exists() and destination.read_bytes() != source.read_bytes():
        if not owned:
            raise ValueError("검증 폴더에 다른 .env 가 있다 — 사용자가 확인해야 한다")
        shutil.copyfile(source, destination)
        changed = True
    if not destination.exists():
        shutil.copyfile(source, destination)
        changed = True
    if owned or changed:
        copied.parent.mkdir(parents=True, exist_ok=True)
        copied.write_text(sha(destination.read_bytes()) + "\n", encoding="utf-8")
    if os.name != "nt":
        destination.chmod(0o600)


def gate(cmd, cwd, halt, env, timeout, owned_jobs, kill, *, argv=None, idle=None, hide=None, log=None, stalled=None,
         service=None, extend_on_activity: bool = False, diagnostics: dict | None = None, holder=None):
    """`idle` replaces `IDLE_SECONDS` for a child that is quiet while it works, such as an installer. The output
    and the cut reason show no value of `hide`, such as a secret in `env` (`common.masked`). `log` is a file the
    child's output is written to as it runs, kept after, with `<log>.times` saying when it grew; it is not masked:
    it belongs in a folder only a masking copy reads (`oneshot_kept.kept_from`). `stalled(pid)`, asked about once
    a second with the child's pid, returns why to cut it, or empty. A child waiting for a host service
    is making progress when that service returns True."""

    code, out, cut = _gate(cmd, cwd, halt, env, timeout, owned_jobs, kill, argv=argv, idle=idle, log=log,
                           stalled=stalled, service=service, extend_on_activity=extend_on_activity,
                           diagnostics=diagnostics, holder=holder)
    return code, masked(out, hide), masked(cut, hide)


def _gate(cmd, cwd, halt, env, timeout, owned_jobs, kill, *, argv=None, idle=None, log=None, stalled=None,
          service=None, extend_on_activity: bool = False, diagnostics: dict | None = None, holder=None):
    budget = verification_budget.get()
    timeout = min(timeout, budget.left()) if budget else timeout
    if halt.is_set() or timeout <= 0:
        return None, "", "사람이 멈춤" if halt.is_set() else "검증 실행 시간 제한을 넘었다"
    deadline = time.monotonic() + timeout
    opts = dict(direct=argv, idle=idle, stalled=stalled, service=service,
                extend_on_activity=extend_on_activity, diagnostics=diagnostics, holder=holder)
    if log is not None:   # on disk while it runs: a server that dies mid-run still leaves what the child said
        with open(log, "w+", encoding="utf-8", errors="replace") as output, open(log, "rb") as reader, \
                open(f"{log}.times", "a", encoding="utf-8") as times:
            return _captured(cmd, cwd, halt, env, deadline, owned_jobs, kill, output, reader, gate_output.get(),
                             times=times, **opts)
    scratch = os.environ.get("TEMP") if os.name == "nt" else None
    if seen := gate_output.get():
        # The child shares the capture handle's file position: reading through it would move where the
        # child writes. A watched gate captures to a named file, read through a handle of its own.
        fd, name = tempfile.mkstemp(dir=scratch)
        try:
            with open(fd, "w+", encoding="utf-8", errors="replace") as output, open(name, "rb") as reader:
                return _captured(cmd, cwd, halt, env, deadline, owned_jobs, kill, output, reader, seen, **opts)
        finally:
            try:
                os.unlink(name)
            except OSError:
                pass   # ponytail: a background child still holding stdout keeps the file; TEMP collects it
    # A background setup child may inherit stdout; file capture never waits for its EOF.
    with tempfile.TemporaryFile("w+", encoding="utf-8", errors="replace", dir=scratch) as output:
        return _captured(cmd, cwd, halt, env, deadline, owned_jobs, kill, output, **opts)


def _poll_output(output, reader, seen, size: int, grew: float, now: float, mark) -> tuple[int, float]:
    """Track child output growth and forward the trailing 4 KB to `seen`."""

    if (now_size := os.fstat(output.fileno()).st_size) != size:
        size, grew = now_size, now
        mark()
    if seen:
        reader.seek(max(0, os.fstat(reader.fileno()).st_size - 4096))
        seen(reader.read())
    return size, grew


def _cut_reason(halt, deadline: float, now: float, stuck: bool, still: str) -> str:
    """Why a running child must be stopped now, or empty to keep waiting."""

    if halt.is_set():
        return "사람이 멈춤"
    if stuck:
        return STUCK
    if still:
        return still
    if now > deadline:
        return "검증 실행 시간 제한을 넘었다"
    return ""


def _record_stuck(diagnostics: dict | None, activity) -> None:
    if diagnostics is not None and activity.has_job:
        names = activity.active_names()
        if names:
            diagnostics["processes"] = names


def _extend_deadline(deadline: float, now: float, idle_limit: float, enabled: bool) -> float:
    return max(deadline, now + idle_limit) if enabled else deadline


def _tick_activity(output, reader, seen, activity, size: int, grew: float, now: float, mark) -> tuple[int, float, bool]:
    new_size, grew = _poll_output(output, reader, seen, size, grew, now, mark)
    moved = new_size != size or activity.poll_moved(now)
    return new_size, (now if moved else grew), moved


def _monitor_child(pid, wait, output, reader, seen, halt, deadline: float, mark, *, idle, stalled, service,
                   job_handle, extend_on_activity: bool, diagnostics: dict | None):
    """Wait on a child while tracking output growth, process-tree CPU/I/O, and service liveness."""
    idle_limit = IDLE_SECONDS if idle is None else idle
    activity = process_activity.ProcessTreeActivity(job_handle, exclude_baseline=False, poll_interval=1.0)
    cut, shown = "", time.monotonic()
    size, grew = 0, shown
    deadline = _extend_deadline(deadline, shown, idle_limit, extend_on_activity)
    while True:
        try:
            code = wait(timeout=max(0.01, min(0.1, deadline - time.monotonic())))
            cut = _cut_reason(halt, deadline, time.monotonic(), False, "")
            break
        except subprocess.TimeoutExpired:
            now = time.monotonic()
            if service and not halt.is_set() and (extend_on_activity or now < deadline) and service():
                now = grew = time.monotonic()
                deadline = _extend_deadline(deadline, now, idle_limit, extend_on_activity)
            if now - shown >= 1:
                shown = now
                size, grew, moved = _tick_activity(output, reader, seen, activity, size, grew, now, mark)
                if moved:
                    deadline = _extend_deadline(deadline, now, idle_limit, extend_on_activity)
            stuck = now - grew > idle_limit
            still = stalled(pid) if stalled and not (halt.is_set() or stuck) else ""
            if cut := _cut_reason(halt, deadline, now, stuck, still):
                if stuck:
                    _record_stuck(diagnostics, activity)
                code = None
                break
    mark(f" cut: {cut}" if cut else f" ended {code}")
    return None if cut else code, cut


def _resolve_argv0(argv: list[str], env: dict) -> list[str]:
    if argv and not re.search(r"[\\/]", argv[0]):
        found = shutil.which(argv[0], path=env.get("PATH"))
        if found:
            return [found, *argv[1:]]
    return argv


def _settle_owned_job(job, holder, desktop) -> None:
    if not (job.roots or job.stray):
        return
    try:
        proof = job.end()
    except BaseException:
        if holder is not None:
            holder.ended(gpu_queue.UNREAD)
        raise
    if holder is not None:
        holder.ended(proof)
    elif desktop and not proof["clean"]:
        raise RuntimeError(f"실측 명령을 끝내지 못했다 — {'; '.join(proof['reasons'])}")


def _run_owned_job(argv: list[str], cwd, env: dict, desktop, output, halt, holder, monitor) -> tuple[int | None, str]:
    job = owned_job.Job()
    argv = _resolve_argv0(argv, env)

    def before_resume(root):
        if holder is not None:
            holder.root(root)
        gpu_profile.root(root["pid"])

    def last():
        if halt.is_set():
            raise gpu_queue.Stopped("halted")
        if holder is not None:
            holder._wait([], 0)

    try:
        root = job.start(argv, cwd, env, desktop, output, before_resume=before_resume, last=last,
                         gate=getattr(halt, "gate", None))

        def wait(timeout):
            code = job.code(root, wait_ms=int(timeout * 1000))
            if code is None:
                raise subprocess.TimeoutExpired(argv, timeout)
            return code

        return monitor(root["pid"], wait, job.job)
    except gpu_queue.Stopped:
        return None, "사람이 멈춤"
    finally:
        try:
            _settle_owned_job(job, holder, desktop)
        finally:
            job.close()


def _captured(cmd, cwd, halt, env, deadline, owned_jobs, kill, output, reader=None, seen=None, *, direct=None,
              idle=None, times=None, stalled=None, service=None, extend_on_activity: bool = False,
              diagnostics: dict | None = None, holder=None):
    """`gate`'s run into `output`; `seen` gets the last 4 KB of `reader` about once a second; `times` gets a line
    `HH:MM:SS <bytes>` each second `output` grew, and when the child ends or is cut.
    Python writes to a file in blocks: unbuffered, each test's mark reaches `output` as it passes."""

    def mark(what: str = "") -> None:
        if times is not None:
            times.write(f"{time.strftime('%H:%M:%S')} {os.fstat(output.fileno()).st_size}{what}\n")
            times.flush()

    env = {**(os.environ if env is None else env), "PYTHONUNBUFFERED": "1"}
    try:
        argv, use_shell = (direct, False) if direct is not None else shell.launch("gate", command=cmd)
    except ValueError as exc:
        return None, "", str(exc)

    def monitor(pid, wait, job_handle=None):
        return _monitor_child(
            pid, wait, output, reader, seen, halt, deadline, mark, idle=idle, stalled=stalled,
            service=service, job_handle=job_handle, extend_on_activity=extend_on_activity, diagnostics=diagnostics,
        )

    active_holder = gpu_queue.ACTIVE_HOLDER.get() if holder is None else holder
    desktop = getattr(halt, "measure_desktop", None)
    # Scheduled runs and desktop measurements share `owned_job.Job()` for durable root identity and exit proof.
    if os.name == "nt" and owned_jobs is None and isinstance(argv, list) and (active_holder is not None or desktop):
        code, cut = _run_owned_job(argv, cwd, env, desktop, output, halt, active_holder, monitor)
    else:
        proc = subprocess.Popen(argv, shell=use_shell, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                stdout=output, stderr=subprocess.STDOUT, start_new_session=os.name != "nt",
                                creationflags=process.background_options().get("creationflags", 0) | process.SUSPENDED)
        job = process.contained(proc)
        try:
            if os.name == "nt" and not job:
                proc.kill()
                proc.wait(timeout=1)
                raise OSError("Cannot own the verification process tree")
            process.resumed(proc)
            gpu_profile.root(proc.pid)
            code, cut = monitor(proc.pid, proc.wait, job)
            if cut and proc.returncode is None:
                process.killed(job) if job else kill(proc)
                try:
                    proc.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    proc.kill()
        finally:
            if job and owned_jobs is not None:
                owned_jobs.append(job)
            else:
                process.terminated(job)
    output.seek(0)
    return code, output.read(), cut


@contextmanager
def server_owner(directory: Path):
    directory.mkdir(parents=True, exist_ok=True)
    # Keep the inode in place: deleting the file can let another process lock
    # a replacement while the first server still owns the original.
    with (directory / "server.lock").open("a+b") as handle:
        handle.seek(0)
        try:
            if sys.platform == "win32":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (BlockingIOError, PermissionError) as exc:
            raise RuntimeError("이 위키의 앱 서버가 이미 실행 중이다. 기존 창에서 계속해라.") from exc
        try:
            yield
        finally:
            handle.seek(0)
            if sys.platform == "win32":
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
