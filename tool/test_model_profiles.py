"""Exercise provider instruction boundaries without sending a model request."""

import io
import json
import os
from pathlib import Path
import subprocess
import threading
from unittest.mock import Mock

import pytest

from agent import ChatSession, Event, chat_session, model_profiles
from main import oneshot_ear, oneshot_watch, query, tracing, work


EXACT = [
    ("codex:gpt-6.2-sol", "codex-gpt62-sol"), ("codex:gpt-6.1-terra", "codex-gpt61-terra"),
    ("codex:gpt-6-luna", "codex-gpt6-luna"), ("agy:gemini-helium-high", "gemini4-helium-high"),
]


@pytest.mark.parametrize("model,expected", [
    *EXACT,
    ("codex:gpt-6.3-astra", "codex-gpt6"), ("codex:gpt-6.1-sol", "codex-gpt6"),
    ("codex:gpt-5.6-sol", "codex-gpt56"), ("codex:gpt-5.6-luna", "codex-gpt56"),
    ("agy:gemini-4-neon-high", "gemini4-deep"), ("agy:gemini-4-carbon", "gemini4-deep"),
    ("agy:gemini-4-argon-low", "gemini4-deep"), ("agy:gemini-4-hydrogen", "gemini4-hydrogen"),
    ("gemini:gemini-4-hydrogen-preview", "gemini4-hydrogen"), ("deepseek-flash", "deepseek-flash"),
    *((name, "claude") for name in ("opus", "sonnet", "haiku", "fable", "claude:default", "opus[1m]",
                                    "claude-3-5-sonnet-20241022")),
    ("gemini:gemini-4-neon", ""), ("codex:gpt-5.60-sol", ""), ("codex:gpt-60", ""), ("unknown", ""), (None, ""),
])
def test_ordered_profiles(model, expected):
    profile = model_profiles.resolve(model)
    assert profile.id == expected
    assert bool(profile.text) == bool(expected)


@pytest.mark.parametrize("model,profile", EXACT)
def test_registered_overlay_and_explicit_comparison_arms(tmp_path, model, profile):
    treatment = model_profiles.candidate(model)
    assert model_profiles.resolve(" " + model + "[1m] ") == treatment
    session = ChatSession(tmp_path, tools="", model=model, isolated=True, system="Universal")
    assert session.overlay_id == profile
    assert session.resolved_instructions() == "Universal\n\n" + treatment.text
    control = ChatSession(tmp_path, tools="", model=model, isolated=True, system="Universal",
                          treatment=model_profiles.Treatment("", ""))
    assert not control.overlay_id and control.resolved_instructions() == "Universal"
    frozen = model_profiles.Treatment(profile, "An independently optimized instruction.")
    session = ChatSession(tmp_path, tools="", model=model, isolated=True, system="Universal", treatment=frozen)
    assert session.overlay_id == profile
    assert session.resolved_instructions() == "Universal\n\n" + frozen.instructions(model)
    assert treatment.text not in session.resolved_instructions()
    session.session_id = "private"
    session.close()
    assert not session.overlay_id and session.resolved_instructions() == "Universal" and session.session_id is None


def test_turn_metrics_ignore_output_and_reset_on_edits_and_new_turns(tmp_path):
    session = ChatSession(tmp_path, model="opus")
    check = Event("tool", "pytest private_case", {"tool": "Bash"})
    session._say = Mock(side_effect=[
        [check, check, Event("tool", "private_case", {"tool": "Edit"}), check,
         Event("tool", "pytest private_case", {"tool": "commandExecution", "item_id": "output"}),
         Event("error", "private_case")],
        [check, Event("done", "finished")],
    ])
    failed = list(session.say("private_case"))[-1].meta
    assert "private_case" not in json.dumps(failed)
    assert failed["tool_calls"] == 4 and failed["redundant_verify_ratio"] == 1 / 3
    assert list(session.say("again"))[-1].meta["redundant_verify_ratio"] == 0


