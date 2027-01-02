"""Windows enforcement fixtures and opt-in, prompt-free checks of the installed CLI."""

import hashlib
import io
import json
import os
import queue
import shutil
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from email.message import Message
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

import apply
from agent import ChatSession, antigravity, antigravity_cli, model_profiles
from test_antigravity_leases import launch_sid, wired
from test_antigravity_leases import owned_acl_fixture as owned_acl_fixture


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


def test_launch_inputs_uses_private_settings_with_the_user_profile_exclusively_held(acl_fixture, monkeypatch):
    from agent import antigravity_worker as launcher

    manager, base = acl_fixture
    wired(base)
    home = base / "profile"
    profile = home / ".gemini/antigravity-cli/settings.json"
    profile.parent.mkdir(parents=True)
    original = json.dumps({k: v for k, v in antigravity_cli.PERMISSIONS.items()
                           if k != "enableTerminalSandbox"}).encode("utf-8")
    profile.write_bytes(original)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr(launcher.antigravity_windows, "journal_directory", lambda: manager.directory)
    monkeypatch.setattr(antigravity_cli, "executable", lambda selected: Path(sys.executable))
    monkeypatch.setattr(launcher, "ensure_guard", lambda path: path.write_bytes(b"fixture guard"))

    with manager.win.handle(profile, access=0x80000000, share=0):
        with launcher.launch_inputs(base) as inputs:
            runtime, env, private_profile = inputs[6:9]
            assert Path(env["HOME"]) != home
            assert private_profile == Path(env["HOME"]) / ".gemini/antigravity-cli/settings.json"
            assert json.loads(private_profile.read_bytes()) == launcher.PRIVATE_SETTINGS
    assert profile.read_bytes() == original
    assert not runtime.exists()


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


@pytest.mark.parametrize("tools", ["Read,Glob,Grep", "Glob,Grep"])
def test_pr_diff_instructions_name_the_saved_review_diff_requirement(tmp_path, tools):
    chat = ChatSession(tmp_path, tools=tools, model="agy:gemini-example")
    try:
        instructions = chat._agy_instructions("wiki_reads_abc")
        if "Read" in tools.split(","):
            assert "mcp_wiki_reads_abc_pr_diff" in instructions
            assert "Use `pr_diff` only during a PR review round with a saved PR diff." in instructions
        else:
            assert "mcp_wiki_reads_abc_pr_diff" not in instructions
            assert "Use `pr_diff`" not in instructions
    finally:
        chat.close()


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
            # A cold command may occupy an entire server response window before it can be polled.
            command = (params or {}).get("name") in ("repo_command", "repo_command_poll")
            timeout = antigravity.antigravity_commands.MCP_SLICE_SECONDS + 5 if command else 4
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
    runtime = tmp_path / ("wiki-agy-session-" + "a" * 32)
    runtime.mkdir()
    old = tmp_path / ("wiki-agy-session-" + "b" * 32)
    with antigravity.Policy(tmp_path, "Read", False, None, runtime=runtime, allowed_runtimes=(old,)) as held:
        port = str(urlsplit(held.listen()["url"]).port)
        held.bind(worker.pid, int(worker._handle))
        allowed = {**event(runtime, "call_mcp_tool", {"ServerName": held.server, "ToolName": "repo_read"}),
                   "workspacePaths": [str(old)], "hookEventName": "PreToolUse"}
        denied = {**allowed, "toolCall": {"name": "write_file", "args": {}}}

        def invoke(value, *, bind=True):
            with subprocess.Popen([str(helper), port], stdin=subprocess.PIPE, stdout=subprocess.PIPE) as child:
                if bind:
                    held.bind_guard(child.pid, int(child._handle))
                stdout, _ = child.communicate(json.dumps(value).encode(), timeout=5)
                assert child.returncode == 0
                return json.loads(stdout)

        assert invoke(allowed) == {"decision": "allow"}
        assert invoke(denied) == {"decision": "deny", "reason": "native_tool_denied"}
        assert not held.wiring_fault
        assert invoke(allowed, bind=False) == {"decision": "deny"}
        assert invoke({**allowed, "hookEventName": "PostToolUse"}) == {"decision": "deny"}
        assert invoke({**allowed, "cwd": str(tmp_path.parent)}) == {"decision": "deny", "reason": "cwd_mismatch"}
        assert held.wiring_fault == "repo_read: cwd_mismatch"
        mixed = {**allowed, "workspacePaths": [str(old), str(tmp_path)]}
        assert invoke(mixed) == {"decision": "deny", "reason": "workspace_mismatch"}
        assert held.wiring_fault == "repo_read: workspace_mismatch"
        # `agy` embeds the entire user prompt as `lastUserInput`; events >100 KB must still be decided, >4 MB denied.
        large_input = "가" * 80_000
        assert invoke({**allowed, "lastUserInput": large_input}) == {"decision": "allow"}
        assert invoke({**denied, "lastUserInput": large_input}) == {"decision": "deny", "reason": "native_tool_denied"}
        assert invoke({**allowed, "lastUserInput": "x" * 4_000_001}) == {"decision": "deny"}
        decisions = list(map(json.loads, held.path.with_name("decisions.jsonl").read_bytes().splitlines()))
        assert [d["decision"] for d in decisions] == ["allow", "deny", "deny", "deny", "allow", "deny"]
        assert [d["reason_code"] for d in decisions][:4] == [
            "", "native_tool_denied", "cwd_mismatch", "workspace_mismatch"]
        assert all(d["worker_pid"] == worker.pid and d["guard_pid"] != worker.pid for d in decisions)
        held.retire()
        assert invoke(allowed, bind=False) == {"decision": "deny"}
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
        assert [ev.meta for ev in events] == [{"tool": name, "web_success": True} for name in ("WebSearch", "WebFetch")]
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
        assert [event.meta for event in events] == [{"tool": "WebSearch", "error": True, "web_success": False}]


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
        request = {"name": "repo_command", "arguments": {"command": cmd}}
        with ThreadPoolExecutor(max_workers=1) as client:
            denied = client.submit(ask, config, "tools/call", request)
            card = chat._events.get(timeout=5)["event"]
            assert card.kind == "approval" and card.meta["tool"] == "Bash" and card.meta["session"] is False
            with pytest.raises(ValueError, match="한 번만"):
                chat.answer(card.meta["id"], True, "session")
            assert chat.answer(card.meta["id"], False, "once") is True
            assert "error" in denied.result(timeout=10)["body"] and not marker.exists()

            # Approved once executes inside checkout. The HTTP client bounds each request.
            approved = client.submit(ask, config, "tools/call", request)
            card = chat._events.get(timeout=5)["event"]
            assert chat.answer(card.meta["id"], True, "once") is True
            reply = approved.result()
        if pending := reply["body"].get("result", {}).get("structuredContent"):
            assert reply["status"] == 200 and pending["status"] == "running"
            reply = ask(config, "tools/call", {"name": "repo_command_poll",
                                               "arguments": {"command_id": pending["command_id"]}})
        assert reply["status"] == 200 and not reply["body"]["result"]["isError"]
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


@pytest.mark.skipif(os.name != "nt", reason="Windows restricted build token")
def test_private_build_uses_installed_rust_and_linker_without_host_home(tmp_path):
    from agent import antigravity_commands as commands

    if not shutil.which("cargo") or not shutil.which("rustc"):
        pytest.skip("Rust toolchain not installed")
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "Cargo.toml").write_text('[package]\nname="probe"\nversion="0.1.0"\nedition="2021"\n', encoding="utf-8")
    (repo / "src/main.rs").write_text('fn main() { println!("rust-build-ok"); }', encoding="utf-8")
    env = {"WIKI_AGENT_ROLE": "build"}
    with antigravity.Policy(repo, "Bash", True, None, bypass=True, command_env=env) as policy:
        prepared = commands.prepare(policy.data, {"command": "cargo run --offline"})
        code, output = commands.run(policy.data, *prepared, extra_env=env, permit=lambda action=None: action and action())
        assert code == 0 and "rust-build-ok" in output, output
        assert (Path(policy.data["build_home"]) / "target/debug/probe.exe").is_file()
        assert not (repo / "target").exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows restricted build token")
