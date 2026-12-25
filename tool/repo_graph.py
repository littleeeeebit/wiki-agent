"""repo_graph — what an attached repository's knowledge points at."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import corpus  # noqa: E402
from search import knowledge_graph, projection  # noqa: E402
from wiki import INJECTABLE, front_matter, project_pages  # noqa: E402

NS = "repo"

# A Markdown link or a backticked path — `docs/development/TDD.md`, or
# `README.md:24` — resolved relative to the pointing document first. One
# definition, in the knowledge graph, so the map and retrieval agree on links.
targets = knowledge_graph.targets
resolve = knowledge_graph.resolve

# Where a reader walks in. Nothing points at the front door, so counting it as
# an orphan reports every repository's README forever and teaches the reader
# to skip the number.
ENTRY = {"README.md"}


def git(repo: Path, *args: str) -> str | None:
    """git's answer in `repo`, or None where git does not answer."""

    try:
        done = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True,
                              encoding="utf-8", errors="replace")
    except OSError:
        return None
    return None if done.returncode else done.stdout


def name_of(repo: Path) -> str:
    """The repository's name, not the checkout's. Merge preparation builds in
    a PR worktree whose folder is named after its branch, and the committed
    file then flipped between the two names on every refresh."""

    common = git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if not common:
        return repo.name
    common_dir = Path(common.strip()).resolve()
    return (common_dir.parent if common_dir.name == ".git" else common_dir).name


def decisions_of(repo: Path) -> list[dict]:
    # Untracked records, ignored or not, are absent from a clean checkout.
    listed = git(repo, "ls-files", "--cached", "-z", "--", ".wiki/decisions")
    published = None if listed is None else set(listed.split("\0"))
    found = []
    for path in sorted((repo / ".wiki" / "decisions").glob("*.md")):
        if published is not None and path.relative_to(repo).as_posix() not in published:
            continue
        meta, _body = front_matter(path.read_text(encoding="utf-8"))
        found.append({
            "id": f".wiki/decisions/{path.stem}",
            "severity": str(meta.get("severity") or ""),
            "injectable": bool(meta.get("triggers")),
        })
    return found


