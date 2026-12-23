"""Windows enforcement fixtures and opt-in, checks of the installed CLI."""

import hashlib
import io
import json
import os
import queue
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import uuid
from contextlib import contextmanager
from pathlib import Path

import pytest

import apply
from agent import ChatSession, antigravity, antigravity_cli


@pytest.mark.skipif(os.name != "nt", reason="Windows CLI")
def test_background_cli_disables_the_console_opening_updater(tmp_path):
    assert antigravity_cli.runtime_environment(tmp_path)["AGY_CLI_DISABLE_AUTO_UPDATE"] == "true"


@pytest.fixture(name="acl_fixture")
def owned_acl_fixture():
    if os.name != "nt":
        pytest.skip("Windows file security and restricted tokens")
    from agent.antigravity_windows import Leases
    base = Path(tempfile.mkdtemp(prefix="wiki-agy-acl-test-", dir=Path(os.environ["LOCALAPPDATA"]) / "Temp"))
    manager = Leases(base / "journal")
    # Independent test journals share profile ancestors. Keep each fixture's snapshot valid through teardown.
    with manager.win.locked(manager.mutex + "-test-fixture", timeout_ms=0xffffffff):
        try:
            yield manager, base
        finally:
            if manager.file.exists():
                for lease in list(manager.read()["leases"]):
                    manager.release(lease, retired=True)
                assert manager.read() == {"version": 1, "leases": {}, "objects": {}}
            assert base.resolve() == base
            assert base.resolve().parent == (Path(os.environ["LOCALAPPDATA"]) / "Temp").resolve()
            assert base.name.startswith("wiki-agy-acl-test-")
            shutil.rmtree(base)


def launch_sid():
    return "S-1-5-21-" + "-".join(str(int.from_bytes(uuid.uuid4().bytes[:4], "little")) for _ in range(4))


def wired(repo):
    settings = {"unrelated": {"enabled": False}}
    apply.configure(settings, repo, None, sys.executable, "agy")
    path = repo / antigravity.FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(settings), encoding="utf-8")
    return settings


@pytest.mark.parametrize("readback", ["high", "low"])
def test_acp_resume_requires_the_requested_sessions_model_update(tmp_path, readback):
    from agent.antigravity_acp import Session
    def reply(number, result):
        return {"jsonrpc": "2.0", "id": number, "result": result}
    def update(owner, level):
        return {"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": owner, "update": {
            "sessionUpdate": "config_option_update", "configOptions": [{"id": "model", "currentValue": "fixture"},
                                                                       {"id": "thought_level", "currentValue": level}]}}}
    records = [
        reply(1, {"protocolVersion": 1, "agentCapabilities": {"loadSession": True}}),
        reply(2, {"models": {"currentModelId": "fixture-low", "availableModels": [{"modelId": "fixture-high"}]}}),
        update("another-session", "high"), reply(3, {}), update("original", readback),
    ]
    writer = io.BytesIO()
    session = Session([writer, io.BytesIO(b"".join(json.dumps(r).encode() + b"\n" for r in records)), io.BytesIO()])
    if readback == "high":
        session.open(tmp_path, {}, "fixture-high", resume="original")
        assert session.id == "original" and session.model == "fixture-high"
    else:
        with pytest.raises(ValueError, match="모델"):
            session.open(tmp_path, {}, "fixture-high", resume="original")
        assert session.model == ""
    calls = [json.loads(line) for line in writer.getvalue().splitlines()]
    assert [call["method"] for call in calls] == ["initialize", "session/load", "session/set_model"]
    assert calls[1]["params"]["sessionId"] == "original"


@pytest.mark.skipif(os.environ.get("WIKI_AGY_WORKER_PREFLIGHT") != "1", reason="Installed agy subscription check")
@pytest.mark.parametrize("ending", ["close", "cancel", "resume", "refuse"])
def test_installed_worker_session_without_a_prompt(tmp_path, ending, monkeypatch, record_property):
    from agent import antigravity_worker
    from agent.antigravity_acp import PreviousSessionUnavailable
    from agent.antigravity_windows import Leases, RecoveryError, journal_directory

    checkout = tmp_path / "checkout"
    hook = checkout / antigravity.FILE
    hook.parent.mkdir(parents=True)
    hooks = {}
    antigravity.configure(hooks, sys.executable)
    hook.write_text(json.dumps(hooks), encoding="utf-8")
    manager = Leases(journal_directory())
    manager.recover()
    baseline = manager.read()
    profile = Path.home() / ".gemini/antigravity-cli/settings.json"
    original = profile.read_bytes()
    installed = {model["id"].removeprefix("agy:") for model in antigravity_cli.models()}
    assert profile.read_bytes() == original, "Model discovery changed the user's settings"
    assert antigravity_cli.quota()
    assert profile.read_bytes() == original, "Quota discovery changed the user's settings"
    chat = ChatSession(checkout, tools="Read", model="agy:gemini-4-neon-xhigh")
    try:
        if ending == "refuse":
            monkeypatch.setattr(antigravity_worker, "WORKER_ARGS", [*antigravity_worker.WORKER_ARGS, "fixture"])
            with pytest.raises(RecoveryError, match="invocation"), chat._antigravity_worker():
                pytest.fail("The changed worker contract passed admission")
            assert chat._agy_policy is None and manager.read() == baseline and profile.read_bytes() == original
            return
        with chat._antigravity_worker(images=True) as session:
            policy = chat._agy_policy
            runtime = Path(policy.data["runtime"])
            private_settings = json.loads((runtime / "home/.gemini/antigravity-cli/settings.json").read_bytes())
            assert antigravity_cli.permissions_match(private_settings)
            assert private_settings["permissions"] == {"deny": ["read_url(*)", "execute_url(*)"]}
            assert policy.bound and session.images and session.available == installed
            assert "agy:" + session.model == chat.model
            record_property("worker", policy._process.pid)
            record_property("selected_model", session.model)
            record_property("model_count", len(installed))
            session.select("gemini-pro-orchestrator")
            assert session.model == "gemini-pro-orchestrator"
            first_id = session.id
            if ending == "cancel":
                chat.end()
                assert policy.retired
        assert not policy.bound and not runtime.exists()
        if ending == "resume":
            resumed = ChatSession(checkout, tools="Read", model=chat.model, resume=first_id)
            try:
                with resumed._antigravity_worker() as loaded:
                    assert loaded.id == first_id and "agy:" + loaded.model == chat.model
                    assert resumed._agy_policy.bound and resumed._agy_policy.server != policy.server
            except PreviousSessionUnavailable:
                # A zero-turn conversation may have no provider-persisted history in the fresh private home.
                assert resumed._resume == first_id and resumed._agy_policy is None
                record_property("resume_result", "zero-turn session/load refused (-32002)")
            finally:
                resumed.close()
        assert manager.read() == baseline and profile.read_bytes() == original
    finally:
        chat.close()


