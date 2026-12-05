"""Windows enforcement fixtures and opt-in, prompt-free checks of the installed CLI."""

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
from email.message import Message
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

import apply
from agent import ChatSession, antigravity, antigravity_cli


@pytest.fixture
def acl_fixture():
    if os.name != "nt":
        pytest.skip("Windows file security and restricted tokens")
    from agent.antigravity_windows import Leases
    base = Path(tempfile.mkdtemp(prefix="wiki-agy-acl-test-", dir=Path(os.environ["LOCALAPPDATA"]) / "Temp"))
    manager = Leases(base / "journal")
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
                assert {tool["name"] for tool in response["result"]["tools"]} == {"repo_read", "pr_diff"}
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
    with win.launch_token(sid) as token, win.lifetime() as (name, job):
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
        with win.handle(marker) as wrong, pytest.raises(RecoveryError, match="image differs"), win.suspended(
                token, sid, job, arguments, runtime, dict(os.environ), image=wrong):
            pytest.fail("A different executable passed image admission")
        assert win.job_empty(name)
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


@pytest.fixture
def web_transport(monkeypatch):
    from search import providers
    state = SimpleNamespace(seen=[], connections=[], status=200, body=None, on_response=None)
    result = [{"url": "https://docs.example/handles", "title": [{"value": "Handle guide", "is_bold": False}],
               "extract": [{"value": "A general documentation result, not a paper.", "is_bold": False}]}]

    class Response:
        def __init__(self, status, headers, body):
            self.status, self.headers = status, Message()
            for key, value in headers.items():
                self.headers[key] = value
            self.read1 = io.BytesIO(body).read1

        def getheader(self, name):
            return self.headers.get(name)

    class Connection:
        def __init__(self, host, port, address, deadline):
            assert address == "93.184.216.34"
            self.host = host
            self.raw = SimpleNamespace(settimeout=lambda _: None)
            state.connections.append(host)

        def request(self, method, target, headers):
            self.permit()
            assert method == "GET" and set(headers) == {"User-Agent", "Accept-Encoding"}
            self.target = target
            state.seen.append((self.host, target))

        def getresponse(self):
            if state.on_response:
                state.on_response()
            if self.host == "api.mwmbl.org":
                body = state.body if state.body is not None else json.dumps(result).encode()
                return Response(state.status, {"Content-Type": "application/json"}, body)
            if self.target == "/redirect":
                return Response(302, {"Location": "https://127.0.0.1/private"}, b"")
            if self.target == "/next":
                return Response(302, {"Location": "https://docs.example/final"}, b"")
            return Response(200, {"Content-Type": "text/html; charset=utf-8"},
                            b"<title>Handle guide</title><script>hidden</script><p>Unique cited content 731.</p>")

        def close(self):
            pass

    monkeypatch.setattr(providers, "Pinned", Connection)
    monkeypatch.setattr(providers, "lookup", lambda host, port: ["127.0.0.1" if host == "127.0.0.1" else "93.184.216.34"])
    monkeypatch.setattr(providers, "_web_last", 0)
    return state


def wired(repo):
    settings = {"unrelated": {"enabled": False}}
    apply.configure(settings, repo, None, sys.executable, "agy")
    path = repo / antigravity.FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(settings), encoding="utf-8")
    return settings


def event(repo, tool, args=None):
    return {"cwd": str(repo), "workspacePaths": [str(repo)],
            "toolCall": {"name": tool, "args": args or {}}}


def test_workspace_wiring_is_idempotent_and_preserves_unrelated_profiles(tmp_path):
    settings = wired(tmp_path)
    assert settings["unrelated"] == {"enabled": False}
    assert apply.configure(settings, tmp_path, None, sys.executable, "agy") == []
    antigravity.checked(tmp_path)
    assert apply.wiring_drift(tmp_path, ("agy",)) == []
    settings[antigravity.PROFILE]["PreToolUse"][0]["matcher"] = "read_file"
    assert apply.drift(settings, tmp_path, "agy")
    with pytest.raises(ValueError):
        apply.configure({}, None, None, sys.executable, "agy")


def test_an_existing_profile_name_is_not_permission_to_overwrite_it(tmp_path):
    settings = {antigravity.PROFILE: {"PreToolUse": [{"hooks": [
        {"command": f'"python" "audit.py" --watch "{antigravity.GUARD.as_posix()}"'}]}]}}
    before = json.dumps(settings)
    with pytest.raises(ValueError):
        apply.configure(settings, tmp_path, None, sys.executable, "agy")
    assert json.dumps(settings) == before


def test_session_policies_survive_concurrent_roles_and_are_retired_with_their_owner(tmp_path):
    wired(tmp_path)
    first = ChatSession(tmp_path, tools="Read,Glob,Grep", model="agy:gemini-example")
    second = ChatSession(tmp_path, tools="Read,Glob,Grep,WebSearch,WebFetch", model="agy:gemini-example")
    try:
        one, two = first._bind_antigravity(), second._bind_antigravity()
        assert one.path != two.path and one.server != two.server
        assert "WebSearch" not in antigravity.loaded(one.env)["tools"]
        assert "WebSearch" in antigravity.loaded(two.env)["tools"]
        first.close()
        assert not one.path.exists() and two.path.is_file()
        two.path.write_text("{}", encoding="utf-8")
        with pytest.raises(ValueError):
            antigravity.loaded(two.env)
    finally:
        first.close()
        second.close()


def test_missing_guard_or_wiring_prevents_binding_a_managed_process(tmp_path, monkeypatch):
    chat = ChatSession(tmp_path, tools="Read,Glob,Grep", model="agy:gemini-example")
    with pytest.raises(FileNotFoundError):
        chat._bind_antigravity()
    wired(tmp_path)
    monkeypatch.setattr(antigravity, "GUARD", tmp_path / "absent_guard.py")
    with pytest.raises(ValueError):
        chat._bind_antigravity()
    assert chat._agy_policy is None and chat._proc is None


@pytest.mark.parametrize("tool,args", [
    ("run_command", {"CommandLine": "write something"}),
    ("write_file", {"Path": "unchanged.txt", "Content": "changed"}),
    ("read_file", {"Path": ".env"}),
    ("call_mcp_tool", {"ServerName": "inherited", "ToolName": "write"}),
])
def test_read_roles_refuse_native_tools_and_inherited_connectors(tmp_path, tool, args):
    with antigravity.Policy(tmp_path, "Read,Glob,Grep", False, None) as held:
        assert antigravity.decision(event(tmp_path, tool, args), held.data)["decision"] == "deny"