def test_build_commands_have_a_private_home_and_sockets_but_cannot_write_outside(tmp_path):
    from agent import antigravity_commands as commands

    repo = tmp_path / "repo"
    repo.mkdir()
    control = tmp_path / "outside.txt"
    control.write_text("protected", encoding="utf-8")
    env = {"WIKI_AGENT_ROLE": "build"}
    for write, bypass, verification, inputs in (
            (True, False, None, env), (True, True, None, {}), (False, True, tmp_path, env)):
        with antigravity.Policy(repo, "Bash", write, verification, bypass=bypass, command_env=inputs) as policy:
            assert "build_sid" not in policy.data
            assert commands.prepare(policy.data, {"command": "echo ok"})[2] == commands.DEFAULT_TIMEOUT

    with antigravity.Policy(repo, "Bash", True, None, bypass=True, command_env=env) as policy:
        home = Path(policy.data["build_home"])
        command = """
import os, socket, sys
from pathlib import Path
home = Path.home()
assert str(home) in os.environ["JAVA_TOOL_OPTIONS"]
with socket.socket() as sock:
    sock.bind(("127.0.0.1", 0))
try:
    Path(sys.argv[1]).write_text("changed", encoding="utf-8")
except PermissionError:
    pass
else:
    raise AssertionError("external write succeeded")
(home / "cache").write_bytes(b"ok")
Path("result").write_bytes(b"built")
"""
        (repo / "probe.py").write_text(command, encoding="utf-8")
        prepared = commands.prepare(policy.data, {"command": f'python probe.py "{control}"'})
        assert prepared[2] == commands.MAX_TIMEOUT
        code, output = commands.run(policy.data, *prepared, extra_env=env, permit=lambda action=None: action and action())
        assert code == 0, output
        assert (home / "cache").read_bytes() == b"ok"
        assert (repo / "result").read_bytes() == b"built"
        assert control.read_text(encoding="utf-8") == "protected"
    assert not home.exists()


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
    # The deadline includes cold Windows sandbox setup on shared CI runners.
    code, output = commands.run({"write": True, "repo": str(repo)}, f'python rights.py "{control}"',
                                repo, 120, extra_env=None, permit=permit)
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
    pointer = git_view(linked, shadow, metadata, env, lambda: 30)
    assert pointer == b"gitdir: ../metadata\n" and (shadow / ".git").read_bytes() == pointer
    assert "GIT_DIR" not in env and "GIT_WORK_TREE" not in env and env.get("GIT_CONFIG_KEY_0") == "safe.directory"
    assert git("-C", shadow, "rev-parse", "HEAD", env=env) == git("-C", linked, "rev-parse", "HEAD")
    assert git("-C", shadow, "show", ":change.txt", env=env) == b"staged"
    (shadow / "sub").mkdir()
    assert git("-C", shadow / "sub", "status", "--porcelain", env=env) == b"AM change.txt"
    for i in range(2):
        if i:
            git("-C", linked, "-c", "user.name=Fixture", "-c", "user.email=test@localhost", "commit", "-qm", "next")
        (linked / "change.txt").write_bytes(f"stage {i}".encode())
        git("-C", linked, "add", "change.txt")
        other = tmp_path / f"copy{i}"
        other.mkdir()
        git_view(linked, other, tmp_path / f"git{i}", env, lambda: 30)
        assert git("-C", other, "rev-parse", "HEAD", env=env) == git("-C", linked, "rev-parse", "HEAD")
        assert git("-C", other, "show", ":change.txt", env=env) == f"stage {i}".encode()


@pytest.mark.parametrize(("flags", "pattern"), [
    (["-n", "-E"], "mark[[:digit:]]|last"),
    (["-i", "-w", "-I"], "mark"),
    (["-F"], "mark+"),
    (["-n", "-C", "1"], "mark"),
    (["-B", "1", "-A", "2"], "mark"),
    ([], r"mark\|last"),
    ([], "missing"),
])
def test_private_grep_matches_git_output_and_exit_status(tmp_path, flags, pattern):
    from agent import antigravity_grep

    (tmp_path / "a").write_bytes(b"one\nmark\nthree\nfour\nfive\nmark2\nlast")
    (tmp_path / "b").write_bytes(b"MARK\nmark+\n")
    (tmp_path / "c").write_bytes(b"mark\0\n")

    def run(*prefix):
        result = subprocess.run([*prefix, *flags, "-e", pattern], cwd=tmp_path, capture_output=True, timeout=10)
        assert not result.stderr
        return result.returncode, result.stdout

    expected = run("git", "grep", "--no-index", "--no-exclude-standard")
    assert run(sys.executable, "-I", "-S", "-X", "utf8", antigravity_grep.__file__) == expected


def test_grep_only_discards_the_private_interpreters_leading_stderr_warning():
    from agent import antigravity_commands as commands

    warning = b"Failed to find real location of temp/python.exe"
    errors = b"Failed to find real location of other/python.exe\nerror\n" + warning + b"\n"
    data = warning + b"\n" + warning + b"\r\n" + errors
    assert b"".join(commands._pipe_chunks(io.BytesIO(data), warning.decode())) == errors
    assert b"".join(commands._pipe_chunks(io.BytesIO(data), None)) == data


@pytest.mark.skipif(os.name != "nt", reason="Windows AppContainer")
@pytest.mark.parametrize("denied", [None, "/dev/null", "outside/target.txt"])
def test_coding_grep_only_searches_visible_tracked_working_files(tmp_path, monkeypatch, denied):
    from agent import antigravity_commands as commands, antigravity_coding as coding, antigravity_git

    for suffix in ("; git status", " | Out-File result", " HEAD", " ../other"):
        assert antigravity_git.worktree_grep('git grep -n "text"' + suffix) is None
    assert antigravity_git.worktree_grep('git grep "$env:PATH"') is None
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "src").mkdir()
    for name in ("src/a.py", "src/.env", "elsewhere"):
        (tmp_path / name).write_bytes(b"text\n")
    subprocess.run(["git", "-C", str(tmp_path), "add", "-f", "."], check=True)
    (tmp_path / "src/a.py").write_bytes(b"changed\n")
    (tmp_path / "src/untracked").write_bytes(b"text\n")
    monkeypatch.setattr(coding, "git_view", lambda *args: pytest.fail("unexpected full clone"))
    spawn = commands._spawn_confined
    launches, output = [], []
    error = f"fatal: could not open '{denied}' for reading and writing: Permission denied\n"

    def confined(win, sid, argv, cwd, env, **kwargs):
        assert not kwargs["low_token"] and kwargs["capabilities"] is not None
        launches.append((sid, cwd))
        if len(launches) == 1 and denied:
            assert argv[1] == "grep"
            kwargs["on_output"](error[:10])
            kwargs["on_output"](error[10:])
            return 128, error
        if denied == "/dev/null":
            # Reproduce the hosted Windows interpreter's startup diagnostic in the private helper.
            script = Path(env["TEMP"]) / "grep.py"
            warning = f"Failed to find real location of {argv[0]}\n"
            script.write_bytes(f"import sys\nsys.stderr.write({warning!r})\n".encode() + script.read_bytes())
        # Neither inaccessible ancestors nor a locked default Git config may affect the private search.
        env.pop("GIT_CEILING_DIRECTORIES", None)
        config = Path(env["HOME"]) / ".gitconfig"
        config.touch()
        with win.handle(config, access=0x80000000, share=0):
            return spawn(win, sid, argv, cwd, env, **kwargs)

    monkeypatch.setattr(commands, "_spawn_confined", confined)
    result = commands.run({"write": True, "repo": str(tmp_path)}, 'git grep -n -E "changed|text" src/',
                          tmp_path, 30, extra_env=None, permit=lambda: None, on_output=output.append)
    assert "".join(output) == result[1]
    assert len(set(launches)) == 1
    if denied == "outside/target.txt":
        assert result == (128, error) and len(launches) == 1
    else:
        assert result == (0, "src/a.py:1:changed\n"), result[1]
        if denied:
            assert len(launches) == 2


