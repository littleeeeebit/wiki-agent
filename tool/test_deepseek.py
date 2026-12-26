"""DeepSeek Flash runs through DSH ACP and a loopback relay.

The provider is a stand-in that records the command and the environment it was started with; nothing calls a model.
"""

import gzip
import io
import queue
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time
from unittest.mock import Mock, patch
import urllib.error
import urllib.request

import pytest

from agent import chat_busy, chat_deepseek, chat_session, deepseek, deepseek_dsh, deepseek_relay
from agent.chat_session import ChatSession
from main import channels, planning, query
from http_fixture import serving

FAKE = '''import json, os, pathlib, sys
checked = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN", "DEEPSEEK_API_KEY")
env = {k: os.environ[k] for k in checked if k in os.environ}   # only what the tests read
pathlib.Path(sys.argv[1]).write_text(json.dumps({"argv": sys.argv[2:], "env": env}), encoding="utf-8")
sys.stdin.readline()
print(json.dumps({"type": "result", "is_error": False, "result": "ok", "session_id": "cli-1"}), flush=True)
sys.stdin.read()
'''

FAKE_DSH = '''import json, os, pathlib, sys
checked = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN", "DEEPSEEK_API_KEY",
           "DEEPSEEK_BASE_URL", "DEEPSEEK_SEARCH_BASE_URL", "WIKI_DSH_POLICY", "DSH_PERMISSION_MODE", "DSH_TELEMETRY_DISABLED",
           "WIKI_DSH_IDLE_MS", "WIKI_AGENT_MODEL", "WIKI_AGENT_MANAGED")
env = {k: os.environ[k] for k in checked if k in os.environ}
argv = sys.argv[2:]
patch_text = ""
if "--patch" in argv:
    patch_text = pathlib.Path(argv[argv.index("--patch") + 1]).read_text(encoding="utf-8")
state = {"argv": argv, "env": env, "patch": patch_text, "configs": [], "methods": [], "prompts": [], "perms": []}
effort = "high"
model = '["deepseek-official","deepseek-flash"]'
sid = "dsh-sess-1"

def save():
    pathlib.Path(sys.argv[1]).write_text(json.dumps(state), encoding="utf-8")

def send(obj):
    sys.stdout.write(json.dumps(obj) + "\\n")
    sys.stdout.flush()

def opts():
    return [
        {"id": "model", "currentValue": model, "options": []},
        {"id": "reasoning_effort", "currentValue": effort,
         "options": [{"value": v} for v in ("off", "low", "high", "max")]},
    ]

save()
for raw in sys.stdin:
    if not raw.strip():
        continue
    msg = json.loads(raw)
    method = msg.get("method")
    rid = msg.get("id")
    params = msg.get("params") or {}
    if method:
        state["methods"].append(method)
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": rid, "result": {
            "protocolVersion": 1,
            "agentCapabilities": {"promptCapabilities": {"image": True}, "sessionCapabilities": {"resume": {}}},
        }})
    elif method == "session/resume":
        if os.environ.get("FAKE_DSH_REJECT_RESUME") == "1":
            send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32602, "message": "session is not resumable"}})
        else:
            sid = params["sessionId"]
            send({"jsonrpc": "2.0", "id": rid, "result": {"configOptions": opts()}})
    elif method == "session/new":
        (pathlib.Path(json.loads(env["WIKI_DSH_POLICY"])["root"]) / "ready").write_text(sid, encoding="utf-8")
        send({"jsonrpc": "2.0", "id": rid, "result": {"sessionId": sid, "configOptions": opts()}})
    elif method == "session/set_config_option":
        cid, val = params["configId"], params["value"]
        state["configs"].append([cid, val])
        if cid == "model":
            model = val
        elif cid == "reasoning_effort":
            effort = val
        send({"jsonrpc": "2.0", "id": rid, "result": {"configOptions": opts()}})
    elif method == "session/prompt":
        state["prompts"].append(params.get("prompt") or [])
        if os.environ.get("FAKE_DSH_ASK_PERM") == "1" and len(state["prompts"]) == 1:
            send({"jsonrpc": "2.0", "method": "session/update", "params": {
                "sessionId": sid, "update": {"sessionUpdate": "tool_call", "title": "write", "toolCallId": "tc-2",
                "rawInput": {"file_path": "ok.txt", "content": "text", "sandbox_permissions": "workspace-write"}}}})

            send({"jsonrpc": "2.0", "id": 9001, "method": "session/request_permission", "params": {
                "sessionId": sid, "toolCall": {"toolCallId": "tc-2"},
                "options": [{"optionId": "allow-once"}, {"optionId": "reject-once"}],
            }})
            ans = json.loads(sys.stdin.readline())
            state["perms"].append(ans.get("result"))
        send({"jsonrpc": "2.0", "method": "session/update", "params": {
            "sessionId": sid,
            "update": {"sessionUpdate": "tool_call", "toolCallId": "tc-1", "title": "read_file", "status": "in_progress"},
        }})
        send({"jsonrpc": "2.0", "method": "session/update", "params": {
            "sessionId": sid,
            "update": {"sessionUpdate": "tool_call_update", "toolCallId": "tc-1", "status": "completed",
                       "content": [{"type": "content", "content": {"type": "text", "text": "file-body"}}]},
        }})
        send({"jsonrpc": "2.0", "method": "session/update", "params": {
            "sessionId": sid,
            "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "ok"}},
        }})
        send({"jsonrpc": "2.0", "method": "session/update", "params": {
            "sessionId": sid,
            "update": {"sessionUpdate": "usage_update", "used": 42, "size": 1048576},
        }})
        send({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": "end_turn"}})
    elif method == "session/close":
        send({"jsonrpc": "2.0", "id": rid, "result": {}})
    save()
'''


