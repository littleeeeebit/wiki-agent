"""Tests for the official google-colab-cli WSL runner (`tool/colab_runner.py`)."""

import json
import subprocess
from pathlib import Path

import pytest

import colab_runner

_FAKE_INFO = {"mode": "wsl", "wsl": "wsl.exe", "distro": "Ubuntu-24.04", "colab_bin": "/home/u/.colab-venv/bin/colab"}


def _stub_reuse(monkeypatch, rclone_conf: str | None) -> list[str]:
    verbs: list[str] = []

    def fake_run(_info, args, **kw):
        v = _verb(args)
        verbs.append(v)
        out = "Hardware: L4 | Shape: Standard" if v == "status" else "ok\n"
        return subprocess.CompletedProcess(args, 0, out, "")

    monkeypatch.setattr(colab_runner, "_run_cli", fake_run)
    monkeypatch.setattr(colab_runner, "_rclone_config_path", lambda _info, remote=None: rclone_conf)
    return verbs


def test_to_wsl_path_converts_windows_drives_and_keeps_posix():
    assert colab_runner.to_wsl_path(r"C:\Users\dasdk\work\script.py") == "/mnt/c/Users/dasdk/work/script.py"
    assert colab_runner.to_wsl_path("D:/wiki-agent-data/ad-video-maker/model-cache") == "/mnt/d/wiki-agent-data/ad-video-maker/model-cache"
    assert colab_runner.to_wsl_path("C:") == "/mnt/c"
    assert colab_runner.to_wsl_path("/content/out.mp4") == "/content/out.mp4"


def test_check_auth_detects_oauth_prompt_without_hanging(monkeypatch):
    info = {"mode": "wsl", "wsl": "wsl.exe", "distro": "Ubuntu-24.04", "colab_bin": "/home/u/.colab-venv/bin/colab"}
    prompt = "To authorize colab-cli, visit this URL in any browser:\nEnter the authorization code: "
    monkeypatch.setattr(colab_runner, "_run_cli",
                        lambda _info, args, **kw: subprocess.CompletedProcess(args, 1, prompt, ""))
    ok, detail = colab_runner.check_auth(info)
    assert not ok
    assert "wsl -d Ubuntu-24.04 -- /home/u/.colab-venv/bin/colab usage" in detail


def _verb(args: list[str]) -> str:
    return args[1] if args and args[0] == "--logtostderr" else args[0]


def test_run_job_runs_full_ephemeral_lifecycle_and_always_stops(tmp_path, monkeypatch):
    script = tmp_path / "run_h3.py"
    script.write_text("print('h3 ok')\n", encoding="utf-8")
    input_file = tmp_path / "in.png"
    input_file.write_bytes(b"png")
    output_file = tmp_path / "sub" / "out.mp4"
    info = {"mode": "wsl", "wsl": "wsl.exe", "distro": "Ubuntu-24.04", "colab_bin": "/home/u/.colab-venv/bin/colab"}
    calls = []

    def fake_run(_info, args, **kw):
        calls.append((args, kw))
        if _verb(args) == "usage":
            return subprocess.CompletedProcess(args, 0, "Balance: 100.0", "")
        return subprocess.CompletedProcess(args, 0, "ok\n", "")

    monkeypatch.setattr(colab_runner, "_run_cli", fake_run)
    monkeypatch.setattr(colab_runner, "_rclone_config_path", lambda _info, remote=None: None)
    res = colab_runner.run_job(
        script,
        gpu="A100",
        high_mem=True,
        model_cache="/content/drive/MyDrive/wiki-agent-models/ad-video-maker",
        install=["diffusers"],
        uploads=[(str(input_file), "/content/in.png")],
        downloads=[("/content/out.mp4", str(output_file))],
        env={"MODE": "colab"},
        info=info,
    )
    assert res["gpu"] == "A100" and res["returncode"] == 0 and res["reused"] is False and res["kept"] is False
    assert res["drive_backend"] == "drivemount"
    assert res["model_cache"] == "/content/drive/MyDrive/wiki-agent-models/ad-video-maker"
    verbs = [_verb(args) for args, _ in calls]
    assert verbs == ["usage", "new", "drivemount", "upload", "install", "exec", "exec", "download", "stop"]
    assert calls[1][1]["env_overrides"] == {"COLAB_CLI_ASSIGN_RETRIES": "0"}
    assert "--gpu" in calls[1][0] and "A100" in calls[1][0] and "--high-mem" in calls[1][0]
    assert calls[2][0][-1] == "/content/drive"
    assert "-f" in calls[5][0] and "--timeout" in calls[5][0]
    assert "-f" in calls[6][0] and "--timeout" in calls[6][0] and "0" in calls[6][0]
    assert calls[6][1].get("stream") is True   # remote script output streams live
    assert output_file.parent.is_dir()


