"""Official Google Colab CLI runner over WSL for remote GPU/high-RAM oneshot measurements.

Runs ephemeral or reusable Colab sessions (`new -> drivemount -> upload -> install -> exec -> download -> stop`)
via `wsl.exe -d <distro> -- <colab_bin> ...` without shell-quoting hazards or stdin hangs, supports 3-tier GPU
fallback (`L4 -> A100 --high-mem -> T4 --high-mem`), configurable 503 capacity backoff retries, and guaranteed
session cleanup so Colab compute units are never leaked.
"""

from __future__ import annotations

import argparse
import functools
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path

DEFAULT_DISTRO = "Ubuntu-24.04"
DEFAULT_GPU = "L4"
DEFAULT_FALLBACK_GPUS = {
    "L4": ("A100", "T4"),
    "A100": ("L4", "T4"),
    "T4": ("L4", "A100"),
}
DEFAULT_DRIVE_MOUNT = "/content/drive"
DEFAULT_DRIVE_CACHE = "/content/drive/MyDrive/wiki-agent-models"
DEFAULT_RCLONE_REMOTE = "gdrive"
REMOTE_RCLONE_CONF = "/tmp/.wiki_rclone.conf"
REMOTE_RCLONE_RC = "http://127.0.0.1:5572"
ALLOC_DEADLINE_S = 180.0
ALLOC_ATTEMPT_TIMEOUT_S = 45.0
ALLOC_STEP_DELAY_S = 2.0
ALLOC_ROUND_BACKOFF_S = 15.0
ALLOC_MAX_BACKOFF_S = 60.0
HIGH_MEM_GPUS = frozenset({"T4", "A100", "H100", "G4"})   # L4 and TPUs have a single shape (`colab new --help`)
AUTH_HINT = (
    "Colab CLI 인증이 필요합니다. 터미널에서 아래 명령을 한 번 실행해 Google 계정 로그인을 완료하세요:\n"
    "  wsl -d {distro} -- {colab_bin} usage"
)
DRIVE_AUTH_HINT = (
    "Google Drive 영구 자동 마운트 최초 1회 인증이 필요합니다. "
    "Colab 기본 drivemount는 새 VM마다 브라우저 승인을 요구하므로, 터미널에서 아래 명령을 딱 한 번 실행하면 이후 모든 Colab 세션에서 자동 마운트됩니다:\n"
    "  python {runner_path} auth-drive"
)
_OAUTH_PROMPT = re.compile(r"To authorize colab-cli|Enter the authorization code|accounts\.google\.com/o/oauth2", re.I)
_DRIVE_AUTH_PROMPT = re.compile(
    r"REQUIRED:\s*Google Drive Authorization needed|Press Enter after you have granted access|unauthorized_redirect_uri",
    re.I,
)
_DRIVE_ABORT = re.compile(r"Press Enter after you have granted access", re.I)
_RETRYABLE_ALLOC = re.compile(r"Response:\s*50[234]\b|Error 50[234]\b|50[234]\s+Service Unavailable|ReadTimeout|timed out", re.I)


def to_wsl_path(path: str | Path) -> str:
    """Convert a Windows drive path (`C:\\a\\b` or `D:/a/b`) to `/mnt/<drive>/a/b`; keep POSIX paths as-is."""

    text = str(path)
    if match := re.match(r"^([a-zA-Z]):[\\/](.*)$", text):
        drive, rest = match.group(1).lower(), match.group(2).replace("\\", "/")
        return f"/mnt/{drive}/{rest}" if rest else f"/mnt/{drive}"
    if match := re.match(r"^([a-zA-Z]):$", text):
        return f"/mnt/{match.group(1).lower()}"
    return text.replace("\\", "/")


def _wsl_exe() -> str | None:
    return shutil.which("wsl.exe") or shutil.which("wsl")


@functools.lru_cache(maxsize=4)
def detect(distro: str | None = None, colab_bin: str | None = None) -> dict[str, str] | None:
    """Locate WSL + installed `google-colab-cli` binary, or `None` when unavailable on this host."""

    distro = distro or os.environ.get("WIKI_COLAB_DISTRO") or DEFAULT_DISTRO
    explicit = colab_bin or os.environ.get("WIKI_COLAB_BIN")
    if os.name == "nt":
        wsl = _wsl_exe()
        if not wsl:
            return None
        probe = (
            f'if [ -x "{explicit}" ]; then printf "%s" "{explicit}"; '
            'elif [ -x "$HOME/.colab-venv/bin/colab" ]; then printf "%s" "$HOME/.colab-venv/bin/colab"; '
            'elif command -v colab >/dev/null 2>&1; then command -v colab; fi'
            if explicit else
            'if [ -x "$HOME/.colab-venv/bin/colab" ]; then printf "%s" "$HOME/.colab-venv/bin/colab"; '
            'elif command -v colab >/dev/null 2>&1; then command -v colab; fi'
        )
        try:
            done = subprocess.run([wsl, "-d", distro, "--", "bash", "-lc", probe],
                                  capture_output=True, text=True, encoding="utf-8", errors="replace",
                                  stdin=subprocess.DEVNULL, timeout=15)
        except (OSError, subprocess.SubprocessError):
            return None
        found = done.stdout.strip()
        if done.returncode or not found:
            return None
        return {"mode": "wsl", "wsl": wsl, "distro": distro, "colab_bin": found}
    found = explicit if explicit and Path(explicit).is_file() else shutil.which("colab")
    return {"mode": "native", "distro": "", "colab_bin": found} if found else None


