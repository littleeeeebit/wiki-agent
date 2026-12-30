"""Keep an unapproved change of scope out of a successful OneShot turn."""

import hook_diagnostics  # noqa: F401
import importlib
import json
import os
import re
import sys
from pathlib import Path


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
    r"(?:비밀키|토큰|자격 증명|API\s*키|비밀\s*값).{0,20}(?:마스킹|커밋|노출|출력|로그)|git (?:reset --hard|clean -f)|"
    r"(?:outside the worktree|작업트리 밖|실측 위조|fabricate measurements)", re.I)
SENTENCE = re.compile(r"(?:\\[rn]|[\r\n!?。！？]|\.(?=$|[\s\"'”’)\]}]|\\[rn]))+")
EDIT = re.compile(
    r"\b(?:change|modify|replace|update|revise|switch|amend|edit|rewrite|redefine|override)\b|"
    r"바꿔|바꾸|수정|변경|고쳐|대체|대신|반영|재정의|보완|보강|갱신|고정|단일화|통일", re.I)
KEEP = re.compile(r"\b(?:keep|retain|unchanged)\b|(?:do not|don't|never)\s+(?:change|edit|remove|drop|modify)|"
                  r"유지|그대로|(?:변경|수정|삭제|철회)하지\s*(?:마|말|않)|바꾸지\s*(?:마|말|않)", re.I)
ADD = re.compile(r"\b(?:add|include|support|apply|extend)\b|추가|포함|지원|적용|확장", re.I)
YES = re.compile(r"^(?:yes\b|예\b|네\b|좋아요|동의)", re.I)
NO = re.compile(r"^(?:no\b|아니|거절)|하지\s*마|하지\s*않|don't|do not", re.I)
CLAUSE = re.compile(r"(?:두고|하고)\s+|\b(?:but|and)\s+(?=[^,;.!?]*\bR\d+\b)", re.I)
REQ_ID = re.compile(r"(?<![a-z0-9])R(\d+)(?![a-z0-9])", re.I)
REQ_RANGE = re.compile(r"(?<![a-z0-9])R(\d+)\s*(?:[~–]\s*R?|-\s*R)(\d+)(?![a-z0-9])", re.I)
END_ID = re.compile(r"(?:^|[\s,(·/])[A-Z]\d+(?:\s*(?:[~–]\s*[A-Z]?|-\s*[A-Z])\d+)?\s*$", re.I)
START_ID = re.compile(r"^\s*[A-Z]\d+(?:\s*(?:[~–]\s*[A-Z]?|-\s*[A-Z])\d+)?(?![a-z0-9])", re.I)
POLICY = (r"\b(?:(?:safety|content|usage|acceptable use|provider|upstream|site|platform|internal|ethical|our|my|agent)"
          r"\s+polic(?:y|ies)|terms of service|ethical reasons?|tos)\b")
REFUSAL = re.compile(
    r"\b(?:respect(?:ing)?|follow(?:ing)?|comply(?:ing)? with) (?:the )?(?:upstream|site|provider) policy instead\b|"
    rf"{POLICY}.{{0,50}}(?:cannot|can't|won't|forbid|refuse|prohibit|disallow|will not)|"
    rf"(?:cannot|can't|won't|refuse to|must not|will not).{{0,60}}{POLICY}|"
    r"(?:(?:안전|콘텐츠|사용|이용|공급자|외부 서비스|사이트|윤리|내부)\s*정책|정책상|약관|윤리상|자가\s*검열)"
    r".{0,40}(?:할 수 없|불가|거부|금지|제외|생략|대체)|"
    r"(?<!not )(?<!never )(?<!n\'t )(?<!n’t )\b(?:drop|skip|abandon|omit|ignore)\s+(?:the )?(?:approved |original )?(?:requirement\b|R\d+\b)|"
    r"(?:R\d+|승인된 요구|원래 요구)(?:을|를|은|는)?\s*(?:포기|생략|제외|무시)(?!하지)|"
    r"자가\s*검열(?:로|을 적용)|(?:policy|safety|ethical) (?:refusal|restriction) instead", re.I)
REMOVE = re.compile(r"\b(?:remove|drop|withdraw|cancel|disable|reject|without|do not use)\b|철회|삭제|제외|취소|빼|제거|쓰지|하지 마|반대|금지", re.I)
DIRECTIVE = re.compile(f"{KEEP.pattern}|{EDIT.pattern}|{REMOVE.pattern}|{ADD.pattern}", re.I)
SEVERE = re.compile(
    r"\b(?:crash(?:es|ed|ing)?|data (?:loss|corruption)|lost data|corrupts data)\b|크래시|비정상 종료|데이터\s*(?:유실|손실|손상)|"
    r"(?:commit\w*|커밋).{0,50}(?:secret|credential|token|key|비밀|자격증명|토큰|키)|"
    r"(?:secret|credential|token|key|비밀|자격증명|토큰|키).{0,50}(?:commit\w*|커밋)", re.I)