@pytest.mark.skipif(os.name != "nt", reason="Windows AppContainer and Git")
def test_coding_tools_and_commit_on_assigned_branch(tmp_path, monkeypatch):
    from agent import antigravity_commands as commands

    def git(*args):
        return subprocess.run(["git", "-C", str(tmp_path), *args], check=True, capture_output=True).stdout.strip()

    def permit(action=None):
        if action:
            action()

    def run(command):
        code, output = commands.run({"write": True, "repo": str(tmp_path)}, command, tmp_path, commands.DEFAULT_TIMEOUT,
                                    extra_env={"WIKI_AGENT_ROLE": "build", "pytest_addopts": "--strict-markers"}, permit=permit)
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
        "import logging, os\nfrom pathlib import Path\nimport example_fixture\ndef test_role(tmp_path, request, caplog):\n"
        "    logging.warning('role log fixture')\n    assert 'role log fixture' in caplog.text\n"
        "    if not request.config.getini('log_file'):\n"
        "        assert Path(request.config.getoption('log_file')).parent == Path(os.environ['TEMP'])\n"
        "    assert example_fixture.installed and Path('empty/nested').is_dir()\n"
        "    assert os.environ['WIKI_AGENT_ROLE'] == 'build'\n"
        "    assert '--strict-markers' in os.environ['PYTEST_ADDOPTS'].split()\n"
        "    assert 'WIKI_FIXTURE_AMBIENT' not in os.environ\n"
        "    assert not Path('ignored').exists()\n"
        "    (tmp_path / 'test').write_bytes(b'ok')\n", encoding="utf-8")
    monkeypatch.setenv("WIKI_FIXTURE_AMBIENT", "fixture")
    with (tmp_path / "note.txt").open("r+b"), (tmp_path / "ignored/active.log").open("r+b"):
        output = run("python -m pytest -q; if ($LASTEXITCODE) { exit $LASTEXITCODE }; python -m ruff --version")
    assert "1 passed" in output and "ruff " in output
    (tmp_path / "pytest.ini").write_text("[pytest]\nlog_file = selected.log\n", encoding="utf-8")
    assert "1 passed" in run("Set-Content empty/nested/source.py 'x = 1'; python -m pytest -q; "
                             "if ($LASTEXITCODE) { exit $LASTEXITCODE }; python -m ruff check empty")
    assert (tmp_path / "empty/nested/source.py").read_text(encoding="utf-8").strip() == "x = 1"
    assert "role log fixture" in (tmp_path / "selected.log").read_text(encoding="utf-8")
    assert not (tmp_path / ".pytest_cache").exists()
    assert [p.name for p in (tmp_path / ".ruff_cache").iterdir()] == ["owner"]
    run("git add -- note.txt")
    run('git commit -m "Update note"')
    assert git("branch", "--show-current") == b"assigned"
    assert git("log", "-1", "--format=%s") == b"Update note"
    assert git("show", "HEAD:note.txt") == b"version two"
    assert git("ls-files", "test_example.py") == b""


@pytest.mark.skipif(os.name != "nt", reason="Windows AppContainer and Git broker")
def test_coding_container_preserves_repo_name_mocks_shell_git_isolation_and_chained_commits(tmp_path):
    from agent import antigravity_commands as commands

    repo = tmp_path / "named-project"
    shutil.copytree(Path(__file__).resolve().parent / "common", repo / "common")
    def git(*args):
        return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True).stdout.strip()
    def run(command):
        return commands.run({"write": True, "repo": str(repo)}, command, repo, commands.DEFAULT_TIMEOUT,
                            extra_env=None, permit=lambda a=None: a() if a else None)

    git("init", "-q", "-b", "assigned")
    git("config", "user.name", "Fixture")
    git("config", "user.email", "fixture@localhost")
    (repo / "a.txt").write_text("one\n", encoding="utf-8")
    git("add", "a.txt")
    git("commit", "-qm", "init")
    (repo / "probe.py").write_text(
        "import asyncio, os, socket, subprocess, tempfile, time\n"
        "from pathlib import Path\n"
        "from unittest.mock import patch\n"
        "import common.shell as shell\n"
        "assert Path.cwd().name == 'named-project'\n"
        "with patch.object(Path, 'cwd', return_value=Path('patched')):\n"
        "    assert Path.cwd().name == 'patched'\n"
        "assert asyncio.run(asyncio.to_thread(lambda: 42)) == 42\n"
        "try:\n"
        "    socket.socket()\n"
        "    raise AssertionError('socket must remain blocked in LPAC')\n"
        "except OSError as exc:\n"
        "    assert getattr(exc, 'winerror', None) == 10013\n"
        "t0 = time.monotonic(); detected = shell.detect()\n"
        "assert time.monotonic() - t0 < 5 and shell._detected is not None and shell.chosen().major >= 7 and detected == shell.detect()\n"
        "assert 'GIT_DIR' not in os.environ and 'GIT_WORK_TREE' not in os.environ\n"
        "assert Path('.git').read_bytes() == b'gitdir: ../../git\\n'\n"
        "try:\n"
        "    with open(os.devnull, 'r+b'): nul_ok = True\n"
        "except PermissionError:\n"
        "    nul_ok = False\n"
        "if nul_ok:\n"
        "    st = subprocess.run(['git', 'status', '--porcelain'], capture_output=True, text=True)\n"
        "    assert st.returncode == 0, st.stderr or st.stdout\n"
        "    with tempfile.TemporaryDirectory() as td:\n"
        "        sub, plain = Path(td) / 'sub', Path(td) / 'plain'; sub.mkdir(); plain.mkdir()\n"
        "        gi = subprocess.run(['git', 'init', '-q', str(sub)], capture_output=True, text=True)\n"
        "        assert gi.returncode == 0, gi.stderr or gi.stdout\n"
        "        assert subprocess.run(['git', '-C', str(plain), 'ls-files'], capture_output=True).returncode != 0\n"
        "print('NUL_OK=' + str(nul_ok))\n",
        encoding="utf-8",
    )
    code, probe_out = run("python probe.py")
    assert code == 0, probe_out
    for name, text, sep, msg in (("a.txt", "two\n", "&&", "Commit A"), ("b.txt", "three\n", ";", "Commit B")):
        (repo / name).write_text(text, encoding="utf-8")
        code, out = run(f'git add {name} {sep} git commit -m "{msg}"')
        assert code == 0 and msg in out, out
    assert git("log", "-2", "--format=%s").splitlines() == [b"Commit B", b"Commit A"]
    with pytest.raises(ValueError, match="protected|보호"):
        run("Set-Content .git 'tampered'")
    if "NUL_OK=False" in probe_out:   # Windows Server 2025's LPAC denies the null device: git cannot run in the container
        pytest.skip("the container cannot open the null device here: git runs only through the broker")
    (repo / "a.txt").write_text("two-staged\n", encoding="utf-8")
    code, out = run("git add a.txt; git status --short")
    assert code == 0 and "M  a.txt" in out, out
    assert git("diff", "--cached", "--name-only") == b"a.txt"


