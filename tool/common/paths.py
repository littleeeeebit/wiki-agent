"""Installed code is immutable; records belong to the current Windows user."""

import json
import os
from pathlib import Path

RESOURCES = Path(__file__).resolve().parents[2]
PACKAGED = (RESOURCES / "release.json").is_file()
DATA = Path(os.environ.get("WIKI_DATA_HOME") or (
    Path(os.environ["LOCALAPPDATA"]) / "wiki-agent-data" if PACKAGED else RESOURCES
)).expanduser().resolve()
RAW = DATA / "raw"


def release() -> dict:
    return json.loads((RESOURCES / "release.json").read_text(encoding="utf-8")) if PACKAGED else {}


def main_of(clone: Path) -> Path | None:
    try:
        info = json.loads((clone / "maintenance.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    main = info.get("main") if isinstance(info, dict) else None
    return Path(main) if isinstance(main, str) and main.strip() else None


def onboarding_file(data: Path = DATA, *, packaged: bool | None = None) -> Path:
    is_packaged = PACKAGED if packaged is None else packaged
    marker = data / "maintenance.json"
    if not is_packaged and not os.environ.get("WIKI_DATA_HOME") and marker.is_file():
        try:
            info = json.loads(marker.read_text(encoding="utf-8"))
            if isinstance(info, dict):
                main = info.get("main")
                if isinstance(main, str) and main.strip():
                    target = Path(main)
                    if not target.is_absolute():
                        target = data / target
                    if target.is_dir():
                        return target / "onboarding.json"
        except (OSError, ValueError, TypeError):
            pass
    return data / "onboarding.json"
