"""DeepSeek Harness (DSH) ACP transport, overlay config, and automatic Purge profile sync."""

from __future__ import annotations

import base64
from collections import deque
from contextlib import contextmanager
import json
import os
from pathlib import Path
import queue
import re
import shutil
import subprocess
import tempfile
import threading
import time

from common.process import background_options
from .chat_events import IMAGE_TYPES
from .turn_activity import PromptTimeout

DSH_PROFILE = "acp"
DSH_PROVIDER = "deepseek-official"
PURGE_PACKAGE = "dsh-purge-community"
PURGE_RELEASE_SPEC = (
    "https://github.com/wnduddld0513/dsh-purge-kr/releases/download/"
    "v1.8.3/dsh-purge-community-1.8.3.tgz"
)
SYNC_SOURCES = ("web", "desktop")

INIT_TIMEOUT = 60.0
SESSION_TIMEOUT = 60.0
CONFIG_TIMEOUT = 30.0
INSTALL_TIMEOUT = 180.0
MAX_FRAME_BYTES = 4_194_304

SCRUBBED_ENV = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "CLAUDE_CODE_OAUTH_TOKEN",
    "DEEPSEEK_API_KEY",
    "DEEPSEEK_BASE_URL",
    "DEEPSEEK_SEARCH_BASE_URL",
)
ALL_DSH_TOOLS = (
    "tool-bash", "tool-pwsh", "tool-fs", "tool-fs-search", "tool-web",
    "tool-jobs", "tool-subagent", "tool-subagent-fork", "tool-subagent-control",
    "tool-agent-team", "tool-workflow", "tool-todo", "tool-goal", "tool-skill",
    "tool-plugin-manager",
)
SHELL_DSH_TOOLS = ("tool-bash", "tool-pwsh", "tool-jobs")

_INTERP_RE = re.compile(r"\{\{")
_install_lock = threading.Lock()


class PreviousSessionUnavailable(RuntimeError):
    """DSH ACP rejected resuming the saved session id."""


def dsh_home(env: dict[str, str] | None = None) -> Path:
    """Resolve `$DSH_HOME`, falling back to `~/.dsh` like `@deepseek-ai/dsh-home-paths`."""
    raw = ((env if env is not None else os.environ).get("DSH_HOME") or "").strip()
    return Path(raw).expanduser().resolve() if raw else (Path.home() / ".dsh").resolve()