def test_hook_model_fallbacks_and_managed_override(tmp_path, monkeypatch):
    monkeypatch.delenv("WIKI_AGENT_MODEL", raising=False)
    monkeypatch.delenv("WIKI_AGENT_MANAGED", raising=False)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    config = tmp_path / "config.toml"
    config.write_text('model = "gpt-6.2-sol"', encoding="utf-8")
    assert model_profiles.hook_model("codex", {}) == "codex:gpt-6.2-sol"
    assert model_profiles.hook_model("claude", {}) == "claude:default"
    config.write_text("model =", encoding="utf-8")
    assert model_profiles.hook_model("codex", {}) == ""
    monkeypatch.setenv("WIKI_AGENT_MODEL", "codex:gpt-5.6-luna")
    event = {"model": "gpt-6.2-sol"}
    assert model_profiles.hook_model("codex", event) == "codex:gpt-6.2-sol"
    monkeypatch.setenv("WIKI_AGENT_MANAGED", "1")
    assert model_profiles.hook_model("codex", event) == "codex:gpt-5.6-luna"


@pytest.mark.parametrize("isolated", [True, False])
def test_claude_prompt_file_is_fresh_and_private_to_each_spawn(tmp_path, monkeypatch, isolated):
    session = ChatSession(tmp_path, model="opus", isolated=isolated, system="Universal")
    before = session.system
    seen = []

    def capture(cmd, **options):
        flag = "--system-prompt-file" if isolated else "--append-system-prompt-file"
        path = Path(cmd[cmd.index(flag) + 1])
        seen.append((path, path.read_text(encoding="utf-8"), options["env"]["WIKI_AGENT_MODEL"]))
        raise OSError("captured")

    monkeypatch.setattr(chat_session, "cli_command", lambda name: [name])
    monkeypatch.setattr(chat_session.subprocess, "Popen", capture)
    for model in ("opus", "custom"):
        session.reconfigure(model, None)
        with pytest.raises(OSError, match="captured"):
            session._spawn()
        path, instructions, active = seen[-1]
        assert not path.exists() and active == model
        assert session.system == before and "wiki:model-profile" not in before
        assert instructions.startswith(before)
    assert model_profiles.resolve("opus").text in seen[0][1] and seen[1][1] == before


@pytest.mark.parametrize("tools", ["Read,Glob,Grep", "Bash,Read"])
def test_codex_start_resume_and_profile_switch(tmp_path, tools):
    session = ChatSession(tmp_path, model="codex:gpt-6.1-sol", system="Universal", choices=True, tools=tools)
    session._send = Mock()
    session._call = Mock(return_value={"config": {}, "thread": {"id": "thread"}})
    for model, effort, method in (("codex:gpt-6.1-sol", "", "thread/start"),
                                  ("codex:gpt-6.1-sol", "high", "thread/resume"),
                                  ("codex:gpt-6.1-terra", "medium", "thread/start"),
                                  ("codex:gpt-5.6-sol", "high", "thread/start")):
        session.reconfigure(model, effort)
        session._resume = session.session_id
        session._open_thread()
        call, params = session._call.call_args.args
        assert call == method
        assert params.get("threadId") == ("thread" if method == "thread/resume" else None)
        instructions = params["developerInstructions"]
        assert instructions.startswith(session.system + "\n\n" + model_profiles.resolve(model).text + session.asking)
        assert instructions.count("<!-- wiki:model-profile:") == 1
        assert ("Use repo_read" in instructions) == session.source_only
        assert params["sandbox"] == "read-only" and params["approvalPolicy"] == "never"


def test_codex_exec_keeps_isolation_and_passes_developer_instructions(tmp_path, monkeypatch):
    monkeypatch.setattr(chat_session, "cli_command", lambda name: [name])
    session = ChatSession(tmp_path, model="codex:gpt-5.6-sol", system="Universal", isolated=True)
    cmd = session._codex_command()
    assert "--ephemeral" in cmd and "--ignore-user-config" in cmd and "read-only" in cmd
    text = next(arg for arg in cmd if arg.startswith("developer_instructions="))
    assert json.loads(text.split("=", 1)[1]) == "Universal\n\n" + model_profiles.resolve(session.model).text


