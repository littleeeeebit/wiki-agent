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
        if local := os.getenv("LOCALAPPDATA"):
            yield Path(local) / "Microsoft/Windows/Fonts"
        yield Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    elif sys.platform == "darwin":
        yield from (Path.home() / "Library/Fonts", Path("/System/Library/Fonts"), Path("/Library/Fonts"))
    else:
        yield from (Path.home() / ".local/share/fonts", Path("/usr/share/fonts"))


def _variable(path, stem):
    if stem.endswith(("variable", "vf", "var")) or stem in ("cascadiamono", "cascadiacode"):
        return True
    if path.suffix.lower() not in (".ttf", ".otf"):
        return False
    with path.open("rb") as font:
        header = font.read(12)
        count = int.from_bytes(header[4:6], "big")
        return any(font.read(16)[:4] == b"fvar" for _ in range(count))


@lru_cache(maxsize=1)
def registry() -> dict[str, FontEntry]:
    files = {}
    extensions = list(MIME)
    for root in roots():
        try:
            base = root.resolve()
            paths = [p for p in root.rglob("*") if p.suffix.lower() in MIME]
        except OSError:
            continue
        for path in sorted(paths, key=lambda p: (extensions.index(p.suffix.lower()), p)):
            try:
                if path.is_file() and path.resolve().is_relative_to(base):
                    stem = re.sub(r"[-_ ]", "", path.stem.lower())
                    files.setdefault(stem, path.resolve())
            except OSError:
                continue
    entries = {}
    for slug, (families, choices) in GROUPS.items():
        for choice in choices.split():
            stem = choice.lower().replace("-", "")
            aliases = ("UI Sans",) if stem in ("seguivar", "segoeui") else families
            for suffix, weight in (("", "400"), ("regular", "400"), ("medium", "500"),
                                   ("semibold", "600"), ("bold", "700")):
                path = files.get(stem + suffix)
                if not path:
                    continue
                try:
                    if _variable(path, stem):
                        weight = "100 900"
                except OSError:
                    continue
                key = slug if slug not in entries else f"{slug}-{weight}"
                entries[key] = FontEntry(path, MIME[path.suffix.lower()], aliases, weight)
                if weight == "100 900":
                    break
            if slug in entries:
                break
    return entries


def offline_css(base_url: str) -> str:
    rules = []
    for slug, entry in registry().items():
        # The sandbox has an opaque origin. Let the browser open the registered face locally first.
        stem = re.sub(r"[-_ ]VF$", "", entry.path.stem, flags=re.I)
        full = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", stem.replace("-", " ").replace("_", " "))
        sources = [f"local('{name}')" for name in dict.fromkeys((full, stem))]
        sources.append(f"url('{base_url.rstrip('/')}/{slug}')")
        for family in entry.families:
            rules.append(f"@font-face{{font-family:'{family}';src:{','.join(sources)};"
                         f"font-weight:{entry.weight};font-display:swap}}")
    return "\n".join(rules)


def font_response(slug: str) -> tuple[bytes, str] | None:
    if entry := registry().get(slug):
        try:
            if entry.path.resolve() == entry.path:
                return entry.path.read_bytes(), entry.mime
        except OSError:
            pass
    return None
