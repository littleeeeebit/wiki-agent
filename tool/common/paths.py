"""Installed code is immutable; records belong to the current Windows user."""

import json
import os
import stat
from pathlib import Path

RESOURCES = Path(__file__).resolve().parents[2]
PACKAGED = (RESOURCES / "release.json").is_file()
DATA = Path(os.environ.get("WIKI_DATA_HOME") or (
    Path(os.environ["LOCALAPPDATA"]) / "wiki-agent-data" if PACKAGED else RESOURCES
)).expanduser().resolve()
RAW = DATA / "raw"
try:
    ONESHOT_WORK = (Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local/share") / "wiki-agent-data/oneshot"
                    if DATA == RESOURCES else None)
except RuntimeError:  # A minimal hook environment may have no home directory.
    ONESHOT_WORK = None


def _is_junction(path: Path) -> bool:
    # The installer also runs this file alone under python -I, without the common package.
    mount = getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", None)
    try:
        return mount is not None and getattr(os.lstat(path), "st_reparse_tag", 0) == mount
    except (OSError, ValueError):
        return False


def uv_cache():
    default = Path(os.environ["LOCALAPPDATA"]) / "uv/cache" if os.name == "nt" and os.getenv("LOCALAPPDATA") \
        else Path.home() / ".cache/uv"
    return Path(os.environ.get("UV_CACHE_DIR") or default).expanduser()


def shared_runtime_dir(repo: str) -> Path:
    """One repo-scoped slot shared by the server and the standalone build guard."""
    if not isinstance(repo, str) or not repo or repo in (".", "..") or Path(repo).name != repo:
        raise ValueError("Invalid shared runtime repository")
    root = Path(os.environ.get("ONESHOT_RUNTIME_ROOT") or (ONESHOT_WORK or RAW / "oneshot") / "runtime")
    slot = root.expanduser().resolve() / repo
    if slot.resolve() != slot or slot.is_symlink() or _is_junction(slot):
        raise ValueError(f"Invalid shared runtime path: {slot}")
    return slot


def release() -> dict:
    return json.loads((RESOURCES / "release.json").read_text(encoding="utf-8")) if PACKAGED else {}


def main_of(clone: Path) -> Path | None:
    try:
        info = json.loads((clone / "maintenance.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    main = info.get("main") if isinstance(info, dict) else None
    return clone / main if isinstance(main, str) and main.strip() else None


def onboarding_file(data: Path = DATA, *, packaged: bool | None = None) -> Path:
    is_packaged = PACKAGED if packaged is None else packaged
    marker = data / "maintenance.json"
    if not is_packaged and not os.environ.get("WIKI_DATA_HOME") and marker.is_file():
        target = main_of(data)
        if target and target.is_dir():
            return target / "onboarding.json"
    return data / "onboarding.json"
