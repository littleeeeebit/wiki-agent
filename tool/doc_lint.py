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


_RESERVED = {"graph", "flowchart", "subgraph", "end"}
_HEADER = re.compile(r"(?:graph|flowchart)(?:[ \t]+(?:TD|TB|BT|RL|LR))?[ \t]*(?=;|\n|%%|$)", re.I)
_DIRECTIVE = re.compile(r"(?:direction|classDef|class|style|linkStyle|click|accTitle|accDescr)(?=[ \t:{])", re.I)
_SUBGRAPH = re.compile(r"subgraph[ \t]+", re.I)
_END = re.compile(r"end[ \t]*(?=;|\n|%%|$)", re.I)
_ID = re.compile(r'(?:[^\s;\[\](){}<>"|&@=~%:-]|:(?!::)|-(?![-.]))+')
_EDGE = re.compile(r"(?:[\w-]+@)?[<ox]?(?P<stroke>--|==|-\.|~{3,})")
_END_STROKE = {
    "--": re.compile(r"--+[>ox]|---+"),
    "==": re.compile(r"==+>|===+"),
    "-.": re.compile(r"\.+->?"),
}
_CLOSE = {"[": "]", "(": ")", "{": "}", ">": "]", "|": "|"}
_SPACE = re.compile(r"[ \t]*")
_BOUNDARY = re.compile(r";|\n|%%|$")


def _quoted_end(text: str, pos: int) -> int | None:
    """Markdown strings may span lines and contain literal double quotes."""
    closing = '`"' if text.startswith('"`', pos) else '"'
    end = text.find(closing, pos + len(closing))
    while end >= 0 and text[end - 1] == "\\":
        end = text.find(closing, end + 1)
    return None if end < 0 else end + len(closing)


def _label_end(text: str, pos: int) -> int | None:
    """Skip a balanced shape, metadata object or pipe label."""
    opening = text[pos]
    closing = _CLOSE[opening]
    depth = 1
    pos += 1
    while pos < len(text):
        char = text[pos]
        if char == '"':
            pos = _quoted_end(text, pos)
            if pos is None:
                return None
            continue
        if char == closing:
            depth -= 1
            if not depth:
                return pos + 1
        elif char == opening and opening != ">":
            depth += 1
        elif char == "\n" and opening != "{":
            return None
        pos += 1
    return None


def _edge_end(text: str, edge: re.Match) -> int | None:
    """Only the matching stroke can close an inline label."""
    stroke = edge["stroke"]
    pos = edge.end()
    if stroke in _END_STROKE:
        close = _END_STROKE[stroke]
        # The two strokes overlap on an uninterrupted link.
        start = pos - 1 if stroke == "-." else edge.start("stroke")
        if bare := close.match(text, start):
            pos = bare.end()
        else:
            while not _BOUNDARY.match(text, pos):
                if tail := close.match(text, pos):
                    pos = tail.end()
                    break
                if text[pos] == '"':
                    pos = _quoted_end(text, pos)
                    if pos is None:
                        return None
                else:
                    pos += 1
            else:
                return None
    pos = _SPACE.match(text, pos).end()
    return _label_end(text, pos) if text.startswith("|", pos) else pos


def _chain(text: str, pos: int, nodes: list[tuple[int, str]]) -> int:
    """Read vertex groups separated by links. An ampersand extends the current group."""
    expect_node = True
    while pos < len(text):
        if expect_node:
            node = _ID.match(text, pos)
            if not node:
                break
            if node[0].lower() in _RESERVED:
                nodes.append((pos, node[0]))
            end = node.end()
            expect_node = False
        elif text.startswith(":::", pos):
            name = _ID.match(text, pos + 3)
            end = name.end() if name else None
        elif text.startswith("@{", pos) or text[pos] in "[({>":
            end = _label_end(text, pos + 1 if text[pos] == "@" else pos)
        elif text.startswith("&", pos):
            end = pos + 1
            expect_node = True
        elif edge := _EDGE.match(text, pos):
            end = _edge_end(text, edge)
            expect_node = True
        else:
            break
        if end is None:
            return pos
        pos = _SPACE.match(text, end).end()
    return pos


def _directive_end(text: str, pos: int) -> int:
    """A title or description may itself contain statement separators."""
    while not _BOUNDARY.match(text, pos):
        if text[pos] == '"':
            end = _quoted_end(text, pos)
        elif text[pos] in "[{":
            end = _label_end(text, pos)
        else:
            pos += 1
            continue
        if end is None:
            break
        pos = end
    return pos


def _mermaid_body_start(text: str) -> int:
    """Locate a leading Mermaid metadata block without removing its source lines."""
    opening = re.match(r"([^\S\n]*)---(?:[^\S\n]*\n)+", text)
    if not opening:
        return 0
    fence = re.compile(r"\n" + re.escape(opening[1]) + r"---(?:[^\S\n]*\n)+")
    # Mermaid consumes opening blank lines greedily unless one must serve as the empty body.
    closing = fence.search(text, opening.end()) or fence.search(text, text.index("\n") + 1)
    return closing.end() if closing else 0


def _mermaid_keywords(text: str):
    """Report only vertex IDs. Resume at the next statement after malformed input."""
    nodes = []
    first = True
    depth = 0
    pos = _mermaid_body_start(text)
    while pos < len(text):
        pos = _SPACE.match(text, pos).end()
        if not _BOUNDARY.match(text, pos):
            title = _SUBGRAPH.match(text, pos)
            if (first and _HEADER.match(text, pos)) or _DIRECTIVE.match(text, pos):
                pos = _directive_end(text, pos)
            elif depth and _END.match(text, pos):
                depth -= 1
            elif (title and not _BOUNDARY.match(text, title.end())
                  and not _EDGE.match(text, title.end()) and not text.startswith("&", title.end())):
                depth += 1
                pos = _directive_end(text, title.end())
            else:
                pos = _chain(text, pos, nodes)
            first = False
        boundary = _BOUNDARY.search(text, pos)
        pos = boundary.end()
        if boundary[0] == "%%":
            newline = text.find("\n", pos)
            pos = len(text) if newline < 0 else newline + 1

    line, previous = 1, 0
    for offset, name in nodes:
        line += text.count("\n", previous, offset)
        yield line, name
        previous = offset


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
                diagram = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as error:
                found.append(("파일 읽기 실패", f"`.omm/{rel}`: {type(error).__name__}"))
                continue
            for lineno, node in _mermaid_keywords(diagram):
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
