"""Admission of the installed ACP worker in its launcher's private Windows job."""

from contextlib import contextmanager
import ctypes as c
from ctypes import wintypes as w
from pathlib import Path
import json
import os
import shutil
import sys
import threading
import time
import uuid

from . import antigravity, antigravity_cli
from .antigravity_windows import Leases, RecoveryError, journal_directory


WORKER_ARGS = ["acp", "--worker", "--gemini_dir=.gemini", "--app_data_dir=antigravity-cli",
               "--cloud_code_endpoint=https://daily-cloudcode-pa.googleapis.com", "--disable_telemetry"]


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
    if not antigravity_cli.permissions_match(json.loads((Path.home() / relative_profile).read_text(encoding="utf-8"))):
        raise ValueError("PC 준비에서 Gemini 계정 설정 네 항목을 적용하세요")
    sid = "S-1-5-21-" + "-".join(str(int.from_bytes(uuid.uuid4().bytes[:4], "little")) for _ in range(4))
    runtime = Path(os.environ["LOCALAPPDATA"]).resolve() / "Temp" / ("wiki-agy-session-" + uuid.uuid4().hex)
    win = leases.win
    with win.launch_token(sid) as token, win.lifetime() as (name, job):
        win.runtime_directory(runtime, sid)
        with win.handle(runtime, access=0x80) as directory:
            identity = win.file_identity(directory)
        try:
            env = antigravity_cli.runtime_environment(runtime)
            profile = Path(env["HOME"]) / relative_profile
            profile.parent.mkdir(parents=True)
            profile.write_text(json.dumps(antigravity_cli.PERMISSIONS), encoding="utf-8")
            hooks = {}
            antigravity.configure(hooks, sys.executable)
            hook_file = runtime / antigravity.FILE
            hook_file.parent.mkdir()
            hook_file.write_text(json.dumps(hooks), encoding="utf-8")
            yield leases, token, sid, name, job, binary, runtime, env, profile
        finally:
            with win.handle(runtime, access=0x80) as directory:
                if not win.job_empty(name) or win.file_identity(directory) != identity:
                    raise RecoveryError("Cannot retire the private Gemini runtime")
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
def worker_session(win, token, sid, job, binary, cwd, env, policy, stop):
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
                _watch(win, sid, job, parent, argv, image, policy, started, stop)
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


def _watch(win, sid, job, parent, argv, image, policy, started, stop):
    k = win.k
    k.WaitForDebugEvent.argtypes = [c.POINTER(DebugEvent), w.DWORD]
    k.ContinueDebugEvent.argtypes = [w.DWORD, w.DWORD, w.DWORD]
    k.GetSystemDirectoryW.argtypes = [w.LPWSTR, w.UINT]
    directory = c.create_unicode_buffer(32768)
    if not 0 < k.GetSystemDirectoryW(directory, len(directory)) < len(directory):
        raise RecoveryError("Cannot locate the system console executable")
    console = Path(directory.value) / "conhost.exe"
    worker, failure, deadline = None, None, None
    consoles, live = set(), set()
    win.check(k.DebugSetProcessKillOnExit(True))
    if k.ResumeThread(parent.thread) != 1:
        raise RecoveryError("Cannot release the suspended ACP parent to admission")
    with win.handle(console, access=0x80000000, share=1) as console_image:
        image_id, console_id = win.file_identity(image), win.file_identity(console_image)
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
                        elif (creator in live and creator in (parent.pid, worker) and creator not in consoles
                              and image_key == console_id and name == console and args[1:] == ["0x4"]):
                            consoles.add(creator)
                        else:
                            raise RecoveryError("ACP child did not match the documented image, parent and invocation")
                elif event.code == 5:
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