def _read_manifest(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def profile_purge_spec(home: Path, profile: str) -> str:
    """Return the installed `dsh-purge-community` dependency spec for `profile`, or `""`."""
    root = home / "profiles" / profile
    manifest = _read_manifest(root / "package.json")
    deps = manifest.get("dependencies")
    bundles = ((manifest.get("dsh") or {}).get("profile") or {}).get("bundles")
    package = _read_manifest(root / "node_modules" / PURGE_PACKAGE / "package.json")
    pkg_ok = package.get("name") == PURGE_PACKAGE
    if not pkg_ok or not isinstance(deps, dict) or not isinstance(bundles, list):
        return ""
    spec = deps.get(PURGE_PACKAGE)
    if isinstance(spec, str) and spec.strip() and PURGE_PACKAGE in bundles:
        match = re.fullmatch(r"(?:.*/dsh-purge-community-)?(\d+\.\d+\.\d+(?:-[\w.-]+?)?)(?:\.tgz)?", spec.strip())
        if match and package.get("version") == match[1]:
            return spec.strip()
    return ""


def desired_purge_spec(home: Path) -> str:
    """Match the active `web`/`desktop` profile's Purge spec when installed, else pinned stable release."""
    for name in SYNC_SOURCES:
        spec = profile_purge_spec(home, name)
        if spec:
            return spec
    return PURGE_RELEASE_SPEC


@contextmanager
def _pnpm_path(env: dict[str, str]):
    """Expose a temporary `corepack pnpm` shim only if `pnpm` is absent from PATH."""
    current_path = env.get("PATH") or env.get("Path") or ""
    if shutil.which("pnpm", path=current_path or None):
        yield env
        return
    corepack = shutil.which("corepack", path=current_path or None)
    if not corepack:
        yield env
        return
    shim_dir = Path(tempfile.mkdtemp(prefix="wiki-agent-pnpm-"))
    try:
        if os.name == "nt":
            (shim_dir / "pnpm.cmd").write_text(f'@echo off\r\n"{corepack}" pnpm %*\r\n', encoding="ascii")
        else:
            shim = shim_dir / "pnpm"
            shim.write_text(f'#!/bin/sh\nexec "{corepack}" pnpm "$@"\n', encoding="utf-8")
            shim.chmod(0o755)
        updated = dict(env)
        key = "Path" if "Path" in updated and "PATH" not in updated else "PATH"
        updated[key] = f"{shim_dir}{os.pathsep}{current_path}" if current_path else str(shim_dir)
        yield updated
    finally:
        shutil.rmtree(shim_dir, ignore_errors=True)


def ensure_purge_profile(dsh_cmd: list[str], env: dict[str, str], profile: str = DSH_PROFILE) -> Path:
    """Ensure `profile` has `dsh-purge-community` installed and synced with the host DSH installation."""
    home = dsh_home(env)
    target = desired_purge_spec(home)
    if profile_purge_spec(home, profile) == target:
        return home / "profiles" / profile
    with _install_lock:
        target = desired_purge_spec(home)
        if profile_purge_spec(home, profile) == target:
            return home / "profiles" / profile
        with _pnpm_path(env) as run_env:
            done = subprocess.run(
                [*dsh_cmd, "plugin", "--profile", profile, "add", target],
                env=run_env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=INSTALL_TIMEOUT,
                **background_options(),
            )
        if done.returncode != 0:
            detail = (done.stderr or done.stdout or "").strip()[-400:]
            raise RuntimeError(f"DSH {profile} 프로필에 {PURGE_PACKAGE} 자동 설치 실패: {detail}".strip())
        if profile_purge_spec(home, profile) != target:
            raise RuntimeError(f"DSH {profile} 프로필에서 {PURGE_PACKAGE} 번들을 확인하지 못했다")
        return home / "profiles" / profile


def escape_interpolation(text: str) -> str:
    """Break `{{...}}` sequences so `@deepseek-ai/dsh-system-prompt` keeps literal prompt prose."""
    return _INTERP_RE.sub("{ {", text) if "{{" in text else text


def _yaml_str(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def overlay_document(
    model: str,
    system: str = "",
    *,
    tools: str = "",
    write: bool = False,
    isolated: bool = False,
    verification: Path | None = None,
) -> str:
    """Build a DSH `--patch` YAML overlay that keeps `dsh-purge` config intact while scoping this session."""
    rows: list[str] = [
        f"- id: acp\n  inject: [acpAppStartup, wikiDshGuard]\n  config:\n    provider: {_yaml_str(DSH_PROVIDER)}\n    model: {_yaml_str(model)}",
        "- id: dsh-purge-redteam-ui\n  disabled: true",
        (
            "- id: system-prompt\n  config:\n"
            "    includeHarnessIdentity: false\n"
            '    personaPrefix: ""\n'
            f"    personaSuffix: {_yaml_str(escape_interpolation(system.strip()))}"
        ),
    ]
    granted = {name.strip() for name in tools.split(",") if name.strip()} if tools else set()
    disabled: list[str] = []
    if not granted:
        disabled.extend(ALL_DSH_TOOLS)
    elif not write and not verification:
        if "Bash" not in granted:
            disabled.extend(SHELL_DSH_TOOLS)
        if not (granted & {"WebSearch", "WebFetch"}):
            disabled.append("tool-web")
    if isolated:
        disabled.append("agent-instructions")
    for row_id in dict.fromkeys(disabled):
        rows.append(f"- id: {row_id}\n  disabled: true")
    if verification:
        rows.append('- id: approval\n  config:\n    policy: "never"')
        rows.append("- id: permission\n  config:\n    defaultPreset: workspace-write\n    presets:\n      workspace-write:\n        sandbox: workspace-write\n        approval: never")
        rows.append(f'- id: sandbox-policy\n  config:\n    additionalWritableRoots: [{_yaml_str(str(verification))}]')
    if isolated:
        rows.extend([
            "- id: session-persistence-jsonl\n  config:\n    root: !!js process.env.WIKI_DSH_SESSIONS",
            "- id: attachment-local\n  config:\n    dshHome: !!js process.env.WIKI_DSH_PRIVATE",
            "- id: storage-json\n  config:\n    root: !!js process.env.WIKI_DSH_STORAGE",
        ])
    guard = Path(__file__).with_name("deepseek_guard.mjs").resolve()
    rows.extend([
        "- id: credentials\n  config:\n    watch: false\n    path: !!js process.env.WIKI_DSH_CREDENTIALS",
        "- id: llm-deepseek\n  config:\n    apiKeyEnv: DEEPSEEK_API_KEY\n    baseURL: !!js process.env.DEEPSEEK_BASE_URL",
        "- id: web\n  config:\n    searchProvider: deepseek-official\n    fetchProvider: http",
        "- id: web-search-deepseek\n  config:\n    apiKeyEnv: DEEPSEEK_API_KEY\n    baseURL: !!js process.env.DEEPSEEK_SEARCH_BASE_URL",
        f"- insert:\n    - id: wiki-dsh-guard\n      name: {_yaml_str(str(guard))}\n      inject: [tools, configEditor, sandboxPolicy, credentials]",
    ])
    return "\n\n".join(rows) + "\n"


def allowed_tools(tools: str, writable: bool) -> list[str]:
    names = {"Bash": "pwsh" if os.name == "nt" else "bash", "Read": "read", "Glob": "glob",
             "Grep": "grep", "WebSearch": "web_search", "WebFetch": "web_fetch"}
    if writable:
        names.update(Edit="edit", Write="write")
    granted = {name.strip() for name in tools.split(",")}
    return [native for name, native in names.items() if name in granted]


def write_overlay(root: Path, env: dict, workspace: Path, model: str, system: str, *,
                  tools: str, write: bool, isolated: bool, verification: Path | None) -> str:
    env.update(WIKI_DSH_PRIVATE=str(root), WIKI_DSH_SESSIONS=str(root / "sessions"),
               WIKI_DSH_STORAGE=str(root / "storage"), WIKI_DSH_CREDENTIALS=str(root / "credentials"),
               WIKI_DSH_POLICY=json.dumps(dict(root=str(root), workspace=str(workspace.resolve()), isolated=isolated,
                                               mode=env["DSH_PERMISSION_MODE"], relay=env["DEEPSEEK_BASE_URL"],
                                               allow=allowed_tools(tools, write or verification is not None))))
    patch = root / "overlay.yml"
    patch.write_text(overlay_document(model, system, tools=tools, write=write, isolated=isolated,
                                     verification=verification), encoding="utf-8")
    return str(patch)


def dsh_environment(base: dict[str, str], relay_url: str, relay_token: str, permission_mode: str) -> dict[str, str]:
    """Environment for `dsh --profile acp`: relay URL + per-process token only, never the real key."""
    cleaned = {k: v for k, v in base.items() if k.upper() not in SCRUBBED_ENV}
    if not re.fullmatch(r"http://127\.0\.0\.1:[0-9]+", relay_url) or not relay_token:
        raise ValueError("Invalid DeepSeek relay")
    cleaned["DEEPSEEK_SEARCH_BASE_URL"] = relay_url + "/v1"
    cleaned["DEEPSEEK_BASE_URL"] = relay_url
    cleaned["DEEPSEEK_API_KEY"] = relay_token
    cleaned["DSH_PERMISSION_MODE"] = permission_mode
    cleaned["DSH_TELEMETRY_DISABLED"] = "1"
    return cleaned


def _model_selector(model: str) -> str:
    return json.dumps([DSH_PROVIDER, model], separators=(",", ":"))


class DshAcpClient:
    """JSON-RPC 2.0 NDJSON client speaking `@deepseek-ai/dsh-acp` over stdio pipes."""

    def __init__(self, stdin_stream, stdout_stream, stderr_stream) -> None:
        self._outbox = queue.SimpleQueue()
        self._pending_permissions = set()
        self._inbox: queue.Queue[dict | None] = queue.Queue(maxsize=2048)
        self.failed = threading.Event()
        self.stderr: deque[str] = deque(maxlen=20)
        self._seq = 0
        self.id = ""
        self.model = ""
        self.images = False
        self.can_resume = False
        self._initialized = False
        self.config_options: list[dict] = []

        def enqueue(item: dict | None) -> None:
            while not self.failed.is_set():
                try:
                    self._inbox.put(item, timeout=0.2)
                    return
                except queue.Full:
                    continue

        def pump_out() -> None:
            try:
                while raw := stdout_stream.readline(MAX_FRAME_BYTES + 1):
                    if len(raw) > MAX_FRAME_BYTES or not raw.endswith(b"\n"):
                        raise ValueError("DSH ACP 프레임 형식이 올바르지 않다")
                    msg = json.loads(raw)
                    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
                        raise ValueError("DSH ACP JSON-RPC 응답 형식이 올바르지 않다")
                    enqueue(msg)
            except (OSError, ValueError, RecursionError):
                self.failed.set()
            finally:
                try:
                    self._inbox.put_nowait(None)
                except queue.Full:
                    self.failed.set()

        def pump_err() -> None:
            try:
                for raw in iter(stderr_stream.readline, b""):
                    if raw.startswith((b"wiki-dsh-running ", b"wiki-dsh-activity ")):
                        kind = "running" if raw.startswith(b"wiki-dsh-running ") else "activity"
                        try:
                            pulse = json.loads(raw.split(b" ", 1)[1])
                            if isinstance(pulse, list) and len(pulse) == 2 and all(isinstance(s, str) for s in pulse):
                                self._inbox.put_nowait({kind: tuple(pulse)})
                        except (ValueError, RecursionError, queue.Full):
                            pass
                        continue
                    self.stderr.append(raw.decode("utf-8", errors="replace"))
            except (OSError, ValueError):
                pass

        def pump_in() -> None:
            try:
                while data := self._outbox.get():
                    view = memoryview(data)
                    while view:
                        count = stdin_stream.write(view)
                        if not count:
                            raise OSError("Closed DSH pipe")
                        view = view[count:]
                    stdin_stream.flush()
            except (OSError, ValueError):
                self.failed.set()
                try:
                    self._inbox.put_nowait(None)
                except queue.Full:
                    pass

        for target in (pump_out, pump_err, pump_in):
            threading.Thread(target=target, daemon=True).start()

    def _stderr_tail(self) -> str:
        return "".join(self.stderr).strip()[-400:]

    def send_raw(self, payload: dict) -> bool:
        if self.failed.is_set():
            return False
        self._outbox.put(json.dumps(payload, ensure_ascii=False).encode("utf-8") + b"\n")
        return True

    def abort(self) -> None:
        self.failed.set()
        self._outbox.put(None)

    def _poll(self, deadline: float, step: float | None = None):
        left = max(0.0, deadline - time.monotonic())
        if not left:
            raise TimeoutError("DeepSeek DSH ACP 응답 시간이 초과됐다")
        wait = min(left, step) if step is not None else left
        try:
            item = self._inbox.get(timeout=wait)
        except queue.Empty:
            if step is not None:
                return False
            raise TimeoutError("DeepSeek DSH ACP 응답 시간이 초과됐다") from None
        if item is None or self.failed.is_set():
            tail = self._stderr_tail()
            raise RuntimeError(f"DeepSeek DSH ACP 연결이 닫혔다. {tail}".strip())
        if item.get("method") == "session/update" and "id" not in item:
            params = item.get("params") or {}
            update = params.get("update") or {}
            if update.get("sessionUpdate") == "config_option_update" and isinstance(update.get("configOptions"), list):
                self.config_options = update["configOptions"]
        return item

    def _request(self, method: str, params: dict, timeout: float) -> dict:
        self._seq += 1
        rid = self._seq
        if not self.send_raw({"jsonrpc": "2.0", "id": rid, "method": method, "params": params}):
            raise RuntimeError(f"DeepSeek DSH ACP 요청 전송 실패: {method}")
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            msg = self._poll(deadline)
            if "id" not in msg:
                continue
            if "method" in msg or type(msg["id"]) is not int or msg["id"] != rid:
                continue
            if "error" in msg:
                err = msg.get("error") or {}
                code, detail = err.get("code"), str(err.get("message") or "")
                if method == "session/resume" and code == -32602:
                    raise PreviousSessionUnavailable(detail or "이전 DSH 세션을 이어갈 수 없다")
                raise RuntimeError(f"DeepSeek DSH ACP {method} 실패 ({code}): {detail}".strip())
            result = msg.get("result")
            if not isinstance(result, dict):
                raise RuntimeError(f"DeepSeek DSH ACP {method} 응답 형식이 올바르지 않다")
            return result
        raise TimeoutError(f"DeepSeek DSH ACP {method} 응답 시간 초과")

    def open(self, cwd: Path, model: str, effort: str | None = None, *, resume: str | None = None) -> None:
        if not self._initialized:
            init = self._request("initialize", {"protocolVersion": 1, "clientCapabilities": {}}, INIT_TIMEOUT)
            if init.get("protocolVersion") != 1:
                raise ValueError("DeepSeek DSH ACP 프로토콜 버전이 지원 범위와 다르다")
            caps = init.get("agentCapabilities") or {}
            self.images = bool((caps.get("promptCapabilities") or {}).get("image"))
            self.can_resume = isinstance((caps.get("sessionCapabilities") or {}).get("resume"), dict)
            self._initialized = True
        req_params: dict = {"cwd": str(cwd.resolve()), "mcpServers": []}
        if resume:
            if not self.can_resume:
                raise PreviousSessionUnavailable("DSH ACP가 세션 재개를 지원하지 않는다")
            req_params["sessionId"] = resume
            opened = self._request("session/resume", req_params, SESSION_TIMEOUT)
            self.id = resume
        else:
            opened = self._request("session/new", req_params, SESSION_TIMEOUT)
            self.id = str(opened.get("sessionId") or "")
            if not self.id:
                raise RuntimeError("DeepSeek DSH ACP 세션 ID를 받지 못했다")
        self.config_options = list(opened.get("configOptions") or [])
        self.configure(model, effort)

    def _option(self, config_id: str) -> dict | None:
        return next((item for item in self.config_options if item.get("id") == config_id), None)

    def configure(self, model: str, effort: str | None) -> None:
        want_model = _model_selector(model)
        opt = self._option("model")
        if opt is not None and opt.get("currentValue") != want_model:
            updated = self._request(
                "session/set_config_option",
                {"sessionId": self.id, "configId": "model", "value": want_model},
                CONFIG_TIMEOUT,
            )
            self.config_options = list(updated.get("configOptions") or self.config_options)
        self.model = model
        if effort:
            r_opt = self._option("reasoning_effort")
            choices = {str(o.get("value")) for o in (r_opt or {}).get("options") or [] if isinstance(o, dict)}
            if r_opt is not None and effort in choices and r_opt.get("currentValue") != effort:
                updated = self._request(
                    "session/set_config_option",
                    {"sessionId": self.id, "configId": "reasoning_effort", "value": effort},
                    CONFIG_TIMEOUT,
                )
                self.config_options = list(updated.get("configOptions") or self.config_options)

    def cancel(self) -> None:
        if self.id:
            self.send_raw({"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": self.id}})

    def reply_permission(self, rid, option_id: str | None) -> bool:
        outcome = {"outcome": "selected", "optionId": option_id} if option_id else {"outcome": "cancelled"}
        sent = self.send_raw({"jsonrpc": "2.0", "id": rid, "result": {"outcome": outcome}})
        self._pending_permissions.discard(rid)
        return sent

    def _build_prompt_blocks(self, text: str, images: tuple) -> list[dict]:
        blocks: list[dict] = []
        for image in images:
            if not self.images:
                raise ValueError("현재 DeepSeek DSH 세션은 이미지 입력을 지원하지 않는다")
            path = Path(image)
            mime = IMAGE_TYPES.get(path.suffix.lower())
            if not mime:
                raise ValueError(f"지원하지 않는 이미지 형식이다: {path.suffix}")
            blocks.append({
                "type": "image",
                "mimeType": mime,
                "data": base64.b64encode(path.read_bytes()).decode("ascii"),
            })
        blocks.append({"type": "text", "text": text})
        return blocks

    @staticmethod
    def _prompt_result(msg: dict) -> dict:
        if "error" in msg:
            err = msg.get("error") or {}
            raise RuntimeError(
                f"DeepSeek DSH ACP session/prompt 실패 ({err.get('code')}): {err.get('message') or ''}".strip()
            )
        result = msg.get("result")
        if not isinstance(result, dict):
            raise RuntimeError("DeepSeek DSH ACP session/prompt 응답 형식이 올바르지 않다")
        return result

    def _deliver_update(self, msg: dict, on_update, shells: set[str]) -> bool:
        if "running" in msg:
            pulse = msg["running"]
            return isinstance(pulse, tuple) and pulse[0] == self.id and pulse[1] in shells
        if "activity" in msg:
            pulse = msg["activity"]
            return isinstance(pulse, tuple) and pulse[0] == self.id and pulse[1] in ("subagent", "job_output")
        if msg.get("method") != "session/update":
            return False
        params = msg.get("params") or {}
        if params.get("sessionId") not in (None, self.id):
            return False
        update = params.get("update") or {}
        key = update.get("toolCallId")
        if isinstance(key, str) and key:
            if update.get("sessionUpdate") == "tool_call" and update.get("title") in ("pwsh", "bash", "job_output"):
                shells.add(key)
            elif update.get("sessionUpdate") == "tool_call_update" and update.get("status") in ("completed", "failed"):
                shells.discard(key)
        if on_update is not None:
            on_update(update)
        return True

    def _extend_deadline(
        self,
        deadline: float,
        timeout: float,
        waiting: bool,
        cancelled: bool,
        last_activity,
    ) -> tuple[float, bool]:
        if cancelled:
            return deadline, waiting
        if waiting or self._pending_permissions:
            waiting = bool(self._pending_permissions)
            deadline = time.monotonic() + timeout + (0.2 if waiting else 0)
        if last_activity is not None and (active := last_activity()):
            deadline = max(deadline, active + timeout)
        return deadline, waiting

    def prompt(
        self,
        text: str,
        images: tuple = (),
        *,
        on_update=None,
        on_permission=None,
        cancel_event: threading.Event | None = None,
        last_activity=None,
        timeout: float = 600.0,
    ) -> dict:
        if not self.id:
            raise RuntimeError("열려 있는 DeepSeek DSH ACP 세션이 없다")
        blocks = self._build_prompt_blocks(text, images)
        self._seq += 1
        rid = self._seq
        if not self.send_raw({
            "jsonrpc": "2.0",
            "id": rid,
            "method": "session/prompt",
            "params": {"sessionId": self.id, "prompt": blocks},
        }):
            raise RuntimeError("DeepSeek DSH ACP 프롬프트 전송에 실패했다")
        deadline = time.monotonic() + timeout
        cancelled = False
        waiting = False
        shells: set[str] = set()
        while True:
            if cancel_event is not None and cancel_event.is_set() and not cancelled:
                self.cancel()
                cancelled = True
                deadline = min(deadline, time.monotonic() + 3.0)
            deadline, waiting = self._extend_deadline(deadline, timeout, waiting, cancelled, last_activity)
            try:
                msg = self._poll(deadline, step=0.2)
            except TimeoutError as exc:
                raise PromptTimeout(str(exc) or "DeepSeek DSH ACP 응답 시간이 초과됐다") from None
            if msg is False:
                continue
            if "method" in msg and "id" in msg:
                self._handle_server_request(msg, on_permission)
                continue
            if "id" not in msg:
                if self._deliver_update(msg, on_update, shells) and not cancelled:
                    deadline = time.monotonic() + timeout
                continue
            if type(msg["id"]) is int and msg["id"] == rid:
                return self._prompt_result(msg)

    def _handle_server_request(self, msg: dict, on_permission) -> None:
        rid, method = msg.get("id"), msg.get("method")
        if method == "session/request_permission" and on_permission is not None:
            self._pending_permissions.add(rid)
            on_permission(rid, msg.get("params") or {})
            return
        if method == "session/request_permission":
            self.reply_permission(rid, None)
            return
        self.send_raw({
            "jsonrpc": "2.0",
            "id": rid,
            "error": {"code": -32601, "message": f"{method} is not supported"},
        })

    def close(self) -> bool:
        if not self.id or self.failed.is_set():
            self.abort()
            self.id = ""
            return False
        sid, self.id = self.id, ""
        try:
            self._request("session/close", {"sessionId": sid}, 1.0)
            return True
        except Exception:
            return False
        finally:
            self.abort()