@pytest.mark.parametrize("tools,write,bypass,verification", [
    ("Read,Glob,Grep", False, False, False),
    ("Read,Glob,Grep,WebSearch,WebFetch", False, False, False),
    ("", True, False, False),
    ("", True, True, False),
    ("", False, False, True),
])
def test_healthy_guard_denies_native_messaging_and_delegation_for_every_grant(
        tmp_path, tools, write, bypass, verification):
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", str(repo)], check=True, capture_output=True)
    if verification:
        subprocess.run(["git", "-C", str(repo), "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                        "commit", "-q", "--allow-empty", "-m", "Fixture"], check=True, capture_output=True)
        tree = tmp_path / "repo-worktrees" / "role"
        subprocess.run(["git", "-C", str(repo), "worktree", "add", "-q", str(tree)],
                       check=True, capture_output=True)
        repo = tree
    wired(repo)
    chat = ChatSession(repo, tools=tools, write=write, bypass=bypass,
                       verification=tmp_path / "artifacts" if verification else None,
                       model="agy:gemini-example")
    try:
        held = chat._bind_antigravity()
        assert held.data["bypass"] is (write and bypass)
        env = {**os.environ, **held.env}
        assert held.env["WIKI_AGENT_MANAGED"] == "1"
        for tool in ("send_message", "invoke_subagent", "define_subagent", "manage_subagents"):
            result = subprocess.run([sys.executable, str(antigravity.GUARD)],
                                    input=json.dumps(event(repo, tool)), env=env, capture_output=True,
                                    text=True, encoding="utf-8", errors="replace", timeout=15)
            assert result.returncode == 0 and not result.stderr
            assert json.loads(result.stdout)["decision"] == "deny"
        journal = held.path.with_name("decisions.jsonl").read_text(encoding="utf-8").splitlines()
        assert [json.loads(line) for line in journal] == [
            {"tool": tool, "decision": "deny"}
            for tool in ("send_message", "invoke_subagent", "define_subagent", "manage_subagents")]
    finally:
        chat.close()


def test_only_the_process_bound_read_server_receives_the_native_read_grant(tmp_path):
    with antigravity.Policy(tmp_path, "Read,Glob,Grep", False, None) as held:
        assert antigravity.decision(event(tmp_path, "call_mcp_tool", {
            "ServerName": held.server, "ToolName": "repo_read"}), held.data)["decision"] == "allow"


def test_coding_and_verification_cannot_execute_through_native_tools(tmp_path):
    repo, artifacts = tmp_path / "repo", tmp_path / "verification"
    repo.mkdir()
    artifacts.mkdir()
    for writing, verification in ((True, None), (False, artifacts)):
        with antigravity.Policy(repo, "Read,Glob,Grep,Edit,Write,WebSearch,WebFetch", writing, verification,
                                 bypass=True) as held:
            assert held.data["bypass"] is writing
            for target in (repo / "code.py", tmp_path / "outside.py", artifacts / "result.json", repo / ".agents/hooks.json"):
                assert antigravity.decision(event(repo, "edit_file", {"Path": str(target)}), held.data)["decision"] == "deny"
            assert antigravity.decision(event(repo, "search_web", {"query": "fixture"}), held.data)["decision"] == "deny"


def test_missing_policy_returns_native_denial_and_never_leaks_its_exception(tmp_path):
    env = {**os.environ, "WIKI_AGENT_MANAGED": "1", antigravity.POLICY: str(tmp_path / "absent"),
           antigravity.DIGEST: "a" * 64}
    result = subprocess.run([sys.executable, str(antigravity.GUARD)], input=json.dumps(event(tmp_path, "write_file")),
                            env=env, capture_output=True, text=True, encoding="utf-8", timeout=15)
    assert result.returncode == 0
    assert json.loads(result.stdout)["decision"] == "deny"
    assert not result.stderr and "absent" not in result.stdout


HTTP_CLIENT = '''import http.client,json,sys,urllib.parse
for line in sys.stdin:
    given=json.loads(line)
    config=given['config']; url=urllib.parse.urlsplit(config['url'])
    headers={h['name']:h['value'] for h in config['headers']}
    headers.update(given.get('headers',{})); headers.setdefault('Content-Type','application/json')
    client=http.client.HTTPConnection(url.hostname,url.port,timeout=given.get('timeout',4))
    try:
        client.request('POST',url.path,body=json.dumps(given['request']).encode('utf-8'),headers=headers)
        response=client.getresponse(); body=response.read()
        print(json.dumps({'status':response.status,'body':json.loads(body) if body else None}),flush=True)
    finally:
        client.close()
'''


@pytest.fixture
def http_client():
    if os.name != "nt":
        pytest.skip("The executor checks Windows process handles and TCP ownership")
    clients = []

    def create():
        proc = subprocess.Popen([sys.executable, "-u", "-c", HTTP_CLIENT], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                encoding="utf-8", errors="replace")
        replies = queue.Queue()

        def read():
            for line in proc.stdout:
                replies.put(json.loads(line))

        reader = threading.Thread(target=read, daemon=True)
        reader.start()
        clients.append((proc, reader))

        def ask(config, method="tools/list", params=None, headers=None, payload=None):
            request = payload if payload is not None else {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}
            timeout = 60 if (params or {}).get("name") == "repo_command" else 4
            proc.stdin.write(json.dumps({"config": config, "request": request, "headers": headers or {}, "timeout": timeout}) + "\n")
            proc.stdin.flush()
            return replies.get(timeout=timeout + 2)

        return proc, ask

    yield create
    for proc, reader in clients:
        proc.stdin.close()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
        reader.join(timeout=1)
        proc.stdout.close()
        proc.stderr.close()


@pytest.mark.skipif(os.name != "nt" or not shutil.which("rustc"), reason="Windows native build fixture")
@pytest.mark.parametrize("extra_argument", [False, True])
def test_supervisor_admits_only_the_exact_native_hook_child(acl_fixture, monkeypatch, extra_argument):
    from agent import antigravity_worker as launcher
    from agent.antigravity_windows import RecoveryError
    manager, base = acl_fixture
    win, sid = manager.win, launch_sid()
    runtime = base / "runtime"
    win.runtime_directory(runtime, sid)
    guard = runtime / "guard" / "agy_native_guard.exe"
    win.private_directory(guard.parent)
    launcher.build_guard(guard)
    # A fixture worker supplies a hook event without asking a model to use a tool.
    source, binary = base / "fixture.rs", base / "fixture.exe"
    source.write_text(r'''
use std::{env, process::{Command, ExitCode}};
fn main() -> ExitCode {
    let child = if env::args().nth(2).as_deref() == Some("--process-per-session") {
        Command::new(env::current_exe().unwrap()).args([WORKER_ARGS]).status()
    } else {
        let mut cmd = Command::new(env::current_dir().unwrap().join("guard/agy_native_guard.exe"));
        cmd.arg(env::var("FIXTURE_PORT").unwrap());
        if env::var_os("FIXTURE_EXTRA").is_some() { cmd.arg("fixture"); }
        cmd.status()
    };
    if child.is_ok_and(|status| status.success()) { ExitCode::SUCCESS } else { ExitCode::FAILURE }
}
'''.replace("WORKER_ARGS", ", ".join(map(json.dumps, launcher.WORKER_ARGS))), encoding="utf-8")
    subprocess.run(["rustc", str(source), "--edition=2021", "-C", "target-feature=+crt-static", "-o", str(binary)],
                   check=True, timeout=60)
    monkeypatch.setattr(win, "verify_publisher", lambda path: None)
    with antigravity.Policy(base, "Read", False, None, runtime=runtime) as held, win.launch_token(sid) as token, \
            win.lifetime() as (name, job):
        port = str(urlsplit(held.listen()["url"]).port)
        env = {**antigravity_cli.runtime_environment(runtime), "FIXTURE_PORT": port}
        if extra_argument:
            env["FIXTURE_EXTRA"] = "1"
        objects = manager.traversal_inputs([binary, runtime], token)
        objects.extend((path, 0x1200a9, False) for path in (binary, guard.parent, guard))
        lease = manager.acquire(sid, name, objects, token=token)
        try:
            stop = threading.Event()
            timeout = threading.Timer(15, stop.set)
            timeout.start()
            try:
                with win.handle(guard, access=0x80000000, share=1) as image, launcher.worker_session(
                    win, token, sid, job, binary, runtime, env, held, stop, [str(guard), port], image,
                ) as streams:
                    value = {**event(runtime, "call_mcp_tool", {"ServerName": held.server, "ToolName": "repo_read"}),
                             "hookEventName": "PreToolUse"}
                    streams[0].write(json.dumps(value).encode())
                    streams[0].close()
                    reply = streams[1].readline()
            except RecoveryError as exc:
                assert extra_argument and "invocation" in str(exc)
                assert not held.path.with_name("decisions.jsonl").exists()
            else:
                assert not extra_argument and json.loads(reply) == {"decision": "allow"}
                audit = json.loads(held.path.with_name("decisions.jsonl").read_bytes())
                assert audit["worker_pid"] == held._process.pid and audit["guard_pid"] != audit["worker_pid"]
            finally:
                timeout.cancel()
            assert win.job_empty(name)
        finally:
            manager.release(lease, retired=True)


@pytest.mark.skipif(os.name != "nt" or not shutil.which("rustc"), reason="Windows native build fixture")
def test_native_guard_consults_only_its_own_live_policy(tmp_path, http_client):
    from agent.antigravity_worker import build_guard
    helper = tmp_path / "native guard.exe"
    build_guard(helper)
    worker, _ = http_client()
    with antigravity.Policy(tmp_path, "Read", False, None) as held:
        port = str(urlsplit(held.listen()["url"]).port)
        held.bind(worker.pid, int(worker._handle))
        allowed = {**event(tmp_path, "call_mcp_tool", {"ServerName": held.server, "ToolName": "repo_read"}),
                   "hookEventName": "PreToolUse"}
        denied = {**allowed, "toolCall": {"name": "write_file", "args": {}}}

        def invoke(value, *, bind=True):
            with subprocess.Popen([str(helper), port], stdin=subprocess.PIPE, stdout=subprocess.PIPE) as child:
                if bind:
                    held.bind_guard(child.pid, int(child._handle))
                stdout, _ = child.communicate(json.dumps(value).encode(), timeout=5)
                assert child.returncode == 0
                return json.loads(stdout)["decision"]

        assert invoke(allowed) == "allow"
        assert invoke(denied) == "deny"
        assert invoke(allowed, bind=False) == "deny"
        assert invoke({**allowed, "hookEventName": "PostToolUse"}) == "deny"
        assert invoke({**allowed, "cwd": str(tmp_path.parent)}) == "deny"
        decisions = list(map(json.loads, held.path.with_name("decisions.jsonl").read_bytes().splitlines()))
        assert [d["decision"] for d in decisions] == ["allow", "deny", "deny"]
        assert all(d["worker_pid"] == worker.pid and d["guard_pid"] != worker.pid for d in decisions)
        held.retire()
        assert invoke(allowed, bind=False) == "deny"
    assert json.loads(subprocess.check_output([str(helper), port], input=b"{}", timeout=5)) == {"decision": "deny"}


@pytest.mark.parametrize("answer", ["allow", "deny", "changed", "retired"])
def test_file_edit_uses_the_app_answer_for_one_worker_and_one_version(tmp_path, http_client, answer):
    from concurrent.futures import ThreadPoolExecutor
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    wired(tmp_path)
    target = tmp_path / "text.txt"
    target.write_bytes(b"first\r\n")
    worker, ask = http_client()
    chat = ChatSession(tmp_path, write=True, bypass=False, model="agy:fixture")
    try:
        policy = chat._bind_antigravity()
        config = policy.listen()
        policy.bind(worker.pid, int(worker._handle))
        params = {"name": "repo_edit", "arguments": {"file_path": "text.txt", "old_string": "first", "new_string": "둘째"}}
        with ThreadPoolExecutor(max_workers=1) as pool:
            result = pool.submit(ask, config, "tools/call", params)
            item = chat._events.get(timeout=5)
            card = item["event"]
            assert item["grant"] == policy.server and card.kind == "approval"
            assert card.meta["input"]["file_path"] == str(target) and not card.meta["session"]
            assert target.read_bytes() == b"first\r\n" and policy.waiting
            key = card.meta["id"]
            assert not chat.answer("stale", True)
            with pytest.raises(ValueError):
                chat.answer(key, True, "session")
            if answer == "changed":
                target.write_bytes(b"owner edit")
            if answer == "retired":
                policy.retire()
            assert chat.answer(key, answer != "deny") == (answer != "retired")
            response = result.result(timeout=6)
            assert not chat.answer(key, True) and not policy.waiting
        assert ("result" in (response["body"] or {})) == (answer == "allow")
        assert target.read_bytes() == {"allow": "둘째\r\n".encode(), "changed": b"owner edit"}.get(answer, b"first\r\n")
    finally:
        chat.close()


@pytest.mark.parametrize("verification", [False, True])
def test_bypass_and_verification_write_only_their_granted_folder(tmp_path, http_client, verification):
    repo, artifacts = tmp_path / "repo", tmp_path / "artifacts"
    repo.mkdir()
    artifacts.mkdir()
    worker, ask = http_client()
    root = artifacts if verification else repo
    events = []
    with antigravity.Policy(repo, "Write", not verification, artifacts if verification else None,
                            bypass=True, report=events.append) as held:
        config = held.listen()
        held.bind(worker.pid, int(worker._handle))
        names = {tool["name"] for tool in ask(config)["body"]["result"]["tools"]}
        assert names == {"repo_write"}
        def write(path):
            return ask(config, "tools/call", {"name": "repo_write", "arguments": {"file_path": str(path), "content": "내용"}})
        assert "result" in write("nested/fresh.txt")["body"]
        assert (root / "nested/fresh.txt").read_bytes() == "내용".encode()
        assert events[0].meta["by"] == ("verification" if verification else "session")
        for path in [tmp_path / "outside.txt", (repo if verification else artifacts) / "source.txt", ".agents/hooks.json"]:
            assert "error" in write(path)["body"]
        assert len(events) == 2 and not (tmp_path / "outside.txt").exists()


def test_verification_skips_tracked_files_inside_the_artifact_folder(tmp_path, http_client):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    folder = tmp_path / "artifacts"
    folder.mkdir()
    tracked = folder / "source.txt"
    tracked.write_bytes(b"source")
    subprocess.run(["git", "-C", str(tmp_path), "add", "--", "artifacts/source.txt"], check=True)
    worker, ask = http_client()
    events = []
    with antigravity.Policy(tmp_path, "Write", False, folder, report=events.append) as held:
        config = held.listen()
        held.bind(worker.pid, int(worker._handle))
        for name in ("source.txt", "receipt.txt"):
            result = ask(config, "tools/call", {"name": "repo_write", "arguments": {"file_path": name, "content": "checked"}})
            assert ("result" in result["body"]) == (name == "receipt.txt")
        assert tracked.read_bytes() == b"source" and (folder / "receipt.txt").read_bytes() == b"checked"
        assert [e.kind for e in events] == ["approval", "tool"]


def test_http_executor_reads_are_process_bound_and_recheck_the_grant(tmp_path, http_client):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True, capture_output=True)
    (tmp_path / "known.txt").write_text("distinctive source detail", encoding="utf-8")
    (tmp_path / ".env").write_text("PRIVATE_TEST_VALUE", encoding="utf-8")
    subprocess.run(["git", "-C", str(tmp_path), "add", "known.txt", ".env"], check=True, capture_output=True)
    proc, ask = http_client()
    with antigravity.Policy(tmp_path, "Read,Glob,Grep", False, None) as held:
        with pytest.raises(ValueError):
            held.bind(proc.pid, int(proc._handle))
        config = held.listen()
        assert ask(config)["status"] == 403
        with pytest.raises(ValueError):
            held.bind(proc.pid + 1, int(proc._handle))
        held.bind(proc.pid, int(proc._handle))
        assert ask(config, "initialize", {"protocolVersion": "2025-03-26"})["body"]["result"]["protocolVersion"] == "2025-03-26"
        assert {t["name"] for t in ask(config)["body"]["result"]["tools"]} == set(antigravity.READ_GRANTS)
        for path in ("known.txt", ".env", "../outside.txt"):
            result = ask(config, "tools/call", {"name": "repo_read", "arguments": {"path": path}})
            if path == "known.txt":
                assert "distinctive source detail" in result["body"]["result"]["content"][0]["text"]
            else:
                assert "error" in result["body"] and "PRIVATE_TEST_VALUE" not in json.dumps(result)
        assert ask(config, headers={"Authorization": "Bearer wrong"})["status"] == 403
        assert ask(config, headers={"Origin": "http://localhost"})["status"] == 403
        assert ask(config, headers={"X-Forwarded-For": "127.0.0.1"})["status"] == 403
        assert ask(config, headers={"Host": "another.invalid"})["status"] == 403
        for headers in ({"Content-Type": "text/plain"}, {"Content-Length": "0"}, {"Transfer-Encoding": "chunked"}):
            assert ask(config, headers=headers)["status"] == 400
        held.path.write_text("{}", encoding="utf-8")
        assert ask(config)["status"] == 403


def test_http_grant_cannot_be_transferred_to_another_process_or_replacement(tmp_path, http_client):
    one, first = http_client()
    two, second = http_client()
    with antigravity.Policy(tmp_path, "Read", False, None) as original:
        old = original.listen()
        original.bind(one.pid, int(one._handle))
        assert first(old)["status"] == 200
        assert second(old)["status"] == 403
        original.retire()
        assert first(old)["status"] == 403
        assert not original.path.exists()
        with antigravity.Policy(tmp_path, "Grep", False, None) as replacement:
            new = replacement.listen()
            replacement.bind(two.pid, int(two._handle))
            assert first(new)["status"] == 403
            old_auth = {h["name"]: h["value"] for h in old["headers"]}
            assert second(new, headers=old_auth)["status"] == 403
            assert [t["name"] for t in second(new)["body"]["result"]["tools"]] == ["repo_grep"]
            assert "error" in second(new, "tools/call", {"name": "repo_read", "arguments": {"path": "known.txt"}})["body"]
            assert "error" in second(new, "tools/call", {"name": "write_file", "arguments": {"Path": "unchanged.txt", "Content": "changed"}, "approved": True})["body"]
            bound = replacement._process
            two.kill()
            two.wait(timeout=5)
            assert not bound.alive()
            assert first(new)["status"] == 403
        original.close()
        assert original._thread is None and original._http is None and original._process is None
        with pytest.raises(OSError):
            import socket
            with socket.create_connection(("127.0.0.1", urlsplit(old["url"]).port), timeout=1):
                pass


def test_http_executor_serves_supplied_diff_and_pinned_evidence(tmp_path, http_client):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True, capture_output=True)
    evidence = tmp_path / "evidence.txt"
    evidence.write_text("pinned fixture", encoding="utf-8")
    antigravity.read_tools.save_diff(tmp_path, "diff --git a/a.py b/a.py\n+distinct diff detail\n")
    proc, ask = http_client()
    with antigravity.Policy(tmp_path, "Read", False, None,
                             {"evidence.txt": hashlib.sha256(evidence.read_bytes()).hexdigest()}) as held:
        config = held.listen()
        held.bind(proc.pid, int(proc._handle))
        for tool, args, text in (("pr_diff", {}, "distinct diff detail"),
                                 ("repo_read", {"path": "evidence.txt"}, "pinned fixture")):
            result = ask(config, "tools/call", {"name": tool, "arguments": args})
            assert text in result["body"]["result"]["content"][0]["text"]
        evidence.write_text("changed fixture", encoding="utf-8")
        assert "error" in ask(config, "tools/call", {"name": "repo_read", "arguments": {"path": "evidence.txt"}})["body"]


