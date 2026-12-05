"""Prompt-free discovery through the installed subscription CLI."""

from contextlib import nullcontext
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from common import process
from common.paths import DATA

# The Google-signed Windows x64 build covered by the launch measurements.
BUILD_SHA256 = "1f9bb9c4f41f20af8dd1f9abedbc9d05c11c52c0cdcd84f8eba17f444a2dc826"
PERMISSIONS = {"toolPermission": "always-proceed", "agentMode": "accept-edits",
               "allowNonWorkspaceAccess": True, "enableTerminalSandbox": False}


def permissions_match(data):
    return isinstance(data, dict) and all(type(data.get(k)) is type(v) and data[k] == v for k, v in PERMISSIONS.items())


def runtime_environment(runtime: Path) -> dict:
    env = {k: os.environ[k] for k in ("SystemRoot", "WINDIR", "SystemDrive", "ProgramData")}
    env["AGY_CLI_DISABLE_AUTO_UPDATE"] = "true"  # A pinned build must not start its background updater.
    for key, folder in (("HOME", "home"), ("USERPROFILE", "home"), ("APPDATA", "roaming"),
                        ("LOCALAPPDATA", "local"), ("TEMP", "tmp"), ("TMP", "tmp")):
        directory = runtime / folder
        directory.mkdir(exist_ok=True)
        env[key] = str(directory)
    return env


def executable(selected_path: str | None) -> Path:
    installed = shutil.which("agy.exe")
    if not selected_path and not installed:
        raise FileNotFoundError("Gemini CLI 1.5.24 실행 파일 경로를 입력하세요")
    path = Path(selected_path or installed)
    if not path.is_absolute() or str(path).startswith("\\\\"):
        raise ValueError("이 PC의 Gemini CLI 절대 경로를 입력하세요")
    if selected_path and not path.is_file():
        raise FileNotFoundError("선택한 Gemini CLI 파일이 없습니다. 설치된 실행 파일 경로를 입력하세요")
    # The official updater keeps the preceding executable next to the replacement.
    candidates = [path] if selected_path else [path, *sorted(path.parent.glob("agy.exe.*.old"), reverse=True)]
    for candidate in candidates:
        if candidate.is_file():
            with candidate.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() == BUILD_SHA256:
                    return candidate.resolve(strict=True)
    raise ValueError("지원하는 Windows x64 Gemini CLI 1.5.24 파일을 선택하세요")


def configured_path() -> str | None:
    try:
        return json.loads((DATA / "onboarding.json").read_text(encoding="utf-8")).get("agy_path")
    except FileNotFoundError:
        return None


def _discovery(selected_path: str | None, *args: str) -> subprocess.CompletedProcess:
    from .antigravity_windows import RecoveryError, Windows
    if args not in (("models",), ("usage", "--json")):
        raise ValueError("지원하지 않는 Gemini CLI 조회입니다")
    binary = executable(selected_path)
    argv = [str(binary), *args]
    win = Windows()
    temporary = Path(os.environ["LOCALAPPDATA"]) / "Temp"
    profile = Path.home() / ".gemini/antigravity-cli/settings.json"
    keep_settings = win.handle(profile, access=0x80000000, share=1) if profile.exists() else nullcontext()
    try:
        with keep_settings, tempfile.TemporaryDirectory(prefix="wiki-agy-discovery-", dir=temporary) as runtime, win.verified_image(
            binary, BUILD_SHA256,
        ) as image, subprocess.Popen(
            argv, executable=str(binary), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env=runtime_environment(Path(runtime)), cwd=runtime, creationflags=subprocess.CREATE_NO_WINDOW | process.SUSPENDED,
        ) as child:
            job = None
            try:
                job = process.contained(child)
                if not job:
                    raise OSError("Gemini CLI 조회 프로세스를 격리하지 못했습니다")
                win.check_process_image(int(child._handle), image)
                win.check_command_line(int(child._handle), argv)
                process.resumed(child)
                stdout, stderr = child.communicate(timeout=15)
                return subprocess.CompletedProcess(argv, child.returncode, stdout, stderr)
            finally:
                if job:
                    try:
                        win.retire_job(job)
                    finally:
                        win.k.CloseHandle(job)
                if child.poll() is None:
                    child.kill()
                child.wait()
    except RecoveryError as exc:
        raise ValueError("Gemini CLI 조회 프로세스 검증 실패") from exc


def models() -> list[dict]:
    result = _discovery(configured_path(), "models")
    choices = {}
    if result.returncode == 0:
        for line in result.stdout.decode("utf-8").splitlines():
            model, _, label = line.partition("\t")
            if re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}", model) and label.strip():
                choices[model] = {"id": f"agy:{model}", "label": label.strip(), "note": "Gemini CLI · 앱 실행 검증 대기",
                                  "efforts": [{"id": "", "label": "모델 기본값", "note": ""}]}
    if not choices:
        raise ValueError("공식 Gemini CLI 모델 목록 조회 실패 · PC 준비에서 계정을 확인하세요")
    return list(choices.values())


def account(selected_path: str | None) -> list | None:
    proc = _discovery(selected_path, "usage", "--json")
    if proc.returncode:
        return None
    reply = json.loads(proc.stdout)
    cmd = reply.get("command") if isinstance(reply, dict) else None
    if isinstance(cmd, dict) and cmd.get("name") == "usage" and reply.get("status") == "SUCCESS" and isinstance(cmd.get("data"), dict):
        groups = cmd["data"].get("groups")
        if isinstance(groups, list):
            return groups
    return None


def quota() -> list[dict]:
    groups = account(configured_path())
    if groups is None:
        raise ValueError("공식 Gemini CLI에서 계정 사용량을 조회하려면 로그인하세요")
    windows = []
    for group in groups:
        for bucket in group["buckets"]:
            remaining = bucket.get("remaining_fraction")
            reset = datetime.fromisoformat(bucket["reset_time"]) if bucket.get("reset_time") else None
            windows.append({"name": f"{group['name']} · {bucket['name']}",
                            "used_percent": round(100 * (1 - remaining), 2)
                            if type(remaining) in (int, float) and 0 <= remaining <= 1 else None,
                            "window_minutes": {"weekly": 10080, "5h": 300}.get(bucket.get("window")),
                            "resets_at": int(reset.timestamp()) if reset and reset.tzinfo else None})
    return windows