def test_frozen_arm_does_not_follow_catalog_changes_or_retry_capacity(tmp_path, monkeypatch):
    model = "codex:gpt-6.2-sol"
    frozen = model_profiles.Treatment("codex-gpt62-sol", "Frozen Sol guidance.")
    for opts in (dict(isolated=False), dict(resume="thread"), dict(tools="Bash")):
        with pytest.raises(ValueError):
            ChatSession(tmp_path, model=model, treatment=frozen, **({"isolated": True, "tools": ""} | opts))
    with pytest.raises(ValueError):
        ChatSession(tmp_path, tools="", model="codex:gpt-6-luna", isolated=True, treatment=frozen)
    session = ChatSession(tmp_path, tools="", model=model, isolated=True, treatment=frozen)
    monkeypatch.setattr(chat_session, "cli_command", lambda name: [name])
    with monkeypatch.context() as patch:
        patch.setattr(model_profiles, "candidate", lambda *_: pytest.fail("live candidate used"))
        cmd = session._codex_command()
        assert sum(arg.count(frozen.body) for arg in cmd) == 1
        session._say = Mock(return_value=[Event("error", "at capacity")])
        assert list(session.say("request"))[-1].kind == "error"
        session._say.assert_called_once()
    session.reconfigure("codex:gpt-6-luna", "medium")
    assert session.overlay_id == "codex-gpt6-luna"
    assert session.resolved_instructions() == model_profiles.resolve(session.model).text


def test_interactive_arm_has_confined_tools_and_rebuilds_the_frame(tmp_path, monkeypatch):
    subprocess.run(["git", "init", "-q", tmp_path], check=True)
    monkeypatch.setattr(chat_session, "cli_command", lambda name: [name])
    sol = "codex:gpt-6.2-sol"
    profile = model_profiles.resolve(sol)
    options = dict(model=sol, isolated=True, write=True, treatment=profile.freeze())
    for extra in ({"bypass": True}, {"local_reads": True}, {"resume": "old"}):
        with pytest.raises(ValueError):
            ChatSession(tmp_path, **options, **extra)
    chat = ChatSession(tmp_path, system="Task", **options)
    if os.name == "nt":
        chat._env["PATH"] = r"C:\Windows\System32;C:\Microsoft\WindowsApps\PowerShell;C:\Microsoft\WindowsApps"
        assert chat._cli_environment()["PATH"] == r"C:\Windows\System32"
    cmd = chat._codex_command()
    assert "workspace-write" in cmd and "danger-full-access" not in cmd
    for feature in ("shell_tool", "unified_exec"):
        assert ("--enable", feature) in zip(cmd, cmd[1:])
    assert ('windows.sandbox="unelevated"' in cmd) == (os.name == "nt")
    assert "sandbox_workspace_write.exclude_slash_tmp=true" in cmd
    assert "sandbox_workspace_write.exclude_tmpdir_env_var=true" in cmd
    assert "--ephemeral" in cmd and "--no-subagents" in cmd and "--ignore-user-config" in cmd
    assert chat.resolved_instructions() == "Task\n\n" + profile.text
    chat.system += "\n" + profile.text
    chat.reconfigure("agy:gemini-4-neon-high", None)
    rebuilt = chat._agy_instructions()
    assert profile.text not in rebuilt and rebuilt.count("<!-- wiki:model-profile:") == 1
    assert model_profiles.resolve(chat.model).text in rebuilt and not chat._agy_direct_bypass()


@pytest.mark.parametrize("model", ["codex:gpt-6.2-sol", "codex:gpt-6.1-terra", "codex:gpt-6-luna",
                                   "codex:gpt-6.3-astra"])
def test_codex_advice_resets_on_edits_and_failures_and_is_bounded(tmp_path, model):
    subprocess.run(["git", "init", "-q", tmp_path], check=True)
    chat = ChatSession(tmp_path, model=model, write=True)
    chat.steer = Mock()
    request, guard = chat._prepare_cli_turn("Files in scope: a.py, b.py", False)
    assert "2 named file" in request

    def advice(**event):
        return [e.meta["guard"] for e in chat._codex_advice(guard, event)]

    check = dict(type="commandExecution", command="python -m pytest a.py", exitCode=0)
    assert not advice(**check)
    (tmp_path / "a.py").touch()
    assert not advice(**check)
    assert not advice(**dict(check, exitCode=1))
    assert not advice(**check)
    assert not advice(type="fileChange", changes=[{"path": "a.py"}])
    assert not advice(**check)
    assert advice(**check) == ["repeat"]
    assert not advice(**check)
    assert not advice(type="fileChange", status="failed", changes=[{"path": "other.py"}])
    assert advice(type="fileChange", changes=[{"path": "other.py"}]) == ["scope"]
    assert chat.steer.call_count == 2
    chat.reconfigure("codex:gpt-5.6-sol", None)
    assert chat._prepare_cli_turn("text", False) == ("text", None)


