"""Mechanical checks for hub metadata, document links, `.cmd` encoding, `laya/` isolation and `.omm/` shape."""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

from wiki import SCOPES, resolve

SLOT_REF = re.compile(r"\{([a-z][a-z0-9_]*)\}")
MD_LINK = re.compile(r"(?<!!)\[[^\]]+\]\(([^)\n]+)\)")
INDEX_REF = re.compile(r"\(((?:operator|craft|skills)/[^)\n]+)\)")
KEBAB_DIR = re.compile(r"[a-z0-9-]+")
MERMAID_NODE = re.compile(r"^\s*([A-Za-z0-9_-]+)\s*[\[\(\{]")
MERMAID_KEYWORDS = frozenset({"graph", "flowchart", "subgraph", "end"})
OMM_FILES = frozenset({
    "meta.yaml", "config.yaml", "diagram.mmd", "description.md", "context.md",
    "constraint.md", "concern.md", "todo.md", "note.md", "analysis.json", "generated.json",
})


def _strip_code(text: str) -> str:
    """Drop fenced code blocks and inline code spans so literal examples do not trigger prose checks."""
    text = re.sub(r"```[\s\S]*?```", "", text)
    return re.sub(r"`[^`\n]+`", "", text)


def pretooluse_exists(wiki: Path, loaded: dict) -> list[tuple[str, str]]:
    """Every `enforce.pretooluse` script named on a hub page must exist under `tool/`."""
    tool = wiki / "tool"
    if not tool.is_dir():
        return []
    found = []
    for name, (meta, _body, _path) in loaded.items():
        enforce = meta.get("enforce")
        if isinstance(enforce, dict) and enforce.get("pretooluse"):
            script = str(enforce["pretooluse"])
            if not (tool / script).is_file():
                found.append(("훅 스크립트 누락", f"`{name}` 이 선언한 `tool/{script}` 가 없다"))
    return found


def undeclared_slots(loaded: dict) -> list[tuple[str, str]]:
    """Every `{slot}` placeholder in hub page prose must appear in `slots`."""
    found = []
    for name, (meta, body, _path) in loaded.items():
        declared = set(meta.get("slots") or [])
        for slot in sorted(set(SLOT_REF.findall(_strip_code(body)))):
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


def index_drift(wiki: Path, loaded: dict) -> list[tuple[str, str]]:
    """Keep `index.md` aligned with every tracked hub page and skill."""
    index_path = wiki / "index.md"
    if not index_path.is_file() or not loaded:
        return []
    listed = set(INDEX_REF.findall(_strip_code(index_path.read_text(encoding="utf-8"))))
    actual = {f"{name}.md" for name in loaded}
    skills = wiki / "skills"
    if skills.is_dir():
        actual |= {p.relative_to(wiki).as_posix() for p in sorted(skills.rglob("SKILL.md"))}
    found = []
    for missing in sorted(actual - listed):
        found.append(("색인 누락", f"`index.md` 에 `{missing}` 가 빠졌다"))
    for extra in sorted(listed - actual):
        found.append(("색인 깨짐", f"`index.md` 가 가리키는 `{extra}` 가 없다"))
    return found


def broken_doc_links(wiki: Path) -> list[tuple[str, str]]:
    """Verify relative Markdown links across root docs, `docs/*.md`, hub rules and skills."""
    targets: list[Path] = []
    for name in ("SCHEMA.md", "ENFORCEMENT.md", "MAINTENANCE.md", "DESIGN.md", "index.md", "README.md"):
        candidate = wiki / name
        if candidate.is_file():
            targets.append(candidate)
    docs = wiki / "docs"
    if docs.is_dir():
        targets.extend(sorted(docs.glob("*.md")))
    for scope in SCOPES:
        directory = wiki / scope
        if directory.is_dir():
            targets.extend(sorted(directory.glob("*.md")))
    skills = wiki / "skills"
    if skills.is_dir():
        targets.extend(sorted(skills.rglob("SKILL.md")))

    found = []
    for path in targets:
        text = _strip_code(path.read_text(encoding="utf-8"))
        rel_source = path.relative_to(wiki).as_posix()
        for raw_target in MD_LINK.findall(text):
            target = raw_target.strip().strip("<>")
            if target.startswith(("http://", "https://", "mailto:", "#")):
                continue
            rel = target.split("#", 1)[0]
            if not rel:
                continue
            if not (path.parent / rel).exists():
                found.append(("끊어진 문서 링크", f"`{rel_source}` → `{target}` 가 없다"))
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
        pretooluse_exists(wiki, loaded)
        + undeclared_slots(loaded)
        + invalid_conflicts(loaded, names)
        + index_drift(wiki, loaded)
        + broken_doc_links(wiki)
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