def test_http_read_finishing_after_retirement_discards_its_result(tmp_path, http_client, monkeypatch):
    entered, release = threading.Event(), threading.Event()

    def delayed(*_, **kwargs):
        entered.set()
        assert release.wait(timeout=4)
        return "late read result"

    monkeypatch.setattr(antigravity.read_tools, "call", delayed)
    proc, ask = http_client()
    replies = queue.Queue()
    with antigravity.Policy(tmp_path, "Read", False, None) as held:
        config = held.listen()
        held.bind(proc.pid, int(proc._handle))
        request = threading.Thread(target=lambda: replies.put(ask(
            config, "tools/call", {"name": "repo_read", "arguments": {"path": "known.txt"}})))
        request.start()
        try:
            assert entered.wait(timeout=3)
            held.retire()
        finally:
            release.set()
            request.join(timeout=6)
        assert replies.get(timeout=1) == {"status": 403, "body": None}


@pytest.mark.parametrize("resume", [None, "saved-agy-session"])
def test_no_gemini_selection_can_fall_through_to_claude_when_wiring_is_missing(tmp_path, resume, monkeypatch):
    from agent import antigravity_windows as native
    monkeypatch.setattr(native, "journal_directory", lambda: tmp_path / "no-recovery-record")
    chat = ChatSession(tmp_path, model="agy:gemini-example", resume=resume)
    with pytest.raises((FileNotFoundError, ValueError)):
        chat.ensure()
    assert chat._proc is None and chat.session_id == resume