def test_codex_detects_shell_scope_drift_without_blaming_preexisting_work(tmp_path):
    subprocess.run(["git", "init", "-q", tmp_path], check=True)
    chat = ChatSession(tmp_path, model="codex:gpt-6.1-terra", write=True)
    chat.steer = Mock()
    (tmp_path / "existing.py").write_text("dirty", encoding="utf-8")
    _, guard = chat._prepare_cli_turn("Files in scope: a.py", False)
    event = dict(type="command_execution", command="python edit.py", exit_code=0)
    (tmp_path / "a.py").touch()
    assert not list(chat._codex_advice(guard, event))
    (tmp_path / "other.py").touch()
    alert, = chat._codex_advice(guard, event)
    assert alert.meta["guard"] == "scope"
    assert not list(chat._codex_advice(guard, event))
    chat.steer.assert_called_once()


@pytest.mark.parametrize("prompt", ["Make the edit", "Files in scope:\n- a.py", "Files in scope: a.py"])
@pytest.mark.parametrize("isolated", [False, True])
def test_codex_shell_edits_invalidate_passes_even_after_scope_advice(tmp_path, prompt, isolated):
    subprocess.run(["git", "init", "-q", tmp_path], check=True)
    chat = ChatSession(tmp_path, model="codex:gpt-6.2-sol", write=True, isolated=isolated)
    chat.steer = Mock()
    helper = tmp_path / "helper.py"
    helper.write_text("original", encoding="utf-8")
    _, guard = chat._prepare_cli_turn(prompt, False)

    def alerts(command):
        item = (dict(type="command_execution", command=command, exit_code=0) if isolated else
                dict(type="commandExecution", command=command, exitCode=0))
        return [e.meta["guard"] for e in chat._codex_advice(guard, item)]

    scoped = prompt == "Files in scope: a.py"
    if scoped:
        (tmp_path / "other.py").touch()
        assert alerts("update") == ["scope"]
    assert not alerts("pytest")
    old = helper.stat().st_mtime_ns
    helper.write_text("changed", encoding="utf-8")
    os.utime(helper, ns=(old, old + 2_000_000_000))
    assert not alerts("update")
    assert not alerts("pytest")
    assert chat.steer.call_count == (0 if isolated else int(scoped))
    assert not alerts("inspect")
    assert alerts("pytest") == ["repeat"]
    assert chat.steer.call_count == (0 if isolated else 1 + int(scoped))


def test_codex_discards_passes_when_shell_edits_cannot_be_observed(tmp_path):
    guard = model_profiles.CodexGuard(tmp_path, "Make the edit")
    guard._outside = Mock(side_effect=[{}, None, {}, {}])
    passed = dict(check="target", passed=True)
    assert guard.check(passed) is None
    assert guard.check(dict(check="", passed=True)) is None
    assert guard.check(passed) is None
    assert guard.check(passed)[0] == "repeat"


def test_isolated_codex_guard_selects_only_the_active_arm(tmp_path):
    subprocess.run(["git", "init", "-q", tmp_path], check=True)
    model = "codex:gpt-6.2-sol"
    request = "Files in scope: a.py"
    for treatment in (model_profiles.Treatment("", ""), model_profiles.resolve(model).freeze()):
        chat = ChatSession(tmp_path, model=model, write=True, isolated=True, treatment=treatment)
        text, guard = chat._prepare_cli_turn(request, False)
        assert (text != request) == bool(treatment.id)
        events = [dict(type="command_execution", command="pytest", exit_code=0)] * 2
        events.append(dict(type="file_change", changes=[dict(path="other.py")]))
        alerts = [ev.meta["guard"] for item in events for ev in chat._codex_advice(guard, item)]
        assert alerts == (["repeat", "scope"] if treatment.id else [])


