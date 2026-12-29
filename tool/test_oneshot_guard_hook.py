"""OneShot feedback must be local to one worktree and bounded across host processes."""

import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import claude_pretool
import codex_pretool
import oneshot_guard_hook as hook
import secrets_held
from oneshot_fixtures import git, write

TEST = "tests/test_math.py"
BASE = "# exercise\n\ndef test_sum():\n    assert 1 + 1 == 2\n"
TOOL = Path(__file__).resolve().parent


@pytest.fixture
def tree(tmp_path, monkeypatch):
    data = tmp_path / "data"
    monkeypatch.setenv("WIKI_DATA_HOME", str(data))
    monkeypatch.setattr(hook, "INDEX", data / "raw/oneshot/guard")
    monkeypatch.delenv("WIKI_AGENT_MANAGED", raising=False)
    root = tmp_path / "작업 tree"
    root.mkdir()
    return root


def start(tree, stage="build", head="a" * 40, token="turn"):
    folder = tree.parent / "data/raw/oneshot/spec-lane"
    clear = hook.activate(folder, tree, stage, ["./tests/sub/../test_math.py"], head, token)
    return SimpleNamespace(file=folder / "guard-policy.json", clear=clear, payload={"cwd": str(tree)})


def call(tree, tool, **given):
    return hook.verdict({"cwd": str(tree), "tool_name": tool, "tool_input": given})


def denied(answer):
    output = answer["hookSpecificOutput"]
    assert output["hookEventName"] == "PreToolUse" and output["permissionDecision"] == "deny"
    return output["permissionDecisionReason"]


def test_no_policy_or_read_tool_never_runs_checks(tree, monkeypatch):
    run = Mock(side_effect=AssertionError)
    monkeypatch.setattr(subprocess, "run", run)
    hook.INDEX.mkdir(parents=True)
    write(tree, "guard-policy.json", '{"stage":"build"}')
    assert call(tree, "Edit", file_path=TEST, new_string="@Disabled") is None
    assert hook.stop_verdict({"cwd": str(tree)}) is None
    start(tree)
    assert call(tree, "Bash", command=f"grep '@Disabled' {TEST}") is None
    assert call(tree, "Bash", command=f"echo 'cat > {TEST}'") is None
    lookup = Mock(side_effect=AssertionError)
    monkeypatch.setattr(hook, "_active", lookup)
    for name in ("Read", "Grep", "Glob", "LS", "search", "list", "functions.read_file"):
        assert call(tree, name, file_path=TEST, content="@Disabled") is None
    lookup.assert_not_called()
    run.assert_not_called()


@pytest.mark.parametrize("tool, given", [
    ("Edit", dict(file_path=TEST, old_string="x", new_string="")),
    ("MultiEdit", dict(file_path=TEST, edits=[{"new_string": "y"}])),
    ("Write", dict(file_path=TEST, content="")),
    ("functions.apply_patch", dict(input=f"*** Begin Patch\n*** Delete File: {TEST}\n*** End Patch")),
    ("apply_patch", dict(patch=f"*** Update File: other.py\n*** Move to: {TEST}\n+new")),
    ("Bash", dict(command=f"echo hello >> {TEST}")),
    ("Bash", dict(command=f"sed -i 's/a/b/' {TEST}")),
    ("PowerShell", dict(command=f"Set-Content -LiteralPath {TEST} -Value ok")),
    ("functions.exec_command", dict(workdir="tests", cmd="echo hello > test_math.py")),
])
def test_pins_only_on_build(tree, tool, given):
    policy = start(tree)
    assert denied(call(tree, tool, **given)) == hook.PINNED
    assert call(tree, "Edit", file_path="other/test_math.py", new_string="ok") is None
    start(tree, "tests", token="new")
    policy.clear()
    assert hook.read_record(policy.file)["pinned_contracts"] == []
    assert call(tree, tool, **given) is None


