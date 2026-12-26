"""Exercise discovery with fake CLIs and installed Codex without making model calls."""

import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import Mock, patch

import pytest

from agent import ChatSession, chat_local, chat_session
from common import codex_cli
from main import connect, onboarding
from test_agent import tree  # noqa: F401


@pytest.fixture
def codex_caps():
    """Override the suite's stand-in profile to exercise discovery itself."""
    codex_cli.invalidate()
    yield
    codex_cli.invalidate()


@pytest.fixture
def binary(tmp_path, monkeypatch):
    path = tmp_path / "codex"
    path.write_bytes(b"fixture")
    for module in (chat_local, chat_session, connect, onboarding):
        monkeypatch.setattr(module, "cli_command", lambda name: [str(path)])
    monkeypatch.setattr(chat_session, "skill_config", lambda repo, env: None)
    monkeypatch.setattr(connect, "cheapest", lambda: "mini")
    return path


def catalogue(features, help_text="  -m, --model <MODEL>"):
    def run(args, **kwargs):
        assert args[1:] in (["features", "list"], ["exec", "--help"])
        return subprocess.CompletedProcess(args, 0, features if "features" in args else help_text, "")
    return patch.object(subprocess, "run", side_effect=run)


def test_legacy_config_overrides(binary):
    with catalogue("shell_tool stable true\nmulti_agent experimental true\n"):
        source = ChatSession(binary.parent, tools="Read,Glob,Grep", model="codex:m")._codex_command()
        assert "tools.view_image=false" in source and "view_image" not in source
        assert "multi_agent" in source and "multi_agent_v2" not in source
        assert chat_local._server_command(True)[0][-2:] == ["-c", "features.hooks=false"]
        isolated = ChatSession(binary.parent, model="codex:m", isolated=True, effort="low", fast=True)._codex_command()
        assert {'web_search="disabled"', 'service_tier="fast"', 'model_reasoning_effort="low"'} <= set(isolated)
        assert "--effort" not in isolated and "--no-subagents" not in isolated
        assert 'model_reasoning_effort="low"' in connect.command("codex")


def test_future_catalogue_omits_removed_and_missing_features(binary):
    with catalogue("view_image stable true\nmulti_agent removed true\nmulti_agent_v2 stable true\n"
                   "shell_tool removed false\nrequest_permissions_tool under development false\n", "  --effort=<LEVEL>\n"):
        command = ChatSession(binary.parent, model="codex:m", tools="")._codex_command()
        assert {"multi_agent", "default_mode_request_user_input", "shell_tool"}.isdisjoint(command)
        for name in ("multi_agent_v2", "request_permissions_tool", "view_image"):
            assert command[command.index(name) - 1] == "--disable"
        assert "tools.view_image=false" not in command
        assert connect.command("codex")[-3:] == ["--effort", "low", "Reply OK"]


def test_catalogue_failure_never_starts_an_unrestricted_session(binary):
    with catalogue("shell_tool stable true\nmalformed"), patch.object(subprocess, "Popen") as spawn:
        with pytest.raises(ValueError, match="Codex"):
            ChatSession(binary.parent, model="codex:m", tools="").ensure()
        spawn.assert_not_called()


@pytest.mark.parametrize("name", ["view_image", "shell_tool", "unified_exec", "apps", "plugins",
                                  "browser_use", "browser_use_external", "browser_use_full_cdp_access", "in_app_browser",
                                  "request_permissions_tool", "computer_use", "missing_shell_gates"])
@pytest.mark.parametrize("isolated", [False, True])
def test_cannot_start_when_a_boundary_cannot_be_enforced(binary, name, isolated):
    rows = {"shell_tool": "stable true", "unified_exec": "stable true"}
    if name == "missing_shell_gates":
        rows = {"renamed_shell": "stable true"}
    else:
        rows[name] = "removed true"
    with catalogue("\n".join(f"{key} {value}" for key, value in rows.items())), patch.object(subprocess, "Popen") as spawn:
        with pytest.raises(ValueError, match="Codex"):
            ChatSession(binary.parent, model="codex:m", tools="", isolated=isolated).ensure()
        spawn.assert_not_called()


