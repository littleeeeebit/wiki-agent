"""Parse independent-review results without dispatch or persisted state."""

import enum
import json
import re


FIRST = re.compile(r"Round (\d+)\s*[·|—-]\s*PR #(\d+)\s*[·|—-]\s*([0-9a-f]{7,40})\b")
FINDING = re.compile(r"^\[(P0|P1|P2)\] (\S+):(\d+)")
FENCE = r"^```{}[ \t]*\r?\n(.*?)^```"
META = "finding-meta"


class Why(str, enum.Enum):
    """Only the stage 4 stop reasons are admitted; unknown reasons raise ValueError."""

    CAP = "라운드 상한"
    GATE = "게이트"
    DISPUTE = "반론"
    FORMAT = "라운드 형식"
    QUOTA = "모델 할당량 초과"
    PERSON = "사람이 멈춤"
    RESTART = "서버 재시작"
    NO_REPO = "저장소 없음"
    NO_WORKTREE = "작업트리 없음"
    WRONG_BASE = "검토하지 않은 base 에 머지됨"
    LEFT_QUEUE = "머지 대기에서 빠짐"
    PREPARATION = "로컬 검증 준비"
    CI = "CI 검증 대기"
    EXTERNAL = "외부 수정 대기"
    RECOVERY = "반복 발견 재조사"   # `recovery`: research owed before another fix
    ASKED = "작업 에이전트의 질문"   # a turn ended on a `choices` block; `answered` goes on after the person's turn


# -- A round's result --------------------------------------------------------

def _key(text: str) -> tuple[str, str, str]:
    """A finding as `(path, line, what)`: the fixing side copies its first
    line, more or less as written."""

    text = re.sub(r"^\s*\[P\d\]\s*", "", text)
    place = re.search(r"(\S+):(\d+)", text)
    what = text[place.end():] if place else text
    what = " ".join(what.strip(" —-:").split()).lower()
    return (place[1], place[2], what) if place else ("", "", what)


def same(a: str, b: str) -> bool:
    """Two mentions of one finding: the same file, and the same line or the
    same words.

    ponytail: a reviewer that rewords a finding and moves its line gets past
    this, and the loop goes on to its cap instead of stopping at the dispute.
    Only the fallback now: a finding with a server id is matched by it (`one`)."""

    ka, kb = _key(a), _key(b)
    return ka[0] == kb[0] and (ka[1] == kb[1] or (bool(ka[2]) and ka[2] == kb[2]))


def one(a: dict, b: dict) -> bool:
    """Two dispositions of one finding: by id when both carry one — two ids
    are two findings, whatever their words — else by `same`."""

    if a.get("id") and b.get("id"):
        return a["id"] == b["id"]
    return same(a["finding"], b["finding"])


def disputed(before: list[dict] | None, now: list[dict] | None) -> str:
    """A finding the fixing side disagreed with two rounds in a row, or ``""``."""

    old = [d for d in before or [] if d["action"] == "disagree"]
    return next((d["finding"] for d in now or [] if d["action"] == "disagree"
                 and any(one(d, o) for o in old)), "")


def _norm(text: str) -> str:
    return " ".join(text.split()).lower()


def _named(finding: str, items: list[dict]) -> list[dict]:
    """Prefer the complete caption before falling back to a shared location."""

    exact = [f for f in items if _norm(finding) == _norm(f["head"])]
    return exact or [f for f in items if same(finding, f["head"])]


def vouched(disposition: list[dict] | None, items: list[dict]) -> list[dict] | None:
    """The fixing side's disposition with each `id` kept only when this round
    gave it — to one of the findings the entry's text names, when it names
    any. A complete caption identifies its own finding even when another
    shares its location. A made-up or misplaced id is dropped."""

    if disposition is None:
        return None
    given = {f["id"] for f in items if f.get("id")}
    out = []
    for d in disposition:
        named = {f.get("id") for f in _named(d["finding"], items)}
        ok = d.get("id") in given and (not named or d.get("id") in named)
        out.append({**d, "id": d.get("id") if ok else None})
    return out


def settled(items: list[dict], disposition: list[dict] | None) -> list[dict]:
    """Each finding's action; an entry without an id must name exactly one."""

    actions = {}
    for d in disposition or []:
        named = ([f for f in items if f.get("id") == d["id"]]
                 if d.get("id") else _named(d["finding"], items))
        if d.get("id") or len(named) == 1:
            for f in named:
                actions.setdefault(id(f), d["action"])
    return [{**f, "disposition": actions.get(id(f))} if f["grade"] != "P2" else f for f in items]


class QuotaReached(Exception):
    """Bypass retries and optional-answer fallbacks until the loop pauses."""


def bare(line: str) -> str:
    """A line without the markdown a model wraps a protocol line in."""

    return line.strip().strip("*`#> ").strip()


