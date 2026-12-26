"""Connecting a repository: the state a row shows, the real-session test, the
hub move behind a confirmation, `[연결]`'s guesses, the survey's limits and
bounds, and the handover of the original's adapter after the survey merges.

GitHub is a stand-in behind `specs.sh`; git is real. The remote a handover
fetches is a bare repository that `url.<bare>.insteadOf` puts behind the
GitHub address the pull request names.
"""

import ast
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import HTTPException

import apply
import setup_agents
from agent.chat_session import Event
from main import channels as chat_channels
from main import connect, loop, specs, survey, wiring, work
from main import query as chat
from test_main import _repo, client, no_machine_settings  # noqa: F401 — the fixture is autouse
from test_sync import refused_once
from workspace import base_branch

HERE = Path(__file__).resolve().parent
URL = "https://github.com/o/proj"
ALL = {"claude": True, "codex": True}


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True,
                          encoding="utf-8").stdout.strip()


@pytest.fixture(autouse=True)
def records(tmp_path):
    which = shutil.which
    with patch.object(connect, "RECORDS", tmp_path / "connect"), \
         patch.object(connect, "PROBES", tmp_path / "connect" / "probe"), \
         patch.dict(os.environ, {"WIKI_PROBE_ROOT": str(tmp_path / "connect" / "probe")}), \
         patch.object(survey, "RATES", tmp_path / "connect" / "survey" / "rates.json"), \
         patch.object(shutil, "which", side_effect=lambda name: name if name in connect.HOSTS else which(name)):
        yield


def connected(repo: Path) -> None:
    """Everything a row checks, in place: a tracked adapter with its gate, both
    hosts tested, Codex trusted."""

    (repo / ".wiki").mkdir(exist_ok=True)
    (repo / ".wiki/adapter.toml").write_text(connect.adapter_text({
        "gate_cmd": "git --version", "review_dir": "r", "scratch_dirs": "s", "live_cmd": "l", "server_stop": "x"}),
        encoding="utf-8")
    git(repo, "add", ".wiki/adapter.toml")
    git(repo, "commit", "-qm", "adapter")
    ok = {"ok": True, "ts": time.time(), "detail": ""}
    connect.keep(repo.name, probe={"claude": ok, "codex": ok}, trust=True)


# -- the state of a row ------------------------------------------------------------


def test_each_missing_item_makes_the_row_partial_and_is_named(tmp_path):
    repo = _repo(tmp_path)
    assert connect.status(repo, ALL)["state"] == "미연결"
    connected(repo)
    assert connect.status(repo, ALL) | {"survey": None} == {
        "state": "연결 완료", "missing": [], "notes": [], "probing": False, "survey": None,
        "powershell": connect.shell.status()}

    def missing(**wired) -> list[str]:
        found = connect.status(repo, {**ALL, **wired})
        assert found["state"] == ("일부" if found["missing"] else "연결 완료")
        return found["missing"]

    assert missing(claude=False) == ["사용자 단위 hook 없음 (Claude)"]
    assert missing(codex=False) == ["사용자 단위 hook 없음 (Codex)"]

    old = {}
    apply.configure(old, repo, "proj", sys.executable, "claude")   # the per-project install of before
    (repo / ".claude").mkdir()
    (repo / ".claude/settings.json").write_text(json.dumps(old), encoding="utf-8")
    assert missing() == ["옛 hook 남음 (Claude)"]
    (repo / ".claude/settings.json").unlink()

    connect.keep(repo.name, probe={"claude": {"ok": False}, "codex": {"ok": True}})
    assert missing() == ["Claude 시험 실패"]
    connect.keep(repo.name, probe={"claude": {"ok": True}})
    assert missing() == ["Codex 시험 안 함"]
    connect.keep(repo.name, probe={"claude": {"ok": True}, "codex": {"ok": True}}, trust=False)
    assert missing() == ["Codex 신뢰 대기"]
    connect.keep(repo.name, trust=True, handover={"state": "대기", "reason": "머지 커밋을 아직 모른다"})
    assert missing() == ["adapter 반영 대기 — 머지 커밋을 아직 모른다"]
    connect.keep(repo.name, handover=None)

    (repo / ".wiki/adapter.toml").write_text('[slots]\nlive_cmd = "l"\n', encoding="utf-8")
    found = connect.status(repo, ALL)
    assert found["missing"] == ["gate_cmd 빈 칸"]
    assert found["notes"] == ["채워야 함 — review_dir, scratch_dirs, server_stop"], "빈 선택 슬롯은 알림이다"
    for value in ('"make test"', '""', "[]", "false"):   # no table, empty or not: its own finding
        (repo / ".wiki/adapter.toml").write_text(f"slots = {value}\n", encoding="utf-8")
        assert connect.status(repo, ALL)["missing"] == ["adapter 의 slots 가 표가 아니다"], value


def test_only_a_connected_repository_is_offered(tmp_path):
    """The picker offered every Git folder beside the hub, and none of the unconnected ones worked."""
    workspace = tmp_path / "ws"
    workspace.mkdir()
    repo = _repo(workspace)
    with patch.object(chat_channels, "WORKSPACE", workspace), patch.object(connect, "users", return_value=ALL):
        assert "proj" not in {r["id"] for r in chat_channels.projects()}
        connected(repo)
        rows = {r["id"]: r for r in chat_channels.projects()}
        assert rows["proj"]["state"] == "연결 완료"


def test_a_folder_picked_anywhere_is_known_by_its_name_once_added(tmp_path):
    workspace, elsewhere = tmp_path / "ws", tmp_path / "elsewhere"
    workspace.mkdir()
    elsewhere.mkdir()
    repo = _repo(elsewhere)
    with patch.object(chat_channels, "WORKSPACE", workspace), patch.object(connect, "users", return_value=ALL):
        assert chat_channels.repo_for("proj") is None
        assert client().post("/api/folders", json={"path": str(tmp_path)}).status_code == 400, "no .git"
        assert client().post("/api/folders", json={"path": "proj"}).status_code == 400, "not absolute"
        assert client().post("/api/folders", json={"path": str(repo)}).json() == {"name": "proj"}
        assert chat_channels.repo_for("proj") == repo.resolve()
        assert "proj" not in {r["id"] for r in chat_channels.projects()}, "added, not yet connected"
        connected(repo)
        assert "proj" in {r["id"] for r in chat_channels.projects()}
        _repo(workspace)
        # #264 round 1: a later folder of the same name beside the hub took over the picked one's records.
        assert chat_channels.repo_for("proj") == repo.resolve(), "the picked folder keeps its name"
        refused = client().post("/api/folders", json={"path": str(workspace / "proj")})
        assert refused.status_code == 409 and "같은 이름" in refused.json()["detail"]
        assert chat_channels.repo_for("../ws/proj") is None and chat_channels.repo_for("..") is None


def test_a_picked_name_follows_its_repository_never_a_replacement(tmp_path):
    """#264 round 2: A moved into the workspace and B made at A's old path; the name selected B and
    `[연결]` wrote B an adapter under A's test results."""
    workspace, outside = tmp_path / "ws", tmp_path / "outside"
    workspace.mkdir()
    outside.mkdir()
    a = _repo(outside).resolve()
    with patch.object(chat_channels, "WORKSPACE", workspace):
        assert client().post("/api/folders", json={"path": str(a)}).json() == {"name": "proj"}
        connect.keep("proj", probe={"claude": {"ok": True}}, trust=True)
        a.rename(workspace / "proj")
        b = _repo(outside).resolve()
        assert chat_channels.repo_for("proj") is None, "neither the replacement nor the workspace folder"
        refused = client().post("/api/folders", json={"path": str(b)})
        assert refused.status_code == 409 and "다른 저장소" in refused.json()["detail"]
        moved = (workspace / "proj").resolve()
        assert client().post("/api/folders", json={"path": str(moved)}).json() == {"name": "proj"}
        assert chat_channels.repo_for("proj") == moved and connect.record("proj")["trust"] is True
        moved.rename(tmp_path / "gone")
        _repo(workspace)
        assert chat_channels.repo_for("proj") is None, "gone: an unrelated workspace folder does not inherit it"


def test_a_vanished_workspace_repositorys_record_is_not_inherited_nor_lost_on_a_failed_pick(tmp_path):
    workspace, outside = tmp_path / "ws", tmp_path / "outside"
    workspace.mkdir()
    outside.mkdir()
    repo = _repo(outside)
    with patch.object(chat_channels, "WORKSPACE", workspace):
        connect.keep("proj", probe={"claude": {"ok": True}}, trust=True)
        before = (connect.RECORDS / "proj.json").read_bytes()
        write = Path.write_text
        # #264 round 3: the old record went before the token, and a refused token write lost it.
        with patch.object(Path, "write_text", lambda p, *a, **k: (_ for _ in ()).throw(PermissionError("read-only"))
                          if p.name == connect.ID else write(p, *a, **k)):
            refused = client().post("/api/folders", json={"path": str(repo)})
        assert refused.status_code == 400 and (connect.RECORDS / "proj.json").read_bytes() == before
        client().post("/api/folders", json={"path": str(repo)})
        assert "trust" not in connect.record("proj") and "probe" not in connect.record("proj")


