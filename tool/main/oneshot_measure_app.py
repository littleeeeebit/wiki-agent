"""What the real measurement runs (oneshot steps 12 and 13): the backend headless (`served`), or, in a `desktop`
run, the program the owner installs (`running`), never a headless server.

`docs/plans/oneshot/13-measure-the-product.md` is the design. `.wiki/measure.json` names the program in `app`: its
`run` block, shaped as the PC app's (`oneshot_desktop.run_of`), and the local `health` address the program's own
process answers once it is ready. The built copy is frozen (`oneshot_desktop.frozen`) and started in a job of its own:
build checks on a private desktop, real episodes on the interactive desktop. The server's own launches are muted only
while the owner's setting says so (`muted`, plan 18); the owner's (`owner`) are always heard.
Its `{data}` is one folder kept for the whole run, so a sign-in or a download the program kept is still there for the
next build. The program is told which measurement it is in by `ONESHOT_MEASURE`, as the script is.
"""

from __future__ import annotations

import codecs
import json
import os
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

from common import Veil, masked, process, shell
from common.host import PROXY

from . import oneshot_build, oneshot_desktop, oneshot_needs, oneshot_runtime, oneshot_spec, oneshot_state
from .oneshot_kept import DEV_ENV, spelled, tail

MODE = "ONESHOT_MEASURE"   # `auto`: the server's measurement, no person; `owner`: the owner's, on their screen
EPISODE = "ONESHOT_EPISODE"   # the plan's episode the measuring command runs now (plan 18)
END_SECONDS = 30


def settings_home() -> Path:
    """The measurement settings' folder, one per owner account. `WIKI_AGENT_MEASURE_HOME` gives a test its own."""

    if given := os.environ.get("WIKI_AGENT_MEASURE_HOME"):
        return Path(given)
    import gpu_queue
    return gpu_queue._local_appdata() / "wiki-agent-data" / "measure"


def muted(folder: Path | None = None) -> bool:
    """Whether the server's own launches are muted: the owner's saved choice, heard when none is saved."""

    try:
        value = json.loads(((folder or settings_home()) / "settings.json").read_text(encoding="utf-8")).get("muted")
    except (OSError, ValueError, AttributeError):
        return False
    return value is True


def save_muted(value: bool, folder: Path | None = None) -> bool:
    folder = folder or settings_home()
    folder.mkdir(parents=True, exist_ok=True)
    fd, part = tempfile.mkstemp(prefix="settings-", suffix=".part", dir=folder)   # one per save: two never meet
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            file.write(json.dumps({"muted": bool(value)}))
        os.replace(part, folder / "settings.json")
    finally:
        Path(part).unlink(missing_ok=True)
    return muted(folder)


# What a Windows program needs from the server's environment to run at all, and nothing that could be a credential:
# the program gets these, the measurement's inputs and the design's secrets, and its own launch settings.
RUNTIME = frozenset({
    "PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC", "OS", "USERPROFILE", "HOMEDRIVE",
    "HOMEPATH", "USERNAME", "USERDOMAIN", "COMPUTERNAME", "ALLUSERSPROFILE", "PUBLIC", "PROGRAMDATA",
    "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMW6432", "COMMONPROGRAMFILES", "COMMONPROGRAMFILES(X86)",
    "COMMONPROGRAMW6432", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE", "PROCESSOR_IDENTIFIER",
    "PROCESSOR_LEVEL", "PROCESSOR_REVISION", "DRIVERDATA"})


def app_of(value) -> dict:
    """`app.run` checked as the PC app's `run` is, and never setting `ONESHOT_MEASURE`, which the server sets."""

    if not isinstance(value, dict):
        raise ValueError("`app` 는 run 과 health 를 담은 객체다 — 주인이 설치해서 쓰는 PC 프로그램을 띄운다")
    if "build" in value and (not isinstance(value["build"], str) or not oneshot_build.chained(value["build"])):
        raise ValueError(f"`app.build` 는 `app.run.folder` 를 만드는 명령이고, {oneshot_build.CHAIN}")
    run = oneshot_desktop.run_of(value.get("run"), "app")
    if any(k.upper() == MODE for k in run["env"]):
        raise ValueError(f"`app.run.env` 는 `{MODE}` 를 정하지 않는다 — 서버가 auto 나 owner 로 넘긴다")
    return run