def env_vars() -> dict[str, str]:
    """Environment variables handed to measurement/smoke processes when Colab CLI is installed on this host."""

    info = detect()
    if not info:
        return {}
    out = {"WIKI_COLAB_RUNNER": str(Path(__file__).resolve()), "WIKI_COLAB_BIN": info["colab_bin"],
           "WIKI_COLAB_DRIVE_CACHE": DEFAULT_DRIVE_CACHE}
    if info["distro"]:
        out["WIKI_COLAB_DISTRO"] = info["distro"]
    return out


def _base_cmd(info: dict[str, str], env_overrides: dict[str, str] | None = None) -> list[str]:
    if info["mode"] == "wsl":
        prefix = ["env", *(f"{k}={v}" for k, v in (env_overrides or {}).items())] if env_overrides else []
        return [info["wsl"], "-d", info["distro"], "--", *prefix, info["colab_bin"]]
    return [info["colab_bin"]]


def _subprocess_env(info: dict[str, str], env_overrides: dict[str, str] | None = None) -> dict[str, str] | None:
    if info["mode"] == "wsl":
        # Strip WSLENV so host HTTP_PROXY/HTTPS_PROXY (e.g. netcap loopback proxy) cannot leak into WSL.
        if "WSLENV" not in os.environ:
            return None
        return {k: v for k, v in os.environ.items() if k.upper() != "WSLENV"}
    return {**os.environ, **env_overrides} if env_overrides else None


def _run_cli(
    info: dict[str, str],
    args: list[str],
    *,
    timeout: float | None = 120,
    stream: bool = False,
    env_overrides: dict[str, str] | None = None,
    abort_pattern: re.Pattern[str] | None = None,
) -> subprocess.CompletedProcess:
    cmd = [*_base_cmd(info, env_overrides), *args]
    sub_env = _subprocess_env(info, env_overrides)
    if not stream and abort_pattern is None:
        return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              stdin=subprocess.DEVNULL, timeout=timeout, env=sub_env)
    lines: list[str] = []
    aborted = False
    timed_out = False
    with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                          encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL, env=sub_env) as proc:
        assert proc.stdout is not None
        timer = None
        if timeout is not None:
            def _kill():
                nonlocal timed_out
                timed_out = True
                try:
                    proc.kill()
                except OSError:
                    pass
            timer = threading.Timer(timeout, _kill)
            timer.daemon = True
            timer.start()
        try:
            for line in proc.stdout:
                lines.append(line)
                if stream:
                    sys.stdout.write(line)
                    sys.stdout.flush()
                if abort_pattern is not None and abort_pattern.search(line):
                    aborted = True
                    try:
                        proc.kill()
                    except OSError:
                        pass
                    break
            code = proc.wait(timeout=15)
        finally:
            if timer is not None:
                timer.cancel()
    output = "".join(lines)
    if timed_out and not aborted:
        raise subprocess.TimeoutExpired(cmd, timeout or 0, output=output)
    return subprocess.CompletedProcess(cmd, -99 if aborted else code, output, "")


def _needs_auth(text: str) -> bool:
    return bool(_OAUTH_PROMPT.search(text or ""))


def _summary_lines(text: str, limit: int = 400) -> str:
    kept = [
        line.strip() for line in (text or "").splitlines()
        if line.strip() and "keyring.backend - DEBUG" not in line and not line.strip().startswith(("<", "}", "*{"))
    ]
    return "\n".join(kept[-8:])[-limit:]


def _diagnose_allocation_error(text: str, gpu: str, *, timed_out: bool = False) -> str:
    if _needs_auth(text):
        return "Colab OAuth 인증이 만료되었거나 필요합니다."
    if re.search(r"TooManyAssignments|Response:\s*412\b|412\s+Precondition", text, re.I):
        return f"Colab 동시 활성 세션 한도 초과(HTTP 412 TooManyAssignments)로 {gpu} 세션을 할당할 수 없습니다."
    if re.search(r"Response:\s*50[234]\b|Error 50[234]\b|50[234]\s+Service Unavailable", text, re.I):
        return f"Colab 외부 백엔드/GPU 용량 일시 불가(HTTP 503 Service Unavailable)로 {gpu} 세션 할당이 거부되었습니다."
    if re.search(r"Response:\s*403\b|Forbidden|ineligible|compute units|quota|rejected accelerator", text, re.I):
        return f"Colab 계정 권한·구독 등급 또는 컴퓨트 유닛 한도로 {gpu} 세션을 할당할 수 없습니다."
    if timed_out:
        return f"Colab {gpu} 세션 할당 응답이 제한 시간 내에 오지 않았습니다."
    return f"Colab {gpu} 세션 할당 실패"


