"""Workspace wiring and process-bound grants for Antigravity's native hooks."""

from __future__ import annotations

import base64
import hashlib
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from typing import Callable
import uuid

from common import question_list

from . import antigravity_commands, antigravity_edits, read_tools
from .chat_events import Event

PROFILE = "wiki-agent-managed-v1"
FILE = ".agents/hooks.json"
POLICY = "WIKI_AGY_POLICY"
DIGEST = "WIKI_AGY_POLICY_SHA256"
GUARD = Path(__file__).resolve().parents[1] / "agy_guard.py"
READ_GRANTS = {"repo_read": "Read", "repo_read_audio": "Read", "repo_read_image": "Read", "repo_glob": "Glob", "repo_grep": "Grep", "pr_diff": "Read"}
WEB_GRANTS = {"web_search": ("WebSearch", "query"), "web_fetch": ("WebFetch", "url")}
WEB_SPECS = [{"name": name, "description": description, "inputSchema": {
    "type": "object", "properties": {argument: {"type": "string", "minLength": 1, "maxLength": 4096}},
    "required": [argument], "additionalProperties": False}}
    for name, argument, description in (
        ("web_search", "query", "Search the public web anonymously. Returns titles, HTTPS URLs and snippets."),
        ("web_fetch", "url", "Read one explicit public HTTPS URL. Returns its final URL and bounded readable content."))]
ASK_SPEC = {
    "name": "ask_user",
    "description": "Ask the person one or more structured questions and wait for their answers.",
    "inputSchema": {
        "type": "object",
        "properties": {
            "questions": {
                "type": "array",
                "minItems": 1,
                "maxItems": 8,
                "items": {
                    "type": "object",
                    "properties": {
                        "question": {"type": "string", "minLength": 1},
                        "header": {"type": "string"},
                        "multiSelect": {"type": "boolean"},
                        "options": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "label": {"type": "string"},
                                    "description": {"type": "string"},
                                },
                                "required": ["label"],
                            },
                        },
                    },
                    "required": ["question"],
                },
            },
        },
        "required": ["questions"],
        "additionalProperties": False,
    },
}


def _peer_pid(peer: tuple[str, int], port: int) -> int:
    """Resolve the client side of this loopback connection through Windows, not an HTTP field."""
    if os.name != "nt" or peer[0] != "127.0.0.1":
        raise ValueError("Windows loopback process identity is unavailable")
    import ctypes as c
    from ctypes import wintypes as w
    table = c.WinDLL("iphlpapi").GetExtendedTcpTable
    table.argtypes = [c.c_void_p, c.POINTER(w.DWORD), w.BOOL, w.ULONG, c.c_int, w.ULONG]
    table.restype = w.DWORD
    size = w.DWORD()
    if table(None, c.byref(size), False, socket.AF_INET, 5, 0) != 122:
        raise ValueError("TCP process table is unavailable")
    for _ in range(4):
        if not 4 <= size.value <= 16_000_000:
            break
        buffer = c.create_string_buffer(size.value)
        result = table(buffer, c.byref(size), False, socket.AF_INET, 5, 0)
        if result == 122:
            continue
        if result:
            break
        count, = struct.unpack_from("=I", buffer)
        if 4 + count * 24 > len(buffer):
            break
        loopback, = struct.unpack("=I", socket.inet_aton("127.0.0.1"))
        owners = {pid for state, local, local_port, remote, remote_port, pid in
                  (struct.unpack_from("=6I", buffer, 4 + i * 24) for i in range(count))
                  if state == 5 and local == remote == loopback
                  and socket.ntohs(local_port & 0xffff) == peer[1]
                  and socket.ntohs(remote_port & 0xffff) == port}
        if len(owners) == 1:
            return owners.pop()
        break
    raise ValueError("TCP connection has no unique live process")