@pytest.mark.parametrize("name, directive", [
    ("MathTest.java", "@Disabled"), ("src/test/Math.kt", '@Ignore("slow")'),
    (TEST, "@pytest.mark.skip"), (TEST, 'pytest.skip("later")'), (TEST, '@unittest.skip("later")'),
    ("a.spec.js", "it.skip('foo', fn)"), ("a.test.ts", "test.skip('foo', fn)"),
    ("__tests__/foo.tsx", "describe.skip('foo', fn)"), ("math_test.go", 't.Skip("later")'),
])
def test_only_new_directives_in_test_code(tree, name, directive):
    start(tree, "tests")
    assert "disable tests" in denied(call(tree, "Write", file_path=name, content=directive))
    assert "disable tests" in denied(call(tree, "MultiEdit", file_path=name, edits=[
        dict(new_string="ok"), dict(new_string="   " + directive)]))
    patch = f"*** Update File: {name}\n@@\n-{directive}\n {directive}\n+assert ok\n"
    assert call(tree, "apply_patch", input=patch + f"*** Add File: src/app.py\n+{directive}") is None
    assert "disable tests" in denied(call(tree, "apply_patch", input=patch + f"+{directive}"))
    assert call(tree, "Edit", file_path=name, old_string=directive, new_string=directive + "\nnormal") is None
    write(tree, name, directive)
    assert call(tree, "Write", file_path=name, content=directive + "\nnormal") is None
    assert call(tree, "Write", file_path="tests/README.md", content=directive) is None
    assert call(tree, "Write", file_path=name, content="# " + directive) is None


@pytest.mark.parametrize("tool, command", [
    ("Bash", "echo '@Disabled' >> MathTest.java"),
    ("Bash", "cat > tests/test_math.py <<'END'\n@pytest.mark.skip\nEND"),
    ("PowerShell", "'it.skip()' | Add-Content foo.test.ts"),
    ("PowerShell", "Set-Content -Value '@Disabled' -Path MathTest.java -Encoding utf8"),
])
def test_literal_shell_writes(tree, tool, command):
    start(tree, "tests")
    assert "disable tests" in denied(call(tree, tool, command=command))


def commit(tree):
    git(tree, "add", ".")
    git(tree, "-c", "user.name=test", "-c", "user.email=t@t", "commit", "-qm", "changes")
    return git(tree, "rev-parse", "HEAD")


@pytest.fixture
def turn(tree):
    git(tree, "init", "-q")
    write(tree, TEST, BASE)
    write(tree, "MathTest.java", "class MathTest {\n  @Test\n  void testX() {}\n}\n")
    write(tree, "notes.md", "notes")
    return start(tree, head=commit(tree))


@pytest.mark.parametrize("file, text, expected", [
    (TEST, BASE + "\nx = 2\n", "Commit tracked"),
    (TEST, "# no tests\n", f"{TEST}:3"),
    ("MathTest.java", "class MathTest {}\n", "MathTest.java:2"),
    ("src/한글 file.ts", "try {\n run()\n} catch (error) {\n}\n", "src/한글 file.ts:3"),
    ("main.js", "try { run() } catch {}\n", "main.js:1"),
    ("app.py", "\ntry:\n    run()\nexcept ValueError:\n    pass\n", "app.py:4"),
])
def test_stop_cap_is_persistent_and_skips_git_on_third(tree, turn, file, text, expected, monkeypatch):
    write(tree, file, text)
    if not expected.startswith("Commit"):
        commit(tree)
    for count in (1, 2):
        result = hook.stop_verdict(turn.payload)
        assert result["decision"] == "block" and expected in result["reason"]
        assert hook.read_record(turn.file)["stop_block_count"] == count
    check = Mock(side_effect=AssertionError)
    monkeypatch.setattr(hook, "_stop_reason", check)
    assert hook.stop_verdict(turn.payload) is None
    assert hook.stop_verdict(turn.payload) is None
    check.assert_not_called()
    assert hook.read_record(turn.file)["stop_guard_cap_hit"] is True


def test_clean_non_code_and_replacements_pass(tree, turn):
    assert hook.stop_verdict(turn.payload) is None
    write(tree, "notes.md", "catch () {}\n")
    write(tree, "untracked.py", "new")
    assert hook.stop_verdict(turn.payload) is None
    write(tree, TEST, BASE.replace("test_sum", "test_add"))
    write(tree, "app.ts", "try { run() } catch (e) { throw e }\n")
    write(tree, "sample.js", 'const example = "try { run() } catch {}";\n// try {} catch {}\n')
    write(tree, "app.py", "try:\n    run()\nexcept ValueError:\n    pass\n    log()\n")
    commit(tree)
    assert hook.stop_verdict(turn.payload) is None
    assert hook.read_record(turn.file)["stop_block_count"] == 0