def check_auth(info: dict[str, str] | None = None) -> tuple[bool, str]:
    """Check whether `colab` has a valid saved OAuth/ADC login without ever blocking on stdin."""

    info = info or detect()
    if not info:
        return False, "WSL 또는 google-colab-cli가 설치돼 있지 않습니다."
    try:
        done = _run_cli(info, ["usage"], timeout=30)
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"Colab CLI 상태 확인 실패: {exc}"
    combined = (done.stdout or "") + "\n" + (done.stderr or "")
    if _needs_auth(combined):
        return False, AUTH_HINT.format(distro=info["distro"] or DEFAULT_DISTRO, colab_bin=info["colab_bin"])
    if done.returncode:
        return False, combined.strip() or f"colab usage 종료 코드 {done.returncode}"
    return True, done.stdout.strip()


def _parse_mapping(items: list[str]) -> list[tuple[str, str]]:
    out = []
    for raw in items:
        if "=" not in raw:
            raise ValueError(f"경로 매핑은 SRC=DST 형식이어야 합니다: {raw}")
        src, dst = raw.split("=", 1)
        if not src.strip() or not dst.strip():
            raise ValueError(f"경로 매핑의 양쪽이 비어 있습니다: {raw}")
        out.append((src.strip(), dst.strip()))
    return out


def _stop_session(info: dict[str, str], session: str) -> None:
    try:
        _run_cli(info, ["stop", "-s", session], timeout=60)
    except (OSError, subprocess.SubprocessError):
        pass


def _session_active(info: dict[str, str], session: str) -> tuple[bool, str]:
    """Return `(True, gpu_label)` when `session` is already alive and reachable on Colab."""

    try:
        done = _run_cli(info, ["status", "-s", session], timeout=30)
    except (OSError, subprocess.SubprocessError):
        return False, ""
    if done.returncode != 0:
        return False, ""
    text = (done.stdout or "") + "\n" + (done.stderr or "")
    match = re.search(r"\b(H100|A100|L4|G4|T4|CPU)\b", text)
    return True, match.group(1) if match else "REUSED"


def _exec_code(info: dict[str, str], session: str, code: str, *, timeout: float | None = 60,
               exec_timeout: float = 0, stream: bool = False) -> subprocess.CompletedProcess:
    """Execute inline Python code in a Colab session via a temporary file (`colab exec -f`)."""

    fd, tmp_name = tempfile.mkstemp(prefix="wiki-colab-", suffix=".py")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(code)
        remote_arg = to_wsl_path(tmp_path) if info["mode"] == "wsl" else str(tmp_path)
        return _run_cli(info, ["exec", "-s", session, "-f", remote_arg, "--timeout", str(exec_timeout)],
                        timeout=timeout, stream=stream)
    finally:
        tmp_path.unlink(missing_ok=True)


def _rclone_remote() -> str:
    return os.environ.get("WIKI_COLAB_RCLONE_REMOTE", "").strip() or DEFAULT_RCLONE_REMOTE


def _rclone_config_path(info: dict[str, str] | None, remote: str | None = None) -> str | None:
    """Return the WSL/POSIX path to an rclone.conf containing an authorized `[remote]` token, or None."""

    if not info:
        return None
    name = remote or _rclone_remote()
    explicit = os.environ.get("WIKI_COLAB_RCLONE_CONF", "").strip()
    if info["mode"] == "wsl":
        probe = (
            "import pathlib\n"
            f"cfg = pathlib.Path({explicit!r}) if {bool(explicit)!r} else (pathlib.Path.home() / '.config/rclone/rclone.conf')\n"
            "txt = cfg.read_text(encoding='utf-8', errors='replace') if cfg.is_file() else ''\n"
            f"if {f'[{name}]'!r} in txt and 'token' in txt: print(cfg)\n"
        )
        try:
            done = subprocess.run(
                [info["wsl"], "-d", info["distro"], "--", "python3", "-"],
                input=probe, capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=15, env=_subprocess_env(info),
            )
        except (OSError, subprocess.SubprocessError):
            return None
        return done.stdout.strip() if done.returncode == 0 and done.stdout.strip() else None
    cfg = Path(explicit) if explicit else (Path.home() / ".config" / "rclone" / "rclone.conf")
    try:
        text = cfg.read_text(encoding="utf-8", errors="replace") if cfg.is_file() else ""
    except OSError:
        return None
    return str(cfg) if f"[{name}]" in text and "token" in text else None


def _drive_already_mounted(info: dict[str, str], session: str, drive_mount: str) -> bool:
    target = f"{drive_mount.rstrip('/')}/MyDrive"
    probe = (f"import os\nt, m = {target!r}, {drive_mount.rstrip('/')!r}\n"
             "if not (os.path.isdir(t) and (os.path.ismount(t) or os.path.ismount(m))):\n"
             "    raise RuntimeError('not mounted')\n")
    try:
        return _exec_code(info, session, probe, timeout=30, exec_timeout=20).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _resolve_fallbacks(gpu_upper: str, fallback_gpus: tuple[str, ...] | None) -> tuple[str, ...]:
    if fallback_gpus is not None:
        return fallback_gpus
    if env_val := os.environ.get("WIKI_COLAB_FALLBACK_GPUS"):
        return tuple(g.strip().upper() for g in env_val.split(",") if g.strip())
    return DEFAULT_FALLBACK_GPUS.get(gpu_upper, ())


