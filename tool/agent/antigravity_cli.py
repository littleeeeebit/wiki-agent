"""Prompt-free discovery through the installed subscription CLI."""

from contextlib import nullcontext
from datetime import datetime
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from common import process, swap
from common.paths import DATA

PERMISSIONS = {"toolPermission": "always-proceed", "agentMode": "accept-edits",
               "allowNonWorkspaceAccess": True, "enableTerminalSandbox": False}


def permissions_match(data):
    return isinstance(data, dict) and all(type(data.get(k)) is type(v) and data[k] == v for k, v in PERMISSIONS.items())


def applied(profile: Path) -> bool:
    """`profile` holds PERMISSIONS merged over what it had; True when it had to be rewritten. The installed CLI
    rewrites this file itself and can drop a key (`enableTerminalSandbox` was gone on 2026-12-06), so every
    worker launch applies it again rather than asking the owner to redo PC setup. Malformed content is never
    overwritten: it raises `ValueError` and the bytes stay."""

    try:
        original = profile.read_bytes()
    except FileNotFoundError:
        original = None
    existing = json.loads(original.decode("utf-8")) if original is not None else {}
    if not isinstance(existing, dict):
        raise ValueError("profile is not an object")
    if permissions_match(existing):
        return False
    profile.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=profile.parent, prefix=".wiki-agy-", suffix=".tmp", delete=False) as out:
            temporary = Path(out.name)
            out.write((json.dumps({**existing, **PERMISSIONS}, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
        try:
            swap(temporary, profile)
        except PermissionError:   # another launch repaired it first and holds it open for reading: that is enough
            if not permissions_match(json.loads(profile.read_text(encoding="utf-8"))):
                raise
            return False
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    if not permissions_match(json.loads(profile.read_text(encoding="utf-8"))):
        raise ValueError("profile readback did not match")
    return True


def runtime_environment(runtime: Path) -> dict:
    env = {k: os.environ[k] for k in ("SystemRoot", "WINDIR", "SystemDrive", "ProgramData")}
    system32 = Path(env["SystemRoot"]) / "System32"
    env["PATH"] = str(system32)
    env["PATHEXT"] = ".EXE;.CMD;.BAT"
    env["ComSpec"] = str(system32 / "cmd.exe")
    for key, folder in (("HOME", "home"), ("USERPROFILE", "home"), ("APPDATA", "roaming"),
                        ("LOCALAPPDATA", "local"), ("TEMP", "tmp"), ("TMP", "tmp")):
        directory = runtime / folder
        directory.mkdir(exist_ok=True)
        env[key] = str(directory)
    return env


def executable(selected_path: str | None) -> Path:
    installed = shutil.which("agy.exe")
    if not selected_path and not installed:
        raise FileNotFoundError("설치된 Antigravity CLI (agy.exe) 경로를 입력하세요")
    path = Path(selected_path or installed)
    if not path.is_absolute() or str(path).startswith("\\\\"):
        raise ValueError("이 PC의 Antigravity CLI 절대 경로를 입력하세요")
    # Older onboarding records can point at a backup the updater has since deleted.
    if path.match("agy.exe.*.old"):
        path = path.with_name("agy.exe")
    if path.name.lower() != "agy.exe" or not path.is_file():
        raise ValueError("설치된 Antigravity CLI의 agy.exe를 선택하세요")
    return path.resolve(strict=True)


def configured_path() -> str | None:
    try:
        return json.loads((DATA / "onboarding.json").read_text(encoding="utf-8")).get("agy_path")
    except FileNotFoundError:
        return None


def _discovery(selected_path: str | None, *args: str) -> subprocess.CompletedProcess:
    from .antigravity_windows import RecoveryError, Windows
    if args not in (("--version",), ("models",), ("usage", "--json")):
        raise ValueError("지원하지 않는 Antigravity CLI 조회입니다")
    binary = executable(selected_path)
    argv = [str(binary), *args]
    win = Windows()
    temporary = Path(os.environ["LOCALAPPDATA"]) / "Temp"
    profile = Path.home() / ".gemini/antigravity-cli/settings.json"
    keep_settings = win.handle(profile, access=0x80000000, share=1) if profile.exists() else nullcontext()
    try:
        with keep_settings, tempfile.TemporaryDirectory(
            prefix="wiki-agy-discovery-", dir=temporary, ignore_cleanup_errors=True,
        ) as runtime, win.verified_image(
            binary,
        ) as image, subprocess.Popen(
            argv, executable=str(binary), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env=runtime_environment(Path(runtime)), cwd=runtime, creationflags=subprocess.CREATE_NO_WINDOW | process.SUSPENDED,
        ) as child:
            job = None
            try:
                job = process.contained(child)
                if not job:
                    raise OSError("Antigravity CLI 조회 프로세스를 격리하지 못했습니다")
                win.check_process_image(int(child._handle), image)
                win.check_command_line(int(child._handle), argv)
                process.resumed(child)
                stdout, stderr = child.communicate(timeout=30)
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
        raise ValueError("Antigravity CLI 조회 프로세스 검증 실패") from exc


def version(path: Path) -> str:
    result = _discovery(str(path), "--version")
    value = (result.stdout or result.stderr).decode("utf-8").strip()
    if result.returncode or not re.fullmatch(r"\d+\.\d+\.\d+(?:[-+][\w.+-]+)?", value):
        raise ValueError("Antigravity CLI 버전을 읽을 수 없습니다")
    return value


def models() -> list[dict]:
    result = _discovery(configured_path(), "models")
    choices = {}
    if result.returncode == 0:
        for line in result.stdout.decode("utf-8").splitlines():
            model, _, label = line.partition("\t")
            if re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}", model) and label.strip():
                choices[model] = {"id": f"agy:{model}", "label": label.strip(), "note": "Antigravity CLI",
                                  "efforts": [{"id": "", "label": "모델 기본값", "note": ""}]}
    if not choices:
        raise ValueError("공식 Antigravity CLI 모델 목록 조회 실패 · PC 준비에서 계정을 확인하세요")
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
        raise ValueError("공식 Antigravity CLI에서 계정 사용량을 조회하려면 로그인하세요")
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
