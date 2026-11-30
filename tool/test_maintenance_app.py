"""The maintenance clone: where it lands, what it carries, and that it is made once."""

import json
import subprocess
import sys

import pytest

import maintenance_app


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True,
                          encoding="utf-8", errors="replace").stdout.strip()


def test_setup_clones_the_running_commit_beside_main(tmp_path):
    main = tmp_path / "wiki-agent"
    main.mkdir()
    git(main, "init", "-q", "-b", "main")
    (main / ".wiki/decisions").mkdir(parents=True)
    (main / ".wiki/decisions/d.md").write_text("tracked, so the clone has `.wiki/` already", encoding="utf-8")
    git(main, "add", ".")
    git(main, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "one")
    git(main, "remote", "add", "origin", "https://example.invalid/wiki-agent.git")
    (main / ".wiki/adapter.toml").write_text("agents=[]", encoding="utf-8")
    (main / "raw/connect").mkdir(parents=True)
    (main / "raw/connect/wiki-agent.json").write_text("{}", encoding="utf-8")

    dest = maintenance_app.setup(main, build=False)

    assert dest == tmp_path / "wiki-agent-maint" / "wiki-agent", "the repository keeps its name"
    assert git(dest, "rev-parse", "HEAD") == git(main, "rev-parse", "HEAD")
    assert git(dest, "branch", "--show-current") == "main"
    assert git(dest, "remote", "get-url", "origin") == "https://example.invalid/wiki-agent.git"
    assert (dest / ".wiki/adapter.toml").is_file() and (dest / "raw/connect/wiki-agent.json").is_file()
    assert json.loads((dest / "maintenance.json").read_text(encoding="utf-8")) == {"main": str(main.resolve())}
    with pytest.raises(ValueError, match="이미 있습니다"):
        maintenance_app.setup(main, build=False)
    with pytest.raises(ValueError, match="이미 유지보수 클론"):
        maintenance_app.setup(dest, build=False)


def test_a_maintenance_task_never_switches_the_running_checkout(tmp_path, monkeypatch):
    from main import channels, specs

    repo = tmp_path / "wiki-agent"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    (repo / "README.md").write_text("x", encoding="utf-8")
    git(repo, "add", ".")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "one")
    monkeypatch.setattr(channels, "MAINTENANCE", True)

    path, head, base, extra = specs.started(repo, "fix-a-thing")

    assert path == tmp_path / "wiki-agent-worktrees" / "fix-a-thing"
    assert git(path, "branch", "--show-current") == "fix-a-thing"
    assert git(repo, "branch", "--show-current") == "main", "the server's own checkout stays put"
    assert (head, base, extra) == (git(repo, "rev-parse", "HEAD"), "main", {"workspace_mode": "worktree"})


def test_a_failed_build_leaves_nothing_to_block_the_retry(tmp_path, monkeypatch):
    main = tmp_path / "wiki-agent"
    (main / "web").mkdir(parents=True)
    git(main, "init", "-q", "-b", "main")
    (main / "web/package.json").write_text("{}", encoding="utf-8")
    git(main, "add", ".")
    git(main, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "one")
    git(main, "remote", "add", "origin", "https://example.invalid/wiki-agent.git")
    monkeypatch.setattr(maintenance_app, "cli_command", lambda name: [sys.executable, "-c", "raise SystemExit(1)"])

    with pytest.raises(subprocess.CalledProcessError):
        maintenance_app.setup(main)

    assert not maintenance_app.home(main).exists(), "a half-made clone would refuse the retry"
    assert (maintenance_app.setup(main, build=False) / "maintenance.json").is_file()