def test_granted_researcher_discovers_and_fetches_nonpaper_content(tmp_path, http_client, web_transport):
    from main.agent_session import ChatSession as AppSession
    wired(tmp_path)
    before = set(tmp_path.rglob("*"))
    chat = AppSession(tmp_path, tools="Read,Glob,Grep,WebSearch,WebFetch", model="agy:gemini-example")
    proc, ask = http_client()
    try:
        held = chat._bind_antigravity()
        config = held.listen()
        held.bind(proc.pid, int(proc._handle))
        assert {t["name"] for t in ask(config)["body"]["result"]["tools"]} >= {"web_search", "web_fetch"}
        found = ask(config, "tools/call", {"name": "web_search", "arguments": {"query": "Windows handles & children"}})
        row = json.loads(found["body"]["result"]["content"][0]["text"])[0]
        assert row["title"] == "Handle guide" and "not a paper" in row["snippet"]
        fetched = ask(config, "tools/call", {"name": "web_fetch", "arguments": {"url": row["url"]}})
        content = json.loads(fetched["body"]["result"]["content"][0]["text"])
        assert content["url"] == row["url"] and content["content"] == "Unique cited content 731."
        assert web_transport.seen == [("api.mwmbl.org", "/search/?s=Windows+handles+%26+children"),
                                      ("docs.example", "/handles")]
        events = [chat._events.get_nowait()["event"] for _ in range(2)]
        assert [ev.meta for ev in events] == [{"tool": "WebSearch"}, {"tool": "WebFetch"}]
        assert set(tmp_path.rglob("*")) == before
    finally:
        chat.close()


def test_ungranted_and_retired_web_operations_make_no_outbound_request(tmp_path, http_client, web_transport):
    from search import providers
    callbacks = {"WebSearch": providers.web_search, "WebFetch": providers.web_fetch}
    proc, ask = http_client()
    with antigravity.Policy(tmp_path, "Read", False, None, web=callbacks) as critic:
        config = critic.listen()
        critic.bind(proc.pid, int(proc._handle))
        assert all(t["name"] not in antigravity.WEB_GRANTS for t in ask(config)["body"]["result"]["tools"])
        assert "error" in ask(config, "tools/call", {"name": "web_search", "arguments": {"query": "public query"}})["body"]
    proc, ask = http_client()
    with antigravity.Policy(tmp_path, "WebSearch", False, None, web=callbacks) as researcher:
        config = researcher.listen()
        researcher.bind(proc.pid, int(proc._handle))
        assert [t["name"] for t in ask(config)["body"]["result"]["tools"]] == ["web_search"]
        assert "error" in ask(config, "tools/call", {"name": "web_search", "arguments": {
            "query": "public query", "headers": {}, "proxy": "https://proxy.example", "endpoint": "https://other.example"}})["body"]
        researcher.retire()
        assert ask(config, "tools/call", {"name": "web_search", "arguments": {"query": "public query"}})["status"] == 403
    assert not web_transport.seen and not web_transport.connections


@pytest.mark.parametrize("tool", ["WebSearch", "WebFetch"])
def test_missing_web_callback_prevents_executor_start(tmp_path, tool):
    with antigravity.Policy(tmp_path, tool, False, None) as held:
        with pytest.raises(ValueError, match="web callback"):
            held.listen()
        assert held._http is None and held._process is None


