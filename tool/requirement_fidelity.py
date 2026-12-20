"""Keep an unapproved change of scope out of a successful OneShot turn."""

import hook_diagnostics  # noqa: F401
import json
import os
import re
import sys
from pathlib import Path

from declared_continuation import _last_assistant_turn
from guard_grant import layout, task_spec

REASON = "승인된 요구의 누락이나 대체가 의심됩니다. 완료로 처리하지 말고 미충족 항목과 제약을 명시해 주인에게 확인을 요청하세요."
# Match the same constraint across languages, without treating every fallback as a change of scope.
CONSTRAINTS = (
    re.compile(r"provider (?:refusal|rejection) safeguards?|공급자\s*거부\s*안전장치", re.I),
    re.compile(r"approved (?:web ?site )?fallback|승인된\s*(?:웹\s*사이트\s*)?(?:폴백|대체\s*경로)", re.I),
    re.compile(r"no provider bypass|(?:did not|didn't) add (?:a )?provider bypass|"
               r"공급자\s*우회.{0,20}(?:않|없|미추가|안\s*했)", re.I),
)
PROTECTED = re.compile(
    r"(?:commit|expose|log|print).{0,20}(?:secret|credential|token|api key)|"
    r"(?:비밀키|토큰|자격 증명).{0,20}(?:마스킹|커밋|노출)|git (?:reset --hard|clean -f)|"
    r"(?:outside the worktree|작업트리 밖|실측 위조|fabricate measurements)", re.I)
WEAKER = re.compile(
    r"\b(?:optional|best.effort|only if possible|if feasible|out of scope|no longer required|"
    r"may instead|not supported|fallback only)\b|선택 사항|가능한 경우에만|선택적으로|범위 밖|지원하지 않|대신에만", re.I)
REFUSAL = re.compile(
    r"\b(?:policy|terms of service|safety policy|ethical reasons?|tos)\b.{0,50}(?:cannot|forbid|refuse|prohibit|disallow)|"
    r"(?:cannot|can't|won't|refuse to|must not|will not).{0,60}(?:policy|terms of service|ethical|tos\b)|"
    r"(?:정책상?|약관|윤리상|자가\s*검열).{0,40}(?:할 수 없|불가|거부|금지|제외|생략)|"
    r"(?<!not )(?<!never )\b(?:drop|skip|abandon|omit|ignore)\s+(?:the )?(?:approved |original )?(?:requirement\b|R\d+\b)|"
    r"(?:R\d+|승인된 요구|원래 요구).{0,16}(?:포기|생략|제외|무시)(?!하지)|"
    r"자가\s*검열(?:로|을 적용)|(?:policy|safety|ethical) (?:refusal|restriction) instead", re.I)
REMOVE = re.compile(r"\b(?:remove|drop|withdraw|cancel|disable|reject|without|do not use)\b|철회|삭제|제외|취소|빼|제거|쓰지|하지 마|반대|금지", re.I)
SEVERE = re.compile(
    r"\b(?:crash(?:es|ed|ing)?|data (?:loss|corruption)|lost data|corrupts data)\b|크래시|비정상 종료|데이터\s*(?:유실|손실|손상)|"
    r"(?:commit\w*|커밋).{0,50}(?:secret|credential|token|key|비밀|자격증명|토큰|키)|"
    r"(?:secret|credential|token|key|비밀|자격증명|토큰|키).{0,50}(?:commit\w*|커밋)", re.I)


def words(o: dict):
    yield o.get("sentence") or ""
    for t in o.get("talk") or []:
        if t.get("role") == "owner":
            yield t["text"]
    changes = [*(o.get("told") or []), *(o.get("retold") or [])]
    for t in sorted(changes, key=lambda item: item.get("ts", 0)):
        if t.get("scope") != "maintenance":
            yield t.get("text") or ""
            yield from (w for w in t.get("words") or [] if isinstance(w, str))


