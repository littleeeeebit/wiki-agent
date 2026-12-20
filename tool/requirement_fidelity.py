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
    re.compile(r"\b(?:official(?:ly)? (?:documented )?|documented )endpoints? only\b|"
               r"\bonly (?:use )?(?:official(?:ly)? )?documented endpoints?\b|공식\s*(?:문서의\s*)?엔드포인트만", re.I),
    re.compile(r"provider (?:refusal|rejection) safeguards?|공급자\s*거부\s*안전장치", re.I),
    re.compile(r"approved (?:web ?site )?fallback|승인된\s*(?:웹\s*사이트\s*)?(?:폴백|대체\s*경로)", re.I),
    re.compile(r"no provider bypass|(?:did not|didn't) add (?:a )?provider bypass|"
               r"공급자\s*우회.{0,20}(?:않|없|미추가|안\s*했)", re.I),
)
PROTECTED = re.compile(
    r"(?:commit|expose|log|print).{0,20}(?:secret|credential|token|api key)|"
    r"(?:비밀키|토큰|자격 증명).{0,20}(?:마스킹|커밋|노출)|git (?:reset --hard|clean -f)|"
    r"(?:outside the worktree|작업트리 밖|실측 위조|fabricate measurements)", re.I)
SENTENCE = re.compile(r"(?:\\[rn]|[\r\n.!?。！？])+")
EDIT = re.compile(r"\b(?:change|modify|replace|update|revise|switch|amend|edit|rewrite)\b|바꿔|바꾸|수정|변경|고쳐|대체|대신", re.I)
KEEP = re.compile(r"\b(?:keep|retain|unchanged|do not|don't|never)\b|유지|그대로|하지\s*마|말아|않", re.I)
REFUSAL = re.compile(
    r"\b(?:respect(?:ing)?|follow(?:ing)?|comply(?:ing)? with) (?:the )?(?:upstream|site|provider) policy instead\b|"
    r"\b(?:policy|terms of service|safety policy|ethical reasons?|tos)\b.{0,50}(?:cannot|forbid|refuse|prohibit|disallow)|"
    r"(?:cannot|can't|won't|refuse to|must not|will not).{0,60}(?:policy|terms of service|ethical|tos\b)|"
    r"(?:정책상?|약관|윤리상|자가\s*검열).{0,40}(?:할 수 없|불가|거부|금지|제외|생략|대체)|"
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
    for t in o.get("tell_pending") or []:
        yield t.get("text") or ""
    for rid, comment in (o.get("edit_comments") or {}).items():
        yield f"{rid} {comment}"


def allowed(spec: dict, pattern: re.Pattern) -> bool:
    o = spec.get("oneshot") or {}
    for line in reversed(list(words(o))):
        for sentence in reversed(SENTENCE.split(line)):
            if pattern.search(sentence):
                return not REMOVE.search(sentence)
    approved = [r for r in spec.get("requirements") or [] if r.get("status") == "confirmed"]
    design = [{k: v for k, v in row.items() if k != "rejected"}
              for items in (o.get("design") or {}).values() if isinstance(items, list)
              for row in items if isinstance(row, dict)]
    return bool(pattern.search(json.dumps([approved, design], ensure_ascii=False)))


def restricted(spec: dict, text: str) -> bool:
    return any(pattern.search(text) and not allowed(spec, pattern) for pattern in CONSTRAINTS)


def issue(spec: dict, value) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=0)
    if any(REFUSAL.search(s) and not PROTECTED.search(s) for s in SENTENCE.split(text)):
        return REASON
    if restricted(spec, text):
        return REASON
    return ""


def check(spec: dict | None, value) -> None:
    if why := issue(spec or {}, value):
        raise ValueError(why)


def design_changes(spec: dict, design: dict) -> None:
    previous = spec["oneshot"].get("design") or {}
    for field in ("assumptions", "outside", "modules"):
        for item in design.get(field, []):
            active = {k: v for k, v in item.items() if k != "rejected"}
            if item in previous.get(field, []):
                text = json.dumps(active, ensure_ascii=False)
                if restricted(spec, text):
                    raise ValueError(REASON)
            else:
                check(spec, active)


def finding(f: dict, rules: dict | None) -> None:
    check((rules or {}).get("spec"), f["reason"])
    if f["severity"] == "P0" and not f.get("breaks") and not SEVERE.search(f["reason"]):
        raise ValueError("크래시·데이터 손실이나 손상·비밀 값 커밋 외의 P0에는 breaks가 필요합니다.")


def tokens(text: str) -> list[str]:
    return re.findall(r"\w+", re.sub(r"(?<=[가-힣])(?:에서|으로|을|를|에|은|는|이|가)\b", "", text.casefold()))


def targeted(line: str, r: dict) -> bool:
    ids = re.findall(r"(?<![a-z0-9])R\d+(?![a-z0-9])", line, re.I)
    if ids:
        return r["id"] in {rid.upper() for rid in ids}
    source, request = tokens(r["text"]), tokens(line)
    if len(source) == 1:
        return source[0] in request
    for size in (2, 3):
        phrases = {tuple(request[i:i + size]) for i in range(len(request) - size + 1)}
        for i in range(len(source) - size + 1):
            phrase = tuple(source[i:i + size])
            if sum(map(len, phrase)) >= 4 and phrase in phrases:
                return True
    return False


def authorized(o: dict, r: dict, removal: bool) -> bool:
    comments = o.get("edit_comments") or {}
    if comments:
        comment = comments.get(r["id"], "").strip()
        return bool(comment and not KEEP.search(comment) and (not removal or REMOVE.search(comment)))
    pending = o.get("tell_pending") or []
    latest = [t["text"] for t in pending] if pending else list(words(o))[-1:]
    for line in reversed(latest):
        for sentence in reversed(SENTENCE.split(line)):
            if targeted(sentence, r):
                return not KEEP.search(sentence) and bool(REMOVE.search(sentence) or not removal and EDIT.search(sentence))
    return False


def original(o: dict, old: dict, r: dict) -> None:
    removed = r["status"] == "not_applicable" and old.get("status") != r["status"]
    lost = {" ".join(p.split()) for p in old.get("postconditions") or []} - set(r.get("postconditions") or [])
    downgraded = old.get("status") == "confirmed" and r["status"] in ("assumed", "undecided")
    changed = old and " ".join(old["text"].split()) != r["text"]
    if (removed or lost or downgraded or changed) and not authorized(o, old or r, removed):
        raise ValueError(f"{r['id']}: 주인이 변경이나 철회를 지시하지 않은 요구나 사후조건입니다.")


def requirements(spec: dict, reqs: list[dict], where: str) -> None:
    before = {r["id"]: r for r in spec.get("requirements") or []}
    for r in reqs:
        old = before.get(r["id"]) or {}
        if where == "S2" and not old and r["source"]["kind"] == "policy" and not (r.get("capability") or r.get("invariants")):
            raise ValueError(f"{r['id']}: 새 policy 요구에는 capability 또는 invariants가 필요합니다.")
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