def folder(spec: dict) -> Path:
    """The run's program measurements: the frozen copy, the looks, and `data`, kept from one build to the next."""

    return oneshot_spec.store(spec["repo"]).folder / "measure-app"


def started(spec: dict, plan: dict, tree: Path, env: dict, halt, log: Path, hide: dict, mode: str,
            passed: dict | None = None, holder=None, root: Path | None = None, *, desktop, data_dir: Path | None = None,
            quiet: bool | None = None, probe_hash: str | None = None):
    """What the measurement runs, started for the block, which gets the frozen build or `None`: the PC program in
    a run that builds one (`owner` starting the build the server's own measurement `passed`), else the backend.
    Only real PC episodes and owner rounds appear on the interactive desktop.
    The GPU lease holder (`gpu_queue.launched`) receives the root and the end proof."""

    oneshot_spec.exclusions.verify(tree, spec)
    oneshot_spec.exclusions.check(spec.get("oneshot") or {}, plan, "실행 계획")
    if "app" in plan:
        return running(desktop, spec, plan, tree, env, halt, log, hide, mode, passed, holder, root, data_dir=data_dir,
                       **({"quiet": quiet} if quiet is not None else {}),
                       **({"probe_hash": probe_hash} if probe_hash else {}))
    looks = (root or folder(spec)) / "looks" if os.name == "nt" and (mode == "auto" or quiet) else None
    return served(oneshot_build.run_as(plan["serve"]["command"], spec["oneshot"], tree), tree, env,
                  plan["serve"]["health"], plan["serve"]["seconds"], halt, log, hide, holder, looks)


# -- Starting the backend, in a run without a PC app ----------------------------------------------------

@contextmanager
def served(command: str, path: Path, env: dict, health: str, seconds: int, halt, log: Path, hide: dict,
           holder=None, looks: Path | None = None):
    """The backend started in a job of its own and answering `health` with 200, for the block; `ValueError` with
    the end of its log when it exits, or does not answer in `seconds`. Killed with everything it started after.
    On Windows its job is `owned_job`'s, ended with that proof; `holder` (`gpu_queue.Holder`) is told its root
    before it runs and the proof after."""

    if answers(health):   # whatever answers now is not the backend about to start
        raise ValueError(f"`{health}` 에 이미 다른 프로그램이 답한다 — 그 프로그램을 끄거나 `serve` 의 포트를 바꾼다")
    argv, use_shell = shell.launch("gate", command=command)
    log.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        if looks is not None:
            import desktop_session
            looks.mkdir(parents=True, exist_ok=True)
            with desktop_session.look(looks, f"backend-{uuid.uuid4().hex[:12]}", own=True) as look:
                halt.measure_desktop = look.record["desktop"]
                try:
                    yield from owned_backend(argv, path, env, health, seconds, halt, log, hide, holder)
                finally:
                    halt.measure_desktop = None
        else:
            yield from owned_backend(argv, path, env, health, seconds, halt, log, hide, holder)
        return
    with backend_log(log, hide, env) as (output, read_tail):
        with output:
            proc = subprocess.Popen(argv, shell=use_shell, cwd=path, env={**env, "PYTHONUNBUFFERED": "1"},
                                    stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
                                    start_new_session=os.name != "nt",
                                    **{**process.background_options(), "creationflags":
                                       process.background_options().get("creationflags", 0) | process.SUSPENDED})
        job = process.contained(proc)
        try:
            process.resumed(proc)
            answering(proc.poll, lambda: owned(proc, health), health, seconds, halt, read_tail)
            halt.alive = lambda: proc.poll() is None
            yield
        finally:
            process.terminated(job) if job else proc.kill()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()


