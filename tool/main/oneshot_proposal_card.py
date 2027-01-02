"""Owner choices when contract corrections need a product decision."""

import hashlib
import json
import threading
import time

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from common import errorlog
from . import oneshot, oneshot_build as build, oneshot_confirm as confirm, oneshot_convergence as convergence
from . import oneshot_proposal_arbiter as arbiter, oneshot_spec, oneshot_stuck as stuck, oneshot_tell as tell
from .oneshot_profile import charged

router = APIRouter()
ACTIVE: set[tuple[str, str]] = set()
PROMPT = oneshot.ROOT / "tool/prompts/oneshot-proposal-card.md"
FIELDS = {"title": 80, "problem_plain": 400, "evidence_plain": 220}
OPTION = {"label": 80, "summary": 240, "tradeoff": 240}
PROBLEMS = {
    "arbiter_unavailable": "제안한 방법이 기존 기준을 지킬 수 있는지 독립적으로 확인하지 못했습니다.",
    "budget_exhausted": "앞서 방법을 바꿔 시도했지만 문제가 남아 있습니다. 다음 시도에는 선택이 필요합니다.",
    "repin_critic_blocked": "바꾼 검사로도 기존 기준을 확인할 수 있는지 검증하지 못해 이전 검사 기준을 유지했습니다.",
    "tradeoff": "제안한 변경이 사용 결과에 영향을 줄 수 있습니다. 어떤 기준을 우선할지 선택해 주세요.",
}


class ProposalDecision(BaseModel):
    ts: float
    card_id: str
    option_id: str
    note: str = ""


def _plain(text, fallback, limit):
    text = confirm.clean_plain(text or "")[:limit].strip()
    if not text or any(p.search(text) for p in confirm.BANNED.values()):
        return fallback
    return text


def _options(spec, value, decision):
    raw = decision.get("options")
    if not raw:
        raw = [{"label": "현재 제안대로 수정 적용", "summary": "제안한 변경을 반영하고 다시 검사합니다.",
                "tradeoff": "변경 내용에 따라 기존 사용 방식이나 결과가 달라질 수 있습니다.",
                "action_scope": value.get("scope", "design"), "instruction": stuck.proposal_instruction(spec, value)},
               {"label": "기존 기준 유지하고 다른 구현 방법 재시도", "summary": "승인한 기준을 그대로 지키며 다른 방법을 찾습니다.",
                "tradeoff": "시간이 더 들고 같은 문제가 남을 수 있습니다.",
                "action_scope": "keep_strict", "instruction": "승인한 모든 기준을 유지하고 다른 방법으로 구현하세요."}]
    result = []
    for i, row in enumerate(raw, 1):
        item = {"id": f"opt_{i}", "action_scope": row["action_scope"], "instruction": row["instruction"],
                "recommended": row.get("recommended") is True}
        defaults = {"label": f"선택지 {i}", "summary": "선택한 방향으로 다시 시도합니다.",
                    "tradeoff": "바뀐 결과를 다시 확인해야 합니다."}
        for key, limit in OPTION.items():
            item[key] = _plain(row[key], defaults[key], limit)
        result.append(item)
    return result


def build_card(spec, entry, blocked=""):
    answer = entry["answer"]
    value = answer["value"]
    decision = answer.get("arbiter") or {}
    code = "repin_critic_blocked" if blocked else decision.get("reason_code") or "tradeoff"
    check = entry.get("preflight") or {}
    failed = len(check.get("failed") or ())
    evidence = f"최근 검사에서 {failed}건이 기준을 충족하지 못했습니다." if failed else "기존 승인 기준을 유지하고 있습니다."
    identity = json.dumps([spec["repo"], spec["oneshot"].get("active_slice"), entry["ts"], code, value],
                          ensure_ascii=False, sort_keys=True).encode()
    details = {"raw_proposal": value, "preflight": check, "arbiter_note": decision.get("rationale", ""),
               "repin_critic": blocked}
    return {"card_id": hashlib.sha256(identity).hexdigest()[:16], "escalation_ts": entry["ts"],
            "scope": value.get("scope", "design"), "reason_code": code, "plain_status": "fallback",
            "title": "다음 작업 방향을 선택해 주세요", "evidence_plain": evidence,
            "problem_plain": _plain(decision.get("tradeoff_summary"), PROBLEMS[code], FIELDS["problem_plain"]),
            "options": _options(spec, value, {} if blocked else decision), "technical_details": details}