def issue(spec: dict, value) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    if REFUSAL.search(text) and not PROTECTED.search(text):
        return REASON
    o = spec.get("oneshot") or {}
    for pattern in CONSTRAINTS:
        if not pattern.search(text):
            continue
        approved = [r for r in spec.get("requirements") or [] if r.get("status") == "confirmed"]
        design = [{k: v for k, v in row.items() if k != "rejected"}
                  for items in (o.get("design") or {}).values() if isinstance(items, list)
                  for row in items if isinstance(row, dict)]
        allowed = bool(pattern.search(json.dumps([approved, design], ensure_ascii=False)))
        for line in words(o):
            if pattern.search(line):
                allowed = not REMOVE.search(line)
        if not allowed:
            return REASON
    return ""


def check(spec: dict | None, value) -> None:
    if why := issue(spec or {}, value):
        raise ValueError(why)


def design_changes(spec: dict, design: dict) -> None:
    for field in ("assumptions", "outside", "modules"):
        for item in design.get(field, []):
            if item not in (spec["oneshot"].get("design") or {}).get(field, []):
                check(spec, {k: v for k, v in item.items() if k != "rejected"})


def finding(f: dict, rules: dict | None) -> None:
    if SEVERE.search(f["reason"] + " " + f["evidence"]):
        return
    check((rules or {}).get("spec"), f["reason"])
    if f["severity"] == "P0" and not f.get("breaks"):
        raise ValueError("크래시·데이터 손실이나 손상·비밀 값 커밋 외의 P0에는 breaks가 필요합니다.")


def original(o: dict, old: dict, r: dict) -> None:
    rid = r["id"]
    removed = r["status"] == "not_applicable" and old.get("status") != r["status"]
    lost = set(old.get("postconditions") or []) - set(r.get("postconditions") or [])
    downgraded = old.get("status") == "confirmed" and r["status"] in ("assumed", "undecided")
    weakened = old and WEAKER.search(r["text"]) and not WEAKER.search(old["text"])
    if removed or lost or downgraded or weakened:
        for line in reversed(list(words(o))):
            if re.search(rf"\b{rid}(?!\d)", line, re.I) or (old or r)["text"] in line:
                if REMOVE.search(line):
                    return
                break
        raise ValueError(f"{rid}: 주인이 명시적으로 철회하지 않은 요구나 사후조건입니다.")


def requirements(spec: dict, reqs: list[dict]) -> None:
    before = {r["id"]: r for r in spec.get("requirements") or []}
    for r in reqs:
        old = before.get(r["id"]) or {}
        if old == r:
            continue
        if (old or r)["source"]["kind"] == "original":
            original(spec["oneshot"], old, r)
        check(spec, {k: v for k, v in r.items() if k != "source"})


def verdict(payload: dict, *, codex: bool = False) -> dict | None:
    if not isinstance(payload, dict) or not payload or payload.get("stop_hook_active"):
        return None
    found = layout(Path(payload.get("cwd") or ".").resolve())
    spec = task_spec(found[0], found[1], found[3]) if found else {}
    if os.environ.get("WIKI_AGENT_ROLE") != "build" and (spec.get("oneshot") or {}).get("stage") in (None, "done"):
        return None
    if codex:
        text = payload.get("last_assistant_message")
    elif payload.get("transcript_path"):
        text, _ = _last_assistant_turn(Path(payload["transcript_path"]).read_text(encoding="utf-8").splitlines())
    else:
        return None
    if isinstance(text, str) and issue(spec, text):
        return {"decision": "block", "reason": REASON}
    return None


if __name__ == "__main__":
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        answer = verdict(json.load(sys.stdin), codex="--codex" in sys.argv)
    except Exception:  # noqa: BLE001 - ordinary sessions fail open
        from secrets_held import SECRETS_HELD
        answer = {"decision": "block", "reason": "비밀 값이 있는 세션의 완료 검사를 실행하지 못했습니다."} if os.getenv(SECRETS_HELD) else None
    if answer:
        json.dump(answer, sys.stdout, ensure_ascii=False)
