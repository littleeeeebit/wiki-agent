"""Active repair time, scoped to the worker lane and the lifetime of one reply."""

import re
import shlex
import threading
import time
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from functools import wraps

import gpu_queue

from . import oneshot_slice

REASONS = frozenset({"gpu_queue", "gpu_job", "test", "runtime_lock", "provider_wait"})
MAX_IN_TURN_TEST_PAUSE_S = 45 * 60
_lock = threading.RLock()
_flush = None


@dataclass
class _State:
    started_at: float = 0.0
    reasons: list = field(default_factory=list)
    pending: list = field(default_factory=list)
    deadlines: set = field(default_factory=set)

    def tick(self):
        for deadline in self.deadlines:
            deadline._tick()


_states = {}


def _key(repo, lane):
    if repo.startswith("spec:"):
        _, repo, *sid = repo.split(":")
        lane = sid[0] if sid else lane
    return repo, oneshot_slice.lane() if lane is None else lane


def on_flush(hook):
    global _flush
    _flush = hook
    return hook


@contextmanager
def suspend(repo, reason, *, lane=None):
    if reason not in REASONS:
        raise ValueError(reason)
    key = _key(repo, lane)
    with _lock:
        state = _states.setdefault(key, _State())
        if not state.reasons:
            state.tick()
            state.started_at = time.time()
        state.reasons.append(reason)
    try:
        yield
    finally:
        with _lock:
            last = len(state.reasons) == 1
            if last:
                state.tick()
                state.pending.append((state.started_at, time.time()))
            state.reasons.remove(reason)
        # Never acquire the spec lock under the registry lock.
        if last and _flush:
            with suppress(Exception):
                _flush(*key)


def is_suspended(repo, lane=None):
    with _lock:
        state = _states.get(_key(repo, lane))
        return bool(state and state.reasons)


def _excluded(key, since, now, consume):
    with _lock:
        state = _states.get(key)
        if not state:
            return 0.0
        elapsed = sum(max(0.0, end - max(start, since)) for start, end in state.pending)
        if state.reasons:
            now = time.time() if now is None else now
            elapsed += max(0.0, now - max(state.started_at, since))
            if consume:
                state.started_at = now
        if consume:
            state.pending.clear()
            if not state.reasons and not state.deadlines:
                del _states[key]
        return elapsed


def active_excluded_s(repo, lane=None, now=None, *, since=0.0):
    return _excluded(_key(repo, lane), since, now, False)


def consume_excluded_s(repo, lane=None, *, since=0.0, now=None):
    return _excluded(_key(repo, lane), since, now, True)


@contextmanager
def launched(repo, *args, **kwargs):
    with suspend(repo, "gpu_queue"), gpu_queue.launched(*args, **kwargs) as holder, suspend(repo, "gpu_job"):
        yield holder


def server_test(fn):
    @wraps(fn)
    def checked(path, run, spec, *args, **kwargs):
        with suspend(spec["repo"], "test"):
            return fn(path, run, spec, *args, **kwargs)
    return checked


_RUNNERS = (
    ("pytest",), ("vitest",), ("jest",), ("py", "-m", "pytest"),
    *((p, "-m", runner) for p in ("python", "python3") for runner in ("pytest", "unittest")),
    ("uv", "run", "pytest"), ("uv", "run", "python", "-m", "pytest"),
    ("cargo", "nextest", "run"), ("npm", "run", "test"), ("npx", "vitest"), ("npx", "jest"),
    *((r, "test") for r in ("cargo", "gradlew", "./gradlew", "gradlew.bat", "./gradlew.bat",
                             "pnpm", "npm", "dotnet", "go", "flutter")),
)
_UNSAFE = {"sleep", "start-sleep", "timeout", "ping", "exec", "eval", "-c", "-e", "-command",
           "-encodedcommand", "-enc", "--eval", "--exec", "-file"}
_ENV = r"[a-z_]\w*=(?:[-\w./:]+|'[-\w./: ]+'|\"[-\w./: ]+\")"


def _tokens(command):
    if not isinstance(command, str) or re.search(r"[\n\r\x00]", command):
        return ()
    cmd = command.strip().lower().replace("\\", "/")
    cmd = re.sub(r"^\$env:" + _ENV + r"\s*;\s*", "", cmd, count=1)
    if match := re.match(r"^cd\s+([-\w./:]+)\s*&&\s*", cmd):
        if ".." in match[1].split("/"):
            return ()
        cmd = cmd[match.end():]
    if re.search(r"[;&|<>$()#^%`]", cmd):
        return ()
    try:
        parts = shlex.split(re.sub(r"^(?:" + _ENV + r"\s+)+", "", cmd))
    except ValueError:
        return ()
    if any(p.rsplit("/", 1)[-1].removesuffix(".exe") in _UNSAFE for p in parts):
        return ()
    return tuple(parts)


def _pinned(parts, template):
    if not template or len(parts) != len(template):
        return False
    for actual, expected in zip(parts, template):
        prefix, marker, suffix = expected.partition("{report}")
        if not marker and actual != expected:
            return False
        if marker and not (actual.startswith(prefix) and actual.endswith(suffix)):
            return False
    return True


def is_pure_test_command(command, pinned_commands=()):
    parts = _tokens(command)
    if not parts:
        return False
    if any(parts[:len(prefix)] == prefix for prefix in _RUNNERS):
        return True
    return any(_pinned(parts, _tokens(cmd)) for cmd in pinned_commands)