@pytest.mark.parametrize("model", ["agy:gemini-4-neon-medium", "agy:gemini-helium-high"])
@pytest.mark.parametrize("arm", ["normal", "neutral", "frozen"])
def test_gemini_reconciles_once_in_the_same_write_turn(tmp_path, model, arm):
    subprocess.run(["git", "init", "-q", tmp_path], check=True)
    treatment = {"normal": None, "neutral": model_profiles.Treatment("", ""),
                 "frozen": model_profiles.resolve(model).freeze()}[arm]
    chat = ChatSession(tmp_path, model=model, write=True, isolated=arm != "normal", treatment=treatment)
    chat._agy_hook_prefixes = Mock(return_value=([], []))
    chat._agy_hook = Mock(return_value=(None, ""))
    chat._agy_policy = Mock(bound=True, wiring_fault="", waiting=False, observe_checks=True)
    chat._finish_agy_turn = Mock()
    chat._agy_session = Mock(model=model.removeprefix("agy:"))
    messages = []

    def prompt(text, on_update, **kwargs):
        messages.append(text)
        on_update(dict(sessionUpdate="agent_message_chunk", content=dict(type="text", text="1. Edit\n2. Test")))
        on_update(dict(sessionUpdate="tool_call", kind="read"))
        on_update(dict(sessionUpdate="agent_message_chunk", content=dict(type="text", text="1. a.py\nDONE")))
        return dict(stopReason="end_turn", usage=dict(inputTokens=7, outputTokens=2))

    chat._agy_session.prompt = prompt
    events = list(chat._say_agy("Files in scope: a.py", threading.Event(), timeout=5))
    expected = 1 if arm == "neutral" else 2
    assert len(messages) == expected and events[-1].kind == "done" and events[-1].text == "1. a.py\nDONE"
    assert events[-1].meta["tokens"] == {"in": 7 * expected, "out": 2 * expected}
    assert [e.meta["guard"] for e in events if "guard" in e.meta] == ["reconcile"] * (expected - 1)
    assert chat._agy_policy.completion_check is None


def test_gemini_accepts_verified_prose_but_rechecks_gaps_and_stale_results(tmp_path):
    check = model_profiles.GeminiCheck(tmp_path, "Files in scope: a.py")
    check.items = {"1", "2"}
    (tmp_path / "a.py").touch()
    check.text = "Updated a.py. All tests passed.\nDONE"
    assert check.missing()
    check.record_check(dict(check="pytest", passed=True))
    assert not check.missing()
    check.text = "1: Updated a.py\nDONE"
    assert check.missing()
    check.text = "1: Updated a.py\n2: Tests passed\nDONE"
    assert not check.missing()
    check.record_edit()
    assert check.missing()
    check.record_check(dict(check="pytest", passed=False))
    assert check.missing()
    check.record_check(dict(check="pytest", passed=True))
    check.text = "Updated a.py. Tests not run.\nDONE"
    assert check.missing()


def test_gemini_check_distinguishes_missing_evidence_and_empty_edits_from_blockers(tmp_path):
    check = model_profiles.GeminiCheck(tmp_path, "Files in scope: a.py")
    check.observe(dict(sessionUpdate="agent_message_chunk", content=dict(type="text", text="1. Edit\n2. Test")))
    check.observe(dict(sessionUpdate="tool_call", kind="edit"))
    check.text = "1. Updated a.py\n2. 4 tests passed\nDONE"
    assert check.missing()
    (tmp_path / "a.py").write_bytes(b"pass\n")
    assert not check.missing()
    check.text = "1. Updated a.py\nDONE"
    assert check.missing()
    check.text = "1. Updated a.py\n2. Not tested\nDONE"
    assert check.missing()
    check.text = "Updated the first file only.\nINCOMPLETE"
    assert not check.missing()
    check.text = '```done-report\n[{"pass":true,"evidence":"pytest passed"},{"pass":true,"evidence":""}]\n```'
    assert check.missing()
    check.text = check.text.replace('""', '"observed"')
    assert not check.missing()
    assert ChatSession(tmp_path, model="agy:gemini-4-neon-medium")._completion_check("request") is None


def test_stalled_experiment_records_original_profile_once_after_close(tmp_path):
    arm = model_profiles.Treatment("gemini4-helium-high", "Frozen.")
    session = ChatSession(tmp_path, tools="", model="agy:gemini-helium-high", isolated=True, treatment=arm)

    def stall(*args):
        session.close()
        yield Event("error", "timeout", {"acp_prompt_timeout": True})

    session._say = Mock(side_effect=stall)
    event, = session.say("request")
    session._say.assert_called_once()
    assert event.meta["model_profile_id"] == arm.id and not session.overlay_id
    assert not session.resolved_instructions()


