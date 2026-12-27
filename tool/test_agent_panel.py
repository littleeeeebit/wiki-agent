"""The agent panel reads actual changes and preserves provider question values."""

import json
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from agent import chat_local, chat_session
from agent.chat_local import quota_windows
from agent.chat_session import ChatSession, Event
from main import specs, work


@pytest.fixture(autouse=True)
def no_live_claude_quota(monkeypatch):
    def unavailable(**_kwargs):
        raise RuntimeError("No live provider in fixture checks")
    monkeypatch.setattr(chat_session, "claude_usage", unavailable)


def test_live_diff_reads_new_staged_shell_and_committed_changes(tmp_path, monkeypatch):
    def git(*args):
        return subprocess.run(["git", "-C", str(tmp_path), *args], check=True, capture_output=True,
                              text=True, encoding="utf-8").stdout.strip()

    git("init", "-q")
    git("config", "user.name", "Panel test")
    git("config", "user.email", "panel@example.test")
    file = tmp_path / "source.py"
    file.write_text("before = 1\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-qm", "baseline")
    base = git("rev-parse", "HEAD")
    path = str(tmp_path)
    monkeypatch.setattr(work, "_sessions", {})
    monkeypatch.setattr(work, "_runs", {path: SimpleNamespace(diff_base=base)})
    monkeypatch.setattr(work, "worktrees", lambda _: [{"path": tmp_path}])
    monkeypatch.setattr(work, "current_repo", lambda: tmp_path)
    assert work.changes(path)["diff"] == ""
    # A shell write has no structured provider file-change event.
    file.write_text("after = 2\n", encoding="utf-8")
    new = tmp_path / "새 파일.txt"
    new.write_text("new content\n", encoding="utf-8")
    data = work.changes(path)
    assert "-before = 1" in data["diff"] and "+after = 2" in data["diff"] and "+new content" in data["diff"]
    assert "새 파일.txt" in data["diff"]
    git("add", ".")
    assert "+after = 2" in work.changes(path)["diff"]
    git("commit", "-qm", "agent changes")
    assert "+after = 2" in work.changes(path)["diff"]  # Commit does not clear the preview.
    (tmp_path / "large.txt").write_bytes(b"x" * 1_000_001)
    assert "large.txt" in work.changes(path)["omitted"]
    with pytest.raises(HTTPException) as error:
        work.changes(str(tmp_path.parent))
    assert error.value.status_code == 404


def test_question_batches_keep_chapters_and_previews_on_record():
    questions = [{"header": "Layout", "question": "Choose a layout", "options": [
        {"label": "Columns", "note": "Compare side by side", "preview": "```text\n[ A ][ B ]\n```"}]},
        {"header": "Behaviour", "question": "Choose behaviour", "options": [{"label": "Live"}]}]
    text = "```choices\n" + json.dumps({"questions": questions}) + "\n```"
    _, blocks = specs.blocks(text)
    specs._shape("choices", blocks[0]["value"])
    for broken in ({"questions": []}, {"questions": [None]}, {"question": "?", "options": [{"label": "x", "preview": {}}]}):
        with pytest.raises(ValueError):
            specs._shape("choices", broken)
    ev = {"kind": "approval", "text": "questions", "meta": {
        "id": "q1", "tool": "AskUserQuestion", "input": {"questions": questions}}}
    answered = {"kind": "answered", "text": "", "meta": {
        "id": "q1", "allow": True, "by": "person", "answers": ["Columns", "Live"]}}
    record = work.steps([ev, answered])[0]
    assert record["input"]["questions"] == questions
    assert record["answers"] == ["Columns", "Live"]


