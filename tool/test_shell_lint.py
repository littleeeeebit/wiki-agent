"""A worktree's documentation and shell forms belong to the same revision."""

import json
from pathlib import Path
import subprocess

import pytest

from common.shell_catalogue import Command
import shell_lint


@pytest.fixture
def worktree(tmp_path):
    catalogue = tmp_path / "tool/common/shell_catalogue.py"
    catalogue.parent.mkdir(parents=True)
    source = Path(shell_lint.__file__).parent / "common/shell_catalogue.py"
    catalogue.write_bytes(source.read_bytes())
    with catalogue.open("a", encoding="utf-8", newline="\n") as stream:
        stream.write('\nCOMMANDS["fixture"] = native("Get-BranchCommand -Fixture")\n')
    return tmp_path


@pytest.mark.parametrize("relative", ["docs/check.md", "docs/check.json", "tool/main/check.py"])
def test_worktree_forms_are_used_without_leaking_the_app_catalogue(worktree, monkeypatch, relative):
    host_command = "Get-HostCommand -Fixture"
    monkeypatch.setitem(shell_lint.COMMANDS, "host", Command("", host_command, host_command))
    path = worktree / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    text = "Run `Get-BranchCommand -Fixture` and `Get-HostCommand -Fixture`."
    if path.suffix == ".json":
        text = json.dumps({"command": text})
    if path.suffix == ".py":
        text = f"PROMPT = {text!r}\n"
    path.write_text(text, encoding="utf-8")
    before = path.read_bytes()

    findings = shell_lint.check(worktree)

    assert len(findings) == 1
    assert host_command in findings[0][1]
    assert "Get-BranchCommand" not in findings[0][1]
    assert shell_lint.catalogued(host_command), "the app's runtime catalogue stays intact"
    assert not shell_lint.catalogued("Get-BranchCommand -Fixture")
    assert path.read_bytes() == before


def test_worktree_catalogue_is_reloaded_and_its_ps5_forms_are_validated(worktree):
    assert shell_lint.check(worktree) == []
    catalogue = worktree / "tool/common/shell_catalogue.py"
    with catalogue.open("a", encoding="utf-8", newline="\n") as stream:
        stream.write('\nCOMMANDS["unsafe"] = Command("", "Get-Error", "Get-Error", ("Get-Error",))\n')

    findings = shell_lint.check(worktree)

    assert len(findings) == 1
    assert "unsafe: ps5" in findings[0][1]


def test_broken_worktree_catalogue_cannot_fall_back_to_the_app(worktree):
    catalogue = worktree / "tool/common/shell_catalogue.py"
    catalogue.write_text("raise RuntimeError('invalid catalogue')\n", encoding="utf-8")

    with pytest.raises(subprocess.CalledProcessError):
        shell_lint.check(worktree)