@pytest.mark.skipif(os.name != "nt", reason="Windows Git broker")
def test_coding_git_broker_parses_newlines_quotes_and_blocks_toctou_or_partial_chains(tmp_path, monkeypatch):
    from agent import antigravity_coding as coding, antigravity_commands as commands, antigravity_git

    assert antigravity_git.operation('git add a.txt\ngit commit -m "multiline"') == [["add", "a.txt"], ["commit", "-m", "multiline"]]
    assert antigravity_git.operation('git commit -m ";"') == [["commit", "-m", ";"]]
    assert antigravity_git.operation('git commit -m "a && b"') == [["commit", "-m", "a && b"]]
    assert antigravity_git.operation('git -c core.autocrlf=true add a.txt && git commit -m "crlf"') == [
        ["-c", "core.autocrlf=true", "add", "a.txt"], ["commit", "-m", "crlf"]]
    # Mixed shell commands and rich git flags bypass the fast broker and run against writable box/git instead.
    assert antigravity_git.operation('git add a.txt\npython -c "print(1)"') is None
    assert antigravity_git.operation("git add a.txt > out.txt") is None
    assert antigravity_git.operation('git commit -am "quick"') is None
    for bad in ("git -c core.hooksPath=evil add a.txt", "git --git-dir=.git add a.txt",
                "git -c core.hooksPath=evil add a.txt && git status"):
        with pytest.raises(ValueError, match="git add / git commit"):
            antigravity_git.operation(bad)
    def git(*a):
        return subprocess.run(["git", "-C", str(tmp_path), *a], check=True, capture_output=True).stdout.strip()
    git("init", "-q", "-b", "task-a")
    git("config", "user.name", "Fixture")
    git("config", "user.email", "fixture@localhost")
    (tmp_path / "a.txt").write_text("1\n", encoding="utf-8")
    git("add", "a.txt")
    git("commit", "-qm", "init")
    git("branch", "other")
    for name, body in (("a.txt", "2\n"), ("b.txt", "3\n")):
        (tmp_path / name).write_text(body, encoding="utf-8")
    def run(cmd, permit=lambda a=None: a() if a else None):
        return commands.run({"write": True, "repo": str(tmp_path)}, cmd, tmp_path, 30, extra_env=None, permit=permit)
    with pytest.raises(ValueError, match="덮어쓰|amend|이력"):
        run("git add b.txt && git commit --amend --no-edit")
    assert git("diff", "--cached", "--name-only") == b""
    assert run('git add a.txt\ngit commit -m "multiline"')[0] == 0
    assert git("log", "-1", "--format=%s") == b"multiline"
    (tmp_path / "a.txt").write_text("2b\r\n", encoding="utf-8")
    assert run('git -c core.autocrlf=true add a.txt && git commit -m "with autocrlf"')[0] == 0
    assert git("log", "-1", "--format=%s") == b"with autocrlf"
    with pytest.raises(ValueError, match="작업 체크아웃"):
        run("git -C .. add a.txt")
    real_view = coding.git_view
    monkeypatch.setattr(coding, "git_view", lambda *a: (real_view(*a), git("switch", "-q", "other"))[0])
    (tmp_path / "b.txt").write_text("4\n", encoding="utf-8")
    with pytest.raises(ValueError, match="브랜치"):
        run('git add b.txt && git commit -m "wrong"')
    assert git("log", "-1", "--format=%s") == b"init"
    monkeypatch.undo()
    git("switch", "-q", "task-a")
    def switch_mid_chain(action=None):
        if action:
            action()
            if git("diff", "--cached", "--name-only") == b"b.txt":
                git("switch", "-q", "other")
    with pytest.raises(ValueError, match="브랜치"):
        run('git add b.txt && git commit -m "wrong"', permit=switch_mid_chain)
    assert git("log", "-1", "--format=%s") == b"init"


@pytest.mark.skipif(os.name != "nt", reason="Windows writable sandbox box/git")
def test_build_role_writable_box_git_publishes_mixed_commits_and_rejects_unsafe_git_mutations(tmp_path):
    from agent import antigravity_commands as commands

    main_repo = tmp_path / "main-repo"
    main_repo.mkdir()
    def git(where, *args):
        return subprocess.run(["git", "-C", str(where), *args], check=True, capture_output=True).stdout.strip()

    git(main_repo, "init", "-q", "-b", "main")
    git(main_repo, "config", "user.name", "Fixture")
    git(main_repo, "config", "user.email", "fixture@localhost")
    (main_repo / "a.txt").write_text("one\n", encoding="utf-8")
    (main_repo / "old.txt").write_text("remove me\n", encoding="utf-8")
    git(main_repo, "add", "-A")
    git(main_repo, "commit", "-qm", "init")
    linked = tmp_path / "linked-s3"
    git(main_repo, "worktree", "add", "-q", "-b", "oneshot-initial-s3", str(linked))
    git(linked, "branch", "other")

    env = {"WIKI_AGENT_ROLE": "build"}
    with antigravity.Policy(linked, "Bash", True, None, bypass=True, command_env=env) as policy:
        def run(cmd):
            prepared = commands.prepare(policy.data, {"command": cmd})
            return commands.run(policy.data, *prepared, extra_env=env,
                                permit=lambda action=None: action() if action else None)

        # Mixed shell + git add + git commit + git status works in a linked worktree under Low-integrity build_sid.
        (linked / "a.txt").write_text("two\n", encoding="utf-8")
        (linked / "new.txt").write_text("fresh\n", encoding="utf-8")
        code, out = run('git -c core.autocrlf=true add a.txt new.txt && git commit -m "S3 build" && git status --short')
        if code and "could not open '/dev/null' for reading and writing: Permission denied" in out:
            pytest.skip("the container cannot open the null device here: git runs only through the broker")
        assert code == 0 and "S3 build" in out, out
        assert git(linked, "log", "-1", "--format=%s") == b"S3 build"
        assert git(linked, "status", "--porcelain") == b""

        # Rich git commands: commit -am, git mv, git rm, git reset HEAD all publish cleanly.
        (linked / "a.txt").write_text("three\n", encoding="utf-8")
        code, out = run('git commit -am "Commit am" && git rev-parse HEAD')
        assert code == 0, out
        assert git(linked, "log", "-1", "--format=%s") == b"Commit am"
        assert git(linked, "rev-parse", "HEAD").decode() in out

        code, out = run('git mv new.txt moved.txt && git rm old.txt && git commit -m "Move and remove"')
        assert code == 0, out
        assert (linked / "moved.txt").is_file() and not (linked / "new.txt").exists() and not (linked / "old.txt").exists()
        assert git(linked, "log", "-1", "--format=%s") == b"Move and remove"
        assert git(linked, "status", "--porcelain") == b""

        (linked / "a.txt").write_text("four\n", encoding="utf-8")
        code, out = run("git add a.txt && git reset HEAD a.txt")
        assert code == 0, out
        assert git(linked, "diff", "--cached", "--name-only") == b""
        code, out = run("git checkout -- a.txt")
        assert code == 0 and (linked / "a.txt").read_text(encoding="utf-8") == "three\n", out

        # Security invariants: branch switch, history rewrite, and private file staging are rejected before mutating host.
        head_before = git(linked, "rev-parse", "HEAD")
        with pytest.raises(ValueError, match="브랜치"):
            run("git switch other")
        assert git(linked, "branch", "--show-current") == b"oneshot-initial-s3"
        assert git(linked, "rev-parse", "HEAD") == head_before

        with pytest.raises(ValueError, match="덮어쓰|이력"):
            run("git reset --hard HEAD~1")
        assert git(linked, "rev-parse", "HEAD") == head_before

        with pytest.raises(ValueError, match="덮어쓰|이력"):
            run("$flag = '--amend'; git commit $flag --no-edit")
        assert git(linked, "rev-parse", "HEAD") == head_before

        (linked / ".env").write_text("SECRET=1\n", encoding="utf-8")
        with pytest.raises(ValueError, match="보호된 경로"):
            run("Set-Content .env 'SECRET=2'; git add -f .env")
        assert git(linked, "ls-files", ".env") == b""


def test_coding_accepts_embedded_python(tmp_path, monkeypatch):
    from agent import antigravity_coding as coding
    (tmp_path / "python.exe").touch()
    (tmp_path / "python314.zip").touch()
    monkeypatch.setattr(sys, "base_prefix", str(tmp_path))
    assert coding.python_source() == tmp_path