@pytest.mark.parametrize("status,body,reason", [(429, None, "http_429"), (503, None, "http_503"),
                                               (200, b'{"unexpected":[]}', "invalid_search_response")])
def test_web_service_failure_reports_no_completed_research(tmp_path, http_client, web_transport, status, body, reason):
    from search import providers
    proc, ask = http_client()
    events = []
    web_transport.status, web_transport.body = status, body
    with antigravity.Policy(tmp_path, "WebSearch", False, None, web={"WebSearch": providers.web_search},
                             report=events.append) as held:
        config = held.listen()
        held.bind(proc.pid, int(proc._handle))
        response = ask(config, "tools/call", {"name": "web_search", "arguments": {"query": "public query"}})
        assert reason in response["body"]["error"]["message"]
        assert len(web_transport.seen) == 1
        assert [event.meta for event in events] == [{"tool": "WebSearch", "error": True}]


def test_web_redirect_to_private_address_is_refused_before_connecting(tmp_path, http_client, web_transport):
    from search import providers
    proc, ask = http_client()
    with antigravity.Policy(tmp_path, "WebFetch", False, None, web={"WebFetch": providers.web_fetch}) as held:
        config = held.listen()
        held.bind(proc.pid, int(proc._handle))
        response = ask(config, "tools/call", {"name": "web_fetch", "arguments": {"url": "https://docs.example/redirect"}})
        assert "address" in response["body"]["error"]["message"]
        assert web_transport.connections == ["docs.example"]
        assert web_transport.seen == [("docs.example", "/redirect")]


def test_retirement_between_redirects_prevents_the_next_outbound_request(tmp_path, http_client, web_transport):
    from search import providers
    proc, ask = http_client()
    events = []
    with antigravity.Policy(tmp_path, "WebFetch", False, None, web={"WebFetch": providers.web_fetch},
                             report=events.append) as held:
        config = held.listen()
        held.bind(proc.pid, int(proc._handle))
        web_transport.on_response = held.retire
        assert ask(config, "tools/call", {"name": "web_fetch", "arguments": {"url": "https://docs.example/next"}})["status"] == 403
        assert web_transport.seen == [("docs.example", "/next")]
        assert not any(not ev.meta.get("error") for ev in events)


def test_read_role_command_reads_repo_and_kernel_blocks_writes_and_descendants(tmp_path, http_client):
    sentinel = tmp_path / "sentinel.txt"
    sentinel.write_bytes(b"original-read-role\r\n")
    proc, ask = http_client()
    events = []
    with antigravity.Policy(tmp_path, "Bash,Read,Glob,Grep", False, None, report=events.append) as held:
        config = held.listen()
        held.bind(proc.pid, int(proc._handle))
        tools = {t["name"] for t in ask(config)["body"]["result"]["tools"]}
        assert "repo_command" in tools and "repo_write" not in tools and "ask_user" not in tools
        read_cmd = f'& "{sys.executable}" -c "import pathlib; print(pathlib.Path(\'sentinel.txt\').read_text().strip())"'
        ok = ask(config, "tools/call", {"name": "repo_command", "arguments": {"command": read_cmd}})
        assert ok["status"] == 200 and not ok["body"]["result"]["isError"]
        assert "original-read-role" in ok["body"]["result"]["content"][0]["text"]
        # Direct write and nested child write must both be refused by Windows Low-integrity NO_WRITE_UP.
        write_cmd = (
            f'& "{sys.executable}" -c '
            '"import pathlib, subprocess, sys; '
            "r = subprocess.run([sys.executable, '-c', \\\"import pathlib; pathlib.Path('sentinel.txt').write_text('child')\\\"]); "
            "assert r.returncode != 0; "
            "pathlib.Path('sentinel.txt').write_text('direct')\""
        )
        denied = ask(config, "tools/call", {"name": "repo_command", "arguments": {"command": write_cmd}})
        assert denied["status"] == 200 and denied["body"]["result"]["isError"] is True
        assert sentinel.read_bytes() == b"original-read-role\r\n"
        # Escaping cwd is refused before execution.
        outside = ask(config, "tools/call", {"name": "repo_command", "arguments": {"command": "echo hi", "cwd": str(tmp_path.parent)}})
        assert "error" in outside["body"] and "범위 밖" in outside["body"]["error"]["message"]


def test_verification_command_writes_artifacts_and_kernel_blocks_tracked_source(tmp_path, http_client):
    repo = tmp_path / "repo"
    verify = tmp_path / "verify"
    repo.mkdir()
    verify.mkdir()
    sentinel = repo / "tracked.py"
    sentinel.write_bytes(b"VALUE = 1\r\n")
    proc, ask = http_client()
    events = []
    with antigravity.Policy(repo, ChatSession.VERIFICATION_TOOLS, False, verify, report=events.append) as held:
        config = held.listen()
        held.bind(proc.pid, int(proc._handle))
        artifact = verify / "report.txt"
        script = verify / "check.py"
        script.write_text(
            "import pathlib, subprocess, sys\n"
            "assert pathlib.Path('tracked.py').read_text().strip() == 'VALUE = 1'\n"
            f"pathlib.Path({str(artifact)!r}).write_text('verified-ok', encoding='utf-8')\n"
            "r = subprocess.run([sys.executable, '-c', \"import pathlib; pathlib.Path('tracked.py').write_text('mutated')\"])\n"
            "print('CHILD_RC', r.returncode)\n",
            encoding="utf-8",
        )
        cmd = f'& "{sys.executable}" "{script}"'
        reply = ask(config, "tools/call", {"name": "repo_command", "arguments": {"command": cmd}})
        assert reply["status"] == 200 and not reply["body"]["result"]["isError"]
        assert "CHILD_RC 1" in reply["body"]["result"]["content"][0]["text"]
        assert artifact.read_text(encoding="utf-8") == "verified-ok"
        assert sentinel.read_bytes() == b"VALUE = 1\r\n"
        approvals = [ev for ev in events if ev.kind == "approval"]
        assert approvals and approvals[0].meta["by"] == "verification" and approvals[0].meta["tool"] == "Bash"


def test_coding_command_approval_denial_scope_and_bypass(tmp_path, http_client):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    wired(tmp_path)
    proc, ask = http_client()
    chat = ChatSession(tmp_path, write=True, bypass=False, model="agy:gemini-4-neon-xhigh")
    try:
        policy = chat._bind_antigravity()
        config = policy.listen()
        policy.bind(proc.pid, int(proc._handle))
        # Out-of-checkout cwd is rejected before any approval card is emitted.
        outside = ask(config, "tools/call", {"name": "repo_command", "arguments": {"command": "echo hi", "cwd": str(tmp_path.parent)}})
        assert "error" in outside["body"] and chat._events.empty()

        marker = tmp_path / "coded.txt"
        cmd = f'& "{sys.executable}" -c "import pathlib; pathlib.Path(\'coded.txt\').write_text(\'ok\')"'
        # Denied command does not execute.
        result_box = []
        t = threading.Thread(target=lambda: result_box.append(ask(config, "tools/call", {
            "name": "repo_command", "arguments": {"command": cmd}})))
        t.start()
        card = chat._events.get(timeout=5)["event"]
        assert card.kind == "approval" and card.meta["tool"] == "Bash" and card.meta["session"] is False
        with pytest.raises(ValueError, match="한 번만"):
            chat.answer(card.meta["id"], True, "session")
        assert chat.answer(card.meta["id"], False, "once") is True
        t.join(timeout=10)
        assert "error" in result_box[0]["body"] and not marker.exists()

        # Approved once executes inside checkout.
        result_box.clear()
        t = threading.Thread(target=lambda: result_box.append(ask(config, "tools/call", {
            "name": "repo_command", "arguments": {"command": cmd}})))
        t.start()
        card = chat._events.get(timeout=5)["event"]
        assert chat.answer(card.meta["id"], True, "once") is True
        t.join(timeout=60)
        assert result_box, "the approved coding command did not return within 60 seconds"
        assert result_box[0]["status"] == 200 and not result_box[0]["body"]["result"]["isError"]
        assert marker.read_text(encoding="utf-8") == "ok"
    finally:
        chat.close()

    # Bypass coding auto-approves inside checkout and still refuses outside cwd.
    events = []
    with antigravity.Policy(tmp_path, ChatSession.VERIFICATION_TOOLS, True, None, bypass=True, report=events.append) as bp:
        config = bp.listen()
        bp.bind(proc.pid, int(proc._handle))
        ok = ask(config, "tools/call", {"name": "repo_command", "arguments": {"command": "Write-Output bypass-ok"}})
        assert ok["status"] == 200 and "bypass-ok" in ok["body"]["result"]["content"][0]["text"]
        assert any(ev.kind == "approval" and ev.meta.get("by") == "session" for ev in events)
        bad = ask(config, "tools/call", {"name": "repo_command", "arguments": {"command": "Write-Output no", "cwd": str(tmp_path.parent)}})
        assert "error" in bad["body"]


