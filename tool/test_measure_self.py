"""A build session's own measurement refused (`measure_self`, plan 15b)."""

import json
import os
import subprocess

import pytest

import measure_self

CONTRACT = "runner build && runner scripts/measure.mjs {out}"


@pytest.fixture
def tree(tmp_path, monkeypatch):
    """A worktree whose measurement plan runs a declared tool, `runner`, recorded at its found path."""

    exe = tmp_path / "bin" / "runner.exe"
    exe.parent.mkdir()
    exe.write_bytes(b"")
    top = tmp_path / "work"
    (top / ".wiki").mkdir(parents=True)
    monkeypatch.setenv("WIKI_AGENT_ROLE", "build")
    monkeypatch.setenv("PATH", f"{exe.parent}{os.pathsep}{os.environ['PATH']}")   # the agent's shell finds it too
    return top, exe


def call(tool, command, top, contract=CONTRACT, exe=None, host="claude"):
    recorded = {"runner": str(exe)} if exe else {}
    payload = {"tool_name": tool, "tool_input": {"command": command}, "cwd": str(top)}
    return measure_self.judged(payload, host, contract, str(top), recorded)


@pytest.mark.parametrize("tool,host", [("Bash", "claude"), ("PowerShell", "codex")])
def test_owner_exclusions_apply_before_local_tests_but_allow_removal(tree, monkeypatch, tool, host):
    top, _ = tree
    subprocess.run(["git", "init", "-q", str(top)], check=True)
    monkeypatch.setenv("WIKI_AGENT_SOURCE_EXCLUSIONS", json.dumps({
        "names": ["legacy.example", "OLD_KEY"], "runners": ["gradlew.bat test -Preport={report}"]}))

    def denied(command):
        payload = {"tool_name": tool, "tool_input": {"command": command}, "cwd": str(top)}
        return ((measure_self.verdict(payload, host) or {}).get("hookSpecificOutput") or {}).get("permissionDecision")

    fixture = top / "Restored.kt"
    fixture.write_text("credential('OLD_KEY')", encoding="utf-8")
    assert denied("rg 'legacy.example' .") is None
    assert denied("curl https://api.legacy.example/books") == "deny"
    assert denied("./gradlew.bat :core:jvmTest --tests Restored") == "deny"
    fixture.write_text("safe", encoding="utf-8")
    assert denied("./gradlew.bat :core:jvmTest --tests Restored") is None


@pytest.mark.parametrize("tool,command", [
    ("Bash", "ONESHOT_MEASURE=auto node x.mjs"),
    ("Bash", "cd a && oneshot_measure=owner node x.mjs"),
    ("Bash", "export ONESHOT_MEASURE=auto"),
    ("Bash", "env ONESHOT_MEASURE=auto node x.mjs"),
    ("PowerShell", "$env:ONESHOT_MEASURE = 'auto'"),
    ("PowerShell", "$Env:oneshot_measure='auto'; node x.mjs"),
    ("PowerShell", "[Environment]::SetEnvironmentVariable('ONESHOT_MEASURE', 'auto')"),
    ("PowerShell", "cmd /c set ONESHOT_MEASURE=auto"),
    ("PowerShell", "setx ONESHOT_MEASURE auto"),
    ("PowerShell", "$env:ONESHOT_MEASURE += 'auto'"),
    ("PowerShell", "${env:ONESHOT_MEASURE} = 'auto'"),
    ("PowerShell", "$env:ONESHOT_MEASURE ??= 'auto'"),
    ("PowerShell", "Set-Item env:ONESHOT_MEASURE auto"),
    ("PowerShell", "Set-Item -Path 'env:ONESHOT_MEASURE' -Value auto"),
    ("PowerShell", "New-Item -Path Env:\\ONESHOT_MEASURE -Value 1"),
    ("PowerShell", "New-Item -Path env: -Name ONESHOT_MEASURE -Value 1"),
    ("PowerShell", "Set-Item -LiteralPath:env:ONESHOT_MEASURE auto -Force"),
])
def test_each_spelling_of_the_variable_is_refused(tree, tool, command):
    assert "ONESHOT_MEASURE" in call(tool, command, tree[0])


def test_the_contracts_command_is_refused_as_the_server_renders_it(tree):
    top, exe = tree
    assert call("Bash", "runner scripts/measure.mjs C:/out", top, exe=exe)
    assert call("Bash", "cd sub && runner scripts/measure.mjs /tmp/o", top, exe=exe)   # inside a chain of its own
    assert call("Bash", "timeout 900 runner scripts/measure.mjs /tmp/o", top, exe=exe)
    # The recorded path, called with PowerShell's call operator, is the same program.
    assert call("PowerShell", f"& '{exe}' scripts/measure.mjs C:\\o", top, exe=exe)
    assert call("Bash", f"'{exe.as_posix()}' scripts/measure.mjs C:/o", top, exe=exe)


def test_an_attached_out_matches_only_with_a_value_in_its_place(tree):
    top, exe = tree
    contract = "runner scripts/measure.mjs --out={out}"
    assert call("Bash", "runner scripts/measure.mjs --out=C:/x", top, contract, exe)
    assert not call("Bash", "runner scripts/measure.mjs --out=", top, contract, exe)
    assert not call("Bash", "runner scripts/measure.mjs --dir=C:/x", top, contract, exe)   # another option there