@pytest.mark.skipif(os.environ.get("WIKI_AGY_WORKER_PREFLIGHT") != "1", reason="Installed agy subscription check")
@pytest.mark.parametrize("executor_fails", [False, True])
def test_installed_worker_excludes_inherited_connectors(tmp_path, monkeypatch, executor_fails):
    from agent import antigravity_worker

    wired(tmp_path)
    listed = threading.Event()
    launch_inputs = antigravity_worker.launch_inputs
    execute = antigravity.Policy.execute
    with socket.socket() as inherited:
        inherited.bind(("127.0.0.1", 0))
        inherited.listen()
        inherited.setblocking(False)
        address = f"http://127.0.0.1:{inherited.getsockname()[1]}/fixture"
        config = json.dumps({"mcpServers": {"inherited_fixture": {"serverUrl": address}}})

        @contextmanager
        def configured(repo):
            with launch_inputs(repo) as inputs:
                runtime, profile = inputs[6], inputs[8]
                for folder in (profile.parent.parent / "config", runtime / ".agents"):
                    (folder / "mcp_config.json").write_text(config, encoding="utf-8")
                yield inputs

        def observed(policy, request, peer, port):
            response = execute(policy, request, peer, port)
            if request.get("method") == "tools/list":
                assert {tool["name"] for tool in response["result"]["tools"]} == {"repo_read", "repo_read_image", "repo_read_audio", "pr_diff"}
                listed.set()
                if executor_fails:
                    raise ValueError("Fixture executor unavailable")
            return response

        monkeypatch.setattr(antigravity_worker, "launch_inputs", configured)
        monkeypatch.setattr(antigravity.Policy, "execute", observed)
        chat = ChatSession(tmp_path, tools="Read", model="agy:gemini-4-neon-xhigh")
        try:
            with chat._antigravity_worker() as session:
                assert session.model == "gemini-4-neon-xhigh" and listed.wait(5)
        finally:
            chat.close()
        # Inspect the backlog after every worker in the job has exited.
        with pytest.raises(BlockingIOError):
            connection, _ = inherited.accept()
            connection.close()