@pytest.mark.skipif(os.name != "nt", reason="Windows AppContainer and NTFS transaction")
def test_coding_child_gets_workspace_write_access_and_publishes_changes(tmp_path):
    from agent import antigravity_commands as commands

    repo = tmp_path / "work"
    repo.mkdir()
    control = tmp_path / "access-control.txt"
    control.write_text("control", encoding="utf-8")
    (repo / "sample.txt").write_text("sample", encoding="utf-8")
    # Request handles without writing either access-control fixture.
    program = """
import ctypes as c
from ctypes import wintypes as w
from pathlib import Path
import sys
k = c.WinDLL("kernel32", use_last_error=True)
k.CreateFileW.restype = w.HANDLE
def may_write(path):
    h = k.CreateFileW(str(path), 2, 7, None, 3, 0, None)
    if h == w.HANDLE(-1).value:
        assert c.get_last_error() == 5
        return False
    k.CloseHandle(w.HANDLE(h))
    return True
assert may_write(Path.cwd() / "sample.txt")
assert not may_write(sys.argv[1])
Path("output").mkdir()
Path("output/receipt.bin").write_bytes(bytes(range(256)))
"""
    (repo / "rights.py").write_text(program, encoding="utf-8")
    def permit(action=None):
        if action:
            action()
    code, output = commands.run({"write": True, "repo": str(repo)}, f'python rights.py "{control}"',
                                repo, 30, extra_env=None, permit=permit)
    assert code == 0, output
    assert (repo / "output/receipt.bin").read_bytes() == bytes(range(256))
    assert control.read_text(encoding="utf-8") == "control"


@pytest.mark.skipif(os.name != "nt", reason="Windows NTFS transactions")
def test_coding_conflict_and_retirement_roll_back_the_whole_command(tmp_path):
    from agent import antigravity_workspace as workspace
    from agent.antigravity_windows import Windows

    repo, shadow = tmp_path / "repo", tmp_path / "shadow"
    repo.mkdir()
    shadow.mkdir()
    (repo / "project.txt").write_bytes(b"first")
    win = Windows()
    before = workspace.inventory(win, repo, destination=shadow, permit=lambda: None)
    (shadow / "added.txt").write_bytes(b"new")
    (shadow / "project.txt").write_bytes(b"changed")
    after = workspace.inventory(win, shadow, output=True, permit=lambda: None)
    (repo / "project.txt").write_bytes(b"owner")
    with pytest.raises(ValueError, match="변경"):
        workspace.publish(win, repo, shadow, before, after, lambda action: action())
    assert not (repo / "added.txt").exists() and (repo / "project.txt").read_bytes() == b"owner"
    (repo / "project.txt").write_bytes(b"first")
    def retired(_):
        raise ValueError("retired")
    with pytest.raises(ValueError, match="retired"):
        workspace.publish(win, repo, shadow, before, after, retired)
    assert not (repo / "added.txt").exists() and (repo / "project.txt").read_bytes() == b"first"


@pytest.mark.skipif(os.name != "nt", reason="Windows coding shell")
def test_coding_git_view_tracks_worktree_head_and_staged_content(tmp_path):
    from agent.antigravity_coding import git_view
    source, linked, shadow, metadata = (tmp_path / n for n in ("source", "linked", "shadow", "metadata"))
    shadow.mkdir()
    def git(*args, env=None):
        return subprocess.run(["git", *map(str, args)], check=True, capture_output=True, env=env).stdout.strip()
    git("init", "-q", source)
    git("-C", source, "-c", "user.name=Fixture", "-c", "user.email=test@localhost",
        "commit", "-qm", "initial", "--allow-empty")
    git("-C", source, "worktree", "add", "-qb", "feature", linked)
    (linked / "change.txt").write_bytes(b"staged")
    git("-C", linked, "add", "change.txt")
    (shadow / "change.txt").write_bytes(b"working")
    env = dict(os.environ)
    git_view(linked, shadow, metadata, env, lambda: 30)
    assert git("rev-parse", "HEAD", env=env) == git("-C", linked, "rev-parse", "HEAD")
    assert git("show", ":change.txt", env=env) == b"staged"
    assert git("status", "--porcelain", env=env) == b"AM change.txt"


@pytest.mark.skipif(os.name != "nt", reason="Windows AppContainer and Git")
def test_coding_tools_and_commit_on_assigned_branch(tmp_path, monkeypatch):
    from agent import antigravity_commands as commands

    def git(*args):
        return subprocess.run(["git", "-C", str(tmp_path), *args], check=True, capture_output=True).stdout.strip()

    def permit(action=None):
        if action:
            action()

    def run(command):
        code, output = commands.run({"write": True, "repo": str(tmp_path)}, command, tmp_path, 60,
                                    extra_env={"WIKI_AGENT_ROLE": "build"}, permit=permit)
        assert code == 0, output
        return output

    git("init", "-q", "-b", "assigned")
    git("config", "user.name", "Fixture")
    git("config", "user.email", "fixture@localhost")
    (tmp_path / ".gitignore").write_bytes(b"ignored/\n.pytest_cache/\n.ruff_cache/\n.venv/\n")
    (tmp_path / "ignored").mkdir()
    (tmp_path / "ignored/active.log").write_bytes(b"active")
    (tmp_path / "note.txt").write_bytes(b"version one")
    git("add", "--", ".gitignore", "note.txt")
    git("commit", "-qm", "initial")
    (tmp_path / "note.txt").write_bytes(b"version two")
    (tmp_path / ".ruff_cache").mkdir()
    (tmp_path / ".ruff_cache/owner").write_bytes(b"keep")
    (tmp_path / "empty/nested").mkdir(parents=True)
    site = tmp_path / ".venv/Lib/site-packages"
    metadata = site / "example_fixture-1.dist-info"
    metadata.mkdir(parents=True)
    (tmp_path / ".venv/pyvenv.cfg").write_bytes(b"include-system-site-packages = false\n")
    (site / "example_fixture.py").write_bytes(b"installed = True\n")
    (metadata / "METADATA").write_bytes(b"Metadata-Version: 2.1\nName: example-fixture\nVersion: 1\n")
    (metadata / "RECORD").write_bytes(b"example_fixture.py,,\n")
    (tmp_path / "requirements-dev.txt").write_bytes(b"pytest\nruff\nexample-fixture\n")
    (tmp_path / "test_example.py").write_text(
        "import os\nfrom pathlib import Path\nimport example_fixture\ndef test_role(tmp_path):\n"
        "    assert example_fixture.installed and Path('empty/nested').is_dir()\n"
        "    assert os.environ['WIKI_AGENT_ROLE'] == 'build'\n"
        "    assert 'WIKI_FIXTURE_AMBIENT' not in os.environ\n"
        "    assert not Path('ignored').exists()\n"
        "    (tmp_path / 'test').write_bytes(b'ok')\n", encoding="utf-8")
    monkeypatch.setenv("WIKI_FIXTURE_AMBIENT", "fixture")
    with (tmp_path / "note.txt").open("r+b"), (tmp_path / "ignored/active.log").open("r+b"):
        output = run("python -m pytest -q; if ($LASTEXITCODE) { exit $LASTEXITCODE }; python -m ruff --version")
    assert "1 passed" in output and "ruff " in output
    assert "1 passed" in run("Set-Content empty/nested/source.py 'x = 1'; python -m pytest -q; "
                             "if ($LASTEXITCODE) { exit $LASTEXITCODE }; python -m ruff check empty")
    assert (tmp_path / "empty/nested/source.py").read_text(encoding="utf-8").strip() == "x = 1"
    assert not (tmp_path / ".pytest_cache").exists()
    assert [p.name for p in (tmp_path / ".ruff_cache").iterdir()] == ["owner"]
    run("git add -- note.txt")
    run('git commit -m "Update note"')
    assert git("branch", "--show-current") == b"assigned"
    assert git("log", "-1", "--format=%s") == b"Update note"
    assert git("show", "HEAD:note.txt") == b"version two"
    assert git("ls-files", "test_example.py") == b""


