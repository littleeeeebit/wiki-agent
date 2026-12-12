"""Mechanical checks for hub metadata, document links, `.cmd` encoding, `laya/` isolation and `.omm/` shape."""

from __future__ import annotations

import ast
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import unquote, urlsplit

import markdown_emphasis
from wiki import SLOT, front_matter

KEBAB_DIR = re.compile(r"[a-z][a-z0-9-]*")
# Keep shape delimiters but hide the words and punctuation in labels.
MERMAID_LABEL = re.compile(r"\|[^|]*\||\[[^]]*\]|\([^)]*\)|\{[^}]*\}")
# Match the short edge first so it cannot consume the label of a later edge.
DOTTED_EDGE = re.compile(r"-\.(?:-|[^;]*?\.-)")
EDGE = r"(?:--+[>ox]|---+|==+>|===+|-\.+->?|~{3,}|&)"
MERMAID_NODE = re.compile(
    rf"(?:^|;|(?P<edge>{EDGE}))\s*(?P<node>graph|flowchart|subgraph|end)\s*"
    rf"(?=[\[({{>]|:::|@{{|{EDGE}|;|$)", re.I,
)
OMM_FILES = frozenset({
    "meta.yaml", "config.yaml", "diagram.mmd", "description.md", "context.md",
    "constraint.md", "concern.md", "todo.md", "note.md", "analysis.json", "generated.json",
})


def undeclared_slots(loaded: dict) -> list[tuple[str, str]]:
    """Every `{slot}` placeholder in hub page prose must appear in `slots`."""
    found = []
    for name, (meta, body, _path) in loaded.items():
        declared = meta.get("slots", [])
        if not isinstance(declared, list) or any(
            not isinstance(slot, str) or not SLOT.fullmatch("{" + slot + "}") for slot in declared
        ):
            found.append(("페이지 형식 오류", f"`{name}` 의 `slots` 는 중괄호 없는 슬롯 이름의 목록이어야 한다"))
            continue
        # Injection expands slots even inside backticks and fences.
        for slot in sorted(set(SLOT.findall(body))):
            if slot not in declared:
                found.append(("미선언 슬롯", f"`{name}` 본문의 `{{{slot}}}` 이 `slots` 에 없다"))
    return found


def checked_conflicts(loaded: dict, names: set[str]) -> tuple[set[frozenset[str]], list[tuple[str, str]]]:
    """Only validated splits may appear in the report or suppress a missing link."""
    declared = set()
    found = []
    for name, (meta, _body, _path) in loaded.items():
        entries = meta.get("conflicts_with", [])
        if not isinstance(entries, list):
            found.append(("모순 선언 오류", f"`{name}` 의 `conflicts_with` 는 목록이어야 한다"))
            continue
        for entry in entries:
            # Legacy entries are full page names. Structured entries also explain the split.
            target = entry.get("page") if isinstance(entry, dict) else entry
            errors = []
            if not isinstance(target, str) or target not in names or target == name:
                errors.append("다른 페이지의 전체 이름이 필요하다")
            if isinstance(entry, dict):
                if entry.get("kind") not in ("intended", "unresolved"):
                    errors.append("`kind` 는 `intended` 또는 `unresolved` 여야 한다")
                why = entry.get("why")
                if not isinstance(why, str) or not why.strip():
                    errors.append("`why` 에 이유를 글로 적어야 한다")
            if errors:
                found.extend(("모순 선언 오류", f"`{name}` 의 `conflicts_with` 대상 `{target}`: {error}") for error in errors)
            else:
                declared.add(frozenset((name, target)))
    return declared, found


def document_links(wiki: Path, loaded: dict) -> list[tuple[str, str]]:
    """Check local links and compare the index with the same parsed destinations."""
    parser = markdown_emphasis.parser()
    if parser is None:
        return []  # lint already reports the missing parser
    index = wiki / "index.md"
    bodies = {path: body for _, body, path in loaded.values()}
    pages = set(bodies)
    skills = set((wiki / "skills").rglob("SKILL.md"))
    listed = set()
    index_read = False
    found = []
    for path in sorted(pages | skills | set(wiki.glob("*.md")) | set((wiki / "docs").glob("*.md"))):
        source = path.relative_to(wiki).as_posix()
        try:
            if path in bodies:
                body = bodies[path]
            else:
                text = path.read_text(encoding="utf-8")
                meta, body = front_matter(text)
                if not meta:  # Two horizontal rules can also enclose ordinary prose.
                    body = text
            for block in parser.parse(body):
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
                        found.append(("끊어진 문서 링크", f"`{source}` → `{href}` 가 없다"))
            if path == index:
                index_read = True
        except Exception as error:
            found.append(("문서 링크 검사 실패", f"`{source}`: {type(error).__name__}"))
    if index_read:
        for path in sorted(pages | skills):
            if path.resolve() not in listed:
                found.append(("색인 누락", f"`index.md` 에 `{path.relative_to(wiki).as_posix()}` 가 빠졌다"))
    return found