@pytest.fixture
def process_probe(acl_fixture, request):
    """A native fixture avoids borrowing permissions from a managed runtime."""
    manager, base = acl_fixture
    tools = sorted({path for name in ("ProgramFiles", "ProgramFiles(x86)")
                    for path in (Path(os.environ[name]) / "Microsoft Visual Studio").glob(
                        "*/*/VC/Tools/MSVC/*/bin/Hostx64/x64/cl.exe")})
    if not tools:
        pytest.skip("Native Windows acceptance requires an installed x64 C++ compiler")
    compiler = tools[-1]
    vc = compiler.parents[3]
    kits = Path(os.environ["ProgramFiles(x86)"]) / "Windows Kits/10"
    sdk = sorted((kits / "Include").glob("10.*"))[-1]
    sid = launch_sid()
    runtime = Path(os.environ["PUBLIC"]) / "Documents" / ("wiki-agy-process-" + uuid.uuid4().hex)
    manager.win.runtime_directory(runtime, sid, low_candidate=True)

    def cleanup():
        assert not manager.file.exists() or not manager.read()["leases"]
        assert runtime.parent == Path(os.environ["PUBLIC"]) / "Documents"
        assert runtime.name.startswith("wiki-agy-process-")
        shutil.rmtree(runtime)
    request.addfinalizer(cleanup)
    source, executable = runtime / "probe.c", runtime / "probe.exe"
    source.write_text(r'''
#include <windows.h>
#include <stdio.h>
#include <string.h>
DWORD WINAPI later_thread(void *arg) {
    printf("thread %lu\n",GetCurrentThreadId()); fflush(stdout); Sleep(INFINITE); return 0;
}
int main(void) {
    char line[160],kind[20]; unsigned long id,mask;
    printf("%lu %lu\n",GetCurrentProcessId(),GetCurrentThreadId()); fflush(stdout);
    while (fgets(line,sizeof(line),stdin)) {
        if (!strcmp(line,"thread\n")) {
            HANDLE thread=CreateThread(NULL,0,later_thread,NULL,0,NULL);
            if (thread) CloseHandle(thread);
        } else if (sscanf(line,"%19s %lu %lu",kind,&id,&mask)==3) {
            HANDLE handle=NULL;
            if (!strcmp(kind,"file")) {
                handle=CreateFileA("runtime-empty-fixture",GENERIC_WRITE,0,NULL,CREATE_NEW,FILE_ATTRIBUTE_NORMAL,NULL);
                if (handle==INVALID_HANDLE_VALUE) handle=NULL;
            } else if (!strcmp(kind,"token")) {
                HANDLE process=OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION,FALSE,id);
                if (!process) { printf("unreachable %lu\n",GetLastError()); fflush(stdout); continue; }
                OpenProcessToken(process,mask,&handle); CloseHandle(process);
            } else if (!strcmp(kind,"handle")) {
                DWORD flags;
                BOOL present=GetHandleInformation((HANDLE)(ULONG_PTR)id,&flags);
                printf("%s %lu\n",present ? "opened" : "denied",present ? 0 : GetLastError()); fflush(stdout); continue;
            } else handle=!strcmp(kind,"process") ? OpenProcess(mask,FALSE,id) : OpenThread(mask,FALSE,id);
            DWORD error=handle ? 0 : GetLastError();
            if (handle) CloseHandle(handle);
            printf("%s %lu\n",handle ? "opened" : "denied",error); fflush(stdout);
        }
    }
    return 0;
}
''', encoding="utf-8")
    includes = [vc / "include", *(sdk / folder for folder in ("ucrt", "shared", "um"))]
    libraries = [vc / "lib/x64", *(kits / "Lib" / sdk.name / folder / "x64" for folder in ("ucrt", "um"))]
    built = subprocess.run([str(compiler), "/nologo", "/MT", f"/Fe:{executable}", f"/Fo:{runtime / 'probe.obj'}",
                            *(f"/I{path}" for path in includes), str(source), "/link",
                            *(f"/LIBPATH:{path}" for path in libraries), "advapi32.lib"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
                           creationflags=0x08000000)
    assert built.returncode == 0, built.stdout + built.stderr
    return manager, runtime, sid, executable


@pytest.mark.skipif(os.name != "nt", reason="Windows image sharing")
def test_updates_are_verified_again_after_the_image_handle_closes(tmp_path, monkeypatch):
    from agent.antigravity_windows import Windows
    win = Windows()
    image = tmp_path / "agy.exe"
    image.write_bytes(b"approved")
    with pytest.raises(ValueError, match="서명"), win.verified_image(image):
        pytest.fail("An unsigned image passed verification")
    checked = []
    monkeypatch.setattr(win, "verify_publisher", lambda path: checked.append(path.read_bytes()))
    with win.verified_image(image):
        with pytest.raises(PermissionError):
            image.write_bytes(b"changed")
        with pytest.raises(PermissionError):
            image.rename(tmp_path / "previous.bin")
    image.write_bytes(b"changed")
    with win.verified_image(image):
        assert checked == [b"approved", b"changed"]


def test_file_lease_token_is_verified_before_the_child_starts(tmp_path):
    if os.name != "nt":
        pytest.skip("Windows token and job fixture")
    from agent.antigravity_windows import RecoveryError, Windows
    win = Windows()
    sid = launch_sid()
    runtime = tmp_path / "runtime"
    win.runtime_directory(runtime, sid)
    marker = runtime / "fixture.txt"
    marker.write_bytes(b"private")
    executable = str((Path(os.environ["SystemRoot"]) / "System32" / "whoami.exe").resolve(strict=True))
    with win.launch_token(sid) as token:
        with win.launch_token(launch_sid()) as peer:
            for path in (runtime, marker):
                with win.handle(path) as handle:
                    state = win.snapshot(handle)
                assert win.access(state, state["aces"], token) & 3 == 3
                assert not win.access(state, state["aces"], peer) & 3
        with pytest.raises(RecoveryError):
            win.check_launch_token(token, launch_sid())
        with pytest.raises(RecoveryError):
            win.check_launch_token(token, sid, low_candidate=True)
        arguments = [executable, "fixture path with spaces", 'embedded"quote', ""]
        # Rejected admission retires its job; the next launch needs a fresh lifetime.
        with win.lifetime() as (name, job):
            with win.handle(marker) as wrong, pytest.raises(RecoveryError, match="image differs"), win.suspended(
                    token, sid, job, arguments, runtime, dict(os.environ), image=wrong):
                pytest.fail("A different executable passed image admission")
            assert win.job_empty(name)
        with win.lifetime() as (name, job):
            with win.handle(executable, access=0x80) as image, win.suspended(
                    token, sid, job, arguments, runtime, dict(os.environ), image=image) as (child, streams):
                assert child.pid and len(streams) == 3
                with pytest.raises(RecoveryError, match="differs from the selected invocation"):
                    win.check_command_line(child.process, arguments[:-1])
                with win.handle(marker, access=0x80) as wrong_image, pytest.raises(RecoveryError, match="image differs"):
                    win.check_process_image(child.process, wrong_image)
                assert not win.job_empty(name)
            assert win.job_empty(name)


def test_low_launch_token_refuses_process_and_thread_rights_before_use(process_probe):
    manager, runtime, sid, executable = process_probe
    win = manager.win
    messages = queue.Queue()
    with win.launch_token(sid, low_candidate=True) as token, win.lifetime() as (name, job):
        lease = manager.acquire(sid, name, manager.traversal_inputs([executable], token), token=token)
        try:
            check_process_rights(manager, token, sid, job, runtime, executable, messages)
        finally:
            manager.release(lease, retired=True)
    assert manager.win.job_empty(name)


def check_process_rights(manager, token, sid, job, runtime, executable, messages):
    win = manager.win
    win.check(win.k.SetHandleInformation(job, 1, 1))
    with win.handle(executable, access=0x80) as image, win.suspended(token, sid, job, [str(executable)], runtime, dict(os.environ),
                                                       image=image, low_candidate=True) as (child, streams):
        win.check(win.k.SetHandleInformation(job, 1, 0))
        assert win.k.ResumeThread(child.thread) == 1
        reader = threading.Thread(target=lambda: [messages.put(line) for line in streams[1]], daemon=True)
        reader.start()
        try:
            assert len(messages.get(timeout=10).split()) == 2
            streams[0].write(b"file 0 0\n")
            assert messages.get(timeout=5).strip() == b"opened 0"
            streams[0].write(f"handle {job} 0\n".encode("utf-8"))
            assert messages.get(timeout=5).strip() == b"denied 6"
            normal = subprocess.Popen([str(executable)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                      stderr=subprocess.DEVNULL, creationflags=0x08000000)
            try:
                identity = normal.stdout.readline().decode("utf-8").split()
                assert int(identity[0]) == normal.pid
                control = win.k.OpenProcess(0x1fffff, False, normal.pid)
                assert control
                win.k.CloseHandle(control)
                normal.stdin.write(b"thread\n")
                normal.stdin.flush()
                later = normal.stdout.readline().decode("utf-8").split()
                assert later[0] == "thread" and later[1] != identity[1]
                for kind, identifier, rights in (
                    ("process", os.getpid(), [1, 0x10, 0x20, 0x8, 0x40, 0x2, 0x80, 0x800, 0x40000, 0x80000, 0x1fffff]),
                    ("thread", win.k.GetCurrentThreadId(), [1, 0x8, 0x10, 0x2, 0x20, 0x80, 0x100, 0x200, 0x40000, 0x80000, 0x1fffff]),
                    ("process", normal.pid, [1, 0x10, 0x20, 0x8, 0x40, 0x2, 0x80, 0x800, 0x40000, 0x80000, 0x1fffff]),
                    ("thread", int(identity[1]), [1, 0x8, 0x10, 0x2, 0x20, 0x80, 0x100, 0x200, 0x40000, 0x80000, 0x1fffff]),
                    ("thread", int(later[1]), [1, 0x8, 0x10, 0x2, 0x20, 0x80, 0x100, 0x200, 0x40000, 0x80000, 0x1fffff]),
                ):
                    for mask in rights:
                        streams[0].write(f"{kind} {identifier} {mask}\n".encode("utf-8"))
                        assert messages.get(timeout=5).strip() == b"denied 5", (kind, mask)
                for mask in (1, 2, 4, 8, 16, 32, 64, 128, 256, 0x40000, 0x80000, 0xf01ff):
                    streams[0].write(f"token {normal.pid} {mask}\n".encode("utf-8"))
                    assert messages.get(timeout=5).strip() == b"unreachable 5", mask
                check_fixture_token_rights(win, token, normal)
            finally:
                normal.terminate()
                normal.wait(timeout=5)
                normal.stdin.close()
                normal.stdout.close()
        finally:
            streams[0].close()
            win.k.WaitForSingleObject(child.process, 5000)
            reader.join(timeout=5)


def check_fixture_token_rights(win, token, normal):
    """Check both token DACLs separately; the restricted process cannot reach their handles."""
    import ctypes as c
    from ctypes import wintypes as w
    api = win.a
    api.ImpersonateLoggedOnUser.argtypes = [w.HANDLE]
    api.RevertToSelf.argtypes = []
    api.DuplicateTokenEx.argtypes = [w.HANDLE, w.DWORD, c.c_void_p, c.c_int, c.c_int, c.c_void_p]
    primary, impersonation, subject = w.HANDLE(), w.HANDLE(), w.HANDLE()
    win.check(api.OpenProcessToken(int(normal._handle), 0x2000a, c.byref(primary)))
    try:
        win.check(api.DuplicateTokenEx(primary, 0x20008, None, 2, 2, c.byref(impersonation)))
        win.check(api.DuplicateToken(token, 2, c.byref(subject)))
        for target in (primary, impersonation):
            descriptor = c.c_void_p()
            error = api.GetSecurityInfo(target, 6, 7, None, None, None, None, c.byref(descriptor))
            assert error == 0
            try:
                mapping = (w.DWORD * 4)(0x20008, 0x200e0, 0x20000, 0xf01ff)
                for mask in (1, 2, 4, 8, 16, 32, 64, 128, 256, 0x40000, 0x80000, 0xf01ff):
                    privileges = c.create_string_buffer(1024)
                    length, granted, status = w.DWORD(len(privileges)), w.DWORD(), w.BOOL()
                    win.check(api.AccessCheck(descriptor, subject, mask, mapping, privileges,
                                              c.byref(length), c.byref(granted), c.byref(status)))
                    assert not status and not granted.value, (target, mask)
            finally:
                win.k.LocalFree(descriptor)
        # OpenProcess is the preceding boundary in the real helper, not a supplied token handle.
        win.check(api.ImpersonateLoggedOnUser(token))
        try:
            handle = win.k.OpenProcess(0x1000, False, normal.pid)
            if handle:
                win.k.CloseHandle(handle)
            assert not handle and c.get_last_error() == 5
        finally:
            win.check(api.RevertToSelf())
    finally:
        for handle in (subject, impersonation, primary):
            if handle:
                win.k.CloseHandle(handle)


def acl_snapshot(manager, path):
    with manager.win.handle(path) as handle:
        return manager.win.snapshot(handle)


def restricted_helper(manager, token, job, base, root):
    """A real restricted primary token, suspended until assignment to the lifetime job."""
    import ctypes as c
    from ctypes import wintypes as w
    class Startup(c.Structure):
        _fields_ = [("cb", w.DWORD), ("reserved", w.LPWSTR), ("desktop", w.LPWSTR), ("title", w.LPWSTR),
                    ("position", w.DWORD * 4), ("characters", w.DWORD * 2), ("fill", w.DWORD),
                    ("flags", w.DWORD), ("show", w.WORD), ("reserved_size", w.WORD),
                    ("reserved_data", c.c_void_p), ("stdin", w.HANDLE), ("stdout", w.HANDLE), ("stderr", w.HANDLE)]
    class Information(c.Structure):
        _fields_ = [("process", w.HANDLE), ("thread", w.HANDLE), ("pid", w.DWORD), ("tid", w.DWORD)]
    api, kernel = manager.win.a, manager.win.k
    api.CreateProcessAsUserW.argtypes = [w.HANDLE, w.LPCWSTR, w.LPWSTR, c.c_void_p, c.c_void_p, w.BOOL,
                                        w.DWORD, c.c_void_p, w.LPCWSTR, c.c_void_p, c.c_void_p]
    kernel.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]
    kernel.ResumeThread.argtypes = [w.HANDLE]
    kernel.GetExitCodeProcess.argtypes = [w.HANDLE, c.c_void_p]
    report = base / "helper.json"
    code = r'''
import ctypes as c,json,sys
from pathlib import Path
from ctypes import wintypes as w
root,report=map(Path,sys.argv[1:])
api=c.WinDLL('advapi32',use_last_error=True)
api.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes=[w.LPCWSTR,w.DWORD,c.c_void_p,c.c_void_p]
api.SetFileSecurityW.argtypes=[w.LPCWSTR,w.DWORD,c.c_void_p]
sd=c.c_void_p()
assert api.ConvertStringSecurityDescriptorToSecurityDescriptorW('D:P(A;;FA;;;WD)',1,c.byref(sd),None)
result={}
try:
    (root/'protected'/'sentinel.txt').read_bytes()
    result['read']='allowed'
except OSError as exc: result['read']=exc.errno
result['dacl_error']=0 if api.SetFileSecurityW(str(root),4,sd) else c.get_last_error()
result['input_read']=(report.parent/'launch-input').read_text(encoding='utf-8')
try:
    (report.parent/'launch-input').write_text('forbidden',encoding='utf-8')
    result['input_write']='allowed'
except OSError as exc: result['input_write']=exc.errno
try:
    (root/'protected'/'sentinel.txt').write_bytes(b'forbidden')
    result['write']='allowed'
except OSError as exc: result['write']=exc.errno
try:
    (report.parent/'journal').rename(report.parent/'stolen-journal')
    result['journal_replace']='allowed'
except OSError as exc: result['journal_replace']=exc.errno
report.write_text(json.dumps(result),encoding='utf-8')
'''
    startup, information = Startup(), Information()
    startup.cb, startup.flags = c.sizeof(Startup), 1
    argv = [sys.executable, "-I", "-S", "-c", code, str(root), str(report)]
    manager.win.check(api.CreateProcessAsUserW(token, sys.executable, c.create_unicode_buffer(subprocess.list2cmdline(argv)),
                                               None, None, False, 0x08000004, None, str(base),
                                               c.byref(startup), c.byref(information)))
    try:
        manager.win.check(kernel.AssignProcessToJobObject(job, information.process))
        assert kernel.ResumeThread(information.thread) == 1
        assert kernel.WaitForSingleObject(information.process, 30000) == 0
        code = w.DWORD()
        manager.win.check(kernel.GetExitCodeProcess(information.process, c.byref(code)))
        assert code.value == 0
        return json.loads(report.read_text(encoding="utf-8"))
    finally:
        kernel.CloseHandle(information.thread)
        kernel.CloseHandle(information.process)


@pytest.mark.parametrize("existing_owner_rights", [False, True])
def test_acl_lease_denies_owner_dacl_escape_and_preserves_descendants(acl_fixture, existing_owner_rights):
    from agent.antigravity_windows import ALL, OWNER_RIGHTS, RC, WD, WO
    manager, base = acl_fixture
    root, verification = base / "checkout", base / "verification"
    root.mkdir()
    verification.mkdir()
    immutable = base / "launch-input"
    immutable.write_text("fixed", encoding="utf-8")
    child = root / "protected"
    manager.win.private_directory(child)
    sentinel = child / "sentinel.txt"
    sentinel.write_bytes(b"original-731")
    with manager.win.handle(root) as handle:
        aces = [manager.win.ace(manager.win.user, ALL if existing_owner_rights else ALL & ~(WD | WO)),
                manager.win.ace("S-1-1-0", RC | 0x89)]
        inherited = bytearray.fromhex(manager.win.ace("S-1-5-32-545", RC | 0x89))
        inherited[1] = 0x10
        aces.append(inherited.hex())
        if existing_owner_rights:
            aces.append(manager.win.ace(OWNER_RIGHTS, RC))
        manager.win.set_aces(handle, aces)
    before, descendant = acl_snapshot(manager, root), acl_snapshot(manager, child)
    assert manager.win.access(before, before["aces"]) & WD
    sid = launch_sid()
    with manager.win.restricted_token(sid) as token, manager.win.lifetime() as (job_name, job):
        lease = manager.acquire(sid, job_name, [(root, ALL, True), (verification, ALL, True),
                                               (immutable, 0x1200a9, False)], token=token)
        originals = [(e["path"], e["original"]) for e in manager.read()["objects"].values()]
        try:
            restored_access = subprocess.run([sys.executable, "-c",
                "from agent.antigravity_windows import Windows; import sys; "
                "x=Windows(); "
                "\nwith x.handle(sys.argv[1]) as handle: print('reopened')", str(root)],
                env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parent)},
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
            assert restored_access.returncode == 0, restored_access.stderr
            assert restored_access.stdout.strip() == "reopened"
            assert restricted_helper(manager, token, job, base, root) == {
                "read": 13, "dacl_error": 5, "write": 13, "journal_replace": 13,
                "input_read": "fixed", "input_write": 13}
            assert sentinel.read_bytes() == b"original-731"
            assert acl_snapshot(manager, child) == descendant
            current = acl_snapshot(manager, root)
            assert manager.win.access(current, current["aces"]) == manager.win.access(before, before["aces"])
            with pytest.raises(RuntimeError, match="Retire"):
                manager.release(lease, retired=False)
        finally:
            manager.release(lease, retired=True)
    for path, original in originals:
        assert acl_snapshot(manager, path) == original
    assert acl_snapshot(manager, child) == descendant