def build(repo: Path) -> dict | None:
    """This repository's knowledge edges. Without `corpus.json`, nothing is built."""

    index = corpus.load(repo)
    if not index:
        return None

    docs = {doc["path"]: doc for doc in index.get("docs") or []}
    known = set(docs)
    edges: list[dict] = []
    seen: set[tuple[str, str]] = set()

    for path in sorted(known):
        try:
            text = (repo / path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        # Sorted. A set comes out in a different order each run, so a
        # committed file churns on every regeneration with identical content,
        # and output that churns is output nobody can diff.
        for raw in sorted(targets(text)):
            hit = resolve(raw, path, known)
            if hit and hit != path and (path, hit) not in seen:
                seen.add((path, hit))
                edges.append({"a": path, "b": hit, "kind": "link"})

    pages = project_pages(repo)
    for name, (meta, body, _path) in pages.items():
        pointed = {str(t) for t in (meta.get("reads") or [])} | targets(body)
        for raw in sorted(pointed):
            hit = resolve(raw, name, known)
            if hit:
                edges.append({"a": name, "b": hit, "kind": "reads", "cross": True})

    inbound = {edge["b"] for edge in edges}
    read = {edge["b"] for edge in edges if edge["kind"] == "reads"}
    orphans = sorted(known - inbound - ENTRY)
    records = decisions_of(repo)

    return {
        "ns": NS,
        "repo": name_of(repo),
        "nodes_from": ".wiki/corpus.json",
        "edges": edges,
        "orphans": orphans,
        "counts": {
            "docs": len(known),
            "linked": len(inbound - read),
            "read": len(read),
            "orphans": len(orphans),
            "pages": len(pages),
            "decisions": len(records),
            "injectable_decisions": sum(1 for d in records if d["injectable"]),
        },
    }


def picture(repo: Path) -> dict:
    """What the map draws of this repository: every document, knowledge page,
    module page and decision record as a node, and what points at what.

    Nothing is written — the map runs in the server, and the server does not
    write to an original checkout. The listing is collected on every call:
    `corpus.json` is refreshed by hooks, and a document written since then
    would be missing from the map and its counts.
    """

    docs = corpus.collect(repo, corpus.DEFAULT_ROOTS)
    nodes: dict[str, dict] = {
        doc["path"]: {"id": doc["path"], "kind": "doc", "title": doc.get("title") or doc["path"],
                      "chars": doc.get("chars", 0)}
        for doc in docs
    }
    wiki = repo / ".wiki"
    bodies: dict[str, str] = {}

    def page(path: Path, kind: str) -> None:
        name = path.relative_to(repo).as_posix()
        meta, body = front_matter(path.read_text(encoding="utf-8", errors="replace"))
        title = next((line[2:].strip() for line in body.splitlines() if line.startswith("# ")), path.stem)
        triggers = [str(t) for t in (meta.get("triggers") or [])]
        severity = str(meta.get("severity") or "")
        nodes[name] = {"id": name, "kind": kind, "title": title, "chars": len(body),
                       "severity": severity, "triggers": triggers,
                       # Module pages are read, never injected (loop stage 5).
                       "injected": kind == "page" and severity in INJECTABLE and bool(triggers)}
        bodies[name] = body + "\n" + "\n".join(f"`{r}`" for r in meta.get("reads") or [])

    for path in sorted(wiki.glob("*.md")):
        page(path, "page")
    for path in sorted((wiki / "modules").glob("*.md")):
        page(path, "module")
    for path in sorted((wiki / "decisions").glob("*.md")):
        page(path, "decision")

    known = set(nodes)
    edges, seen = [], set()
    for name in sorted(known):
        if name in bodies:
            text = bodies[name]
        else:
            try:
                text = (repo / name).read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
        for raw in sorted(targets(text)):
            hit = resolve(raw, name, known)
            if hit and hit != name and (name, hit) not in seen:
                seen.add((name, hit))
                edges.append({"a": name, "b": hit, "kind": "link"})
    # What the knowledge graph adds at document level — `reads`, `supersedes`,
    # a wiki link, a contradiction — read from the index as it stands, never built here.
    # A link or `reads` the map already drew as a link is not drawn twice;
    # any other kind on that pair is a relationship of its own and is shown.
    for edge in projection(repo):
        drawn = (edge["a"], edge["b"]) in seen and edge["kind"] in ("links_to", "reads")
        if edge["a"] in known and edge["b"] in known and not drawn:
            edges.append(edge)

    inbound = {edge["b"] for edge in edges}
    orphans = sorted(n for n, node in nodes.items() if node["kind"] == "doc" and n not in inbound and n not in ENTRY)
    return {"nodes": list(nodes.values()), "edges": edges, "orphans": orphans}


def text(data: dict) -> str:
    """What `write` puts in `graph.json`; the start hook's receipt hashes it (`common.indexes`)."""
    return json.dumps(data, ensure_ascii=False, indent=1) + "\n"


def _eol(repo: Path, target: Path) -> str:
    try:
        rel = target.relative_to(repo).as_posix()
    except ValueError:
        rel = ""
    if rel:
        attr = git(repo, "check-attr", "eol", "--", rel)
        if attr:
            value = attr.strip().rsplit(":", 1)[-1].strip().lower()
            if value == "lf":
                return "\n"
            if value == "crlf":
                return "\r\n"
    if target.is_file():
        try:
            raw = target.read_bytes()
        except OSError:
            return os.linesep
        if b"\r\n" in raw:
            return "\r\n"
        if b"\n" in raw:
            return "\n"
    return os.linesep


def write_file(repo: Path, data: dict) -> bytes:
    target = repo / ".wiki" / "graph.json"
    encoded = text(data).replace("\n", _eol(repo, target)).encode("utf-8")
    if not (target.is_file() and target.read_bytes() == encoded):
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(encoded)
    return encoded


def write(repo: Path) -> dict | None:
    data = build(repo)
    if data is None:
        return None
    write_file(repo, data)
    return data


def main() -> int:
    # Down a pipe the default here is cp949. The encoding is not left to the
    # environment.
    sys.stdout.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(description="붙은 저장소의 지식 그래프를 만든다")
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--picture", action="store_true")
    args = parser.parse_args()

    repo = args.repo.expanduser().resolve()
    if args.picture:
        print(json.dumps(picture(repo), ensure_ascii=False))
        return 0
    data = write(repo)
    if data is None:
        print(f"`.wiki/corpus.json` 이 없다. `{corpus.rebuild(repo)}` 를 먼저 돌려라.")
        return 2

    counts = data["counts"]
    print(f"# repo_graph — {data['repo']}\n")
    print("| | 수 |")
    print("| --- | ---: |")
    for label, key in (
        ("문서", "docs"),
        ("  다른 문서가 가리킴", "linked"),
        ("  페이지가 가리킴", "read"),
        ("  **아무도 안 가리킴**", "orphans"),
        ("프로젝트 페이지", "pages"),
        ("결정 기록", "decisions"),
        ("  주입 대상", "injectable_decisions"),
    ):
        print(f"| {label} | {counts[key]:,} |")
    print(f"\n엣지 {len(data['edges']):,}개. `.wiki/graph.json` 에 썼다.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
