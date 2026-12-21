"""Share a short-lived Codex audio capability check across the app and global hook."""

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time
import wave

from common.host import environment
from common.paths import DATA
from common.process import background_options
from common.settings import saved
from .chat_events import Event
from .chat_local import CodexServer

ASTRA = "codex:gpt-6.3-astra"
DEFAULTS = dict(enabled=True, mode="wait", fallback_model="", fallback_effort="high", max_codex_concurrent=1)
EMPTY = dict(status="unchecked", reason="", checked_at=0, expires_at=0, next_probe_at=0,
             probe_in_flight=False, watcher_pid=0)
UNSUPPORTED = re.compile(r"audio[ _-]?(?:inputs?)?.{0,40}(?:unsupported|not (?:supported|allowed))"
                         r"|(?:does not support|unsupported)[ _-]audio", re.I)


def _read(path, defaults):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return defaults.copy()
    return defaults | data if isinstance(data, dict) else defaults.copy()


def _lock(path):
    handle = path.open("a+b")
    handle.seek(0)
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except (PermissionError, BlockingIOError):
        handle.close()
        return None
    return handle  # Closing also releases the lock after a crash.


def _response(server):
    while True:
        event = server.receive("turn/completed")
        method, params = event.get("method"), event.get("params") or {}
        if method == "error" or event.get("error"):
            raise RuntimeError(str(event.get("error") or params.get("error") or params))
        if method == "turn/completed":
            turn = params.get("turn") or {}
            if turn.get("error") or turn.get("status") != "completed":
                raise RuntimeError(str(turn.get("error") or turn.get("status")))
            return
        if method == "item/agentMessage/delta" and params.get("delta"):
            return


def _probe(stopped):
    model = ASTRA.removeprefix("codex:")
    cwd = tempfile.gettempdir()
    with tempfile.TemporaryDirectory() as temp:
        path = Path(temp) / "silence.wav"
        with wave.open(str(path), "wb") as audio:
            audio.setparams((1, 2, 16000, 1600, "NONE", "NONE"))
            audio.writeframes(bytes(3200))
        # Leave room for one retry inside the host's 45 second hook deadline.
        with CodexServer(cwd=cwd, timeout=17, stopped=stopped, audio_probe=True) as server:
            result = server.request("thread/start", dict(model=model, ephemeral=True, cwd=cwd,
                                                         sandbox="read-only", approvalPolicy="never"))
            started = server.request("turn/start", dict(threadId=result["thread"]["id"], model=model, effort="low",
                                                        input=[dict(type="localAudio", path=str(path)),
                                                               dict(type="text", text="Reply with exactly: ok")]))
            if error := started["turn"].get("error"):
                raise RuntimeError(str(error))
            _response(server)


def _check(stopped):
    for attempt in range(2):
        try:
            _probe(stopped)
            return "healthy", ""
        except (RuntimeError, OSError, ValueError, KeyError, TypeError) as exc:
            if stopped():
                raise InterruptedError from exc
            if UNSUPPORTED.search(str(exc)):
                return "degraded_luna", "Audio input is not supported"
            if attempt:
                return "degraded_unverified", f"오디오 검사 실패 ({type(exc).__name__})"
            for _ in range(15):
                if stopped():
                    raise InterruptedError
                time.sleep(0.2)


def cliff(effort, tokens):
    out, reasoning = tokens.get("out"), tokens.get("reasoning")
    return (effort in ("high", "xhigh", "max", "ultra") and isinstance(out, int) and out >= 500
            and isinstance(reasoning, int) and (reasoning <= 20 or reasoning / out < 0.08))


