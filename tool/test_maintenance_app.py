"""The maintenance clone: where it lands, what it carries, and that it is made once."""

import json
import subprocess
import sys

import pytest

import maintenance_app


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True,
                          encoding="utf-8", errors="replace").stdout.strip()


def init_main(tmp_path, rel="README.md", body="x"):
    main = tmp_path / "wiki-agent"
    target = main / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    git(main, "init", "-q", "-b", "main")
    target.write_text(body, encoding="utf-8")
    git(main, "add", ".")
    git(main, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "one")
    git(main, "remote", "add", "origin", "https://example.invalid/wiki-agent.git")
    return main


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


def started_task(tmp_path, *, unpushed=False):
    """A main checkout on `main` whose task `half-done` was started in it and pushed, with its spec."""
    origin = tmp_path / "origin.git"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    main = tmp_path / "wiki-agent"
    main.mkdir()
    git(main, "init", "-q", "-b", "main")
    (main / "README.md").write_text("x", encoding="utf-8")
    git(main, "add", ".")
    git(main, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "one")
    git(main, "remote", "add", "origin", str(origin))
    git(main, "push", "-q", "origin", "main")
    git(main, "switch", "-q", "-c", "half-done")
    (main / "work.txt").write_text("half", encoding="utf-8")
    git(main, "add", ".")
    git(main, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "half")
    git(main, "push", "-q", "origin", "half-done")
    if unpushed:
        git(main, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "unpushed")
    git(main, "switch", "-q", "main")
    spec = {"id": "half-done", "repo": "wiki-agent", "state": "작업 중", "worktree": str(main), "branch": "half-done",
            "workspace_mode": "branch", "history": [{"ts": 1.0}]}
    maintenance_app.write(main / "raw/specs/wiki-agent/half-done.json", spec)
    return main


def test_move_carries_a_started_task_into_the_clone(tmp_path):
    main = started_task(tmp_path)
    (main / "raw/work/wiki-agent").mkdir(parents=True)
    (main / "raw/work/wiki-agent/half-done.jsonl").write_text(
        json.dumps({"role": "user", "text": "Start.", "path": str(main)}) + "\n", encoding="utf-8")
    clone = maintenance_app.setup(main, build=False)

    tree = maintenance_app.move("half-done", main)

    assert tree == clone.parent / "wiki-agent-worktrees" / "half-done"
    assert (tree / "work.txt").read_text(encoding="utf-8") == "half"
    assert git(clone, "branch", "--show-current") == "main", "the clone's own checkout stays put"
    moved = json.loads((clone / "raw/specs/wiki-agent/half-done.json").read_text(encoding="utf-8"))
    assert (moved["worktree"], moved["workspace_mode"], moved["state"]) == (str(tree), "worktree", "작업 중")
    row = json.loads((clone / "raw/work/wiki-agent-worktrees/half-done.jsonl").read_text(encoding="utf-8"))
    assert row["path"] == str(tree), "`work.recall` reads rows by the task's checkout"
    assert not (main / "raw/specs/wiki-agent/half-done.json").exists()
    [kept] = (main / "raw/specs/wiki-agent/dropped").glob("half-done.*.json")
    assert json.loads(kept.read_text(encoding="utf-8"))["moved_to"] == str(clone)
    with pytest.raises(ValueError, match="그런 작업이 없습니다"):
        maintenance_app.move("half-done", main)


def test_move_refuses_a_branch_with_unpushed_commits(tmp_path):
    main = started_task(tmp_path, unpushed=True)
    clone = maintenance_app.setup(main, build=False)

    with pytest.raises(ValueError, match="푸시한 뒤"):
        maintenance_app.move("half-done", main)
    assert (main / "raw/specs/wiki-agent/half-done.json").is_file() and not (clone / "raw/specs").exists()


def test_a_failed_build_leaves_nothing_to_block_the_retry(tmp_path, monkeypatch):
    main = init_main(tmp_path, rel="web/package.json", body="{}")
    monkeypatch.setattr(maintenance_app, "cli_command", lambda name: [sys.executable, "-c", "raise SystemExit(1)"])

    with pytest.raises(subprocess.CalledProcessError):
        maintenance_app.setup(main)

    assert not maintenance_app.home(main).exists(), "a half-made clone would refuse the retry"
    assert (maintenance_app.setup(main, build=False) / "maintenance.json").is_file()


