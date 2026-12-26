"""Find this checkout's settings and the current user's executables, nothing else.

Account quota reads the existing CLI credential file without changing it.
"""

import json
import hashlib
from collections import deque
from contextlib import contextmanager
from datetime import datetime
import os
from pathlib import Path
import queue
import re
import shutil
import subprocess
import threading
import time
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError

from common import codex_cli
from common.host import environment, unproxied
from common.process import background_options
from common.paths import DATA

ROOT = Path(__file__).resolve().parents[2]
SETTINGS = DATA / ".chat-local.json"


def settings():
    if not SETTINGS.exists():
        return {}
    data = json.loads(SETTINGS.read_text(encoding="utf-8"))
    if (not isinstance(data, dict) or set(data) - {"workspace", "model"}
            or any(not isinstance(v, str) for v in data.values())):
        raise ValueError(".chat-local.json의 값은 문자열이어야 합니다. 설치 명령을 다시 실행하세요.")
    return data


def cli_command(name):
    """Use the CLI on PATH as it is. A Windows npm shim does not go through cmd."""
    binary = shutil.which(name)
    if not binary:
        raise FileNotFoundError(f"{name}을 PATH에서 찾지 못했습니다. docs/chat-setup.md의 설치 절차를 확인하세요.")
    path = Path(binary)
    if path.suffix.lower() not in (".cmd", ".bat", ".ps1"):
        return [binary]
    # Read the real executable the shim points at, following the package
    # layout whether that ends at a js file or a native binary. When there are
    # several paths, as in `npm.cmd`, the last one is the entry point that
    # actually runs.
    found = re.findall(r"""node_modules[\\/][^"'\s%]+\.(?:js|cjs|mjs|exe)""",
                       path.read_text(encoding="utf-8", errors="replace"))
    target = path.parent / found[-1].replace("\\", "/") if found else None
    if target and target.is_file():
        if target.suffix.lower() == ".exe":
            return [str(target)]
        node = path.parent / "node.exe"
        node_binary = str(node) if node.is_file() else shutil.which("node")
        if node_binary:
            return [node_binary, str(target)]
    raise ValueError(f"{name} 실행 파일을 확인할 수 없습니다. 공식 CLI 설치 후 다시 시도하세요: {binary}")


def _server_command(audio_probe: bool) -> tuple[list[str], bool]:
    cli = cli_command("codex")
    command = [*cli, "app-server"]
    if audio_probe:
        # An inherited Orca hook can mistake probe completion for the parent turn ending.
        caps = codex_cli.capabilities(cli)
        return command + caps.disable("hooks", "features.hooks"), caps.cached
    return command, False