def test_invalid_completion_flags_stay_unknown_at_exit():
    for value, expected in [(True, True), (False, False), (1, None), ("private", None), (None, None)]:
        assert tracing.turn_fields({"false_done_flag": value})["false_done_flag"] is expected


@pytest.mark.parametrize("model,profile", [("opus", "claude"), ("deepseek-flash", "deepseek-flash"),
                                           ("agy:gemini-helium-high", "gemini4-helium-high")])
def test_frozen_control_and_treatment_replace_ambient_profile(tmp_path, model, profile):
    for arm in (model_profiles.Treatment("", ""), model_profiles.Treatment(profile, "Frozen only.")):
        session = ChatSession(tmp_path, tools="", model=model, isolated=True, system="Base", treatment=arm)
        instructions = session._agy_instructions() if session.is_agy else session.resolved_instructions()
        assert instructions.count("Frozen only.") == instructions.count("<!-- wiki:model-profile:") == bool(arm.id)


@pytest.mark.parametrize("new", ["codex:gpt-5.6-sol", "agy:gemini-4-carbon", "sonnet", "codex:unknown"])
def test_only_clean_history_crosses_a_switch(tmp_path, new):
    old = model_profiles.resolve("codex:gpt-6.1-sol").text
    session = ChatSession(tmp_path, model="codex:gpt-6.1-sol", resume="old", system="Universal " + old)
    original = session.system
    assert original.startswith("Universal") and "wiki:model-profile" not in original
    session._say = Mock(side_effect=[[Event("done", "first " + old + " result")],
                                     [Event("done", "second")], [Event("done", "third")]])
    list(session.say("task " + old + "x" * 5950 + "<!-- wiki:model-profile:orphan -->"))
    session._omm_due = False
    session.close = Mock()
    session.reconfigure(new, "high")
    session.close.assert_called_once()
    assert session._resume is session.session_id is None and session._omm_due
    assert session.system == original and session.overlay_id == model_profiles.resolve(new).id
    assert old not in session.resolved_instructions()
    list(session.say("next"))
    prompt = session._say.call_args.args[0]
    assert all(fact in prompt for fact in ("task", "first", "result", "next"))
    assert "wiki:model-profile" not in prompt and "Batch independent reads" not in prompt
    list(session.say("more"))
    assert session._say.call_args.args[0] == "more"


def test_antigravity_worker_and_hook_identity_follow_the_profile(tmp_path):
    (tmp_path / ".git").mkdir()
    chat = ChatSession(tmp_path, model="agy:gemini-4-neon-high", system="Universal", resume="old")
    chat._agy_hook = Mock(return_value=(None, ""))
    for model in (chat.model, "agy:gemini-helium-high", "agy:gemini-4-hydrogen"):
        chat.reconfigure(model, None)
        text = chat._agy_instructions("granted")
        assert "Managed Execution Boundary" in text and chat.system in text
        assert text.endswith(model_profiles.resolve(model).text) and text.count("<!-- wiki:model-profile:") == 1
        chat._agy_hook_prefixes("request")
        start, submit, _ = chat._agy_hook.call_args_list[-3:]
        assert start.args[0] == "SessionStart" and submit.args[1] == "inject.py"
        assert submit.args[2][-2:] == ["--host", "agy"] and submit.args[3]["model"] == model
    assert chat.session_id is chat._resume is None


def test_acp_without_system_append_never_replays_the_profile_as_user_text(tmp_path):
    from agent.antigravity_acp import Session

    init = {"jsonrpc": "2.0", "id": 1, "result": {"protocolVersion": 1, "agentCapabilities": {}}}
    writer = io.BytesIO()
    session = Session([writer, io.BytesIO(json.dumps(init).encode() + b"\n"), io.BytesIO()])
    with pytest.raises(ValueError, match="systemPrompt.append"):
        session.open(tmp_path, None, "gemini-4-carbon", instructions=model_profiles.resolve("agy:gemini-4-carbon").text)
    assert json.loads(writer.getvalue())["method"] == "initialize"


