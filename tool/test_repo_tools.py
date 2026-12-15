"""Merge preparation and surveys must use the right checkout's disk tools."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import threading
from unittest.mock import Mock

import pytest

import debt
import verify
from main import maintenance, refactor, repo_tools, specs


def git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), "-c", "user.name=test", "-c", "user.email=t@t", *args],
                                   encoding="utf-8", errors="replace").strip()


@pytest.fixture
def repo(tmp_path, monkeypatch):
    root = tmp_path / "project"
    (root / "tool").mkdir(parents=True)
    git(root, "init", "-q", "-b", "pr")
    monkeypatch.setattr(specs, "update", Mock())
    monkeypatch.setattr(maintenance.runtime, "stopping", threading.Event())
    monkeypatch.setattr(specs, "merge_progress", Mock())
    return root


def prepare(repo, path):
    git(path, "add", "-A")
    git(path, "commit", "-qm", "fixture")
    head = git(path, "rev-parse", "HEAD")
    spec = {"repo": repo.name, "rev": 1, "pr": {"number": 1}, "id": "pr"}
    assert maintenance.prepare(repo, path, spec, head, "main") == head


def test_stale_server_and_external_scripts_are_both_ignored(repo, monkeypatch):
    (repo / "tool/debt.py").write_text("raise RuntimeError('external script ran')", encoding="utf-8")
    (repo / "a.py").write_text("def f(x):\n" + "    if x: return x\n" * 25, encoding="utf-8")
    assert debt.init(repo)["version"] == 2
    for name in ("load", "tighten", "scan"):
        monkeypatch.setattr(debt, name, Mock(side_effect=ValueError(".wiki/ratchet.json: version 1 이 아니다")))
    prepare(repo, repo)
    assert "a.py" in {row["path"] for row in refactor.hotspots(repo)}


@pytest.mark.parametrize("maintenance_clone", [False, True])
def test_schema_upgrade_uses_the_linked_worktree(repo, tmp_path, monkeypatch, maintenance_clone):
    git(repo, "commit", "--allow-empty", "-qm", "base")
    path = tmp_path / "linked"
    git(repo, "worktree", "add", "--detach", str(path))
    hub = repo
    if maintenance_clone:
        hub = tmp_path / "maintenance"
        hub.mkdir()
        (hub / "maintenance.json").write_text(json.dumps({"main": "../project"}), encoding="utf-8")
    monkeypatch.setattr(repo_tools, "WIKI", hub)
    (path / "tool").mkdir()
    (path / ".wiki").mkdir()
    (path / debt.RATCHET).write_text('{"version": 3}', encoding="utf-8")
    (path / "tool/debt.py").write_text(
        'import json, sys\nfrom pathlib import Path\n'
        'assert sys.argv[1] == "tighten" and "--json" in sys.argv\n'
        'assert json.loads((Path(sys.argv[3]) / ".wiki/ratchet.json").read_text(encoding="utf-8"))["version"] == 3\n'
        'print(json.dumps({"changed": []}))\n', encoding="utf-8")
    (path / "tool/lint.py").write_text('print(\'{"findings": []}\')', encoding="utf-8")
    prepare(repo, path)
    spec = {"base": "pr", "worktree": str(path), "done": ["gate"]}
    monkeypatch.setattr(specs, "gate_of", lambda *_: "gate")
    expected = "gate && " + debt.command("pr", path / "tool/debt.py")
    assert specs.local_required(repo, spec) == expected
    git(repo, "remote", "add", "origin", str(repo))
    monkeypatch.setattr(verify.wiki, "slots_for", lambda *_: {"gate_cmd": "gate"})
    judge = Mock(return_value={"ok": True, "head": git(path, "rev-parse", "HEAD")})
    verify.final(path, "pr", project=repo, judge=judge, local_only=True)
    assert judge.call_args.args[1] == expected


def test_script_cannot_escape_the_checkout(repo, tmp_path, monkeypatch):
    monkeypatch.setattr(repo_tools, "WIKI", repo)
    git(repo, "commit", "--allow-empty", "-qm", "base")
    path = tmp_path / "linked"
    git(repo, "worktree", "add", "--detach", str(path))
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "debt.py").write_text("raise RuntimeError", encoding="utf-8")
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(path / "tool"), str(outside)], check=True)
    else:
        (path / "tool").symlink_to(outside, target_is_directory=True)
    assert repo_tools.source(repo, path, "debt.py") == repo / "tool/debt.py"


def test_linked_hub_lint_skips_machine_wiring(repo, tmp_path, monkeypatch):
    monkeypatch.setattr(repo_tools, "WIKI", repo)
    git(repo, "commit", "--allow-empty", "-qm", "base")
    path = tmp_path / "linked"
    git(repo, "worktree", "add", "--detach", str(path))
    tools = Path(__file__).parent
    (path / "tool").mkdir()
    for folder in ("wiki", "common"):
        shutil.copytree(tools / folder, path / "tool" / folder, ignore=shutil.ignore_patterns("__pycache__"))
    for name in ("lint", "apply", "claude_pretool", "hook_deadline", "hook_diagnostics", "doc_lint",
                 "shell_lint", "markdown_emphasis"):
        shutil.copyfile(tools / f"{name}.py", path / f"tool/{name}.py")
    (path / ".claude").mkdir()
    (path / ".claude/settings.json").write_text("{", encoding="utf-8")
    assert "훅 배선 드리프트" in dict(repo_tools.hub_lint(repo, path))
    assert "훅 배선 드리프트" not in dict(maintenance.findings(repo, path))


def test_external_cli_round_trip(repo):
    (repo / "docs").mkdir()
    (repo / "docs/page.md").write_text("# Example\n", encoding="utf-8")
    git(repo, "add", "docs")
    docs = repo_tools.collect(repo)
    assert [doc["path"] for doc in docs] == ["docs/page.md"]
    (repo / ".wiki").mkdir()
    (repo / ".wiki/corpus.json").write_text(json.dumps({"docs": docs}), encoding="utf-8")
    assert "docs/page.md" in {node["id"] for node in repo_tools.picture(repo)["nodes"]}
    graph = repo / ".wiki/graph.json"
    assert not graph.exists()
    repo_tools.write_graph(repo)
    assert json.loads(graph.read_text(encoding="utf-8"))["counts"]["docs"] == 1
    assert repo_tools.repo_lint(repo, wiring=False) == []


def test_invalid_json_reports_both_streams(repo, monkeypatch):
    monkeypatch.setattr(repo_tools, "WIKI", repo)
    (repo / "tool/lint.py").write_text('import sys\nprint("bad data")\nprint("reason", file=sys.stderr)', encoding="utf-8")
    with pytest.raises(ValueError, match="reason.*bad data"):
        repo_tools.run(repo, repo, "lint.py")


def test_an_unregistered_target_cannot_claim_the_hub_git_directory(repo, tmp_path, monkeypatch):
    monkeypatch.setattr(repo_tools, "WIKI", repo)
    target = tmp_path / "other"
    target.mkdir()
    (target / ".git").write_text(f"gitdir: {(repo / '.git').as_posix()}\n", encoding="utf-8")
    assert not repo_tools.is_hub(target)


def test_old_worktree_clis_keep_their_tighten_result_and_fall_back_for_lint(repo, tmp_path, monkeypatch):
    monkeypatch.setattr(repo_tools, "WIKI", repo)
    (repo / "tool/lint.py").write_text('print(\'{"findings": [["hub", "fallback"]]}\')', encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "base")
    path = tmp_path / "old"
    git(repo, "worktree", "add", "--detach", str(path))
    (path / "tool/debt.py").write_text('print(".wiki/ratchet.json: 낮췄다")', encoding="utf-8")
    (path / "tool/lint.py").write_text(
        'import argparse\np = argparse.ArgumentParser()\np.add_argument("--wiki")\n'
        'p.add_argument("--adapters")\np.parse_args()\n', encoding="utf-8")
    assert repo_tools.debt_tighten(repo, path) == [debt.RATCHET]
    assert repo_tools.hub_lint(repo, path) == [("hub", "fallback")]
    (path / "tool/lint.py").write_text(
        'import argparse\np = argparse.ArgumentParser()\np.add_argument("--wiki")\n'
        'p.add_argument("--adapters")\np.add_argument("--json", action="store_true")\np.parse_args()\n', encoding="utf-8")
    assert repo_tools.hub_lint(repo, path, wiring=False) == [("hub", "fallback")]


def test_future_schema_blocks_external_merge(repo):
    (repo / ".wiki").mkdir()
    (repo / debt.RATCHET).write_text('{"version": 99}', encoding="utf-8")
    advice = "version 99.*version 2.*업데이트.*다시 시작"
    for action in (debt.check, debt.tighten):
        with pytest.raises(debt.UnsupportedRatchetVersion, match=advice):
            action(repo)
    with pytest.raises(ValueError, match=advice):
        prepare(repo, repo)