class _BoundProcess:
    """An owned handle prevents a reused PID from becoming the retired worker."""

    def __init__(self, pid: int, handle: int) -> None:
        if os.name != "nt":
            raise ValueError("Windows process binding is required")
        import ctypes as c
        from ctypes import wintypes as w
        self.api = c.WinDLL("kernel32", use_last_error=True)
        self.api.GetCurrentProcess.restype = w.HANDLE
        self.api.DuplicateHandle.argtypes = [w.HANDLE, w.HANDLE, w.HANDLE, c.POINTER(w.HANDLE),
                                           w.DWORD, w.BOOL, w.DWORD]
        self.api.GetProcessId.argtypes = [w.HANDLE]
        self.api.WaitForSingleObject.argtypes = [w.HANDLE, w.DWORD]
        self.api.CloseHandle.argtypes = [w.HANDLE]
        current, copy = self.api.GetCurrentProcess(), w.HANDLE()
        if not self.api.DuplicateHandle(current, handle, current, c.byref(copy), 0x101000, False, 0):
            raise c.WinError(c.get_last_error())
        self.handle, self.pid = copy.value, pid
        if self.api.GetProcessId(self.handle) != pid or not self.alive():
            self.close()
            raise ValueError("The bound process is not live")

    def alive(self) -> bool:
        return self.handle is not None and self.api.WaitForSingleObject(self.handle, 0) == 258

    def close(self) -> None:
        if self.handle is not None:
            self.api.CloseHandle(self.handle)
            self.handle = None


def configure(settings: dict, python: str) -> list[str]:
    command = f'"{Path(python).as_posix()}" "{GUARD.as_posix()}"'
    if any(c in python or c in str(GUARD) for c in ('"', "\n", "\r", "$", "`", "%", "!")):
        raise ValueError("Antigravity 훅 경로에 지원하지 않는 셸 문자가 있다")
    wanted = {"PreToolUse": [{"matcher": "*", "hooks": [
        {"type": "command", "command": command, "timeout": 10}]}]}
    if settings.get(PROFILE) == wanted:
        return []
    if PROFILE in settings:
        previous = settings[PROFILE]
        hooks = [h for group in previous.get("PreToolUse", []) for h in group.get("hooks", [])] \
            if isinstance(previous, dict) else []
        if (not hooks or set(previous) != {"PreToolUse"} or any(
                not (matched := re.fullmatch(r'"[^"]+" "([^"]+)"', str(h.get("command", ""))))
                or Path(matched[1]).resolve() != GUARD.resolve() for h in hooks)):
            raise ValueError("Antigravity 훅 이름이 다른 설정에서 쓰인다")
    settings[PROFILE] = wanted
    return ["Antigravity 관리 세션 PreToolUse 훅 설정"]


def checked(repo: Path) -> None:
    settings = json.loads((repo / FILE).read_text(encoding="utf-8"))
    expected: dict = {}
    configure(expected, sys.executable)
    if settings.get(PROFILE) != expected[PROFILE] or not GUARD.is_file():
        raise ValueError("Antigravity 필수 훅 배선을 확인할 수 없다 — 프로젝트 연결을 다시 확인하세요")