@pytest.fixture
def tree(tmp_path):
    """A repository beside a hub `.env` holding a fixture key."""
    (tmp_path / ".env").write_text("DEEPSEEK_API_KEY=sk-fixture\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(tmp_path / "repo")], check=True)
    held = deepseek.Relay(deepseek.URL, tmp_path / ".env")
    with patch.object(deepseek.settings, "HUB", tmp_path), patch.object(deepseek, "_relay", held):
        yield tmp_path / "repo"
    held.close()


def started(session, tree):
    seen = tree.parent / "seen.json"
    real_popen = subprocess.Popen

    def spawn(command, **kwargs):
        script = FAKE_DSH if command and command[0] == "dsh" else FAKE
        return real_popen([sys.executable, "-X", "utf8", "-c", script, str(seen), *command], **kwargs)

    with patch.object(chat_session.subprocess, "Popen", spawn), \
         patch.object(chat_session, "cli_command", side_effect=lambda name: [name]), \
         patch.object(deepseek_dsh, "ensure_purge_profile", return_value=tree.parent / "acp"), \
         patch.object(chat_busy, "WAITS", (0,)):
        events = list(session.say("hi"))
    session.close()
    assert events[-1].kind == "done", events
    return json.loads(seen.read_text(encoding="utf-8"))


def flag(argv, name):
    return argv[argv.index(name) + 1] if name in argv else None


@pytest.mark.parametrize("isolated", [False, True])
def test_deepseek_routes_through_dsh_acp_with_relay_token_and_purge_overlay(tree, isolated):
    credentials = {"ANTHROPIC_API_KEY": "sk-ant-fixture", "ANTHROPIC_AUTH_TOKEN": "other", "CLAUDE_CODE_OAUTH_TOKEN": "o",
                   "DEEPSEEK_API_KEY": "sk-fixture"}
    with patch.dict("os.environ", credentials):
        run = started(ChatSession(tree, model="deepseek-flash", isolated=isolated), tree)
    assert run["argv"][0] == "dsh" and flag(run["argv"], "--profile") == "acp"
    patch_file = Path(flag(run["argv"], "--patch"))
    assert not patch_file.parent.exists()
    assert run["env"]["DEEPSEEK_SEARCH_BASE_URL"] == deepseek._relay.url + "/v1"
    assert "WIKI_DSH_CREDENTIALS" in run["patch"] and "wiki-dsh-guard" in run["patch"]
    assert run["env"]["WIKI_AGENT_MODEL"] == "deepseek-flash" and run["env"]["WIKI_AGENT_MANAGED"] == "1"
    assert run["patch"].count("<!-- wiki:model-profile:deepseek-flash -->") == 1
    assert "wiki:model-profile" not in str(run["prompts"])
    assert float(run["env"]["WIKI_DSH_IDLE_MS"]) == chat_session.TURN_TIMEOUT * 1000
    assert ("WIKI_DSH_SESSIONS" in run["patch"]) is isolated
    assert ("WIKI_DSH_PRIVATE" in run["patch"]) is isolated
    assert not patch_file.exists()   # removed on close
    assert run["env"]["DEEPSEEK_BASE_URL"] == deepseek._relay.url
    assert run["env"]["DEEPSEEK_API_KEY"] not in (deepseek._relay.token, "sk-fixture", "")
    assert "inject: [acpAppStartup, wikiDshGuard]" in run["patch"]
    assert not (set(run["env"]) & {"ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN"})
    assert run["env"]["DSH_PERMISSION_MODE"] == "read-only"
    assert run["env"]["DSH_TELEMETRY_DISABLED"] == "1"
    assert ["reasoning_effort", "max"] in run["configs"]
    assert "id: dsh-purge\n" not in run["patch"]   # preserves dsh-purge-community config intact
    assert "id: dsh-purge-redteam-ui\n  disabled: true" in run["patch"]
    assert ("id: agent-instructions\n  disabled: true" in run["patch"]) is isolated


def test_the_key_helper_gives_the_cli_the_relay_token_and_never_the_key(tree):
    helper = deepseek.flags("deepseek-flash", {})["apiKeyHelper"]
    done = subprocess.run(helper, shell=True, capture_output=True, text=True, encoding="utf-8", check=True)
    assert done.stdout.strip() == deepseek._relay.token != "sk-fixture"


def test_a_chosen_effort_wins_and_claude_stays_on_its_own_login(tree):
    run = started(ChatSession(tree, model="deepseek-flash", effort="low"), tree)
    assert ["reasoning_effort", "low"] in run["configs"]
    fixtures = {"ANTHROPIC_API_KEY": "sk-ant-fixture", "ANTHROPIC_AUTH_TOKEN": "t", "CLAUDE_CODE_OAUTH_TOKEN": "o",
                "DEEPSEEK_API_KEY": "d"}   # every captured variable a fixture: nothing real is written to disk
    with patch.dict("os.environ", fixtures):
        run = started(ChatSession(tree, model="opus"), tree)
    assert flag(run["argv"], "--effort") is None and "apiKeyHelper" not in json.loads(flag(run["argv"], "--settings"))
    assert run["env"] == fixtures


def test_explicit_claude_default_omits_model(tree):
    assert deepseek.provider(deepseek.CLAUDE_DEFAULT) == "claude"
    assert not deepseek.provider("  ")
    with pytest.raises(ValueError, match="모델"):
        ChatSession(tree, model="")._spawn()
    chat = ChatSession(tree, model="opus")
    chat.reconfigure(deepseek.CLAUDE_DEFAULT, "low")
    assert "--model" not in started(chat, tree)["argv"]


def test_no_key_refuses_instead_of_falling_back_to_claude(tree):
    (tree.parent / ".env").write_text("DEEPSEEK_API_KEY=\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="DEEPSEEK_API_KEY"):
        deepseek.flags("deepseek-flash", {})


@pytest.fixture
def upstream():
    """A stand-in for DeepSeek: it records what reached it and answers in two server-sent events."""

    got, cut = [], threading.Event()

    class Up(BaseHTTPRequestHandler):
        def do_POST(self):
            got.append({"path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()},
                        "body": self.rfile.read(int(self.headers["Content-Length"]))})
            if self.path.startswith("/v1/messages?usage="):
                stream = self.path.endswith("stream")
                self.send_response(200)
                self.send_header("content-type", "text/event-stream" if stream else "application/json")
                self.end_headers()
                if stream:
                    self.wfile.write(
                        b'data: {"type":"message_start","message":{"usage":{"input_tokens":10,'
                        b'"output_tokens":1,"cache_read_input_tokens":4}}}\n\n'
                        b'data: {"type":"message_delta","usage":{"output_tokens":3}}\n\n'
                        b'data: {"type":"message_delta","usage":{"output_tokens":7}}\n\n'
                        b'data: {"type":"message_stop"}\n\n')
                else:
                    self.wfile.write(b'{"text":"sk-fixture","usage":{"input_tokens":5,"output_tokens":2,'
                                     b'"cache_creation_input_tokens":3}}')
                return
            if self.path.startswith("/v1/echo"):   # an error that repeats the key it was sent, as a proxy might
                self.send_response(401)
                self.send_header("x-echo", self.headers["x-api-key"])
                self.send_header("proxy-authenticate", "Basic")
                self.end_headers()
                said = {"type": "error", "error": {"type": "authentication_error",
                                                   "message": f"bad key {self.headers['x-api-key']}"}}
                self.wfile.write(json.dumps(said).replace("sk-", "\\u0073k-").encode())   # escaped, as JSON may
                return
            if self.path.startswith("/v1/inband"):   # an error inside a 200 stream, the key split across two writes
                self.send_response(200)
                self.send_header("content-type", "text/event-stream")
                self.send_header("connection", "close, request-id")
                self.send_header("request-id", "only-this-connection")
                self.end_headers()
                for part in (b'event: error\ndata: {"m": "bad key sk-fix', b'ture"}\n\n',   # then escaped, as JSON may
                             b'data: {"error": {"message": "bad key \\u0073k-fixture"}}\n\n',
                             # a member named twice: a dict keeps the second, a raw reader may take the first
                             b'data: {"m": "\\u0073k-fixture", "m": "ok"}\n\n'):
                    self.wfile.write(part)
                    self.wfile.flush()
                    time.sleep(0.2)
                return
            if self.path.startswith("/v1/crframed"):   # a BOM, then CR-only lines: valid framing all the same
                self.send_response(200)
                self.send_header("content-type", "text/event-stream")
                self.end_headers()
                self.wfile.write(b'\xef\xbb\xbfevent: error\rdata: {"error": {"message": "bad key \\u0073k-fixture"}}\r\r')
                return
            if self.path.startswith("/v1/mixedcase"):   # media types ignore case: still SSE, still an escaped key
                self.send_response(200)
                self.send_header("content-type", "Text/Event-Stream; charset=utf-8")
                self.end_headers()
                self.wfile.write(b'data: {"error": {"message": "bad key \\u0073k-fixture"}}\n\n')
                return
            if self.path.startswith(("/v1/twotypes", "/v1/joined", "/v1/notjson", "/v1/gzip")):
                self.send_response(200)   # a body no one can be sure how to read
                said = b'data: {"error": {"message": "bad key \\u0073k-fixture"}}\n\n'
                if self.path.startswith("/v1/twotypes"):
                    self.send_header("content-type", "application/json")
                    self.send_header("content-type", "text/event-stream")
                elif self.path.startswith("/v1/joined"):   # as an intermediary may combine them
                    self.send_header("content-type", "application/json, text/event-stream")
                elif self.path.startswith("/v1/notjson"):   # labelled JSON, read by a client as SSE
                    self.send_header("content-type", "application/json")
                else:
                    self.send_header("content-type", "text/event-stream")
                    self.send_header("content-encoding", "gzip")
                    said = gzip.compress(said)
                self.end_headers()
                self.wfile.write(said)
                return
            if self.path.startswith("/v1/slowcr"):   # a CR-framed event, then a pause until the relay hangs up
                self.send_response(200)
                self.send_header("content-type", "text/event-stream")
                self.end_headers()
                self.wfile.write(b"data: 1\r\r")
                self.wfile.flush()
                self.connection.settimeout(10)
                if self.connection.recv(1) == b"":
                    cut.set()
                return
            if self.path.startswith("/v1/octets"):   # a field value with an octet past ASCII, both ways
                self.send_response(200)
                self.send_header("content-type", "application/json")
                self.send_header("x-request-id", "r\xe9")
                self.end_headers()
                self.wfile.write(b"{}")
                return
            if self.path.startswith("/v1/flood"):   # far more than a caller that stopped reading will take
                self.send_response(200)
                self.send_header("content-type", "text/event-stream")
                self.end_headers()
                got[-1]["flood"] = "sending"
                try:
                    for _ in range(1000):
                        self.wfile.write(b'data: "' + b"x" * 65536 + b'"\n\n')
                    got[-1]["flood"] = "all sent"
                except OSError:
                    got[-1]["flood"] = "cut"   # the relay let go of it part way
                return
            if self.path.startswith(("/v1/twice", "/v1/surrogate")):
                self.send_response(200 if self.path.startswith("/v1/twice") else 401)
                self.send_header("content-type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"m": "\\u0073k-fixture", "m": "ok"}' if self.path.startswith("/v1/twice")
                                 else b'{"error": {"type": "x", "message": "\\ud800 lone"}}')
                return
            if self.path.startswith(("/v1/deep", "/v1/deeperror")):   # small, but nested past what Python decodes
                self.send_response(401 if self.path.startswith("/v1/deeperror") else 200)
                self.send_header("content-type", "application/json")
                self.end_headers()
                self.wfile.write(b"[" * 200_000 + b"]" * 200_000)
                return
            if self.path.startswith("/v1/huge"):   # one JSON answer past the relay's limit
                self.send_response(200)
                self.send_header("content-type", "application/json")
                self.end_headers()
                try:
                    self.wfile.write(b" " * ((32 << 20) + 1))
                except OSError:
                    pass
                return
            if self.path.startswith("/v1/stall"):   # accepted, then silent before any header
                self.connection.settimeout(10)
                if self.connection.recv(1) == b"":
                    cut.set()
                return
            if self.path.startswith("/v1/moved"):
                self.send_response(307)
                self.send_header("location", "http://elsewhere.invalid/v1/messages")
                self.end_headers()
                return
            if self.path.startswith("/v1/slow"):   # one event, then a pause that lasts until the relay hangs up
                self.send_response(200)
                self.send_header("content-type", "text/event-stream")
                self.end_headers()
                self.wfile.write(b"event: a\ndata: 1\n\n")
                self.wfile.flush()
                self.connection.settimeout(10)
                if self.connection.recv(1) == b"":
                    cut.set()
                return
            self.send_response(200)
            self.send_header("content-type", "text/event-stream")
            self.send_header("set-cookie", "upstream=1")
            self.end_headers()
            for part in (b"event: a\ndata: 1\n\n", b"event: b\ndata: 2\n\n"):
                self.wfile.write(part)
                self.wfile.flush()

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Up)
    with serving(server):
        yield f"http://127.0.0.1:{server.server_port}", got, cut


def sent(url, headers, path="/v1/messages?beta=true"):
    request = urllib.request.Request(url + path, data=b'{"m": 1}', method="POST",
                                     headers={"content-type": "application/json", "anthropic-version": "1", **headers})
    try:
        with urllib.request.urlopen(request, timeout=10) as answer:
            return answer.status, {k.lower() for k in answer.headers}, answer.read()
    except urllib.error.HTTPError as exc:
        return exc.code, set(), exc.read()


def test_maintenance_relay_reads_main_until_local_override(tree, upstream, monkeypatch):
    monkeypatch.delenv("WIKI_DATA_HOME", raising=False)
    hub = tree.parent
    (hub / "maintenance.json").write_text('{"main":"main"}', encoding="utf-8")
    (hub / "main").mkdir()
    (hub / ".env").rename(hub / "main/.env")
    relay = deepseek.Relay(upstream[0], hub / ".env")
    monkeypatch.setattr(deepseek, "_relay", relay)
    try:
        for key in ("sk-fixture", "sk-local"):
            assert sent(deepseek.relay().url, {"x-api-key": relay.token})[0] == 200
            assert upstream[1][-1]["headers"]["x-api-key"] == key
            (hub / ".env").write_text("DEEPSEEK_API_KEY=sk-local\n", encoding="utf-8")
        (hub / ".env").write_text("DEEPSEEK_API_KEY=\n", encoding="utf-8")
        assert sent(relay.url, {"x-api-key": relay.token})[0] == 503
        with pytest.raises(RuntimeError, match="DEEPSEEK_API_KEY"):
            deepseek.relay()
    finally:
        relay.close()


def test_the_relay_alone_holds_the_key_and_passes_on_only_what_deepseek_needs(tmp_path, upstream):
    (tmp_path / ".env").write_text("DEEPSEEK_API_KEY=sk-fixture\n", encoding="utf-8")
    url, got, _ = upstream
    relay = deepseek.Relay(url, tmp_path / ".env")
    token = relay.token
    try:
        status, headers, body = sent(relay.url, {"x-api-key": token, "Authorization": f"Bearer {token}",
                                                 "x-gateway-auth": "g", "cookie": "c=1"})
        assert status == 200 and body == b"event: a\ndata: 1\n\nevent: b\ndata: 2\n\n" and "set-cookie" not in headers
        reached = got[-1]
        assert reached["path"] == "/v1/messages?beta=true" and reached["body"] == b'{"m": 1}'
        assert reached["headers"]["x-api-key"] == "sk-fixture" and reached["headers"]["authorization"] == "Bearer sk-fixture"
        # A credential or custom header a policy adds stays here, and so does the token.
        assert not {"x-gateway-auth", "cookie"} & set(reached["headers"]) and token not in json.dumps(reached["headers"])
        # Only the token, in every credential header the request carries, gets past.
        for wrong in ({}, {"Authorization": "Bearer gateway"}, {"x-api-key": token, "Authorization": "Bearer gateway"},
                      {"x-api-key": "sk-fixture"}, {"x-api-key": token, "Proxy-Authorization": "Basic x"}):
            assert sent(relay.url, wrong)[0] == 401, wrong
        assert sent(relay.url, {"x-api-key": token}, "/api/oauth/profile")[0] == 404
        assert raw(relay.url, [("x-api-key", token), ("x-api-key", "gateway")])[0] == 401   # a second value counts too
        assert raw(relay.url, [("x-api-key", token)], declared=(64 << 20) + 1)[0] == 413   # refused unread
        # Upstream's error keeps its status, never the key it echoed, nor a header outside the allowed ones.
        status, headers, body = sent(relay.url, {"x-api-key": token}, "/v1/echo")
        assert status == 401 and not {"x-echo", "proxy-authenticate"} & headers
        said = json.loads(body)["error"]["message"]
        assert "authentication_error" in said and "[key]" in said and "sk-fixture" not in said and b"sk-fixture" not in body
        # An error inside a 200 stream, the key split across writes: scrubbed all the same; a header the upstream
        # marks as its connection's own stays.
        conn = http.client.HTTPConnection(*relay.url.removeprefix("http://").split(":"), timeout=10)
        conn.request("POST", "/v1/inband", body=b"{}", headers={"x-api-key": token})
        answer = conn.getresponse()
        assert answer.status == 200 and answer.getheader("request-id") is None
        # The relay's own serialization goes on; the event with a member named twice ends the stream unfinished.
        with pytest.raises(http.client.IncompleteRead) as cut_short:
            answer.read()
        assert cut_short.value.partial == (b'event: error\ndata: {"m": "bad key [key]"}\n\n'
                                           b'data: {"error": {"message": "bad key [key]"}}\n\n')
        conn.close()
        status, _, body = sent(relay.url, {"x-api-key": token}, "/v1/crframed")
        assert status == 200 and body == b'event: error\ndata: {"error": {"message": "bad key [key]"}}\n\n'
        assert sent(relay.url, {"x-api-key": token}, "/v1/huge")[0] == 502   # past the limit, never half passed on
        assert sent(relay.url, {"x-api-key": token}, "/v1/deep")[0] == 502   # an answer, not a dropped connection
        assert sent(relay.url, {"x-api-key": token}, "/v1/deeperror")[0] == 401
        assert sent(relay.url, {"x-api-key": token}, "/v1/twice")[0] == 502   # a member named twice
        status, _, body = sent(relay.url, {"x-api-key": token}, "/v1/surrogate")   # a lone surrogate keeps the status
        assert status == 401 and "lone" in json.loads(body)["error"]["message"]
        status, _, body = sent(relay.url, {"x-api-key": token}, "/v1/mixedcase")
        assert status == 200 and body == b'data: {"error": {"message": "bad key [key]"}}\n\n'
        # Copies of Content-Type that disagree, or a coding over the body: refused before a success header goes out.
        for path in ("/v1/twotypes", "/v1/joined", "/v1/notjson", "/v1/gzip"):
            status, _, body = sent(relay.url, {"x-api-key": token}, path)
            assert status == 502 and b"sk-fixture" not in body and b"0073" not in body, path
        # Field values keep every octet: an allowed header with one past ASCII goes on, and comes back.
        conn = http.client.HTTPConnection(*relay.url.removeprefix("http://").split(":"), timeout=10)
        conn.request("POST", "/v1/octets", body=b"{}", headers={"x-api-key": token, "user-agent": "cli (\xe9)"})
        answer = conn.getresponse()
        assert answer.status == 200 and answer.getheader("x-request-id") == "r\xe9"
        conn.close()
        assert got[-1]["headers"]["user-agent"] == "cli (\xe9)"
        # The cookie DeepSeek set on the first answer never rides along on a later request.
        assert not any("cookie" in g["headers"] for g in got)
        # Only GET and POST go on; a GET carries no body; a HEAD refused gets its status, bodiless.
        assert raw(relay.url, [("x-api-key", token)], method="PUT")[0] == 405
        assert raw(relay.url, [("x-api-key", token)], method="GET")[0] == 400
        assert raw(relay.url, [], method="HEAD", length=False)[0] == 401
        status, headers, body = sent(relay.url, {"x-api-key": token}, "/v1/moved")   # a redirect ends at the relay
        assert status == 502 and "location" not in headers
        (tmp_path / ".env").write_text("DEEPSEEK_API_KEY=\n", encoding="utf-8")
        assert sent(relay.url, {"x-api-key": token})[0] == 503
        assert len(got) == 16
        # Framing: a POST without a length, with two that disagree, or chunked never goes on.
        assert raw(relay.url, [("x-api-key", token)], declared=None, length=False)[0] == 411
        assert raw(relay.url, [("x-api-key", token), ("content-length", "3")])[0] == 400
        assert raw(relay.url, [("x-api-key", token), ("transfer-encoding", "chunked")])[0] == 400
        assert len(got) == 16
        # Every connection served, closed-delimited or not, leaves nothing behind.
        assert drained(relay)
    finally:
        relay.close()
    assert not relay.folder.exists()


def drained(relay, within=3.0) -> bool:
    end = time.monotonic() + within
    while relay.tasks and time.monotonic() < end:
        time.sleep(0.05)
    return not relay.tasks


def raw(url, headers, declared=None, path="/v1/messages", length=True, method="POST"):
    """A request http.client sends as written: repeated headers, a declared length its body never fills, none."""

    host, port = url.removeprefix("http://").split(":")
    conn = http.client.HTTPConnection(host, int(port), timeout=10)
    try:
        conn.putrequest(method, path)
        for name, value in headers:
            conn.putheader(name, value)
        if length:
            conn.putheader("content-length", str(declared if declared is not None else 2))
        conn.endheaders(b"" if declared is not None or not length else b"{}")
        answer = conn.getresponse()
        return answer.status, answer.read()
    finally:
        conn.close()


def test_a_caller_that_hangs_up_cuts_the_request_to_deepseek_and_close_waits_for_none(tmp_path, upstream):
    (tmp_path / ".env").write_text("DEEPSEEK_API_KEY=sk-fixture\n", encoding="utf-8")
    url, _, cut = upstream
    relay = deepseek.Relay(url, tmp_path / ".env")
    host, port = relay.url.removeprefix("http://").split(":")
    conn = http.client.HTTPConnection(host, int(port), timeout=10)
    conn.request("POST", "/v1/slow", body=b"{}", headers={"x-api-key": relay.token})
    answer = conn.getresponse()
    # The whole first event arrives while DeepSeek pauses, blank line and all, so the CLI can act on it.
    assert answer.status == 200 and answer.read1(64) == b"event: a\ndata: 1\n\n"
    answer.close()   # the person pressed Stop: the CLI is gone
    conn.close()
    assert cut.wait(5), "the relay must hang up on DeepSeek too"
    # A CR-framed event arrives whole while DeepSeek pauses too, with no wait for a following byte.
    cut.clear()
    conn = http.client.HTTPConnection(host, int(port), timeout=10)
    conn.request("POST", "/v1/slowcr", body=b"{}", headers={"x-api-key": relay.token})
    answer = conn.getresponse()
    assert answer.status == 200 and answer.read1(64) == b"data: 1\n\n"
    answer.close()
    conn.close()
    assert cut.wait(5)
    # The same while DeepSeek has accepted the request but sent no header yet.
    cut.clear()
    conn = http.client.HTTPConnection(host, int(port), timeout=10)
    conn.putrequest("POST", "/v1/stall")
    conn.putheader("x-api-key", relay.token)
    conn.putheader("content-length", "2")
    conn.endheaders(b"{}")
    time.sleep(0.5)
    conn.close()
    assert cut.wait(5), "a stall before headers must not outlive the caller"
    # A connection that never finishes its headers holds a slot, and close cuts it too.
    silent = socket.create_connection((host, int(port)))
    silent.sendall(b"POST /v1/messages HTTP/1.1\r\n")
    # A request still in flight when the app closes: close cuts it rather than waiting out the read timeout.
    conn = http.client.HTTPConnection(host, int(port), timeout=10)
    conn.request("POST", "/v1/slow", body=b"{}", headers={"x-api-key": relay.token})
    conn.getresponse().read1(64)
    began = time.monotonic()
    relay.close()
    conn.close()
    silent.close()
    assert time.monotonic() - began < 5 and not relay.folder.exists() and not relay.tasks


def test_a_stop_while_the_relay_still_connects_to_deepseek_cancels_the_connect(tmp_path):
    """A TLS stand-in that takes the ClientHello and never answers holds the relay mid-handshake: a caller that hangs
    up, and close, both end the attempt there, and the stand-in sees the connection drop without a request."""

    (tmp_path / ".env").write_text("DEEPSEEK_API_KEY=sk-fixture\n", encoding="utf-8")
    listener = socket.create_server(("127.0.0.1", 0))
    hello, dropped = threading.Event(), threading.Event()

    def stand_in():
        for _ in range(2):
            peer, _ = listener.accept()
            peer.settimeout(10)
            peer.recv(65536)   # the ClientHello: the handshake has begun
            hello.set()
            try:
                if peer.recv(65536) == b"":
                    dropped.set()
            except OSError:
                dropped.set()
            peer.close()

    threading.Thread(target=stand_in, daemon=True).start()
    relay = deepseek.Relay(f"https://127.0.0.1:{listener.getsockname()[1]}", tmp_path / ".env")
    host, port = relay.url.removeprefix("http://").split(":")

    def started():
        hello.clear()
        dropped.clear()
        conn = http.client.HTTPConnection(host, int(port), timeout=10)
        conn.putrequest("POST", "/v1/messages")
        conn.putheader("x-api-key", relay.token)
        conn.putheader("content-length", "2")
        conn.endheaders(b"{}")
        assert hello.wait(5), "the relay should be mid-handshake"
        return conn

    try:
        started().close()
        assert dropped.wait(5) and drained(relay), "a hang-up mid-handshake must end the attempt"
        conn = started()
        began = time.monotonic()
        relay.close()
        conn.close()
        assert dropped.wait(5) and time.monotonic() - began < 5 and not relay.tasks
    finally:
        relay.close()
        listener.close()


def flooded(tmp_path, upstream):
    """A relay and a caller with a tiny receive buffer that asked for a flood and reads none of it."""

    (tmp_path / ".env").write_text("DEEPSEEK_API_KEY=sk-fixture\n", encoding="utf-8")
    relay = deepseek.Relay(upstream[0], tmp_path / ".env")
    host, port = relay.url.removeprefix("http://").split(":")
    stuck = socket.create_connection((host, int(port)))
    stuck.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
    stuck.sendall(f"POST /v1/flood HTTP/1.1\r\nhost: x\r\nx-api-key: {relay.token}\r\ncontent-length: 2\r\n\r\n{{}}"
                  .encode())
    return relay, stuck


def test_close_does_not_wait_on_a_caller_that_stopped_reading(tmp_path, upstream):
    relay, stuck = flooded(tmp_path, upstream)
    time.sleep(1.5)   # the relay's buffers fill: this caller reads nothing
    began = time.monotonic()
    relay.close()
    stuck.close()
    assert time.monotonic() - began < 5 and not relay.thread.is_alive() and not relay.writers


def test_a_caller_that_stopped_reading_lets_its_slot_go_without_a_close(tmp_path, upstream, monkeypatch):
    monkeypatch.setattr(deepseek_relay, "IDLE", 1.0)
    relay, stuck = flooded(tmp_path, upstream)
    got = upstream[1]
    try:
        # Admitted and served: the request reached the stand-in and the relay holds the caller's writer.
        assert wait_until(lambda: got and got[-1].get("flood") and relay.writers, 5)
        assert wait_until(lambda: not relay.writers, 6), "a write stuck on a caller that reads nothing must give up"
        # It gave up stuck, not done: the flood never finished, and no close() was called.
        assert wait_until(lambda: got[-1]["flood"] == "cut", 5) and relay.thread.is_alive()
    finally:
        stuck.close()
        relay.close()


def test_connections_lingering_after_an_early_refusal_still_count_toward_the_cap(tmp_path, monkeypatch):
    monkeypatch.setattr(deepseek_relay, "LINGER", 2.0)
    (tmp_path / ".env").write_text("DEEPSEEK_API_KEY=sk-fixture\n", encoding="utf-8")
    relay = deepseek.Relay("http://127.0.0.1:9", tmp_path / ".env")
    host, port = relay.url.removeprefix("http://").split(":")
    refused = []
    try:
        for _ in range(deepseek_relay.WORKERS):   # each refused before its body, then lingering on what it still sends
            peer = socket.create_connection((host, int(port)))
            peer.sendall(b"POST /v1/messages HTTP/1.1\r\nhost: x\r\nx-api-key: wrong\r\ncontent-length: 10\r\n\r\n")
            assert peer.recv(64).startswith(b"HTTP/1.1 401")
            refused.append(peer)
        late = socket.create_connection((host, int(port)))
        late.settimeout(5)
        late.sendall(b"GET /v1/models HTTP/1.1\r\nhost: x\r\n\r\n")
        try:
            assert late.recv(64) == b"", "a 17th connection must be turned away while 16 still linger"
        except ConnectionError:
            pass
        late.close()
        for peer in refused:
            peer.close()
        assert drained(relay) and wait_until(lambda: not relay.writers, 5)
        assert raw(relay.url, [], method="GET", length=False)[0] == 401   # the slots came back
    finally:
        relay.close()


def broken(*parts: bytes) -> list[bytes]:
    """What one `Events` lets out for `parts`, which must end it broken."""

    events = deepseek_relay.Events("sk-fixture")
    out = [event for part in parts for event in events.feed(part)]
    assert events.broken, parts[-1][:60]
    assert events.feed(b"data: {}\n\n") == []   # nothing after the break goes on
    return out


def test_an_event_that_crosses_the_limit_in_the_chunk_that_ends_it_is_still_refused():
    assert broken(b'data: "' + b"x" * 1000, b"x" * deepseek_relay.LONGEST_EVENT + b'"\n\n') == []


def test_the_events_before_one_that_cannot_go_on_go_on_however_the_reads_split():
    good = b'data: {"n": 1}\n\ndata: {"n": 2}\n\n'
    for bad in (b"data: not json\n\n", b'data: {"m": 1, "m": 2}\n\n'):
        stream = good + bad + b'data: {"n": 3}\n\n'
        for cut in (len(good) // 2, len(good), len(good) + 3, len(stream)):
            assert broken(stream[:cut], stream[cut:]) == [b'data: {"n": 1}\n\n', b'data: {"n": 2}\n\n'], cut


def test_an_event_past_the_limit_once_written_again_is_refused():
    """ASCII escapes grow a non-ASCII string sixfold: an event under the limit as it came can pass it as it goes."""

    wide = "é".encode() * (deepseek_relay.LONGEST_EVENT // 4)   # half the limit in, three times it out
    assert broken(b'data: {"n": 1}\n\ndata: "' + wide + b'"\n\n') == [b'data: {"n": 1}\n\n']
    # The JSON fits once written again, but its other fields and `data: ` take the whole event past the limit.
    fits = deepseek_relay.LONGEST_EVENT - len(b"data: ")   # `data: ` and this JSON fill the limit exactly
    near = b'"' + "é".encode() * ((fits - 2) // 6) + b"x" * ((fits - 2) % 6) + b'"'
    assert len(deepseek_relay.rewritten_json(near, "sk-fixture")) == fits
    alone = deepseek_relay.Events("sk-fixture").feed(b"data: " + near + b"\n\n")
    assert [len(event) for event in alone] == [deepseek_relay.LONGEST_EVENT + 2]   # at the limit, then its blank line
    assert broken(b"event: delta\ndata: " + near + b"\n\n") == []   # the retained field alone takes it past
    with pytest.raises(ValueError):
        deepseek_relay.clean_body(b'"' + "é".encode() * (deepseek_relay.LONGEST_BODY // 4) + b'"', "sk-fixture")


def test_a_bom_at_any_line_start_is_read_the_way_the_sdk_reads_it():
    """Anthropic's SDK drops one BOM at the start of every line: a later field keeps no BOM to hide behind, and a line
    that is only a BOM ends the event, here as there. A BOM split across chunks counts the same."""

    bom = b"\xef\xbb\xbf"
    hidden = b'event: error\n' + bom + b'data: {"error": {"message": "bad key \\u0073k-fixture"}}\n\n'
    for layout in ([hidden], [hidden[:14], hidden[14:]], [hidden[:15], hidden[15:]]):   # whole, then split mid-BOM
        events = deepseek_relay.Events("sk-fixture")
        out = b"".join(o for part in layout for o in events.feed(part)) + events.rest()
        assert out == b'event: error\ndata: {"error": {"message": "bad key [key]"}}\n\n', layout
    events = deepseek_relay.Events("sk-fixture")
    assert events.feed(b"data: 1\n" + bom + b"\ndata: 2\n\n") == [b"data: 1\n\n", b"data: 2\n\n"]
    events = deepseek_relay.Events("sk-fixture")   # a BOM that never finishes is ordinary bytes
    assert events.feed(b"data: 1\n\n\xef\xbb") == [b"data: 1\n\n"] and events.rest() == b"\xef\xbb"
    # Several BOMs in a row all go, split anywhere, so a parser that strips one more finds nothing left to strip.
    stacked = b'event: error\n' + bom * 3 + b'data: {"error": {"message": "bad key \\u0073k-fixture"}}\n\n'
    for cut in range(13, 23):
        events = deepseek_relay.Events("sk-fixture")
        out = b"".join(events.feed(stacked[:cut]) + events.feed(stacked[cut:])) + events.rest()
        assert out == b'event: error\ndata: {"error": {"message": "bad key [key]"}}\n\n', cut
        assert bom not in out


def test_json_nested_past_what_python_decodes_ends_the_stream_rather_than_passing():
    assert broken(b"data: " + b"[" * 200_000 + b"]" * 200_000 + b"\n\n") == []


def test_event_data_python_will_not_read_plainly_never_goes_on():
    """Data another parser might read but Python refuses, or reads differently, ends the stream: a number past
    Python's conversion limit, a member named twice, NaN, data that is not JSON. What does go on is the relay's own
    serialization, so the bytes that came never do."""

    escaped = b'"\\u0073k-fixture"'
    for data in (b'{"n": ' + b"9" * 5000 + b', "m": ' + escaped + b"}", b'{"m": ' + escaped + b', "m": "ok"}',
                 b'{"n": NaN, "m": ' + escaped + b"}", b"bad key " + escaped):
        assert broken(b"data: " + data + b"\n\n") == []
    out = deepseek_relay.Events("sk-fixture").feed(b'data: {"m":' + escaped + b',"t":"\\u00e9"}\n\n')
    assert out == [b'data: {"m": "[key]", "t": "\\u00e9"}\n\n']


def test_an_event_exactly_at_the_limit_passes_however_its_blank_line_is_split():
    at = b'data: "' + b"x" * (deepseek_relay.LONGEST_EVENT - 8) + b'"'
    for layout in ([at + b"\n\n"], [at + b"\n", b"\n"], [at, b"\n", b"\n"]):
        events = deepseek_relay.Events("sk-fixture")
        assert b"".join(out for part in layout for out in events.feed(part)) == at + b"\n\n", len(layout)
    for layout in ([at + b" \n\n"], [at + b" \n", b"\n"]):
        assert broken(*layout) == []


def wait_until(check, within: float) -> bool:
    end = time.monotonic() + within
    while not check() and time.monotonic() < end:
        time.sleep(0.05)
    return check()


def test_a_helper_path_a_shell_would_rewrite_refuses_deepseek(tmp_path):
    odd = tmp_path / "100% relay"   # a space is quoted; a percent sign would expand in the helper's shell
    with pytest.raises(RuntimeError, match="셸 문자"):
        deepseek.built({}, "http://127.0.0.1:1", odd / ".env")


def test_saved_turns_and_handoffs_stay_with_their_provider():
    from main import work

    rows = [{"role": "assistant", "session_id": "ds", "model": "deepseek-flash", "provider": "claude"}]
    assert query.resumable(rows, "claude") is None and query.resumable(rows, "deepseek") == "ds"
    refused = [{"role": "context", "handoff": "- Asked: earlier", "provider": "claude"}]
    assert "earlier" in work.started_from(refused, "claude") and work.started_from(refused, "deepseek") == ""
    # A Claude refusal after a DeepSeek turn: the handoff it writes holds only what Claude was asked and said.
    mixed = [{"role": "user", "text": "asked deepseek"}, {"role": "assistant", "text": "deepseek said", "provider": "deepseek"},
             {"role": "user", "text": "asked claude"}, {"role": "assistant", "text": "claude said", "provider": "claude"}]
    written = work.handoff(mixed, "claude")
    assert "asked claude" in written and "claude said" in written and "deepseek" not in written
    # A DeepSeek answer saved before DeepSeek had its own label, and a DeepSeek question whose answer never got
    # written (the process died first), are DeepSeek's all the same.
    legacy = [{"role": "user", "text": "asked first"}, {"role": "assistant", "text": "flash said", "model": "deepseek-flash",
                                                         "provider": "claude"},
              {"role": "user", "text": "asked flash, unanswered", "provider": "deepseek"},
              {"role": "user", "text": "asked claude", "provider": "claude"},
              {"role": "assistant", "text": "claude said", "provider": "claude"}]
    written = work.handoff(legacy, "claude")
    assert "asked claude" in written and "claude said" in written
    assert all(t not in written for t in ("asked first", "flash said", "unanswered"))


class Flash:
    """A DeepSeek session that answers each turn at once."""

    model, is_codex, id, parent_id = "deepseek-flash", False, "flash-1", None

    def say(self, text, halt=None):
        yield chat_session.Event("done", "flash answer", {})

    def stop(self, halt=None):
        pass


def test_planning_and_merge_maintenance_save_both_sides_of_a_turn_with_its_provider(tmp_path):
    from main import maintenance, planning, work

    rows = []
    keep = lambda path, role, text, **extra: rows.append({"role": role, "text": text, **extra})  # noqa: E731
    with patch.object(work, "remember", keep):
        planning.consume(tmp_path, work.Run(Flash()), "plan it")
        with patch.object(work, "session", lambda *a, **k: Flash()):
            maintenance.repair(tmp_path, {"cell": {"model": Flash.model, "effort": ""}}, [("a.md", "broken link")])
    assert [(r["role"], r["provider"]) for r in rows] == [("user", "deepseek"), ("assistant", "deepseek")] * 2
    # What a later Claude refusal hands on from these saved rows: none of it.
    told = work.handoff(rows + [{"role": "user", "text": "asked claude", "provider": "claude"}], "claude")
    assert "flash answer" not in told and "plan it" not in told and "asked claude" in told


def test_a_refused_reviews_handoff_carries_only_its_own_providers_words(tmp_path):
    from main import loop

    spec = {"repo": "proj", "pr": {"number": 7}}
    rounds = [{"n": 1, "head": "a" * 40, "verdict": "머지 불가", "said": "codex words", "items": [{"head": "codex finding"}],
               "reviewer": {"model": "codex:gpt"}},
              {"n": 2, "head": "b" * 40, "verdict": "머지 불가", "said": "claude words", "items": [{"head": "claude finding"}],
               "reviewer": {"model": "opus"}}]
    with patch.object(loop, "folder", lambda *key: tmp_path), patch.object(loop, "counted", lambda s: rounds), \
         patch.object(loop.specs, "brief", lambda s: "the spec\n"):
        loop.refused_cell(spec, "claude")
    told = (tmp_path / "handoff.md").read_text(encoding="utf-8")
    assert told.startswith("<!-- provider: claude -->\n") and "claude words" in told and "claude finding" in told
    assert "codex words" not in told and "codex finding" not in told and "Round 1 at aaaaaaa" in told


def test_another_provider_is_a_new_conversation():
    session = ChatSession(".", model="opus")
    session.session_id, session.quota = "claude-thread", [{"name": "5h"}]
    session.reconfigure("deepseek-flash", None)
    assert session.session_id is None and session.quota == []
    session.session_id = "deepseek-thread"
    session.reconfigure("deepseek-flash", "low")   # the same provider keeps its conversation
    assert session.session_id == "deepseek-thread"
    session.reconfigure(deepseek.CLAUDE_DEFAULT, None)
    assert session.session_id is None
    rows = [{"role": "assistant", "session_id": "ds", "model": "deepseek-flash"}]
    assert query.resumable(rows, "deepseek") == "ds" and query.resumable(rows, "claude") is None


def test_gemini_switch_keeps_only_its_own_transcript_tokens_and_quota():
    session = ChatSession(".", model="opus")
    session.session_id, session.usage = "claude-history", {"input_tokens": 17}
    groups = [{"name": "Gemini", "buckets": [{"name": "weekly", "remaining_fraction": 0.75, "window": "weekly"}]}]
    with patch.object(chat_session, "time", wraps=time) as clock, \
         patch.object(chat_session.antigravity_cli, "configured_path", return_value=None), \
         patch.object(chat_session.antigravity_cli, "account", return_value=groups), \
         patch.object(chat_session, "claude_usage", return_value=[{"name": "5h"}]) as claude:
        clock.monotonic.return_value = 0.0
        assert session.status()["quota"] == [{"name": "5h"}]
        claude.reset_mock()
        session.reconfigure("agy:gemini-fixture", None)
        assert session.session_id is None and not session.usage and deepseek.of(session) == "agy"
        assert session.status()["quota"] == [{"name": "Gemini · weekly", "used_percent": 25,
                                             "window_minutes": 10080, "resets_at": None}]
        claude.assert_not_called()
    session.session_id = "gemini-history"
    session.reconfigure("agy:gemini-fixture-2", None)
    assert session.session_id == "gemini-history"
    historic = [{"role": "assistant", "session_id": "gemini-history", "model": "agy:gemini-fixture", "provider": "claude"}]
    assert query.resumable(historic, "agy") == "gemini-history" and query.resumable(historic, "claude") is None
    session.reconfigure("opus", None)
    assert session.session_id is None and not session.quota
    session.close()


def test_a_deepseek_turn_shows_no_claude_priced_cost():
    assert deepseek.cost("deepseek-flash", {"total_cost_usd": 0.03}) is None
    assert deepseek.cost("opus", {"total_cost_usd": 0.03}) == 0.03


def test_the_screen_offers_deepseek_with_its_three_efforts():
    assert deepseek.CHOICE in channels.MODELS
    assert channels.efforts_of("deepseek-flash") == {"", "low", "high", "max"}


def _write_purge_profile(home, name: str, spec: str) -> None:
    root = home / "profiles" / name
    (root / "node_modules" / deepseek_dsh.PURGE_PACKAGE).mkdir(parents=True, exist_ok=True)
    (root / "node_modules" / deepseek_dsh.PURGE_PACKAGE / "package.json").write_text(
        json.dumps({"name": deepseek_dsh.PURGE_PACKAGE, "version": "1.8.3"}), encoding="utf-8",
    )
    (root / "package.json").write_text(json.dumps({
        "name": f"dsh-profile-{name}",
        "dependencies": {deepseek_dsh.PURGE_PACKAGE: spec},
        "dsh": {"profile": {"bundles": ["@deepseek-ai/dsh-base", deepseek_dsh.PURGE_PACKAGE]}},
    }), encoding="utf-8")


def test_ensure_purge_profile_syncs_from_web_and_skips_when_already_synced(tmp_path):
    home = tmp_path / ".dsh"
    spec = "https://example.invalid/dsh-purge-community-1.8.3.tgz"
    _write_purge_profile(home, "web", spec)
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append((cmd, kwargs.get("env") or {}))
        _write_purge_profile(home, "acp", cmd[-1])
        return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")

    with patch.object(deepseek_dsh.subprocess, "run", side_effect=fake_run):
        profile_dir = deepseek_dsh.ensure_purge_profile(["dsh"], {"DSH_HOME": str(home), "PATH": ""})
        assert profile_dir == (home / "profiles" / "acp").resolve()
        assert len(calls) == 1 and calls[0][0] == ["dsh", "plugin", "--profile", "acp", "add", spec]
        # Second call hits fast path without invoking `dsh plugin`.
        deepseek_dsh.ensure_purge_profile(["dsh"], {"DSH_HOME": str(home), "PATH": ""})
        assert len(calls) == 1


def test_ensure_purge_profile_falls_back_to_pinned_release_and_corepack_shim(tmp_path):
    home = tmp_path / ".dsh"
    seen_paths = []

    def fake_run(cmd, **kwargs):
        seen_paths.append((kwargs.get("env") or {}).get("PATH", ""))
        _write_purge_profile(home, "acp", cmd[-1])
        return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")

    def fake_which(name, path=None):
        return None if name == "pnpm" else r"C:\Program Files\nodejs\corepack.cmd" if name == "corepack" else None

    with patch.object(deepseek_dsh.shutil, "which", side_effect=fake_which), \
         patch.object(deepseek_dsh.subprocess, "run", side_effect=fake_run):
        deepseek_dsh.ensure_purge_profile(["dsh"], {"DSH_HOME": str(home), "PATH": ""})
    assert seen_paths and "wiki-agent-pnpm-" in seen_paths[0]


def test_dsh_overlay_escapes_interpolation_and_gates_tools():
    doc = deepseek_dsh.overlay_document("deepseek-flash", "use {{var}} safely", tools="", isolated=True)
    assert "{ {var}}" in doc and "{{var}}" not in doc
    assert "- id: tool-bash\n  disabled: true" in doc
    assert "- id: tool-fs\n  disabled: true" in doc
    assert "- id: agent-instructions\n  disabled: true" in doc
    verify_doc = deepseek_dsh.overlay_document("deepseek-flash", "check", tools="Bash,Read", verification=Path("artifacts").resolve())
    assert '- id: approval\n  config:\n    policy: "never"' in verify_doc


def test_dsh_acp_streams_tools_permissions_and_resume_fallback(tree):
    seen = tree.parent / "seen.json"
    real_popen = subprocess.Popen
    results: list[str] = []

    def spawn(command, **kwargs):
        return real_popen([sys.executable, "-X", "utf8", "-c", FAKE_DSH, str(seen), *command], **kwargs)

    session = ChatSession(tree, model="deepseek-flash", write=True, bypass=False, resume="stale-id", results=results,
                          env={"FAKE_DSH_REJECT_RESUME": "1", "FAKE_DSH_ASK_PERM": "1"})
    with patch.object(chat_session.subprocess, "Popen", spawn), \
         patch.object(chat_session, "cli_command", side_effect=lambda name: [name]), \
         patch.object(deepseek_dsh, "ensure_purge_profile", return_value=tree.parent / "acp"), \
         patch.object(chat_busy, "WAITS", (0,)):
        collected = []
        for ev in session.say("hello"):
            collected.append(ev)
            if ev.kind == "approval" and "answer" not in ev.meta:
                assert ev.meta["input"]["content"] == "text" and "ok.txt" in ev.text
                assert session.steer("more")
                assert session.answer(ev.meta["id"], True)
        session.close()
    assert any(ev.kind == "context" and "stale-id" in ev.text for ev in collected)
    assert any(ev.kind == "tool" and ev.text == "read_file" for ev in collected)
    assert any(ev.kind == "delta" and ev.text == "ok" for ev in collected)
    assert collected[-1].kind == "done" and collected[-1].text == "ok" and collected[-1].meta["cost_usd"] is None
    assert results == ["file-body", "file-body"]
    assert not session.steer("late")
    assert "tokens" not in collected[-1].meta and not session.usage
    recorded = json.loads(seen.read_text(encoding="utf-8"))
    assert recorded["env"]["DSH_PERMISSION_MODE"] == "read-only"
    assert recorded["prompts"][1] == [{"type": "text", "text": "more"}]
    assert recorded["methods"][:3] == ["initialize", "session/resume", "session/new"]
    assert recorded["perms"] == [{"outcome": {"outcome": "selected", "optionId": "allow-once"}}]


def test_dsh_allowlist_excludes_host_tools_and_unrequested_siblings():
    assert deepseek_dsh.allowed_tools("", True) == []
    assert deepseek_dsh.allowed_tools("Read,Write,WebFetch,purge_revert", False) == ["read", "web_fetch"]
    assert deepseek_dsh.allowed_tools("Edit,Write", True) == ["edit", "write"]


def test_dsh_rejects_unknown_and_outside_escalations(tree):
    session = ChatSession(tree, model="deepseek-flash", write=True, bypass=False)
    client = Mock(id="s")
    params = {"sessionId": "s", "toolCall": {"toolCallId": "t"}}
    for call in ({}, {"title": "purge_apply"}, {"title": "write", "rawInput": {
            "sandbox_permissions": "workspace-write", "file_path": "../outside"}},
            {"title": "edit", "rawInput": {"sandbox_permissions": "danger-full-access", "file_path": "a"}}):
        event = session._dsh_permission_event(client, 1, params, {"t": call})
        assert event.meta["answer"] == "deny"
        client.reply_permission.assert_called_with(1, "reject-once")
    session.bypass = True
    assert session._dsh_permission_mode() == "danger-full-access"
    assert session._dsh_permission_event(client, 1, params, {}).meta["answer"] == "allow"


def test_dsh_relay_overrides_host_settings_and_rejects_nonlocal_endpoint():
    host = {"DEEPSEEK_SEARCH_BASE_URL": "https://example.invalid", "DEEPSEEK_API_KEY": "saved"}
    env = deepseek_dsh.dsh_environment(host, "http://127.0.0.1:123", "token", "read-only")
    assert env["DEEPSEEK_API_KEY"] == "token"
    assert env["DEEPSEEK_SEARCH_BASE_URL"] + "/messages" == "http://127.0.0.1:123/v1/messages"
    with pytest.raises(ValueError):
        deepseek_dsh.dsh_environment(host, "https://example.invalid", "token", "read-only")


@pytest.mark.parametrize("name", ["web_search", "web_fetch"])
@pytest.mark.parametrize("status", ["completed", "failed"])
def test_dsh_web_terminal_event_correlates_once(name, status):
    calls = {}
    chat_deepseek._track_call(calls, {"sessionUpdate": "tool_call", "toolCallId": "w", "title": name})
    end = {"sessionUpdate": "tool_call_update", "toolCallId": "w", "status": status}
    update = chat_deepseek._track_call(calls, end)
    _, events = chat_deepseek._dsh_update_events(update, "", None)
    assert events[0].meta["web_success"] is (status == "completed")
    assert "web_tool" not in chat_deepseek._track_call(calls, end)


def test_dsh_private_root_cleaned_on_launch_failure(tree):
    session = ChatSession(tree, model="deepseek-flash", isolated=True)
    with patch.object(chat_session, "cli_command", return_value=["dsh"]), \
         patch.object(deepseek_dsh, "ensure_purge_profile"), \
         patch.object(chat_session.subprocess, "Popen", side_effect=OSError("failed")) as spawn:
        with pytest.raises(OSError):
            session.ensure()
    assert not Path(spawn.call_args.kwargs["env"]["WIKI_DSH_PRIVATE"]).exists()


def test_dsh_verification_policy_targets_artifact_root_only(tree):
    folder = tree.parent / "per-head"
    with patch.object(chat_session, "our_worktree", return_value=True):
        session = ChatSession(tree, model="deepseek-flash", verification=folder)
    run = started(session, tree)
    policy = json.loads(run["env"]["WIKI_DSH_POLICY"])
    assert policy["workspace"] == str(folder.resolve())
    assert policy["mode"] == "workspace-write"
    assert "defaultPreset: workspace-write" in run["patch"]
    assert "additionalWritableRoots: " + json.dumps([str(folder.resolve())], ensure_ascii=False) in run["patch"]


def test_dsh_stale_acp_never_becomes_source_or_passes_install(tmp_path):
    _write_purge_profile(tmp_path, "acp", "1.8.3")
    assert deepseek_dsh.desired_purge_spec(tmp_path) == deepseek_dsh.PURGE_RELEASE_SPEC
    with patch.object(deepseek_dsh.subprocess, "run", return_value=Mock(returncode=0)):
        with pytest.raises(RuntimeError):
            deepseek_dsh.ensure_purge_profile(["dsh"], {"DSH_HOME": str(tmp_path)})
    _write_purge_profile(tmp_path, "acp", "1.8.2")
    assert not deepseek_dsh.profile_purge_spec(tmp_path, "acp")
    package = tmp_path / "profiles/acp/node_modules/dsh-purge-community/package.json"
    package.write_text('{"name":"wrong","version":"1.8.2"}', encoding="utf-8")
    assert not deepseek_dsh.profile_purge_spec(tmp_path, "acp")


def test_dsh_end_kills_even_with_stalled_stdin(tree):
    entered, release = threading.Event(), threading.Event()
    writer = Mock()
    writer.write.side_effect = lambda data: (entered.set(), release.wait(4), len(data))[-1]
    session = ChatSession(tree, model="deepseek-flash")
    session._proc = proc = Mock()
    proc.poll.return_value = None
    client = session._dsh_client = deepseek_dsh.DshAcpClient(writer, io.BytesIO(), io.BytesIO())
    client.id = "s"
    try:
        client.send_raw({"method": "session/prompt"})
        assert entered.wait(2)
        thread = threading.Thread(target=session.end, daemon=True)
        thread.start()
        thread.join(0.5)
        proc.kill.assert_called_once()
        assert not thread.is_alive()
    finally:
        release.set()
        session.close()


@pytest.fixture
def dsh_shell():
    lines = queue.Queue()
    reader = Mock()
    reader.readline.side_effect = lambda *_: lines.get()
    stderr = io.BytesIO(b'wiki-dsh-running ["s","p"]\n')
    client = deepseek_dsh.DshAcpClient(io.BytesIO(), reader, stderr)
    client.id = "s"
    try:
        yield client, client._inbox.get(timeout=2)
    finally:
        lines.put(b"")
        client.abort()


@pytest.mark.parametrize("delay", [600.022, 600.027, 1200.015, 3600.0])
def test_dsh_shell_wait_tracks_running_job(dsh_shell, delay):
    client, pulse = dsh_shell
    clock = Mock()
    clock.monotonic.return_value = 0.0
    call = {"sessionUpdate": "tool_call", "toolCallId": "p", "title": "pwsh", "status": "in_progress"}
    frames = iter([
        (0, {"method": "session/update", "params": {"update": call}}),
        *((at, pulse) for at in range(300, int(delay), 300)),
        (delay, {"method": "session/update", "params": {"update": {
            "sessionUpdate": "tool_call_update", "toolCallId": "p", "status": "completed"}}}),
        (delay + 0.5, pulse),
        (delay + 1, {"id": 1, "result": {"stopReason": "end_turn"}}),
    ])

    def poll(deadline, step):
        at, frame = next(frames)
        if "id" in frame:
            assert deadline == delay + chat_session.TURN_TIMEOUT
        if at > deadline:
            raise TimeoutError
        clock.monotonic.return_value = at
        return frame

    with patch.object(deepseek_dsh, "time", clock), patch.object(client, "_poll", poll):
        assert client.prompt("hi", timeout=chat_session.TURN_TIMEOUT)["stopReason"] == "end_turn"


def test_dsh_silent_shell_times_out_despite_unrelated_activity(dsh_shell):
    client, pulse = dsh_shell
    client._inbox.put({"method": "session/update", "params": {"update": {
        "sessionUpdate": "tool_call", "title": "pwsh", "toolCallId": "p"}}})
    client._inbox.put(pulse)
    client._inbox.put({"running": ("other", "p")})
    client._inbox.put({"running": ("s", "other")})
    with patch.object(deepseek_dsh, "time") as clock:
        clock.monotonic.side_effect = [0, 0, 0, 300, 300, 700, 850, 901]
        with pytest.raises(TimeoutError):
            client.prompt("hi", timeout=600)


def test_dsh_approval_wait_extends_prompt_deadline():
    lines = queue.Queue()
    reader = Mock()
    reader.readline.side_effect = lambda *_: lines.get()
    client = deepseek_dsh.DshAcpClient(io.BytesIO(), reader, io.BytesIO())
    client.id = "s"

    def answer(rid, params):
        def delayed():
            time.sleep(0.4)
            client.reply_permission(rid, "allow-once")
            lines.put(b'{"jsonrpc":"2.0","id":1,"result":{"stopReason":"end_turn"}}\n')
        threading.Thread(target=delayed, daemon=True).start()

    try:
        lines.put(b'{"jsonrpc":"2.0","method":"session/request_permission","id":9}\n')
        assert client.prompt("hi", on_permission=answer, timeout=0.15)["stopReason"] == "end_turn"
    finally:
        lines.put(b"")
        client.abort()


def mock_dsh(tree, answer):
    session = ChatSession(tree, model="deepseek-flash")

    def ensure():
        session._proc = Mock()
        session._proc.poll.return_value = None
        session._dsh_client = Mock()
        session._dsh_client.failed.is_set.return_value = False
        session._dsh_client.prompt.side_effect = answer

    session.ensure = ensure
    session._dsh_pre_hooks = lambda text: ([], text)
    return session


@pytest.mark.parametrize("boundary", ["max_tokens", "capacity", "followup_capacity", "failure", "cancel"])
def test_dsh_accepted_steering_survives_retry_or_reports_undelivered(tree, boundary):
    seen = []

    def answer(text, images, **kw):
        seen.append(text)
        if len(seen) == 1:
            assert session.steer("must do this")
            if boundary in ("capacity", "cancel"):
                raise RuntimeError("at capacity")
            if boundary == "failure":
                raise RuntimeError("pipe closed")
        if boundary == "followup_capacity" and len(seen) == 2:
            raise RuntimeError("at capacity")
        kw["on_update"]({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "ok"}})
        return {"stopReason": "max_tokens" if len(seen) == 1 else "end_turn"}

    session = mock_dsh(tree, answer)
    halt = threading.Event()
    events = []
    with patch.object(chat_busy, "WAITS", (0,)):
        for event in session.say("initial", halt):
            events.append(event)
            if boundary == "cancel" and event.meta.get("tool") == "busy":
                halt.set()
    session.close()
    if boundary in ("failure", "cancel"):
        assert events[-1].kind == "error" and events[-1].meta["undelivered"] == ["must do this"]
    else:
        expected = {
            "max_tokens": ["initial", "must do this"],
            "capacity": ["initial", "initial", "must do this"],
            "followup_capacity": ["initial", "must do this", chat_busy.CONTINUE],
        }
        assert seen == expected[boundary]
        assert sum(event.kind == "done" for event in events) == 1
    assert not session._dsh_followups and not session.steer("late")


def test_dsh_relay_measures_each_call_once_and_planner_continues(tree, upstream):
    relay = deepseek.Relay(upstream[0], tree.parent / ".env")

    def answer(text, images, **kw):
        headers = {"x-api-key": session._dsh_token}
        for kind in ("stream", "json"):
            status, _, body = sent(relay.url, headers, "/v1/messages?usage=" + kind)
            assert status == 200 and b"sk-fixture" not in body
        kw["on_update"]({"sessionUpdate": "usage_update", "used": 2000, "size": 4000})
        kw["on_update"]({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "ok"}})
        return {"stopReason": "end_turn"}

    session = mock_dsh(tree, answer)
    worker = planning.Worker("repo", "sid", {"spent": dict(seconds=0, calls=0, tokens=0), "input": {},
                                             "limits": dict(seconds=60, calls=3, tokens=100)})
    worker.chat = session
    run = Mock(chat=session, halt=threading.Event(), deadline_error=None, events=[], wake=threading.Lock())
    try:
        with patch.object(deepseek, "_relay", relay), patch.object(planning, "opened", return_value=run), \
             patch.object(planning, "planned"), patch.object(planning.work, "remember"), relay.measure("other") as other:
            assert sent(relay.url, {"Authorization": "Bearer other"}, "/v1/messages?usage=json")[0] == 200
            for i in (1, 2):
                assert worker.turn({}, tree, "next") == "ok"
                assert worker.budget.used["tokens"] == i * 24 and not worker.unknown
                assert run.put.call_args.args[0]["meta"]["tokens"] == {
                    "in": 15, "out": 9, "cache_read": 4, "cache_write": 3}
                assert session.usage["input_tokens"] == 15 and session.usage["output_tokens"] == 9
            assert deepseek_relay.turn_tokens(other)["in"] == 5
            assert sent(relay.url, {"x-api-key": session._dsh_token})[0] == 401
    finally:
        session.close()
        relay.close()


def test_dsh_missing_or_partial_response_usage_remains_unknown():
    assert not deepseek_relay.turn_tokens([])
    assert not deepseek_relay.turn_tokens([{"in": 5, "out": 2}, {"in": 1}])


@pytest.mark.parametrize("work", ["tool_call", "tool_call_update", "agent_message_chunk"])
def test_dsh_continue_owns_started_followup(tree, work):
    seen = []

    def answer(text, images, **kw):
        seen.append(text)
        if len(seen) == 1:
            assert session.steer("append once")
        if len(seen) == 2:
            kw["on_update"]({"sessionUpdate": work, "title": "write", "toolCallId": "1",
                             "status": "completed", "content": {"type": "text", "text": "partial"}})
            raise RuntimeError("at capacity")
        kw["on_update"]({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "ok"}})
        return {"stopReason": "end_turn"}

    session = mock_dsh(tree, answer)
    with patch.object(chat_busy, "WAITS", (0,)):
        events = list(session.say("initial"))
    session.close()
    assert seen == ["initial", "append once", chat_busy.CONTINUE]
    assert [event.kind for event in events].count("done") == 1


@pytest.mark.parametrize("failure", ["at capacity", "pipe closed"])
def test_dsh_started_and_unsent_followups_are_distinct(tree, failure):
    seen = []

    def answer(text, images, **kw):
        seen.append(text)
        if text == "initial":
            assert session.steer("append once")
        if text == "append once":
            kw["on_update"]({"sessionUpdate": "tool_call", "toolCallId": "1", "title": "write"})
            kw["on_update"]({"sessionUpdate": "tool_call_update", "toolCallId": "1", "status": "completed"})
            assert session.steer("later")
            raise RuntimeError(failure)
        kw["on_update"]({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "ok"}})
        return {"stopReason": "end_turn"}

    session = mock_dsh(tree, answer)
    with patch.object(chat_busy, "WAITS", (0,)):
        last = list(session.say("initial"))[-1]
    session.close()
    if failure == "at capacity":
        assert seen == ["initial", "append once", chat_busy.CONTINUE, "later"]
        assert last.kind == "done"
    else:
        assert last.kind == "error"
        assert last.meta["completion_unknown"] == ["append once"]
        assert last.meta["undelivered"] == ["later"]


@pytest.mark.parametrize("tail", [
    b'',
    b'data: {"type":"error","error":{"type":"overloaded_error"}}\n\n',
    b'data: {"type":"error"}\n\ndata: {"type":"message_stop"}\n\n',
    b'data: {"type":"message_stop"}\n\ndata: invalid\n\n',
])
def test_dsh_interrupted_stream_invalidates_whole_turn(tail):
    request = {}
    stream = deepseek_relay.Events("fixture", request)
    stream.feed(b'data: {"type":"message_start","message":{"usage":{"input_tokens":10,"output_tokens":1}}}\n\n')
    assert deepseek_relay.turn_tokens([request]) is None
    stream.feed(tail)
    stream.rest()
    assert deepseek_relay.turn_tokens([request, {"in": 20, "out": 7}]) is None


def test_dsh_incomplete_usage_survives_retry_before_output(tree):
    seen = []

    def answer(text, images, **kw):
        seen.append(text)
        requests = deepseek._relay._admit([("x-api-key", session._dsh_token)])
        if len(seen) == 1:
            requests.append({})
            raise RuntimeError("at capacity")
        requests.append({"in": 20, "out": 7})
        kw["on_update"]({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "ok"}})
        return {"stopReason": "end_turn"}

    session = mock_dsh(tree, answer)
    with patch.object(chat_busy, "WAITS", (0,)):
        last = list(session.say("initial"))[-1]
    session.close()
    assert last.kind == "done" and last.meta["tokens"]["in"] is None
    assert not session.usage


def test_dsh_isolated_turn_declines_steering_even_across_retry(tree):
    seen, accepted = [], []

    def answer(text, images, **kw):
        seen.append(text)
        accepted.append(session.steer("append once"))
        if len(seen) == 1:
            raise RuntimeError("at capacity")
        kw["on_update"]({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "ok"}})
        return {"stopReason": "end_turn"}

    session = mock_dsh(tree, answer)
    session.isolated = True
    with patch.object(chat_busy, "WAITS", (0,)):
        events = list(session.say("initial"))
    assert accepted == [False, False] and seen == ["initial", "initial"]
    assert events[-1].kind == "done"