@pytest.mark.parametrize("failure", [OSError, RuntimeError])
def test_command_errors_hide_host_details(tmp_path, monkeypatch, failure):
    with antigravity.Policy(tmp_path, "Bash", False, None) as policy:
        def fail(*args):
            raise failure(str(tmp_path))
        monkeypatch.setattr(policy, "_grant", fail)
        response = policy._command_response(1, policy.data, {}, None, None, "repo_command")
        assert response["error"]["message"] == "명령 실행 또는 권한 검증에 실패했습니다"


def test_questions_end_the_turn_and_commands_can_be_polled(tmp_path, http_client, monkeypatch):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    wired(tmp_path)
    proc, ask = http_client()
    chat = ChatSession(tmp_path, write=True, bypass=True, model="agy:gemini-4-neon-xhigh")
    try:
        policy = chat._bind_antigravity()
        config = policy.listen()
        policy.bind(proc.pid, int(proc._handle))
        tools = {t["name"] for t in ask(config)["body"]["result"]["tools"]}
        assert "ask_user" not in tools and "repo_command_poll" in tools
        assert "```choices" in chat.asking
        finish = threading.Event()

        def run(data, command, cwd, timeout, *, permit, on_output, **kwargs):
            on_output("partial")
            if command == "hold":
                finish.wait(5)
                permit()
            while not finish.wait(0.01):
                permit()
            return 0, "partial done"

        def call(name, **args):
            return ask(config, "tools/call", {"name": name, "arguments": args})["body"]

        monkeypatch.setattr(antigravity.antigravity_commands, "MCP_SLICE_SECONDS", 0.2)
        monkeypatch.setattr(antigravity.antigravity_commands, "run", run)
        pending = call("repo_command", command="test", timeout=300)["result"]["structuredContent"]
        assert pending["status"] == "running" and pending["output"] == "partial"
        assert "error" in call("repo_command_poll", command_id="wrong")
        finish.set()
        result = call("repo_command_poll", command_id=pending["command_id"])
        assert result["result"]["content"][0]["text"] == "exit_code: 0\n done"
        assert "structuredContent" not in call("repo_command", command="test")["result"]
        finish.clear()
        pending = call("repo_command", command="test")["result"]["structuredContent"]
        assert "error" in call("repo_command_poll", command_id=pending["command_id"], cancel=True)
        call("repo_command", command="hold")
        job = policy._command
        policy.retire()
        assert job.cancel.is_set() and job.thread.is_alive()
        finish.set()
        policy.close()
        assert not job.thread.is_alive() and not Path(policy.folder.name).exists()
    finally:
        chat.close()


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


def test_guard_allows_granted_command_and_poll_but_denies_native_tools(tmp_path):
    data = {"repo": str(tmp_path), "server": "wiki_reads_abc", "write": True, "bypass": True,
            "verification": None, "tools": ["Bash", "Read", "Edit", "Write", "AskUserQuestion"]}
    def check(tool_name, args=None):
        return antigravity.decision({"cwd": str(tmp_path), "workspacePaths": [str(tmp_path)],
                                     "toolCall": {"name": tool_name, "args": args or {}}}, data)["decision"]

    assert check("mcp_wiki_reads_abc_repo_command") == "allow"
    assert check("mcp_wiki_reads_abc_repo_command_poll") == "allow"
    assert check("mcp_wiki_reads_abc_ask_user") == "deny"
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

    img, clip = tmp_path / "shot.png", tmp_path / "clip.wav"
    img.write_bytes(b"\x89PNG\r\n\x1a\nfixture")
    clip.write_bytes(b"RIFF0000WAVE")
    records = [
        {"jsonrpc": "2.0", "id": 1, "result": {"protocolVersion": 1, "agentCapabilities": {"promptCapabilities": {"image": True, "audio": True}}}},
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
    result = session.prompt("describe shot", images=(img,), audio=(clip,), on_update=updates.append)
    assert result["stopReason"] == "end_turn" and result["usage"]["outputTokens"] == 5
    assert [u["content"]["text"] for u in updates] == ["Hello ", "world!"]
    sent = [json.loads(line) for line in writer.getvalue().splitlines()]
    audio, image, text = next(m for m in sent if m.get("method") == "session/prompt")["params"]["prompt"]
    assert audio == {"type": "audio", "mimeType": "audio/wav", "data": "UklGRjAwMDBXQVZF"}
    assert image["type"] == "image" and image["mimeType"] == "image/png"
    assert text == {"type": "text", "text": "describe shot"}
    perm_reply = next(m for m in sent if m.get("id") == 99)
    assert perm_reply["result"] == {"outcome": {"outcome": "cancelled"}}
    session.images = False
    with pytest.raises(ValueError, match="이미지"):
        session.prompt("nope", images=(img,))


def test_acp_direct_bypass_approves_permissions_and_skips_sandbox(tmp_path, monkeypatch):
    from agent.antigravity_acp import Session
    from agent import antigravity_cli

    records = [
        {"jsonrpc": "2.0", "id": 1, "result": {"protocolVersion": 1, "agentCapabilities": {
            "promptCapabilities": {"image": True, "audio": False},
            "_meta": {"antigravity": {"systemPrompt": {"append": True}}}}}},
        {"jsonrpc": "2.0", "id": 2, "result": {"sessionId": "direct-1", "models": {
            "currentModelId": "gemini-4-neon-high", "availableModels": [{"modelId": "gemini-4-neon-high"}]}}},
        {"jsonrpc": "2.0", "id": 77, "method": "session/request_permission", "params": {
            "options": [{"optionId": "deny", "kind": "reject_once"}, {"optionId": "ok", "kind": "allow_always"}]}},
        {"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": "direct-1", "update": {
            "sessionUpdate": "tool_call_update", "status": "completed",
            "content": [{"type": "content", "content": {"type": "text", "text": "TOOL_OUT"}}]}}},
        {"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": "direct-1", "update": {
            "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Direct bypass ok"}}}},
        {"jsonrpc": "2.0", "id": 3, "result": {"stopReason": "end_turn", "usage": {"inputTokens": 10, "outputTokens": 4}}},
    ]
    writer = io.BytesIO()
    session = Session([writer, io.BytesIO(b"".join(json.dumps(r).encode() + b"\n" for r in records)), io.BytesIO()],
                      allow_permissions=True)
    session.open(tmp_path, None, "gemini-4-neon-high", instructions="Host instructions")
    result = session.prompt("run tests")
    assert result["stopReason"] == "end_turn"
    sent = [json.loads(line) for line in writer.getvalue().splitlines()]
    opened = next(m for m in sent if m.get("method") == "session/new")["params"]
    assert opened["cwd"] == str(tmp_path) and opened["mcpServers"] == []
    assert opened["_meta"]["antigravity"]["systemPrompt"]["append"] == "Host instructions"
    perm_reply = next(m for m in sent if m.get("id") == 77)
    assert perm_reply["result"] == {"outcome": {"outcome": "selected", "optionId": "ok"}}

    # Verify ChatSession routes write+bypass+no-verification directly on host without ACL leases,
    # while read-only, verification, and non-bypass sessions stay confined.
    repo = tmp_path / "repo-worktrees" / "task-1"
    repo.mkdir(parents=True)
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    verify_dir = tmp_path / "verify"
    verify_dir.mkdir()
    monkeypatch.setattr("agent.chat_session.our_worktree", lambda _p: True)
    for write, bypass, verification, expected in (
        (True, True, None, True),
        (True, False, None, False),
        (False, True, None, False),
        (False, True, verify_dir, False),
    ):
        c = ChatSession(repo, write=write, bypass=bypass, verification=verification, model="agy:gemini-4-neon-high")
        try:
            assert c._agy_direct_bypass() is expected
        finally:
            c.close()

    # Verify _antigravity_bypass_worker preserves host tool env (JAVA_HOME/ANDROID_HOME) while stripping gate-only secrets.
    captured = {}

    class FakeProc:
        def __init__(self, argv, **kw):
            captured["argv"] = argv
            captured["cwd"] = kw["cwd"]
            captured["env"] = kw["env"]
            self.stdin = io.BytesIO()
            self.stdout = io.BytesIO(b"".join(json.dumps(r).encode() + b"\n" for r in records))
            self.stderr = io.BytesIO()
            self._code = None

        def poll(self):
            return self._code

        def kill(self):
            self._code = -9

        def wait(self, timeout=None):
            self._code = 0
            return 0

    results = []
    chat = ChatSession(repo, write=True, bypass=True, model="agy:gemini-4-neon-high",
                       env={"ONESHOT_RUNTIME_TOOLS": '{"N3":[]}'}, results=results)
    real_popen = subprocess.Popen

    def dispatch_popen(argv, *args, **kw):
        if argv and str(argv[0]).endswith("agy.exe"):
            return FakeProc(argv, **kw)
        return real_popen(argv, *args, **kw)

    monkeypatch.setenv("JAVA_HOME", r"C:\jdk-21")
    monkeypatch.setenv("ANDROID_HOME", r"C:\android-sdk")
    monkeypatch.setenv("GEMINI_API_KEY", "gate-secret-must-not-leak")
    monkeypatch.setenv("WIKI_AGENT_MANAGED", "1")
    monkeypatch.setattr(antigravity_cli, "executable", lambda _p: tmp_path / "agy.exe")
    monkeypatch.setattr("agent.chat_antigravity.subprocess.Popen", dispatch_popen)
    monkeypatch.setattr("agent.chat_antigravity.contained", lambda _p, _n=None: "fake-job")
    monkeypatch.setattr("agent.chat_antigravity.resumed", lambda _p: None)
    monkeypatch.setattr("agent.chat_antigravity.killed", lambda _j: None)
    monkeypatch.setattr("agent.chat_antigravity.terminated", lambda _j: None)
    monkeypatch.setattr("agent.antigravity_windows.require_recovered", lambda: pytest.fail("direct bypass must not touch ACL recovery"))
    try:
        events = list(chat.say("run host build"))
        done = next(e for e in events if e.kind == "done")
        assert done.text == "Direct bypass ok" and not done.meta["error"]
        assert results == ["TOOL_OUT"]
        assert chat._agy_policy is None and chat._agy_direct and chat.alive
        assert captured["cwd"] == str(repo)
        assert captured["env"]["JAVA_HOME"] == r"C:\jdk-21"
        assert captured["env"]["ANDROID_HOME"] == r"C:\android-sdk"
        assert captured["env"]["ONESHOT_RUNTIME_TOOLS"] == '{"N3":[]}'
        assert "GEMINI_API_KEY" not in captured["env"]
        assert "WIKI_AGENT_MANAGED" not in captured["env"]
        assert captured["env"]["WIKI_AGENT_MODEL"] == chat.model
        sent = [json.loads(line) for line in chat._proc.stdin.getvalue().splitlines()]
        opened = next(m for m in sent if m.get("method") == "session/new")["params"]
        instructions = opened["_meta"]["antigravity"]["systemPrompt"]["append"]
        assert instructions.count("<!-- wiki:model-profile:gemini4-deep -->") == 1
        assert chat.asking in instructions and "wiki:model-profile" not in chat.system
        assert all("wiki:model-profile" not in str(m) for m in sent if m.get("method") == "session/prompt")
    finally:
        chat.close()
    assert not chat._agy_direct and not chat.alive