class Policy:
    """One worker owns this grant, endpoint and duplicated process handle."""

    def __init__(self, repo: Path, tools: str, write: bool, verification: Path | None,
                 evidence: dict[str, str] | None = None, *, bypass: bool = False,
                 web: dict[str, Callable] | None = None, report: Callable[[Event], None] | None = None,
                 runtime: Path | None = None, command_env: dict[str, str] | None = None,
                 results: list[str] | None = None, read_roots=(), local_reads=False, hub_root=None) -> None:
        self.repo = repo.resolve()
        private_temp = Path(os.environ["LOCALAPPDATA"]) / "Temp" if runtime is not None and os.name == "nt" else None
        self.folder = tempfile.TemporaryDirectory(prefix="wiki-agy-policy-", dir=private_temp, ignore_cleanup_errors=True)
        self.path = Path(self.folder.name) / "policy.json"
        self.server = "wiki_reads_" + uuid.uuid4().hex[:12]
        self.data = {"profile": PROFILE, "repo": str(self.repo), "tools": tools.split(",") if tools else [],
                     "write": write, "bypass": bool(write and bypass),
                     "verification": str(verification.resolve()) if verification else None,
                     "server": self.server, "evidence": evidence or {},
                     "local_reads": local_reads, "hub_root": str(hub_root) if hub_root else None,
                     "read_roots": [str(Path(p).resolve(strict=True)) for p in read_roots]}
        if runtime is not None:
            self.data["runtime"] = str(runtime.resolve(strict=True))
        content = json.dumps(self.data, ensure_ascii=False).encode("utf-8")
        self.path.write_bytes(content)
        self.env = {POLICY: str(self.path), DIGEST: hashlib.sha256(content).hexdigest(), "WIKI_AGENT_MANAGED": "1"}
        self._retired = threading.Event()
        self.listed = threading.Event()
        self.supervisor_error = ""
        self._lock = threading.RLock()
        self._process: _BoundProcess | None = None
        self._guards: dict[int, _BoundProcess] = {}
        self._http: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._token = secrets.token_urlsafe(32)
        self._web = dict(web or {})
        self._report = report
        self.last_activity = time.monotonic()
        self._command_env = dict(command_env or {})
        self._results = results
        self._approval = threading.Condition()
        self._prompt_slot = threading.Lock()
        self._waiting = None
        self._waiting_ask = None
        self._answer = None
        self._answers: list[str] | None = None

    def listen(self) -> dict:
        """Start before launch; requests stay denied until the admitted worker is bound."""
        with self._lock:
            if self._retired.is_set() or self._http is not None:
                raise ValueError("The executor is retired or already listening")
            loaded(self.env)
            self._callbacks_ready()
            held = self

            class Handler(BaseHTTPRequestHandler):
                def log_message(self, *_):
                    pass

                def setup(self):
                    self.request.settimeout(2)
                    super().setup()

                def do_POST(self):
                    try:
                        if (self.path not in ("/mcp", "/guard") or self.client_address[0] != "127.0.0.1"
                                or self.headers.get_all("Host") != [f"127.0.0.1:{self.server.server_port}"]
                                or any(k.lower() == "origin" or k.lower().startswith(("x-forwarded-", "cf-"))
                                       for k in self.headers)):
                            self.respond(403)
                            return
                        if self.path == "/mcp" and (len(self.headers.get_all("Authorization") or []) != 1
                                or not secrets.compare_digest(self.headers["Authorization"], "Bearer " + held._token)):
                            self.respond(403)
                            return
                        max_body = 4_000_000 if self.path == "/guard" else 100_000
                        lengths = self.headers.get_all("Content-Length") or []
                        if (len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,7}", lengths[0])
                                or not 0 < int(lengths[0]) <= max_body or "Transfer-Encoding" in self.headers
                                or (self.headers.get("Content-Type") or "").split(";")[0].lower() != "application/json"):
                            self.respond(400)
                            return
                        body = self.rfile.read(int(lengths[0]))
                        if len(body) != int(lengths[0]):
                            self.respond(400)
                            return
                        request = json.loads(body.decode("utf-8"))
                        if self.path == "/guard":
                            response = held.guard_decision(request, self.client_address, self.server.server_port)
                        else:
                            response = held.execute(request, self.client_address, self.server.server_port)
                        self.respond(202 if response is None else 200, response)
                    except Exception:
                        self.respond(403)

                def respond(self, status, response=None):
                    body = json.dumps(response, ensure_ascii=False).encode("utf-8") if response is not None else b""
                    try:
                        self.send_response(status)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                    except OSError:
                        pass

                def do_GET(self):
                    self.respond(404 if self.path.startswith("/.well-known/") else 405)

            server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            server.daemon_threads = True
            self._http = server
            self._thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05},
                                            name="agy-tool-executor", daemon=True)
            try:
                self._thread.start()
            except Exception:
                self._http = self._thread = None
                server.server_close()
                raise
            return {"type": "http", "name": self.server, "url": f"http://127.0.0.1:{server.server_port}/mcp",
                    "headers": [{"name": "Authorization", "value": "Bearer " + self._token}]}

    def bind(self, pid: int, handle: int) -> None:
        """Only the restricted launcher's admitted worker receives this process-specific grant."""
        with self._lock:
            if self._retired.is_set() or self._http is None or self._process is not None:
                raise ValueError("The executor cannot bind this worker")
            loaded(self.env)
            self._callbacks_ready()
            self._process = _BoundProcess(pid, handle)

    def bind_guard(self, pid: int, handle: int) -> None:
        with self._lock:
            if not self.bound or pid in self._guards:
                raise ValueError("Cannot bind the native guard to this worker")
            self._guards[pid] = _BoundProcess(pid, handle)

    def release_guard(self, pid: int) -> None:
        with self._lock:
            guard = self._guards.pop(pid, None)
            if guard is not None:
                guard.close()

    def guard_decision(self, event: dict, peer: tuple[str, int], port: int) -> bool:
        with self._lock:
            pid = _peer_pid(peer, port)
            guard = self._guards.get(pid)
            if not self.bound or guard is None or not guard.alive():
                raise ValueError("No live native guard owns this connection")
            try:
                if event.get("hookEventName") != "PreToolUse":
                    return False
                verdict = decision(event, loaded(self.env))["decision"]
                with self.path.with_name("decisions.jsonl").open("a", encoding="utf-8") as stream:
                    stream.write(json.dumps({"tool": (event.get("toolCall") or {}).get("name"),
                                             "decision": verdict, "guard_pid": pid,
                                             "worker_pid": self._process.pid}) + "\n")
                return verdict == "allow" and self.bound
            finally:
                self.release_guard(pid)

    def _callbacks_ready(self) -> None:
        if any(tool in self.data["tools"] and not callable(self._web.get(tool))
               for tool in ("WebSearch", "WebFetch")):
            raise ValueError("The role requires an app-owned web callback")

    def _grant(self, peer: tuple[str, int], port: int) -> dict:
        if (self._retired.is_set() or self._http is None or not self._thread.is_alive()
                or self._process is None or not self._process.alive()
                or _peer_pid(peer, port) != self._process.pid):
            raise ValueError("The executor grant is not live for this connection")
        return loaded(self.env)

    def execute(self, request: dict, peer: tuple[str, int], port: int) -> dict | None:
        with self._lock:
            data = self._grant(peer, port)
            if (not isinstance(request, dict) or request.get("jsonrpc") != "2.0"
                    or not isinstance(request.get("method"), str)
                    or ("id" in request and (type(request["id"]) not in (str, int)
                                             or len(str(request["id"])) > 128))):
                raise ValueError("Invalid executor request")
            self.last_activity = time.monotonic()
            if "id" not in request:
                if request["method"] not in {"notifications/initialized", "notifications/roots/list_changed", "notifications/cancelled"}:
                    raise ValueError("Unsupported executor notification")
                return None
            params = request.get("params") or {}
            if request["method"] == "tools/call" and isinstance(params, dict) and isinstance(params.get("arguments"), dict):
                raw_args = params["arguments"]
                if isinstance(raw_args.get("toolSummary"), str):
                    params = {**params, "arguments": {k: v for k, v in raw_args.items() if k != "toolSummary"}}
                    request = {**request, "params": params}
            tool_name = params.get("name") if request["method"] == "tools/call" and isinstance(params, dict) else None
            deferred = None
            if tool_name in antigravity_edits.granted(data):
                deferred = ("edit", data, tool_name, params.get("arguments"))
            elif tool_name == "repo_command" and antigravity_commands.granted(data):
                deferred = ("command", data, params.get("arguments"))
            elif tool_name == "ask_user" and "AskUserQuestion" in data["tools"]:
                deferred = ("ask", data, params.get("arguments"))
            elif tool_name in WEB_GRANTS and WEB_GRANTS[tool_name][0] in data["tools"]:
                deferred = ("web", request)
            else:
                response = read_response(request, data)
                if request["method"] == "tools/list" and "result" in response:
                    response["result"]["tools"] += [spec for spec in WEB_SPECS
                                                    if WEB_GRANTS[spec["name"]][0] in data["tools"]]
                    response["result"]["tools"] += [spec for spec in antigravity_edits.SPECS
                                                    if spec["name"] in antigravity_edits.granted(data)]
                    if antigravity_commands.granted(data):
                        response["result"]["tools"].append(antigravity_commands.SPEC)
                    if "AskUserQuestion" in data["tools"]:
                        response["result"]["tools"].append(ASK_SPEC)
                    self.listed.set()
                elif tool_name in READ_GRANTS and "result" in response:
                    blocks = (response["result"] or {}).get("content") or []
                    text = "\n".join(str(b.get("text") or "") for b in blocks
                                     if isinstance(b, dict) and b.get("type") == "text")
                    if self._results is not None:
                        self._results.append(text)
                    if self._report:
                        args = params.get("arguments") or {}
                        detail = args.get("path") or args.get("pattern") or args.get("text") or ""
                        brief = f"{READ_GRANTS[tool_name]} · {str(detail)[:90]}" if detail else READ_GRANTS[tool_name]
                        self._report(Event("tool", brief, {"tool": READ_GRANTS[tool_name]}))
        if deferred is not None:
            kind = deferred[0]
            if kind == "edit":
                response = self._edit_response(request["id"], deferred[1], deferred[2], deferred[3], peer, port)
            elif kind == "command":
                response = self._command_response(request["id"], deferred[1], deferred[2], peer, port)
            elif kind == "ask":
                response = self._ask_response(request["id"], deferred[1], deferred[2], peer, port)
            else:
                response = self._web_response(deferred[1], peer, port)
        with self._lock:
            if self.retired or self._process is None or not self._process.alive():
                raise ValueError("The executor grant ended during this request")
            self.last_activity = time.monotonic()
            return response

    @property
    def waiting(self):
        with self._approval:
            return self._waiting is not None

    def answer(self, key, allow, scope="once", answers: list[str] | None = None):
        with self._approval:
            if (self.retired or self._waiting is None or self._waiting != key or self._answer is not None
                    or self._process is None or not self._process.alive()):
                return False
            if self._waiting_ask is not None:
                needed = self._waiting_ask
                if allow and (not needed or len(answers or []) != needed or not all(str(a).strip() for a in (answers or []))):
                    raise ValueError(f"질문 {needed}개에 답이 하나씩 있어야 한다" if needed else "답할 질문이 없다 — 거절만 할 수 있다")
                self._answers = [str(a) for a in (answers or [])]
            elif scope != "once":
                raise ValueError("이 작업은 한 번만 승인할 수 있습니다")
            self._answer = bool(allow)
            self._approval.notify_all()
            return True

    def _command_response(self, rid, data, args, peer, port):
        def permit(action=None):
            with self._approval:
                self._grant(peer, port)
                if action is not None:
                    action()

        try:
            command, cwd, timeout = antigravity_commands.prepare(data, args)
            key = uuid.uuid4().hex
            meta = {"id": key, "tool": "Bash", "input": {"command": command, "cwd": str(cwd)}, "session": False}
            text = f"Bash · $ {command.strip()[:160]}"
            with self._prompt_slot, self._approval:
                self._grant(peer, port)
                if data["write"] or data["verification"]:
                    if self._report is None:
                        raise ValueError("명령 작업을 표시할 승인 화면이 없습니다")
                    self._approve_change(data, text, meta, peer, port, "명령 실행을 거절했습니다")
            if self._report:
                self._report(Event("tool", text, {"tool": "Bash"}))
            item_id = uuid.uuid4().hex

            def on_output(chunk: str):
                self.last_activity = time.monotonic()
                if self._report:
                    self._report(Event("tool", chunk[:4000], {"tool": "commandExecution", "item_id": item_id}))

            code, output = antigravity_commands.run(
                data, command, cwd, timeout, extra_env=self._command_env, permit=permit, on_output=on_output)
            permit()
            body = f"exit_code: {code}\n{output}" if output else f"exit_code: {code}"
            if self._results is not None:
                self._results.append(body)
            return {"jsonrpc": "2.0", "id": rid, "result": {
                "content": [{"type": "text", "text": body}], "isError": code != 0}}
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            reason = str(exc) if isinstance(exc, ValueError) else "명령 실행 또는 권한 검증에 실패했습니다"
            return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32000, "message": reason}}

    def _ask_response(self, rid, data, args, peer, port):
        try:
            if not isinstance(args, dict) or set(args) != {"questions"}:
                raise ValueError("질문 형식이 올바르지 않습니다")
            questions = question_list(args.get("questions"), "question")
            if not questions:
                raise ValueError("유효한 질문 목록이 없습니다")
            key = uuid.uuid4().hex
            meta = {"id": key, "tool": "AskUserQuestion", "input": {"questions": questions}, "session": False}
            text = " · ".join(str(q.get("question") or "") for q in questions)[:300]
            with self._prompt_slot, self._approval:
                self._grant(peer, port)
                if self._report is None:
                    raise ValueError("질문을 표시할 화면이 없습니다")
                self._waiting, self._waiting_ask, self._answer, self._answers = key, len(questions), None, None
                try:
                    self._report(Event("approval", text, meta))
                    while self._answer is None:
                        self._approval.wait(timeout=1)
                        self._grant(peer, port)
                    allowed, given = bool(self._answer), list(self._answers or [])
                finally:
                    self._waiting = self._waiting_ask = self._answer = self._answers = None
            if not allowed:
                return {"jsonrpc": "2.0", "id": rid, "result": {
                    "content": [{"type": "text", "text": "The person declined this."}], "isError": True}}
            paired = {q["question"]: a for q, a in zip(questions, given)}
            return {"jsonrpc": "2.0", "id": rid, "result": {
                "content": [{"type": "text", "text": json.dumps({"answers": paired}, ensure_ascii=False)}],
                "isError": False}}
        except (OSError, ValueError, RuntimeError) as exc:
            reason = str(exc) if isinstance(exc, ValueError) else "질문 처리 중 오류가 발생했습니다"
            return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32000, "message": reason}}

    def _approve_change(self, data, text, meta, peer, port, declined):
        if data["verification"] or data["bypass"]:
            self._report(Event("approval", text, {**meta, "answer": "allow",
                               "by": "verification" if data["verification"] else "session"}))
        else:
            self._waiting, self._waiting_ask, self._answer, self._answers = meta["id"], None, None, None
            try:
                self._report(Event("approval", text, meta))
                while self._answer is None:
                    self._approval.wait(timeout=1)
                    self._grant(peer, port)
                if not self._answer:
                    raise ValueError(declined)
            finally:
                self._waiting = self._waiting_ask = self._answer = self._answers = None

    def _edit_response(self, rid, data, name, args, peer, port):
        @contextmanager
        def permit():
            with self._approval:
                self._grant(peer, port)
                yield

        try:
            change = antigravity_edits.Change(data, name, args)
            tool = antigravity_edits.GRANTS[name]
            key = uuid.uuid4().hex
            meta = {"id": key, "tool": tool, "input": {**args, "file_path": str(change.path)}, "session": False}
            text = f"{tool} · {change.path}"
            with self._prompt_slot, self._approval:
                self._grant(peer, port)
                if self._report is None:
                    raise ValueError("파일 작업을 표시할 승인 화면이 없습니다")
                self._approve_change(data, text, meta, peer, port, "파일 변경을 거절했습니다")
            change.commit(permit)
            self._report(Event("tool", text, {"tool": tool}))
            return {"jsonrpc": "2.0", "id": rid, "result": {
                "content": [{"type": "text", "text": "파일을 변경했습니다"}], "isError": False}}
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            reason = str(exc) if isinstance(exc, ValueError) else "파일 또는 실행 권한이 변경되었습니다"
            return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32000, "message": reason}}

    def _web_response(self, request: dict, peer: tuple[str, int], port: int) -> dict:
        tool, argument = WEB_GRANTS[request["params"]["name"]]

        def permit():
            with self._lock:
                self._grant(peer, port)

        try:
            args = request["params"].get("arguments")
            if (not isinstance(args, dict) or set(args) != {argument} or not isinstance(args[argument], str)
                    or not args[argument].strip() or len(args[argument]) > 4096):
                raise ValueError("Invalid web arguments")
            permit()
            value = self._web[tool](args[argument], permit=permit)
            permit()
            text = json.dumps(value, ensure_ascii=False)
            if len(text) > 60_000:
                raise ValueError("Web result exceeds its output limit")
            if self._results is not None:
                self._results.append(text)
            if self._report:
                self._report(Event("tool", "웹 작업 완료", {"tool": tool, "web_success": True}))
            return {"jsonrpc": "2.0", "id": request["id"], "result": {
                "content": [{"type": "text", "text": text}], "isError": False}}
        except Exception as exc:
            reason = getattr(exc, "reason", "failed")
            reason = reason if isinstance(reason, str) and re.fullmatch(r"[a-z0-9_]{1,48}", reason) else "failed"
            if self._report:
                self._report(Event("tool", f"웹 작업 실패: {reason}", {"tool": tool, "error": True, "web_success": False}))
            return {"jsonrpc": "2.0", "id": request["id"],
                    "error": {"code": -32000, "message": f"웹 작업 실패: {reason}"}}

    @property
    def bound(self) -> bool:
        with self._lock:
            return not self.retired and self._process is not None and self._process.alive()

    @property
    def retired(self) -> bool:
        return self._retired.is_set()

    def retire(self) -> None:
        with self._approval:
            self._retired.set()
            self._waiting = self._waiting_ask = self._answer = self._answers = None
            self._approval.notify_all()
        try:
            self.path.unlink(missing_ok=True)
        except OSError:
            pass  # The live executor still refuses the retired grant; closing must also reach the owned process.

    def close(self) -> None:
        self.retire()
        with self._lock:
            for pid in list(self._guards):
                self.release_guard(pid)
            server, self._http = self._http, None
            thread, self._thread = self._thread, None
            proc, self._process = self._process, None
        if server is not None:
            server.shutdown()
            server.server_close()
            thread.join()
        if proc is not None:
            proc.close()
        self.folder.cleanup()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def loaded(env: dict) -> dict:
    content = Path(env[POLICY]).read_bytes()
    if len(content) > 100_000 or hashlib.sha256(content).hexdigest() != env[DIGEST]:
        raise ValueError("Antigravity 세션 정책이 없거나 바뀌었다")
    data = json.loads(content)
    if data.get("profile") != PROFILE:
        raise ValueError("Antigravity 세션 정책 버전이 다르다")
    return data