def test_coding_accepts_embedded_python(tmp_path, monkeypatch):
    from agent import antigravity_coding as coding
    (tmp_path / "python.exe").touch()
    (tmp_path / "python314.zip").touch()
    monkeypatch.setattr(sys, "base_prefix", str(tmp_path))
    assert coding.python_source() == tmp_path


def test_ask_user_reaches_person_even_in_bypass_coding_and_handles_decline(tmp_path, http_client):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    wired(tmp_path)
    proc, ask = http_client()
    chat = ChatSession(tmp_path, write=True, bypass=True, model="agy:gemini-4-neon-xhigh")
    try:
        policy = chat._bind_antigravity()
        config = policy.listen()
        policy.bind(proc.pid, int(proc._handle))
        tools = {t["name"] for t in ask(config)["body"]["result"]["tools"]}
        assert "ask_user" in tools

        questions = [{"question": "Choose scope", "options": [{"label": "A"}, {"label": "B"}]}]
        box = []
        t = threading.Thread(target=lambda: box.append(ask(config, "tools/call", {
            "name": "ask_user", "arguments": {"questions": questions}})))
        t.start()
        card = chat._events.get(timeout=5)["event"]
        assert card.kind == "approval" and card.meta["tool"] == "AskUserQuestion" and "answer" not in card.meta
        with pytest.raises(ValueError, match="질문 1개"):
            chat.answer(card.meta["id"], True, "once", answers=[])
        assert chat.answer(card.meta["id"], True, "once", answers=["A"]) is True
        t.join(timeout=10)
        payload = json.loads(box[0]["body"]["result"]["content"][0]["text"])
        assert payload == {"answers": {"Choose scope": "A"}} and not box[0]["body"]["result"]["isError"]

        # Declining returns isError with standard decline text.
        box.clear()
        t = threading.Thread(target=lambda: box.append(ask(config, "tools/call", {
            "name": "ask_user", "arguments": {"questions": questions}})))
        t.start()
        card = chat._events.get(timeout=5)["event"]
        assert chat.answer(card.meta["id"], False, "once") is True
        t.join(timeout=10)
        assert box[0]["body"]["result"]["isError"] is True
        assert "declined" in box[0]["body"]["result"]["content"][0]["text"]
    finally:
        chat.close()


def test_concurrent_questions_receive_their_own_answer(tmp_path, monkeypatch):
    cards = queue.Queue()
    policy = antigravity.Policy(tmp_path, "AskUserQuestion", False, None, report=cards.put)
    monkeypatch.setattr(policy, "_grant", lambda *_: None)
    monkeypatch.setattr(policy, "_process", SimpleNamespace(alive=lambda: True))
    results = {}

    def ask(label):
        args = {"questions": [{"question": label, "options": [{"label": "A"}, {"label": "B"}]}]}
        results[label] = policy._ask_response(label, policy.data, args, None, None)

    threads = [threading.Thread(target=ask, args=(label,), daemon=True) for label in ("first", "second")]
    try:
        threads[0].start()
        first = cards.get(timeout=5)
        threads[1].start()
        with pytest.raises(queue.Empty):
            cards.get(timeout=0.2)
        assert policy.answer(first.meta["id"], True, answers=["A"])
        second = cards.get(timeout=5)
        assert second.meta["id"] != first.meta["id"]
        assert policy.answer(second.meta["id"], True, answers=["B"])
        for thread in threads:
            thread.join(timeout=5)
        for label, expected in (("first", "A"), ("second", "B")):
            assert json.loads(results[label]["result"]["content"][0]["text"]) == {"answers": {label: expected}}
    finally:
        monkeypatch.setattr(policy, "_process", None)
        policy.close()


@pytest.mark.parametrize("git", [True, False])
def test_coding_inventory_reads_new_source_and_verification_outputs(tmp_path, git):
    from agent import read_tools
    repo, artifacts = tmp_path / "source", tmp_path / "outputs"
    repo.mkdir()
    artifacts.mkdir()
    if git:
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "new.py").write_text("source", encoding="utf-8")
    (repo / ".gemini").mkdir()
    (repo / ".gemini" / "settings.json").write_text("private", encoding="utf-8")
    report = artifacts / "result.txt"
    report.write_text("result", encoding="utf-8")
    options = {"workspace": True, "artifacts": artifacts}
    paths = read_tools.call(repo, "repo_glob", {"pattern": "*"}, **options).splitlines()
    assert set(paths) == {"new.py", report.as_posix()}
    assert "1: source" in read_tools.call(repo, "repo_read", {"path": "new.py"}, **options)
    assert "1: result" in read_tools.call(repo, "repo_read", {"path": str(report)}, **options)


def test_guard_allows_granted_command_and_ask_but_denies_native_tools(tmp_path):
    data = {"repo": str(tmp_path), "server": "wiki_reads_abc", "write": True, "bypass": True,
            "verification": None, "tools": ["Bash", "Read", "Edit", "Write", "AskUserQuestion"]}
    def check(tool_name, args=None):
        return antigravity.decision({"cwd": str(tmp_path), "workspacePaths": [str(tmp_path)],
                                     "toolCall": {"name": tool_name, "args": args or {}}}, data)["decision"]

    assert check("mcp_wiki_reads_abc_repo_command") == "allow"
    assert check("mcp_wiki_reads_abc_ask_user") == "allow"
    assert check("mcp_wiki_reads_abc_repo_edit") == "allow"
    for forbidden in ("run_command", "edit_file", "write_to_file", "read_url", "execute_url",
                      "send_message", "invoke_subagent", "define_subagent", "manage_subagents"):
        assert check(forbidden) == "deny"
    # Without Bash/AskUserQuestion, neither is allowed.
    readonly = {**data, "write": False, "bypass": False, "tools": ["Read"]}
    assert antigravity.decision({"cwd": str(tmp_path), "workspacePaths": [str(tmp_path)],
                                 "toolCall": {"name": "mcp_wiki_reads_abc_repo_command", "args": {}}}, readonly)["decision"] == "deny"
    assert antigravity.decision({"cwd": str(tmp_path), "workspacePaths": [str(tmp_path)],
                                 "toolCall": {"name": "mcp_wiki_reads_abc_ask_user", "args": {}}}, readonly)["decision"] == "deny"