def _checked(data, card):
    confirm._validate_plain_fields(data, FIELDS)
    options = data["options"]
    if not isinstance(options, list) or [x["id"] for x in options] != [x["id"] for x in card["options"]]:
        raise ValueError("선택지가 바뀌었습니다.")
    for row in options:
        confirm._validate_plain_fields(row, OPTION)
    return {**{k: data[k].strip() for k in FIELDS},
            "options": [{**old, **{k: row[k].strip() for k in OPTION}} for old, row in zip(card["options"], options)]}


def _current(o, card):
    shown = o.get("proposal_card") or {}
    return ((o.get("stopped") or {}).get("reason") == "proposal_decision" and not o.get("working")
            and shown.get("card_id") == card["card_id"] and shown.get("plain_status") == "polishing")


def _polish(store, card):
    meta, polished = {"unsent": True}, None
    started = time.monotonic()
    codex = False
    try:
        if oneshot.runtime.stopping.is_set() or not _current(store.get(), card):
            return
        editor = confirm._editor_store(store, card["card_id"])
        codex = oneshot.codex_role("brief", editor)
        payload = {k: card[k] for k in (*FIELDS, "options", "reason_code")}
        text = json.dumps(payload, ensure_ascii=False)
        final, meta, codex = oneshot.ask(editor, "brief", PROMPT.read_text(encoding="utf-8"), text, None, (), "")
        block = oneshot.SCHEMA_BLOCK.fullmatch(final.strip())
        if not block or block[1] != "oneshot-proposal-card":
            raise ValueError("선택 카드 설명을 확인할 수 없습니다.")
        polished = _checked(json.loads(block[2]), card)
    except Exception as exc:
        meta = getattr(exc, "meta", None) or meta
        errorlog.record("proposal-polish", exc, repo=store.key)
    finally:
        with oneshot._lock:
            o = store.get()
            if _current(o, card):
                fields = {}
                if not meta.get("unsent"):
                    fields["spend"] = charged(o.get("spend"), "brief", codex, meta.get("cost_usd"),
                                              time.monotonic() - started, partial=bool(meta.get("cost_partial")), meta=meta)
                if oneshot.runtime.stopping.is_set():
                    polished = None
                store.put(proposal_card={**card, **(polished or {}),
                                         "plain_status": "ready" if polished else "fallback"}, **fields)


def schedule_polish(store, card):
    key = store.key, card["card_id"]
    with oneshot._lock:
        if key in ACTIVE or not _current(store.get(), card):
            return
        ACTIVE.add(key)

    def worker():
        try:
            _polish(store, card)
        finally:
            with oneshot._lock:
                ACTIVE.discard(key)

    try:
        threading.Thread(target=worker, daemon=True, name=f"proposal:{store.key}").start()
    except RuntimeError:
        with oneshot._lock:
            ACTIVE.discard(key)
            if _current(store.get(), card):
                store.put(proposal_card={**card, "plain_status": "fallback"})


def _blocked_entry(o, history):
    ctx = o["auto_repin_context"]
    ts = ctx.get("escalation_ts") or time.time()
    for entry in reversed(history):
        if entry.get("ts") == ts:
            return entry
    return {"ts": ts, "slice": o.get("active_slice") or "",
            "answer": {"kind": "auto_applied", "value": ctx["approved_proposal"]}}


def hold(spec, history, *, blocked=""):
    o = spec.get("oneshot") or {}
    if not o or o.get("stage") not in tell.OPEN:
        return False
    entry = _blocked_entry(o, history) if blocked else (history or [{}])[-1]
    answer = entry.get("answer") or {}
    if not blocked and (answer.get("kind") != "person" or answer.get("proposed") != "spec-update"
                        or not answer.get("arbiter") or entry.get("source") == "pin-check"
                        or answer["value"].get("scope") == "maintenance"):
        return False
    repo = spec["repo"]
    with oneshot._lock:
        current = oneshot_spec.spec_of(repo)
        card = build_card(current, entry, blocked)
        if not blocked and any(len(opt["instruction"]) > stuck.MAX_PROPOSAL for opt in card["options"]):
            return False  # The held proposal needs the editor before the owner can apply it.
        records = list(current.get("escalations") or [])
        if not any(x.get("ts") == entry["ts"] for x in records):
            records.append({**entry, "slice": o.get("active_slice") or ""})
        if not oneshot.runtime.stopping.is_set():
            card["plain_status"] = "polishing"
        stop = {"reason": "proposal_decision", "state": o["stage"], "reason_code": card["reason_code"],
                "detail": "다음 작업 방향을 선택해 주세요."}
        oneshot_spec.saved(repo, escalations=records, oneshot={"proposal_card": card, "working": None, "stopped": stop})
        if card["plain_status"] == "polishing":
            schedule_polish(oneshot_spec.store(repo), card)
    return True