def read_response(request: dict, data: dict) -> dict:
    try:
        granted = {name for name, tool in READ_GRANTS.items() if tool in data["tools"]}
        method, params = request["method"], request.get("params") or {}
        if method == "initialize":
            version = params.get("protocolVersion")
            result = {"protocolVersion": version if version in {"2024-11-05", "2025-03-26", "2025-06-18"} else "2025-03-26",
                      "capabilities": {"tools": {}}, "serverInfo": {"name": data["server"], "version": "1"}}
        elif method == "tools/list":
            result = {"tools": [{k: v for k, v in spec.items() if k != "type"}
                                for spec in read_tools.SPECS if spec["name"] in granted]}
            if "repo_read_image" in granted:
                result["tools"].extend([read_tools.IMAGE_SPEC, read_tools.AUDIO_SPEC])
        elif method == "tools/call" and params.get("name") in granted:
            root = Path(data["repo"])
            roots = tuple(Path(p) for p in data.get("read_roots", ()))
            artifacts = Path(data["verification"]) if data["verification"] else None
            if params["name"] in ("repo_read_image", "repo_read_audio"):
                kind = params["name"].split("_")[-1]
                reader = read_tools.image if kind == "image" else read_tools.audio
                mime, image = reader(root, params.get("arguments"), data["evidence"],
                                               workspace=data["write"] or not (root / ".git").exists(),
                                               artifacts=artifacts, read_roots=roots, local_reads=data.get("local_reads", False), hub_root=data.get("hub_root"))
                name = Path(params["arguments"]["path"]).name
                result = {"content": [{"type": "text", "text": f"{kind.title()}: {name} ({mime}, {len(image)} bytes)"},
                                      {"type": kind, "data": base64.b64encode(image).decode("ascii"), "mimeType": mime}],
                          "isError": False}
            else:
                text = read_tools.call(root, params["name"], params.get("arguments"), data["evidence"],
                                       workspace=data["write"] or not (root / ".git").exists(),
                                       artifacts=artifacts, read_roots=roots, local_reads=data.get("local_reads", False), hub_root=data.get("hub_root"))
                result = {"content": [{"type": "text", "text": text}], "isError": False}
        else:
            return {"jsonrpc": "2.0", "id": request["id"],
                    "error": {"code": -32601, "message": "Unsupported executor method"}}
        return {"jsonrpc": "2.0", "id": request["id"], "result": result}
    except read_tools.ReadError as exc:
        return {"jsonrpc": "2.0", "id": request["id"],
                "error": {"code": -32602, "message": exc.message}}
    except Exception:
        return {"jsonrpc": "2.0", "id": request["id"],
                "error": {"code": -32602, "message": "관리 세션 읽기 정책 또는 도구 인수를 확인할 수 없다"}}


