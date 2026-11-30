"""The maintenance clone: where it lands, what it carries, and that it is made once."""

import json
import subprocess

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
