"""Authority and implementation identity for preserving a completed reference rejection."""

import json
import re
from pathlib import Path

from . import oneshot_build, specs


def approved(o: dict, handoff: dict) -> bool:
    modules = (o.get("design") or {}).get("modules") or []
    return bool(handoff.get("terminal_closure_implementation") and any(
        "R112::terminal-rejection" in (text := json.dumps(module, ensure_ascii=False))
        and "ReferenceSelectionClosed" in text for module in modules))


def candidate(path: Path, current: str, producing: str, request: dict | None) -> str:
    """Resume consistently reports HEAD; a builder may identify its source-equivalent ancestor."""
    reported = current if request is None else request.get("candidate")
    if not isinstance(reported, str) or not re.fullmatch(r"[0-9a-f]{40}", reported):
        raise ValueError("종료 보고에 구현 후보 커밋이 필요합니다")
    if reported not in (current, producing):
        ignored = specs.sh(["git", "ls-files", "--others", "--ignored", "--exclude-standard", "--",
                            "crates/core/src", "worker/src"], path)
        extra = [name for name in ignored.stdout.splitlines() if "__pycache__" not in Path(name).parts and Path(name).suffix != ".pyc"]
        if (ignored.returncode or extra
                or specs.sh(["git", "merge-base", "--is-ancestor", reported, current], path).returncode
                or specs.sh(["git", "diff", "--quiet", reported, current, "--", "crates/core/src", "worker/src"], path).returncode):
            raise ValueError("종료 보고의 후보가 현재 구현과 다릅니다")
    return reported


def clean(path: Path, o: dict) -> None:
    if specs.dirty(path):
        raise ValueError("종료 보고 전에 변경을 커밋하세요")
    if why := oneshot_build.pinned(path, o):
        raise ValueError(why)
