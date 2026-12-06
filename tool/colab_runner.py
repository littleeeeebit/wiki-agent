"""Official Google Colab CLI runner over WSL for remote GPU/high-RAM oneshot measurements.

Runs ephemeral Colab sessions (`new -> upload -> install -> exec -> download -> stop`) via
`wsl.exe -d <distro> -- <colab_bin> ...` without shell-quoting hazards or stdin hangs, and
always tears down the session in `finally` so Colab compute units are never leaked.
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
import uuid
from pathlib import Path

DEFAULT_DISTRO = "Ubuntu-24.04"
DEFAULT_GPU = "L4"
DEFAULT_DRIVE_MOUNT = "/content/drive"
DEFAULT_DRIVE_CACHE = "/content/drive/MyDrive/wiki-agent-models"
HIGH_MEM_GPUS = frozenset({"T4", "A100", "H100", "G4"})   # L4 and TPUs have a single shape (`colab new --help`)
AUTH_HINT = (
    "Colab CLI 인증이 필요합니다. 터미널에서 아래 명령을 한 번 실행해 Google 계정 로그인을 완료하세요:\n"
    "  wsl -d {distro} -- {colab_bin} usage"
)
_OAUTH_PROMPT = re.compile(r"To authorize colab-cli|Enter the authorization code|accounts\.google\.com/o/oauth2", re.I)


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


def _base_cmd(info: dict[str, str]) -> list[str]:
    if info["mode"] == "wsl":
        return [info["wsl"], "-d", info["distro"], "--", info["colab_bin"]]
    return [info["colab_bin"]]


def _run_cli(info: dict[str, str], args: list[str], *, timeout: float | None = 120,
             stream: bool = False) -> subprocess.CompletedProcess:
    cmd = [*_base_cmd(info), *args]
    if not stream:
        return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              stdin=subprocess.DEVNULL, timeout=timeout)
    lines: list[str] = []
    with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                          encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL) as proc:
        assert proc.stdout is not None
        for line in proc.stdout:
            lines.append(line)
            sys.stdout.write(line)
            sys.stdout.flush()
        code = proc.wait(timeout=timeout)
    return subprocess.CompletedProcess(cmd, code, "".join(lines), "")


def _needs_auth(text: str) -> bool:
    return bool(_OAUTH_PROMPT.search(text or ""))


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
    drive_mount: str | None = DEFAULT_DRIVE_MOUNT,
    model_cache: str | None = DEFAULT_DRIVE_CACHE,
    install: list[str] | None = None,
    uploads: list[tuple[str, str]] | None = None,
    downloads: list[tuple[str, str]] | None = None,
    env: dict[str, str] | None = None,
    timeout: float | None = None,
    info: dict[str, str] | None = None,
) -> dict:
    """Provision an ephemeral Colab session, mount Google Drive cache, run `script` with live streaming, download outputs, and stop."""

    info = info or detect()
    if not info:
        raise RuntimeError("WSL 또는 google-colab-cli가 설치돼 있지 않습니다.")
    ok, detail = check_auth(info)
    if not ok:
        raise RuntimeError(detail)
    script_path = Path(script).resolve()
    if not script_path.is_file():
        raise FileNotFoundError(f"실행할 스크립트가 없습니다: {script_path}")

    session = f"wiki-{uuid.uuid4().hex[:10]}"
    gpu_upper = gpu.strip().upper() if gpu else ""
    new_args = ["new", "-s", session]
    if gpu_upper:
        new_args += ["--gpu", gpu_upper]
    if high_mem and (not gpu_upper or gpu_upper in HIGH_MEM_GPUS):
        new_args.append("--high-mem")

    created = _run_cli(info, new_args, timeout=180)
    if created.returncode:
        combined = (created.stderr or "") + "\n" + (created.stdout or "")
        if _needs_auth(combined):
            raise RuntimeError(AUTH_HINT.format(distro=info["distro"] or DEFAULT_DISTRO, colab_bin=info["colab_bin"]))
        raise RuntimeError(f"colab new 실패: {combined.strip()[-500:]}")

    try:
        effective_env = dict(env or {})
        cache_dir = ""
        if drive_mount:
            mounted = _run_cli(info, ["drivemount", "-s", session, drive_mount], timeout=180)
            if mounted.returncode:
                raise RuntimeError(f"colab drivemount 실패: {(mounted.stderr or mounted.stdout).strip()[-500:]}")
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
            set_env = _run_cli(info, ["exec", "-s", session, "\n".join(prelude_lines) + "\n"], timeout=60)
            if set_env.returncode:
                raise RuntimeError(f"colab env 설정 실패: {(set_env.stderr or set_env.stdout).strip()[-300:]}")
        wsl_script = to_wsl_path(script_path) if info["mode"] == "wsl" else str(script_path)
        ran = _run_cli(info, ["exec", "-s", session, "-f", wsl_script], timeout=timeout, stream=True)
        if ran.returncode:
            raise RuntimeError(f"colab exec 실패 (exit {ran.returncode})")
        for remote_src, local_dst in downloads or ():
            _download_one(info, session, remote_src, local_dst)
        return {"session": session, "gpu": gpu_upper or "CPU", "model_cache": cache_dir, "returncode": 0}
    finally:
        try:
            _run_cli(info, ["stop", "-s", session], timeout=60)
        except (OSError, subprocess.SubprocessError):
            pass


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="Run remote GPU/high-RAM scripts via official google-colab-cli.")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status", help="Check WSL + google-colab-cli availability and authentication.")
    run_p = sub.add_parser("run", help="Run a script on an ephemeral Colab runtime and tear it down.")
    run_p.add_argument("--script", required=True, help="Local Python script to run remotely.")
    run_p.add_argument("--gpu", default=DEFAULT_GPU, help="GPU variant (L4, A100, T4, H100, G4, or empty for CPU).")
    run_p.add_argument("--no-high-mem", action="store_true", help="Do not pass --high-mem.")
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
                          "distro": (info or {}).get("distro", ""), "colab_bin": (info or {}).get("colab_bin", ""),
                          "drive_cache": DEFAULT_DRIVE_CACHE, "detail": detail}, ensure_ascii=False))
        return 0 if ok else 2

    env = dict(_parse_mapping(args.env))
    result = run_job(
        args.script,
        gpu=args.gpu,
        high_mem=not args.no_high_mem,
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