def _allocate_session(
    info: dict[str, str],
    gpu_upper: str,
    high_mem: bool,
    *,
    session_name: str | None = None,
    fallback_gpus: tuple[str, ...] = (),
    deadline_s: float = ALLOC_DEADLINE_S,
) -> tuple[str, str]:
    """Allocate a fresh Colab session within `deadline_s` across the GPU fallback chain with 503 backoff retries."""

    started = time.monotonic()
    last_error = ""
    candidates = [gpu_upper, *(g.strip().upper() for g in fallback_gpus if g.strip() and g.strip().upper() != gpu_upper)]
    round_num = 0
    backoff_s = ALLOC_ROUND_BACKOFF_S
    while True:
        round_num += 1
        any_retryable = False
        for candidate in candidates:
            remaining = deadline_s - (time.monotonic() - started)
            if remaining < 5.0:
                break
            gpu_label = candidate or "CPU"
            session = session_name or f"wiki-{uuid.uuid4().hex[:10]}"
            new_args = ["--logtostderr", "new", "-s", session]
            if candidate:
                new_args += ["--gpu", candidate]
            if high_mem and (not candidate or candidate in HIGH_MEM_GPUS):
                new_args.append("--high-mem")
            try:
                created = _run_cli(
                    info,
                    new_args,
                    timeout=min(ALLOC_ATTEMPT_TIMEOUT_S, remaining),
                    env_overrides={"COLAB_CLI_ASSIGN_RETRIES": "0"},
                )
                combined = (created.stdout or "") + "\n" + (created.stderr or "")
                if created.returncode == 0:
                    return session, gpu_label
                _stop_session(info, session)
                if _needs_auth(combined):
                    raise RuntimeError(AUTH_HINT.format(distro=info["distro"] or DEFAULT_DISTRO, colab_bin=info["colab_bin"]))
                diagnosis = _diagnose_allocation_error(combined, gpu_label)
                detail = _summary_lines(combined)
                elapsed = time.monotonic() - started
                last_error = f"{diagnosis} (라운드 {round_num}, {elapsed:.1f}s 경과)\n{detail}".strip()
                if not _RETRYABLE_ALLOC.search(combined):
                    if re.search(r"rejected accelerator|ineligible", combined, re.I) and candidate != candidates[-1]:
                        continue
                    raise RuntimeError(f"colab new 실패: {last_error}")
                any_retryable = True
                print(f"[colab-runner] {gpu_label} 할당 503/지연 (라운드 {round_num}, {elapsed:.0f}s/{deadline_s:.0f}s) — 다음 후보 시도", flush=True)
            except subprocess.TimeoutExpired as exc:
                _stop_session(info, session)
                captured = (exc.output or "") if isinstance(exc.output, str) else ""
                if isinstance(exc.stderr, str):
                    captured += "\n" + exc.stderr
                elapsed = time.monotonic() - started
                diagnosis = _diagnose_allocation_error(captured, gpu_label, timed_out=True)
                detail = _summary_lines(captured)
                last_error = f"{diagnosis} (라운드 {round_num}, {elapsed:.1f}s 경과)\n{detail}".strip()
                any_retryable = True
                print(f"[colab-runner] {gpu_label} 할당 시간 초과 (라운드 {round_num}, {elapsed:.0f}s/{deadline_s:.0f}s) — 다음 후보 시도", flush=True)
            if time.monotonic() - started + ALLOC_STEP_DELAY_S >= deadline_s:
                break
            time.sleep(ALLOC_STEP_DELAY_S)
        remaining = deadline_s - (time.monotonic() - started)
        if not any_retryable or remaining <= backoff_s + 10.0:
            break
        print(f"[colab-runner] Colab 외부 GPU 용량 503 대기 중 ({time.monotonic() - started:.0f}s/{deadline_s:.0f}s) — {backoff_s:.0f}초 후 재시도", flush=True)
        time.sleep(backoff_s)
        backoff_s = min(backoff_s * 2, ALLOC_MAX_BACKOFF_S)
    fallback = f"Colab {gpu_upper or 'CPU'} 세션 할당이 {deadline_s:.0f}초 내에 완료되지 않았습니다."
    raise RuntimeError(f"colab new 실패: {last_error or fallback}")