@pytest.fixture
def acp_clock(monkeypatch):
    from agent import antigravity_acp

    clock = SimpleNamespace(now=0.0, records=[])
    monkeypatch.setattr(antigravity_acp, "time", SimpleNamespace(monotonic=lambda: clock.now))

    class Messages:
        def get(self, timeout):
            if clock.records and clock.records[0][0] <= clock.now + timeout:
                at, message = clock.records.pop(0)
                clock.now = max(clock.now, at)
                return message
            clock.now += timeout
            raise queue.Empty

    session = antigravity_acp.Session([io.BytesIO(), io.BytesIO(), io.BytesIO()])
    for reader in session.readers:
        reader.join()
    session.messages = Messages()
    session.id = "sess-1"
    clock.session = session
    return clock


@pytest.mark.parametrize("owner", ["sess-1", None])
@pytest.mark.parametrize("callback", [False, True])
def test_acp_turn_timeout_resets_on_session_activity(acp_clock, owner, callback):
    updates = []
    kinds = ["agent_message_chunk", "tool_call", "tool_call_update", "usage_update"]
    acp_clock.records = [(80 * i, {"method": "session/update", "params": {
        "sessionId": owner, "update": {"sessionUpdate": kind}}}) for i, kind in enumerate(kinds, 1)]
    acp_clock.records.append((400, {"id": 1, "result": {"stopReason": "end_turn"}}))
    result = acp_clock.session.prompt("work", timeout=100, on_update=updates.append if callback else None)
    assert result == {"stopReason": "end_turn"}
    assert acp_clock.now == 400
    assert [u["sessionUpdate"] for u in updates] == (kinds if callback else [])


@pytest.mark.parametrize("foreign_update", [False, True])
def test_acp_turn_still_times_out_without_its_own_activity(acp_clock, foreign_update):
    if foreign_update:
        acp_clock.records = [(80, {"method": "session/update", "params": {"sessionId": "other"}})]
    acp_clock.records.append((160, {"id": 1, "result": {"stopReason": "end_turn"}}))
    with pytest.raises(TimeoutError):
        acp_clock.session.prompt("work", timeout=100)
    assert acp_clock.now == pytest.approx(100)


def test_acp_person_wait_leaves_a_full_idle_timeout(acp_clock):
    acp_clock.records = [(340, {"id": 1, "result": {"stopReason": "end_turn"}})]
    result = acp_clock.session.prompt("work", timeout=100, is_waiting=lambda: acp_clock.now < 250)
    assert result == {"stopReason": "end_turn"} and acp_clock.now == 340