def test_move_carries_a_draft_spec_without_branch_or_worktree(tmp_path):
    main = init_main(tmp_path)
    clone = maintenance_app.setup(main, build=False)
    draft = {"id": "draft-1", "repo": "wiki-agent", "state": "정리됨", "worktree": None, "pr": None,
             "history": [{"ts": 1.0, "state": "정리됨"}]}
    maintenance_app.write(main / "raw/specs/wiki-agent/draft-1.json", draft)
    (main / "raw/actions/wiki-agent").mkdir(parents=True)
    (main / "raw/actions/wiki-agent/draft-1.jsonl").write_text('{"kind":"note"}\n', encoding="utf-8")

    dest = maintenance_app.move("draft-1", main)

    assert dest == clone / "raw/specs/wiki-agent/draft-1.json"
    assert json.loads(dest.read_text(encoding="utf-8")) == draft
    assert not (clone.parent / "wiki-agent-worktrees/draft-1").exists()
    assert (clone / "raw/actions/wiki-agent/draft-1.jsonl").read_text(encoding="utf-8") == '{"kind":"note"}\n'
    assert not (main / "raw/specs/wiki-agent/draft-1.json").exists()
    [kept] = (main / "raw/specs/wiki-agent/dropped").glob("draft-1.*.json")
    assert json.loads(kept.read_text(encoding="utf-8"))["moved_to"] == str(clone)
    maintenance_app.write(main / "raw/specs/wiki-agent/draft-1.json", draft)
    with pytest.raises(ValueError, match="이미 있습니다"):
        maintenance_app.move("draft-1", main)
    dest.unlink()
    stale_log = clone.parent / "wiki-agent-worktrees" / "draft-1"
    stale_log.mkdir(parents=True)
    with pytest.raises(ValueError, match="이미 있습니다"):
        maintenance_app.move("draft-1", main)


def test_maintenance_clone_resolves_onboarding_file_to_main_checkout(tmp_path, monkeypatch):
    from agent import antigravity_cli
    from common import paths
    from main import onboarding

    main_dir = tmp_path / "wiki-agent"
    clone_dir = tmp_path / "wiki-agent-maint/wiki-agent"
    main_dir.mkdir(parents=True)
    clone_dir.mkdir(parents=True)
    (main_dir / "onboarding.json").write_text(
        json.dumps({"agents": ["codex", "agy"], "agy_path": r"C:\tools\agy.exe"}), encoding="utf-8")
    (clone_dir / "maintenance.json").write_text(json.dumps({"main": "../../wiki-agent"}), encoding="utf-8")
    monkeypatch.setattr(onboarding, "PACKAGED", False)
    monkeypatch.setattr(paths, "PACKAGED", False)
    monkeypatch.delenv("WIKI_DATA_HOME", raising=False)

    resolved = onboarding._onboarding_file(clone_dir)
    assert resolved == (clone_dir / "../../wiki-agent/onboarding.json")
    assert resolved.resolve() == (main_dir / "onboarding.json").resolve()
    monkeypatch.setattr(onboarding, "FILE", resolved)
    assert onboarding.selected() == ["codex", "agy"]
    assert onboarding.agy_selected() is True

    monkeypatch.setattr(antigravity_cli, "DATA", clone_dir)
    assert antigravity_cli.configured_path() == r"C:\tools\agy.exe"
    (main_dir / "onboarding.json").write_text("{corrupt", encoding="utf-8")
    assert antigravity_cli.configured_path() is None

    # Fallbacks: missing marker, packaged mode, WIKI_DATA_HOME override, malformed marker, missing main dir.
    (clone_dir / "maintenance.json").write_text("{bad", encoding="utf-8")
    assert onboarding._onboarding_file(clone_dir) == clone_dir / "onboarding.json"
    (clone_dir / "maintenance.json").write_text(json.dumps({"main": str(tmp_path / "missing")}), encoding="utf-8")
    assert onboarding._onboarding_file(clone_dir) == clone_dir / "onboarding.json"
    (clone_dir / "maintenance.json").write_text(json.dumps({"main": str(main_dir)}), encoding="utf-8")
    monkeypatch.setenv("WIKI_DATA_HOME", str(tmp_path / "custom-data"))
    assert onboarding._onboarding_file(clone_dir) == clone_dir / "onboarding.json"
    monkeypatch.delenv("WIKI_DATA_HOME", raising=False)
    monkeypatch.setattr(onboarding, "PACKAGED", True)
    assert onboarding._onboarding_file(clone_dir) == clone_dir / "onboarding.json"