def _sources(wiki: Path, pattern: str) -> list[Path]:
    """Use the index in a checkout. Standalone wiki fixtures have no index."""
    if not (wiki / ".git").exists():
        return sorted(path for path in wiki.glob(pattern) if path.is_file())
    done = subprocess.run(["git", "-C", str(wiki), "ls-files", "-z", "--", ":(icase,glob)" + pattern],
                          capture_output=True, check=True)
    paths = (wiki / name for name in done.stdout.decode("utf-8").split("\0") if name)
    return [path for path in paths if path.is_file()]


def cmd_ascii_only(wiki: Path) -> list[tuple[str, str]]:
    """`.cmd` files must stay pure ASCII, and `tool/app.cmd` must keep its `:halt` handler."""
    found = []
    for path in _sources(wiki, "**/*.cmd"):
        rel = path.relative_to(wiki).as_posix()
        try:
            raw = path.read_bytes()
        except OSError as error:
            found.append(("파일 읽기 실패", f"`{rel}`: {type(error).__name__}"))
            continue
        for lineno, line in enumerate(raw.splitlines(), 1):
            if any(b > 127 for b in line):
                found.append(("CMD 비ASCII", f"`{rel}:{lineno}` 에 ASCII 밖 바이트가 있다"))
                break
        if rel == "tool/app.cmd" and not any(line.strip().lower() == b":halt" for line in raw.splitlines()):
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
    for path in _sources(wiki, "laya/**/*.py"):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (OSError, SyntaxError, UnicodeDecodeError) as error:
            found.append(("Laya 검사 실패", f"`{path.relative_to(wiki).as_posix()}`: {type(error).__name__}"))
            continue
        rel = path.relative_to(wiki).as_posix()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "tool" or alias.name.startswith("tool."):
                        found.append(("Laya 경계 위반", f"`{rel}:{node.lineno}` 가 `{alias.name}` 를 직접 import 한다"))
            elif isinstance(node, ast.ImportFrom) and not node.level:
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
            try:
                lines = path.read_text(encoding="utf-8").splitlines()
            except (OSError, UnicodeDecodeError) as error:
                found.append(("파일 읽기 실패", f"`.omm/{rel}`: {type(error).__name__}"))
                continue
            for lineno, line in enumerate(lines, 1):
                # Quoted labels can contain closing brackets and comment markers.
                code = re.sub(r'"[^"]*"', '""', line).partition("%%")[0]
                code = MERMAID_LABEL.sub(lambda m: " " if m[0].startswith("|") else m[0][0], code)
                code = DOTTED_EDGE.sub("-.-", code)
                for match in MERMAID_NODE.finditer(code):
                    if not match["edge"] and code[match.end():match.end() + 1] in ("", ";"):
                        continue  # A standalone end closes a subgraph.
                    node = match["node"]
                    found.append(("OMM Mermaid 키워드", f"`.omm/{rel}:{lineno}` 의 노드 ID `{node}` 는 예약어다"))
    return found


def check(wiki: Path, loaded: dict, names: set[str]) -> tuple[set[frozenset[str]], list[tuple[str, str]]]:
    declared, conflicts = checked_conflicts(loaded, names)
    return declared, (
        undeclared_slots(loaded)
        + conflicts
        + document_links(wiki, loaded)
        + cmd_ascii_only(wiki)
        + laya_isolation(wiki)
        + omm_structure(wiki)
    )


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    from wiki import WIKI, hub_pages

    pages = hub_pages(WIKI)
    _, findings = check(WIKI, pages, set(pages))
    for kind, message in findings:
        print(f"[{kind}] {message}")
