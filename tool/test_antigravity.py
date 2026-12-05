"""Native failure-path acceptance remains open; these checks never start agy."""

import hashlib
import io
import json
import os
import queue
import subprocess
import sys
import threading
from email.message import Message
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

import apply
from agent import ChatSession, antigravity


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
        env = {**os.environ, **held.env, "WIKI_AGENT_MANAGED": "1"}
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
            "ServerName": held.server, "ToolName": "repo_read"}), held.data)["decision"] == "auto_approve"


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
    client=http.client.HTTPConnection(url.hostname,url.port,timeout=4)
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

        def ask(config, method="tools/list", params=None, headers=None):
            request = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}
            proc.stdin.write(json.dumps({"config": config, "request": request, "headers": headers or {}}) + "\n")
            proc.stdin.flush()
            return replies.get(timeout=6)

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

    def delayed(*_):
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
def test_no_gemini_selection_can_fall_through_to_claude_before_enforcement_is_proven(tmp_path, resume):
    chat = ChatSession(tmp_path, model="agy:gemini-example", resume=resume)
    with pytest.raises(RuntimeError, match="ACP"):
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