def answering(code, mine, health: str, seconds: int, halt, read_tail) -> None:
    """Until the started backend answers `health` with 200 from a process `mine` vouches for; `ValueError` when
    `code()` reads its exit, a stop, another program answering, or `seconds` passing."""

    deadline = time.monotonic() + seconds
    while True:
        if halt.is_set():
            raise ValueError("사람이 멈췄다")
        if (ended := code()) is not None:
            raise ValueError(f"`serve.command` 가 떠 있지 않고 끝났다 (종료 코드 {ended}) — {read_tail(.5)}")
        if answers(health) == 200:
            if not mine():
                raise ValueError(f"`{health}` 에 답한 것이 띄운 백엔드가 아니다 — 같은 포트를 쓰는 다른 프로그램을 끈다")
            return
        if time.monotonic() > deadline:
            raise ValueError(f"백엔드가 {seconds}초 안에 `{health}` 에 200 으로 답하지 않았다 — {read_tail()}")
        time.sleep(1)


@contextmanager
def backend_log(log, hide, env):
    if not env.get("ONESHOT_FEEDBACK_TOKEN"):
        with log.open("wb") as writer:
            yield writer, lambda wait=0: tail(log, hide)
        return
    output = Captured(hide)
    try:
        yield output.writer, lambda wait=0: output.text(wait)[-1500:] or "(출력 없음)"
    finally:
        log.write_text(output.text(1), encoding="utf8")


def owned_backend(argv: list[str], path: Path, env: dict, health: str, seconds: int, halt, log: Path, hide: dict,
                  holder=None):
    """`served` on Windows: created inside an owned job from its first instruction, its end proven, never a zero
    count taken for an end. The GPU holder's note names its root before it runs and gets the proof."""

    import owned_job

    try:
        import psutil  # noqa: F401  (`vouched` reads the listeners with it)
    except ImportError:
        raise ValueError("psutil 이 설치되지 않았다 — `pip install -r requirements-chat.txt` 로 다시 설치한다") from None
    job, proven = owned_job.Job(), False

    def last() -> None:   # under the start's gate, through the resume: a stop accepted by now never runs it
        if halt.is_set():
            raise ValueError("사람이 멈췄다")
    try:
        with backend_log(log, hide, env) as (output, read_tail):
            try:
                root = job.start(argv, path, {**env, "PYTHONUNBUFFERED": "1"}, getattr(halt, "measure_desktop", None), output,
                                 before_resume=holder.root if holder is not None else None, last=last,
                                 gate=getattr(halt, "gate", None))
            except owned_job.Refused as exc:
                raise ValueError(f"백엔드 프로세스를 묶어 둘 수 없었다 — {exc}") from None
            finally:
                output.close()
            try:
                answering(lambda: job.code(root), lambda: vouched({m["pid"] for m in job.members()}, health),
                          health, seconds, halt, read_tail)
                halt.alive = lambda: job.code(root) is None
                yield
            finally:   # judged here, as the PC program's: a failed launch never hides an unended backend
                proof, proven = job.end(END_SECONDS), True
                if holder is not None:
                    holder.ended(proof)
                if not proof["clean"]:   # the owner's stop; the launch's own failure stays as its context
                    raise RuntimeError(f"백엔드를 끝내지 못했다 — {'; '.join(proof.get('reasons') or [])}")
    finally:
        # A start that failed after its process existed (rolled back, perhaps unconfirmed): its end is proven for
        # the holder too, so the next job never takes the lease over an exit nobody saw.
        try:
            if holder is not None and not proven and (job.roots or job.stray):
                holder.ended(job.end(END_SECONDS))
        except BaseException:
            if holder is not None:   # an end that could not be read leaves the note inconclusive
                import gpu_queue
                holder.ended(gpu_queue.UNREAD)
            raise
        finally:
            job.close()


