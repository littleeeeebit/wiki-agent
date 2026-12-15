"""Admission of the installed ACP worker in its launcher's private Windows job."""

from contextlib import closing, contextmanager
import ctypes as c
from ctypes import wintypes as w
import hashlib
from pathlib import Path
import json
import os
import re
import shutil
import sqlite3
import subprocess
import threading
import time
from urllib.parse import unquote, urlsplit
import uuid

from . import antigravity, antigravity_cli, antigravity_windows
from .antigravity_windows import Leases, RecoveryError
from common.paths import PACKAGED
from common.process import background_options


PARENT_ADMISSION_TIMEOUT = 45.0
WORKER_ARGS = ["acp", "--worker", "--gemini_dir=.gemini", "--app_data_dir=antigravity-cli",
               "--cloud_code_endpoint=https://daily-cloudcode-pa.googleapis.com", "--disable_telemetry"]

GUARD_SOURCE = antigravity.GUARD.with_name("agy_native_guard.rs")
# Managed web calls go through the role's MCP executor, including when a native hook is unavailable.
PRIVATE_SETTINGS = {**antigravity_cli.PERMISSIONS, "permissions": {"deny": ["read_url(*)", "execute_url(*)"]}}


_guard_lock = threading.Lock()
_SESSION_ID = re.compile(r"[a-zA-Z0-9_-]{8,128}")


def _local_store(folder: str) -> Path:
    base = Path(os.environ["WIKI_DATA_HOME"]).expanduser().resolve() if os.environ.get("WIKI_DATA_HOME") else Path(os.environ["LOCALAPPDATA"]).resolve()
    return base / folder


def ensure_guard(destination: Path) -> None:
    """Copy a source-hash-verified native guard binary into this launch's private directory."""
    if PACKAGED:
        shutil.copyfile(GUARD_SOURCE.with_suffix(".exe"), destination)
        return
    source_hash = hashlib.sha256(GUARD_SOURCE.read_bytes()).hexdigest()[:16]
    cache_dir = _local_store("wiki-agent-agy-cache")
    cached = cache_dir / f"agy_native_guard-{source_hash}.exe"
    with _guard_lock:
        if not cached.is_file():
            cache_dir.mkdir(parents=True, exist_ok=True)
            staged = cache_dir / f".agy_native_guard-{uuid.uuid4().hex}.exe"
            try:
                build_guard(staged)
                staged.replace(cached)
            finally:
                staged.unlink(missing_ok=True)
    shutil.copyfile(cached, destination)


def _session_store(session_id: str) -> Path | None:
    if not isinstance(session_id, str) or not _SESSION_ID.fullmatch(session_id):
        return None
    return _local_store("wiki-agent-agy-sessions") / session_id


def _blob_fields(blob: bytes):
    """Yield complete length-delimited protobuf fields, stopping at malformed input."""
    pos = 0

    def varint():
        nonlocal pos
        value = 0
        for shift in range(0, 64, 7):
            byte = blob[pos]
            pos += 1
            value |= (byte & 127) << shift
            if byte < 128:
                return value
        raise ValueError("Invalid protobuf varint")

    try:
        while pos < len(blob):
            field, wire = divmod(varint(), 8)
            if not field:
                return
            if wire == 0:
                varint()
            elif wire == 2:
                size = varint()
                if size > len(blob) - pos:
                    return
                yield field, blob[pos:pos + size]
                pos += size
            elif wire in (1, 5):
                pos += 8 if wire == 1 else 4
            else:
                return
    except (IndexError, ValueError):
        return


def _legacy_names(blob: bytes, parent: Path):
    # ACP stores the workspace URI in fields 1.1 and 7. Ignore all other strings.
    expected = os.path.normcase(unquote(urlsplit(parent.as_uri()).path))
    for field, value in _blob_fields(blob):
        if field == 1:
            values = (data for key, data in _blob_fields(value) if key == 1)
        elif field == 7:
            values = (value,)
        else:
            continue
        for raw in values:
            if not raw.startswith(b"file:///") or any(b < 32 for b in raw):
                continue
            try:
                uri = urlsplit(raw.decode("utf-8"))
                folder, _, name = unquote(uri.path, errors="strict").rpartition("/")
            except ValueError:
                continue
            if not uri.query and not uri.fragment and os.path.normcase(folder) == expected:
                yield name