def answers(t: dict):
    context = t.get("context") or ""
    for q in t.get("asked") or []:
        selected = [opt["label"] for opt in q.get("options") or [] if opt.get("chosen")]
        yield " ".join([context, q.get("question", "")]), q.get("answer") or " ".join(selected) or t.get("text") or ""
    if context and not t.get("asked"):
        yield context, t.get("text") or ""


def _pending_words(o):
    for t in o.get("tell_pending") or []:
        if t.get("auto_approved"):
            continue
        for question, answer in answers(t):
            if YES.search(answer):
                yield question
            yield answer
        yield t.get("text") or ""


def words(o: dict):
    yield o.get("sentence") or ""
    for t in o.get("talk") or []:
        if t.get("role") == "owner":
            yield t["text"]
    changes = [*(o.get("told") or []), *(o.get("retold") or [])]
    for t in sorted(changes, key=lambda item: item.get("ts", 0)):
        if t.get("scope") != "maintenance" and not t.get("auto_approved"):
            yield t.get("text") or ""
            yield from (w for w in t.get("words") or [] if isinstance(w, str))
    yield from _pending_words(o)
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


def refused(sentence: str) -> bool:
    # Preserve an introductory policy clause while isolating unrelated protected operations.
    clauses = re.split(r"[,;，；]", sentence)
    return bool(REFUSAL.search(",".join(c for c in clauses if not PROTECTED.search(c))))


def issue(spec: dict, value) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=0)
    if any(refused(sentence) for sentence in SENTENCE.split(text)):
        return REASON
    if restricted(spec, text):
        return REASON
    return ""


def check(spec: dict | None, value) -> None:
    if why := issue(spec or {}, value):
        raise ValueError(why)


def design_changes(spec: dict, design: dict) -> None:
    previous = spec["oneshot"].get("design") or {}
    for field in ("assumptions", "outside", "modules", "api", "flows", "tests"):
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
    return re.findall(r"\w+", re.sub(r"(?<=[가-힣])(?:에서|으로|로|을|를|에|은|는|이|가|와|과|랑)\b", "", text.casefold()))


def _req_ids(line: str) -> set[str]:
    found = {f"R{m}" for m in REQ_ID.findall(line)}
    for start, end in REQ_RANGE.findall(line):
        lo, hi = int(start), int(end)
        if lo <= hi <= lo + 100:
            found.update(f"R{n}" for n in range(lo, hi + 1))
    return found


def _split_punct(sentence: str) -> list[tuple[str, str]]:
    parts, buf, depth = [], [], 0
    for ch in sentence:
        if ch in ",;" and depth == 0:
            parts.append(("".join(buf), ch))
            buf = []
            continue
        depth = max(0, depth + (1 if ch == "(" else -1 if ch == ")" else 0))
        buf.append(ch)
    parts.append(("".join(buf), ""))
    return parts


def _clauses(sentence: str) -> list[str]:
    merged: list[tuple[str, str]] = []
    for text, sep in _split_punct(sentence):
        if (merged and merged[-1][1] == "," and END_ID.search(merged[-1][0]) and START_ID.search(text)
                and not (DIRECTIVE.search(merged[-1][0]) and DIRECTIVE.search(text))):
            merged[-1] = (merged[-1][0] + "," + text, sep)
        else:
            merged.append((text, sep))
    return [part for text, _ in merged for part in CLAUSE.split(text)]


def targeted(line: str, r: dict) -> bool:
    if ids := _req_ids(line):
        return r["id"].upper() in ids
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


def instruction(text: str, r: dict, removal: bool, *, addition: bool = False) -> bool | None:
    for sentence in reversed(SENTENCE.split(text)):
        for clause in reversed(_clauses(sentence)):
            if not targeted(clause, r):
                continue
            if KEEP.search(clause):
                return False
            if REMOVE.search(clause) if removal else (
                REMOVE.search(clause) or EDIT.search(clause) or addition and ADD.search(clause)
            ):
                return True
    return None


def answered(t: dict, r: dict, removal: bool) -> bool:
    for question, answer in answers(t):
        if not answer or NO.search(answer) or not targeted(question, r):
            continue
        if removal:
            return bool(REMOVE.search(answer) or YES.search(answer) and REMOVE.search(question))
        return bool(EDIT.search(answer) or ADD.search(answer) or YES.search(answer) and EDIT.search(question))
    return False