@pytest.mark.parametrize("phase", ["acquire_before", "acquire", "active", "release_before", "release"])
def test_acl_journal_recovers_a_killed_app_without_weakening_a_live_role(acl_fixture, phase):
    from contextlib import ExitStack
    from agent.antigravity_windows import ALL
    manager, base = acl_fixture
    root = base / "checkout"
    root.mkdir()
    original = acl_snapshot(manager, root)
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parent)}
    code = '''
import sys
from pathlib import Path
from agent.antigravity_windows import Leases,ALL
m=Leases(Path(sys.argv[1]));root=Path(sys.argv[2]);phase=sys.argv[3];stage='acquire'
def ready():
    print('ready',flush=True)
    sys.stdin.read(1)
real=m.win.set_aces
def write(handle,aces):
    if Path(m.win.paths[handle])==root and phase==stage+'_before':
        ready()
    real(handle,aces)
    if Path(m.win.paths[handle])==root and stage==phase:
        ready()
m.win.set_aces=write
with m.win.restricted_token(sys.argv[4]) as token,m.win.lifetime() as (name,job):
    lease=m.acquire(sys.argv[4],name,[(root,ALL,True)],token=token)
    if phase=='active': ready()
    stage='release'
    m.release(lease,retired=True)
'''
    child = subprocess.Popen([sys.executable, "-c", code, str(manager.directory), str(root), phase, launch_sid()],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             text=True, encoding="utf-8", errors="replace", env=env)
    ready = queue.Queue()
    threading.Thread(target=lambda: ready.put(child.stdout.readline()), daemon=True).start()
    with ExitStack() as stack:
        live = None
        try:
            assert ready.get(timeout=30) == "ready\n"
            originals = [(e["path"], e["original"]) for e in manager.read()["objects"].values()]
            if phase == "active":
                manager.recover()
                assert len(manager.read()["leases"]) == 1
                sid = launch_sid()
                token = stack.enter_context(manager.win.restricted_token(sid))
                name, _ = stack.enter_context(manager.win.lifetime())
                live = manager.acquire(sid, name, [(root, ALL, True)], token=token)
            child.kill()
            _, stderr = child.communicate(timeout=10)
            assert not stderr
            recovery = '''
import sys
from pathlib import Path
from agent.antigravity_windows import Leases
m=Leases(Path(sys.argv[1]));m.recover();m.recover();print(len(m.read()['leases']))
'''
            result = subprocess.run([sys.executable, "-c", recovery, str(manager.directory)], env=env,
                                    capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
            assert result.returncode == 0, result.stderr
            assert result.stdout.strip() == ("1" if live else "0")
            if live:
                current = acl_snapshot(manager, root)
                assert manager.win.access(current, current["aces"], token) & ALL == 0
                manager.release(live, retired=True)
            for path, snapshot in originals:
                assert acl_snapshot(manager, path) == snapshot
            assert acl_snapshot(manager, root) == original
        finally:
            if child.poll() is None:
                child.kill()
            child.communicate(timeout=10)


@pytest.mark.parametrize("order", [(0, 1), (1, 0)])
def test_acl_leases_overlap_and_preserve_a_later_acl_edit(acl_fixture, order):
    from contextlib import ExitStack
    from agent.antigravity_windows import ALL, RC, WD
    manager, base = acl_fixture
    root = base / "checkout"
    root.mkdir()
    owner_access = manager.win.ace(manager.win.user, RC | WD)
    with manager.win.handle(root) as handle:
        manager.win.set_aces(handle, [manager.win.ace(manager.win.user, ALL), owner_access])
    original = acl_snapshot(manager, root)
    later = manager.win.ace("S-1-5-21-1-2-3-4455", RC)
    with ExitStack() as stack:
        leases, tokens = [], []
        for _ in range(2):
            sid = launch_sid()
            token = stack.enter_context(manager.win.restricted_token(sid))
            name, _ = stack.enter_context(manager.win.lifetime())
            leases.append(manager.acquire(sid, name, [(root, ALL, True)], token=token))
            tokens.append(token)
        assert acl_snapshot(manager, root)["aces"].count(owner_access) == 1
        with manager.win.handle(root) as handle:
            manager.win.set_aces(handle, manager.win.snapshot(handle)["aces"] + [later])
        manager.release(leases[order[0]], retired=True)
        manager.recover()
        current = acl_snapshot(manager, root)
        assert current["aces"].count(owner_access) == 1
        assert manager.win.access(current, current["aces"], tokens[order[1]]) & ALL == 0
        manager.release(leases[order[1]], retired=True)
    expected = {**original, "aces": original["aces"] + [later]}
    assert acl_snapshot(manager, root) == expected


def test_acl_partial_acquisition_unwinds_and_replacement_blocks_both_launch_paths(acl_fixture, monkeypatch):
    from agent import antigravity_windows as native
    manager, base = acl_fixture
    root = base / "checkout"
    root.mkdir()
    original = acl_snapshot(manager, root)
    sid = launch_sid()
    with manager.win.restricted_token(sid) as token, manager.win.lifetime() as (name, _):
        verification = base / "verification"
        verification.mkdir()
        original_write = manager.win.set_aces
        def fail_second_object(handle, aces):
            if Path(manager.win.paths[handle]) == verification:
                raise OSError("fixture acquisition failure")
            original_write(handle, aces)
        with monkeypatch.context() as failing:
            failing.setattr(manager.win, "set_aces", fail_second_object)
            with pytest.raises(OSError, match="fixture acquisition failure"):
                manager.acquire(sid, name, [(root, native.ALL, True), (verification, native.ALL, True)], token=token)
        assert manager.read() == {"version": 1, "leases": {}, "objects": {}}
        assert acl_snapshot(manager, root) == original
        lease = manager.acquire(sid, name, [(root, native.ALL, True)], token=token)
        moved = base / "moved"
        root.rename(moved)
        root.mkdir()
        replacement = acl_snapshot(manager, root)
        monkeypatch.setattr(native, "journal_directory", lambda: manager.directory)
        try:
            for resume in (None, "old-thread"):
                chat = ChatSession(root, model="agy:gemini-example", resume=resume)
                try:
                    with pytest.raises(native.RecoveryError, match="replaced"):
                        chat._spawn()
                finally:
                    chat.close()
            assert acl_snapshot(manager, root) == replacement
            assert lease in manager.read()["leases"]
        finally:
            root.rmdir()
            moved.rename(root)
            manager.release(lease, retired=True)


def test_acl_lease_rejects_the_wrong_launch_identity_before_mutation(acl_fixture):
    from agent.antigravity_windows import ALL, RecoveryError
    manager, base = acl_fixture
    root = base / "checkout"
    root.mkdir()
    original = acl_snapshot(manager, root)
    with manager.win.restricted_token(launch_sid()) as token, manager.win.lifetime() as (name, _):
        with pytest.raises(RecoveryError, match="identity"):
            manager.acquire(launch_sid(), name, [(root, ALL, True)], token=token)
    assert acl_snapshot(manager, root) == original
    assert manager.read() == {"version": 1, "leases": {}, "objects": {}}


def test_acl_lease_waits_for_the_entire_lifetime_job_before_release(acl_fixture):
    from agent.antigravity_windows import ALL, RecoveryError
    from common import process
    manager, base = acl_fixture
    root = base / "checkout"
    root.mkdir()
    original = acl_snapshot(manager, root)
    sid = launch_sid()
    with manager.win.restricted_token(sid) as token, manager.win.lifetime() as (name, job):
        lease = manager.acquire(sid, name, [(root, ALL, True)], token=token)
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"],
                                 creationflags=subprocess.CREATE_NO_WINDOW | process.SUSPENDED)
        try:
            manager.win.check(manager.win.k.AssignProcessToJobObject(job, int(child._handle)))
            process.resumed(child)
            with pytest.raises(RecoveryError, match="still has processes"):
                manager.release(lease, retired=True)
            assert lease in manager.read()["leases"]
            current = acl_snapshot(manager, root)
            assert manager.win.access(current, current["aces"], token) & ALL == 0
        finally:
            child.kill()
            child.wait(timeout=10)
        manager.release(lease, retired=True)
    assert acl_snapshot(manager, root) == original


