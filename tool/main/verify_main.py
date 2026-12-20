"""Read the main checkout for maintenance updates and recover old detached trials."""

from __future__ import annotations

import json
import re
import subprocess
import threading
import time
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request

from agent import cli_command
from common import layout
from common.paths import main_of as main_of

from . import channels, mobile, update
from .channels import WIKI

router = APIRouter()

VERIFYING = "verifying.json"
RAN = "main-ran.json"   # the `main` commit the main app last started on: as far as the maintenance app follows


def git(root: Path, *args: str, timeout: float = 120) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=timeout)


def read(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    swap = path.with_suffix(".tmp")
    swap.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    swap.replace(path)


def record_ran() -> None:
    """The main app came up on `main` at the commit it loaded: the maintenance app may move to it.
    Not while a fix is tried, not on another branch, not in the maintenance app itself."""

    if channels.MAINTENANCE or update.PACKAGED or not update.STARTED or (WIKI / "raw" / VERIFYING).is_file():
        return
    if git(WIKI, "branch", "--show-current", timeout=10).stdout.strip() == "main":
        write(WIKI / "raw" / RAN, {"commit": update.STARTED, "at": time.time()})


def ran_on(main: Path) -> str:
    return (read(main / "raw" / RAN) or {}).get("commit") or ""


def restore(main: Path) -> dict:
    """Only an already detached trial from an older build may return to main."""
    raw = main / "raw"
    trying = read(raw / VERIFYING)
    if not trying or not trying.get("commit"):
        raise HTTPException(409, "복구할 이전 검증 기록이 없습니다")
    if (git(main, "branch", "--show-current").stdout.strip()
            or git(main, "rev-parse", "HEAD").stdout.strip() != trying["commit"]):
        raise HTTPException(409, "이전 검증 이후 체크아웃이 바뀌었습니다")
    back = git(main, "checkout", "--quiet", "main")
    if back.returncode:
        raise HTTPException(409, f"main 으로 돌아가지 못했습니다 — {back.stderr.strip()[-300:]}")
    (raw / VERIFYING).unlink()
    return {"maintenance": False, "failed": prepare(main, trying["commit"], "HEAD")}


def prepare(root: Path, before: str, after: str) -> str:
    """Restore dependencies and generated files from the original checkout."""

    for name, cwd, command in update.steps(git(root, "diff", "--name-only", before, after).stdout.splitlines()):
        if command[0] == "npm":
            command = [*cli_command("npm"), *command[1:]]
        try:
            done = subprocess.run(command, cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                                  errors="replace", timeout=900)
        except (OSError, subprocess.SubprocessError) as exc:
            return f"{name} 실패 — {exc}"
        if done.returncode:
            return f"{name} 실패 — {(done.stderr or done.stdout).strip()[-300:]}"
    return ""


def local(request: Request) -> None:
    if not mobile.local(request):
        raise HTTPException(403, "메인 복구는 PC에서만 할 수 있습니다")


_fallback = {}
_fallback_lock = threading.Lock()


def checkout_state(main: Path) -> tuple[str, str]:
    try:
        checkout = layout(main)
        if not checkout or checkout[0] != main:
            raise ValueError
        _, gitdir, common, _ = checkout
        oid = (gitdir / "HEAD").read_text(encoding="utf-8").strip()
        branch = ""
        if oid.startswith("ref: refs/heads/"):
            ref = oid[5:]
            branch = ref[11:]
            if ".." in branch or any(c in branch for c in "\\:"):
                raise ValueError
            try:
                oid = (common / ref).read_text(encoding="utf-8").strip()
            except FileNotFoundError:
                with (common / "packed-refs").open(encoding="utf-8") as packed:
                    for line in packed:
                        if line.startswith(("#", "^")):
                            continue
                        parts = line.split()
                        if len(parts) >= 2 and parts[1] == ref:
                            oid = parts[0]
                            break
        if re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", oid):
            return oid[:8], branch
    except (OSError, RuntimeError, ValueError):
        pass
    # Coalesce concurrent requests even when Git itself times out.
    with _fallback_lock:
        expires, result = _fallback.get(main, (0, ("", "")))
        if time.monotonic() >= expires:
            try:
                result = (git(main, "rev-parse", "--short=8", "HEAD", timeout=10).stdout.strip(),
                          git(main, "branch", "--show-current", timeout=10).stdout.strip())
            except (OSError, subprocess.SubprocessError):
                result = ("", "")
            _fallback[main] = time.monotonic() + 30, result
        return result


@router.get("/api/verify/main")
def main_state() -> dict:
    """Show the main checkout without starting or offering a trial."""

    if not channels.MAINTENANCE:
        return {"maintenance": False, "verifying": read(WIKI / "raw" / VERIFYING)}
    main = main_of(WIKI)
    if main is None:
        return {"maintenance": True, "main": None}
    head, branch = checkout_state(main)
    return {"maintenance": True, "main": {"head": head, "branch": branch}}


@router.post("/api/verify/main/restore")
def main_restore(request: Request) -> dict:
    local(request)
    if channels.MAINTENANCE:
        raise HTTPException(409, "메인 앱에서만 복구할 수 있습니다")
    return restore(WIKI)