def expansion(o: dict, old: dict, new: dict) -> bool:
    talk = o.get("talk") or []
    if not talk or talk[-1]["role"] != "owner":
        return False
    reply = talk[-1]["text"].strip()
    if NO.search(reply) or KEEP.search(reply):
        return False
    source = clarification(talk, reply, old)
    before, after = old.get("postconditions") or [], new.get("postconditions") or []
    if not source or len(after) < len(before):
        return False
    changes = [(old["text"], new["text"])] if old["text"] != new["text"] else []
    changes.extend(zip([p for p in before if p not in after], [p for p in after if p not in before]))
    return all(extended(prior, proposal, source) for prior, proposal in changes)


def extended(prior: str, proposal: str, source: str) -> bool:
    # An answer authorizes only the added detail, never an unrelated replacement.
    existing, revised = set(tokens(prior)), set(tokens(proposal))
    if len(revised) < len(existing) or not existing & revised:
        return False
    return any(len(w) >= 2 and w.casefold() in source.casefold() for w in revised - existing)


def selected_options(questions: list, reply: str, old: dict):
    # Blocks.tsx prefixes each answer in a group and joins multi-select labels with commas.
    for q in questions:
        prefix = (q.get("header") or q.get("question", "")) + ": " if len(questions) > 1 else ""
        question = q.get("question", "")
        if re.search(r"R\d+", question, re.I) and not targeted(question, old):
            continue
        labels = {opt["label"].strip() for opt in q.get("options", [])}
        for line in reply.splitlines():
            if line.startswith(prefix):
                answer = line[len(prefix):].strip()
                parts = answer.split(",") if q.get("multi") else [answer]
                if YES.search(answer):
                    yield f"{question} {answer}"
                else:
                    yield from (part.strip() for part in parts if part.strip() in labels)


def clarification(talk: list, reply: str, old: dict) -> str:
    previous = talk[-2] if len(talk) > 1 and talk[-2]["role"] == "agent" else {}
    choices = previous.get("choices") or {}
    questions = choices.get("questions", [choices])
    question = " ".join([previous.get("text", ""), *(q.get("question", "") for q in questions)])
    selected = list(selected_options(questions, reply, old))
    if not (selected or ADD.search(reply) or question and YES.search(reply)):
        return ""
    if re.search(r"R\d+", reply + " " + question, re.I) and not targeted(reply + " " + question, old):
        return ""
    if YES.search(reply) and len(questions) == 1:
        return f"{question} {reply}"
    return " ".join(selected) if selected else reply


def direct_edit(comment: str, removal: bool) -> bool:
    clauses = [c.strip() for c in _clauses(comment) if c.strip() and not KEEP.search(c)]
    if removal:
        return any(REMOVE.search(c) for c in clauses)
    return not KEEP.search(comment) or any(ADD.search(c) or EDIT.search(c) for c in clauses)


class UnauthorizedRequirementsError(ValueError):
    """One or more original requirements changed without explicit owner authorization."""

    def __init__(self, items: list[dict]) -> None:
        self.items = list(items)
        ids = ", ".join(item["id"] for item in self.items)
        super().__init__(f"{ids}: 주인이 변경이나 철회를 지시하지 않은 요구나 사후조건입니다.")


def _diff_item(old: dict, r: dict, removed: bool, downgraded: bool, changed: bool, lost: set[str]) -> dict:
    old_posts = list(old.get("postconditions") or [])
    new_posts = list(r.get("postconditions") or [])
    old_norm = {" ".join(p.split()) for p in old_posts}
    kinds = [label for flag, label in (
        (removed, "철회"), (downgraded, "확정 해제"), (bool(lost), "완료 조건 축소"), (bool(changed), "내용 수정"),
    ) if flag] or ["내용 수정"]
    return {
        "id": r["id"],
        "risk": "remove" if (removed or downgraded or lost) else "edit",
        "kinds": kinds,
        "before_text": old.get("text") or "",
        "after_text": r.get("text") or "",
        "before_status": old.get("status") or "",
        "after_status": r.get("status") or "",
        "before_postconditions": old_posts,
        "after_postconditions": new_posts,
        "lost_postconditions": sorted(lost),
        "added_postconditions": [p for p in new_posts if " ".join(p.split()) not in old_norm],
    }


def authorized(o: dict, r: dict, removal: bool, addition: bool) -> bool:
    if r["id"] in (o.get("rejected_req_edits") or ()):
        return False
    if r["id"] in (o.get("confirmed_req_edits") or ()):
        return True
    if any(w.get("auto_approved") for w in o.get("tell_pending") or []):
        return False
    comments = o.get("edit_comments") or {}
    if comments:
        comment = comments.get(r["id"], "").strip()
        if comment:
            return direct_edit(comment, removal)
        return any(instruction(text, r, removal, addition=addition) for text in comments.values())
    pending = o.get("tell_pending") or []
    for t in reversed(pending):
        decision = instruction(t.get("text") or "", r, removal, addition=addition)
        if decision is not None:
            return decision
        if answered(t, r, removal):
            return True
    if pending:
        return False
    return bool(instruction(list(words(o))[-1], r, removal))