def _command(ev, meta):
    tool = str(meta.get("tool", "")).lower()
    if ev.kind != "tool" or tool not in {"commandexecution", "bash", "shell", "shell_command", "powershell", "exec_command"}:
        return ""
    args = meta.get("input") or {}
    if isinstance(args, dict):
        if command := meta.get("command") or args.get("command") or args.get("cmd"):
            return command
    text = ev.text or ""
    # A clipped display command can hide a trailing chain.
    if tool == "commandexecution" and len(text) >= 120:
        return ""
    text = text.partition(" · $ ")[2] if " · $ " in text else text
    return text.removeprefix("$ ") if len(text) < 160 else ""


class TurnDeadline:
    """One monotonic countdown. Server spans are already persisted by suspend()."""

    def __init__(self, budget, *, repo="", lane="", worktree=None, session_pid=None, pinned_commands=(),
                 on_expire, timer_factory, clock=time.monotonic, wall_clock=time.time,
                 gpu_probe=gpu_queue.session_has_live_job, max_in_turn_test_pause_s=MAX_IN_TURN_TEST_PAUSE_S,
                 pause_poll_s=5.0, enforce_deadline: bool | None = None):
        self._key = _key(repo, lane)
        self._worktree, self._pid, self._gpu_probe = worktree, session_pid, gpu_probe
        self._pinned = pinned_commands
        self._expire, self._factory = on_expire, timer_factory
        self._clock, self._wall = clock, wall_clock
        self._cap, self._poll = max_in_turn_test_pause_s, pause_poll_s
        self._enforce = bool(budget.get("enforce_deadline", True)) if enforce_deadline is None and budget else bool(enforce_deadline)
        self._remaining = (max(0.0, float(budget["hard_budget_s"]) - budget["elapsed_s"])
                           if budget and self._enforce else None)
        self._timer = self._test_pause_at = None
        self._watching = False
        self._due = float("inf")
        self._busy = self._gpu = self._stopped = self._expired = False
        self.in_turn_test_pause_s = self.excluded_s = 0.0
        self._local = []

    def start(self):
        with _lock:
            self.started_at = self._last = self._clock()
            self.started_wall_at = self._wall()
            _states.setdefault(self._key, _State()).deadlines.add(self)
            if self._remaining is not None:
                self._arm(self._remaining)

    def _arm(self, delay, polling=False):
        self._due = self._last + delay
        timer = self._factory(delay, lambda: self._on_timer(timer, polling))
        self._timer = timer
        timer.start()

    def _tick(self):
        now = self._clock()
        dt = max(0.0, now - self._last)
        self._last = now
        server = is_suspended(*self._key)
        test = 0.0
        if self._test_pause_at is not None:
            test = min(dt, self._cap - self.in_turn_test_pause_s)
            self.in_turn_test_pause_s += test
            if self.in_turn_test_pause_s >= self._cap:
                self._test_pause_at = None
        delta = dt if server or self._busy or self._gpu else test
        self.excluded_s += delta
        if delta and not server:
            start = self.started_wall_at + (now - dt - self.started_at)
            self._local.append((start, start + delta))

    def on_event(self, ev):
        meta = ev.meta or {}
        if ev.kind == "tool" and "item_id" in meta and meta.get("tool") not in ("busy", "tool_result"):
            return
        with _lock:
            if self._stopped or self._expired:
                return
            self._tick()
            self._busy = meta.get("tool") == "busy"
            self._test_pause_at = None
            command = _command(ev, meta)
            if command and self.in_turn_test_pause_s < self._cap and is_pure_test_command(command, self._pinned):
                self._test_pause_at = self._last
            # A whole GPU job can fit between the first shell event and the hard deadline.
            self._watching = bool(self._worktree or self._pid) and ev.kind == "tool" and not self._busy
            if self._watching and self._last + self._poll < self._due:
                if self._timer:
                    self._timer.cancel()
                self._arm(self._poll, polling=True)

    def _on_timer(self, timer, polling):
        with _lock:
            if timer is not self._timer or self._stopped or self._expired:
                return
            self._due = float("inf")
            self._tick()
            server = is_suspended(*self._key)
            if not server and (self._worktree or self._pid):
                self._gpu, _ = self._gpu_probe(self._worktree, session_pid=self._pid)
            if server or self._gpu or self._busy or self._test_pause_at is not None:
                return self._arm(self._poll, polling=True)
            if self._remaining is None:
                if self._watching:
                    self._arm(self._poll, polling=True)
                return
            remaining = self._remaining - (self._last - self.started_at - self.excluded_s)
            if remaining > 0.05 and (polling or self.excluded_s):
                if self._watching and remaining > self._poll:
                    return self._arm(self._poll, polling=True)
                return self._arm(remaining)
            self._expired = True
        self._expire()

    def stop(self):
        with _lock:
            if self._stopped:
                return
            self._stopped = True
            self._tick()
            if self._timer:
                self._timer.cancel()
            state = _states[self._key]
            state.deadlines.discard(self)
            if not (state.reasons or state.pending or state.deadlines):
                del _states[self._key]

    def paused_fields(self, current):
        since = current.get("slice_started_at")
        if since is None or current.get("slice_paused_at") is not None:
            return {}
        delta = sum(max(0.0, end - max(start, since)) for start, end in self._local)
        return {"slice_paused_s": current.get("slice_paused_s", 0) + delta} if delta else {}