def restored_runtimes(session_id: str, parent: Path, repo: Path | None = None) -> tuple[Path, ...]:
    saved = _session_store(session_id)
    if saved is None:
        return ()
    db = saved / "conversations" / f"{session_id}.db"
    if not db.is_file():
        return ()
    parent = parent.resolve()
    try:
        meta = json.loads((saved / "meta.json").read_bytes())
    except FileNotFoundError:
        # Legacy ACP stores workspace URIs inside a binary protobuf.
        try:
            with closing(sqlite3.connect(db.as_uri() + "?mode=ro&immutable=1", uri=True)) as conn:
                row = conn.execute("SELECT data FROM trajectory_metadata_blob WHERE id='main'").fetchone()
        except sqlite3.Error:
            return ()
        if not row or not isinstance(row[0], bytes):
            return ()
        names = _legacy_names(row[0], parent)
    except (OSError, ValueError):
        return ()
    else:
        if not isinstance(meta, dict) or not isinstance(meta.get("runtimes"), list):
            return ()
        names = [meta.get("origin_runtime"), *meta["runtimes"]]
    paths = []
    for name in names:
        if isinstance(name, str) and antigravity.RUNTIME_NAME.fullmatch(name):
            path = parent / name
            if path != repo and path not in paths and path.resolve() == path:
                paths.append(path)
                if len(paths) == 128:
                    break
    return tuple(paths)


def restore_conversation(runtime: Path, session_id: str) -> bool:
    """Restore only this session's conversation database and brain folder into a fresh private runtime."""
    saved = _session_store(session_id)
    if saved is None:
        return False
    db = saved / "conversations" / f"{session_id}.db"
    if not db.is_file():
        return False
    target = runtime / "home/.gemini/antigravity-cli"
    (target / "conversations").mkdir(parents=True, exist_ok=True)
    shutil.copyfile(db, target / "conversations" / f"{session_id}.db")
    brain = saved / "brain" / session_id
    if brain.is_dir():
        shutil.copytree(brain, target / "brain" / session_id, dirs_exist_ok=True)
    return True


def save_conversation(runtime: Path, session_id: str) -> bool:
    """Persist only this session's conversation database and brain folder; never copy settings or credentials."""
    saved = _session_store(session_id)
    if saved is None:
        return False
    src_root = runtime / "home/.gemini/antigravity-cli"
    src_db = src_root / "conversations" / f"{session_id}.db"
    if not src_db.is_file():
        return False
    prior = restored_runtimes(session_id, runtime.parent)
    conv_dir = saved / "conversations"
    conv_dir.mkdir(parents=True, exist_ok=True)
    staged = conv_dir / f".{session_id}-{uuid.uuid4().hex}.db"
    try:
        # SQLite backup safely captures WAL-mode state even if the worker still holds the file open.
        with closing(sqlite3.connect(src_db.as_uri() + "?mode=ro", uri=True)) as source, closing(sqlite3.connect(staged)) as dest:
            source.backup(dest)
        staged.replace(conv_dir / f"{session_id}.db")
    except sqlite3.Error as exc:
        raise OSError("Gemini 대화 백업에 실패했습니다") from exc
    finally:
        staged.unlink(missing_ok=True)
    names = list(dict.fromkeys(p.name for p in (*prior, runtime)))
    meta = {"origin_runtime": names[0], "runtimes": names[:1] + names[1:][-127:]}
    staged_meta = staged.with_suffix(".json")
    try:
        staged_meta.write_text(json.dumps(meta), encoding="utf-8")
        staged_meta.replace(saved / "meta.json")
    finally:
        staged_meta.unlink(missing_ok=True)
    src_brain = src_root / "brain" / session_id
    if src_brain.is_dir():
        dst_brain = saved / "brain" / session_id
        dst_brain.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(src_brain, dst_brain, dirs_exist_ok=True)
    return True


def build_guard(destination):
    rustc = shutil.which("rustc")
    if not rustc:
        raise FileNotFoundError("소스 빌드에서 Gemini 검사기를 만들려면 Windows Rust 도구가 필요합니다")
    subprocess.run([rustc, str(GUARD_SOURCE), "--edition=2021", "--target=x86_64-pc-windows-msvc",
                    "--remap-path-prefix", f"{GUARD_SOURCE.parent}=tool",
                    "-C", "opt-level=s", "-C", "target-feature=+crt-static", "-C", "panic=abort",
                    "-C", "link-arg=/DEPENDENTLOADFLAG:0x800", "-C", "link-arg=/DEBUG:NONE",
                    "-o", str(destination)], check=True, timeout=60, **background_options())
    result = subprocess.run([str(destination)], input=b"", capture_output=True, timeout=5, check=True,
                            **background_options())
    if json.loads(result.stdout) != {"decision": "deny"}:
        raise RecoveryError("The built guard did not deny an unbound invocation")