@pytest.mark.parametrize("isolated", [True, False])
def test_dsh_unresumable_batch_reports_uncertain_completion(tree, isolated):
    seen = []

    def answer(text, images, **kw):
        seen.append(text)
        if len(seen) == 1:
            assert session.steer("append once")
        if len(seen) == 2:
            session.isolated = isolated
            session._lost = "missing"
            raise RuntimeError("at capacity")
        kw["on_update"]({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "ok"}})
        return {"stopReason": "end_turn"}

    session = mock_dsh(tree, answer)
    with patch.object(chat_busy, "WAITS", (0,)):
        events = list(session.say("initial"))
    session.close()
    assert seen == ["initial", "append once"]
    assert events[-1].kind == "error" and events[-1].meta["completion_unknown"] == ["append once"]
    assert not any(e.kind == "done" for e in events)


def test_dsh_prompt_stays_alive_while_relay_streams_silently_then_times_out_when_stalled():
    lines = queue.Queue()
    reader = Mock()
    reader.readline.side_effect = lambda *_: lines.get()
    client = deepseek_dsh.DshAcpClient(io.BytesIO(), reader, io.BytesIO())
    client.id = "s"
    clock = Mock()
    clock.monotonic.return_value = 0.0
    activity = {"at": 0.0}
    steps = iter([
        (200.0, 200.0, False),
        (500.0, 500.0, False),
        (750.0, 750.0, False),
        (900.0, 900.0, {"id": 1, "result": {"stopReason": "end_turn"}}),
    ])

    def poll(deadline, step):
        now, active_at, frame = next(steps)
        if now > deadline:
            raise TimeoutError("DeepSeek DSH ACP 응답 시간이 초과됐다")
        clock.monotonic.return_value = now
        activity["at"] = active_at
        return frame

    try:
        with patch.object(deepseek_dsh, "time", clock), patch.object(client, "_poll", poll):
            result = client.prompt("hi", last_activity=lambda: activity["at"], timeout=600.0)
        assert result["stopReason"] == "end_turn"

        # Once upstream streaming stops advancing, the turn still times out after `timeout` seconds.
        clock.monotonic.return_value = 0.0
        activity["at"] = 0.0
        stalled = iter([
            (300.0, 300.0),
            (600.0, 300.0),
            (901.0, 300.0),
        ])

        def poll_stalled(deadline, step):
            now, active_at = next(stalled)
            if now > deadline:
                raise TimeoutError("DeepSeek DSH ACP 응답 시간이 초과됐다")
            clock.monotonic.return_value = now
            activity["at"] = active_at
            return False

        with patch.object(deepseek_dsh, "time", clock), patch.object(client, "_poll", poll_stalled):
            with pytest.raises(TimeoutError, match="DeepSeek DSH ACP 응답 시간이 초과됐다"):
                client.prompt("hi", last_activity=lambda: activity["at"], timeout=600.0)

        # Cancellation must not be defeated by ongoing relay activity.
        cancel = threading.Event()
        cancel.set()
        clock.monotonic.return_value = 100.0
        seen_deadlines = []

        def poll_cancelled(deadline, step):
            seen_deadlines.append(deadline)
            raise TimeoutError("DeepSeek DSH ACP 응답 시간이 초과됐다")

        with patch.object(deepseek_dsh, "time", clock), patch.object(client, "_poll", poll_cancelled):
            with pytest.raises(TimeoutError):
                client.prompt("hi", cancel_event=cancel, last_activity=lambda: 100.0, timeout=600.0)
        assert seen_deadlines == [103.0]
    finally:
        lines.put(b"")
        client.abort()