def decision(event: dict, data: dict) -> dict:
    denied = {"decision": "deny", "reason": "이 역할의 도구·작업 폴더 범위를 벗어났다"}
    repo = Path(data.get("runtime", data["repo"])).resolve()
    if Path(event.get("cwd") or "").resolve() != repo:
        return denied
    workspaces = event.get("workspacePaths")
    if not isinstance(workspaces, list) or [Path(p).resolve() for p in workspaces] != [repo]:
        return denied
    call = event.get("toolCall") or {}
    name, args = call.get("name"), call.get("args") or {}
    if not isinstance(args, dict):
        return denied
    tools = set(data["tools"])
    reads = ({name for name, tool in READ_GRANTS.items() if tool in tools}
             | {name for name, (tool, _) in WEB_GRANTS.items() if tool in tools}
             | antigravity_edits.granted(data)
             | ({"repo_command"} if antigravity_commands.granted(data) else set())
             | ({"ask_user"} if "AskUserQuestion" in tools else set()))
    native = f'mcp_{data["server"]}_'
    if ((name == "call_mcp_tool" and args.get("ServerName") == data["server"] and args.get("ToolName") in reads)
            or (isinstance(name, str) and name.startswith(native) and name[len(native):] in reads)):
        return {"decision": "allow"}
    # Every role executes through the app; permissive native settings confer no managed grant.
    return denied