def _choice(card, body):
    note = body.note.strip()
    if len(note) > tell.MAX_TELL or (body.option_id == "custom" and not note):
        raise HTTPException(400, f"직접 적는 내용은 1~{tell.MAX_TELL}자로 입력해 주세요.")
    if body.option_id == "custom":
        return "design", note, "직접 방향 적기"
    item = next((row for row in card["options"] if row["id"] == body.option_id), None)
    if not item:
        raise HTTPException(400, "화면에 있는 선택지를 골라 주세요.")
    text = item["instruction"].strip()
    if not text or len(text) > stuck.MAX_PROPOSAL:
        raise HTTPException(400, "적용할 내용을 직접 적어 주세요.")
    return ("design" if note else item["action_scope"]), (text + "\n\n" + note).strip(), item["label"]


def _binding(spec, value):
    try:
        return stuck.timing_binding(spec, value)
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(409, "고정된 검사와 회차를 다시 확인해 주세요.") from exc


def _strict(spec, value, instruction):
    repo, o = spec["repo"], spec["oneshot"]
    state = build.rejected_pin(o, value, "Owner kept the approved criteria.", {})
    text = "승인한 모든 기준을 유지하고 실패한 방법을 반복하지 마세요.\n" + instruction
    oneshot_spec.saved(repo, oneshot={"stage": "build", "working": "build", "fix": None, "rrsi": state,
                                      "fixture_from": None, "fixture_work": None, "retell_to": None, "attempts": 0,
                                      "told": [*(o.get("told") or []), tell.with_slice(o, {
                                          "ts": time.time(), "stage": "build", "text": text, "into_turn": True})]})
    build.send(repo, "build", text)
    return oneshot_spec.view(oneshot_spec.spec_of(repo))


@router.post("/api/oneshot/spec/{repo}/proposal/decide")
@oneshot_spec.on_displayed_lane
def decide(repo: str, body: ProposalDecision) -> dict:
    with oneshot._lock:
        spec = oneshot_spec.spec_of(repo)
        o = spec["oneshot"]
        card = o.get("proposal_card") or {}
        if ((o.get("stopped") or {}).get("reason") != "proposal_decision" or o.get("working")
                or card.get("card_id") != body.card_id or card.get("escalation_ts") != body.ts):
            raise HTTPException(409, "화면의 선택 카드가 최신 상태가 아닙니다. 새로 고친 뒤 다시 선택해 주세요.")
        scope, text, label = _choice(stuck.card_view(spec, card), body)
        value = card["technical_details"]["raw_proposal"]
        suffix, binding = _binding(spec, value) if scope == "timing" else ("", None)
        choice = {"card_id": body.card_id, "option_id": body.option_id, "label": label,
                  "note": body.note.strip(), "ts": time.time()}
        history = [{**entry, "owner_decision": choice} if entry.get("ts") == body.ts else entry
                   for entry in spec.get("escalations") or []]
        oneshot_spec.saved(repo, escalations=history, oneshot={"proposal_card": None, "stopped": None,
                            "co_evolution_budget": None, "auto_repin_context": None, **convergence.reset_budget()})
        if scope == "keep_strict":
            return _strict(spec, value, text)
        return tell.take(repo, text + suffix, contract=scope != "plan", fixtures_only=scope == "fixtures",
                         plan_only=scope == "plan", binding=binding, decision=True)


def timeline(spec):
    lane = spec["oneshot"].get("active_slice") or ""
    rows = []
    for entry in reversed(spec.get("escalations") or []):
        answer = entry.get("answer") or {}
        if answer.get("kind") != "auto_applied" or (entry.get("slice") or "") != lane:
            continue
        value = answer["value"]
        targets = [change["id"] for change in value["changes"]]
        rows.append({"ts": entry["ts"], "scope": value.get("scope", "design"), "targets": targets,
                     "summary": (answer.get("arbiter") or {}).get("rationale", value.get("reason", ""))[:400]})
        if len(rows) == 5:
            break
    return {"auto_co_evolutions": rows}


arbiter.OWNER_HANDLERS.append(hold)
oneshot_spec.VIEWS.append(timeline)
