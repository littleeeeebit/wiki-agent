"""Transient Map proposals. The client can return only server-generated pair IDs."""

import hashlib
import json
import re
from collections import Counter
from pathlib import Path

from fastapi import HTTPException
from pydantic import BaseModel, Field

from . import query, repo_tools

LIMIT = 32
WORDS = re.compile(r"[^\W_]{3,}", re.UNICODE)
COMMON = set("the and with from this that for are not can into you have when how what docs readme".split())


class Approval(BaseModel, extra="forbid"):
    ids: list[str] = Field(min_length=1, max_length=LIMIT)


def identity(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def owner():
    if not query.claimed.get():
        raise HTTPException(400, "지도를 다시 열어 프로젝트를 선택하세요")
    return query.current_repo().resolve()


def check_roots(repo):
    # picture reads the corpus before returning node names. Reject redirected inputs first.
    for pattern in ("*.md", "docs", "docs/**/*.md", ".wiki", ".wiki/*.md",
                    ".wiki/modules", ".wiki/modules/*.md", ".wiki/decisions", ".wiki/decisions/*.md"):
        for path in repo.glob(pattern):
            if path.resolve() != path:
                raise HTTPException(409, "연결된 경로가 있습니다. 저장소 안의 원본 문서로 다시 시도하세요")


def document(repo, name):
    path = repo / name
    if not name.endswith(".md") or name.strip() != name or not name.isprintable():
        return None
    if not path.is_relative_to(repo) or path.relative_to(repo).as_posix() != name or path.resolve() != path:
        return None
    if not path.is_file():
        return None
    with path.open("rb") as stream:
        data = stream.read(262145)
    if len(data) > 262144:
        return None
    text = data.decode("utf-8", errors="replace").casefold()
    words = set(WORDS.findall(text)) - COMMON
    return text, words, hashlib.sha256(data).hexdigest()


def best_source(target, docs, frequency):
    _, terms, _ = docs[target]
    title = Path(target).stem.casefold()
    best, reason, rank = None, "", (0, 0)
    for name, (text, words, _) in docs.items():
        if name == target:
            continue
        shared = sorted(terms & words, key=lambda w: (frequency[w], w))
        mentions = len(title) >= 4 and title in text and title not in COMMON
        if not mentions and (len(shared) < 3 or frequency[shared[1]] > max(2, len(docs) // 4)):
            continue
        score = (int(mentions), 2 * len(shared) / (len(terms) + len(words) or 1))
        if score > rank and (mentions or score[1] >= .15):
            rank, best = score, name
            reason = f"본문에서 {title} 언급" if mentions else "공통 주제 · " + ", ".join(shared[:4])
    return best, reason


def suggestions(repo):
    check_roots(repo)
    graph = repo_tools.picture(repo)
    names = sorted(n["id"] for n in graph["nodes"] if n["kind"] == "doc")
    docs = {n: doc for n in names[:256] if (doc := document(repo, n))}
    frequency = Counter(word for _, words, _ in docs.values() for word in words)
    targets = set(graph["orphans"]).intersection(docs).difference(e["b"] for e in graph["edges"])
    pairs = []
    for target in sorted(targets)[:64]:
        source, reason = best_source(target, docs, frequency)
        if source:
            key = identity([str(repo), source, docs[source][2], target, docs[target][2]])
            pairs.append(dict(id=key, source=source, target=target, reason=reason))
        if len(pairs) == LIMIT:
            break
    return pairs


def approved(repo, ids):
    available = {p["id"]: p for p in suggestions(repo)}
    if len(set(ids)) != len(ids) or not set(ids) <= available.keys():
        raise HTTPException(409, "문서나 연결이 바뀌었거나 선택이 중복됩니다. 새로고침 후 다시 선택하세요")
    pairs = [{k: available[i][k] for k in ("source", "target", "id")} for i in sorted(ids)]
    return identity([str(repo), pairs]), pairs


def requirements(pairs):
    paths = sorted({p[k] for p in pairs for k in ("source", "target")})
    goal = "Add only the approved directed document links."
    return dict(slug="connect-orphan-documents", goal=goal, task=dict(kind="docs", what=goal),
                out=["No other edits, deletions, merges or changes in the original checkout."],
                done=[f"Add one relative Markdown link from {p['source']} to {p['target']}." for p in pairs],
                grounds=dict(files=paths), precedence=[dict(ref=p, role="current") for p in paths],
                escalate=["Either document has changed since approval or the link already exists."])