class AstraGuard:
    model = ASTRA
    catalog = None

    def __init__(self, home=DATA):
        self.home = home
        self.state = home / "astra-guard.json"
        self.config = home / "astra-guard-settings.json"
        self._slots = threading.Lock()
        self._active = 0

    def settings(self):
        return _read(self.config, DEFAULTS)

    def save(self, values):
        saved(self.config, values)
        return self.settings()

    def status(self):
        return _read(self.state, EMPTY)

    def recheck(self):
        # Invalidate before returning the completed turn. Concurrent turns join the same check.
        lock = _lock(self.home / "astra-guard.lock")
        if lock is None:
            return
        with lock:
            saved(self.state, {"expires_at": 0})
        threading.Thread(target=self.ensure_ready, daemon=True).start()

    def _watcher(self, state):
        if not self.settings()["enabled"]:
            return 0
        # A new child has a brief interval before taking its lifetime lock.
        if state["watcher_pid"] and time.time() - state.get("watcher_started", 0) < 10:
            return state["watcher_pid"]
        lock = _lock(self.home / "astra-guard-watch.lock")
        if lock is None:
            return state["watcher_pid"]
        lock.close()
        script = Path(__file__).resolve().parents[1] / "astra_guard_hook.py"
        child = subprocess.Popen([sys.executable, str(script), "--watch"], cwd=script.parent,
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 env=environment({"WIKI_DATA_HOME": str(self.home)}), **background_options())
        state["watcher_started"] = time.time()
        return child.pid

    def ensure_ready(self, halt=None, *, force=False):
        stopped = halt.is_set if isinstance(halt, threading.Event) else halt or (lambda: False)
        initial = self.status()
        if not force and self.fresh(initial):
            return initial
        self.home.mkdir(parents=True, exist_ok=True)
        before = initial["checked_at"]
        while not stopped():
            lock = _lock(self.home / "astra-guard.lock")
            if lock is not None:
                with lock:
                    state = self.status()
                    if state["probe_in_flight"] or (force and state["checked_at"] == before) or self._due(state):
                        state = self._refresh(state, stopped)
                    if state["status"] != "healthy":
                        pid = self._watcher(state)
                        if pid != state["watcher_pid"]:
                            state["watcher_pid"] = pid
                            saved(self.state, state)
                    return state
            time.sleep(0.1)
        raise InterruptedError

    def fresh(self, state):
        return state["status"] == "healthy" and not state["probe_in_flight"] and not self._due(state)

    @staticmethod
    def _due(state):
        if state["status"] == "healthy":
            return not state["checked_at"] <= time.time() < min(state["expires_at"], state["checked_at"] + 300)
        return time.time() >= state["next_probe_at"]

    def _refresh(self, state, stopped):
        saved(self.state, {"probe_in_flight": True, "expires_at": 0})
        try:
            status, reason = _check(stopped)
        except InterruptedError:
            saved(self.state, {"probe_in_flight": False})
            raise
        now = time.time()
        healthy = status == "healthy"
        state.update(status=status, reason=reason, checked_at=now, probe_in_flight=False,
                     expires_at=now + 300 if healthy else 0, next_probe_at=0 if healthy else now + 180)
        if healthy:
            state["watcher_pid"] = 0
        saved(self.state, state)
        return state

    def watch(self):
        self.home.mkdir(parents=True, exist_ok=True)
        lock = _lock(self.home / "astra-guard-watch.lock")
        if lock is None:
            return
        with lock:
            misses = 0
            while self.settings()["enabled"]:
                state = self.status()
                if state["status"] == "unchecked" and misses < 3:
                    misses += 1
                    time.sleep(0.2)
                    continue
                misses = 0
                if not state["status"].startswith("degraded_"):
                    return
                if self._due(state):
                    self.ensure_ready()
                else:
                    time.sleep(min(1, max(0, state["next_probe_at"] - time.time())))

    def acquire(self, stopped):
        warned = False
        while not stopped():
            settings = self.settings()
            limit = settings["max_codex_concurrent"]
            with self._slots:
                if not settings["enabled"] or self._active < limit:
                    self._active += 1
                    return warned
            if not warned:
                yield Event("tool", f"Codex 동시 실행 한도({limit}개)에 도달해 대기한다.", {"tool": "astra_guard"})
                warned = True
            time.sleep(0.2)
        raise InterruptedError

    def release(self):
        with self._slots:
            self._active -= 1


guard = AstraGuard()