def test_work_session_reuses_the_worker_but_discards_an_incompatible_thread(tmp_path, monkeypatch):
    from main import specs

    subprocess.run(["git", "init", "-q", tmp_path], check=True)
    monkeypatch.setattr(work, "_sessions", {})
    monkeypatch.setattr(work, "LOGS", tmp_path / "logs")
    monkeypatch.setattr(specs, "owner", lambda path: None)
    monkeypatch.setattr(specs, "system", lambda path: "Task")
    first = work.session(tmp_path, "codex:gpt-6.2-sol", "")
    first.session_id = "thread"
    first._omm_due = False
    assert work.session(tmp_path, first.model, "high") is first and first.session_id == "thread"
    assert work.session(tmp_path, "codex:gpt-5.6-luna", "high") is first
    assert first.session_id is None and first._omm_due and first.overlay_id == "codex-gpt56"
    first._say = Mock(return_value=[Event("done", "ok")])
    list(first.say("continue work"))
    text = first._say.call_args.args[0]
    assert "current task" in text and text.endswith("continue work") and "wiki:model-profile" not in text


def test_provider_only_records_do_not_bypass_profile_checks():
    rows = [{"role": "assistant", "provider": "claude", "session_id": "legacy"}]
    assert query.resumable(rows, "claude", "sonnet") == "legacy"
    assert query.resumable(rows, "claude", "custom") is None
    rows[0]["provider"] = "codex"
    assert query.resumable(rows, "codex", "codex:gpt-6.1-sol") is None


def test_saved_model_and_refusal_history_use_the_actual_profile():
    rows = [{"role": "assistant", "provider": "codex", "session_id": "old", "model": "gpt-6.1-sol"}]
    assert query.resumable(rows, "codex", "codex:gpt-6.3-astra") == "old"
    assert query.resumable(rows, "codex", "codex:gpt-6.2-sol") is None
    assert query.resumable(rows, "codex", "codex:gpt-5.6-luna") is None
    rows[0].update(actual_model="opus", text="progress " + model_profiles.resolve("opus").text)
    assert query.resumable(rows, "codex", "codex:gpt-6.3-astra") is None
    assert query.resumable(rows, "claude", "sonnet") == "old"
    history = work.handoff(rows, "codex")
    assert "progress" in history and "task.what" not in history and "wiki:model-profile" not in history


@pytest.mark.parametrize("model", [None, "gemini-4-hydrogen-preview", "other"])
def test_native_gemini_instructions_are_outside_the_verdict_and_media(monkeypatch, model):
    request = Mock(return_value=io.BytesIO(b"{}"))
    monkeypatch.setattr(oneshot_ear.urllib.request, "urlopen", request)
    parts = [{"text": "Return JSON"}]
    if model is None:
        schema = oneshot_ear.SCHEMA
        oneshot_ear.ask("test", parts, schema)
    else:
        schema = oneshot_watch.verdict_schema({})
        oneshot_watch.ask("test", model, "low", parts, schema)
    body = json.loads(request.call_args.args[0].data)
    assert body["contents"] == [{"role": "user", "parts": parts}]
    assert body["generationConfig"]["responseJsonSchema"] == schema
    assert body["generationConfig"]["responseMimeType"] == "application/json"
    if model == "other":
        assert "systemInstruction" not in body
    else:
        assert body["systemInstruction"]["parts"] == [{"text": model_profiles.resolve("gemini:gemini-4-hydrogen").text}]


@pytest.mark.parametrize("given", [None, 2048])
def test_oneshot_build_limits_only_default_codex_tool_history(tmp_path, given, monkeypatch):
    monkeypatch.setattr(chat_session, "cli_command", lambda name: [name])
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    session = ChatSession(tmp_path, write=True, model="codex:gpt-6.3-astra",
                          env={"WIKI_AGENT_ROLE": "build", "ONESHOT_LISTEN_PYTHON": "python"})
    session._send = Mock()
    session._call = Mock(return_value={"config": {"tool_output_token_limit": given}, "thread": {"id": "new"}})
    session._codex_command()
    for resume in (None, "new"):
        session._resume = resume
        session._open_thread()
        _, params = session._call.call_args.args
        assert params.get("config", {}) == ({"tool_output_token_limit": 4096} if given is None else {})
        assert params["model"] == "gpt-6.3-astra"