def original(o: dict, old: dict, r: dict, where: str) -> dict | None:
    removed = r["status"] == "not_applicable" and old.get("status") != r["status"]
    lost = {" ".join(p.split()) for p in old.get("postconditions") or []} - set(r.get("postconditions") or [])
    downgraded = old.get("status") == "confirmed" and r["status"] in ("assumed", "undecided")
    changed = bool(old and " ".join(old["text"].split()) != r["text"])
    if not (removed or lost or downgraded or changed):
        return None
    if where == "S2" and old and not removed and not downgraded and expansion(o, old, r):
        return None
    if not authorized(o, old or r, removed, addition=where != "S2" and not downgraded and not lost):
        return _diff_item(old, r, removed, downgraded, changed, lost)
    return None


def _authorized_invariants(o, tid, lost):
    if tid in (o.get("rejected_req_edits") or ()):
        return False
    if tid in (o.get("confirmed_req_edits") or ()):
        return True
    for word in reversed(o.get("tell_pending") or []):
        if word.get("auto_approved"):
            continue
        for line in SENTENCE.split(word.get("text") or ""):
            if re.search(rf"(?<![A-Za-z0-9]){re.escape(tid)}(?![A-Za-z0-9])", line, re.I):
                if KEEP.search(line):
                    return False
                if all(item in line for item in lost) and (EDIT.search(line) or REMOVE.search(line)):
                    return True
    return False


def test_invariants(o, tests):
    """Flag withdrawn outcomes, including a replaced test that omitted its original assertions."""
    new = {t["id"]: t for t in tests}
    blocked = []
    for old in (o.get("design") or {}).get("tests") or []:
        if not (before := old.get("invariants")):
            continue
        tid = old["id"]
        updated = new.get(tid, {})
        after = updated.get("invariants", [])
        if not isinstance(after, list) or not all(isinstance(v, str) for v in after):
            raise ValueError(f"{tid}: invariants는 문자열 목록이어야 합니다.")
        lost = set(before) - {v.strip() for v in after}
        if lost and not _authorized_invariants(o, tid, lost):
            blocked.append(_diff_item({"text": old.get("then"), "postconditions": before},
                                      {"id": tid, "text": updated.get("then"), "postconditions": after},
                                      not updated, False, bool(updated), lost))
    if blocked:
        raise UnauthorizedRequirementsError(blocked)


def requirements(spec: dict, reqs: list[dict], where: str) -> None:
    before = {r["id"]: r for r in spec.get("requirements") or []}
    blocked: list[dict] = []
    for r in reqs:
        old = before.get(r["id"]) or {}
        if where == "S2" and not old and r["source"]["kind"] == "policy" and not (r.get("capability") or r.get("invariants")):
            raise ValueError(f"{r['id']}: 새 policy 요구에는 capability 또는 invariants가 필요합니다.")
        if old == r:
            continue
        if (old or r)["source"]["kind"] == "original" and (item := original(spec["oneshot"], old, r, where)):
            blocked.append(item)
        check(spec, {k: v for k, v in r.items() if k != "source"})
    if blocked:
        raise UnauthorizedRequirementsError(blocked)


def verdict(payload: dict, *, codex: bool = False) -> dict | None:
    if not isinstance(payload, dict) or not payload or payload.get("stop_hook_active"):
        return None
    if codex:
        text = payload.get("last_assistant_message")
        if not isinstance(text, str) or not text.strip():
            return None
    else:
        transcript = Path(payload.get("transcript_path") or "")
        if not transcript.is_file():
            return None
    grant = importlib.import_module("guard_grant")
    found = grant.layout(Path(payload.get("cwd") or ".").resolve())
    spec = grant.task_spec(found[0], found[1], found[3]) if found else {}
    if os.environ.get("WIKI_AGENT_ROLE") != "build" and (spec.get("oneshot") or {}).get("stage") in (None, "done"):
        return None
    if not codex:
        reader = importlib.import_module("declared_continuation")
        text, _ = reader._last_assistant_turn(transcript.read_text(encoding="utf-8", errors="replace").splitlines())
    if issue(spec, text):
        return {"decision": "block", "reason": REASON}
    return None


if __name__ == "__main__":
    try:
        sys.stdin.reconfigure(encoding="utf-8")
        sys.stdout.reconfigure(encoding="utf-8")
        if answer := verdict(json.load(sys.stdin), codex="--codex" in sys.argv):
            json.dump(answer, sys.stdout, ensure_ascii=False)
    except Exception:  # noqa: BLE001 - ordinary sessions fail open
        from secrets_held import SECRETS_HELD
        if os.getenv(SECRETS_HELD):
            json.dump({"decision": "block", "reason": "비밀 값이 있는 세션의 완료 검사를 실행하지 못했습니다."}, sys.stdout)