def test_audio_probe_refuses_permanent_hooks(binary):
    with catalogue("hooks removed true"), patch.object(subprocess, "Popen") as spawn:
        with pytest.raises(ValueError, match="hooks"):
            chat_local.CodexServer(audio_probe=True)
        spawn.assert_not_called()


def test_permanently_disabled_tools_need_no_flags(binary):
    with catalogue("hooks removed false\nview_image removed false\nunified_exec removed false"):
        assert chat_local._server_command(True)[0] == [str(binary), "app-server"]
        args = ChatSession(binary.parent, model="codex:m", tools="")._codex_command()
        assert args == [str(binary), "app-server", "-c", 'web_search="disabled"']


def test_isolated_exec_restricts_builtin_tools_except_on_bypass(binary, tree):  # noqa: F811
    restricted = ("shell_tool", "unified_exec", "computer_use", "browser_use", "browser_use_external",
                  "browser_use_full_cdp_access", "in_app_browser", "image_generation", "sleep_tool", "goals",
                  "request_permissions_tool", "view_image")
    bypass = ChatSession(tree, model="codex:m", isolated=True, write=True, bypass=True)
    with catalogue("\n".join(f"{name} stable true" for name in restricted)):
        args = ChatSession(tree, model="codex:m", isolated=True)._codex_command()
        for name in restricted:
            assert args[args.index(name) - 1] == "--disable"
        assert set(restricted).isdisjoint(bypass._codex_command())


@pytest.mark.parametrize("output", ["", "invalid row", "hooks stable true\nbad"])
def test_detection_preserves_guidance_when_features_are_unreadable(binary, output):
    with patch.object(subprocess, "run", side_effect=[subprocess.CompletedProcess([], 0, "codex-cli fixture", ""),
                                                    subprocess.CompletedProcess([], 0, output, "")]):
        assert onboarding.detect("codex") == {"ready": False, "version": "codex-cli fixture", "path": str(binary),
                                             "error": "codex: 지원 버전과 hooks 기능을 확인하고 설치/업데이트하세요"}


def test_probes_use_temporary_homes_even_when_user_config_is_broken(binary, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(binary.parent))
    (binary.parent / "config.toml").write_text("[broken", encoding="utf-8")
    homes = []

    def probe(argv, **kwargs):
        if argv[-1] == "--version":
            return subprocess.CompletedProcess(argv, 0, "codex-cli fixture", "")
        home = Path(kwargs["env"]["CODEX_HOME"])
        assert home.is_dir() and not (home / "config.toml").exists()
        homes.append(home)
        return subprocess.CompletedProcess(argv, 0, "hooks stable true" if "features" in argv else "--effort=<LEVEL>", "")

    with patch.object(subprocess, "run", side_effect=probe):
        assert codex_cli.capabilities([str(binary)]).flags == {"--effort"}
        assert onboarding.detect("codex")["ready"]
    assert len(homes) == 3 and not any(home.exists() for home in homes)


def test_reprobe_after_auto_update(binary):
    cli = [str(binary)]
    stamp = binary.stat().st_mtime_ns
    with catalogue("view_image stable true", "  --web-search <MODE>\n  --no-subagents\n") as run:
        profile = codex_cli.capabilities(cli)
        assert profile.flags == {"--web-search", "--no-subagents"}
        assert not profile.cached and codex_cli.capabilities(cli).cached and run.call_count == 2
        os.utime(binary, ns=(stamp, stamp + 2_000_000_000))
        assert not codex_cli.capabilities(cli).cached and run.call_count == 4
        updated = binary.stat().st_mtime_ns
        binary.write_bytes(b"new")
        os.utime(binary, ns=(stamp, updated))
        codex_cli.capabilities(cli)
        assert run.call_count == 6