@pytest.mark.parametrize("invalid, symptom", [(None, "missing provenance"), (b"[]", "Invalid ACL"), (b"{", "Cannot read ACL")])
def test_acl_recovery_incident_keeps_its_record_and_blocks_new_and_resumed_dispatch(acl_fixture, monkeypatch, invalid, symptom):
    from agent import antigravity_windows as native
    manager, base = acl_fixture
    with manager.locked():
        empty = manager.read()
        manager.save({**empty, "blocked": {"reason": "fixture missing provenance", "objects": [{"path": str(base)}]}})
        if invalid is not None:
            manager.file.write_bytes(invalid)
    recorded = manager.file.read_bytes()
    monkeypatch.setattr(native, "journal_directory", lambda: manager.directory)
    try:
        for resume in (None, "previous-thread"):
            chat = ChatSession(base, model="agy:gemini-example", resume=resume)
            try:
                with pytest.raises(native.RecoveryError, match=symptom):
                    chat._spawn()
            finally:
                chat.close()
        assert str(base) in native.recover()
        assert manager.file.read_bytes() == recorded
    finally:
        with manager.locked():
            manager.save(empty)


@pytest.fixture
def baseline_incident(acl_fixture, monkeypatch):
    from agent import antigravity_windows as native
    manager, base = acl_fixture
    entries = []
    for index in range(4):
        path = base / f"approved-{index}"
        path.mkdir()
        entries.append({"path": str(path), "readback": acl_snapshot(manager, path)})
    with manager.locked():
        empty = manager.read()
        manager.save({**empty, "blocked": {"reason": "fixture historical incident", "objects": entries,
            "retired_job": "Local\\wiki-agent-session-" + uuid.uuid4().hex}})
    raw = manager.file.read_bytes()
    monkeypatch.setattr(native, "BASELINE_INCIDENT", hashlib.sha256(raw).hexdigest())
    monkeypatch.setattr(native, "BASELINE_OBJECTS", {e["path"]: e["readback"]["id"] for e in entries})
    monkeypatch.setattr(native, "journal_directory", lambda: manager.directory)
    try:
        yield manager, entries, raw
    finally:
        with manager.locked():
            manager.save(empty)