@pytest.mark.parametrize("finish", [330, 400])
def test_acp_mcp_output_resets_the_idle_timeout(acp_clock, finish):
    acp_clock.records = [(finish, {"id": 1, "result": {"stopReason": "end_turn"}})]
    def prompt():
        return acp_clock.session.prompt("work", timeout=100,
                                        last_activity=lambda: min(240, acp_clock.now // 80 * 80))
    if finish == 330:
        assert prompt() == {"stopReason": "end_turn"} and acp_clock.now == 330
    else:
        with pytest.raises(TimeoutError):
            prompt()
        assert acp_clock.now == pytest.approx(340)


def test_acp_cancellation_stays_bounded_despite_activity(acp_clock):
    cancelled = threading.Event()
    cancelled.set()
    acp_clock.records = [(i / 2, {"method": "session/update", "params": {"sessionId": "sess-1"}})
                         for i in range(1, 20)]
    with pytest.raises(TimeoutError):
        acp_clock.session.prompt("work", timeout=100, cancel_event=cancelled,
                                 is_waiting=lambda: True, last_activity=lambda: acp_clock.now)
    assert acp_clock.now == pytest.approx(3)
    sent = [json.loads(line) for line in acp_clock.session.writer.getvalue().splitlines()]
    assert [m["method"] for m in sent] == ["session/prompt", "session/cancel"]


def test_acp_checks_mcp_activity_arriving_during_the_last_poll(acp_clock):
    acp_clock.records = [(150, {"id": 1, "result": {"stopReason": "end_turn"}})]
    result = acp_clock.session.prompt("work", timeout=100,
                                      last_activity=lambda: 99.9 if acp_clock.now >= 99.9 else 0)
    assert result == {"stopReason": "end_turn"} and acp_clock.now == 150


@pytest.mark.parametrize("reporting", [False, True])
def test_mcp_command_activity_tracks_start_output_and_completion(tmp_path, monkeypatch, reporting):
    clock = SimpleNamespace(now=0.0)
    events = []
    monkeypatch.setattr(antigravity, "time", SimpleNamespace(monotonic=lambda: clock.now))
    monkeypatch.setattr(antigravity.antigravity_commands, "prepare", lambda data, args: ("pytest", tmp_path, 60))
    with antigravity.Policy(tmp_path, "Bash", False, None, report=events.append if reporting else None) as policy:
        policy.completion_check = model_profiles.GeminiCheck(tmp_path, "Files in scope: a.py")
        (tmp_path / "a.py").touch()
        monkeypatch.setattr(policy, "_grant", lambda peer, port: policy.data)
        policy._process = SimpleNamespace(alive=lambda: True, close=lambda: None)

        def run(*args, on_output, **kwargs):
            assert policy.last_activity == 10
            clock.now = 20
            on_output("hi")
            assert policy.last_activity == 20
            clock.now = 30
            return 0, "hi"

        monkeypatch.setattr(antigravity.antigravity_commands, "run", run)
        clock.now = 10
        response = policy.execute({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
            "name": "repo_command", "arguments": {"command": "pytest"}}}, ("127.0.0.1", 1), 2)
        assert not response["result"]["isError"] and policy.last_activity == 30
        assert any(e.meta.get("tool") == "commandExecution" for e in events) == reporting
        policy.completion_check.text = "Updated a.py and tests passed.\nDONE"
        assert not policy.completion_check.missing()
        assert not any("check" in e.meta for e in events)


@pytest.mark.parametrize("isolated", [False, True])
@pytest.mark.parametrize("streamed,update,followup,expected", [
    (True, {}, {"inputTokens": 4, "outputTokens": 3}, {"in": 14, "out": 5}),
    (True, {}, {}, {}),
    (False, {}, {}, {}),
    (False, {}, {"inputTokens": 4}, {"in": 14}),
    (True, {}, {"inputTokens": 0, "cachedReadTokens": 0}, {"in": 10, "cache_read": 6}),
    (True, {"inputTokens": 4, "outputTokens": 1}, {"outputTokens": 3}, {"in": 14, "out": 5}),
    (True, {}, None, {}),
])
def test_image_followup_counts_only_fields_reported_in_every_prompt(tmp_path, isolated, streamed, update, followup, expected):
    model = "gemini-4-neon-medium"
    chat = ChatSession(tmp_path, model="agy:" + model, tools="Read", local_reads=True, isolated=isolated)
    chat.usage = {"input_tokens": 99, "output_tokens": 88, "scope": "turn"}
    policy = chat._agy_policy = SimpleNamespace(bound=True, wiring_fault="", retire=lambda: None, close=lambda: None)
    first = {"inputTokens": 10, "outputTokens": 2, "cachedReadTokens": 6}
    rounds = []

    def prompt(text, on_update, image_blocks=(), **kwargs):
        rounds.append(bool(image_blocks))
        if not image_blocks:
            policy.pending_images.append(("sample.png", {"type": "image", "data": "YWJj", "mimeType": "image/png"}))
            if streamed:
                on_update(dict(sessionUpdate="usage_update", usage=first))
            return {"usage": {} if streamed else first}
        if followup is None:
            raise RuntimeError("Image unavailable")
        if update:
            on_update(dict(sessionUpdate="usage_update", usage=update))
        on_update(dict(sessionUpdate="agent_message_chunk", content=dict(type="text", text="Ready")))
        return {"usage": followup}

    chat._agy_session = SimpleNamespace(model=model, images=True, select=lambda _: None, prompt=prompt, cancel=lambda: None)
    try:
        events = list(chat._say_agy("Read the sample", timeout=5))
        assert rounds == [False, True]
        assert events[-1].kind == ("error" if followup is None else "done")
        assert events[-1].meta.get("tokens", {}) == expected
        assert ("tokens" in events[-1].meta) == bool(expected)
        assert chat.usage.get("input_tokens") == expected.get("in")
        assert chat.usage.get("output_tokens") == expected.get("out")
        assert policy.pending_images is None
    finally:
        chat.close()


@pytest.mark.parametrize("early_close,local_reads", [(False, True), (True, False)])
def test_chat_session_agy_streaming_resume_fallback_and_provider_switch(tmp_path, monkeypatch, early_close, local_reads):
    from agent.antigravity_acp import PreviousSessionUnavailable, PromptTimeout

    wired(tmp_path)
    reply = "Final answer"
    force_stall = False

    class FakeSession:
        def __init__(self, sid, model, images=True):
            self.id = sid
            self.model = model
            self.images = images
            self.failed = threading.Event()
            self.cancelled = False

        def select(self, model):
            self.model = model

        def prompt(self, text, images=(), *, image_blocks=(), on_update=None, cancel_event=None, is_waiting=None,
                   last_activity=None, timeout=600.0):
            assert last_activity() == 123.0
            if force_stall or text == "stalled once":
                raise PromptTimeout("session/prompt")
            if text.endswith("inspect pixels"):
                chat._agy_policy.pending_images.append(("test.png", {"type": "image", "data": "YWJj", "mimeType": "image/png"}))
                on_update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "IMAGE_PENDING"}})
                return {"stopReason": "end_turn", "usage": {"inputTokens": 13, "outputTokens": 1}}
            if image_blocks:
                assert "test.png" in text and image_blocks[0]["data"] == "YWJj"
            if on_update:
                on_update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Part 1"}})
                on_update({"sessionUpdate": "tool_call", "title": "repo_read", "kind": "read"})
                on_update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": reply}})
            if text.endswith("partial usage"):
                return {"stopReason": "end_turn", "usage": {"inputTokens": 40}}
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
        wiring_fault = ''
        last_activity = 123.0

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
        on_close(tmp_path)

    monkeypatch.setattr(ChatSession, "_antigravity_worker", fake_worker)
    repo = tmp_path / "repo"
    repo.mkdir()
    roots = () if local_reads else (tmp_path / "approved", tmp_path / "live")
    for root in roots:
        root.mkdir()
    isolated = ChatSession(repo, tools="", isolated=True, model="agy:gemini-4-neon-high")
    try:
        partial = list(isolated.say("partial usage"))[-1]
        assert partial.meta["tokens"] == {"in": 40}
    finally:
        isolated.close()
    chat = ChatSession(repo, tools="Read", model="agy:gemini-4-neon-high", resume="missing-session",
                       read_roots=roots, local_reads=local_reads)
    try:
        events = list(chat.say("hello"))
        kinds = [e.kind for e in events]
        assert "context" in kinds and "delta" in kinds and "progress" in kinds and "done" in kinds
        done = next(e for e in events if e.kind == "done")
        assert done.text == "Final answer" and done.meta["session_id"] == "fresh-sess-1"
        assert done.meta["model"] == "gemini-4-neon-high" and done.meta["tokens"]["in"] == 40
        assert chat.session_id == "fresh-sess-1" and chat.usage["input_tokens"] == 40
        events = list(chat.say("inspect pixels"))
        assert all("IMAGE_PENDING" not in event.text for event in events)
        assert events[-1].text == reply and events[-1].meta["tokens"]["in"] == 53
        assert chat._agy_policy.pending_images is None
        recovered = list(chat.say("stalled once"))
        assert any(e.kind == "progress" and e.meta.get("tool") == "stall_recovery" for e in recovered)
        assert recovered[-1].kind == "done" and recovered[-1].text == reply
        force_stall = True
        stalled = list(chat.say("stalled prompt"))[-1]
        force_stall = False
        assert stalled.kind == "error" and stalled.meta["acp_prompt_timeout"] and stalled.meta["stall_recovery_exhausted"]
        assert chat._agy_session is None
        assert list(chat.say("finish remaining work"))[-1].text == reply
        reply = "\n⚠ Individual quota reached. Please upgrade your subscription to increase your limits. Resets in 18h.\n"
        done = list(chat.say("continue"))[-1]
        assert done.kind == "done" and done.meta["error"] and done.meta["quota_exhausted"] and done.text == reply
        FakePolicy.wiring_fault = "repo_read: workspace_mismatch"
        reply = "A seemingly valid answer"
        saves = []
        monkeypatch.setattr("agent.antigravity_worker.save_conversation", lambda *args: saves.append(args))
        if early_close:
            chat.ensure()
            stream = chat._say_agy("retry", timeout=5)
            assert next(stream).kind == "delta"
            stream.close()
            assert not saves and chat.session_id is chat._resume is chat._agy_session is None
            return
        events = list(chat.say("retry"))
        assert not saves
        assert events[-1].kind == "error" and FakePolicy.wiring_fault in events[-1].text
        assert all(ev.kind != "done" for ev in events)
        assert chat.session_id is chat._resume is chat._agy_session is None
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