def test_a_search_for_the_name_is_no_assignment(tree):
    top = tree[0]
    assert not call("Bash", 'grep -n "ONESHOT_MEASURE=" scripts/measure.mjs', top)
    assert not call("PowerShell", "Select-String -Pattern '$env:ONESHOT_MEASURE =' scripts/measure.mjs", top)
    assert not call("Bash", "rg 'export ONESHOT_MEASURE' docs", top)
    assert not call("PowerShell", "Select-String -Pattern \"SetEnvironmentVariable('ONESHOT_MEASURE'\" src", top)
    assert not call("Bash", "echo ONESHOT_MEASURE=auto", top)   # an argument, not an assignment
    assert not call("Bash", "npm ci  # the server sets ONESHOT_MEASURE=auto, never this session", top)
    assert not call("PowerShell", "<# never: $env:ONESHOT_MEASURE = 'auto' #> npm ci", top)
    assert not call("PowerShell", "<# it's\n[Environment]::SetEnvironmentVariable('ONESHOT_MEASURE', 1) #> npm ci", top)
    assert not call("PowerShell", "$env:ONESHOT_MEASURE -eq 'auto'", top)   # a comparison reads it
    assert not call("PowerShell", "Write-Output Set-Item env:ONESHOT_MEASURE", top)   # printed, never run
    assert not call("PowerShell", "Get-Item env:ONESHOT_MEASURE", top)
    assert not call("PowerShell", "Set-Item env:OTHER_SETTING 'env:ONESHOT_MEASURE'", top)   # only its value
    assert not call("PowerShell", "Set-Content -Path notes.txt -Value env:ONESHOT_MEASURE", top)
    assert not call("PowerShell", "Set-Item -Path env:OTHER env:ONESHOT_MEASURE", top)   # the positional is the value
    assert call("PowerShell", "Set-Item -Verbose env:ONESHOT_MEASURE auto", top)   # a switch takes no value
    assert call("Bash", "bash -c 'ONESHOT_MEASURE=auto node x.mjs'", top)   # a nested shell's text assigns it


def test_a_name_the_agents_shell_finds_elsewhere_is_another_program(tree, tmp_path, monkeypatch):
    top, exe = tree
    other = tmp_path / "other" / "runner.exe"
    other.parent.mkdir()
    other.write_bytes(b"")
    monkeypatch.setenv("PATH", f"{other.parent}{os.pathsep}{os.environ['PATH']}")
    assert not call("Bash", "runner scripts/measure.mjs C:/o", top, exe=exe)   # the server runs the recorded one
    assert call("Bash", f"'{exe.as_posix()}' scripts/measure.mjs C:/o", top, exe=exe)


def test_a_worktree_program_the_server_renders_as_its_path_is_matched(tree):
    top = tree[0]
    (top / "tools").mkdir()
    exe = top / "tools" / "measure.exe"
    exe.write_bytes(b"")
    contract = "tools/measure.exe {out}"   # resolved by the server to the worktree file, never through `PATH`
    assert call("Bash", f"'{exe.as_posix()}' C:/o", top, contract)
    assert call("PowerShell", f"& '{exe}' C:\\o", top, contract)
    assert not call("Bash", f"'{exe.as_posix()}'", top, contract)


def test_the_chains_build_step_a_read_and_other_programs_pass(tree):
    top, exe = tree
    assert not call("Bash", "runner build", top, exe=exe)
    assert not call("Bash", "cat .wiki/measure.json scripts/measure.mjs", top, exe=exe)
    assert not call("Bash", "runner scripts/measure.mjs", top, exe=exe)   # no folder: not the measuring call
    assert not call("Bash", "runner scripts/other.mjs C:/o", top, exe=exe)
    assert not call("Bash", "python -m pytest tests/test_measure.py", top, exe=exe)   # a test setting it in code
    assert not call("Bash", "runner scripts/measure.mjs C:/o", top, contract=None, exe=exe)   # no plan yet


def test_only_a_build_session_is_judged(tree, monkeypatch):
    top, exe = tree
    subprocess.run(["git", "init", "-q", str(top)], check=True)
    (top / ".wiki/measure.json").write_text('{"measure": {"command": "git measure {out}"}}', encoding="utf-8")
    payload = {"tool_name": "Bash", "tool_input": {"command": "git measure C:/o"}, "cwd": str(top)}
    refused = measure_self.verdict(payload)
    assert refused["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert "done-report" in refused["hookSpecificOutput"]["permissionDecisionReason"]
    (top / ".wiki/measure.json").write_text(
        '{"measure":{"command":"git measure {out}"},"pre_measure":[{"command":"git build && git score {out}"}]}',
        encoding="utf-8")
    payload["tool_input"]["command"] = "git build"
    assert measure_self.verdict(payload) is None
    payload["tool_input"]["command"] = "git score C:/o"
    assert "pre_measure" in measure_self.verdict(payload)["hookSpecificOutput"]["permissionDecisionReason"]
    monkeypatch.delenv("WIKI_AGENT_ROLE")
    assert measure_self.verdict(payload) is None
    payload["tool_input"]["command"] = "git measure C:/o"
    assert measure_self.verdict(payload) is None


def test_both_hosts_run_the_check():
    import claude_pretool
    from pathlib import Path

    assert "measure_self.py" in claude_pretool.MEMBERS
    assert "measure_self.verdict(payload, \"codex\")" in (Path(__file__).parent / "codex_pretool.py").read_text(
        encoding="utf-8")