def answers(health: str) -> int | None:
    """The status `health` itself answers with, or `None` when nothing does. A redirect is its status, never
    followed: whatever answers at the other end is not the backend being checked."""

    try:
        with NO_REDIRECT.open(health, timeout=3) as answer:
            return answer.status
    except urllib.error.HTTPError as exc:
        return exc.code
    except (urllib.error.URLError, OSError, ValueError):
        return None


class Unfollowed(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None   # urllib then raises `HTTPError` with the redirect's own status


NO_REDIRECT = urllib.request.build_opener(urllib.request.ProxyHandler({}), Unfollowed)   # loopback: never a proxy
def owned(proc: subprocess.Popen, health: str) -> bool:
    """Whether every process that accepts a connection to `health` (one connection to each address its host
    resolves to) is `proc` or a process it started: read off the accepted socket itself, whose remote port is
    the connection's own, so whichever listener the system picks is the one judged."""

    try:
        import psutil   # `requirements-chat.txt`; here, so a server without it still starts and refuses only this
    except ImportError:
        raise ValueError("psutil 이 설치되지 않았다 — `pip install -r requirements-chat.txt` 로 다시 설치한다") from None
    try:
        tree = {proc.pid, *(c.pid for c in psutil.Process(proc.pid).children(recursive=True))}
    except psutil.Error:
        return False
    return vouched(tree, health)


def vouched(tree: set[int], health: str, status: bool = False) -> bool:
    """Whether every process that accepts a connection to `health` is one of `tree`: `owned`'s read, and the PC
    program's, whose processes its job names (`running`). With `status`, each of those connections answers 200
    itself: the answer and the process behind it are never read off two connections."""

    import psutil   # `owned` and the program's launch have checked it is installed
    url = urlsplit(health)
    port, path = url.port or 80, (url.path or "/") + (f"?{url.query}" if url.query else "")
    seen = False
    try:
        for family, kind, _, _, address in socket.getaddrinfo(url.hostname, port, type=socket.SOCK_STREAM):
            with socket.socket(family, kind) as s:
                s.settimeout(3)
                try:
                    s.connect(address)
                except OSError:
                    continue   # nothing answers on this address: it cannot answer for the backend either
                if accepted_by(psutil, s.getpeername()[:2], s.getsockname()[:2]) not in tree:
                    return False
                if status:
                    s.sendall(f"GET {path} HTTP/1.1\r\nHost: {url.netloc}\r\nConnection: close\r\n\r\n".encode())
                    line = s.makefile("rb").readline(256).split()
                    if len(line) < 2 or line[1] != b"200":
                        return False
                seen = True
        return seen
    except (psutil.Error, OSError):
        return False


def accepted_by(psutil, server: tuple, client: tuple, seconds: float = 3.0) -> int | None:
    """The process holding the server side of the connection `client` made to `server`, matched on both ends'
    address and port (an IPv4-mapped address read as IPv4), or `None`. A connection still queued for `accept`
    has no owner on Linux yet, so the table is read again until one shows or `seconds` pass."""

    ip = lambda a: a.lower().removeprefix("::ffff:")   # noqa: E731
    deadline = time.monotonic() + seconds
    while True:
        pid = next((c.pid for c in psutil.net_connections("tcp") if c.laddr and c.raddr
                    and (ip(c.laddr.ip), c.laddr.port) == (ip(server[0]), server[1])
                    and (ip(c.raddr.ip), c.raddr.port) == (ip(client[0]), client[1])), None)
        if pid is not None or time.monotonic() > deadline:
            return pid
        time.sleep(0.1)


# -- Starting the PC program, in a run that builds one ----------------------------------------------------

def environment(spec: dict, plan: dict, launch_env: dict, env: dict, mode: str) -> dict:
    """The program's environment over the server's, as `Look.start` reads it: from the measurement's environment
    what a program needs to run (`RUNTIME`), under its launch settings, then the plan's inputs and the design's
    secrets, which `oneshot_measure.checked` keeps apart from the launch settings, then the mode, each name once to
    Windows. Every other name the server holds is dropped (`None`), so
    no credential the measurement does not name reaches the program, nor its log."""

    named = {x["env"].upper() for x in plan["inputs"]} | {n["env"].upper() for _, n in oneshot_needs.secret_needs(spec)}
    named -= DEV_ENV | {"ONESHOT_DEV_LOCK_HASH"}
    if mode == "dev":
        named |= DEV_ENV
    # defaults: a launch setting wins, `{data}` too; the download ceiling's proxy (plan 17) is no credential
    if any(k.upper() in DEV_ENV | {"ONESHOT_DEV_LOCK_HASH"} for k in launch_env):
        raise ValueError("개발자 점검 환경 변수는 서버에서 지정합니다.")
    runtime = {k: v for k, v in env.items() if k.upper() in RUNTIME | PROXY}
    merged: dict = {}
    for part in (runtime, launch_env, {k: v for k, v in env.items() if k.upper() in named}, {MODE: mode, **oneshot_runtime.shared_env(spec.get("repo"))}):
        for name, value in part.items():
            for old in [k for k in merged if k.upper() == name.upper()]:
                del merged[old]
            merged[name] = value
    kept = {k.upper() for k in merged}
    return {name: None for name in os.environ if name.upper() not in kept} | merged


class Captured:
    """The program's output, read off a pipe into memory and never written as it came: only its masked text
    reaches the disk. Its line endings are read as a text-mode read reads them (`\\r\\n` and `\\r` to `\\n`), and
    each piece is masked as it arrives by `common.Veil` with every spelling `oneshot_kept.spelled` gives a value:
    a tail some value could still start with, in JSON escapes too, is held back until it is known. The masked text
    keeps its last `LIMIT` characters. A tail still held when the output ends was cut off inside a value, and is
    never shown."""

    LIMIT = 1 << 20

    def __init__(self, hide: dict):
        read, write = os.pipe()
        self.writer, self._read = os.fdopen(write, "wb", buffering=0), os.fdopen(read, "rb", buffering=0)
        self.veil = Veil(spelled(hide))
        self.done, self.held, self.lock = "", "", threading.Lock()
        self.thread = threading.Thread(target=self._drain, daemon=True, name="oneshot-measure-app-output")
        self.thread.start()

    def _drain(self) -> None:
        decode = codecs.getincrementaldecoder("utf-8")(errors="replace").decode
        with self._read:
            while chunk := self._read.read(65536):
                self._add(decode(chunk))
        # Nothing follows a held tail: a character half written, a last `\\r`, anything added now could only make
        # it look settled, so the stream ends as it stands.

    def _add(self, text: str) -> None:
        text, self.held = self.held + text, ""
        if text.endswith("\r"):   # its `\\n` may be in the next chunk
            text, self.held = text[:-1], "\r"
        shown = self.veil.stream("app", text.replace("\r\n", "\n").replace("\r", "\n"), {})
        with self.lock:
            self.done = (self.done + shown)[-self.LIMIT:]

    def text(self, wait: float = 0) -> str:
        """What the program wrote so far, masked, without a tail a value could still start with; with `wait`, once
        every end that writes is closed."""

        if wait:
            self.writer.close()   # ours: the program's own copy closes when its job ends
            self.thread.join(wait)
        with self.lock:
            return self.done


def changed(build) -> str:
    """Why the frozen copy the server's own measurement passed is no longer there as it passed, or empty."""

    if not isinstance(build, dict) or not build.get("identity"):
        return "자동 실측을 통과한 PC 앱 빌드의 기록이 없다"
    try:
        return oneshot_desktop.altered(build)
    except (OSError, ValueError) as exc:
        return f"자동 실측을 통과한 PC 앱 빌드를 읽지 못했다 ({type(exc).__name__})"


def desktop_build(tree: Path, app: dict, root: Path, mode: str, passed: dict | None) -> dict:
    """Only the owner must reuse the exact frozen build that passed automatic measurement."""
    if mode == "owner":
        if why := changed(passed):
            raise RuntimeError(f"{why} — [자동 실측 시작]으로 다시 잰다")
        return passed
    target = {"run": app["run"], "installer": ""}
    if why := oneshot_desktop.built(tree, target):
        raise ValueError(why)
    into = root / "app"
    shutil.rmtree(into, ignore_errors=True)
    into.mkdir(parents=True)
    return oneshot_desktop.frozen(tree, target, into)


def desktop_command(spec, plan, build, root, data_dir, env, mode, *, probe_hash=None):
    data = data_dir or root / "data"
    data.mkdir(parents=True, exist_ok=True)
    launch, copy = build["launch"], Path(build["folder"])
    shared = oneshot_runtime.shared_env(spec.get("repo"))
    argv = [str(copy / launch["program"]), *(oneshot_desktop.expand(a, data, shared) for a in launch["args"])]
    extra = environment(spec, plan, {k: oneshot_desktop.expand(v, data, shared) for k, v in launch["env"].items()},
                        env, mode)
    if mode == "dev" and probe_hash:
        extra["ONESHOT_DEV_LOCK_HASH"] = probe_hash
    return data, argv, copy / launch["cwd"], extra


@contextmanager
def running(desktop, spec: dict, plan: dict, tree: Path, env: dict, halt, log: Path, hide: dict, mode: str,
            passed: dict | None = None, holder=None, root: Path | None = None, *, data_dir: Path | None = None,
            quiet: bool | None = None, probe_hash: str | None = None):
    """The frozen program started with the measurement's environment and answering `health` with 200 from a
    socket its job holds, for the block, which gets the frozen build; `ValueError` with the end of its log when it
    exits or does not answer in time. `auto` freezes the built HEAD's copy anew; `owner` starts the copy the
    server's own measurement `passed`, unchanged, never a new one. Ended with everything it started after, its
    log copied to `log` for the kept folder to mask. A desktop that cannot be opened or cleaned is the owner's
    to see to, never the build's (`RuntimeError`).

    Both real rounds use the interactive desktop. The server's own (`auto`: its measurement and the build's
    `serve_check`) are muted from before the program runs while the owner's setting says so (`muted`); the
    owner's round is always heard."""

    import desktop_session   # Windows only, as a PC app is
    import look_watch
    import owned_job

    app = plan["app"]
    if answers(app["health"]):   # whatever answers now is not the program about to start
        raise ValueError(f"`{app['health']}` 에 이미 다른 프로그램이 답한다 — 그 프로그램을 끄거나 `app.health` 의 포트를 바꾼다")
    root = root or folder(spec)
    build = desktop_build(tree, app, root, mode, passed)
    data, argv, cwd, extra = desktop_command(spec, plan, build, root, data_dir, env, mode, probe_hash=probe_hash)
    (root / "looks").mkdir(exist_ok=True)
    output, look = Captured(hide), None   # the program's output stays in memory until it is masked

    quiet = (mode == "auto" if quiet is None else quiet) and muted()
    watch = None

    def ready() -> None:   # the root still suspended: the holder told, then the muting in place before it runs
        if holder is not None:
            holder.root(look.record["jobs"]["app"]["root"])
        if watch is not None:
            watch.start(look.jobs["app"])

    def unmuted() -> None:   # a muting failure has ended the program already: its reason, never its exit's
        if watch is not None and watch.failure:
            raise ValueError(f"PC 프로그램의 소리를 막지 못해 멈췄다 — {watch.failure}")

    try:
        with desktop(root / "looks", f"measure-{mode}-{uuid.uuid4().hex[:12]}") as look:
            if quiet:
                watch = look_watch.Watch(look)
            halt.started = time.time()   # whatever this start writes into `data` is newer (`oneshot_state.redone`)
            try:
                try:
                    look.start("app", argv, cwd, extra, halt=halt, output=output.writer,
                               gate=getattr(halt, "gate", None), ready=ready)
                except owned_job.Unrunnable as exc:   # Windows would not run this program: the build's to fix
                    raise ValueError(f"PC 프로그램을 띄우지 못했다 — {masked(str(exc), hide)}") from None
                finally:
                    output.writer.close()   # the program holds its own end now
                job = look.jobs["app"]
                # The program's processes and data, for the watch on what it does (`oneshot_state`).
                halt.members, halt.finished, halt.data = job.members, job.finished, data
                deadline = time.monotonic() + app["seconds"]
                while True:
                    if halt.is_set():
                        raise ValueError("사람이 멈췄다")
                    unmuted()
                    if job.finished():
                        raise ValueError(f"PC 프로그램이 떠 있지 않고 끝났다 — {output.text(5)[-1500:].strip() or '(출력 없음)'}")
                    if answers(app["health"]) == 200:
                        pids = {m["pid"] for m in job.members()}
                        if not vouched(pids, app["health"]):
                            raise ValueError(f"`{app['health']}` 에 답한 것이 띄운 PC 프로그램이 아니다 — 같은 포트를 쓰는 "
                                             "다른 프로그램을 끈다")
                        if vouched(pids, app["health"], status=True):   # the 200 and its process, one connection
                            break
                    if time.monotonic() > deadline:
                        from . import oneshot_startup_timeout
                        tail = output.text()[-1500:].strip() or "(출력 없음)"
                        detail = oneshot_startup_timeout.observe(data, halt.started, job, (tree, build["folder"]), hide)
                        raise ValueError(f"PC 프로그램이 {app['seconds']}초 안에 `{app['health']}` 에 200 으로 답하지 "
                                         f"않았다 — {tail}{detail}")
                    time.sleep(1)
                for _ in range(10):   # a program up keeps its state file: a moment to write it, never an excuse
                    if not (why := oneshot_state.problem(data)):
                        break
                    time.sleep(1)
                else:
                    raise ValueError(why)
                halt.measure_desktop = look.record["desktop"]
                try:
                    yield build
                finally:
                    halt.measure_desktop = None
            finally:
                look.observe()
                job = look.jobs.get("app")
                if job is not None:
                    job.end(END_SECONDS)   # stop before unmuting and draining the pipe. The look proves exit.
                if watch is not None:   # muted to the program's end
                    watch.stop()
                try:   # only the masked text is ever written, here, for the kept folder
                    log.parent.mkdir(parents=True, exist_ok=True)
                    log.write_text(output.text(5), encoding="utf-8")
                except OSError:
                    pass   # no log is kept: the measurement says what it says without it
                unmuted()   # whatever the script made of a program the muting ended, the reason is the muting
        try:
            why = oneshot_desktop.altered(build)
        except (OSError, ValueError) as exc:   # the host could not read the copy: never shown as changed
            raise RuntimeError(f"PC 앱 사본을 다시 읽지 못했다 ({type(exc).__name__})") from None
        if why:   # it wrote beside itself: a pass would stand for a copy no longer there
            raise ValueError(f"PC 프로그램이 실행 중에 자기 사본을 바꿨다 — 쓰는 것은 모두 `{{data}}` 아래에 둔다 ({why})")
    except desktop_session.Halted:   # stopped before the program ran: never started
        raise ValueError("사람이 멈췄다") from None
    except desktop_session.Refused as exc:   # the desktop, never the build: opening it or cleaning it up
        unmuted()
        raise RuntimeError(f"PC 프로그램의 데스크톱을 열거나 치우지 못했다 — {masked(str(exc), hide)}. 남은 것은 "
                           f"`{root / 'looks'}` 에 있다 — 손으로 지운 뒤 다시 시작한다") from exc
    finally:
        if holder is not None and look is not None and (entry := look.record["jobs"].get("app")):
            import gpu_queue
            holder.ended(entry.get("proof") or gpu_queue.UNREAD, entry["members"])
        output.writer.close()   # a desktop refused before the start: the reader still ends
        if watch is not None:   # every other way out: stopped once more, a no-op after the first
            watch.stop()