def _mount_drive_rclone(info: dict[str, str], session: str, drive_mount: str,
                        rclone_conf: str, remote: str | None = None) -> None:
    """Mount Google Drive headlessly inside the Colab VM using the persistent 1-time rclone OAuth token."""

    name = remote or _rclone_remote()
    target = f"{drive_mount.rstrip('/')}/MyDrive"
    uploaded = _run_cli(info, ["upload", "-s", session, rclone_conf, REMOTE_RCLONE_CONF], timeout=60)
    if uploaded.returncode:
        raise RuntimeError(f"rclone 설정 업로드 실패: {_summary_lines((uploaded.stderr or '') + (uploaded.stdout or ''))}")
    mount_script = f"""import os, shutil, subprocess, tempfile, time, zipfile
target, conf, remote, log_file = {target!r}, {REMOTE_RCLONE_CONF!r}, {name!r}, "/tmp/.wiki_rclone.log"
os.chmod(conf, 0o600)
os.makedirs(target, exist_ok=True)
if os.path.ismount(target):
    print(f"[colab-runner] Google Drive(rclone) 이미 마운트됨: {{target}}", flush=True)
else:
    rclone_bin = shutil.which("rclone") or ("/usr/local/bin/rclone" if os.path.isfile("/usr/local/bin/rclone") else "")
    if not rclone_bin:
        print("[colab-runner] Colab VM에 rclone 설치 중...", flush=True)
        with tempfile.TemporaryDirectory() as tmp:
            zpath = os.path.join(tmp, "rclone.zip")
            subprocess.run(["curl", "-fsSL", "https://downloads.rclone.org/rclone-current-linux-amd64.zip", "-o", zpath], check=True)
            with zipfile.ZipFile(zpath) as zf:
                member = next(m for m in zf.namelist() if m.endswith("/rclone"))
                with zf.open(member) as src, open("/usr/local/bin/rclone", "wb") as dst:
                    shutil.copyfileobj(src, dst)
            os.chmod("/usr/local/bin/rclone", 0o755)
        rclone_bin = "/usr/local/bin/rclone"
    if not shutil.which("fusermount3") and os.path.exists("/usr/bin/fusermount"):
        os.symlink("/usr/bin/fusermount", "/usr/local/bin/fusermount3")
    proc = subprocess.Popen([rclone_bin, "mount", f"{{remote}}:", target, "--config", conf,
        "--vfs-cache-mode", "full", "--vfs-cache-max-size", "120G", "--vfs-write-back", "2s",
        "--vfs-read-chunk-size", "128M", "--vfs-read-chunk-size-limit", "1G", "--buffer-size", "64M",
        "--drive-chunk-size", "128M", "--transfers", "8",
        "--rc", "--rc-addr", "127.0.0.1:5572", "--rc-no-auth", "--log-file", log_file],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    mounted = False
    for _ in range(90):
        if proc.poll() is not None:
            tail = open(log_file, encoding="utf-8", errors="replace").read()[-1000:] if os.path.isfile(log_file) else ""
            raise RuntimeError(f"rclone mount 실패(rc={{proc.returncode}}): {{tail}}")
        if os.path.ismount(target):
            try:
                os.listdir(target)
                mounted = True
                break
            except OSError:
                pass
        time.sleep(0.5)
    if not mounted:
        tail = open(log_file, encoding="utf-8", errors="replace").read()[-1000:] if os.path.isfile(log_file) else ""
        raise RuntimeError(f"rclone Google Drive 마운트 대기 초과: {{tail}}")
    print(f"[colab-runner] Google Drive(rclone) 자동 마운트 완료: {{target}}", flush=True)
"""
    done = _exec_code(info, session, mount_script, timeout=180, exec_timeout=180, stream=True)
    if done.returncode:
        raise RuntimeError(f"rclone Google Drive 마운트 실패: {_summary_lines((done.stdout or '') + (done.stderr or ''))}")


def _flush_rclone_drive(info: dict[str, str], session: str, drive_mount: str, *, unmount: bool = False) -> None:
    """Wait until all rclone VFS write-back uploads reach Google Drive, optionally unmounting and wiping temp conf."""

    target = f"{drive_mount.rstrip('/')}/MyDrive"
    flush_script = f"""import json, os, subprocess, time, urllib.request
rc_url, target, conf, unmount = {REMOTE_RCLONE_RC + '/vfs/stats'!r}, {target!r}, {REMOTE_RCLONE_CONF!r}, {unmount!r}
quiet, last_log = 0, 0.0
while True:
    try:
        req = urllib.request.Request(rc_url, data=b"{{}}", headers={{"Content-Type": "application/json"}}, method="POST")
        with urllib.request.urlopen(req, timeout=5) as resp:
            cache = (json.loads(resp.read().decode("utf-8")).get("diskCache") or {{}})
    except Exception:
        break
    in_prog, queued = int(cache.get("uploadsInProgress") or 0), int(cache.get("uploadsQueued") or 0)
    if in_prog == 0 and queued == 0:
        quiet += 1
        if quiet >= 2:
            break
    else:
        quiet = 0
        if time.monotonic() - last_log >= 5.0:
            print(f"[colab-runner] Google Drive 모델 캐시 업로드 동기화 중... (진행: {{in_prog}}, 대기: {{queued}})", flush=True)
            last_log = time.monotonic()
    time.sleep(1.0)
if unmount:
    if os.path.ismount(target):
        subprocess.run(["fusermount3" if os.path.exists("/usr/bin/fusermount3") else "fusermount", "-u", target], check=False)
    if os.path.exists(conf):
        os.remove(conf)
"""
    try:
        _exec_code(info, session, flush_script, timeout=1800 if not unmount else 120, exec_timeout=0, stream=not unmount)
    except (OSError, subprocess.SubprocessError):
        pass