class CodexServer:
    """One `codex app-server`, spoken to a request at a time.

    Closing its stdin ends it before it answers, so the requests go down an
    open pipe and each reply is waited for by id. Used by the chat for the
    model list and by `setup_agents` for hook trust.
    """

    # 180, the owner's figure: an `app-server` refreshes its model list online before it answers `initialize`, and
    # on their PC that took 3 to 28 seconds (an Orca account home); 25 cut the model list and read hook trust as missing.
    def __init__(self, env=None, cwd=None, timeout=180, *, stopped=None, audio_probe=False):
        self.stopped = stopped
        self.audio_probe = audio_probe
        self.cwd = cwd
        if audio_probe:
            self.child_env = environment({**(env or {}), "WIKI_ASTRA_PROBE": "1"})
        else:
            self.child_env = unproxied({**os.environ, **(env or {})})
        self._start()
        self.deadline = time.monotonic() + timeout

    def _start(self):
        command, self.cached_caps = _server_command(self.audio_probe)
        with _servers_lock:   # registered as it starts: `end_servers` either lists it or was first and refuses it
            if _servers_closed or servers_retired():
                raise RuntimeError("서버가 꺼지는 중이라 Codex 를 띄우지 않는다")
            self.proc = subprocess.Popen(
                command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE if self.audio_probe else subprocess.DEVNULL,
                text=True, encoding="utf-8", errors="replace",
                env=self.child_env, cwd=self.cwd, **background_options(),  # plan 17
            )
            _servers.add(self)
        self.replies = queue.Queue()
        self.ids = 0
        if self.audio_probe:
            self.errors = deque(maxlen=20)
            self.error_reader = threading.Thread(target=self.errors.extend, args=(self.proc.stderr,), daemon=True)
            self.error_reader.start()

        def read(stream, replies):
            for line in stream:
                try:
                    replies.put(json.loads(line))
                except json.JSONDecodeError:
                    continue
            replies.put(None)

        self.reader = threading.Thread(target=read, args=(self.proc.stdout, self.replies), daemon=True)
        self.reader.start()

    def __enter__(self):
        params = {"clientInfo": {"name": "wiki", "version": "0.1.0"}}
        if self.audio_probe:
            params["capabilities"] = {"experimentalApi": True}
        for attempt in range(2):
            initialized = False
            try:
                self.request("initialize", params)
                initialized = True
                self._send('{"method":"initialized"}\n', "initialized")
                return self
            except BaseException as exc:
                self.__exit__()
                if (self.audio_probe and not initialized and isinstance(exc, RuntimeError)
                        and time.monotonic() < self.deadline and not _servers_closed and not servers_retired()
                        and not (self.stopped and self.stopped())
                        and (codex_cli.is_option_error(str(exc)) or codex_cli.is_option_error("".join(self.errors)))):
                    codex_cli.invalidate()
                    if self.cached_caps and attempt == 0:
                        self._start()
                        continue
                raise

    def request(self, method, params):
        self.ids += 1
        self._send(json.dumps({"id": self.ids, "method": method, "params": params}) + "\n", method)
        while True:
            message = self.receive(method)
            if method == "turn/start" and message.get("method") == "error":
                raise RuntimeError(str(message.get("params")))
            if message.get("id") == self.ids:
                if "error" in message:
                    raise RuntimeError(str(message["error"]))
                return message["result"]

    def receive(self, method):
        while not self.stopped or not self.stopped():
            left = self.deadline - time.monotonic()
            if left <= 0:
                raise RuntimeError(f"Codex 응답 시간 초과: {method}")
            try:
                message = self.replies.get(timeout=min(left, 0.2) if self.stopped else left)
            except queue.Empty:
                continue
            if message is None:
                raise RuntimeError(f"Codex 연결 종료: {method}")
            return message
        raise InterruptedError

    def _send(self, line, method):
        try:
            self.proc.stdin.write(line)
            self.proc.stdin.flush()
        except OSError as exc:   # a process `end_servers` killed before the write: the same end as one read
            raise RuntimeError(f"Codex 연결 종료: {method}") from exc

    def __exit__(self, *_exc):
        try:
            self.proc.stdin.close()
        except OSError:
            pass  # A failed startup may already have closed the peer's pipe.
        self.proc.terminate()
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=5)
        self.reader.join(timeout=1)
        self.proc.stdout.close()
        if self.audio_probe:
            self.error_reader.join(timeout=1)
            self.proc.stderr.close()
        with _servers_lock:
            _servers.discard(self)


# Every `CodexServer` alive, for the server going down (`end_servers`): one answering a routine read in the
# background may be minutes from its deadline, and on Windows its process outlives ours.
_servers: set = set()
_servers_lock = threading.Lock()
_servers_closed = False
# One per server lifespan, moved by `end_servers`. A thread pinned to one (`pin_servers`) starts no `app-server` in
# a later one: a background check the old lifespan began must not start Codex for a server that never asked.
_epoch = 0
_pinned = threading.local()


def server_epoch():
    return _epoch


def servers_retired():
    """This thread is pinned to a lifespan that has ended: what it finds is no answer for the current one."""

    return getattr(_pinned, "epoch", _epoch) != _epoch


@contextmanager
def pin_servers(epoch):
    """Within it, this thread starts `app-server`s only while the lifespan `epoch` names is the current one.
    Undone after: a thread run again later, or a test's inline one, is not kept to a lifespan gone."""

    before = getattr(_pinned, "epoch", None)
    _pinned.epoch = epoch
    try:
        yield
    finally:
        if before is None:
            del _pinned.epoch
        else:
            _pinned.epoch = before