def guard_wiring(argv):
    path, port = argv
    if not port.isascii() or not port.isdigit() or not 0 < int(port) <= 65535:
        raise ValueError("Gemini 검사기 포트가 유효하지 않습니다")
    if any(ch in path for ch in '\"\r\n$\x60%!?&|<>^;'):
        raise ValueError("Gemini 검사기 경로에 지원하지 않는 셸 문자가 있습니다")
    text = str(Path(path))
    command = f'"{text}" {port}' if " " in text else f"{text} {port}"
    return {antigravity.PROFILE: {"PreToolUse": [{"matcher": "*", "hooks": [
        {"type": "command", "command": command, "timeout": 10}]}]}}


class DebugEvent(c.Structure):
    # Windows x64 DEBUG_EVENT, including its aligned EXCEPTION_DEBUG_INFO union.
    _fields_ = [("code", w.DWORD), ("pid", w.DWORD), ("tid", w.DWORD), ("data", c.c_uint64 * 20)]


@contextmanager
def launch_inputs(repo, *, check_wiring=True, instructions="", resume_id=None, on_close=None):
    leases = Leases(antigravity_windows.journal_directory())
    leases.recover()
    if check_wiring:
        antigravity.checked(repo)
    binary = antigravity_cli.executable(antigravity_cli.configured_path())
    relative_profile = Path(".gemini/antigravity-cli/settings.json")
    sid = "S-1-5-21-" + "-".join(str(int.from_bytes(uuid.uuid4().bytes[:4], "little")) for _ in range(4))
    runtime = (Path(os.environ["LOCALAPPDATA"]) / "Temp").resolve() / ("wiki-agy-session-" + uuid.uuid4().hex)
    win = leases.win
    with win.launch_token(sid) as token, win.lifetime() as (name, job):
        win.runtime_directory(runtime, sid)
        with win.handle(runtime, access=0x80) as directory:
            identity = win.file_identity(directory)
        try:
            env = antigravity_cli.runtime_environment(runtime)
            profile = Path(env["HOME"]) / relative_profile
            profile.parent.mkdir(parents=True)
            profile.write_text(json.dumps(PRIVATE_SETTINGS), encoding="utf-8")
            config_dir = profile.parent.parent / "config"
            config_dir.mkdir()
            (config_dir / "mcp_config.json").write_text('{"mcpServers":{}}', encoding="utf-8")
            if resume_id:
                restore_conversation(runtime, resume_id)
            hook_file = runtime / antigravity.FILE
            hook_file.parent.mkdir()
            (hook_file.parent / "mcp_config.json").write_text('{"mcpServers":{}}', encoding="utf-8")
            if instructions:
                (runtime / "AGENTS.md").write_text(instructions, encoding="utf-8")
            helper = runtime / "guard" / "agy_native_guard.exe"
            win.private_directory(helper.parent)
            ensure_guard(helper)
            yield leases, token, sid, name, job, binary, runtime, env, profile, helper
        finally:
            with win.handle(runtime, access=0x80) as directory:
                if not win.job_empty(name) or win.file_identity(directory) != identity:
                    raise RecoveryError("Cannot retire the private Gemini runtime")
            if on_close is not None:
                try:
                    on_close(runtime)
                except OSError:
                    pass
            with leases.locked():
                if any(Path(obj["path"]).is_relative_to(runtime) for obj in leases.read()["objects"].values()):
                    raise RecoveryError("Gemini runtime still contains a journaled lease object")
            shutil.rmtree(runtime)


def _parent(win, process):
    basic = (c.c_size_t * 6)()
    size = w.ULONG()
    query = win.nt.NtQueryInformationProcess
    query.argtypes = [w.HANDLE, c.c_int, c.c_void_p, w.ULONG, c.POINTER(w.ULONG)]
    if query(process, 0, basic, c.sizeof(basic), c.byref(size)) or size.value != c.sizeof(basic):
        raise RecoveryError("Cannot verify the creator of the ACP process")
    return basic[5]