def _mount_drive(info: dict[str, str], session: str, drive_mount: str) -> str:
    rclone_conf = _rclone_config_path(info)
    if rclone_conf:
        _mount_drive_rclone(info, session, drive_mount, rclone_conf)
        return "rclone"
    runner_path = str(Path(__file__).resolve()).replace("\\", "/")
    try:
        mounted = _run_cli(
            info,
            ["--logtostderr", "drivemount", "-s", session, drive_mount],
            timeout=120,
            abort_pattern=_DRIVE_ABORT,
        )
    except subprocess.TimeoutExpired as exc:
        captured = (exc.output or "") if isinstance(exc.output, str) else ""
        if _DRIVE_AUTH_PROMPT.search(captured):
            raise RuntimeError(DRIVE_AUTH_HINT.format(runner_path=runner_path)) from None
        raise RuntimeError(f"colab drivemount 시간 초과: {_summary_lines(captured)}") from None
    combined = (mounted.stdout or "") + "\n" + (mounted.stderr or "")
    if mounted.returncode == -99 or _DRIVE_AUTH_PROMPT.search(combined):
        raise RuntimeError(DRIVE_AUTH_HINT.format(runner_path=runner_path))
    if mounted.returncode:
        raise RuntimeError(f"colab drivemount 실패: {_summary_lines(combined)}")
    return "drivemount"


def _upload_one(info: dict[str, str], session: str, local_path: str, remote_path: str) -> None:
    src = Path(local_path)
    if not src.exists():
        raise FileNotFoundError(f"업로드할 로컬 파일이 없습니다: {src}")
    wsl_src = to_wsl_path(src.resolve()) if info["mode"] == "wsl" else str(src.resolve())
    done = _run_cli(info, ["upload", "-s", session, wsl_src, remote_path], timeout=600)
    if done.returncode:
        raise RuntimeError(f"colab upload 실패 ({src} -> {remote_path}): {(done.stderr or done.stdout).strip()[-500:]}")


def _download_one(info: dict[str, str], session: str, remote_path: str, local_path: str) -> None:
    dst = Path(local_path).resolve()
    dst.parent.mkdir(parents=True, exist_ok=True)
    wsl_dst = to_wsl_path(dst) if info["mode"] == "wsl" else str(dst)
    done = _run_cli(info, ["download", "-s", session, remote_path, wsl_dst], timeout=600)
    if done.returncode:
        raise RuntimeError(f"colab download 실패 ({remote_path} -> {dst}): {(done.stderr or done.stdout).strip()[-500:]}")


def run_job(
    script: str | Path,
    *,
    gpu: str = DEFAULT_GPU,
    high_mem: bool = True,
    fallback_gpus: tuple[str, ...] | None = None,
    session: str | None = None,
    keep: bool = False,
    wait_capacity: float | None = None,
    drive_mount: str | None = DEFAULT_DRIVE_MOUNT,
    model_cache: str | None = DEFAULT_DRIVE_CACHE,
    install: list[str] | None = None,
    uploads: list[tuple[str, str]] | None = None,
    downloads: list[tuple[str, str]] | None = None,
    env: dict[str, str] | None = None,
    timeout: float | None = None,
    info: dict[str, str] | None = None,
) -> dict:
    """Provision or reuse a Colab session, mount Google Drive cache, run `script` with live streaming, download outputs, and stop unless `keep=True`."""

    info = info or detect()
    if not info:
        raise RuntimeError("WSL 또는 google-colab-cli가 설치돼 있지 않습니다.")
    ok, detail = check_auth(info)
    if not ok:
        raise RuntimeError(detail)
    script_path = Path(script).resolve()
    if not script_path.is_file():
        raise FileNotFoundError(f"실행할 스크립트가 없습니다: {script_path}")

    gpu_upper = gpu.strip().upper() if gpu else ""
    fallbacks = _resolve_fallbacks(gpu_upper, fallback_gpus)
    if wait_capacity is None:
        raw_wait = os.environ.get("WIKI_COLAB_WAIT_SECONDS", "").strip()
        wait_capacity = float(raw_wait) if raw_wait else 0.0
    deadline_s = max(ALLOC_DEADLINE_S, float(wait_capacity))

    reused = False
    if session:
        active, actual_gpu = _session_active(info, session)
        if active:
            reused = True
    if not reused:
        session, actual_gpu = _allocate_session(
            info, gpu_upper, high_mem, session_name=session, fallback_gpus=fallbacks, deadline_s=deadline_s,
        )

    keep_alive = False
    drive_backend = ""
    try:
        effective_env = dict(env or {})
        cache_dir = ""
        if drive_mount:
            if reused and _drive_already_mounted(info, session, drive_mount):
                drive_backend = "rclone" if _rclone_config_path(info) else "drivemount"
            else:
                drive_backend = _mount_drive(info, session, drive_mount)
            cache_dir = (model_cache or DEFAULT_DRIVE_CACHE).rstrip("/")
            effective_env.setdefault("WIKI_COLAB_MODEL_CACHE", cache_dir)
            effective_env.setdefault("HF_HOME", cache_dir)
            effective_env.setdefault("HF_HUB_CACHE", f"{cache_dir}/hub")
            effective_env.setdefault("HF_XET_CACHE", f"{cache_dir}/xet")
            effective_env.setdefault("HF_MODULES_CACHE", f"{cache_dir}/modules")
        for local_src, remote_dst in uploads or ():
            _upload_one(info, session, local_src, remote_dst)
        if install:
            inst = _run_cli(info, ["install", "-s", session, *install], timeout=900, stream=True)
            if inst.returncode:
                raise RuntimeError(f"colab install 실패 (exit {inst.returncode})")
        if effective_env or cache_dir:
            prelude_lines = ["import os"]
            if cache_dir:
                prelude_lines.append(f"os.makedirs({cache_dir!r}, exist_ok=True)")
            prelude_lines += [f"os.environ[{k!r}] = {v!r}" for k, v in effective_env.items()]
            set_env = _exec_code(info, session, "\n".join(prelude_lines) + "\n", timeout=60, exec_timeout=30)
            if set_env.returncode:
                raise RuntimeError(f"colab env 설정 실패: {(set_env.stderr or set_env.stdout).strip()[-300:]}")
        wsl_script = to_wsl_path(script_path) if info["mode"] == "wsl" else str(script_path)
        ran = _run_cli(info, ["exec", "-s", session, "-f", wsl_script, "--timeout", "0"], timeout=timeout, stream=True)
        if ran.returncode:
            raise RuntimeError(f"colab exec 실패 (exit {ran.returncode})")
        if drive_mount and drive_backend == "rclone":
            _flush_rclone_drive(info, session, drive_mount, unmount=False)
        for remote_src, local_dst in downloads or ():
            _download_one(info, session, remote_src, local_dst)
        keep_alive = keep
        return {"session": session, "gpu": actual_gpu, "reused": reused, "kept": keep_alive,
                "drive_backend": drive_backend, "model_cache": cache_dir, "returncode": 0}
    finally:
        if not keep_alive:
            if drive_mount and drive_backend == "rclone":
                _flush_rclone_drive(info, session, drive_mount, unmount=True)
            _stop_session(info, session)