def test_provider_events_capture_usage_and_reset_without_ending_turn(tmp_path):
    claude = ChatSession(tmp_path)
    claude._boot_at = time.monotonic()
    for event in [
        {"type": "system", "subtype": "init", "model": "sonnet", "session_id": "fixture"},
        {"type": "rate_limit_event", "rate_limit_info": {
            "status": "allowed_warning", "rateLimitType": "five_hour", "utilization": 0.72, "resetsAt": 1800000000}},
        {"type": "result", "result": "Finished", "usage": {"input_tokens": 12, "output_tokens": 8}, "total_cost_usd": 0.01},
    ]:
        claude._events.put(event)
    assert list(claude._drain())[-1].kind == "done"
    status = claude.status()
    assert status["connection_ms"] is not None
    assert status["quota"][0]["used_percent"] == 72
    assert status["quota"][0]["resets_at"] == 1800000000
    assert status["usage"]["input_tokens"] == 12
    data = {"rateLimitsByLimitId": {"codex": {"primary": {
        "usedPercent": 25, "windowDurationMins": 300, "resetsAt": 1800000000}, "secondary": None}},
        "account": {"email": "private@example.test"}, "authToken": "private"}
    windows = quota_windows(data)
    assert len(windows) == 1 and windows[0]["used_percent"] == 25
    assert "private" not in json.dumps(windows)
    codex = ChatSession(tmp_path, model="codex:test")
    for event in [
        {"method": "account/rateLimits/updated", "params": data},
        {"method": "thread/tokenUsage/updated", "params": {"tokenUsage": {
            "last": {"inputTokens": 12, "outputTokens": 8}, "total": {"inputTokens": 100, "outputTokens": 50}}}},
        {"method": "item/completed", "params": {"item": {"type": "agentMessage", "text": "Finished"}}},
        {"method": "turn/completed", "params": {"turn": {"status": "completed"}}},
    ]:
        codex._events.put(event)
    assert list(codex._drain())[-1].kind == "done"
    assert codex.status()["quota"] == windows
    assert codex.usage["scope"] == "thread" and codex.usage["input_tokens"] == 100
    codex._events.put({"method": "thread/tokenUsage/updated", "params": {"tokenUsage": {
        "last": {"inputTokens": 20, "cachedInputTokens": 12, "outputTokens": 4}}}})
    codex._events.put({"type": "__closed__"})
    error = list(codex._drain())[-1]
    assert error.kind == "error" and error.meta["tokens_partial"]
    assert error.meta["tokens"] == {"in": 20, "cache_read": 12, "out": 4, "reasoning": 0}


