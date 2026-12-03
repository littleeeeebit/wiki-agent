"""A worktree's documentation and shell forms belong to the same revision."""

import json

import pytest

from common.shell_catalogue import Command
import shell_lint


@pytest.fixture
def worktree(tmp_path):
    catalogue = tmp_path / "tool/common/shell_catalogue.py"
    catalogue.parent.mkdir(parents=True)
    catalogue.write_text('DOCUMENTED = ("Get-BranchCommand -Fixture",)\n', encoding="utf-8")
    return tmp_path


@pytest.mark.parametrize("relative", ["docs/check.md", "docs/check.json", "tool/main/check.py"])
def test_worktree_forms_are_used_without_mutating_the_app_catalogue(worktree, monkeypatch, relative):
    host_command = "Get-HostCommand -Fixture"
    monkeypatch.setitem(shell_lint.COMMANDS, "host", Command("", host_command, host_command))
    path = worktree / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    text = "Run `Get-BranchCommand -Fixture`, `Get-HostCommand -Fixture` and `Get-UnlistedCommand -Fixture`."
    if path.suffix == ".json":
        text = json.dumps({"command": text})
    if path.suffix == ".py":
        text = f"PROMPT = {text!r}\n"
    path.write_text(text, encoding="utf-8")
    before = path.read_bytes()

    findings = shell_lint.check(worktree)

    assert len(findings) == 1
    assert "Get-UnlistedCommand -Fixture" in findings[0][1]
    assert host_command not in findings[0][1]
    assert "Get-BranchCommand" not in findings[0][1]
    assert shell_lint.catalogued(host_command), "the app's runtime catalogue stays intact"
    assert not shell_lint.catalogued("Get-BranchCommand -Fixture")
    assert path.read_bytes() == before


def test_worktree_catalogue_is_reloaded_and_its_ps5_forms_are_validated(worktree):
    assert shell_lint.check(worktree) == []
    catalogue = worktree / "tool/common/shell_catalogue.py"
    with catalogue.open("a", encoding="utf-8", newline="\n") as stream:
        stream.write('\nDOCUMENTED = ("Get-Error",)\n')

    findings = shell_lint.check(worktree)

    assert len(findings) == 2
    assert any("Get-Error: ps5" in message for _, message in findings)
    assert any("Get-Error: seven_only" in message for _, message in findings)
    with catalogue.open("a", encoding="utf-8", newline="\n") as stream:
        stream.write('\nREQUIRES_SEVEN = (("Get-Error", ("Get-Error",)),)\n')
    assert shell_lint.check(worktree) == []


@pytest.mark.parametrize("source", ["DOCUMENTED = (", 'DOCUMENTED = tuple(["Get-BranchCommand -Fixture"])'])
def test_unreadable_worktree_catalogue_still_reports_unknown_instructions(worktree, source):
    catalogue = worktree / "tool/common/shell_catalogue.py"
    catalogue.write_text(source + "\n", encoding="utf-8")
    doc = worktree / "docs/check.json"
    doc.parent.mkdir()
    doc.write_text(json.dumps({"command": "Get-BranchCommand -Fixture"}), encoding="utf-8")

    findings = shell_lint.check(worktree)

    assert len(findings) == 1
    assert "Get-BranchCommand -Fixture" in findings[0][1]