def test_a_selected_repository_that_moved_leaves_a_fresh_screen_on_the_hub(tmp_path):
    """#264 round 3: the stored selection named nothing, `/api/channels` refused, and the screen could not
    load far enough to pick the folder again."""
    workspace, outside = tmp_path / "ws", tmp_path / "outside"
    workspace.mkdir()
    outside.mkdir()
    repo = _repo(outside).resolve()
    with patch.object(chat_channels, "WORKSPACE", workspace), patch.object(chat, "_project", "proj"):
        client().post("/api/folders", json={"path": str(repo)})
        (tmp_path / "moved").mkdir()
        repo.rename(tmp_path / "moved" / "proj")
        # #264 round 4: outside a screen's request — a worker's completion — it is refused, never the hub.
        with pytest.raises(HTTPException) as refused:
            chat.current_repo()
        assert refused.value.status_code == 409 and chat.project() == "proj"
        stale = client().get("/api/channels", headers={"X-Project": "proj"})
        assert stale.status_code == 409 and stale.headers["X-Project-Moved"] == chat_channels.WIKI.name
        assert client().get("/api/channels").status_code == 200 and chat.project() == chat_channels.WIKI.name
        # #264 round 5: the owner's completion, after the screen moved to the hub, is not written there.
        specs.told(chat_channels.repo_for("proj"), {"id": "plan-task"}, "계획 PR #7")
        assert not (chat.LOGS / "next.jsonl").exists()
        assert client().post("/api/folders", json={"path": str(tmp_path / "moved" / "proj")}).status_code == 200
        assert chat_channels.repo_for("proj") == (tmp_path / "moved" / "proj").resolve()


@pytest.mark.parametrize("platform, code, out, err, got", [
    ("darwin", 0, "/Users/me/repo/\n", "", "/Users/me/repo/"),
    ("darwin", 1, "", "execution error: User canceled. (-128)", connect.CLOSED),
    ("darwin", 1, "", "execution error: not allowed (-1743)", None),
    ("win32", 0, "C:/Users/me/repo\n", "", "C:/Users/me/repo"),
    ("win32", 0, "\n", "", connect.CLOSED),
    ("win32", 3, "", "", None),
    ("win32", 1, "", "Traceback", None),
    ("linux", 1, "", "", connect.CLOSED),
    ("linux", 1, "", "Gtk-WARNING: cannot open display", None),
])
def test_the_folder_dialog_is_the_os_own_and_says_closed_apart_from_unavailable(
        monkeypatch, platform, code, out, err, got):
    ran = []
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.setattr(connect.shell, "terminal", lambda: ["pwsh", "-NoLogo"])
    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/zenity" if name == "zenity" else None)
    monkeypatch.setattr(connect.subprocess, "run", lambda argv, **kw: ran.append(argv) or
                        subprocess.CompletedProcess(argv, code, out, err))
    assert connect.pick_folder() == got
    assert ran[0][0] == {"darwin": "osascript", "linux": "zenity", "win32": "pwsh"}.get(platform, sys.executable)
    if platform == "win32":
        assert "-STA" in ran[0] and "FolderBrowserDialog" in ran[0][-1]
    monkeypatch.delenv("DISPLAY")
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    if platform == "linux":
        assert connect.pick_folder() is None and len(ran) == 1, "no display: no dialog is tried"


def test_browse_says_where_no_dialog_opens_so_the_screen_asks_for_a_path(monkeypatch):
    monkeypatch.setattr(connect, "pick_folder", lambda: None)
    assert client().post("/api/folders/browse").status_code == 501
    monkeypatch.setattr(connect, "pick_folder", lambda: connect.CLOSED)
    assert client().post("/api/folders/browse").json() == {"path": ""}
    # #264 round 1: under `/api/connect/` these took the connect request of a repository so named.
    monkeypatch.setattr(connect, "pick_folder", lambda: pytest.fail("a repository's connect opened the dialog"))
    for name in ("browse", "folder"):
        assert client().post(f"/api/connect/{name}", json={"hub": "", "survey": False}).status_code == 404


# -- the guesses ----------------------------------------------------------------------


@pytest.mark.parametrize("files, gate", [
    ({"pyproject.toml": ""}, "python -m pytest"),
    ({"setup.cfg": ""}, "python -m pytest"),
    ({"package.json": json.dumps({"scripts": {"test": "vitest"}})}, "npm test"),
    ({"Cargo.toml": ""}, "cargo test"),
    ({"go.mod": ""}, "go test ./..."),
    ({"pytest.ini": "", "package.json": json.dumps({"scripts": {"test": "x"}})}, "python -m pytest"),
    ({"package.json": json.dumps({"scripts": {"build": "x"}})}, ""),
    ({}, ""),
])
def test_the_gate_is_guessed_from_the_first_file_that_says(tmp_path, files, gate):
    for name, text in files.items():
        (tmp_path / name).write_text(text, encoding="utf-8")
    slots = connect.guess(tmp_path)
    assert slots["gate_cmd"] == gate
    assert (slots["live_cmd"], slots["server_stop"]) == ("", ""), "추정하지 않는다"
    assert slots["review_dir"] == "artifacts/review" and slots["scratch_dirs"] == "artifacts/"


def test_a_python_gate_runs_in_the_conda_environment_the_readme_activates(tmp_path, monkeypatch):
    """ai-companion-voice-agent's bare `python -m pytest` ran in the server's Python, without pytest-asyncio."""

    conda = tmp_path / "anaconda3" / "Scripts" / "conda.exe"
    conda.parent.mkdir(parents=True)
    conda.write_text("", encoding="utf-8")
    monkeypatch.setenv("CONDA_EXE", str(conda))
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    (repo / "README.md").write_text("```\nconda activate voice-agent\npython -m pytest\n```\n", encoding="utf-8")
    assert connect.guess(repo)["gate_cmd"] == "python -m pytest", "an environment this machine lacks is not named"
    (tmp_path / "anaconda3" / "envs" / "voice-agent").mkdir(parents=True)
    assert connect.guess(repo)["gate_cmd"] == f'"{conda}" run --no-capture-output -n voice-agent python -m pytest'


def test_the_adapter_is_written_once_and_its_hash_kept(tmp_path):
    repo = _repo(tmp_path)
    (repo / "go.mod").write_text("module x\n", encoding="utf-8")
    assert connect.write_adapter(repo)
    text = (repo / ".wiki/adapter.toml").read_bytes()
    assert connect.record("proj")["hash"] == connect.digest(text)
    assert 'gate_cmd = "go test ./..."' in text.decode()
    assert specs._slots(repo).splitlines() == ["- `live_cmd` in `.wiki/adapter.toml`",
                                               "- `server_stop` in `.wiki/adapter.toml`"], "다음 작업 후보의 재료"
    (repo / ".wiki/adapter.toml").write_text("mine\n", encoding="utf-8")
    assert not connect.write_adapter(repo), "있는 adapter 는 덮지 않는다"
    assert (repo / ".wiki/adapter.toml").read_text(encoding="utf-8") == "mine\n"


# -- the session test -----------------------------------------------------------------


def hook_runner(event: str = "SessionStart"):
    """A stand-in CLI that starts the hook the way a host would: a child
    process that inherits the environment."""

    def run(args, cwd, env, timeout):
        return subprocess.run([sys.executable, str(HERE / "hook.py"), "claude", "session_state.py"],
                              input=json.dumps({"cwd": str(cwd), "hook_event_name": event}), env=env,
                              capture_output=True, text=True, encoding="utf-8", timeout=timeout)
    return run


def test_codex_session_probe_uses_supported_options_and_keeps_skill_overrides(tmp_path, monkeypatch):
    monkeypatch.setattr(connect, "cli_command", lambda name: [name])
    monkeypatch.setattr(connect, "cheapest", lambda: "mini")
    monkeypatch.setattr(connect, "skill_config", lambda path, env: "skills.config=[]")
    with patch.object(connect, "spawn", return_value=subprocess.CompletedProcess([], 0, "OK", "")) as spawn:
        connect.probe(tmp_path, "codex")
    args = spawn.call_args.args[0]
    assert args[:4] == ["codex", "exec", "--model", "mini"]
    assert args[args.index("--effort") + 1] == "low"
    assert args[args.index("--web-search") + 1] == "disabled"
    assert {"--no-subagents", "--no-read-memories"} <= set(args)
    assert args[-3:] == ["-c", "skills.config=[]", "Reply OK"]


def test_a_host_passes_only_when_its_own_session_start_injected(tmp_path):
    repo = _repo(tmp_path)
    connected(repo)
    before = set(connect.PROBES.glob("*")) if connect.PROBES.is_dir() else set()
    with patch.object(connect, "command", return_value=["cli"]):
        with patch.object(connect, "spawn", hook_runner()):
            assert connect.probe(repo, "claude")["ok"]
        quiet = lambda args, cwd, env, timeout: subprocess.CompletedProcess(args, 0, "OK", "")  # noqa: E731
        with patch.object(connect, "spawn", quiet):
            failed = connect.probe(repo, "claude")
            assert not failed["ok"] and failed["detail"] == "위키 hook 이 불리지 않았다"
        with patch.object(connect, "spawn", hook_runner("UserPromptSubmit")):
            assert not connect.probe(repo, "claude")["ok"], "SessionStart 의 주입만 센다"
        (repo / ".wiki/adapter.toml").unlink()   # not attached: the hook passes silently
        with patch.object(connect, "spawn", hook_runner()):
            assert not connect.probe(repo, "claude")["ok"]
    after = set(connect.PROBES.glob("*")) if connect.PROBES.is_dir() else set()
    assert after == before, "시험의 흔적은 읽은 뒤 지운다"


def test_a_probe_whose_preparation_outlasted_its_lifespan_starts_no_cli(tmp_path):
    """The model list or the skills may take long; a shutdown meanwhile leaves the CLI unstarted, whether the stop
    flag is still set or the next lifespan already opened."""

    from agent import chat_local
    from main import runtime

    repo, started = _repo(tmp_path), []
    connected(repo)
    stopping = threading.Event()

    def preparing(host):
        stopping.set()
        return ["cli"]

    with patch.object(connect, "spawn", lambda *a: started.append(a)), patch.object(runtime, "stopping", stopping):
        with patch.object(connect, "command", preparing):
            assert not connect.probe(repo, "claude")["ok"] and started == [], "종료 표시가 서 있으면 띄우지 않는다"
        stopping.clear()
        epoch = chat_local.server_epoch()

        def restarted(host):
            chat_local.end_servers()
            chat_local.reopen_servers()
            return ["cli"]

        with patch.object(connect, "command", restarted), chat_local.pin_servers(epoch):
            failed = connect.probe(repo, "claude")
        assert not failed["ok"] and "꺼지는 중" in failed["detail"] and started == [], "끝난 회차는 띄우지 않는다"