@pytest.mark.parametrize("model, reader, interval", [
    ("opus", "claude_usage", 300),
    ("codex:test", "codex_usage", 60),
])
def test_first_quota_poll_is_immediate_then_throttled(tmp_path, monkeypatch, model, reader, interval):
    now = 0.0
    polls = []

    def usage(**_kwargs):
        polls.append(now)
        return []

    monkeypatch.setattr(chat_session, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(chat_session, reader, usage)
    session = ChatSession(tmp_path, model=model)
    for now in (0, interval - 1, interval):
        session.status()
    assert polls == [0, interval]


def test_claude_quota_uses_login_caches_results_and_keeps_missing_stream_utilization(tmp_path, monkeypatch):
    from io import BytesIO
    from agent import chat_local
    credentials = tmp_path / ".credentials.json"
    credentials.write_text(json.dumps({"claudeAiOauth": {"accessToken": "fixture-token"}}), encoding="utf-8")
    monkeypatch.delenv("CLAUDE_CODE_OAUTH_TOKEN", raising=False)
    monkeypatch.setattr(chat_local, "_claude_usage_cache", {})
    calls = []
    def respond(request, timeout):
        calls.append(request)
        return BytesIO(json.dumps({"five_hour": {"utilization": 23, "resets_at": "2027-01-15T08:00:00Z"},
                                  "seven_day": {"utilization": 0, "resets_at": None}}).encode())
    monkeypatch.setattr(chat_local, "urlopen", respond)
    environment = {"CLAUDE_CONFIG_DIR": str(tmp_path)}
    quota = chat_local.claude_usage(environment)
    assert quota[0]["used_percent"] == 23 and quota[1]["used_percent"] == 0
    assert chat_local.claude_usage(environment) == quota and len(calls) == 1
    assert "fixture-token" not in json.dumps(quota)
    assert credentials.read_text(encoding="utf-8") == json.dumps({"claudeAiOauth": {"accessToken": "fixture-token"}})
    chat = ChatSession(tmp_path)
    chat.quota = quota
    chat._events.put({"type": "rate_limit_event", "rate_limit_info": {
        "rateLimitType": "five_hour", "resetsAt": quota[0]["resets_at"], "status": "allowed"}})
    chat._events.put({"type": "result", "result": "Done"})
    list(chat._drain())
    assert next(q for q in chat.quota if q["name"] == "five_hour")["used_percent"] == 23


def test_claude_quota_throttling_is_cached_without_leaking_credentials(monkeypatch):
    from urllib.error import HTTPError
    from agent import chat_local
    monkeypatch.setattr(chat_local, "_claude_usage_cache", {})
    calls = []
    def throttled(request, timeout):
        calls.append(request)
        raise HTTPError(request.full_url, 429, "secret-token", {}, None)
    monkeypatch.setattr(chat_local, "urlopen", throttled)
    for _ in range(2):
        with pytest.raises(RuntimeError, match="HTTP 429") as caught:
            chat_local.claude_usage({"CLAUDE_CODE_OAUTH_TOKEN": "secret-token"})
        assert "secret-token" not in str(caught.value)
    assert len(calls) == 1


def test_codex_failed_initialization_reaps_process(tmp_path, monkeypatch):
    monkeypatch.setattr(chat_local, "cli_command", lambda _: [sys.executable, "-c", "import time; time.sleep(30)"])
    server = chat_local.CodexServer(cwd=tmp_path, timeout=0.1)
    monkeypatch.setattr(chat_local, "CodexServer", lambda **_: server)
    try:
        with pytest.raises(RuntimeError, match="initialize"):
            chat_local.codex_usage()
        assert server.proc.poll() is not None
        assert not server.reader.is_alive()
    finally:
        if server.proc.poll() is None:
            server.__exit__()


def test_the_server_going_down_ends_a_hung_codex_app_server_and_starts_none(tmp_path, monkeypatch):
    """A routine read's `app-server` may sit minutes before its deadline, and on Windows it outlives the server."""

    monkeypatch.setattr(chat_local, "cli_command", lambda _: [sys.executable, "-c", "import time; time.sleep(60)"])
    failed = []

    def ask():
        try:
            with chat_local.CodexServer(cwd=tmp_path):   # hangs at `initialize`, 180 s from its deadline
                pass
        except RuntimeError as exc:
            failed.append(str(exc))

    asking = threading.Thread(target=ask, daemon=True)
    asking.start()
    try:
        for _ in range(100):
            if chat_local._servers:
                break
            time.sleep(0.05)
        (server,) = list(chat_local._servers)
        chat_session.end_all()
        asking.join(10)
        assert server.proc.poll() is not None and not asking.is_alive(), "꺼지는 서버는 app-server 를 끝낸다"
        assert failed and "Codex 연결 종료" in failed[0] and not chat_local._servers
        with pytest.raises(RuntimeError, match="꺼지는 중"):
            chat_local.CodexServer(cwd=tmp_path)
    finally:
        chat_session.reopen()
        for left in list(chat_local._servers):
            left.proc.kill()
    assert not chat_local._servers_closed


def test_a_thread_pinned_to_an_ended_lifespan_starts_no_codex(tmp_path, monkeypatch):
    """A background check the old lifespan began finds the gate reopened for the next one, and still starts none."""

    monkeypatch.setattr(chat_local, "cli_command", lambda _: [sys.executable, "-c", "import time; time.sleep(60)"])
    refused, pinned = [], []

    def old_check(epoch):
        try:
            with chat_local.pin_servers(epoch):
                chat_local.CodexServer(cwd=tmp_path)
        except RuntimeError as exc:
            refused.append(str(exc))
        pinned.append(hasattr(chat_local._pinned, "epoch"))

    epoch = chat_local.server_epoch()
    chat_local.end_servers()
    chat_local.reopen_servers()
    checking = threading.Thread(target=old_check, args=(epoch,))
    checking.start()
    checking.join(10)
    assert not checking.is_alive() and pinned == [False]
    assert refused and "꺼지는 중" in refused[0] and not chat_local._servers


def test_a_codex_killed_before_its_first_write_ends_with_the_connection_reason(tmp_path, monkeypatch):
    monkeypatch.setattr(chat_local, "cli_command", lambda _: [sys.executable, "-c", "import time; time.sleep(60)"])
    server = chat_local.CodexServer(cwd=tmp_path)
    try:
        chat_local.end_servers()
        server.proc.wait(timeout=5)
        with pytest.raises(RuntimeError, match="Codex 연결 종료"):
            with server:
                pass
    finally:
        chat_local.reopen_servers()
        server.proc.kill()


def test_provider_usage_uses_attached_session_not_toolbar(tmp_path, monkeypatch):
    path = str(tmp_path)
    chat = SimpleNamespace(is_codex=True, status=lambda: {
        "live": True, "quota": [], "usage": {"input_tokens": 123}, "connection_ms": 42, "error": ""})
    monkeypatch.setattr(work, "_sessions", {path: chat})
    result = work.provider_usage("claude", path)
    assert result["live"] is True and result["usage"]["input_tokens"] == 123
    assert result["provider"] == "codex"


@pytest.mark.parametrize("provider", ["claude", "codex"])
def test_compaction_events_show_start_end_and_survive_record_replay(tmp_path, provider):
    chat = ChatSession(tmp_path, model="codex:test" if provider == "codex" else "sonnet")
    if provider == "codex":
        events = [{"method": f"item/{state}", "params": {"item": {"type": "contextCompaction", "id": "compact-1"}}}
                  for state in ("started", "completed")]
        events += [{"method": "thread/compacted", "params": {}},
                   {"method": "item/completed", "params": {"item": {"type": "agentMessage", "text": "Finished"}}},
                   {"method": "turn/completed", "params": {"turn": {"status": "completed"}}}]
    else:
        events = [{"type": "system", "subtype": "status", "status": "compacting"},
                  {"type": "system", "subtype": "compact_boundary", "compact_metadata": {"trigger": "auto", "pre_tokens": 120000}},
                  {"type": "result", "result": "Finished", "usage": {}}]
    for event in events:
        chat._events.put(event)
    received = list(chat._drain())
    compact = [event for event in received if event.kind == "compaction"]
    assert [event.meta["phase"] for event in compact] == ["started", "completed"]
    assert received[-1].kind == "done" and not chat._compacting
    replay = work.steps([{"kind": event.kind, "text": event.text, "meta": event.meta} for event in received])
    assert [event["phase"] for event in replay] == ["started", "completed"]
    if provider == "claude":
        assert replay[-1]["pre_tokens"] == 120000


def test_all_provider_limits_include_query_and_review_sessions(tmp_path, monkeypatch):
    from main import loop, query

    claude = ChatSession(tmp_path)
    claude.quota = [{"name": "five_hour", "used_percent": 20, "resets_at": 1800000000},
                    {"name": "seven_day", "used_percent": 40, "resets_at": 1800600000}]
    claude._quota_at = time.monotonic()
    codex = ChatSession(tmp_path, model="codex:test")
    codex.quota = quota_windows({"rateLimits": {"secondary": {
        "usedPercent": 10, "windowDurationMins": 10080, "resetsAt": 1800600000}}})
    codex._quota_at = time.monotonic()
    monkeypatch.setattr(work, "_sessions", {})
    monkeypatch.setattr(query, "_sessions", {("project", "next"): claude})
    monkeypatch.setattr(loop, "_review_runs", {("project", "task"): SimpleNamespace(chat=codex)})
    data = work.all_provider_usage()["providers"]
    assert [row["provider"] for row in data] == ["claude", "codex"]
    assert len(data[0]["quota"]) == 2 and len(data[1]["quota"]) == 1
    assert data[1]["quota"][0]["window_minutes"] == 10080


def test_all_provider_usage_skips_unselected_idle_providers(tmp_path, monkeypatch):
    from main import loop, onboarding, query

    monkeypatch.setattr(work, "_sessions", {})
    monkeypatch.setattr(query, "_sessions", {})
    monkeypatch.setattr(loop, "_cells", {})
    monkeypatch.setattr(loop, "_review_runs", {})
    monkeypatch.setattr(onboarding, "selected", lambda: ["codex", "agy"])
    polled = []
    monkeypatch.setattr(work, "provider_usage", lambda p: polled.append(p) or {
        "provider": p, "live": False, "quota": [], "usage": {}, "connection_ms": None, "error": ""})

    idle = work.all_provider_usage()["providers"]
    assert [row["provider"] for row in idle] == ["codex", "agy"]
    assert polled == ["codex", "agy"]

    polled.clear()
    claude = ChatSession(tmp_path)
    claude._quota_at = time.monotonic()
    monkeypatch.setattr(query, "_sessions", {("project", "next"): claude})
    with_active = work.all_provider_usage()["providers"]
    assert [row["provider"] for row in with_active] == ["claude", "codex", "agy"]
    assert polled == ["codex", "agy"]


def test_all_provider_usage_survives_corrupt_or_malformed_onboarding(tmp_path, monkeypatch):
    from main import loop, onboarding, query

    monkeypatch.setattr(work, "_sessions", {})
    monkeypatch.setattr(query, "_sessions", {})
    monkeypatch.setattr(loop, "_cells", {})
    monkeypatch.setattr(loop, "_review_runs", {})
    file = tmp_path / "onboarding.json"
    monkeypatch.setattr(onboarding, "FILE", file)
    polled = []
    monkeypatch.setattr(work, "provider_usage", lambda p: polled.append(p) or {
        "provider": p, "live": False, "quota": [], "usage": {}, "connection_ms": None, "error": ""})

    for content in ("{corrupt", json.dumps({"agents": "codex"})):
        polled.clear()
        file.write_text(content, encoding="utf-8")
        result = work.all_provider_usage()["providers"]
        assert [row["provider"] for row in result] == ["codex"]
        assert polled == ["codex"]


def test_question_and_finished_run_publish_global_notices(tmp_path, monkeypatch):
    monkeypatch.setattr(work, "feed", work.Feed())
    run = work.Run(ChatSession(tmp_path))
    run.put({"kind": "approval", "text": "Question", "meta": {"id": "q", "tool": "requestUserInput"}})
    run.put({"kind": "compaction", "text": "Compacting", "meta": {"phase": "started"}})
    run.finish()
    assert [event["title"] for event in work.feed.events] == ["에이전트가 답을 기다린다", "에이전트 실행 완료"]
    failed = work.Run(ChatSession(tmp_path))
    failed.put({"kind": "error", "text": "Failed", "meta": {}})
    failed.finish()
    assert work.feed.events[-1]["title"] == "에이전트 실행 실패"


def test_an_empty_terminal_answer_is_recorded_as_failure_and_skips_completion(tmp_path, monkeypatch):
    recorded, released = [], []
    chat = SimpleNamespace(id="empty-worker", parent_id=None, is_codex=False, model="opus", path=tmp_path,
                           say=lambda *_: iter([Event("done", "", {"error": False}, "empty-worker")]))
    run = work.Run(chat)
    monkeypatch.setattr(work, "feed", work.Feed())
    monkeypatch.setattr(work, "remember", lambda *args, **kwargs: recorded.append((args, kwargs)))
    monkeypatch.setattr(work.errorlog, "record", lambda *args, **kwargs: None)
    monkeypatch.setattr(work, "dispatch", lambda *_: None)
    monkeypatch.setattr(specs, "check", lambda *_: pytest.fail("An empty answer was accepted as completion"))
    work.run_turn(tmp_path, run, "Finish the repair", lambda: released.append(True))
    assert run.done and released == [True]
    assert recorded[-1][1]["error"] == "완료된 답이 없다"
    assert run.events[-1]["kind"] == "error"
    assert [e["title"] for e in work.feed.events if e["kind"] == "notice"] == ["에이전트 실행 실패"]


def test_diff_git_stops_reading_at_preview_limit(tmp_path, monkeypatch):
    captured = []
    run = work.subprocess.run

    def track(*args, **kwargs):
        result = run(*args, **kwargs)
        captured.append(len(result.stdout))
        return result

    # The helper must not capture a huge patch first and slice it afterward.
    def git(*args):
        return subprocess.run(["git", "-C", str(tmp_path), *args], check=True, capture_output=True)

    git("init", "-q")
    git("-c", "user.name=Panel", "-c", "user.email=panel@example.test", "commit", "--allow-empty", "-qm", "baseline")
    (tmp_path / "generated.txt").write_text("generated content\n" * 150_000, encoding="utf-8")
    git("add", ".")
    monkeypatch.setattr(work.subprocess, "run", track)
    output = work.diff_git(tmp_path, "diff", "HEAD", "--")
    assert len(output) <= 200_001
    assert not captured or max(captured) <= 200_001
    monkeypatch.setattr(work, "known", lambda _: tmp_path)
    monkeypatch.setattr(work, "_runs", {})
    result = work.changes(str(tmp_path))
    assert result["truncated"] and len(result["diff"]) == 200_000


def test_diff_git_timeout_reaps_process(tmp_path, monkeypatch):
    children = []
    spawn = work.subprocess.Popen
    timer = work.threading.Timer

    def slow(*args, **kwargs):
        proc = spawn([sys.executable, "-c", "import time; time.sleep(30)"], **kwargs)
        children.append(proc)
        return proc

    monkeypatch.setattr(work.subprocess, "Popen", slow)
    monkeypatch.setattr(work.threading, "Timer", lambda _, fn: timer(0.1, fn))
    with pytest.raises(subprocess.TimeoutExpired):
        work.diff_git(tmp_path, "diff", "HEAD", "--")
    assert children[0].poll() is not None


def test_change_totals_include_files_and_lines_beyond_the_capped_preview(tmp_path, monkeypatch):
    def git(*args):
        return subprocess.run(["git", "-C", str(tmp_path), *args], check=True, capture_output=True)

    git("init", "-q")
    file = tmp_path / "a.txt"
    file.write_text("old line\n" * 12_000, encoding="utf-8")
    git("add", ".")
    git("-c", "user.name=Panel", "-c", "user.email=panel@example.test", "commit", "-qm", "baseline")
    file.write_text("new line\n" * 12_000, encoding="utf-8")
    (tmp_path / "z.txt").write_text("untracked\n", encoding="utf-8")
    monkeypatch.setattr(work, "known", lambda _: tmp_path)
    monkeypatch.setattr(work, "_runs", {})
    data = work.changes(str(tmp_path))
    assert data["truncated"] and "z.txt" not in data["diff"]
    assert data["totals"] == {"files": 2, "added": 12_001, "deleted": 12_000, "binary": 0, "unknown": 0}