@pytest.mark.parametrize("detail, rejected", [
    ("WARNING: old settings\nError: unknown configuration field `tools.view_image`", True),
    ("Error: unknown configuration field `tools.view_image` for -c/--config", True),
    ("error: unrecognized option '--effort'", True),
    ("Error: Unknown feature flag: shell_tool", True),
    ("error: unexpected argument '--effort' found", True),
    ("error: invalid value 'bogus' for '--web-search <MODE>'", True),
    ("HTTP 400: invalid value 'bogus' for '--web-search'", False),
    ("HTTP 429: unexpected argument in response", False),
    ("Request timed out", False),
])
def test_only_option_rejections_clear_probe_cache(binary, detail, rejected):
    with catalogue("hooks stable true"), patch.object(connect, "skill_config", return_value=None), \
            patch.object(connect, "spawn", return_value=subprocess.CompletedProcess([], 1, "", detail)):
        assert connect.probe(binary.parent, "codex")["detail"] == detail.splitlines()[0]
        assert codex_cli.capabilities([str(binary)]).cached is not rejected


def test_initialize_drains_late_stderr_before_reporting_closed_stdout(tmp_path):
    chat = ChatSession(tmp_path, model="codex:m")
    chat._events.put({"type": "__closed__"})
    chat._stderr_reader = Mock()
    chat._stderr_reader.join.side_effect = lambda timeout: chat._stderr.append("Error: Unknown feature flag: obsolete")
    with patch.object(chat, "_send", return_value=True), pytest.raises(RuntimeError, match="Unknown feature flag: obsolete"):
        chat._call("initialize", {})


@pytest.mark.parametrize("audio", [False, True])
@pytest.mark.parametrize("stale, rejected, launches", [(True, 1, 2), (True, 2, 2), (False, 1, 1)])
def test_cached_option_rejection_retries_initialization_only_once(binary, audio, stale, rejected, launches):
    failure = 'import sys; sys.exit("Error: Unknown feature flag: obsolete")'
    success = """import sys, json
for line in sys.stdin:
    msg = json.loads(line)
    if "id" in msg:
        print(json.dumps({"id": msg["id"], "result": {"thread": {"id": "fresh"}, "config": {}}}), flush=True)
"""
    commands = []
    popen = subprocess.Popen

    def start(command, **kwargs):
        commands.append(command)
        script = failure if len(commands) <= rejected else success
        return popen([sys.executable, "-c", script], **kwargs)

    if stale:
        with catalogue("shell_tool stable true"):
            codex_cli.capabilities([str(binary)])

    def initialize():
        if audio:
            with chat_local.CodexServer(audio_probe=True, timeout=10):
                pass
        else:
            chat = ChatSession(binary.parent, model="codex:m", tools="")
            try:
                chat.ensure()
                assert chat.session_id == "fresh"
            finally:
                chat.close()

    with catalogue("shell_tool stable true\nhooks stable true\nview_image stable true") as probes, \
            patch.object(subprocess, "Popen", start):
        if launches > rejected:
            initialize()
        else:
            with pytest.raises(RuntimeError):
                initialize()
        assert len(commands) == launches and probes.call_count == 2
        gate = "hooks" if audio else "view_image"
        if stale:
            assert gate not in commands[0] and gate in commands[1]
        assert codex_cli.capabilities([str(binary)]).cached is (launches > rejected)


@pytest.mark.parametrize("error", [TimeoutError(), InterruptedError(), RuntimeError("HTTP 429")])
def test_unrelated_startup_errors_keep_cache(binary, error):
    cli = [str(binary)]
    with catalogue("hooks stable true") as probes:
        codex_cli.capabilities(cli)
        chat = ChatSession(binary.parent, model="codex:m")
        with patch.object(chat, "_spawn", chat._codex_command), patch.object(chat, "_call", side_effect=error):
            with pytest.raises(type(error)):
                chat.ensure()
        with patch.object(chat_local.CodexServer, "_start"), patch.object(chat_local.CodexServer, "__exit__"), \
                patch.object(chat_local.CodexServer, "request", side_effect=error):
            server = chat_local.CodexServer(audio_probe=True)
            server.errors = []
            with pytest.raises(type(error)):
                server.__enter__()
        assert codex_cli.capabilities(cli).cached and probes.call_count == 2


