"""Tests for the official google-colab-cli WSL runner (`tool/colab_runner.py`)."""

import json
import subprocess
from pathlib import Path

import pytest

import colab_runner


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


def test_run_job_runs_full_ephemeral_lifecycle_and_always_stops(tmp_path, monkeypatch):
    script = tmp_path / "run_h3.py"
    script.write_text("print('h3 ok')\n", encoding="utf-8")
    input_file = tmp_path / "in.png"
    input_file.write_bytes(b"png")
    output_file = tmp_path / "sub" / "out.mp4"
    info = {"mode": "wsl", "wsl": "wsl.exe", "distro": "Ubuntu-24.04", "colab_bin": "/home/u/.colab-venv/bin/colab"}
    calls = []

    def fake_run(_info, args, **kw):
        calls.append((args, kw.get("stream", False)))
        if args[0] == "usage":
            return subprocess.CompletedProcess(args, 0, "Balance: 100.0", "")
        return subprocess.CompletedProcess(args, 0, "ok\n", "")

    monkeypatch.setattr(colab_runner, "_run_cli", fake_run)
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
    assert res["gpu"] == "A100" and res["returncode"] == 0
    assert res["model_cache"] == "/content/drive/MyDrive/wiki-agent-models/ad-video-maker"
    verbs = [args[0] for args, _ in calls]
    assert verbs == ["usage", "new", "drivemount", "upload", "install", "exec", "exec", "download", "stop"]
    assert "--gpu" in calls[1][0] and "A100" in calls[1][0] and "--high-mem" in calls[1][0]
    assert calls[2][0][-1] == "/content/drive"
    assert "HF_HOME" in calls[5][0][-1] and "/content/drive/MyDrive/wiki-agent-models/ad-video-maker" in calls[5][0][-1]
    assert calls[6][1] is True   # remote script output streams live
    assert output_file.parent.is_dir()


def test_run_job_omits_high_mem_for_l4_and_stops_session_on_exec_failure(tmp_path, monkeypatch):
    script = tmp_path / "fail.py"
    script.write_text("raise SystemExit(1)\n", encoding="utf-8")
    info = {"mode": "wsl", "wsl": "wsl.exe", "distro": "Ubuntu-24.04", "colab_bin": "/home/u/.colab-venv/bin/colab"}
    calls = []

    def fake_run(_info, args, **kw):
        calls.append(args)
        if args[0] == "exec":
            return subprocess.CompletedProcess(args, 1, "boom\n", "")
        return subprocess.CompletedProcess(args, 0, "ok\n", "")

    monkeypatch.setattr(colab_runner, "_run_cli", fake_run)
    with pytest.raises(RuntimeError, match="colab exec 실패"):
        colab_runner.run_job(script, gpu="L4", high_mem=True, drive_mount=None, info=info)
    assert "--high-mem" not in calls[1]
    assert all(c[0] != "drivemount" for c in calls)
    assert calls[-1][0] == "stop"


def test_cli_status_returns_json_and_exit_code(monkeypatch, capsys):
    info = {"mode": "wsl", "wsl": "wsl.exe", "distro": "Ubuntu-24.04", "colab_bin": "/home/u/.colab-venv/bin/colab"}
    monkeypatch.setattr(colab_runner, "detect", lambda: info)
    monkeypatch.setattr(colab_runner, "check_auth", lambda _info: (False, "login needed"))
    assert colab_runner.main(["status"]) == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["available"] is True and payload["authenticated"] is False and payload["distro"] == "Ubuntu-24.04"
    assert payload["drive_cache"] == colab_runner.DEFAULT_DRIVE_CACHE


def test_env_vars_and_measure_env_handoff(monkeypatch):
    info = {"mode": "wsl", "wsl": "wsl.exe", "distro": "Ubuntu-24.04", "colab_bin": "/home/u/.colab-venv/bin/colab"}
    monkeypatch.setattr(colab_runner, "detect", lambda: info)
    got = colab_runner.env_vars()
    assert Path(got["WIKI_COLAB_RUNNER"]).name == "colab_runner.py"
    assert got["WIKI_COLAB_DISTRO"] == "Ubuntu-24.04"
    assert got["WIKI_COLAB_BIN"] == "/home/u/.colab-venv/bin/colab"
    assert got["WIKI_COLAB_DRIVE_CACHE"] == "/content/drive/MyDrive/wiki-agent-models"