def end_servers():
    """The server is going down: every `app-server` ends, its request with `Codex 연결 종료`, and none starts
    until `reopen_servers`, nor ever from a thread pinned to this lifespan."""

    global _servers_closed, _epoch
    with _servers_lock:
        _servers_closed, _epoch, live = True, _epoch + 1, list(_servers)
    for server in live:
        try:
            server.proc.kill()
        except OSError:
            pass   # already gone


def reopen_servers():
    global _servers_closed
    with _servers_lock:
        _servers_closed = False


def codex_usage(env=None, cwd=None) -> list[dict]:
    """Public account quota fields only, using the CLI's own login."""
    with CodexServer(env=env, cwd=cwd, timeout=12) as server:
        data = server.request("account/rateLimits/read", {})
    return quota_windows(data)


def quota_windows(data: dict) -> list[dict]:
    buckets = data.get("rateLimitsByLimitId") or {"codex": data.get("rateLimits") or {}}
    return [{"name": f"{name} · {key}", "used_percent": value.get("usedPercent"),
             "window_minutes": value.get("windowDurationMins"), "resets_at": value.get("resetsAt")}
            for name, bucket in buckets.items() for key in ("primary", "secondary")
            if isinstance(value := bucket.get(key), dict)]


_claude_usage_cache: dict = {}
_claude_usage_lock = threading.Lock()


def claude_usage(env=None) -> list[dict]:
    """Read quota with the selected CLI login; never refresh or rewrite credentials.

    Responses close in this call. Cache only public quota fields, keyed by a
    token digest, and cache failures too to avoid hammering a throttled endpoint.
    """
    env = {**os.environ, **(env or {})}
    token = env.get("CLAUDE_CODE_OAUTH_TOKEN", "")
    if not token:
        config = Path(env.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
        try:
            saved = json.loads((config / ".credentials.json").read_text(encoding="utf-8"))
            token = (saved.get("claudeAiOauth") or {}).get("accessToken", "")
        except (OSError, ValueError, AttributeError):
            pass
    if not token:
        raise RuntimeError("Claude 계정 로그인 사용량을 확인할 수 없다. Claude CLI 로그인을 확인하세요")
    key = hashlib.sha256(token.encode("utf-8")).hexdigest()
    with _claude_usage_lock:
        cached = _claude_usage_cache.get(key)
        if cached and time.monotonic() - cached["at"] < 300:
            if cached.get("error"):
                raise RuntimeError(cached["error"])
            return cached["quota"]
        try:
            request = Request("https://api.anthropic.com/api/oauth/usage", headers={
                "Authorization": f"Bearer {token}", "anthropic-beta": "oauth-2025-04-20",
                "Accept": "application/json", "User-Agent": "wiki-agent"})
            with urlopen(request, timeout=8) as response:
                quota = claude_quota(json.loads(response.read(100_000)))
            if not quota:
                raise ValueError("No quota windows")
        except (HTTPError, URLError, OSError, ValueError) as exc:
            status = exc.code if isinstance(exc, HTTPError) else None
            if isinstance(exc, HTTPError):
                exc.close()
            message = f"Claude 계정 사용량을 받지 못했다{f' (HTTP {status})' if status else ''}. 5분 후 다시 확인한다"
            _claude_usage_cache[key] = {"at": time.monotonic(), "error": message}
            raise RuntimeError(message) from None
        _claude_usage_cache[key] = {"at": time.monotonic(), "quota": quota}
        return quota


def claude_quota(data: dict) -> list[dict]:
    """OAuth utilization is already a percentage; SDK event utilization is a fraction."""
    rows = []
    for name in ("five_hour", "seven_day", "seven_day_opus", "seven_day_sonnet", "seven_day_oauth_apps"):
        value = data.get(name)
        if not isinstance(value, dict):
            continue
        used, reset = value.get("utilization"), value.get("resets_at")
        if not isinstance(used, (int, float)) or isinstance(used, bool) or not 0 <= used <= 100:
            continue
        if isinstance(reset, str):
            reset = datetime.fromisoformat(reset.replace("Z", "+00:00")).timestamp()
        rows.append({"name": name, "used_percent": used, "resets_at": reset})
    return rows