def test_thread_resume_refusal_is_not_a_cli_option_error(binary):
    chat = ChatSession(binary.parent, model="codex:m", resume="old")
    with catalogue("hooks stable true"), patch.object(chat, "_spawn", chat._codex_command), \
            patch.object(chat, "_send"), patch.object(chat, "_call", side_effect=[{}, RuntimeError("unexpected argument")]):
        codex_cli.capabilities([str(binary)])
        with pytest.raises(RuntimeError, match="unexpected argument"):
            chat.ensure()
        assert codex_cli.capabilities([str(binary)]).cached


@pytest.mark.parametrize("started", [False, True])
def test_exec_rejection_only_invalidates_before_first_event(binary, started):
    script = 'import sys; sys.stdin.read(); '
    if started:
        script += """print('{"type":"thread.started","thread_id":"id"}', flush=True); """
    script += 'sys.exit("error: unexpected argument --test")'
    popen = subprocess.Popen
    with catalogue("shell_tool stable true"), patch.object(subprocess, "Popen",
            lambda command, **opts: popen([sys.executable, "-c", script], **opts)):
        chat = ChatSession(binary.parent, model="codex:m", isolated=True)
        assert list(chat.say("test"))[-1].kind == "error"
        assert codex_cli.capabilities([str(binary)]).cached is started


@pytest.fixture
def installed_codex(tmp_path, monkeypatch):
    try:
        cli = chat_local.cli_command("codex")
    except FileNotFoundError:
        pytest.skip("Codex CLI is not installed")
    home = tmp_path / "codex"
    skill = home / "skills/fixture/SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("orca", encoding="utf-8")
    monkeypatch.setenv("CODEX_HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    return cli


def test_installed_codex_exec_profiles(installed_codex, tree, monkeypatch):  # noqa: F811
    monkeypatch.setattr(connect, "cheapest", lambda: "mini")
    commands = [ChatSession(tree, model="codex:m", isolated=True, fast=fast, effort="low",
                            write=bypass, bypass=bypass)._codex_command()
                for fast, bypass in [(False, False), (True, False), (False, True)]]
    commands.append(connect.command("codex"))
    for cmd in commands:
        # Stop at provider resolution, before any network request or model turn.
        cmd[-1:-1] = ["-c", 'model_provider="nonexistent_provider_xyz"']
        result = subprocess.run(cmd, input="test", cwd=tree, capture_output=True, text=True, encoding="utf-8", timeout=15)
        detail = result.stdout + result.stderr
        assert result.returncode and "nonexistent_provider_xyz" in detail and "not found" in detail, detail
        assert "deprecat" not in detail.lower() and not codex_cli.is_option_error(detail), detail


def test_installed_codex_app_server_profiles(installed_codex, tree, tmp_path):  # noqa: F811
    help_text = subprocess.run([*installed_codex, "app-server", "--help"], capture_output=True, text=True,
                               encoding="utf-8", check=True, timeout=15).stdout
    if "--print-startup-config" not in help_text:
        pytest.skip("Codex lacks --print-startup-config")
    profiles = ({"tools": "Read,Glob,Grep"}, {"tools": "Read,Glob,Grep,WebSearch,WebFetch"},
                {"verification": tmp_path / "artifacts"}, {"write": True, "bypass": True}, {"write": True})
    commands = [ChatSession(tree, model="codex:m", **profile)._codex_command() for profile in profiles]
    assert all(any(arg.startswith("skills.config=") for arg in cmd) for cmd in commands)
    for cmd in [*commands, chat_local._server_command(True)[0]]:
        assert not any(arg.startswith(("service_tier=", "approval_policy=", "sandbox_mode=")) for arg in cmd)
        result = subprocess.run([*cmd, "--print-startup-config"], cwd=tree, capture_output=True,
                                text=True, encoding="utf-8", timeout=30)
        assert result.returncode == 0, (cmd, result.stderr)
