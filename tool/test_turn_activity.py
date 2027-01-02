"""Regression tests for process-tree activity monitoring, DSH guard pulses, and automatic stall recovery."""

from __future__ import annotations

from contextlib import contextmanager
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from unittest.mock import Mock, patch

import pytest

from agent import antigravity_acp, chat_busy, chat_session, deepseek, deepseek_dsh, deepseek_relay, turn_activity
from agent.chat_events import Event
from agent.chat_session import ChatSession
from agent.turn_activity import JobActivityMonitor, PromptTimeout, recover_stalls
from common.process import SUSPENDED, contained, resumed, terminated


def _git_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "-C", str(path), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(path), "config", "user.name", "Test"], check=True)
    subprocess.run(["git", "-C", str(path), "config", "user.email", "test@example.invalid"], check=True)
    (path / "README.md").write_text("hi\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(path), "add", "README.md"], check=True)
    subprocess.run(["git", "-C", str(path), "commit", "-qm", "init"], check=True)
    return path


@pytest.mark.skipif(os.name != "nt", reason="Windows Job Object accounting test")
def test_job_activity_monitor_ignores_idle_harness_tracks_active_descendant_and_diagnoses_hang(tmp_path):
    # Parent simulates an event-loop harness (like DSH Node) that burns tiny CPU periodically.
    # It spawns a child that computes briefly, then sleeps silently (simulating a deadlocked test).
    child_code = (
        "import time\n"
        "x = sum(i * i for i in range(600000))\n"
        "time.sleep(20)\n"
    )
    parent_code = (
        "import subprocess, sys, time\n"
        "ready = sys.argv[1]\n"
        "spawn = sys.argv[2]\n"
        "child_code = sys.argv[3]\n"
        "open(ready, 'w').write('ready')\n"
        "while not __import__('os').path.exists(spawn):\n"
        "    sum(range(5000))\n"
        "    time.sleep(0.05)\n"
        "p = subprocess.Popen([sys.executable, '-c', child_code])\n"
        "p.wait()\n"
    )
    ready = tmp_path / "ready"
    spawn = tmp_path / "spawn"
    brain = tmp_path / "brain" / ".system_generated"
    (brain / "tasks").mkdir(parents=True)
    proc = subprocess.Popen(
        [sys.executable, "-c", parent_code, str(ready), str(spawn), child_code],
        creationflags=SUSPENDED | subprocess.CREATE_NO_WINDOW,
    )
    job = contained(proc)
    assert job
    try:
        resumed(proc)
        deadline = time.monotonic() + 10
        while not ready.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert ready.exists()
        monitor = JobActivityMonitor(job, brain_dir=brain, poll_interval=0.05)
        monitor.begin_turn()
        # Even while the baseline parent process ticks its own loop, non-descendant noise must not count.
        time.sleep(0.25)
        assert monitor.poll() == 0.0

        # Spawning a computing descendant advances last_activity.
        spawn.write_text("go", encoding="utf-8")
        seen_active = 0.0
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            seen_active = monitor.poll()
            if seen_active > 0.0:
                break
            time.sleep(0.05)
        assert seen_active > 0.0

        # Task log writes also advance activity and show up redacted in diagnose().
        task_log = brain / "tasks" / "task-166.log"
        task_log.write_text(
            "running 68 tests\n"
            "API_KEY=sk-secret-value-12345\n"
            "test study_pause_deadlock has been running for over 60 seconds\n",
            encoding="utf-8",
        )
        time.sleep(0.1)
        after_log = monitor.poll()
        assert after_log >= seen_active

        # Once the child enters silent sleep, activity stops advancing and diagnose() names it + log tail.
        time.sleep(1.5)
        settled = monitor.poll()
        time.sleep(0.3)
        assert monitor.poll() == settled
        diag = monitor.diagnose()
        assert "python.exe" in diag.lower()
        assert "task-166.log" in diag
        assert "study_pause_deadlock has been running for over 60 seconds" in diag
        assert "sk-secret-value-12345" not in diag
    finally:
        terminated(job)
        proc.wait(timeout=5)


def test_acp_backpressure_handles_large_replay_without_queue_full():
    count = 2300
    frames = [
        {"jsonrpc": "2.0", "method": "session/update", "params": {
            "sessionId": "s1", "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "a"}}}},
    ] * count
    frames.append({"jsonrpc": "2.0", "id": 1, "result": {"stopReason": "end_turn"}})
    payload = b"".join(json.dumps(f).encode("utf-8") + b"\n" for f in frames)
    session = antigravity_acp.Session([io.BytesIO(), io.BytesIO(payload), io.BytesIO()])
    session.id = "s1"
    seen = []
    result = session.prompt("go", on_update=seen.append, timeout=15.0)
    assert result == {"stopReason": "end_turn"}
    assert len(seen) == count
    assert not session.failed.is_set()


def test_dsh_backpressure_and_job_output_and_subagent_pulses():
    count = 2300
    frames = [
        {"jsonrpc": "2.0", "method": "session/update", "params": {
            "sessionId": "s1", "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "x"}}}},
    ] * count
    frames.append({"jsonrpc": "2.0", "id": 1, "result": {"stopReason": "end_turn"}})
    payload = b"".join(json.dumps(f).encode("utf-8") + b"\n" for f in frames)
    client = deepseek_dsh.DshAcpClient(io.BytesIO(), io.BytesIO(payload), io.BytesIO())
    client.id = "s1"
    seen = []
    assert client.prompt("go", on_update=seen.append, timeout=15.0) == {"stopReason": "end_turn"}
    assert len(seen) == count
    assert not client.failed.is_set()

    # Verify job_output wait pulses and subagent/job_output activity pulses keep the prompt alive.
    stderr = io.BytesIO(
        b'wiki-dsh-running ["s1","call-job"]\n'
        b'wiki-dsh-activity ["s1","subagent"]\n'
        b'wiki-dsh-activity ["s1","job_output"]\n'
        b'wiki-dsh-activity ["other","subagent"]\n'
    )
    c2 = deepseek_dsh.DshAcpClient(io.BytesIO(), io.BytesIO(), stderr)
    c2.id = "s1"
    shells: set[str] = set()
    assert c2._deliver_update({
        "method": "session/update",
        "params": {"sessionId": "s1", "update": {"sessionUpdate": "tool_call", "toolCallId": "call-job", "title": "job_output"}},
    }, None, shells)
    assert "call-job" in shells
    assert c2._deliver_update({"running": ("s1", "call-job")}, None, shells)
    assert c2._deliver_update({"activity": ("s1", "subagent")}, None, shells)
    assert c2._deliver_update({"activity": ("s1", "job_output")}, None, shells)
    assert not c2._deliver_update({"activity": ("other", "subagent")}, None, shells)
    assert not c2._deliver_update({"activity": ("s1", "unknown")}, None, shells)
    c2.abort()


def test_deepseek_guard_pulses_for_job_output_wait_output_growth_and_subagent_events():
    guard_path = Path(__file__).resolve().parent / "agent" / "deepseek_guard.mjs"
    script = f"""
import {{ apply }} from {json.dumps(guard_path.as_uri())};
const listeners = new Map();
let totalBytes = 10;
const jobs = {{
  get: (jobId, sid) => ({{ id: jobId, status: 'running', output: {{ total: totalBytes }} }}),
  list: (sid) => [{{ id: 'j-bg', status: 'running', output: {{ total: totalBytes }} }}],
}};
const ctx = {{
  on: (event, fn) => listeners.set(event, fn),
  get: (name) => name === 'jobs' ? jobs : {{ resolve: () => ({{ timeoutMs: 1000 }}) }},
  provide: () => {{}},
  effect: () => {{}},
}};
process.env.WIKI_DSH_IDLE_MS = '80';
process.env.WIKI_DSH_POLICY = JSON.stringify({{ root: '.', allow: [], relay: 'http://127.0.0.1:1', mode: 'read-only', workspace: '.', isolated: false }});
apply(ctx);
const onEvent = listeners.get('session/event');
// 1. Subagent event maps back to root session.
onEvent({{ header: {{ id: 'sub-1', origin: 'subagent', parentSession: 'root-1' }} }}, {{ type: 'tool/call', data: {{ name: 'read' }} }});
// 2. job_output(wait: true) emits wiki-dsh-running for its toolCallId.
onEvent({{ header: {{ id: 'root-1' }} }}, {{
  type: 'tool/call',
  data: {{ callId: 'c-wait', name: 'job_output', arguments: JSON.stringify({{ job_id: 'j-bg', wait: true, timeout_ms: 500 }}) }}
}});
// 3. Growing background job output emits wiki-dsh-activity.
setTimeout(() => {{ totalBytes = 42; }}, 30);
setTimeout(() => process.exit(0), 180);
"""
    done = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True, timeout=10, check=True)
    lines = [line.strip() for line in done.stderr.splitlines() if line.strip()]
    assert 'wiki-dsh-activity ["root-1","subagent"]' in lines
    assert 'wiki-dsh-running ["root-1","c-wait"]' in lines
    assert 'wiki-dsh-activity ["root-1","job_output"]' in lines


def test_deepseek_guard_resets_silence_window_on_growth_past_silent_cap():
    guard_path = Path(__file__).resolve().parent / "agent" / "deepseek_guard.mjs"
    script = f"""
import {{ apply }} from {json.dumps(guard_path.as_uri())};
const listeners = new Map();
let totalBytes = 10;
const jobs = {{
  get: (jobId, sid) => ({{ id: jobId, status: 'running', output: {{ total: totalBytes }} }}),
  list: (sid) => [],
}};
const ctx = {{
  on: (event, fn) => listeners.set(event, fn),
  get: (name) => name === 'jobs' ? jobs : {{ resolve: () => ({{ timeoutMs: 220 }}) }},
  provide: () => {{}},
  effect: () => {{}},
}};
process.env.WIKI_DSH_IDLE_MS = '80';
process.env.WIKI_DSH_POLICY = JSON.stringify({{ root: '.', allow: [], relay: 'http://127.0.0.1:1', mode: 'read-only', workspace: '.', isolated: false }});
apply(ctx);
const onEvent = listeners.get('session/event');
onEvent({{ header: {{ id: 'root-1' }} }}, {{
  type: 'tool/call',
  data: {{ callId: 'c-long', name: 'job_output', arguments: JSON.stringify({{ job_id: 'j-long', wait: true, timeout_ms: 140 }}) }}
}});
// Keep growing output past the initial 140 ms silence cap.
setTimeout(() => {{ totalBytes = 20; }}, 60);
setTimeout(() => {{ totalBytes = 35; }}, 120);
setTimeout(() => {{ totalBytes = 50; }}, 180);
// Now stay quiet well past 140 ms so the pulse must eventually stop after silence, not total wall time.
setTimeout(() => process.exit(0), 500);
"""
    done = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True, timeout=10, check=True)
    pulses = [line.strip() for line in done.stderr.splitlines() if line.strip() == 'wiki-dsh-running ["root-1","c-long"]']
    # With 40 ms interval: growth at 60/120/180 ms keeps pulsing past 200 ms, so > 4 pulses; then stops before 500 ms (< 11 pulses).
    assert 5 <= len(pulses) <= 10, f"expected silence-window pulse reset, got {len(pulses)} pulses: {done.stderr!r}"


def test_recover_stalls_resets_budget_on_progress_and_stops_on_zero_progress_or_identical_deadlock():
    # 1. Intermittent stalls WITH progress between them recover across 4 stalls (> MAX_ZERO_PROGRESS_STALLS).
    seen_prompts = []
    attempt_num = 0

    def flaky_with_progress(prompt, *, recovering, stall_fallback):
        nonlocal attempt_num
        attempt_num += 1
        seen_prompts.append((recovering, prompt, stall_fallback))
        yield Event("tool", f"step {attempt_num}")
        if attempt_num <= 4:
            yield Event("error", "stalled", {"acp_prompt_timeout": True, "stall_detail": f"detail-{attempt_num}"})
            return
        yield Event("done", "all finished", {"tokens": {"in": 10, "out": 5}})

    out = list(recover_stalls(flaky_with_progress, "solve task", write=True, isolated=False,
                              over=lambda: False, mark=lambda e: e))
    assert out[-1].kind == "done" and out[-1].text == "all finished"
    assert sum(e.meta.get("tool") == "stall_recovery" for e in out) == 4
    assert "detail-1" in seen_prompts[1][1] and "git status" in seen_prompts[1][1]

    # 2. Repeated zero-progress stalls exhaust cleanly and mark stall_recovery_exhausted.
    zero_calls = 0

    def always_dead(prompt, *, recovering, stall_fallback):
        nonlocal zero_calls
        zero_calls += 1
        yield Event("error", "stalled", {"acp_prompt_timeout": True})

    out2 = list(recover_stalls(always_dead, "solve task", write=True, isolated=False,
                               over=lambda: False, mark=lambda e: e))
    assert zero_calls == turn_activity.MAX_ZERO_PROGRESS_STALLS + 1
    assert out2[-1].kind == "error" and out2[-1].meta["stall_recovery_exhausted"]

    # 3. Repeated identical deadlock diagnostic even with tool activity stops after MAX_IDENTICAL_STALLS.
    dup_calls = 0

    def same_deadlock(prompt, *, recovering, stall_fallback):
        nonlocal dup_calls
        dup_calls += 1
        yield Event("tool", "cargo test")
        yield Event("error", "stalled", {"acp_prompt_timeout": True, "stall_detail": "deadlocked test X"})

    out3 = list(recover_stalls(same_deadlock, "solve task", write=True, isolated=False,
                               over=lambda: False, mark=lambda e: e))
    assert dup_calls == turn_activity.MAX_IDENTICAL_STALLS + 1
    assert out3[-1].kind == "error" and out3[-1].meta["stall_recovery_exhausted"]


@pytest.mark.parametrize("missing_evidence", [False, True])
def test_chat_session_agy_recovers_from_stall_with_diagnostic_and_fresh_fallback(tmp_path, monkeypatch, missing_evidence):
    repo = _git_repo(tmp_path / "repo")
    calls = []
    verified = "1. Fixed deadlock in worker.py. Targeted test passed."

    class FakeSession:
        def __init__(self, sid):
            self.id = sid
            self.model = "gemini-4-neon-high"
            self.images = True
            self.failed = threading.Event()

        def select(self, model):
            self.model = model

        def prompt(self, text, images=(), *, image_blocks=(), on_update=None, cancel_event=None,
                   is_waiting=None, last_activity=None, timeout=600.0):
            calls.append((self.id, text))
            if len(calls) == 1:
                on_update({"sessionUpdate": "tool_call", "title": "cargo test", "kind": "command"})
                raise PromptTimeout("Gemini ACP session/prompt에서 600초 동안 응답이 없었습니다",
                                    detail="Last task log (task-166.log):\ntest deadlock has been running for over 60 seconds")
            reply = "Fixed deadlock"
            if not missing_evidence or len(calls) == 3:
                on_update({"sessionUpdate": "tool_call", "title": "Edit worker.py", "kind": "edit"})
                reply = verified
            on_update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": reply}})
            return {"stopReason": "end_turn", "usage": {"inputTokens": 20, "outputTokens": 10}}

        def cancel(self):
            pass

    @contextmanager
    def fake_bypass(self, *, images=False, instructions="", resume_id=None):
        if resume_id == "sess-1":
            # Simulate unresumable mid-turn DB during stall recovery; _spawn_agy must fall back cleanly.
            raise RuntimeError("corrupted mid-turn db")
        self._proc = Mock(poll=Mock(return_value=None))
        self._agy_direct = True
        self._agy_stop = threading.Event()
        yield FakeSession(f"sess-{len(calls) + 1}")
        self._agy_direct = False
        self._proc = None

    monkeypatch.setattr(ChatSession, "_antigravity_bypass_worker", fake_bypass)
    chat = ChatSession(repo, write=True, bypass=True, model="agy:gemini-4-neon-high")
    try:
        events = list(chat.say("Remove P28 companion"))
        assert any(e.kind == "progress" and "task-166.log" in e.text for e in events)
        assert events[-1].kind == "done" and events[-1].text == verified
        assert [sid for sid, _ in calls] == ["sess-1", "sess-2"] + ["sess-2"] * missing_evidence
        assert sum(e.meta.get("guard") == "reconcile" for e in events) == int(missing_evidence)
        assert "test deadlock has been running for over 60 seconds" in calls[1][1]
        assert "Original request:\nRemove P28 companion" in calls[1][1]
    finally:
        chat.close()


def test_chat_session_dsh_recovers_from_stall_without_losing_steered_followup(tmp_path):
    repo = _git_repo(tmp_path / "repo")
    seen = []

    def answer(text, images, **kw):
        seen.append(text)
        if len(seen) == 1:
            assert session.steer("also check tests")
            kw["on_update"]({"sessionUpdate": "tool_call", "toolCallId": "1", "title": "pwsh"})
            raise PromptTimeout("DeepSeek DSH ACP 응답 시간이 초과됐다", detail="Active child processes: cargo.exe")
        kw["on_update"]({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Recovered ok"}})
        return {"stopReason": "end_turn"}

    session = ChatSession(repo, model="deepseek-flash", write=True, bypass=True)

    def ensure():
        session._proc = Mock(poll=Mock(return_value=None))
        session._dsh_client = Mock()
        session._dsh_client.failed.is_set.return_value = False
        session._dsh_client.prompt.side_effect = answer

    @contextmanager
    def fake_measure(_token):
        yield deepseek_relay.TurnRequests()

    session.ensure = ensure
    session._dsh_pre_hooks = lambda text: ([], text)
    try:
        with patch.object(chat_busy, "WAITS", (0,)), \
             patch.object(deepseek, "relay", return_value=Mock(measure=fake_measure)):
            events = list(session.say("initial task"))
        assert any(e.kind == "progress" and "cargo.exe" in e.text for e in events)
        assert events[-1].kind == "done" and events[-1].text == "Recovered ok"
        assert seen[0] == "initial task"
        assert "cargo.exe" in seen[1]
        assert seen[2] == "also check tests"
    finally:
        session.close()


def test_agy_image_handoff_succeeds_after_long_turn_exceeds_timeout(tmp_path, monkeypatch):
    repo = _git_repo(tmp_path / "repo")
    clock = {"now": 0.0}

    class FakeSession:
        id = "sess-img"
        model = "gemini-4-neon-high"
        images = True
        failed = threading.Event()

        def select(self, model):
            self.model = model

        def prompt(self, text, images=(), *, image_blocks=(), on_update=None, cancel_event=None,
                   is_waiting=None, last_activity=None, timeout=600.0):
            if not image_blocks:
                # Simulate a 900s active build turn (> 600s timeout) that then requests an image.
                clock["now"] = 900.0
                chat._agy_policy.pending_images.append(("shot.png", {"type": "image", "data": "YWJj", "mimeType": "image/png"}))
                on_update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "IMAGE_PENDING"}})
                return {"stopReason": "end_turn"}
            on_update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Looks good"}})
            return {"stopReason": "end_turn"}

        def cancel(self):
            pass

    class FakePolicy:
        server = "wiki_reads_img"
        bound = True
        retired = False
        waiting = False
        wiring_fault = ""
        last_activity = 900.0
        pending_images = None

        def retire(self):
            self.retired = True

        def close(self):
            self.retired = True

    @contextmanager
    def fake_worker(self, **_kw):
        self._agy_policy = FakePolicy()
        self._agy_stop = threading.Event()
        yield FakeSession()
        self._agy_policy = self._agy_stop = None

    monkeypatch.setattr("agent.antigravity_windows.require_recovered", lambda: None)
    monkeypatch.setattr(ChatSession, "_antigravity_worker", fake_worker)
    monkeypatch.setattr("agent.chat_antigravity.time.monotonic", lambda: clock["now"])
    chat = ChatSession(repo, tools="Read", model="agy:gemini-4-neon-high", local_reads=True)
    try:
        events = list(chat.say("build then inspect screenshot"))
        assert events[-1].kind == "done" and events[-1].text == "Looks good"
    finally:
        chat.close()


def test_cli_wait_event_keeps_waiting_while_job_descendant_is_active(tmp_path):
    repo = _git_repo(tmp_path / "repo")
    chat = ChatSession(repo, model="codex:test", write=True, bypass=True)
    ticks = iter([10.0, 15.0, 20.0])
    monitor = Mock(has_job=True)
    monitor.poll.side_effect = lambda: next(ticks, 20.0)
    chat._cli_monitor = monitor

    def deliver_late():
        time.sleep(0.35)
        chat._events.put({"method": "turn/completed", "params": {"turn": {"status": "completed"}}})

    threading.Thread(target=deliver_late, daemon=True).start()
    try:
        with patch.object(chat_session.time, "monotonic", side_effect=[10.0, 10.0, 15.0, 15.0, 20.0, 20.0]):
            ev = chat._cli_wait_event(0.2)
        assert ev["method"] == "turn/completed"
    finally:
        chat.close()


def test_work_run_turn_preserves_session_id_on_error(tmp_path, monkeypatch):
    from main import query, work

    repo = _git_repo(tmp_path / "repo")
    recorded = []

    class FakeChat:
        id = "cell-1"
        parent_id = None
        session_id = "agy-sess-123"
        isolated = False
        is_codex = False
        model = "agy:gemini-helium-high"
        hide = None

        def say(self, text, halt):
            yield Event("tool", "cargo test")
            yield Event("error", "boom", {"acp_prompt_timeout": True, "stall_recovery_exhausted": True})

    run = work.Run(FakeChat())
    monkeypatch.setattr("main.oneshot_needs.owe", lambda *a, **k: None)
    monkeypatch.setattr("main.oneshot_needs.settle", lambda *a, **k: True)
    monkeypatch.setattr("main.oneshot_owner_data.settle", lambda *a, **k: None)
    monkeypatch.setattr("main.work.build_cache.pruned", lambda *a, **k: None)
    monkeypatch.setattr("main.work.dispatch", lambda *a, **k: None)
    monkeypatch.setattr("main.work.feed", Mock(put=Mock()))
    monkeypatch.setattr("main.work.remember", lambda path, role, text, **kw: recorded.append((role, kw)))
    work.run_turn(repo, run, "go", lambda: None)
    assert recorded and recorded[-1][0] == "assistant"
    assert recorded[-1][1]["session_id"] == "agy-sess-123"
    assert query.resumable([{"role": "assistant", **recorded[-1][1]}], "agy") == "agy-sess-123"


def test_recover_stalls_includes_original_request_when_no_session_id():
    seen = []

    def run_attempt(prompt, *, recovering, stall_fallback):
        seen.append(prompt)
        if len(seen) == 1:
            yield Event("error", "stalled", {"acp_prompt_timeout": True})
            return
        yield Event("done", "ok", {"error": False})

    events = list(recover_stalls(run_attempt, "do the full task", write=True, isolated=False,
                                 over=lambda: False, mark=lambda e: e, has_session=lambda: False))
    assert events[-1].kind == "done"
    assert "Original request:\ndo the full task" in seen[1]


def test_sandboxed_agy_prompt_timeout_persists_conversation_before_close(tmp_path, monkeypatch):
    from agent import antigravity_worker

    repo = _git_repo(tmp_path / "repo")
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    saved = []

    class FakeSession:
        id = "sandbox-sess-1"
        model = "gemini-4-neon-high"
        images = True
        failed = threading.Event()

        def select(self, model):
            self.model = model

        def prompt(self, *args, **kwargs):
            raise PromptTimeout("Gemini ACP session/prompt에서 600초 동안 응답이 없었습니다")

        def cancel(self):
            pass

    class FakePolicy:
        bound = True
        retired = False
        wiring_fault = ""
        server = "srv"
        pending_images = None
        last_activity = 0.0

        def is_waiting(self):
            return False

        def retire(self):
            self.retired = True

        def close(self):
            pass

    monkeypatch.setattr(antigravity_worker, "save_conversation",
                        lambda rt, sid: saved.append((rt, sid)) or True)
    chat = ChatSession(repo, write=False, bypass=False, model="agy:gemini-4-neon-high")
    chat._agy_session = FakeSession()
    chat._agy_policy = FakePolicy()
    chat._agy_runtime = runtime
    chat.session_id = "sandbox-sess-1"
    try:
        events = list(chat._say_agy("inspect", timeout=1.0))
        assert events[-1].kind == "error" and events[-1].meta.get("acp_prompt_timeout")
        assert saved == [(runtime, "sandbox-sess-1")]
    finally:
        chat.close()