def _extract_findings(lines: list[str]) -> list[dict]:
    findings: list[dict] = []
    for line in lines:
        found = FINDING.match(line.strip())
        if found:
            findings.append({"grade": found[1], "file": found[2], "line": int(found[3]),
                             "head": line.strip(), "body": []})
        elif findings:
            findings[-1]["body"].append(line)
    for f in findings:
        f["body"] = "\n".join(f["body"]).strip()
    return findings


def parse(text: str, n: int, pr: int, head: str, known: set[str] = frozenset()) -> dict:
    """Parse round/head, findings and verdict; validate metadata against known ids.
    Missing or limited metadata leaves that finding without identity."""

    metas = re.findall(FENCE.format(META), text, re.M | re.S)
    text = re.sub(FENCE.format(META) + r"[ \t]*\r?\n?", "", text, flags=re.M | re.S)
    if re.search(rf"^\s*```{META}", text, re.M):
        # Opened and never closed: an attempt at identity, not an answer without one.
        raise ValueError("`finding-meta` 블록이 닫히지 않았다")
    lines = [line.rstrip() for line in text.strip().splitlines()]
    if not lines:
        raise ValueError("빈 답이다")
    first = FIRST.match(bare(lines[0]))
    if not first:
        raise ValueError("첫 줄이 `Round <n> · PR #<번호> · <머리 커밋>` 이 아니다")
    if int(first[1]) != n:
        raise ValueError(f"라운드 번호가 {first[1]} 다 — {n} 이어야 한다")
    if int(first[2]) != pr:
        raise ValueError(f"PR 번호가 #{first[2]} 다 — #{pr} 이어야 한다")
    if not head.startswith(first[3]):
        raise ValueError(f"머리 커밋이 {first[3]} 다 — {head[:7]} 이어야 한다")
    last = bare(lines[-1])
    if last == "머지 허용":
        verdict = "allow"
    elif last.startswith("머지 불가"):
        verdict = "deny"
    else:
        raise ValueError("마지막 줄이 `머지 허용` 이나 `머지 불가` 가 아니다")
    findings = _extract_findings(lines[1:-1])
    if metas:
        try:
            meta = json.loads(metas[-1])
        except ValueError as exc:
            raise ValueError(f"`finding-meta` 가 JSON 이 아니다 — {exc}") from exc
        for f, m in zip(findings, described(meta, len(findings), known)):
            if not m.get("limited"):
                f["meta"] = m
    counts = {g: sum(f["grade"] == g for f in findings) for g in ("P0", "P1", "P2")}
    if verdict == "deny" and not (counts["P0"] or counts["P1"]):
        raise ValueError("머지 불가에는 P0 또는 P1 발견이 필요하다")
    identity = "limited" if any("meta" not in f for f in findings) else "full"
    return {"verdict": verdict, "findings": findings, "counts": counts, "said": last, "identity": identity}


def described(meta, count: int, known: set[str]) -> list[dict]:
    """Validate one full or limited metadata entry per finding ordinal; ids are server-owned."""

    if not isinstance(meta, list) or not all(isinstance(m, dict) for m in meta):
        raise ValueError("`finding-meta` 는 객체의 목록이어야 한다")
    ordinals = [m.get("ordinal") for m in meta]
    if not all(type(o) is int for o in ordinals) or sorted(ordinals) != list(range(1, count + 1)):
        raise ValueError(f"`finding-meta` 의 ordinal 이 발견 1–{count} 과 하나씩 맞지 않는다")
    for m in meta:
        if "limited" in m:
            if m["limited"] is not True or set(m) != {"ordinal", "limited"}:
                raise ValueError("limited 항목은 ordinal 과 limited: true 만 받는다")
            continue
        if not all(isinstance(m.get(k), str) and m[k].strip() for k in ("component", "invariant")):
            raise ValueError("`finding-meta` 항목마다 `component` 와 `invariant` 가 있어야 한다")
        if m.get("existing_id") is not None and (not isinstance(m["existing_id"], str)
                                                 or m["existing_id"] not in known):
            raise ValueError(f"`finding-meta` 의 `existing_id` {m['existing_id']!r} 는 이 명세가 준 id 가 아니다")
    return sorted(meta, key=lambda m: m["ordinal"])


def block(name: str, text: str):
    """The JSON of the last fenced block named `name`, or `None`."""

    found = re.findall(FENCE.format(re.escape(name)), text, re.M | re.S)
    try:
        return json.loads(found[-1]) if found else None
    except ValueError:
        return None


def disposed(text: str) -> list[dict] | None:
    """The work cell's `disposition` block, entries that have their shape."""

    items = block("disposition", text)
    if not isinstance(items, list):
        return None
    return [i for i in items if isinstance(i, dict) and isinstance(i.get("finding"), str)
            and i.get("action") in ("fixed", "not-reproduced", "disagree")
            and isinstance(i.get("id"), (str, type(None)))]