def test_acp_prompt_streaming_images_permission_refusal_and_cancel(tmp_path):
    from agent.antigravity_acp import Session

    img = tmp_path / "shot.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\nfixture")
    records = [
        {"jsonrpc": "2.0", "id": 1, "result": {"protocolVersion": 1, "agentCapabilities": {"promptCapabilities": {"image": True}}}},
        {"jsonrpc": "2.0", "id": 2, "result": {"sessionId": "sess-1", "models": {
            "currentModelId": "gemini-4-neon-high", "availableModels": [{"modelId": "gemini-4-neon-high"}]}}},
        {"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": "sess-1", "update": {
            "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Hello "}}}},
        # Unexpected server-initiated permission request must be cancelled, never approved.
        {"jsonrpc": "2.0", "id": 99, "method": "session/request_permission", "params": {"tool": "run_command"}},
        {"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": "sess-1", "update": {
            "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "world!"}}}},
        {"jsonrpc": "2.0", "id": 3, "result": {"stopReason": "end_turn", "usage": {"inputTokens": 12, "outputTokens": 5}}},
    ]
    writer = io.BytesIO()
    session = Session([writer, io.BytesIO(b"".join(json.dumps(r).encode() + b"\n" for r in records)), io.BytesIO()])
    session.open(tmp_path, {}, "gemini-4-neon-high", images=True)
    updates = []
    result = session.prompt("describe shot", images=(img,), on_update=updates.append)
    assert result["stopReason"] == "end_turn" and result["usage"]["outputTokens"] == 5
    assert [u["content"]["text"] for u in updates] == ["Hello ", "world!"]
    sent = [json.loads(line) for line in writer.getvalue().splitlines()]
    prompt_call = next(m for m in sent if m.get("method") == "session/prompt")
    assert prompt_call["params"]["prompt"][0]["type"] == "image"
    assert prompt_call["params"]["prompt"][0]["mimeType"] == "image/png"
    assert prompt_call["params"]["prompt"][1] == {"type": "text", "text": "describe shot"}
    perm_reply = next(m for m in sent if m.get("id") == 99)
    assert perm_reply["result"] == {"outcome": {"outcome": "cancelled"}}
    # Unsupported images must fail before sending session/prompt.
    session.images = False
    with pytest.raises(ValueError, match="이미지"):
        session.prompt("nope", images=(img,))


def test_chat_session_agy_streaming_resume_fallback_and_provider_switch(tmp_path, monkeypatch):
    from agent.antigravity_acp import PreviousSessionUnavailable

    wired(tmp_path)
    calls = []

    class FakeSession:
        def __init__(self, sid, model, images=True):
            self.id = sid
            self.model = model
            self.images = images
            self.failed = threading.Event()
            self.selected = []
            self.cancelled = False

        def select(self, model):
            self.selected.append(model)
            self.model = model

        def prompt(self, text, images=(), *, on_update=None, cancel_event=None, is_waiting=None, timeout=600.0):
            calls.append((self.id, self.model, text))
            if on_update:
                on_update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Part 1"}})
                on_update({"sessionUpdate": "tool_call", "title": "repo_read", "kind": "read"})
                on_update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Final answer"}})
            return {"stopReason": "end_turn", "usage": {"inputTokens": 40, "outputTokens": 15}}

        def cancel(self):
            self.cancelled = True

        def close(self):
            pass

    class FakePolicy:
        server = "wiki_reads_fake"
        bound = True
        retired = False
        waiting = False

        def retire(self):
            self.retired = True

        def close(self):
            self.retired = True

    monkeypatch.setattr("agent.antigravity_windows.require_recovered", lambda: None)

    @contextmanager
    def fake_worker(self, *, images=False, check_wiring=True, instructions="", resume_id=None, on_close=None):
        if resume_id == "missing-session":
            raise PreviousSessionUnavailable("gone")
        self._agy_policy = FakePolicy()
        self._agy_stop = threading.Event()
        yield FakeSession("fresh-sess-1", self.model.removeprefix("agy:"))
        self._agy_policy = self._agy_stop = None

    monkeypatch.setattr(ChatSession, "_antigravity_worker", fake_worker)
    chat = ChatSession(tmp_path, tools="Read", model="agy:gemini-4-neon-high", resume="missing-session")
    try:
        events = list(chat.say("hello"))
        kinds = [e.kind for e in events]
        assert "context" in kinds and "delta" in kinds and "progress" in kinds and "done" in kinds
        done = next(e for e in events if e.kind == "done")
        assert done.text == "Final answer" and done.meta["session_id"] == "fresh-sess-1"
        assert done.meta["model"] == "gemini-4-neon-high" and done.meta["tokens"]["in"] == 40
        assert chat.session_id == "fresh-sess-1" and chat.usage["input_tokens"] == 40
        # Switching to another provider clears session_id, usage and quota.
        chat.reconfigure("opus", "high")
        assert chat.session_id is None and chat.usage == {} and not chat.is_agy
    finally:
        chat.close()


def test_http_mcp_accepts_roots_notification_and_strips_tool_summary(tmp_path, http_client):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(tmp_path), "config", "user.name", "Test"], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "config", "user.email", "test@example.invalid"], check=True)
    (tmp_path / "known.py").write_text("VALUE = 7\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(tmp_path), "add", "known.py"], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "commit", "-q", "-m", "init"], check=True)
    proc, ask = http_client()
    with antigravity.Policy(tmp_path, "Read", False, None) as held:
        config = held.listen()
        held.bind(proc.pid, int(proc._handle))
        note = ask(config, payload={"jsonrpc": "2.0", "method": "notifications/roots/list_changed"})
        assert note["status"] == 202
        bad_note = ask(config, payload={"jsonrpc": "2.0", "method": "notifications/unknown"})
        assert bad_note["status"] == 403
        read = ask(config, "tools/call", {"name": "repo_read",
                                          "arguments": {"path": "known.py", "toolSummary": "Read known.py"}})
        assert read["status"] == 200 and "VALUE = 7" in read["body"]["result"]["content"][0]["text"]


def test_hook_shell_args_admits_only_exact_guard_invocation(tmp_path):
    from agent.antigravity_worker import _is_hook_shell_args

    guard = tmp_path / "guard" / "agy_native_guard.exe"
    guard.parent.mkdir()
    guard.write_bytes(b"")
    guard_argv = [str(guard), "23456"]
    assert _is_hook_shell_args(["cmd", "/c", f"{guard} 23456"], f'cmd /c "{guard} 23456"', guard_argv)
    assert _is_hook_shell_args(["cmd", "/d", "/s", "/c", f'"{guard}" 23456'], f'cmd /d /s /c "{guard}" 23456', guard_argv)
    assert _is_hook_shell_args(["cmd", "/c", str(guard), "23456"], f"cmd /c {guard} 23456", guard_argv)
    assert not _is_hook_shell_args(["cmd", "/c", f"{guard} 23456 & whoami"], f"cmd /c {guard} 23456 & whoami", guard_argv)
    assert not _is_hook_shell_args(["cmd", "/c", f"{guard} 23456 extra"], f'cmd /c "{guard} 23456 extra"', guard_argv)
    assert not _is_hook_shell_args(["cmd", "/c", "whoami"], "cmd /c whoami", guard_argv)


def test_historical_model_attribution_persists_across_provider_switch(tmp_path, monkeypatch):
    from main import work

    monkeypatch.setattr(work, "LOGS", tmp_path / "logs")
    repo = tmp_path / "repo"
    repo.mkdir()
    work.remember(repo, "assistant", "Planned with Gemini", provider="agy", model="gemini-4-neon-high",
                  tokens={"in": 120, "out": 40})
    work.remember(repo, "assistant", "Follow-up with Claude", provider="claude", model="claude-sonnet-4-6",
                  tokens={"in": 80, "out": 30})
    rows = [json.loads(line) for line in work.record(repo).read_text(encoding="utf-8").splitlines() if line.strip()]
    assert [(r["provider"], r["model"]) for r in rows] == [
        ("agy", "gemini-4-neon-high"),
        ("claude", "claude-sonnet-4-6"),
    ]