def _arguments(win, process):
    parse = c.WinDLL("shell32").CommandLineToArgvW
    parse.argtypes = [w.LPCWSTR, c.POINTER(c.c_int)]
    parse.restype = c.POINTER(w.LPWSTR)
    length = c.c_int()
    args = parse(win.command_line(process), c.byref(length))
    win.check(args)
    try:
        if not 1 <= length.value <= 16:
            raise RecoveryError("Unexpected ACP child invocation")
        return [args[i] for i in range(length.value)]
    finally:
        win.k.LocalFree(args)


@contextmanager
def worker_session(win, token, sid, job, binary, cwd, env, policy, stop, guard_argv, guard_image):
    """Own the debug thread throughout ACP I/O. Only the documented worker receives the grant."""
    if stop.is_set():
        policy.retire()
        raise RecoveryError("ACP parent exited before admission")
    argv = [str(binary), "acp", "--process-per-session", "--disable-telemetry"]
    ready = threading.Event()
    streams, errors = [], []
    stage = "create-process"

    def set_stage(value):
        nonlocal stage
        stage = value

    def supervise():
        try:
            if stop.is_set():
                return
            with win.suspended(
                token, sid, job, argv, cwd, env, image=image, debug_children=True,
            ) as (parent, pipes):
                set_stage("resume-parent")

                def started():
                    set_stage("admitted")
                    streams.extend(pipes)
                    ready.set()
                _watch(win, sid, job, parent, argv, image, policy, started, stop, guard_argv, guard_image, set_stage)
        except BaseException as exc:
            errors.append(exc)
        finally:
            policy.retire()
            ready.set()

    with win.verified_image(binary) as image:
        thread = threading.Thread(target=supervise, name="agy-worker-admission")
        start = time.monotonic()
        thread.start()
        try:
            while not stop.is_set() and not ready.wait(0.05):
                elapsed = time.monotonic() - start
                if elapsed >= PARENT_ADMISSION_TIMEOUT and not stop.is_set():
                    raise RecoveryError(f"ACP 부모 프로세스 진입 시간 초과 (단계: {stage}, {elapsed:.1f}초)")
            admitted = bool(streams) and not stop.is_set()
            if admitted:
                yield streams
        finally:
            stop.set()
            thread.join()
        if errors:
            raise errors[0]
        if not admitted:
            raise RecoveryError("ACP parent exited before admission")


def _is_hook_shell_args(args, raw_cmd, guard_argv) -> bool:
    if any(ch in raw_cmd for ch in "&|<>^;\r\n"):
        return False
    idx = 1
    while idx < len(args) and args[idx].lower() in {"/d", "/s", "/q"}:
        idx += 1
    if idx + 1 >= len(args) or args[idx].lower() != "/c":
        return False
    rest = args[idx + 1:]
    guard_path = Path(guard_argv[0]).resolve()
    if len(rest) == 1:
        text = rest[0].strip()
        if text.startswith('"'):
            end = text.find('"', 1)
            if end == -1:
                return False
            exe, tail = text[1:end], text[end + 1:].strip().split()
        else:
            parts = text.split()
            if not parts:
                return False
            exe, tail = parts[0], parts[1:]
        return bool(exe) and Path(exe).resolve() == guard_path and tail == guard_argv[1:]
    return Path(rest[0]).resolve() == guard_path and rest[1:] == guard_argv[1:]


