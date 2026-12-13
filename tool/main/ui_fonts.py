"""Serve only known font families from local font directories."""
import os
import re
import sys
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

MIME = {".woff2": "font/woff2", ".ttf": "font/ttf", ".otf": "font/otf"}
GROUPS = {
    "sans": (("IBM Plex Sans KR", "Pretendard", "Noto Sans KR", "UI Sans"),
             "PretendardVariable Pretendard IBMPlexSansKR NotoSansKR-VF NotoSansKR NotoSansCJKkr "
             "NotoSansCJK SUIT-Variable WantedSansVariable NanumSquareNeo NanumGothic AppleSDGothicNeo SegUIVar segoeui"),
    "mono": (("IBM Plex Mono", "JetBrains Mono", "UI Mono"),
             "IBMPlexMono JetBrainsMono CascadiaMono CascadiaCode consola"),
    "serif": (("Noto Serif KR",), "NotoSerifKR-VF NotoSerifKR"),
}


@dataclass(frozen=True)
class FontEntry:
    path: Path
    mime: str
    families: tuple[str, ...]
    weight: str


def roots():
    yield Path(__file__).with_name("fonts")
    if os.name == "nt":
        yield Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
        if local := os.getenv("LOCALAPPDATA"):
            yield Path(local) / "Microsoft/Windows/Fonts"
    elif sys.platform == "darwin":
        yield from (Path("/System/Library/Fonts"), Path("/Library/Fonts"), Path.home() / "Library/Fonts")
    else:
        yield from (Path("/usr/share/fonts"), Path.home() / ".local/share/fonts")


@lru_cache(maxsize=1)
def registry() -> dict[str, FontEntry]:
    entries = {}
    for root in roots():
        files = {}
        for path in sorted(root.rglob("*")):
            ext = path.suffix.lower()
            if ext in MIME and path.is_file() and path.resolve().is_relative_to(root.resolve()):
                stem = re.sub(r"[-_ ]", "", path.stem.lower())
                files.setdefault(stem, path)
        for slug, (families, choices) in GROUPS.items():
            if slug in entries:
                continue
            for choice in choices.split():
                stem = choice.lower().replace("-", "")
                for suffix, weight in (("", "400"), ("regular", "400"), ("medium", "500"),
                                       ("semibold", "600"), ("bold", "700")):
                    if path := files.get(stem + suffix):
                        if stem.endswith(("variable", "vf", "var")):
                            weight = "100 900"
                        key = slug if slug not in entries else f"{slug}-{weight}"
                        entries[key] = FontEntry(path.resolve(), MIME[path.suffix.lower()], families, weight)
                if slug in entries:
                    break
    return entries


def offline_css(base_url: str) -> str:
    return "\n".join(
        f"@font-face{{font-family:'{family}';src:url('{base_url.rstrip('/')}/{slug}');"
        f"font-weight:{entry.weight};font-display:swap}}"
        for slug, entry in registry().items() for family in entry.families)


def font_response(slug: str) -> tuple[bytes, str] | None:
    if entry := registry().get(slug):
        try:
            if entry.path.resolve() == entry.path:
                return entry.path.read_bytes(), entry.mime
        except OSError:
            pass
    return None