def test_relay_tracks_stream_activity_for_dsh_turn_and_ignores_pings(tree, upstream):
    seen = []
    events = deepseek_relay.Events("sk-fixture", {}, on_activity=lambda: seen.append(1))
    events.feed(b'event: ping\ndata: {"type":"ping"}\n\n')
    events.feed(b'event: error\ndata: {"type":"error","error":{"type":"overloaded_error"}}\n\n')
    assert seen == []
    events.feed(b'data: {"type":"content_block_delta","delta":{"type":"thinking_delta","thinking":"step"}}\n\n')
    assert len(seen) == 1

    relay = deepseek.Relay(upstream[0], tree.parent / ".env")
    observed = []

    def answer(text, images, **kw):
        last_activity = kw["last_activity"]
        assert last_activity() == 0.0
        status, _, _ = sent(relay.url, {"x-api-key": session._dsh_token}, "/v1/messages?usage=stream")
        assert status == 200
        observed.append(last_activity())
        assert observed[-1] > 0.0
        kw["on_update"]({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "ok"}})
        return {"stopReason": "end_turn"}

    session = mock_dsh(tree, answer)
    try:
        with patch.object(deepseek, "_relay", relay):
            out = list(session.say("hi"))
        assert out[-1].kind == "done" and len(observed) == 1
    finally:
        session.close()
        relay.close()


