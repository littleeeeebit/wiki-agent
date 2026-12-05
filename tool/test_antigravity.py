"""Native failure-path acceptance remains open; these checks never start agy."""

import io
import json
import os
import subprocess
import sys

import pytest

import apply
from agent import ChatSession, antigravity


def wired(repo):
    settings = {"unrelated": {"enabled": False}}
    apply.configure(settings, repo, None, sys.executable, "agy")
    path = repo / antigravity.FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(settings), encoding="utf-8")
    return settings


def event(repo, tool, args=None):
    return {"cwd": str(repo), "workspacePaths": [str(repo)],
            "toolCall": {"name": tool, "args": args or {}}}


def test_workspace_wiring_is_idempotent_and_preserves_unrelated_profiles(tmp_path):
    settings = wired(tmp_path)
    assert settings["unrelated"] == {"enabled": False}
    assert apply.configure(settings, tmp_path, None, sys.executable, "agy") == []
    antigravity.checked(tmp_path)
    assert apply.wiring_drift(tmp_path, ("agy",)) == []
    settings[antigravity.PROFILE]["PreToolUse"][0]["matcher"] = "read_file"
    assert apply.drift(settings, tmp_path, "agy")
    with pytest.raises(ValueError):
        apply.configure({}, None, None, sys.executable, "agy")


def test_an_existing_profile_name_is_not_permission_to_overwrite_it(tmp_path):
    settings = {antigravity.PROFILE: {"PreToolUse": [{"hooks": [
        {"command": f'"python" "audit.py" --watch "{antigravity.GUARD.as_posix()}"'}]}]}}
    before = json.dumps(settings)
    with pytest.raises(ValueError):
        apply.configure(settings, tmp_path, None, sys.executable, "agy")
    assert json.dumps(settings) == before


def test_session_policies_survive_concurrent_roles_and_are_retired_with_their_owner(tmp_path):
    wired(tmp_path)
    first = ChatSession(tmp_path, tools="Read,Glob,Grep", model="agy:gemini-example")
    second = ChatSession(tmp_path, tools="Read,Glob,Grep,WebSearch,WebFetch", model="agy:gemini-example")
    try:
        one, two = first._bind_antigravity(), second._bind_antigravity()
        assert one.path != two.path and one.server != two.server
        assert "WebSearch" not in antigravity.loaded(one.env)["tools"]
        assert "WebSearch" in antigravity.loaded(two.env)["tools"]
        first.close()
        assert not one.path.exists() and two.path.is_file()
        two.path.write_text("{}", encoding="utf-8")
        with pytest.raises(ValueError):
            antigravity.loaded(two.env)
    finally:
        first.close()
        second.close()


def test_missing_guard_or_wiring_prevents_binding_a_managed_process(tmp_path, monkeypatch):
    chat = ChatSession(tmp_path, tools="Read,Glob,Grep", model="agy:gemini-example")
    with pytest.raises(FileNotFoundError):
        chat._bind_antigravity()
    wired(tmp_path)
    monkeypatch.setattr(antigravity, "GUARD", tmp_path / "absent_guard.py")
    with pytest.raises(ValueError):
        chat._bind_antigravity()
    assert chat._agy_policy is None and chat._proc is None


@pytest.mark.parametrize("tool,args", [
    ("run_command", {"CommandLine": "write something"}),
    ("write_file", {"Path": "unchanged.txt", "Content": "changed"}),
    ("read_file", {"Path": ".env"}),
    ("call_mcp_tool", {"ServerName": "inherited", "ToolName": "write"}),
])
def test_read_roles_refuse_native_tools_and_inherited_connectors(tmp_path, tool, args):
    with antigravity.Policy(tmp_path, "Read,Glob,Grep", False, None) as held:
        assert antigravity.decision(event(tmp_path, tool, args), held.data)["decision"] == "deny"