def _watch(win, sid, job, parent, argv, image, policy, started, stop, guard_argv, guard_image, set_stage):
    k = win.k
    k.WaitForDebugEvent.argtypes = [c.POINTER(DebugEvent), w.DWORD]
    k.ContinueDebugEvent.argtypes = [w.DWORD, w.DWORD, w.DWORD]
    k.GetSystemDirectoryW.argtypes = [w.LPWSTR, w.UINT]
    directory = c.create_unicode_buffer(32768)
    if not 0 < k.GetSystemDirectoryW(directory, len(directory)) < len(directory):
        raise RecoveryError("Cannot locate the system console executable")
    console = Path(directory.value) / "conhost.exe"
    cmd_exe = Path(directory.value) / "cmd.exe"
    worker, failure, deadline = None, None, None
    consoles, guards, hook_shells, live = set(), set(), set(), set()
    win.check(k.DebugSetProcessKillOnExit(True))
    if k.ResumeThread(parent.thread) != 1:
        raise RecoveryError("Cannot release the suspended ACP parent to admission")
    set_stage("wait-create-event")
    with win.handle(console, access=0x80000000, share=1) as console_image, win.handle(
            cmd_exe, access=0x80000000, share=1) as cmd_image:
        image_id, console_id = win.file_identity(image), win.file_identity(console_image)
        cmd_id, guard_id = win.file_identity(cmd_image), win.file_identity(guard_image)
        while True:
            if stop.is_set() and deadline is None:
                policy.retire()
                win.check(k.TerminateJobObject(job, 130))
                deadline = time.monotonic() + 5
            if deadline is not None and time.monotonic() >= deadline:
                raise RecoveryError("ACP descendants did not retire") from failure
            event = DebugEvent()
            if not k.WaitForDebugEvent(c.byref(event), 50):
                if c.get_last_error() == 121:  # No debug event before the timeout.
                    if stop.is_set() and not live and win.job_count(job) == 0:
                        break
                    continue
                raise c.WinError(c.get_last_error())
            file = event.data[0] if event.code in (3, 6) else 0
            disposition = 0x10002
            try:
                if event.code == 3:
                    live.add(event.pid)
                    if stop.is_set():
                        win.check(k.TerminateJobObject(job, 130))
                    else:
                        proc = event.data[1]
                        win.check_job_token(proc, job, sid)
                        image_key = win.file_identity(file)
                        creator = _parent(win, proc)
                        raw_cmd = win.command_line(proc)
                        args = _arguments(win, proc)
                        name = Path(args[0].removeprefix("\\??\\").removeprefix("\\\\?\\"))
                        is_hook_shell = (
                            worker in live and creator == worker and image_key == cmd_id
                            and (name.resolve() == cmd_exe.resolve() if name.is_absolute() else name.name.lower() in {"cmd", "cmd.exe"})
                            and _is_hook_shell_args(args, raw_cmd, guard_argv)
                        )
                        if event.pid == parent.pid and image_key == image_id and args == argv:
                            started()
                        elif (worker is None and creator == parent.pid and image_key == image_id
                              and name == Path(argv[0]) and args[1:] == WORKER_ARGS):
                            policy.bind(event.pid, proc)
                            worker = event.pid
                        elif is_hook_shell:
                            hook_shells.add(event.pid)
                        elif (creator in live and (creator == worker or creator in hook_shells)
                              and image_key == guard_id
                              and Path(name).resolve() == Path(guard_argv[0]).resolve() and args[1:] == guard_argv[1:]):
                            policy.bind_guard(event.pid, proc)
                            guards.add(event.pid)
                        elif (creator in live and (creator in (parent.pid, worker) or creator in hook_shells or creator in guards)
                              and creator not in consoles
                              and image_key == console_id and name == console and args[1:] == ["0x4"]):
                            consoles.add(creator)
                        else:
                            raise RecoveryError(
                                f"ACP child did not match the documented image, parent and invocation "
                                f"(pid={event.pid}, parent={creator}, is_cmd={image_key == cmd_id}, "
                                f"is_guard={image_key == guard_id}, is_console={image_key == console_id}, "
                                f"args={args!r})"
                            )
                elif event.code == 5:
                    if event.pid in guards:
                        policy.release_guard(event.pid)
                        guards.remove(event.pid)
                    hook_shells.discard(event.pid)
                    consoles.discard(event.pid)
                    live.discard(event.pid)
                    if event.pid == parent.pid or event.pid == worker:
                        policy.retire()
                    if event.pid == parent.pid:
                        stop.set()
                elif event.code == 1 and event.data[0] & 0xffffffff != 0x80000003:
                    disposition = 0x80010001  # Let Windows deliver exceptions to the process.
            except BaseException as exc:
                failure = exc
                policy.supervisor_error = f"{type(exc).__name__}: {exc}"
                policy.retire()
                win.check(k.TerminateJobObject(job, 1260))  # Terminate before continuing the creation event.
                stop.set()
            finally:
                if file:
                    k.CloseHandle(file)
            win.check(k.ContinueDebugEvent(event.pid, event.tid, disposition))
            if event.code == 5 and not live and stop.is_set() and win.job_count(job) == 0:
                break
    if failure:
        raise failure