def test_run_job_uses_rclone_headless_mount_and_flushes_without_drivemount(tmp_path, monkeypatch):
    script = tmp_path / "run_h3.py"
    script.write_text("print('h3 ok')\n", encoding="utf-8")
    info = {"mode": "wsl", "wsl": "wsl.exe", "distro": "Ubuntu-24.04", "colab_bin": "/home/u/.colab-venv/bin/colab"}
    calls = []
    exec_bodies = []

    def fake_run(_info, args, **kw):
        calls.append((args, kw))
        if _verb(args) == "exec" and "-f" in args:
            farg = args[args.index("-f") + 1]
            if farg.startswith("/mnt/"):
                win = f"{farg[5].upper()}:/{farg[7:]}"
                if Path(win).is_file():
                    exec_bodies.append(Path(win).read_text(encoding="utf-8"))
        return subprocess.CompletedProcess(args, 0, "ok\n", "")

    monkeypatch.setattr(colab_runner, "_run_cli", fake_run)
    monkeypatch.setattr(colab_runner, "_rclone_config_path", lambda _info, remote=None: "/home/u/.config/rclone/rclone.conf")
    res = colab_runner.run_job(script, gpu="L4", info=info)
    assert res["drive_backend"] == "rclone" and res["kept"] is False
    verbs = [_verb(args) for args, _ in calls]
    assert "drivemount" not in verbs
    assert verbs == ["usage", "new", "upload", "exec", "exec", "exec", "exec", "exec", "stop"]
    assert calls[2][0][-2:] == ["/home/u/.config/rclone/rclone.conf", colab_runner.REMOTE_RCLONE_CONF]
    assert any("rclone" in body and "mount" in body for body in exec_bodies)
    assert any("HF_HOME" in body for body in exec_bodies)
    assert any("vfs/stats" in body and "False\n" in body for body in exec_bodies)
    assert any("vfs/stats" in body and "True\n" in body for body in exec_bodies)


def test_run_job_keep_flushes_rclone_without_unmounting(tmp_path, monkeypatch):
    script = tmp_path / "ep1.py"
    script.write_text("print('ep1')\n", encoding="utf-8")
    verbs = _stub_reuse(monkeypatch, "/home/u/.config/rclone/rclone.conf")
    res = colab_runner.run_job(script, session="ad-measure", keep=True, info=_FAKE_INFO)
    assert res["reused"] is True and res["kept"] is True and res["drive_backend"] == "rclone"
    assert verbs == ["usage", "status", "exec", "exec", "exec", "exec"]


def test_allocate_session_walks_3tier_gpu_fallback_and_uses_high_mem_on_a100_and_t4(tmp_path, monkeypatch):
    script = tmp_path / "ok.py"
    script.write_text("print('ok')\n", encoding="utf-8")
    info = {"mode": "wsl", "wsl": "wsl.exe", "distro": "Ubuntu-24.04", "colab_bin": "/home/u/.colab-venv/bin/colab"}
    monkeypatch.setattr(colab_runner, "ALLOC_STEP_DELAY_S", 0.0)
    monkeypatch.setattr(colab_runner, "ALLOC_ROUND_BACKOFF_S", 0.0)
    new_calls = []

    def fake_run(_info, args, **kw):
        if _verb(args) == "new":
            new_calls.append(args)
            gpu = args[args.index("--gpu") + 1]
            if gpu in ("L4", "A100"):
                return subprocess.CompletedProcess(args, 1, "", f"Response: 503 Service Unavailable ({gpu})\n")
        return subprocess.CompletedProcess(args, 0, "ok\n", "")

    monkeypatch.setattr(colab_runner, "_run_cli", fake_run)
    res = colab_runner.run_job(script, gpu="L4", drive_mount=None, info=info)
    assert res["gpu"] == "T4" and res["returncode"] == 0
    assert [c[c.index("--gpu") + 1] for c in new_calls] == ["L4", "A100", "T4"]
    assert "--high-mem" not in new_calls[0]
    assert "--high-mem" in new_calls[1] and "--high-mem" in new_calls[2]