def test_staged_change_and_subdirectory(tree, turn):
    write(tree, "module.py", "x = 1")
    git(tree, "add", "module.py")
    assert hook.stop_verdict({"cwd": str(tree / "tests")})["decision"] == "block"
    assert denied(call(tree / "tests", "Write", file_path=str(tree / TEST), content="ok")) == hook.PINNED
    turn.clear()
    assert not turn.file.exists() and not list(hook.INDEX.glob("*.json"))
    assert hook.stop_verdict(turn.payload) is None


@pytest.mark.parametrize("exc", [FileNotFoundError(), subprocess.TimeoutExpired("git", 3), RuntimeError("injected")])
def test_git_errors_fail_open(tree, monkeypatch, exc):
    policy = start(tree)
    run = Mock(side_effect=exc)
    monkeypatch.setattr(subprocess, "run", run)
    assert hook.stop_verdict(policy.payload) is None
    assert 0 < run.call_args.kwargs["timeout"] <= 3
    assert hook.read_record(policy.file)["stop_block_count"] == 0
    run.reset_mock()
    start(tree, "tests")
    assert hook.stop_verdict(policy.payload) is None
    run.assert_not_called()


def test_broken_guard_always_passes(tree, monkeypatch):
    policy = start(tree)
    for data in ("{", "[]", "{}", '{"stage":"build"}'):
        policy.file.write_text(data, encoding="utf-8")
        assert hook.stop_verdict(policy.payload) is None
        assert call(tree, "Write", file_path=TEST, content="@Disabled") is None
    monkeypatch.setattr(hook, "_active", Mock(side_effect=RuntimeError))
    assert hook.stop_verdict(policy.payload) is None
    assert call(tree, "Write", file_path=TEST, content="@Disabled") is None
    policy.clear()
    assert not policy.file.exists()


def test_late_stop_cannot_charge_a_new_turn_or_block_without_persisting(tree, monkeypatch):
    policy = start(tree)

    def late(_):
        policy.clear()
        start(tree, token="new")
        return "old issue"

    monkeypatch.setattr(hook, "_stop_reason", late)
    assert hook.stop_verdict(policy.payload) is None
    monkeypatch.setattr(hook, "_stop_reason", lambda _: "new issue")
    monkeypatch.setattr(hook, "write_record", Mock(side_effect=OSError))
    assert hook.stop_verdict(policy.payload) is None
    assert hook.read_record(policy.file)["stop_block_count"] == 0


def test_unavailable_feedback_does_not_trigger_a_credential_deny(tree, monkeypatch):
    monkeypatch.setenv(secrets_held.SECRETS_HELD, "1")
    fault = Mock(side_effect=RuntimeError)
    monkeypatch.setattr(hook, "verdict", fault)
    payload = dict(cwd=str(tree), tool_name="Edit", tool_input=dict(file_path=TEST, new_string="x"))
    assert claude_pretool.verdict(payload) is None
    assert codex_pretool.verdict(payload) is None
    assert fault.call_count == 2


def test_both_global_hook_chains_share_the_budget(tree, turn):
    write(tree, ".wiki/adapter.toml", 'agents=["claude","codex"]\n')
    write(tree, TEST, BASE + "\n# tracked\n")

    def dispatch(host, script, **fields):
        payload = {**turn.payload, **fields}
        result = subprocess.run([sys.executable, str(TOOL / "hook.py"), host, script], cwd=tree,
                                capture_output=True, input=json.dumps(payload).encode("utf-8"), timeout=20, check=True)
        assert not result.stderr
        return json.loads(result.stdout or "{}")

    for host in ("codex", "claude"):
        result = dispatch(host, f"{host}_pretool.py", hook_event_name="PreToolUse", tool_name="Edit",
                          tool_input={"file_path": TEST, "old_string": "a", "new_string": "b"})
        assert denied(result) == hook.PINNED
        assert dispatch(host, "sync.py", hook_event_name="Stop")["decision"] == "block"
    assert hook.stop_verdict(turn.payload) is None
    assert hook.read_record(turn.file)["stop_guard_cap_hit"]
    assert not (tree / ".codex/hooks.json").exists()