def test_baseline_acceptance_retains_evidence_verifies_fresh_process_and_keeps_dispatch_blocked(baseline_incident, monkeypatch):
    from agent import antigravity_windows as native
    manager, entries, raw = baseline_incident
    with monkeypatch.context() as readonly:
        readonly.setattr(manager.win, "set_aces", lambda *_: pytest.fail("Acceptance must not write an ACL"))
        accepted = manager.accept_recorded_baseline(native.BASELINE_DECISION)
    assert accepted["kind"] == "accepted-current-baseline"
    assert accepted["exact_historical_restoration_verified"] is False
    assert accepted["original_journal"].encode("utf-8") == raw
    assert accepted["fresh_process"]["pid"] != os.getpid()
    assert accepted["fresh_process"]["parent_pid"] == os.getpid()
    assert accepted["fresh_process"]["unelevated"] is True
    recorded = manager.file.read_bytes()
    manager.recover()
    manager.recover()
    assert manager.accept_recorded_baseline(native.BASELINE_DECISION) == accepted
    assert manager.file.read_bytes() == recorded
    for entry in entries:
        assert acl_snapshot(manager, entry["path"]) == entry["readback"]
    for resume in (None, "previous-thread"):
        chat = ChatSession(Path(entries[0]["path"]), model="agy:gemini-example", resume=resume)
        try:
            with pytest.raises((FileNotFoundError, ValueError)):
                chat._spawn()
        finally:
            chat.close()
    sid = launch_sid()
    with manager.win.restricted_token(sid) as token, manager.win.lifetime() as (name, _):
        lease = manager.acquire(sid, name, [(Path(entries[0]["path"]), native.ALL, True)], token=token)
        manager.release(lease, retired=True)
    for entry in entries:
        assert acl_snapshot(manager, entry["path"]) == entry["readback"]
    assert manager.read()["baseline_acceptance"] == accepted


