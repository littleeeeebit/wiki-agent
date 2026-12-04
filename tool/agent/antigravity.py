"""Workspace wiring and process-bound grants for Antigravity's native hooks."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import sys
import tempfile
import uuid

from . import read_tools

PROFILE = "wiki-agent-managed-v1"
FILE = ".agents/hooks.json"
POLICY = "WIKI_AGY_POLICY"
DIGEST = "WIKI_AGY_POLICY_SHA256"
GUARD = Path(__file__).resolve().parents[1] / "agy_guard.py"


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
    """One process owns this file; another role never changes its grant."""

    def __init__(self, repo: Path, tools: str, write: bool, verification: Path | None,
                 evidence: dict[str, str] | None = None) -> None:
        self.repo = repo.resolve()
        self.folder = tempfile.TemporaryDirectory(prefix="wiki-agy-policy-", ignore_cleanup_errors=True)
        self.path = Path(self.folder.name) / "policy.json"
        self.server = "wiki_reads_" + uuid.uuid4().hex
        self.data = {"profile": PROFILE, "repo": str(self.repo), "tools": tools.split(",") if tools else [],
                     "write": write, "verification": str(verification.resolve()) if verification else None,
                     "server": self.server, "evidence": evidence or {}}
        content = json.dumps(self.data, ensure_ascii=False).encode("utf-8")
        self.path.write_bytes(content)
        self.env = {POLICY: str(self.path), DIGEST: hashlib.sha256(content).hexdigest()}

    def close(self) -> None:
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


def serve_reads(env: dict, incoming, outgoing) -> None:
    for line in incoming:
        request = json.loads(line)
        if "id" not in request:
            continue
        try:
            data = loaded(env)
            if not {"Read", "Glob", "Grep"} <= set(data["tools"]):
                raise ValueError("이 역할은 저장소 읽기 도구를 받지 않았다")
            method, params = request["method"], request.get("params") or {}
            if method == "initialize":
                result = {"protocolVersion": params.get("protocolVersion", "2024-11-05"),
                          "capabilities": {"tools": {}}, "serverInfo": {"name": data["server"], "version": "1"}}
            elif method == "tools/list":
                result = {"tools": [{k: v for k, v in spec.items() if k != "type"} for spec in read_tools.SPECS]}
            elif method == "tools/call":
                text = read_tools.call(Path(data["repo"]), params["name"], params.get("arguments"), data["evidence"])
                result = {"content": [{"type": "text", "text": text}], "isError": False}
            else:
                raise ValueError("지원하지 않는 읽기 요청이다")
            response = {"jsonrpc": "2.0", "id": request["id"], "result": result}
        except Exception:
            response = {"jsonrpc": "2.0", "id": request["id"],
                        "error": {"code": -32602, "message": "관리 세션 읽기 정책 또는 도구 인수를 확인할 수 없다"}}
        outgoing.write(json.dumps(response, ensure_ascii=False) + "\n")
        outgoing.flush()


def decision(event: dict, data: dict) -> dict:
    denied = {"decision": "deny", "reason": "이 역할의 도구·작업 폴더 범위를 벗어났다"}
    repo = Path(data["repo"]).resolve()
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
    reads = {s["name"] for s in read_tools.SPECS} if {"Read", "Glob", "Grep"} <= tools else set()
    native = f'mcp_{data["server"]}_'
    if ((name == "call_mcp_tool" and args.get("ServerName") == data["server"] and args.get("ToolName") in reads)
            or (isinstance(name, str) and name.startswith(native) and name[len(native):] in reads)):
        return {"decision": "auto_approve"}
    if name == "search_web" and "WebSearch" in tools:
        return {"decision": "force_ask"}
    # Native reads cannot replace the source-only server's tracked-file and secret checks.
    if not data["write"] and not data["verification"]:
        return denied
    if name in {"read_file", "write_file", "edit_file"}:
        path = args.get("Path")
        if not isinstance(path, str) or not path:
            return denied
        target = (repo / path).resolve()
        scope = Path(data["verification"]).resolve() if data["verification"] and name != "read_file" else repo
        if not target.is_relative_to(scope) or read_tools.private(target.relative_to(scope)):
            return denied
        if target == repo / FILE:
            return denied
        return {"decision": "allow" if name == "read_file" else "force_ask"}
    return denied