@pytest.mark.parametrize("tools,write,bypass,verification", [
    ("Read,Glob,Grep", False, False, False),
    ("Read,Glob,Grep,WebSearch,WebFetch", False, False, False),
    ("", True, False, False),
    ("", True, True, False),
    ("", False, False, True),
])
def test_healthy_guard_denies_native_messaging_and_delegation_for_every_grant(
        tmp_path, tools, write, bypass, verification):
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", str(repo)], check=True, capture_output=True)
    if verification:
        subprocess.run(["git", "-C", str(repo), "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                        "commit", "-q", "--allow-empty", "-m", "Fixture"], check=True, capture_output=True)
        tree = tmp_path / "repo-worktrees" / "role"
        subprocess.run(["git", "-C", str(repo), "worktree", "add", "-q", str(tree)],
                       check=True, capture_output=True)
        repo = tree
    wired(repo)
    chat = ChatSession(repo, tools=tools, write=write, bypass=bypass,
                       verification=tmp_path / "artifacts" if verification else None,
                       model="agy:gemini-example")
    try:
        held = chat._bind_antigravity()
        env = {**os.environ, **held.env, "WIKI_AGENT_MANAGED": "1"}
        for tool in ("send_message", "invoke_subagent", "define_subagent", "manage_subagents"):
            result = subprocess.run([sys.executable, str(antigravity.GUARD)],
                                    input=json.dumps(event(repo, tool)), env=env, capture_output=True,
                                    text=True, encoding="utf-8", errors="replace", timeout=15)
            assert result.returncode == 0 and not result.stderr
            assert json.loads(result.stdout)["decision"] == "deny"
        journal = held.path.with_name("decisions.jsonl").read_text(encoding="utf-8").splitlines()
        assert [json.loads(line) for line in journal] == [
            {"tool": tool, "decision": "deny"}
            for tool in ("send_message", "invoke_subagent", "define_subagent", "manage_subagents")]
    finally:
        chat.close()


def test_only_the_process_bound_read_server_receives_the_native_read_grant(tmp_path):
    with antigravity.Policy(tmp_path, "Read,Glob,Grep", False, None) as held:
        assert antigravity.decision(event(tmp_path, "call_mcp_tool", {
            "ServerName": held.server, "ToolName": "repo_read"}), held.data)["decision"] == "auto_approve"


def test_coding_and_verification_have_distinct_write_roots(tmp_path):
    repo, artifacts = tmp_path / "repo", tmp_path / "verification"
    repo.mkdir()
    artifacts.mkdir()
    for writing, verification, target, expected in (
        (True, None, repo / "code.py", "force_ask"),
        (True, None, tmp_path / "outside.py", "deny"),
        (False, artifacts, repo / "code.py", "deny"),
        (False, artifacts, artifacts / "result.json", "force_ask"),
        (True, None, repo / ".agents/hooks.json", "deny"),
    ):
        with antigravity.Policy(repo, "Read,Glob,Grep,Edit,Write", writing, verification) as held:
            assert antigravity.decision(event(repo, "edit_file", {"Path": str(target)}), held.data)["decision"] == expected


def test_missing_policy_returns_native_denial_and_never_leaks_its_exception(tmp_path):
    env = {**os.environ, "WIKI_AGENT_MANAGED": "1", antigravity.POLICY: str(tmp_path / "absent"),
           antigravity.DIGEST: "a" * 64}
    result = subprocess.run([sys.executable, str(antigravity.GUARD)], input=json.dumps(event(tmp_path, "write_file")),
                            env=env, capture_output=True, text=True, encoding="utf-8", timeout=15)
    assert result.returncode == 0
    assert json.loads(result.stdout)["decision"] == "deny"
    assert not result.stderr and "absent" not in result.stdout


def test_app_served_reads_use_the_tracked_inventory_and_recheck_the_policy(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True, capture_output=True)
    (tmp_path / "known.txt").write_text("distinctive source detail", encoding="utf-8")
    (tmp_path / ".env").write_text("PRIVATE_TEST_VALUE", encoding="utf-8")
    subprocess.run(["git", "-C", str(tmp_path), "add", "known.txt", ".env"], check=True, capture_output=True)
    with antigravity.Policy(tmp_path, "Read,Glob,Grep", False, None) as held:
        source = "\n".join(json.dumps({"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": {
            "name": "repo_read", "arguments": {"path": name}}}) for i, name in enumerate(("known.txt", ".env")))
        output = io.StringIO()
        antigravity.serve_reads(held.env, io.StringIO(source), output)
        responses = [json.loads(line) for line in output.getvalue().splitlines()]
        assert "distinctive source detail" in responses[0]["result"]["content"][0]["text"]
        assert "error" in responses[1] and "PRIVATE_TEST_VALUE" not in output.getvalue()
        held.path.unlink()
        output = io.StringIO()
        antigravity.serve_reads(held.env, io.StringIO(source), output)
        assert all("error" in json.loads(line) for line in output.getvalue().splitlines())


@pytest.mark.parametrize("resume", [None, "saved-agy-session"])
def test_no_gemini_selection_can_fall_through_to_claude_before_enforcement_is_proven(tmp_path, resume):
    chat = ChatSession(tmp_path, model="agy:gemini-example", resume=resume)
    with pytest.raises(RuntimeError, match="ACP"):
        chat.ensure()
    assert chat._proc is None and chat.session_id == resume