def test_the_hook_writes_nothing_without_the_variable_and_passes_when_it_cannot_write(tmp_path):
    repo = _repo(tmp_path)
    connected(repo)
    payload = json.dumps({"cwd": str(repo), "hook_event_name": "SessionStart"})
    env = {k: v for k, v in os.environ.items() if k != "WIKI_PROBE"}
    before = set(connect.PROBES.glob("*")) if connect.PROBES.is_dir() else set()
    done = subprocess.run([sys.executable, str(HERE / "hook.py"), "claude", "session_state.py"], input=payload,
                          env=env, capture_output=True, text=True, encoding="utf-8")
    assert done.returncode == 0 and "additionalContext" in done.stdout
    assert (set(connect.PROBES.glob("*")) if connect.PROBES.is_dir() else set()) == before

    nonce = "0123456789abcdef"
    blocked = connect.PROBES / f"{nonce}.jsonl"
    blocked.mkdir(parents=True)   # a directory where the file goes: the write fails
    try:
        done = subprocess.run([sys.executable, str(HERE / "hook.py"), "claude", "session_state.py"], input=payload,
                              env={**env, "WIKI_PROBE": nonce}, capture_output=True, text=True, encoding="utf-8")
        assert done.returncode == 0 and "additionalContext" in done.stdout, "기록을 못 써도 hook 은 성공한다"
    finally:
        blocked.rmdir()


# -- the hub move ------------------------------------------------------------------------


def trusted_hooks(python=None, keep=None):
    """What Codex lists back once the trust landed: every hook this install wrote, trusted (or only `keep` of them)."""
    hooks = [{"key": f"wiki-{i}", "eventName": event, "command": command, "currentHash": "h", "trustStatus": "trusted"}
             for i, (event, command) in enumerate(sorted(setup_agents.codex_mine(python)))]
    return hooks if keep is None else hooks[:keep]


@pytest.fixture
def home(tmp_path, monkeypatch):
    """The user level, empty, and an old hub whose skill links point into it.
    The CLIs' version checks and Codex's `app-server` are stood in for, and
    `Path.is_junction` is taken away: 3.11, which the README supports, has none."""

    monkeypatch.delattr(Path, "is_junction", raising=False)
    home = tmp_path / "home"
    monkeypatch.setattr(apply, "_HOME", str(home))
    monkeypatch.setenv("WIKI_USER_HOME", str(home))
    old = tmp_path / "old-hub"
    (old / "tool").mkdir(parents=True)
    (old / "tool/hook.py").write_text("", encoding="utf-8")
    for name in ("after-merge", "gone-here"):
        (old / "skills" / name).mkdir(parents=True)
    (home / ".claude/skills").mkdir(parents=True)
    for name in ("after-merge", "gone-here"):
        link = home / ".claude/skills" / name
        if os.name == "nt":
            import _winapi

            _winapi.CreateJunction(str(old / "skills" / name), str(link))
        else:
            os.symlink(old / "skills" / name, link, target_is_directory=True)
    trusted = []
    with patch.object(setup_agents, "run", return_value=""), patch.object(apply, "unusable", return_value=[]), \
         patch.object(setup_agents, "hook_shell", return_value=["sh"]), \
         patch.object(setup_agents.shutil, "which", side_effect=lambda name: name), \
         patch.object(setup_agents, "codex_hooks", side_effect=lambda home, trust, python=None, stopped=None: trusted.append(trust) or trusted_hooks(python)), \
         patch.object(connect, "trusted", return_value=False), \
         patch.object(connect, "examine", return_value=True):
        yield home, old, trusted


def test_the_move_writes_the_plan_it_checked_not_one_read_again(tmp_path, home):
    shown = connect.hub()
    real, calls = setup_agents.plan_global, []

    def drifting(*args, **kw):
        calls.append(1)
        plan = real(*args, **kw)
        return plan if len(calls) == 1 else [*plan, (tmp_path / "unshown.json", {}, ["보이지 않은 줄"])]

    with patch.object(setup_agents, "plan_global", side_effect=drifting):
        connect.move(shown["digest"])
    assert not (tmp_path / "unshown.json").exists(), "확인한 뒤에 다시 읽은 계획은 쓰지 않는다"


def test_the_digest_binds_the_commands_written_not_only_their_labels(home):
    """The same lines under another interpreter write other hook commands: a confirmed digest must not cover them."""

    with patch.object(connect, "interpreter", return_value="C:/first/python.exe"):
        first = connect.hub()
    with patch.object(connect, "interpreter", return_value="C:/second/python.exe"):
        second = connect.hub()
        assert first["lines"] == second["lines"] and first["digest"] != second["digest"]
        with pytest.raises(HTTPException, match="달라졌다"):
            connect.move(first["digest"])
    assert second["python"] == "C:/second/python.exe", "화면에 훅을 실행할 Python 이 보인다"


def test_a_move_the_server_going_down_overtook_writes_nothing(home, monkeypatch):
    from main import runtime

    stopping = threading.Event()
    stopping.set()
    monkeypatch.setattr(runtime, "stopping", stopping)
    shown, written = connect.hub(), []
    with patch.object(setup_agents, "write_plan", side_effect=lambda plan, stopped=None: written.append(plan)), \
         pytest.raises(HTTPException, match="꺼지는 중"):
        connect.move(shown["digest"])
    assert written == []


def test_a_server_going_down_mid_move_writes_no_further_file(home, monkeypatch):
    from main import runtime

    stopping, written = threading.Event(), []
    monkeypatch.setattr(runtime, "stopping", stopping)
    shown = connect.hub()
    assert len([line for line in shown["lines"]]) > 1 or shown["links"], "쓸 것이 둘 이상이어야 시험이 된다"

    def first_then_down(plan, stopped=None):
        written.append(plan[0][0])
        stopping.set()   # shutdown begins once the first file landed

    with patch.object(setup_agents, "write_plan", side_effect=first_then_down), \
         patch.object(setup_agents, "relink", side_effect=lambda *a: written.append(a[0])), \
         pytest.raises(RuntimeError, match="꺼지는 중"):
        connect.move(shown["digest"])
    assert len(written) == 1, "꺼지기 시작한 뒤에는 다음 파일도 링크도 쓰지 않는다"


def test_a_move_cut_partway_drops_every_test_of_the_old_wiring(tmp_path, home, monkeypatch):
    """Some files changed: no repository's probe of the wiring before them, nor the routine read's last check, stands."""

    from main import wiring

    monkeypatch.setattr(connect, "RECORDS", tmp_path / "records")
    connect.keep("other-project", probe={"claude": {"ok": True}}, trust=True)
    forgot = []
    monkeypatch.setattr(wiring, "forget_hub", lambda: forgot.append(1))
    shown = connect.hub()
    with patch.object(setup_agents, "write_plan", side_effect=OSError("disk full")), pytest.raises(OSError):
        connect.move(shown["digest"])
    assert connect.record("other-project")["probe"] == {} and connect.record("other-project")["trust"] is None
    assert forgot == [1]
    # A record that cannot be cleared hides neither the write's own error nor the other records' clearing.
    connect.keep("locked-project", probe={"claude": {"ok": True}})
    connect.keep("other-project", probe={"claude": {"ok": True}})
    real_keep = connect.keep

    def keep(name, **fields):
        if name == "locked-project":
            raise PermissionError("locked")
        return real_keep(name, **fields)

    with patch.object(connect, "keep", keep), \
         patch.object(setup_agents, "write_plan", side_effect=OSError("disk full")), \
         pytest.raises(OSError, match="disk full"):
        connect.move(connect.hub()["digest"])
    assert connect.record("other-project")["probe"] == {} and forgot == [1, 1]


def test_trust_goes_only_to_the_codex_homes_the_confirmation_listed(tmp_path, home):
    """A Codex home that appears after the check is not in the confirmed list, so it gets no trust."""

    real_files, real_write = apply.user_files, setup_agents.write_plan
    codex = list(real_files("codex"))
    shown, recorded = connect.hub(), []
    assert shown["trust"] and shown["homes"] == [str(file.parent) for file in codex]

    def write_plan(plan, stopped=None):   # a `CODEX_HOME` that comes to exist while the files are written, after the check
        codex.append(tmp_path / "later-codex" / "hooks.json")
        return real_write(plan, stopped)

    with patch.object(apply, "user_files", lambda agent: list(codex) if agent == "codex" else real_files(agent)), \
         patch.object(setup_agents, "write_plan", write_plan), \
         patch.object(setup_agents, "codex_hooks", side_effect=lambda h, trust, python=None, stopped=None: recorded.append(str(h)) or trusted_hooks(python)):
        connect.move(shown["digest"])
    assert recorded == shown["homes"], "확인한 목록의 홈에만 신뢰를 쓴다"