def auth_drive(info: dict[str, str] | None = None, remote: str | None = None) -> int:
    """Run one-time interactive rclone Google Drive OAuth so all future Colab VMs mount Drive headlessly."""

    info = info or detect()
    if not info:
        raise RuntimeError("WSL 또는 google-colab-cli가 설치돼 있지 않습니다.")
    name = remote or _rclone_remote()
    if info["mode"] == "wsl":
        find_py = (
            "import os, pathlib, shutil\n"
            "p = pathlib.Path.home() / '.local/bin/rclone'\n"
            "print(p if p.is_file() and os.access(p, os.X_OK) else (shutil.which('rclone') or ''))\n"
        )
        probe = subprocess.run(
            [info["wsl"], "-d", info["distro"], "--", "python3", "-"],
            input=find_py, capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        rclone_bin = probe.stdout.strip()
        if not rclone_bin:
            bootstrap = (
                "import os, pathlib, shutil, tempfile, urllib.request, zipfile\n"
                "dst = pathlib.Path.home() / '.local/bin/rclone'\n"
                "dst.parent.mkdir(parents=True, exist_ok=True)\n"
                "with tempfile.TemporaryDirectory() as tmp:\n"
                "    zp = os.path.join(tmp, 'rclone.zip')\n"
                "    urllib.request.urlretrieve('https://downloads.rclone.org/rclone-current-linux-amd64.zip', zp)\n"
                "    with zipfile.ZipFile(zp) as zf:\n"
                "        m = next(x for x in zf.namelist() if x.endswith('/rclone'))\n"
                "        with zf.open(m) as src, open(dst, 'wb') as out: shutil.copyfileobj(src, out)\n"
                "dst.chmod(0o755)\n"
                "print(dst)\n"
            )
            inst = subprocess.run([info["wsl"], "-d", info["distro"], "--", "python3", "-"],
                                  input=bootstrap, capture_output=True, text=True, encoding="utf-8", errors="replace",
                                  check=True)
            rclone_bin = inst.stdout.strip().splitlines()[-1]
        done = subprocess.run([info["wsl"], "-d", info["distro"], "--", rclone_bin,
                               "config", "create", name, "drive", "scope", "drive"])
        if done.returncode == 0:
            subprocess.run([info["wsl"], "-d", info["distro"], "--", "python3", "-"],
                           input="import pathlib\np = pathlib.Path.home() / '.config/rclone/rclone.conf'\nif p.is_file(): p.chmod(0o600)\n",
                           text=True, encoding="utf-8", errors="replace")
            subprocess.run([info["wsl"], "-d", info["distro"], "--", rclone_bin, "about", f"{name}:"])
        return done.returncode
    rclone_bin = shutil.which("rclone")
    if not rclone_bin:
        raise RuntimeError("rclone이 설치돼 있지 않습니다.")
    done = subprocess.run([rclone_bin, "config", "create", name, "drive", "scope", "drive"])
    if done.returncode == 0:
        subprocess.run([rclone_bin, "about", f"{name}:"])
    return done.returncode


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="Run remote GPU/high-RAM scripts via official google-colab-cli.")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status", help="Check WSL + google-colab-cli availability and authentication.")
    sub.add_parser("auth-drive", help="Run one-time Google Drive OAuth via rclone for automatic headless mounting.")
    stop_p = sub.add_parser("stop", help="Stop a kept Colab session or all active sessions.")
    stop_p.add_argument("--session", "-s", default="", help="Session name to stop.")
    stop_p.add_argument("--all", action="store_true", help="Stop all active Colab sessions.")
    run_p = sub.add_parser("run", help="Run a script on an ephemeral or reusable Colab runtime.")
    run_p.add_argument("--script", required=True, help="Local Python script to run remotely.")
    run_p.add_argument("--gpu", default=DEFAULT_GPU, help="GPU variant (L4, A100, T4, H100, G4, or empty for CPU).")
    run_p.add_argument("--fallback-gpu", default="", help="Comma-separated fallback GPUs on HTTP 503 (default: L4->A100,T4).")
    run_p.add_argument("--no-fallback-gpu", action="store_true", help="Disable automatic GPU fallback on HTTP 503.")
    run_p.add_argument("--no-high-mem", action="store_true", help="Do not pass --high-mem.")
    run_p.add_argument("--session", "-s", default="", help="Named session to reuse if active or create otherwise.")
    run_p.add_argument("--keep", action="store_true", help="Keep the session alive on success for subsequent runs.")
    run_p.add_argument("--wait-capacity", type=float, default=None, help="Total seconds to wait/retry on external 503 capacity limits (min 180).")
    run_p.add_argument("--drive-mount", default=DEFAULT_DRIVE_MOUNT, help="Google Drive mount path (default: /content/drive).")
    run_p.add_argument("--no-drive-mount", action="store_true", help="Skip mounting Google Drive.")
    run_p.add_argument("--model-cache", default=DEFAULT_DRIVE_CACHE, help="Persistent model cache directory on Google Drive.")
    run_p.add_argument("--install", action="append", default=[], help="Package to install on the VM (repeatable).")
    run_p.add_argument("--upload", action="append", default=[], help="LOCAL=REMOTE file upload (repeatable).")
    run_p.add_argument("--download", action="append", default=[], help="REMOTE=LOCAL file download (repeatable).")
    run_p.add_argument("--env", action="append", default=[], help="KEY=VALUE remote kernel env var (repeatable).")
    run_p.add_argument("--timeout", type=float, default=0.0, help="Seconds for remote exec (0 = no timeout).")
    args = parser.parse_args(argv)

    if args.command == "status":
        info = detect()
        ok, detail = check_auth(info)
        print(json.dumps({"available": bool(info), "authenticated": ok,
                          "drive_persistent_auth": bool(_rclone_config_path(info)),
                          "distro": (info or {}).get("distro", ""), "colab_bin": (info or {}).get("colab_bin", ""),
                          "drive_cache": DEFAULT_DRIVE_CACHE,
                          "default_fallbacks": {k: list(v) for k, v in DEFAULT_FALLBACK_GPUS.items()},
                          "detail": detail}, ensure_ascii=False))
        return 0 if ok else 2

    if args.command == "auth-drive":
        return auth_drive()

    if args.command == "stop":
        info = detect()
        if not info:
            raise RuntimeError("WSL 또는 google-colab-cli가 설치돼 있지 않습니다.")
        if args.session and _rclone_config_path(info):
            _flush_rclone_drive(info, args.session, DEFAULT_DRIVE_MOUNT, unmount=True)
        stop_args = ["stop", "--all"] if args.all else (["stop", "-s", args.session] if args.session else ["stop"])
        done = _run_cli(info, stop_args, timeout=60)
        if done.stdout:
            print(done.stdout.strip())
        if done.returncode:
            raise RuntimeError(f"colab stop 실패: {(done.stderr or done.stdout).strip()[-300:]}")
        return 0

    fallbacks: tuple[str, ...] | None = None
    if args.no_fallback_gpu:
        fallbacks = ()
    elif args.fallback_gpu.strip():
        fallbacks = tuple(g.strip().upper() for g in args.fallback_gpu.split(",") if g.strip())

    env = dict(_parse_mapping(args.env))
    result = run_job(
        args.script,
        gpu=args.gpu,
        high_mem=not args.no_high_mem,
        fallback_gpus=fallbacks,
        session=args.session.strip() or None,
        keep=args.keep,
        wait_capacity=args.wait_capacity,
        drive_mount=None if args.no_drive_mount else (args.drive_mount or None),
        model_cache=args.model_cache,
        install=args.install,
        uploads=_parse_mapping(args.upload),
        downloads=_parse_mapping(args.download),
        env=env,
        timeout=args.timeout if args.timeout > 0 else None,
    )
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