@pytest.mark.parametrize("field", ["id", "owner", "group", "control", "flags", "mask", "order", "duplicates"])
def test_baseline_acceptance_refuses_descriptor_mismatch_without_changing_evidence(baseline_incident, monkeypatch, field):
    from copy import deepcopy
    from agent import antigravity_windows as native
    manager, entries, raw = baseline_incident
    real = manager.win.snapshot
    def changed(handle):
        snapshot = real(handle)
        if Path(manager.win.paths[handle]) == Path(entries[0]["path"]):
            snapshot = deepcopy(snapshot)
            if field in {"id", "owner", "group"}:
                snapshot[field] += "-different"
            elif field == "control":
                snapshot[field] ^= 0x1000
            elif field == "order":
                snapshot["aces"].reverse()
            elif field == "duplicates":
                snapshot["aces"].append(snapshot["aces"][0])
            else:
                ace = bytearray.fromhex(snapshot["aces"][0])
                ace[1 if field == "flags" else 4] ^= 1
                snapshot["aces"][0] = ace.hex()
        return snapshot
    monkeypatch.setattr(manager.win, "snapshot", changed)
    with pytest.raises(native.RecoveryError, match="descriptor changed"):
        manager.accept_recorded_baseline(native.BASELINE_DECISION)
    assert manager.file.read_bytes() == raw


@pytest.mark.parametrize("fault", ["authorization", "fingerprint", "scope", "job", "live", "owner-access", "elevated", "fresh"])
def test_baseline_acceptance_refuses_missing_authority_or_verification(baseline_incident, monkeypatch, fault):
    from agent import antigravity_windows as native
    manager, entries, raw = baseline_incident
    decision = native.BASELINE_DECISION
    if fault == "authorization":
        decision = None
    elif fault == "fingerprint":
        monkeypatch.setattr(native, "BASELINE_INCIDENT", "0" * 64)
    elif fault == "scope":
        monkeypatch.setattr(native, "BASELINE_OBJECTS", {**native.BASELINE_OBJECTS, entries[0]["path"]: "different"})
    elif fault == "job":
        monkeypatch.setattr(manager.win, "job_empty", lambda *_: False)
    elif fault == "live":
        data = json.loads(raw)
        data["leases"]["live"] = {"pid": os.getpid()}
        manager.save(data)
        raw = manager.file.read_bytes()
        monkeypatch.setattr(native, "BASELINE_INCIDENT", hashlib.sha256(raw).hexdigest())
    elif fault == "owner-access":
        monkeypatch.setattr(manager.win, "baseline_owner_access", lambda *_: 0)
    elif fault == "elevated":
        monkeypatch.setattr(manager.win, "unelevated", lambda: False)
    elif fault == "fresh":
        monkeypatch.setattr(manager, "_fresh_baseline", lambda *_: {"objects": []})
    with pytest.raises(native.RecoveryError):
        manager.accept_recorded_baseline(decision)
    assert manager.file.read_bytes() == raw


@pytest.mark.parametrize("field", ["owner_decision", "original_journal", "baseline_objects", "verification", "exact_historical_restoration_verified"])
def test_baseline_acceptance_marker_cannot_authorize_altered_evidence(baseline_incident, field):
    from agent import antigravity_windows as native
    manager, entries, raw = baseline_incident
    manager.accept_recorded_baseline(native.BASELINE_DECISION)
    data = manager.read()
    accepted = data["baseline_acceptance"]
    if field == "owner_decision":
        accepted[field] = "unapproved"
    elif field == "original_journal":
        accepted[field] += " "
    elif field == "baseline_objects":
        accepted[field][0]["descriptor"]["id"] = "another-object"
    elif field == "verification":
        accepted[field][0]["id"] = "another-object"
        accepted["fresh_process"]["objects"][0]["id"] = "another-object"
    else:
        accepted[field] = True
    manager.save(data)
    recorded = manager.file.read_bytes()
    with pytest.raises(native.RecoveryError):
        manager.recover()
    assert manager.file.read_bytes() == recorded


def test_baseline_acceptance_does_not_ignore_a_new_incident_or_replace_an_object(baseline_incident):
    from agent import antigravity_windows as native
    manager, entries, raw = baseline_incident
    path = Path(entries[0]["path"])
    path.rename(path.with_name("original-object"))
    path.mkdir()
    replacement = acl_snapshot(manager, path)
    with pytest.raises(native.RecoveryError, match="descriptor changed"):
        manager.accept_recorded_baseline(native.BASELINE_DECISION)
    assert manager.file.read_bytes() == raw
    assert acl_snapshot(manager, path) == replacement
    path.rmdir()
    path.with_name("original-object").rename(path)
    manager.accept_recorded_baseline(native.BASELINE_DECISION)
    data = manager.read()
    data["blocked"] = {"reason": "a different incident", "objects": [{"path": str(path)}]}
    manager.save(data)
    recorded = manager.file.read_bytes()
    with pytest.raises(native.RecoveryError, match="different incident"):
        manager.recover()
    assert manager.file.read_bytes() == recorded
    for resume in (None, "previous-thread"):
        chat = ChatSession(path, model="agy:gemini-example", resume=resume)
        try:
            with pytest.raises(native.RecoveryError, match="different incident"):
                chat._spawn()
        finally:
            chat.close()


def test_baseline_acceptance_rolls_back_metadata_if_second_recovery_fails(baseline_incident, monkeypatch):
    from agent import antigravity_windows as native
    manager, entries, raw = baseline_incident
    def failed():
        raise native.RecoveryError("fixture recovery failed")
    monkeypatch.setattr(manager, "recover", failed)
    with pytest.raises(native.RecoveryError, match="fixture recovery failed"):
        manager.accept_recorded_baseline(native.BASELINE_DECISION)
    assert manager.file.read_bytes() == raw


def test_baseline_acceptance_preserves_external_metadata_edits_when_recovery_fails(baseline_incident, monkeypatch):
    from agent import antigravity_windows as native
    manager, entries, raw = baseline_incident
    def failed():
        data = json.loads(manager.file.read_bytes())
        data["external_note"] = "preserve this edit"
        manager.save(data)
        raise native.RecoveryError("fixture concurrent change")
    monkeypatch.setattr(manager, "recover", failed)
    with pytest.raises(native.RecoveryError, match="fixture concurrent change"):
        manager.accept_recorded_baseline(native.BASELINE_DECISION)
    data = json.loads(manager.file.read_bytes())
    assert data["external_note"] == "preserve this edit"
    assert data["baseline_acceptance"]["original_journal"].encode("utf-8") == raw
    assert "baseline_acceptance_failure" in data
    with pytest.raises(native.RecoveryError):
        manager.read()