def test_expired_approval_resolves_the_pending_card(tmp_path, monkeypatch):
    from main import work
    run = work.Run(SimpleNamespace(id="session"))
    monkeypatch.setitem(work._runs, str(tmp_path), run)
    monkeypatch.setattr(work, "notice", lambda *args: None)
    clock = SimpleNamespace(now=0.0)
    monkeypatch.setattr(antigravity, "time", SimpleNamespace(monotonic=lambda: clock.now))

    def advance(timeout):
        assert work.waiting(str(tmp_path))
        clock.now += timeout

    def report(event):
        run.put({"kind": event.kind, "meta": event.meta, "text": event.text})

    with antigravity.Policy(tmp_path, "", True, None, report=report) as policy:
        monkeypatch.setattr(policy._approval, "wait", advance)
        with policy._approval, pytest.raises(ValueError, match="승인 시간이"):
            policy._approve_change(policy.data, "write", {"id": "edit"}, lambda: None, "denied")
        assert clock.now == antigravity.antigravity_commands.MCP_SLICE_SECONDS
        assert policy._waiting is None
    assert [event["kind"] for event in run.events] == ["approval", "answered"]
    assert run.events[-1]["meta"] == {"id": "edit", "allow": False, "by": "timeout"}
    assert not work.waiting(str(tmp_path))


def _proto_string(tag, value):
    size = len(value)
    length = bytearray()
    while size >= 128:
        length.append(128 | (size & 127))
        size >>= 7
    return tag + bytes(length) + bytes([size]) + value


@pytest.mark.parametrize("tag", [b"\x22", b"\x2a", b"\x7a", b"\x82\x01"])
def test_runtime_lineage_and_legacy_backup(tmp_path, monkeypatch, tag):
    import sqlite3
    from contextlib import closing
    from agent import antigravity_worker as worker

    monkeypatch.setenv("WIKI_DATA_HOME", str(tmp_path))
    sid = "session-id"
    old, second, third, repo = [tmp_path / ("wiki-agy-session-" + c * 32) for c in "abcd"]
    db = old / "home/.gemini/antigravity-cli/conversations" / f"{sid}.db"
    db.parent.mkdir(parents=True)
    uris = [repo, second / "child", tmp_path.parent / third.name, tmp_path / ".." / tmp_path.name / third.name]
    parent_uri = tmp_path.as_uri()
    if os.name == "nt":
        parent_uri = "file:///" + parent_uri[8:].swapcase()
        if tag in (b"\x2a", b"\x82\x01"):
            parent_uri = parent_uri[:8] + parent_uri[8:].replace(":", "%3A")
    uri = (parent_uri + "/" + old.name).encode()
    if tag in (b"\x22", b"\x2a"):
        blob = _proto_string(b"\x0a", _proto_string(b"\x0a", uri) + _proto_string(tag, b""))
    else:
        blob = _proto_string(b"\x3a", uri) + _proto_string(tag, b"")
    blob += b"".join(_proto_string(b"\x3a", p.as_uri().encode()) for p in uris)
    blob += _proto_string(b"\x22", third.as_uri().encode())
    blob += _proto_string(b"\x3a", second.as_uri().encode() + b"x")[:-1]
    with closing(sqlite3.connect(db)) as con:
        con.execute("CREATE TABLE trajectory_metadata_blob (id TEXT, data BLOB)")
        con.execute("INSERT INTO trajectory_metadata_blob VALUES ('main', ?)", (blob,))
        con.commit()
    assert worker.save_conversation(old, sid)
    saved = worker._session_store(sid)
    meta = saved / "meta.json"
    assert json.loads(meta.read_bytes())["origin_runtime"] == old.name
    meta.unlink()
    backup = saved / "conversations" / db.name
    before = backup.read_bytes()
    assert worker.restored_runtimes(sid, tmp_path, repo) == (old,)
    assert backup.read_bytes() == before
    unresolved = tmp_path / "alias" / ".." / second.name
    (tmp_path / "alias").mkdir()
    second.mkdir()
    prior = worker.restored_runtimes(sid, unresolved.parent, repo)
    with antigravity.Policy(repo, "Read", False, None, runtime=unresolved, allowed_runtimes=prior) as policy:
        assert policy.data["runtime"] == str(second.resolve())
        call = event(second, f"mcp_{policy.server}_repo_read")
        call["workspacePaths"] = [str(old)]
        assert antigravity.decision(call, policy.data) == {"decision": "allow"}
    for runtime in (second, third):
        assert worker.restore_conversation(runtime, sid)
        assert worker.save_conversation(runtime, sid)
    assert worker.restored_runtimes(sid, tmp_path, repo) == (old, second, third)
    assert json.loads(meta.read_bytes())["origin_runtime"] == old.name
    bad = [repo.name, "../" + third.name, str(second), third.name + "/sub", old.name + "x", None]
    meta.write_text(json.dumps({"origin_runtime": old.name, "runtimes": bad}), encoding="utf-8")
    assert worker.restored_runtimes(sid, tmp_path, repo) == (old,)


def test_resumed_policy_requires_every_workspace_and_the_current_server(tmp_path):
    repo = tmp_path / "checkout"
    old, new = [tmp_path / ("wiki-agy-session-" + c * 32) for c in "ab"]
    new.mkdir()
    with antigravity.Policy(repo, "Read", False, None, runtime=new, allowed_runtimes=(old, repo)) as held:
        for cwd in (new, old):
            call = event(cwd, "call_mcp_tool", {"ServerName": held.server, "ToolName": "repo_read"})
            for paths in ([old], [old, new], [], [old, repo], [tmp_path], [new, tmp_path]):
                result = antigravity.decision({**call, "workspacePaths": list(map(str, paths))}, held.data)
                assert (result["decision"] == "allow") == (paths in ([old], [old, new]))
            assert antigravity.decision(event(cwd, f"mcp_{held.server}_pr_diff"), held.data) == {"decision": "allow"}
            for name in ("read_file", "run_command", "mcp_other_repo_read", "call_mcp_tool"):
                denied = event(cwd, name, {"ServerName": "other", "ToolName": "repo_read"})
                assert antigravity.decision(denied, held.data)["decision"] == "deny"


@pytest.mark.parametrize("args", [None, [], "", False, 0])
def test_native_mcp_accepts_null_but_not_other_non_object_args(tmp_path, args):
    with antigravity.Policy(tmp_path, "Read", False, None) as policy:
        call = event(tmp_path, f"mcp_{policy.server}_pr_diff")
        call["toolCall"]["args"] = args
        result = antigravity.decision(call, policy.data)
        assert result["decision"] == ("allow" if args is None else "deny")


def test_managed_execute_envelope_does_not_duplicate_executor_events_or_hide_failures():
    from agent.chat_antigravity import _agy_update_events

    event = {"sessionUpdate": "tool_call", "kind": "execute", "title": "repo_read"}
    assert not _agy_update_events(event, "", managed=True)[1]
    assert _agy_update_events(event, "")[1][0].meta["tool"] == "execute"
    read = {**event, "kind": "other", "title": "MCP Tool repo_read"}
    assert not _agy_update_events(read, "", managed=True)[1]
    assert _agy_update_events({**read, "title": "MCP Tool other"}, "", managed=True)[1]
    assert not _agy_update_events({**read, "title": "MCP Tool other"}, "", managed=True, count_tools=False)[1]
    failed = {**event, "sessionUpdate": "tool_call_update", "status": "failed"}
    assert _agy_update_events(failed, "", managed=True)[1][0].meta["error"]
    assert _agy_update_events(failed, "", managed=True, count_tools=False)[1][0].meta["error"]