def test_session_reuse_and_keep_skips_new_and_drivemount_and_leaves_vm_alive(tmp_path, monkeypatch):
    script = tmp_path / "ep2.py"
    script.write_text("print('ep2')\n", encoding="utf-8")
    verbs = _stub_reuse(monkeypatch, None)
    res = colab_runner.run_job(script, session="ad-measure", keep=True, info=_FAKE_INFO)
    assert res["session"] == "ad-measure" and res["gpu"] == "L4" and res["reused"] is True and res["kept"] is True
    assert "new" not in verbs and "drivemount" not in verbs and "stop" not in verbs
    assert verbs == ["usage", "status", "exec", "exec", "exec"]   # drive check, env prelude, script


def test_allocate_session_fails_fast_on_412_and_backs_off_across_rounds_on_503(monkeypatch):
    info = {"mode": "wsl", "wsl": "wsl.exe", "distro": "Ubuntu-24.04", "colab_bin": "/home/u/.colab-venv/bin/colab"}
    monkeypatch.setattr(colab_runner, "ALLOC_STEP_DELAY_S", 0.0)
    monkeypatch.setattr(colab_runner, "ALLOC_ROUND_BACKOFF_S", 1.0)
    calls = []

    def fake_412(_info, args, **kw):
        calls.append(_verb(args))
        if _verb(args) == "new":
            return subprocess.CompletedProcess(args, 1, "", "Response: 412 Precondition Failed\nTooManyAssignmentsError")
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(colab_runner, "_run_cli", fake_412)
    with pytest.raises(RuntimeError, match="HTTP 412 TooManyAssignments"):
        colab_runner._allocate_session(info, "L4", False, fallback_gpus=("A100", "T4"))
    assert calls == ["new", "stop"]   # non-retryable: fails immediately on attempt 1

    calls.clear()
    clock = [0.0]
    sleeps = []

    def fake_sleep(sec):
        sleeps.append(sec)
        clock[0] += sec

    def fake_503(_info, args, **kw):
        calls.append(_verb(args))
        if _verb(args) == "new":
            clock[0] += 10.0
            return subprocess.CompletedProcess(args, 1, "", "Response: 503 Service Unavailable\n")
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(colab_runner, "_run_cli", fake_503)
    monkeypatch.setattr(colab_runner.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(colab_runner.time, "sleep", fake_sleep)
    with pytest.raises(RuntimeError, match="HTTP 503 Service Unavailable"):
        colab_runner._allocate_session(info, "L4", True, fallback_gpus=("A100", "T4"), deadline_s=65.0)
    assert calls == ["new", "stop"] * 6   # 2 full 3-tier rounds within 65s
    assert 1.0 in sleeps


def test_drivemount_aborts_immediately_when_drive_oauth_is_needed_and_stops_session(tmp_path, monkeypatch):
    script = tmp_path / "run.py"
    script.write_text("print('ok')\n", encoding="utf-8")
    info = {"mode": "wsl", "wsl": "wsl.exe", "distro": "Ubuntu-24.04", "colab_bin": "/home/u/.colab-venv/bin/colab"}
    verbs = []

    def fake_run(_info, args, **kw):
        v = _verb(args)
        verbs.append(v)
        if v == "drivemount":
            out = (
                "[colab] REQUIRED: Google Drive Authorization needed.\n"
                "Please visit:\n\nhttps://accounts.google.com/o/oauth2/auth?scope=drive\n"
                "Press Enter after you have granted access... "
            )
            return subprocess.CompletedProcess(args, -99, out, "")
        return subprocess.CompletedProcess(args, 0, "ok\n", "")

    monkeypatch.setattr(colab_runner, "_run_cli", fake_run)
    monkeypatch.setattr(colab_runner, "_rclone_config_path", lambda _info, remote=None: None)
    with pytest.raises(RuntimeError) as exc_info:
        colab_runner.run_job(script, gpu="L4", keep=True, info=info)
    msg = str(exc_info.value)
    assert "Google Drive 영구 자동 마운트 최초 1회 인증" in msg
    assert "auth-drive" in msg
    assert verbs == ["usage", "new", "drivemount", "stop"]   # even with keep=True, broken setup stops VM


def test_run_job_omits_high_mem_for_l4_and_stops_session_on_exec_failure(tmp_path, monkeypatch):
    script = tmp_path / "fail.py"
    script.write_text("raise SystemExit(1)\n", encoding="utf-8")
    info = {"mode": "wsl", "wsl": "wsl.exe", "distro": "Ubuntu-24.04", "colab_bin": "/home/u/.colab-venv/bin/colab"}
    calls = []

    def fake_run(_info, args, **kw):
        calls.append(args)
        if _verb(args) == "exec":
            return subprocess.CompletedProcess(args, 1, "boom\n", "")
        return subprocess.CompletedProcess(args, 0, "ok\n", "")

    monkeypatch.setattr(colab_runner, "_run_cli", fake_run)
    with pytest.raises(RuntimeError, match="colab exec 실패"):
        colab_runner.run_job(script, gpu="L4", high_mem=True, drive_mount=None, info=info)
    assert "--high-mem" not in calls[1]
    assert all(_verb(c) != "drivemount" for c in calls)
    assert _verb(calls[-1]) == "stop"


def test_cli_status_and_stop_commands(monkeypatch, capsys):
    info = {"mode": "wsl", "wsl": "wsl.exe", "distro": "Ubuntu-24.04", "colab_bin": "/home/u/.colab-venv/bin/colab"}
    monkeypatch.setattr(colab_runner, "detect", lambda: info)
    monkeypatch.setattr(colab_runner, "check_auth", lambda _info: (False, "login needed"))
    monkeypatch.setattr(colab_runner, "_rclone_config_path", lambda _info, remote=None: "/home/u/.config/rclone/rclone.conf")
    assert colab_runner.main(["status"]) == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["available"] is True and payload["authenticated"] is False and payload["distro"] == "Ubuntu-24.04"
    assert payload["drive_persistent_auth"] is True
    assert payload["drive_cache"] == colab_runner.DEFAULT_DRIVE_CACHE
    assert payload["default_fallbacks"]["L4"] == ["A100", "T4"]

    seen = []
    monkeypatch.setattr(colab_runner, "_rclone_config_path", lambda _info, remote=None: None)
    monkeypatch.setattr(colab_runner, "_run_cli",
                        lambda _info, args, **kw: seen.append(args) or subprocess.CompletedProcess(args, 0, "stopped\n", ""))
    assert colab_runner.main(["stop", "--session", "ad-measure"]) == 0
    assert seen == [["stop", "-s", "ad-measure"]]


def test_env_vars_and_measure_env_handoff(monkeypatch):
    info = {"mode": "wsl", "wsl": "wsl.exe", "distro": "Ubuntu-24.04", "colab_bin": "/home/u/.colab-venv/bin/colab"}
    monkeypatch.setattr(colab_runner, "detect", lambda: info)
    got = colab_runner.env_vars()
    assert Path(got["WIKI_COLAB_RUNNER"]).name == "colab_runner.py"
    assert got["WIKI_COLAB_DISTRO"] == "Ubuntu-24.04"
    assert got["WIKI_COLAB_BIN"] == "/home/u/.colab-venv/bin/colab"
    assert got["WIKI_COLAB_DRIVE_CACHE"] == "/content/drive/MyDrive/wiki-agent-models"
