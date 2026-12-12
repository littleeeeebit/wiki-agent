"""Mechanical checks for hub metadata, document links, `.cmd` encoding, `laya/` isolation and `.omm/` shape."""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path
from urllib.parse import unquote, urlsplit

import markdown_emphasis
from wiki import SLOT, resolve

KEBAB_DIR = re.compile(r"[a-z][a-z0-9-]*")
MERMAID_NODE = re.compile(r"^\s*([A-Za-z0-9_-]+)\s*[\[\(\{]")
MERMAID_KEYWORDS = frozenset({"graph", "flowchart", "subgraph", "end"})
OMM_FILES = frozenset({
    "meta.yaml", "config.yaml", "diagram.mmd", "description.md", "context.md",
    "constraint.md", "concern.md", "todo.md", "note.md", "analysis.json", "generated.json",
})


def undeclared_slots(loaded: dict) -> list[tuple[str, str]]:
    """Every `{slot}` placeholder in hub page prose must appear in `slots`."""
    found = []
    for name, (meta, body, _path) in loaded.items():
        declared = set(meta.get("slots") or [])
        # Injection expands slots even inside backticks and fences.
        for slot in sorted(set(SLOT.findall(body))):
            if slot not in declared:
                found.append(("미선언 슬롯", f"`{name}` 본문의 `{{{slot}}}` 이 `slots` 에 없다"))
    return found


def invalid_conflicts(loaded: dict, names: set[str]) -> list[tuple[str, str]]:
    """`conflicts_with` targets must exist and dict entries must declare `intended` or `unresolved` with a reason."""
    found = []
    for name, (meta, _body, _path) in loaded.items():
        for entry in meta.get("conflicts_with") or []:
            if isinstance(entry, dict):
                target = str(entry.get("page") or "")
                kind = entry.get("kind")
                why = str(entry.get("why") or "").strip()
                if not target or resolve(target, names) is None:
                    found.append(("모순 선언 오류", f"`{name}` 의 `conflicts_with` 대상 `{target}` 이 없다"))
                if kind not in ("intended", "unresolved"):
                    found.append((
                        "모순 선언 오류",
                        f"`{name}` 의 `conflicts_with.kind` 는 `intended` 또는 `unresolved` 여야 한다: {kind!r}",
                    ))
                if not why:
                    found.append(("모순 선언 오류", f"`{name}` 의 `conflicts_with` 에 `why` 가 비었다"))
            else:
                target = str(entry)
                if not target or resolve(target, names) is None:
                    found.append(("모순 선언 오류", f"`{name}` 의 `conflicts_with` 대상 `{target}` 이 없다"))
    return found


def document_links(wiki: Path, loaded: dict) -> list[tuple[str, str]]:
    """Check local links and compare the index with the same parsed destinations."""
    parser = markdown_emphasis.parser()
    if parser is None:
        return []  # lint already reports the missing parser
    index = wiki / "index.md"
    pages = {path for _, _, path in loaded.values()}
    skills = set((wiki / "skills").rglob("SKILL.md"))
    listed = set()
    found = []
    for path in sorted(pages | skills | set(wiki.glob("*.md")) | set((wiki / "docs").glob("*.md"))):
        for block in parser.parse(path.read_text(encoding="utf-8")):
            for token in block.children or ():
                if token.type != "link_open":
                    continue
                href = token.attrGet("href")
                url = urlsplit(href)
                if url.scheme or url.netloc or not url.path or url.path.startswith("/"):
                    continue
                target = (path.parent / unquote(url.path)).resolve()
                if path == index:
                    listed.add(target)
                if not target.exists():
                    source = path.relative_to(wiki).as_posix()
                    found.append(("끊어진 문서 링크", f"`{source}` → `{href}` 가 없다"))
    if index.is_file():
        for path in sorted(pages | skills):
            if path.resolve() not in listed:
                found.append(("색인 누락", f"`index.md` 에 `{path.relative_to(wiki).as_posix()}` 가 빠졌다"))
    return found


def cmd_ascii_only(wiki: Path) -> list[tuple[str, str]]:
    """`.cmd` files must stay pure ASCII, and `tool/app.cmd` must keep its `:halt` handler."""
    tool = wiki / "tool"
    if not tool.is_dir():
        return []
    found = []
    for path in sorted(tool.glob("*.cmd")):
        rel = path.relative_to(wiki).as_posix()
        raw = path.read_bytes()
        for lineno, line in enumerate(raw.splitlines(), 1):
            if any(b > 127 for b in line):
                found.append(("CMD 비ASCII", f"`{rel}:{lineno}` 에 ASCII 밖 바이트가 있다"))
                break
        if path.name == "app.cmd":
            text = raw.decode("ascii", errors="replace")
            if not re.search(r"^:halt\b", text, re.M):
                found.append(("CMD 종료 대기 누락", f"`{rel}` 에 `:halt` 가 없다"))
    return found


def laya_isolation(wiki: Path) -> list[tuple[str, str]]:
    """`laya/` must not define `__init__.py` or import `tool` directly."""
    laya = wiki / "laya"
    if not laya.is_dir():
        return []
    found = []
    if (laya / "__init__.py").exists():
        found.append(("Laya 패키지 금지", "`laya/__init__.py` 를 두지 마라"))
    for path in sorted(laya.glob("*.py")):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (OSError, SyntaxError, UnicodeDecodeError):
            continue
        rel = path.relative_to(wiki).as_posix()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "tool" or alias.name.startswith("tool."):
                        found.append(("Laya 경계 위반", f"`{rel}:{node.lineno}` 가 `{alias.name}` 를 직접 import 한다"))
            elif isinstance(node, ast.ImportFrom):
                module = node.module or ""
                if module == "tool" or module.startswith("tool."):
                    found.append(("Laya 경계 위반", f"`{rel}:{node.lineno}` 가 `{module}` 를 직접 import 한다"))
    return found


def omm_structure(wiki: Path) -> list[tuple[str, str]]:
    """`.omm/` directories use lowercase kebab-case, recognized document names and safe Mermaid IDs."""
    omm = wiki / ".omm"
    if not omm.is_dir():
        return []
    found = []
    for path in sorted(omm.rglob("*")):
        if path.is_dir():
            continue
        rel = path.relative_to(omm).as_posix()
        parts = path.relative_to(omm).parts
        if any(not KEBAB_DIR.fullmatch(part) for part in parts[:-1]):
            found.append(("OMM 경로 형식", f"`.omm/{rel}` 의 폴더명은 소문자 kebab-case 여야 한다"))
        if path.name not in OMM_FILES:
            found.append(("OMM 파일 이름", f"`.omm/{rel}` 은 허용된 OMM 파일명이 아니다"))
        if path.name == "diagram.mmd":
            for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                match = MERMAID_NODE.match(line)
                if match and match.group(1).lower() in MERMAID_KEYWORDS:
                    found.append(("OMM Mermaid 키워드", f"`.omm/{rel}:{lineno}` 의 노드 ID `{match.group(1)}` 는 예약어다"))
    return found


def check(wiki: Path, loaded: dict, names: set[str]) -> list[tuple[str, str]]:
    return (
        undeclared_slots(loaded)
        + invalid_conflicts(loaded, names)
        + document_links(wiki, loaded)
        + cmd_ascii_only(wiki)
        + laya_isolation(wiki)
        + omm_structure(wiki)
    )


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    from wiki import WIKI, hub_pages

    pages = hub_pages(WIKI)
    for kind, message in check(WIKI, pages, set(pages)):
        print(f"[{kind}] {message}")