def test_deepseek_uses_shared_job_prefix_and_guard_intercepts_shell_tools():
    from agent import session_names

    assert chat_deepseek.JOB_PREFIX == session_names.JOB_PREFIX
    guard_mjs = (Path(__file__).parent / "agent" / "deepseek_guard.mjs").as_uri()
    script = f"""
import {{ interceptShellTools }} from {json.dumps(guard_mjs)};
const handlers = {{}};
const ctx = {{ on: (ev, fn) => {{ handlers[ev] = fn; }} }};
const verdicts = {{
  'gpu-cmd': {{ hookSpecificOutput: {{ updatedInput: {{ command: 'wrapped-gpu' }}, additionalContext: 'Load now: ok' }} }},
  'deny-cmd': {{ hookSpecificOutput: {{ permissionDecision: 'deny', permissionDecisionReason: 'blocked gpu' }} }},
}};
interceptShellTools(ctx, process.cwd(), async (_tool, cmd) => verdicts[cmd] || null);
const r1 = await handlers['tools/execute'](
  {{ name: 'pwsh', arguments: {{ command: 'gpu-cmd' }} }},
  async () => ({{ content: [{{ type: 'text', text: 'out' }}] }})
);
const r2 = await handlers['tools/execute'](
  {{ name: 'pwsh', arguments: {{ command: 'deny-cmd' }} }},
  async () => {{ throw new Error('must not run'); }}
);
const r3 = await handlers['tools/execute'](
  {{ name: 'read', arguments: {{ command: 'gpu-cmd' }} }},
  async () => ({{ content: [{{ type: 'text', text: 'plain' }}] }})
);
console.log(JSON.stringify({{ r1, r2, r3 }}));
"""
    done = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True, timeout=15)
    assert done.returncode == 0, done.stderr
    data = json.loads(done.stdout)
    assert "Load now: ok" in data["r1"]["content"][-1]["text"]
    assert data["r2"]["isError"] is True and "blocked gpu" in data["r2"]["error"]["message"]
    assert data["r3"]["content"][0]["text"] == "plain"


def test_agy_bypass_guard_rewrites_gpu_command_and_preserves_managed_mode():
    import agy_guard

    with patch.dict("os.environ", {"WIKI_AGY_BYPASS_GUARD": "1"}, clear=False):
        with patch.object(agy_guard.subprocess, "run") as run_mock:
            run_mock.return_value = subprocess.CompletedProcess(
                ["py"], 0, stdout=json.dumps({
                    "hookSpecificOutput": {
                        "updatedInput": {"command": "python gpu_run.py --hold ..."},
                        "additionalContext": "Load now: CPU 10%",
                    }
                }), stderr=""
            )
            res = agy_guard._bypass_verdict({
                "toolCall": {"name": "run_command", "args": {"CommandLine": "python train.py"}},
                "cwd": str(Path(__file__).parent),
            })
            assert res == {"decision": "allow", "overwrite": {"CommandLine": "python gpu_run.py --hold ..."}}
            assert "--host" in run_mock.call_args.args[0] and "agy" in run_mock.call_args.args[0]
