"""Admission of the installed ACP worker in its launcher's private Windows job."""

from contextlib import contextmanager
import ctypes as c
from ctypes import wintypes as w
from pathlib import Path
import json
import os
import shutil
import subprocess
import threading
import time
import uuid

from . import antigravity, antigravity_cli
from .antigravity_windows import Leases, RecoveryError, journal_directory
from common.paths import PACKAGED
from common.process import background_options


WORKER_ARGS = ["acp", "--worker", "--gemini_dir=.gemini", "--app_data_dir=antigravity-cli",
               "--cloud_code_endpoint=https://daily-cloudcode-pa.googleapis.com", "--disable_telemetry"]

GUARD_SOURCE = antigravity.GUARD.with_name("agy_native_guard.rs")
# Managed web calls go through the role's MCP executor, including when a native hook is unavailable.
PRIVATE_SETTINGS = {**antigravity_cli.PERMISSIONS, "permissions": {"deny": ["read_url(*)", "execute_url(*)"]}}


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
    if any(ch in path for ch in '\"\r\n$\x60%!?&|<>^'):
        raise ValueError("Gemini 검사기 경로에 지원하지 않는 셸 문자가 있습니다")
    command = f'"{Path(path).as_posix()}" {port}'
    return {antigravity.PROFILE: {"PreToolUse": [{"matcher": "*", "hooks": [
        {"type": "command", "command": command, "timeout": 10}]}]}}


class DebugEvent(c.Structure):
    # Windows x64 DEBUG_EVENT, including its aligned EXCEPTION_DEBUG_INFO union.
    _fields_ = [("code", w.DWORD), ("pid", w.DWORD), ("tid", w.DWORD), ("data", c.c_uint64 * 20)]


@contextmanager
def launch_inputs(repo):
    leases = Leases(journal_directory())
    leases.recover()
    antigravity.checked(repo)
    binary = antigravity_cli.executable(antigravity_cli.configured_path())
    relative_profile = Path(".gemini/antigravity-cli/settings.json")
    sid = "S-1-5-21-" + "-".join(str(int.from_bytes(uuid.uuid4().bytes[:4], "little")) for _ in range(4))
    runtime = Path(os.environ["LOCALAPPDATA"]).resolve() / "Temp" / ("wiki-agy-session-" + uuid.uuid4().hex)
    win = leases.win
    user_profile = Path.home() / relative_profile
    with win.handle(user_profile, access=0x80000000, share=1), win.launch_token(sid) as token, win.lifetime() as (name, job):
        if not antigravity_cli.permissions_match(json.loads(user_profile.read_bytes())):
            raise ValueError("PC 준비에서 Gemini 계정 설정 네 항목을 적용하세요")
        win.runtime_directory(runtime, sid)
        with win.handle(runtime, access=0x80) as directory:
            identity = win.file_identity(directory)
        try:
            env = antigravity_cli.runtime_environment(runtime)
            profile = Path(env["HOME"]) / relative_profile
            profile.parent.mkdir(parents=True)
            profile.write_text(json.dumps(PRIVATE_SETTINGS), encoding="utf-8")
            hook_file = runtime / antigravity.FILE
            hook_file.parent.mkdir()
            helper = runtime / "guard" / "agy_native_guard.exe"
            win.private_directory(helper.parent)
            if PACKAGED:
                shutil.copyfile(GUARD_SOURCE.with_suffix(".exe"), helper)
            else:
                build_guard(helper)
            yield leases, token, sid, name, job, binary, runtime, env, profile, helper
        finally:
            with win.handle(runtime, access=0x80) as directory:
                if not win.job_empty(name) or win.file_identity(directory) != identity:
                    raise RecoveryError("Cannot retire the private Gemini runtime")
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
    argv = [str(binary), "acp", "--process-per-session", "--disable-telemetry"]
    ready = threading.Event()
    streams, errors = [], []

    def supervise():
        try:
            with win.verified_image(binary, antigravity_cli.BUILD_SHA256) as image, win.suspended(
                token, sid, job, argv, cwd, env, debug_children=True,
            ) as (parent, pipes):
                def started():
                    streams.extend(pipes)
                    ready.set()
                _watch(win, sid, job, parent, argv, image, policy, started, stop, guard_argv, guard_image)
        except BaseException as exc:
            errors.append(exc)
        finally:
            policy.retire()
            ready.set()

    thread = threading.Thread(target=supervise, name="agy-worker-admission")
    thread.start()
    try:
        if not ready.wait(20):
            raise RecoveryError("The ACP parent admission timed out")
        if not streams:
            raise errors[0] if errors else RecoveryError("ACP parent exited before admission")
        yield streams
    finally:
        stop.set()
        thread.join()
        if errors:
            raise errors[0]


def _watch(win, sid, job, parent, argv, image, policy, started, stop, guard_argv, guard_image):
    k = win.k
    k.WaitForDebugEvent.argtypes = [c.POINTER(DebugEvent), w.DWORD]
    k.ContinueDebugEvent.argtypes = [w.DWORD, w.DWORD, w.DWORD]
    k.GetSystemDirectoryW.argtypes = [w.LPWSTR, w.UINT]
    directory = c.create_unicode_buffer(32768)
    if not 0 < k.GetSystemDirectoryW(directory, len(directory)) < len(directory):
        raise RecoveryError("Cannot locate the system console executable")
    console = Path(directory.value) / "conhost.exe"
    worker, failure, deadline = None, None, None
    consoles, guards, live = set(), set(), set()
    win.check(k.DebugSetProcessKillOnExit(True))
    if k.ResumeThread(parent.thread) != 1:
        raise RecoveryError("Cannot release the suspended ACP parent to admission")
    with win.handle(console, access=0x80000000, share=1) as console_image:
        image_id, console_id = win.file_identity(image), win.file_identity(console_image)
        guard_id = win.file_identity(guard_image)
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
                        args = _arguments(win, proc)
                        name = Path(args[0].removeprefix("\\??\\").removeprefix("\\\\?\\"))
                        if event.pid == parent.pid and image_key == image_id and args == argv:
                            started()
                        elif (worker is None and creator == parent.pid and image_key == image_id
                              and name == Path(argv[0]) and args[1:] == WORKER_ARGS):
                            policy.bind(event.pid, proc)
                            worker = event.pid
                        elif (worker in live and creator == worker and image_key == guard_id
                              and name == Path(guard_argv[0]) and args[1:] == guard_argv[1:]):
                            policy.bind_guard(event.pid, proc)
                            guards.add(event.pid)
                        elif (creator in live and creator in (parent.pid, worker) and creator not in consoles
                              and image_key == console_id and name == console and args[1:] == ["0x4"]):
                            consoles.add(creator)
                        else:
                            raise RecoveryError("ACP child did not match the documented image, parent and invocation")
                elif event.code == 5:
                    if event.pid in guards:
                        policy.release_guard(event.pid)
                        guards.remove(event.pid)
                    live.discard(event.pid)
                    if event.pid == parent.pid or event.pid == worker:
                        policy.retire()
                    if event.pid == parent.pid:
                        stop.set()
                elif event.code == 1 and event.data[0] & 0xffffffff != 0x80000003:
                    disposition = 0x80010001  # Let Windows deliver exceptions to the process.
            except BaseException as exc:
                failure = exc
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