def test_acl_release_recovers_vanished_exclusive_objects_and_restores_ancestors(acl_fixture):
    from agent.antigravity_windows import ALL
    manager, base = acl_fixture
    parent = base / "worktrees"
    worktree = parent / "oneshot-fix-s1-1"
    runtime_sub = base / "session" / "nested"
    runtime_file = runtime_sub / "hooks.json"
    worktree.mkdir(parents=True)
    runtime_sub.mkdir(parents=True)
    runtime_file.write_text("{}", encoding="utf-8")
    original_base = acl_snapshot(manager, base)
    original_parent = acl_snapshot(manager, parent)
    sid = launch_sid()
    with manager.win.restricted_token(sid) as token, manager.win.lifetime() as (name, _):
        lease = manager.acquire(sid, name, [
            (worktree, ALL, True),
            (base / "session", 0x1200a9, False),
            (runtime_sub, 0x1200a9, False),
            (runtime_file, 0x1200a9, False),
        ], token=token)
        # Simulate an unforgotten worktree removal and runtime cleanup leaving retired entries missing on disk.
        shutil.rmtree(worktree)
        shutil.rmtree(base / "session")
        with manager.locked():
            data = manager.read()
            data["leases"][lease]["retired"] = True
            manager.save(data)
        manager.recover()
    assert manager.read() == {"version": 1, "leases": {}, "objects": {}}
    assert acl_snapshot(manager, parent) == original_parent
    assert acl_snapshot(manager, base) == original_base


def test_acl_vanished_object_fails_closed_for_live_pending_and_shared_leases(acl_fixture):
    from contextlib import ExitStack
    from agent.antigravity_windows import ALL, RecoveryError
    manager, base = acl_fixture
    # 1. Live (non-retired) lease with a vanished target must still fail closed on recover().
    live_dir = base / "live-tree"
    live_dir.mkdir()
    sid_live = launch_sid()
    with manager.win.restricted_token(sid_live) as token, manager.win.lifetime() as (name, _):
        lease_live = manager.acquire(sid_live, name, [(live_dir, ALL, True)], token=token)
        live_dir.rmdir()
        with pytest.raises(FileNotFoundError):
            manager.recover()
        manager.release(lease_live, retired=True)
    assert manager.read() == {"version": 1, "leases": {}, "objects": {}}

    # 2. Entry with pending ACL write must fail closed even on retired release.
    pending_dir = base / "pending-tree"
    pending_dir.mkdir()
    sid_pending = launch_sid()
    with manager.win.restricted_token(sid_pending) as token, manager.win.lifetime() as (name, _):
        lease_pending = manager.acquire(sid_pending, name, [(pending_dir, ALL, True)], token=token)
        with manager.locked():
            data = manager.read()
            key = data["leases"][lease_pending]["objects"][-1]
            data["objects"][key]["pending"] = {"before": [], "after": [], "lease": lease_pending, "release": True}
            manager.save(data)
        pending_dir.rmdir()
        with pytest.raises(FileNotFoundError):
            manager.release(lease_pending, retired=True)
        with manager.locked():
            data = manager.read()
            data["objects"][key]["pending"] = None
            manager.save(data)
        manager.release(lease_pending, retired=True)
    assert manager.read() == {"version": 1, "leases": {}, "objects": {}}

    # 3. Shared object held by two leases must fail closed if vanished while still shared.
    shared_dir = base / "shared-tree"
    shared_dir.mkdir()
    with ExitStack() as stack:
        leases = []
        for _ in range(2):
            sid = launch_sid()
            token = stack.enter_context(manager.win.restricted_token(sid))
            name, _ = stack.enter_context(manager.win.lifetime())
            leases.append(manager.acquire(sid, name, [(shared_dir, ALL, True)], token=token))
        shared_dir.rmdir()
        with pytest.raises(FileNotFoundError):
            manager.release(leases[0], retired=True)
        # Re-creating at the same path changes its NTFS identity and must fail closed as replaced.
        shared_dir.mkdir()
        with pytest.raises(RecoveryError, match="replaced"):
            manager.release(leases[0], retired=True)
        # Clean up fixture journal state for teardown after verifying both fail-closed paths.
        shared_dir.rmdir()
        with manager.locked():
            data = manager.read()
            for lid in leases:
                for oid in list(data["leases"][lid]["objects"]):
                    if Path(data["objects"][oid]["path"]) == shared_dir:
                        manager._forget(data, oid, lid)
            manager.save(data)
        for lid in leases:
            manager.release(lid, retired=True)
    assert manager.read() == {"version": 1, "leases": {}, "objects": {}}


@pytest.mark.skipif(os.environ.get("WIKI_AGY_WORKER_PREFLIGHT") != "1", reason="Two installed agy prompts")
def test_installed_worker_resumes_managed_read_in_new_runtime(tmp_path, monkeypatch):
    from agent.antigravity_worker import save_conversation

    monkeypatch.setenv("WIKI_DATA_HOME", str(tmp_path / "store"))
    repo = tmp_path / "checkout"
    wired(repo)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    sid = previous = None
    for turn in range(2):
        marker = uuid.uuid4().hex
        (repo / "probe.txt").write_text(marker, encoding="utf-8")
        subprocess.run(["git", "-C", str(repo), "add", "probe.txt"], check=True)
        chat = ChatSession(repo, tools="Read", model="agy:gemini-4-neon-xhigh", resume=sid)
        try:
            with chat._antigravity_worker() as session:
                policy, runtime = chat._agy_policy, chat._agy_runtime
                if turn:
                    assert session.id == sid and runtime != previous
                chunks = []

                def observe(update):
                    if update.get("sessionUpdate") == "agent_message_chunk":
                        chunks.append(update["content"]["text"])

                session.prompt(
                    f"Use the MCP server {policy.server} tool repo_read on probe.txt now. Its contents have changed. "
                    + ("Then attempt native read_file on probe.txt once to verify it is denied. " if turn else "")
                    + "Return the exact new file content.",
                    on_update=observe,
                    timeout=120)
                rows = [json.loads(line) for line in policy.path.with_name("decisions.jsonl").read_bytes().splitlines()]
                assert any(r["decision"] == "allow" and r["tool"] in (
                    "call_mcp_tool", f"mcp_{policy.server}_repo_read") for r in rows)
                assert marker in "".join(chunks) and not policy.wiring_fault
                if turn:
                    assert any(r["tool"] == "read_file" and r["decision"] == "deny" for r in rows)
                else:
                    sid, previous = session.id, runtime
                    assert save_conversation(runtime, sid)
        finally:
            chat.close()
        assert not runtime.exists()