def test_a_trust_codex_never_confirmed_is_a_refusal_not_a_finished_move(home):
    """Codex listing no wiki hook (hooks switched off), one untrusted, or only some, leaves the trust missing."""

    python = connect.interpreter(None)
    hooks = trusted_hooks(python)
    untrusted = [{**hook, "trustStatus": "untrusted"} for hook in hooks]
    duplicate = [*hooks, {**hooks[0], "key": "other", "trustStatus": "untrusted"}]   # a trusted twin hides nothing
    for listed in ([], untrusted, trusted_hooks(python, keep=1), duplicate):
        shown, done = connect.hub(), []
        with patch.object(setup_agents, "codex_hooks", return_value=listed), pytest.raises(ValueError, match="Codex"):
            connect.move(shown["digest"], None, done)
        assert not any("Codex" in line for line in done), "확인되지 않은 신뢰는 확인된 것에 들지 않는다"
        with patch.object(setup_agents, "codex_hooks", return_value=listed):
            assert connect.trusted(python) is False, "평소 확인도 같은 기준이다"
    assert len(setup_agents.codex_mine(python)) > 1, "부분 집합을 시험하려면 위키 훅이 둘 이상이어야 한다"


def test_a_server_going_down_sends_no_trust_write(monkeypatch):
    """Shutdown sets its flag, then waits for the providers: a read answered in between must not write trust."""

    sent = []

    class Server:
        def __init__(self, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def request(self, method, params):
            sent.append(method)
            hooks = [{"eventName": event, "command": command, "key": "k", "currentHash": "h", "trustStatus": "untrusted"}
                     for event, command in setup_agents.codex_mine(sys.executable)]
            return {"data": [{"hooks": hooks}]}

    import agent

    monkeypatch.setattr(agent, "CodexServer", Server)
    with pytest.raises(RuntimeError, match="꺼지는 중"):
        setup_agents.codex_hooks(Path("home"), True, sys.executable, lambda: True)
    assert sent == ["hooks/list"], "읽기만 하고 쓰지 않는다"
    assert setup_agents.codex_hooks(Path("home"), False, sys.executable) and "config/batchWrite" not in sent
def test_a_codex_home_that_does_not_answer_is_a_refusal_not_a_move(tmp_path, monkeypatch):
    """vtuber-ko-tts: the wiring already pointed here and trust was in place, a slow `app-server` read as
    untrusted, and the oneshot stopped asking the owner to move what needed nothing."""

    monkeypatch.setattr(apply, "_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(connect, "hosts", lambda data=None: ["codex"])
    monkeypatch.setattr(connect, "interpreter", lambda data=None: sys.executable)
    monkeypatch.setattr(setup_agents, "plan_global", lambda *args, **kw: [])
    monkeypatch.setattr(setup_agents, "codex_hooks", lambda *args, **kw: (_ for _ in ()).throw(
        RuntimeError("Codex 응답 시간 초과: initialize")))
    with pytest.raises(ValueError):
        connect.trusted(sys.executable)
    shown = connect.hub()
    assert shown["refused"] == "Codex 신뢰를 확인하지 못했다 — Codex 응답 시간 초과: initialize"
    assert not shown["lines"] and not shown["trust"], "확인 못 한 것은 옮길 줄이 아니다"
    with pytest.raises(HTTPException):
        connect.move(shown["digest"])
    monkeypatch.setattr(setup_agents, "codex_hooks", lambda home, trust, python=None, stopped=None: trusted_hooks(python))
    assert connect.hub() == {**shown, "needed": False, "refused": "", "digest": connect.hub()["digest"]}


def test_a_probe_whose_codex_does_not_answer_records_trust_missing(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    (repo / ".wiki").mkdir()
    (repo / connect.ADAPTER).write_text('agents = ["codex"]\n[slots]\ngate_cmd = "make test"\n', encoding="utf-8")
    monkeypatch.setattr(shutil, "which", lambda name: name)
    with patch.object(connect, "probe", return_value={"ok": True}), \
         patch.object(connect, "interpreter", return_value=sys.executable), \
         patch.object(connect, "trusted", side_effect=ValueError("Codex 신뢰를 확인하지 못했다 — 연결 종료")):
        assert connect.examine(repo, wait=True)
    assert connect.record(repo.name)["trust"] is False


def test_connect_with_an_unanswered_codex_names_the_reason_and_writes_nothing(tmp_path):
    repo = _repo(tmp_path)
    shown = {"needed": True, "refused": "Codex 신뢰를 확인하지 못했다 — 시간 초과", "digest": ""}
    with patch.object(connect, "repo_of", return_value=repo), patch.object(connect, "hosts", return_value=["codex"]), \
         patch.object(connect, "hub", return_value=shown), patch.object(connect, "move") as move, \
         patch.object(connect, "write_adapter") as write:
        with pytest.raises(HTTPException) as refused:
            connect.connect(repo.name, connect.Connect())
    assert refused.value.status_code == 409 and "시간 초과" in refused.value.detail
    assert "허브 이전" not in refused.value.detail, "확인 못 한 것은 옮길 것이라 하지 않는다"
    move.assert_not_called()
    write.assert_not_called()


def test_one_handover_at_a_time_whoever_walks_it(tmp_path, monkeypatch):
    """A listing's retry and merge cleanup walk it together; the second would move an adapter the first moved."""

    entered, release, calls = threading.Event(), threading.Event(), []
    monkeypatch.setattr(connect, "record", lambda name: {"handover": {"state": "대기", "pr": 7, "ts": 0}})
    monkeypatch.setattr(connect, "_handover", lambda path, n: calls.append(n) or entered.set() or release.wait(10)
                        and {"ok": True, "reason": ""})
    listing = threading.Thread(target=connect.retried, args=(tmp_path,))
    listing.start()
    try:
        assert entered.wait(5)
        busy = connect.handover(tmp_path, 7)   # merge cleanup's direct call
        assert not busy["ok"] and "넘기는 중" in busy["reason"], "넘기는 중이면 대기로 돌려준다"
    finally:
        release.set()
        listing.join(5)
    assert calls == [7]
    assert connect.handover(tmp_path, 7)["ok"] and calls == [7, 7], "끝난 뒤에는 다시 넘길 수 있다"


def test_a_retry_whose_handover_finished_meanwhile_walks_nothing(tmp_path, monkeypatch):
    """A listing read the waiting record, then merge cleanup finished it: rewalked, a failure would put it back to
    waiting."""

    records = iter([{"handover": {"state": "대기", "pr": 7, "ts": 0}},
                    {"handover": {"state": "완료", "pr": 7, "ts": 0}}])
    walked = []
    monkeypatch.setattr(connect, "record", lambda name: next(records))
    monkeypatch.setattr(connect, "_handover", lambda path, n: walked.append(n) or {"ok": True, "reason": ""})
    assert connect.retried(tmp_path) is False and walked == []


def test_tests_stop_at_the_stop_flag_before_the_lifespan_moves(tmp_path, monkeypatch):
    """Shutdown sets the stop flag, then waits on installers before it ends Codex: nothing more starts meanwhile."""

    from main import runtime

    stopping, probed, then, kept = threading.Event(), [], [], []
    monkeypatch.setattr(runtime, "stopping", stopping)
    monkeypatch.setattr(connect, "adapter_of", lambda path: ({}, ""))
    monkeypatch.setattr(connect, "hosts", lambda data: ["claude", "codex"])
    monkeypatch.setattr(connect, "probe", lambda path, host: probed.append(host) or stopping.set() or {"ok": True})
    monkeypatch.setattr(connect, "keep", lambda name, **fields: kept.append(fields))
    monkeypatch.setattr(connect.work.feed, "put", lambda event: None)
    assert connect.examine(tmp_path, then=lambda: then.append(1), wait=True)
    assert probed == ["claude"] and kept == [] and then == [] and tmp_path.name not in connect._probing


def test_a_verification_worker_that_never_started_frees_the_repository(tmp_path, monkeypatch):
    class Unstartable(threading.Thread):
        def start(self):
            raise RuntimeError("can't start new thread")

    # `connect`'s own name only: other code caches what it found while every thread start failed
    monkeypatch.setattr(connect, "threading", SimpleNamespace(Thread=Unstartable))
    with pytest.raises(RuntimeError):
        connect.examine(tmp_path)
    assert tmp_path.name not in connect._probing


def test_tests_a_shutdown_cut_keep_nothing_and_start_no_codex_after_it(tmp_path, monkeypatch):
    """`[연결]`'s background tests are outside every shutdown join: the lifespan that began them owns them."""

    from agent import chat_local

    probing, release, kept, spawned, probed, then = threading.Event(), threading.Event(), [], [], [], []
    monkeypatch.setattr(connect, "adapter_of", lambda path: ({}, ""))
    monkeypatch.setattr(connect, "hosts", lambda data: ["claude", "codex"])
    monkeypatch.setattr(connect, "interpreter", lambda data=None: sys.executable)
    monkeypatch.setattr(connect, "probe", lambda path, host: probed.append(host) or probing.set() or release.wait(10)
                        and {"ok": True})
    monkeypatch.setattr(connect, "keep", lambda name, **fields: kept.append(fields))
    monkeypatch.setattr(connect.work.feed, "put", lambda event: None)
    popen = subprocess.Popen

    def launched(command, *args, **kwargs):
        if "app-server" in command:
            spawned.append(command)
            raise OSError("no Codex in this test")
        return popen(command, *args, **kwargs)

    monkeypatch.setattr(chat_local.subprocess, "Popen", launched)
    monkeypatch.setattr(chat_local, "cli_command", lambda name: ["codex"])
    assert connect.examine(tmp_path, then=lambda: then.append(1))   # `then` may prepare a survey
    try:
        assert probing.wait(5)
        chat_local.end_servers()
        chat_local.reopen_servers()   # the next lifespan opened the gate again
    finally:
        release.set()
    for _ in range(100):
        if tmp_path.name not in connect._probing:
            break
        time.sleep(0.05)
    assert kept == [] and spawned == [], "끊긴 시험은 결과를 남기지 않고 Codex 도 띄우지 않는다"
    assert probed == ["claude"] and then == [], "다음 호스트도, 뒤에 이어질 일도 시작하지 않는다"


def test_the_routine_hub_read_never_waits_on_codex_and_checks_once_per_ttl(monkeypatch):
    """A Codex `app-server` may take minutes: the project list and the settings line read the last check."""

    release, calls, fed = threading.Event(), [], []
    monkeypatch.setattr(connect, "hub", lambda data=None: calls.append(1) or release.wait(10) and {
        "needed": False, "refused": ""})
    monkeypatch.setattr(work.feed, "put", fed.append)

    def settled(count: int) -> None:
        for _ in range(200):
            if len(fed) >= count:
                return
            time.sleep(0.05)
        raise AssertionError("검사가 끝나지 않았다")

    wiring.forget_hub()
    try:
        started = time.monotonic()
        assert wiring.hub_seen() == {"needed": False, "refused": "", "checking": True}
        assert wiring.hub_seen()["checking"] and time.monotonic() - started < 1, "검사를 기다리지 않는다"
        release.set()
        settled(1)
        assert fed == [{"kind": "connect", "repo": ""}], "끝나면 화면이 다시 읽는다"
        assert wiring.hub_seen() == {"needed": False, "refused": "", "checking": False} and calls == [1], \
            "새 결과로는 다시 검사하지 않는다"
        wiring.forget_hub()
        assert wiring.hub_seen()["checking"], "배선이 바뀌면 다시 검사한다"
        settled(2)
    finally:
        release.set()
        wiring.forget_hub()


def test_off_windows_nothing_is_a_junction(tmp_path, monkeypatch):
    import stat

    # CPython defines the reparse tags only on Windows.
    monkeypatch.delattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", raising=False)
    assert setup_agents.is_junction(tmp_path) is False


def test_the_hub_move_lists_every_line_before_writing_and_writes_nothing_unconfirmed(tmp_path, home):
    home, old, trusted = home
    workspace = tmp_path / "ws"
    workspace.mkdir()
    repo = _repo(workspace)
    web = client()
    user = home / ".claude/settings.json"
    with patch.object(chat_channels, "WORKSPACE", workspace), patch.object(chat, "_project", "proj"):
        shown = web.get("/api/connect/proj/plan").json()["hub"]
        assert shown["needed"] and shown["trust"] and not shown["refused"]
        assert {Path(line["file"]).name for line in shown["lines"]} == {"settings.json", "hooks.json"}
        assert [(Path(k["link"]).name, k["to"] and Path(k["to"]).parent) for k in shown["links"]] == [
            ("after-merge", chat_channels.WIKI / "skills"), ("gone-here", None)]
        assert not user.exists(), "보이기만 했다"

        headers = {"x-project": "proj"}
        refused = web.post("/api/connect/proj", json={}, headers=headers)
        assert refused.status_code == 409 and "허브 이전" in refused.json()["detail"]
        stale = web.post("/api/connect/proj", json={"hub": "0" * 64}, headers=headers)
        assert stale.status_code == 409
        assert not user.exists() and not (repo / ".wiki/adapter.toml").exists(), "확인 없이는 아무것도 바뀌지 않는다"

        done = web.post("/api/connect/proj", json={"hub": shown["digest"]}, headers=headers)
        assert done.status_code == 200, done.text
    written = {line["change"] for line in shown["lines"] if Path(line["file"]) == user}
    assert written and written == set(apply.configure({}, None, None, sys.executable, "claude")), \
        "확인 창의 줄이 실제로 바뀐 줄이다"
    assert apply.user_wired("claude")
    assert Path(os.readlink(home / ".claude/skills/after-merge").removeprefix("\\\\?\\")) == \
        chat_channels.WIKI / "skills/after-merge"
    assert os.name != "nt" or setup_agents.is_junction(home / ".claude/skills/after-merge"), "정션은 정션으로 남는다"
    assert Path(os.readlink(home / ".claude/skills/gone-here").removeprefix("\\\\?\\")) == old / "skills/gone-here"
    assert trusted == [True], "Codex 신뢰는 확인한 창에서만 쓴다"
    assert (repo / ".wiki/adapter.toml").is_file()


@pytest.mark.parametrize("host", ["claude", "codex"])
def test_connection_on_a_pc_with_only_one_cli(tmp_path, home, monkeypatch, host):
    machine, _old, trusts = home
    repo = _repo(tmp_path)
    (repo / "go.mod").write_text("module x\n", encoding="utf-8")
    other = "codex" if host == "claude" else "claude"
    monkeypatch.setattr(shutil, "which", lambda name: name if name == host else None)
    shown = connect.hub()
    assert not shown["refused"], shown
    assert {Path(line["file"]) for line in shown["lines"]} == set(apply.user_files(host))
    assert shown["trust"] == (host == "codex")
    assert bool(shown["links"]) == (host == "claude")
    connect.move(shown["digest"])
    assert trusts == ([True] if host == "codex" else [])
    assert connect.write_adapter(repo)
    data, _ = connect.adapter_of(repo)
    assert data["agents"] == list(connect.HOSTS), "The shared adapter supports either teammate's CLI."
    connect.unwire(repo)
    assert not (repo / setup_agents.SETTINGS[other]).exists()

    connect.keep(repo.name, probe={host: {"ok": True}}, trust=host == "codex")
    assert connect.status(repo, {host: True})["missing"] == []
    assert apply.wiring_drift(repo) == [], "The native health check also accepts the installed host alone."
    assert not (machine / setup_agents.SETTINGS[other]).exists()


@pytest.mark.parametrize("hosts", [["claude"], ["codex"], []])
def test_connection_probe_does_not_start_an_uninstalled_cli(tmp_path, hosts, monkeypatch):
    repo = _repo(tmp_path)
    (repo / ".wiki").mkdir()
    (repo / connect.ADAPTER).write_text('agents = ["claude", "codex"]\n[slots]\ngate_cmd = "make test"\n',
                                       encoding="utf-8")
    monkeypatch.setattr(shutil, "which", lambda name: name if name in hosts else None)
    with patch.object(connect, "probe", return_value={"ok": True}) as probe, \
         patch.object(connect, "trusted", return_value=True) as trust, \
         patch.object(connect, "threading") as threads:
        assert connect.examine(repo)
        threads.Thread.call_args.kwargs["target"]()
    assert [call.args[1] for call in probe.call_args_list] == hosts
    assert trust.call_count == int("codex" in hosts)
    if not hosts:
        assert connect.hub()["refused"]
        assert connect.status(repo, ALL)["state"] == "일부"


@pytest.mark.parametrize("host", ["claude", "codex"])
def test_connection_hub_respects_the_adapter_when_both_clis_are_installed(tmp_path, home, host):
    machine, _old, trusts = home
    repo = _repo(tmp_path)
    (repo / ".wiki").mkdir()
    (repo / connect.ADAPTER).write_text(f'agents = ["{host}"]\n[slots]\ngate_cmd = "make test"\n',
                                       encoding="utf-8")
    other = "codex" if host == "claude" else "claude"
    (machine / setup_agents.SETTINGS[other]).parent.mkdir(parents=True, exist_ok=True)
    (machine / setup_agents.SETTINGS[other]).write_text("broken unrelated host config", encoding="utf-8")
    web = client()
    with patch.object(chat_channels, "WORKSPACE", tmp_path), patch.object(chat, "_project", "proj"):
        shown = web.get("/api/connect/proj/plan").json()
        assert shown["agents"] == shown["hub"]["agents"] == [host]
        assert not shown["hub"]["refused"], shown
        assert {Path(line["file"]) for line in shown["hub"]["lines"]} == set(apply.user_files(host))
        done = web.post("/api/connect/proj", json={"hub": shown["hub"]["digest"]}, headers={"x-project": "proj"})
        assert done.status_code == 200, done.text
    assert apply.user_wired(host)
    assert trusts == ([True] if host == "codex" else [])
    assert (machine / setup_agents.SETTINGS[other]).read_text(encoding="utf-8") == "broken unrelated host config"
    assert not (repo / setup_agents.SETTINGS[other]).exists()


# -- the survey --------------------------------------------------------------------------


class Spender:
    """A write session whose every turn reports `tokens` input tokens."""

    tokens = 0
    heard: list = []

    def __init__(self, path, model="", effort="", write=False, system="", bypass=False, read_roots=()):
        self.read_roots = read_roots
        self.path, self.system = Path(path), system
        self.id, self.session_id, self.alive, self.parent_id = "s", None, True, None
        self.is_codex, self.rules, self.bypass = False, [], bypass

    def say(self, text, halt=None):
        Spender.heard.append(text)
        yield Event("done", "알겠다", {"session_id": "cli", "error": False, "tokens": {"in": Spender.tokens}}, self.id)

    def reconfigure(self, model, effort):
        pass

    def stop(self, halt):
        pass

    def close(self):
        pass


@pytest.fixture
def surveyed(tmp_path):
    repo = _repo(tmp_path)
    (repo / ".git/info/exclude").write_text(".wiki/adapter.toml\n", encoding="utf-8")
    for name in ("src/a/x.py", "src/b/y.py", "README.md"):
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text("print(1)\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "code")
    connect.write_adapter(repo)
    Spender.heard = []
    with patch.object(work, "ChatSession", Spender), \
         patch.object(chat_channels, "repo_for", side_effect=lambda name: repo if name == "proj" else None), \
         patch.object(specs, "sh", lambda args, cwd, timeout=60: subprocess.CompletedProcess(args, 1, "", "no gh")
                      if args[0] == "gh" else subprocess.run(args, cwd=cwd, capture_output=True, text=True,
                                                             encoding="utf-8", timeout=timeout)):
        yield repo
    work.close_all()


def ended(name: str) -> dict:
    for _ in range(400):
        now = connect.record(name).get("survey") or {}
        if now.get("state") in ("끝", "멈춤", "실패"):
            return now
        time.sleep(0.05)
    raise AssertionError(f"조사가 끝나지 않았다 — {connect.record(name).get('survey')}")


def test_the_survey_sends_no_further_turn_once_the_tokens_reach_the_limit(surveyed):
    loop.store(survey=True, survey_tokens=10_000, survey_minutes=60, survey_model="opus")
    Spender.tokens = 50_000
    sid = survey.start(surveyed)
    assert sid == "wiki-bootstrap"
    now = ended("proj")
    assert now["state"] == "끝" and now["why"] == "토큰 한도", now
    assert len(Spender.heard) == 2, "첫 턴, 그리고 완료 보고뿐"
    assert "`.wiki/project.md`" in Spender.heard[0] and "token limit" in Spender.heard[1]
    spec = specs.load("proj", sid)
    path = Path(spec["worktree"])
    assert git(path, "log", "--format=%s", "-1") == "wiki: adapter", "원본의 adapter 가 첫 커밋이다"
    assert spec["survey"]["handover"] and spec["cell"]["model"] == "opus"
    assert "repo_lint.py" in spec["done"][0] and "--no-wiring" in spec["done"][0]


def test_a_persons_uncommitted_edit_or_file_keeps_the_survey_from_starting(surveyed):
    # Loop stage 7: ml-interactive-lab's edited how_to.md went into the survey's first commit, then was put back;
    # an untracked file outside `.wiki/` would have been published, then deleted.
    (surveyed / "README.md").write_text("mine\n", encoding="utf-8")
    (surveyed / "notes.txt").write_text("private\n", encoding="utf-8")
    loop.store(survey=True, survey_tokens=10_000, survey_minutes=60, survey_model="opus")
    assert survey.start(surveyed) is None
    now = connect.record("proj")["survey"]
    assert now["state"] == "실패" and "README.md" in now["reason"] and "notes.txt" in now["reason"], now
    assert git(surveyed, "branch", "--show-current") == "main" and not Spender.heard
    assert (surveyed / "README.md").read_text(encoding="utf-8") == "mine\n" and (surveyed / "notes.txt").exists()


def refused_with_settings(repo: Path, tracked: bool, staged: bool) -> None:
    """A person's local `env` in `.claude/settings.json` (committed `{}` first when `tracked`; staged and the
    working file put back to `{}` when `staged`), then `[연결]`: the survey refuses and never commits it."""

    file = repo / ".claude/settings.json"
    file.parent.mkdir()
    if tracked:
        file.write_text("{}\n", encoding="utf-8")
        git(repo, "add", "-f", ".claude/settings.json")
        git(repo, "commit", "-qm", "shared settings")
    file.write_text(json.dumps({"env": {"LOCAL_ONLY": "fixture"}}) + "\n", encoding="utf-8")
    if staged:
        git(repo, "add", "-f", ".claude/settings.json")
        file.write_text("{}\n", encoding="utf-8")
    connect.unwire(repo)
    loop.store(survey=True, survey_tokens=10_000, survey_minutes=60, survey_model="opus")
    assert survey.start(repo) is None
    assert ".claude/settings.json" in connect.record("proj")["survey"]["reason"]
    assert "LOCAL_ONLY" not in git(repo, "log", "--all", "--format=", "-p")


@pytest.mark.parametrize("tracked", [False, True])
@pytest.mark.parametrize("staged", [False, True])
def test_a_persons_own_settings_beside_the_wiring_keep_the_survey_from_starting(surveyed, tracked, staged):
    # PR #296 round 2: the whole settings file was committed, a person's local `env` with it. Round 3: the
    # working file matched the output of `[연결]`, but the staged blob went into `wiki: adapter`.
    refused_with_settings(surveyed, tracked, staged)


def test_a_host_the_adapter_does_not_name_is_refused_even_with_settings_unwire_cannot_read(surveyed):
    # PR #296 round 3: transforming an unselected host's malformed file raised instead of refusing.
    (surveyed / ".wiki/adapter.toml").write_text('agents = ["claude"]\n[slots]\ngate_cmd = "git --version"\n',
                                                 encoding="utf-8")
    file = surveyed / ".codex/hooks.json"
    file.parent.mkdir()
    file.write_text('{"hooks":{"UserPromptSubmit":null}}\n', encoding="utf-8")
    git(surveyed, "add", "-f", ".codex/hooks.json")
    git(surveyed, "commit", "-qm", "unused host settings")
    file.write_text('{"hooks":{"UserPromptSubmit":null},"local":true}\n', encoding="utf-8")
    connect.unwire(surveyed)
    assert survey.start(surveyed) is None
    assert ".codex/hooks.json" in connect.record("proj")["survey"]["reason"]


def test_an_untracked_wiki_page_with_a_space_does_not_keep_the_survey_from_starting(surveyed):
    # PR #296 round 2: git quotes the name, and the `.wiki/` exception read the quote.
    (surveyed / ".wiki/first notes.md").write_text("page\n", encoding="utf-8")
    loop.store(survey=True, survey_tokens=10_000, survey_minutes=60, survey_model="opus")
    Spender.tokens = 50_000
    assert survey.start(surveyed) == "wiki-bootstrap", connect.record("proj")["survey"]
    ended("proj")


def test_the_wiring_connect_wrote_goes_up_with_the_wiki_and_the_report_passes_the_gate(surveyed):
    # Loop stage 7: the `.claude/settings.json` that `[연결]` wrote was committed by the first turn, then deleted;
    # PR #296 round 1: left untracked instead, it failed the report's gate as a dirty checkout.
    connect.unwire(surveyed)
    loop.store(survey=True, survey_tokens=10_000, survey_minutes=60, survey_model="opus")
    Spender.tokens = 50_000
    sid = survey.start(surveyed)
    assert ended("proj")["state"] == "끝"
    spec = specs.load("proj", sid)
    path = Path(spec["worktree"])
    assert (path / ".claude/settings.json").is_file() and "deny" in (path / ".claude/settings.json").read_text("utf-8")
    assert git(path, "log", "--format=%s", "--", ".claude/settings.json") == "wiki: [연결] 배선"
    report = "```done-report\n" + json.dumps([{"item": spec["done"][0], "pass": True}]) + "\n```"
    report += '\n```test-cleanup\n{"audited": ["test_fixture.py"], "removed": []}\n```'
    specs.check(path, work.Run(Spender(path)), report)
    assert specs.load("proj", sid)["gate"]["ok"], specs.load("proj", sid)["gate"]


def test_an_adapter_that_was_there_before_gets_the_hash_the_handover_compares(surveyed):
    theirs = 'agents = ["claude"]\n\n[slots]\ngate_cmd = "make test"\n'
    (surveyed / ".wiki/adapter.toml").write_text(theirs, encoding="utf-8", newline="\n")
    connect.keep("proj", hash=None, adapter=None)   # as if `[연결]` found it and wrote nothing
    loop.store(survey=True, survey_tokens=10_000, survey_minutes=60, survey_model="opus")
    Spender.tokens = 50_000
    survey.start(surveyed)
    ended("proj")
    rec = connect.record("proj")
    assert rec["hash"] == connect.digest(theirs.encode()) and rec["adapter"] == theirs


def test_every_turn_runs_under_the_limit_and_an_existing_page_is_skipped(surveyed):
    (surveyed / ".wiki/project.md").write_text("---\nscope: project\n---\n# 있다\n", encoding="utf-8")
    git(surveyed, "add", "-f", ".wiki/project.md")
    git(surveyed, "commit", "-qm", "page")
    loop.store(survey=True, survey_tokens=10_000_000, survey_minutes=60, survey_model="opus")
    Spender.tokens = 10
    survey.start(surveyed)
    assert ended("proj")["state"] == "끝"
    labels = [t for t in Spender.heard]
    assert not any("`.wiki/project.md`:" in t for t in labels), "있는 project.md 의 턴은 없다"
    assert any("src/a/" in t and "src/b/" in t for t in labels)
    assert len(Spender.heard) == 5   # modules, rules, decisions, slots, the report
    assert survey.rates()["factor"] > 0 and survey.RATES.is_file(), "끝까지 간 조사가 계수를 맞춘다"


def test_a_turn_waiting_on_a_person_stops_at_the_deadline(tmp_path):
    refused = HTTPException(409, "a person's turn")
    got = []
    with patch.object(chat, "hold", side_effect=refused):
        waiting = threading.Thread(target=lambda: got.append(survey.turn(tmp_path, {}, "x", time.time() + 0.3)),
                                   daemon=True)
        waiting.start()
        waiting.join(5)
    assert got == [("cut", 0, "시간 한도")], "사람의 턴을 기다리다 한도를 넘기지 않는다"


def test_no_turn_starts_once_the_deadline_has_passed(tmp_path):
    Spender.heard = []
    with patch.object(work, "ChatSession", Spender):
        assert survey.turn(tmp_path, {}, "x", time.time() - 1) == ("cut", 0, "시간 한도")
    assert Spender.heard == [], "한도를 지난 턴은 시작하지 않는다"


class Cutter(Spender):
    """The first turn commits a page, then works on until it is stopped."""

    def say(self, text, halt=None):
        Spender.heard.append(text)
        if len(Spender.heard) == 1:
            (self.path / ".wiki/late.md").write_text("# 늦음\n", encoding="utf-8")
            git(self.path, "add", "-f", ".wiki/late.md")
            git(self.path, "commit", "-qm", "late")
            while not halt.is_set():
                time.sleep(0.05)
        yield Event("done", "알겠다", {"session_id": "cli", "error": False, "tokens": {"in": 1}}, self.id)


def test_a_turn_cut_by_the_time_limit_leaves_nothing_it_committed(surveyed):
    # Two seconds: the settings screen keeps whole minutes, so the saved file cannot say it.
    limits = {**survey.DEFAULTS, "survey": True, "survey_tokens": 10_000_000, "survey_minutes": 2 / 60}
    with patch.object(work, "ChatSession", Cutter), patch.object(survey, "settings", return_value=limits):
        survey.start(surveyed)
        now = ended("proj")
    assert now["why"] == "시간 한도", now
    survey_spec = specs.load("proj", "wiki-bootstrap")
    assert survey_spec["adapter"] is True, "조사의 슬롯 턴은 adapter 를 고친다 — guard_grant 가 연다"
    path = Path(survey_spec["worktree"])
    assert git(path, "log", "--format=%s", "-1") == "wiki: adapter", "끊긴 턴의 커밋은 HEAD 에 남지 않는다"
    assert not (path / ".wiki/late.md").exists()
    assert "late.md" in git(path, "stash", "show", "--include-untracked", "--name-only", "stash@{0}"), "stash 에 남는다"


def test_a_cut_turn_s_stash_leaves_the_wiring_connect_wrote(surveyed):
    # PR #296 round 1: a pre-existing untracked `.claude/settings.json` went into the cut turn's stash.
    connect.unwire(surveyed)
    limits = {**survey.DEFAULTS, "survey": True, "survey_tokens": 10_000_000, "survey_minutes": 2 / 60}
    with patch.object(work, "ChatSession", Cutter), patch.object(survey, "settings", return_value=limits):
        survey.start(surveyed)
        assert ended("proj")["why"] == "시간 한도"
    assert (surveyed / ".claude/settings.json").is_file()
    assert ".claude" not in git(surveyed, "stash", "show", "--include-untracked", "--name-only", "stash@{0}")


def test_a_record_read_while_it_is_kept_does_not_fail_the_write():
    # On Windows a reader holding the record open refuses the swap for a moment;
    # the survey above once ended in `실패` with no reason because of it.
    refused = []
    with refused_once(refused):
        connect.keep("proj", survey={"state": "끝"})
    assert refused and connect.record("proj")["survey"] == {"state": "끝"}


def test_a_turn_that_touches_an_existing_file_or_code_is_put_back(tmp_path):
    repo = _repo(tmp_path)
    (repo / ".wiki").mkdir()
    (repo / ".wiki/project.md").write_text("old\n", encoding="utf-8")
    (repo / ".wiki/adapter.toml").write_text("a\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "base")
    first = git(repo, "rev-parse", "HEAD")
    (repo / ".wiki/project.md").write_text("new\n", encoding="utf-8")
    (repo / ".wiki/adapter.toml").write_text("b\n", encoding="utf-8")
    (repo / "a.txt").write_text("changed\n", encoding="utf-8")
    (repo / "code.py").write_text("x\n", encoding="utf-8")
    (repo / ".wiki/modules").mkdir()
    (repo / ".wiki/modules/src.md").write_text("page\n", encoding="utf-8")
    with patch.object(specs, "sh", lambda args, cwd, timeout=60: subprocess.run(
            args, cwd=cwd, capture_output=True, text=True, encoding="utf-8")):
        assert sorted(survey.settle(repo, first)) == [".wiki/project.md", "a.txt", "code.py"]
    assert (repo / ".wiki/project.md").read_text(encoding="utf-8") == "old\n", "있는 페이지는 그대로"
    assert (repo / "a.txt").read_text(encoding="utf-8") == "a\n" and not (repo / "code.py").exists()
    assert (repo / ".wiki/adapter.toml").read_text(encoding="utf-8") == "b\n", "adapter 보정은 둔다"
    assert git(repo, "status", "--porcelain") == ""
    assert "modules/src.md" in git(repo, "ls-files", ".wiki")


def test_the_estimate_counts_what_it_reads_and_says_when_the_limit_is_under_it(tmp_path):
    repo = _repo(tmp_path)
    (repo / "big.py").write_text("x" * 40_000, encoding="utf-8")
    (repo / "package-lock.json").write_text("y" * 400_000, encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "code")
    with patch.object(specs, "sh", lambda args, cwd, timeout=60: subprocess.CompletedProcess(
            args, 0, json.dumps([{"number": 1}] * 3), "") if args[0] == "gh" else subprocess.run(
            args, cwd=cwd, capture_output=True, text=True, encoding="utf-8")):
        loop.store(survey_tokens=10_000_000, survey_minutes=600)
        guessed = survey.estimate(repo)
        assert guessed["prs"] == 3 and guessed["commits"] == 2 and guessed["files"] == 2, "잠금 파일은 뺀다"
        assert guessed["tokens"] >= 10_000 and not guessed["over"]
        loop.store(survey_tokens=10_000)
        assert survey.estimate(repo)["over"]


def test_sync_harvest_and_session_state_know_nothing_of_the_survey():
    for name in ("sync.py", "harvest.py", "session_state.py"):
        tree = ast.parse((HERE / name).read_text(encoding="utf-8"))
        imported = [a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names] + \
                   [f"{n.module}.{a.name}" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)
                    for a in n.names]
        assert not [i for i in imported if "connect" in i or "survey" in i], (name, imported)
        assert "survey" not in (HERE / name).read_text(encoding="utf-8"), f"{name} 이 조사 설정을 읽는다"


# -- the handover ----------------------------------------------------------------------------


class Merged:
    """`gh pr view` of the survey's pull request."""

    def __init__(self, commit: str | None):
        self.commit, self.real = commit, specs.sh

    def __call__(self, args, cwd, timeout=60):
        if args[0] == "gh":
            view = {"baseRefName": "main", "url": f"{URL}/pull/7",
                    "mergeCommit": {"oid": self.commit} if self.commit else None}
            return subprocess.CompletedProcess(args, 0, json.dumps(view), "")
        return self.real(args, cwd, timeout)


@pytest.fixture(scope="session")
def remote(tmp_path_factory):
    """The checkout, its bare origin behind GitHub's address, and a second
    clone, built once. Never used in place: `original` copies it."""

    top = tmp_path_factory.mktemp("handover")
    bare = top / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
    repo = _repo(top)
    git(repo, "config", f"url.{bare.as_posix()}.insteadOf", URL)
    git(repo, "remote", "add", "origin", URL)
    git(repo, "push", "-q", "-u", "origin", "main")
    # As written, so `original` can rewrite it: a Windows path is stored escaped.
    subprocess.run(["git", "clone", "-q", bare.as_posix(), str(top / "other")], check=True)
    git(top / "other", "config", "user.email", "o@o")
    git(top / "other", "config", "user.name", "o")
    return top


@pytest.fixture
def original(tmp_path, remote):
    """The original checkout, on `main`, tracking an `origin` that is GitHub's
    address in its config and a bare repository underneath; `[연결]` wrote
    its adapter. `merge(text)` lands the survey's squash on the remote."""

    bare, repo, other = tmp_path / "origin.git", tmp_path / "proj", tmp_path / "other"
    for name in ("origin.git", "proj", "other"):
        shutil.copytree(remote / name, tmp_path / name)
    for config in (repo / ".git/config", other / ".git/config"):
        text = config.read_text(encoding="utf-8")
        moved = text.replace((remote / "origin.git").as_posix(), bare.as_posix())
        assert moved != text, "a push must never reach the template's origin"
        config.write_text(moved, encoding="utf-8")
    connect.write_adapter(repo)

    def merge(text: str | None = None, push: bool = True) -> str:
        (other / ".wiki").mkdir(exist_ok=True)
        (other / ".wiki/adapter.toml").write_text(text or (repo / ".wiki/adapter.toml").read_text(encoding="utf-8"),
                                                  encoding="utf-8", newline="\n")
        (other / ".wiki/project.md").write_text("page\n", encoding="utf-8")
        git(other, "add", "-A")
        git(other, "commit", "-qm", "squash #7")
        if push:
            git(other, "push", "-q", "origin", "main")
        return git(other, "rev-parse", "HEAD")

    return repo, merge, other


def box(repo: Path) -> list[Path]:
    folder = repo / ".git/wiki-connect"
    return sorted(folder.iterdir()) if folder.is_dir() else []


def untouched(repo: Path, head: str, text: bytes) -> None:
    assert git(repo, "rev-parse", "HEAD") == head
    assert (repo / ".wiki/adapter.toml").read_bytes() == text
    assert box(repo) == []
    assert connect.record(repo.name)["handover"]["state"] == "대기"


def test_the_handover_moves_the_adapter_aside_fast_forwards_and_checks(original):
    repo, merge, _ = original
    commit = merge()
    with patch.object(specs, "sh", Merged(commit)):
        done = connect.handover(repo, 7)
    assert done["ok"], done
    assert git(repo, "rev-parse", "HEAD") == commit
    assert git(repo, "ls-files", ".wiki/adapter.toml") == ".wiki/adapter.toml"
    assert box(repo) == [] and connect.record("proj")["handover"]["state"] == "완료"


def test_the_maintenance_clone_handover_waits_until_the_main_app_came_up_on_the_merge(original, monkeypatch):
    repo, merge, _ = original
    commit = merge()
    head, text = git(repo, "rev-parse", "HEAD"), (repo / ".wiki/adapter.toml").read_bytes()
    came_up = {"at": ""}
    monkeypatch.setattr(connect.update.channels, "MAINTENANCE", True)
    monkeypatch.setattr(connect.update, "WIKI", repo)
    monkeypatch.setattr(connect.update, "followed", lambda remote: came_up["at"])
    with patch.object(specs, "sh", Merged(commit)):
        assert not connect.handover(repo, 7)["ok"]
    untouched(repo, head, text)
    for broken in (AttributeError, TypeError):   # an unreadable record; a number where a commit id belongs
        monkeypatch.setattr(connect.update, "followed", lambda remote, broken=broken: (_ for _ in ()).throw(broken()))
        with patch.object(specs, "sh", Merged(commit)):
            assert not connect.handover(repo, 7)["ok"]
        untouched(repo, head, text)
    monkeypatch.setattr(connect.update, "followed", lambda remote: came_up["at"])
    came_up["at"] = commit
    with patch.object(specs, "sh", Merged(commit)):
        assert connect.handover(repo, 7)["ok"]
    assert git(repo, "rev-parse", "HEAD") == commit


@pytest.mark.parametrize("breach", ["off base", "other remote", "dirty", "left copy", "alias wrong upstream"])
def test_the_first_two_steps_touch_nothing_when_a_condition_fails(original, breach):
    repo, merge, _ = original
    commit = merge()
    if breach == "off base":
        git(repo, "checkout", "-q", "-b", "elsewhere")
    elif breach == "alias wrong upstream":
        git(repo, "switch", "--track", "-c", base_branch(repo, "main"), "origin/main")
        git(repo, "branch", "--set-upstream-to=main")
    elif breach == "other remote":
        git(repo, "remote", "set-url", "origin", "https://github.com/x/other")
    elif breach == "dirty":
        (repo / "b.txt").write_text("mine\n", encoding="utf-8")
    else:
        (repo / ".git/wiki-connect").mkdir()
        (repo / ".git/wiki-connect/1-adapter.toml").write_text("old\n", encoding="utf-8")
    head, text = git(repo, "rev-parse", "HEAD"), (repo / ".wiki/adapter.toml").read_bytes()
    with patch.object(specs, "sh", Merged(commit)):
        assert not connect.handover(repo, 7)["ok"]
    if breach == "left copy":
        assert git(repo, "rev-parse", "HEAD") == head and (repo / ".wiki/adapter.toml").read_bytes() == text
        assert len(box(repo)) == 1, "남은 사본 위로 옮기지 않는다"
        assert "앞선 넘기기의 사본" in connect.record("proj")["handover"]["reason"]
    else:
        untouched(repo, head, text)


def test_a_copy_a_person_changed_goes_back_and_the_difference_is_shown(original):
    repo, merge, _ = original
    commit = merge()
    (repo / ".wiki/adapter.toml").write_text('[slots]\ngate_cmd = "mine"\n', encoding="utf-8")
    head, text = git(repo, "rev-parse", "HEAD"), (repo / ".wiki/adapter.toml").read_bytes()
    with patch.object(specs, "sh", Merged(commit)):
        assert not connect.handover(repo, 7)["ok"]
    untouched(repo, head, text)
    assert '+gate_cmd = "mine"' in connect.record("proj")["handover"]["reason"]


def test_an_empty_merge_commit_waits_and_the_next_listing_finishes_it(original):
    repo, merge, _ = original
    commit = merge()
    head, text = git(repo, "rev-parse", "HEAD"), (repo / ".wiki/adapter.toml").read_bytes()
    with patch.object(specs, "sh", Merged(None)):
        assert not connect.handover(repo, 7)["ok"]
    untouched(repo, head, text)
    assert "머지 커밋을 아직 모른다" in connect.record("proj")["handover"]["reason"]

    workspace = repo.parent
    with patch.object(chat_channels, "WORKSPACE", workspace), patch.object(connect, "users", return_value=ALL), \
         patch.object(specs, "sh", Merged(commit)):
        connect.rows()
        assert connect.record("proj")["handover"]["state"] == "대기", "1분에 한 번까지"
        with patch.object(connect, "RETRY", 0):
            rows = {r["id"]: r for r in connect.rows()}
    assert connect.record("proj")["handover"]["state"] == "완료"
    assert git(repo, "rev-parse", "HEAD") == commit and box(repo) == []
    assert not any("adapter 반영 대기" in m for m in rows["proj"]["missing"])


def test_a_merge_not_yet_on_the_remote_waits(original):
    repo, merge, _ = original
    commit = merge(push=False)
    head, text = git(repo, "rev-parse", "HEAD"), (repo / ".wiki/adapter.toml").read_bytes()
    with patch.object(specs, "sh", Merged(commit)):
        assert not connect.handover(repo, 7)["ok"]
    untouched(repo, head, text)


def test_a_failed_fast_forward_puts_the_copy_back(original):
    repo, merge, _ = original
    commit = merge()
    (repo / "local.txt").write_text("x\n", encoding="utf-8")
    git(repo, "add", "local.txt")
    git(repo, "commit", "-qm", "diverged")
    head, text = git(repo, "rev-parse", "HEAD"), (repo / ".wiki/adapter.toml").read_bytes()
    with patch.object(specs, "sh", Merged(commit)):
        assert not connect.handover(repo, 7)["ok"]
    untouched(repo, head, text)


def test_a_failed_check_restores_only_into_an_empty_place(original):
    repo, merge, other = original
    commit = merge()
    # A later commit on the remote changes the adapter again: after the
    # fast-forward the place holds that one, not the merged one.
    (other / ".wiki/adapter.toml").write_text("later\n", encoding="utf-8")
    git(other, "commit", "-qam", "later")
    git(other, "push", "-q", "origin", "main")
    with patch.object(specs, "sh", Merged(commit)):
        assert not connect.handover(repo, 7)["ok"]
    assert (repo / ".wiki/adapter.toml").read_text(encoding="utf-8") == "later\n", "찬 자리는 되돌리지 않는다"
    [left] = box(repo)
    assert str(left) in connect.record("proj")["handover"]["reason"], "옮긴 사본의 경로를 알린다"
    with patch.object(specs, "sh", Merged(commit)):
        assert "앞선 넘기기의 사본" in connect.handover(repo, 7)["reason"]


def test_the_merge_of_a_survey_hands_over_instead_of_the_plain_fast_forward(original):
    repo, merge, _ = original
    commit = merge()
    spec = {"id": "wiki-bootstrap", "repo": "proj", "state": "머지 대기", "pr": {"number": 7, "head": commit},
            "survey": {"handover": True}, "history": [{"ts": 0, "state": "정리됨"}], "worktree": None,
            "goal": "이 저장소의 위키 초기화"}
    specs.save(spec)
    with patch.object(specs, "sh", Merged(commit)), patch.object(loop, "forward") as forward, \
         patch.object(chat_channels, "repo_for", side_effect=lambda name: repo if name == "proj" else None):
        loop.finish(repo, spec, "main", commit, "머지됨")
    forward.assert_not_called()
    assert git(repo, "rev-parse", "HEAD") == commit
    assert any("adapter 를 넘기고" in n for n in specs.load("proj", "wiki-bootstrap")["cleanup"])


@pytest.mark.parametrize("linked", [False, True])
def test_shared_checkout_survey_returns_to_base_before_adapter_handover(original, linked):
    repo, merge, _ = original
    commit = merge()
    sibling = repo
    if linked:
        repo = sibling.parent / "selected" / sibling.name
        git(sibling, "worktree", "add", "-qb", "selected", str(repo))
        (repo / ".wiki").mkdir()
        (repo / ".wiki/adapter.toml").write_bytes((sibling / ".wiki/adapter.toml").read_bytes())
    git(repo, "switch", "-c", "wiki-bootstrap")
    git(repo, "add", ".wiki/adapter.toml")
    git(repo, "commit", "-qm", "survey adapter")
    task_head = git(repo, "rev-parse", "HEAD")
    spec = {"id": "wiki-bootstrap", "repo": "proj", "state": "머지 대기", "pr": {"number": 7, "head": task_head},
            "survey": {"handover": True}, "history": [{"ts": 0, "state": "정리됨"}], "worktree": str(repo),
            "workspace_mode": "branch", "branch": "wiki-bootstrap", "goal": "Initialize the fixture wiki"}
    specs.save(spec)
    with patch.object(specs, "sh", Merged(commit)), \
         patch.object(chat_channels, "repo_for", side_effect=lambda name: repo if name == "proj" else None):
        loop.finish(repo, spec, "main", commit, "Merged fixture survey")
    assert connect.record("proj")["handover"]["state"] == "완료"
    assert git(repo, "rev-parse", "HEAD") == commit
    assert git(repo, "branch", "--list", "wiki-bootstrap") == ""
    assert specs.load("proj", "wiki-bootstrap")["cleanup_complete"]
    if linked:
        assert git(sibling, "branch", "--show-current") == "main"
        assert git(sibling, "rev-parse", "HEAD") == commit


def test_rewriting_the_slots_keeps_every_other_table_as_written():
    old = ('agents = ["codex"]\n\n[slots]\ngate_cmd = ""\nreview_dir = "r"\n\n[release]\nversion_source = "app.json"\n\n'
           '[release.android]\nbuild = "gradlew.bat assembleRelease"  # the release build\n')
    text = connect.adapter_text({"gate_cmd": "pytest", "review_dir": "r"}, old)
    assert text.replace('gate_cmd = "pytest"', 'gate_cmd = ""') == old
    assert connect.adapter_text({"gate_cmd": "x"}, '[release]\nversion_source = "a.json"\n') == \
        '[release]\nversion_source = "a.json"\n\n[slots]\ngate_cmd = "x"\n'
    headed = '[slots]\r\ngate_cmd = ""\r\n\r\n# what the button reads\r\n[release]\r\nversion_source = "a.json"'
    assert connect.adapter_text({"gate_cmd": "x"}, headed) == headed.replace('gate_cmd = ""', 'gate_cmd = "x"')
    mixed = '[slots]\ngate_cmd = ""\n[release]\r\nversion_source = "a.json"\r\n'   # each line keeps its own ending
    assert connect.adapter_text({"gate_cmd": "x"}, mixed) == mixed.replace('gate_cmd = ""', 'gate_cmd = "x"')
    with pytest.raises(ValueError, match="slots"):   # a second `[slots]` further down would change too
        connect.adapter_text({"gate_cmd": "x"}, '[slots]\ngate_cmd = ""\n[slots.extra]\nk = "v"\n')
