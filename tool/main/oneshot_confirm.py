"""Plain-Korean requirement change confirmation cards for unauthorized original-requirement edits.

When `requirement_fidelity.requirements` raises `UnauthorizedRequirementsError`, this leaf module:
1. Saves a readable `req_confirm` card with deterministic jargon-free fallback text and stops with
   `confirm_requirements` (so generic `[재개]` cannot silently strip owner-intended changes).
2. Polishes every flagged item in the background via the `brief` role using `tool/prompts/oneshot-confirm.md`
   so non-programmers see everyday Korean explanations instead of function names or file paths.
3. Accepts per-item approvals/rejections on `POST /api/oneshot/spec/{repo}/confirm-requirements`, stores a
   turn-hash-scoped `req_confirm_grant`, and either replays the saved answer with zero model calls (when all
   flagged items are approved) or builds a targeted `Fix` restoring only rejected items.
"""

from __future__ import annotations

import json
import re
import threading
import time

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

import requirement_fidelity as fidelity
from common import errorlog, masked

from . import oneshot, oneshot_convergence, oneshot_spec, oneshot_tell
from .oneshot_profile import charged

router = APIRouter()
PROMPT = oneshot.ROOT / "tool/prompts/oneshot-confirm.md"
ACTIVE: set[tuple[str, str]] = set()
LIMITS = {
    "title": 60,
    "change_summary": 160,
    "before_plain": 280,
    "after_plain": 280,
    "postconditions_note": 220,
}
BANNED = {
    "코드 표기(`)": re.compile(r"`"),
    "snake_case 식별자": re.compile(r"[A-Za-z0-9]*_[A-Za-z0-9_]+"),
    "camelCase 식별자": re.compile(r"(?<![A-Za-z0-9])[a-z][a-z0-9]*[A-Z][A-Za-z0-9]*"),
    "CLI 옵션": re.compile(r"(?<!\w)--[A-Za-z][A-Za-z0-9-]*"),
    "파일 확장자": re.compile(
        r"\.(?:py|rs|ts|tsx|js|mjs|json|yaml|yml|toml|md|wav|mp4|png|jpg|safetensors|pt|exe|bat|cmd|onnx|gguf|ckpt|bin|pth|npz)(?![a-z0-9])",
        re.I,
    ),
    "HTTP/API 경로": re.compile(r"\b(?:GET|POST|PUT|PATCH|DELETE)\s+/|/api/\S+"),
}
PAREN_CODE = re.compile(r"\([^()]*?(?:`|[A-Za-z]+_[A-Za-z0-9_]+|--[A-Za-z]|/api/|\.(?:py|rs|ts|tsx|js|mjs|json|yaml|yml|toml|md|wav|mp4|png|jpg|safetensors|pt))[^()]*?\)")
BACKTICKS = re.compile(r"`([^`]*)`")
SPACES = re.compile(r"\s{2,}")


class ConfirmRequirements(BaseModel):
    asked: str
    approved_ids: list[str]


def clean_plain(text: str) -> str:
    """Deterministic cleanup so fallback copy stays readable even before or without AI polishing."""

    out = PAREN_CODE.sub("", text or "")
    out = BACKTICKS.sub(r"\1", out)
    for pattern in BANNED.values():
        out = pattern.sub("", out)
    out = re.sub(r"\s+([.,·])", r"\1", out)
    return SPACES.sub(" ", out).strip()


def _shorten(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _fallback_summary(item: dict) -> str:
    kinds = " · ".join(item.get("kinds") or ["내용 수정"])
    lost = len(item.get("lost_postconditions") or [])
    added = len(item.get("added_postconditions") or [])
    parts = [kinds]
    if lost:
        parts.append(f"기존 완료 조건 {lost}건 축소")
    if added:
        parts.append(f"새 완료 조건 {added}건 추가")
    return _shorten(" · ".join(parts), LIMITS["change_summary"])


def _fallback_postconditions_note(item: dict) -> str:
    lost = len(item.get("lost_postconditions") or [])
    added = len(item.get("added_postconditions") or [])
    if not lost and not added:
        return ""
    notes = []
    if lost:
        notes.append(f"기존 완료 기준 {lost}건이 빠지거나 달라집니다.")
    if added:
        notes.append(f"새 완료 기준 {added}건이 추가됩니다.")
    return _shorten(" ".join(notes), LIMITS["postconditions_note"])


def fallback_item(item: dict) -> dict:
    before_clean = clean_plain(item.get("before_text") or "")
    after_clean = clean_plain(item.get("after_text") or "")
    title_src = re.split(r"[,.(]", before_clean or after_clean, maxsplit=1)[0].strip()
    return {
        **item,
        "title": _shorten(title_src or f"{item['id']} 요구사항", LIMITS["title"]),
        "change_summary": _fallback_summary(item),
        "before_plain": _shorten(before_clean or "기존 설명이 비어 있습니다.", LIMITS["before_plain"]),
        "after_plain": _shorten(after_clean or "변경 설명이 비어 있습니다.", LIMITS["after_plain"]),
        "postconditions_note": _fallback_postconditions_note(item),
    }


def build_confirm_state(asked: str, role: str, name: str, saved_path: str, raw_reason: str,
                        items: list[dict], plain_status: str = "polishing") -> dict:
    return {
        "asked": asked,
        "role": role,
        "blocks": [b.strip() for b in name.split(",") if b.strip()],
        "saved_path": saved_path,
        "raw_reason": raw_reason,
        "plain_status": plain_status,
        "items": [fallback_item(item) for item in items],
    }


def _validate_plain_fields(entry: dict, limits=LIMITS) -> None:
    eid = entry.get("id", "card")
    for key, limit in limits.items():
        val = entry.get(key, "" if key == "postconditions_note" else None)
        if not isinstance(val, str):
            raise ValueError(f"{eid}.{key}: 문자열이어야 합니다.")
        if key != "postconditions_note" and not val.strip():
            raise ValueError(f"{eid}.{key}: 비어 있습니다.")
        if len(val) > limit:
            raise ValueError(f"{eid}.{key}: {limit}자 이내로 줄여 주세요.")
        if hits := [label for label, pat in BANNED.items() if pat.search(val)]:
            raise ValueError(f"{eid}.{key}: 금지된 코드 표기가 있습니다 ({', '.join(hits)}).")


def checked_plain(value, expected_ids: list[str]) -> dict[str, dict]:
    if not isinstance(value, dict) or not isinstance(value.get("items"), list):
        raise ValueError("`oneshot-confirm`은 `items` 배열을 가진 객체여야 합니다.")
    parsed: dict[str, dict] = {}
    for raw in value["items"]:
        if not isinstance(raw, dict) or not isinstance(raw.get("id"), str):
            raise ValueError("각 항목에는 문자열 `id`가 필요합니다.")
        rid = raw["id"]
        if rid in parsed:
            raise ValueError(f"중복된 항목이 있습니다: {rid}")
        _validate_plain_fields(raw)
        parsed[rid] = {k: (raw.get(k) or "").strip() for k in LIMITS}
    expected = set(expected_ids)
    if missing := sorted(expected - set(parsed)):
        raise ValueError(f"빠진 항목이 있습니다: {', '.join(missing)}")
    if extra := sorted(set(parsed) - expected):
        raise ValueError(f"요청하지 않은 항목이 있습니다: {', '.join(extra)}")
    return parsed


def _nonempty_tail(values) -> list[str]:
    return [v for v in values if isinstance(v, str) and v][-4:]


def _recent_owner_words(o: dict) -> list[str]:
    if pending := _nonempty_tail(w.get("text") for w in o.get("tell_pending") or [] if isinstance(w, dict)):
        return pending
    edit_map = o.get("edit_comments") or ((o.get("r1") or {}).get("pending_edit") or {}).get("comments") or {}
    if comments := _nonempty_tail(edit_map.values()):
        return comments
    return _nonempty_tail(t.get("text") for t in o.get("talk") or [] if t.get("role") == "owner")


def _editor_store(store: oneshot.Store, asked: str) -> oneshot.Store:
    group = oneshot.GROUPS.get("brief", "spec")
    cfg = oneshot.role_config("brief", store)
    local = {"models": {group: cfg}}
    return oneshot.Store(store.key, lambda: local, local.update, store.state,
                         store.folder / "req-confirm" / asked[:16], store.active)


def _charge_if_current(store: oneshot.Store, asked: str, codex: bool, meta: dict, started: float) -> None:
    if meta.get("unsent"):
        return
    with oneshot._lock:
        current = store.get()
        rc = current.get("req_confirm") or {}
        if rc.get("asked") != asked:
            return
        store.put(spend=charged(current.get("spend"), "brief", codex, meta.get("cost_usd"),
                                time.monotonic() - started, partial=bool(meta.get("cost_partial")), meta=meta))


def polish_items(store: oneshot.Store, asked: str, items: list[dict], owner_words: list[str]) -> dict[str, dict]:
    system = PROMPT.read_text(encoding="utf-8")
    expected_ids = [item["id"] for item in items]
    payload = json.dumps({"owner_words": owner_words, "items": items}, ensure_ascii=False)
    editor = _editor_store(store, asked)
    reason = ""
    for _ in range(2):
        if oneshot.runtime.stopping.is_set():
            raise ValueError("서버가 종료 중입니다.")
        prompt = payload if not reason else f"{payload}\n\nYour last answer was refused: {reason}. Return it again."
        started, meta = time.monotonic(), {}
        codex = oneshot.codex_role("brief", editor)
        try:
            final, meta, codex = oneshot.ask(editor, "brief", system, prompt, None, (), "")
        except Exception as exc:
            meta = getattr(exc, "meta", {}) or {}
            raise
        finally:
            _charge_if_current(store, asked, codex, meta, started)
        try:
            return checked_plain(oneshot.block(final, "oneshot-confirm"), expected_ids)
        except (ValueError, TypeError, KeyError, AttributeError) as exc:
            reason = str(exc)
    raise ValueError(reason or "쉬운 설명으로 다듬지 못했습니다.")


def _apply_polish_result(store: oneshot.Store, asked: str, polished: dict[str, dict] | None) -> None:
    with oneshot._lock:
        current = store.get()
        rc = current.get("req_confirm") or {}
        if rc.get("asked") != asked:
            return
        if polished is None:
            store.put(req_confirm={**rc, "plain_status": "fallback"})
            return
        merged = [{**item, **polished.get(item["id"], {})} for item in rc.get("items") or []]
        store.put(req_confirm={**rc, "items": merged, "plain_status": "ready"})


def schedule_polish(store: oneshot.Store, asked: str, items: list[dict], owner_words: list[str]) -> None:
    key = (store.key, asked)
    with oneshot._lock:
        if key in ACTIVE:
            return
        ACTIVE.add(key)

    def worker() -> None:
        polished = None
        try:
            polished = polish_items(store, asked, items, owner_words)
        except Exception as exc:
            errorlog.record("req-confirm-polish", exc, repo=store.key)
        finally:
            try:
                _apply_polish_result(store, asked, polished)
            finally:
                with oneshot._lock:
                    ACTIVE.discard(key)

    threading.Thread(target=worker, daemon=True, name=f"req-confirm:{store.key}").start()


def on_refusal(store: oneshot.Store, role: str, name: str, text: str, kept: dict,
               exc: Exception | None, hide) -> bool:
    if not isinstance(exc, fidelity.UnauthorizedRequirementsError):
        return False
    asked = kept["asked"]
    raw_reason = masked(str(exc), hide)
    saved_path = masked(kept["streamed"], hide)
    items = exc.items
    ids = ", ".join(item["id"] for item in items)
    polishing = not oneshot.runtime.stopping.is_set()
    state = build_confirm_state(asked, role, name, saved_path, raw_reason, items,
                                plain_status="polishing" if polishing else "fallback")
    detail = f"AI가 기존 요구사항 {len(items)}건({ids})을 함께 바꾸려 합니다. 변경할 항목을 확인해 주세요."
    with oneshot._lock:
        store.put(req_confirm=state, req_confirm_grant=None)
        store.stop("confirm_requirements", detail)
    if polishing:
        schedule_polish(store, asked, items, _recent_owner_words(store.get()))
    return True


def on_recheck_refusal(store: oneshot.Store, kept: dict, final: str, streamed: str,
                       why: str, exc: Exception | None) -> oneshot.Fix | None:
    if not isinstance(exc, fidelity.UnauthorizedRequirementsError):
        return None
    grant = store.get().get("req_confirm_grant") or {}
    if grant.get("asked") != kept.get("asked"):
        return None
    rejected = list(grant.get("rejected") or [])
    if not rejected:
        return None
    approved = list(grant.get("approved") or [])
    keep_note = f" Keep the approved changes to {', '.join(approved)} exactly as written." if approved else ""
    fix = oneshot.Fix(oneshot.whole(streamed) or final)
    fix.why = (
        f"The owner kept these requirements unchanged: {', '.join(rejected)}. "
        f"Restore ONLY those requirements in `oneshot-spec` to their exact original text, status, and "
        f"postconditions (and align any dependent blocks if needed).{keep_note}"
    )
    return fix


def view(spec: dict) -> dict:
    o = spec.get("oneshot") or {}
    if (o.get("stopped") or {}).get("reason") == "confirm_requirements" and o.get("req_confirm"):
        return {"req_confirm": o["req_confirm"]}
    return {"req_confirm": None}


def _target_turn(o: dict) -> str:
    if oneshot_tell.due(o) and o.get("stage") in oneshot_tell.OPEN:
        return "retell"
    if o.get("stage") == "r1" and (o.get("r1") or {}).get("pending_edit"):
        return "redesign"
    if o.get("stage") == "spec":
        return "talk"
    return ""


def _restart_confirmed(repo: str, o: dict, target: str) -> None:
    if target == "retell":
        oneshot_tell.start(oneshot_spec.store(repo))
    elif target == "redesign":
        pe = o["r1"]["pending_edit"]
        oneshot_spec.start(repo, "redesign", pe["comments"], pe["reach"])
    else:
        oneshot_spec.start(repo, "talk")


@router.post("/api/oneshot/spec/{repo}/confirm-requirements")
@oneshot_spec.on_displayed_lane
def confirm_requirements(repo: str, body: ConfirmRequirements) -> dict:
    with oneshot._lock:
        spec = oneshot_spec.spec_of(repo)
        o = spec["oneshot"]
        oneshot_spec.supported(o)
        rc = o.get("req_confirm") or {}
        if (o.get("stopped") or {}).get("reason") != "confirm_requirements" or o.get("working"):
            raise HTTPException(409, "지금은 요구사항 변경 확인 상태가 아닙니다.")
        if not rc or rc.get("asked") != body.asked:
            raise HTTPException(409, "확인할 내용이 바뀌었습니다. 화면을 새로 고친 뒤 다시 확인해 주세요.")
        valid_ids = [item["id"] for item in rc.get("items") or []]
        if len(set(body.approved_ids)) != len(body.approved_ids) or not set(body.approved_ids) <= set(valid_ids):
            raise HTTPException(400, "확인 목록에 없거나 중복된 요구사항 항목입니다.")
        target = _target_turn(o)
        if not target:
            raise HTTPException(409, "확인 이후 이어갈 단계를 찾지 못했습니다.")
        approved_set = set(body.approved_ids)
        rejected_ids = [rid for rid in valid_ids if rid not in approved_set]
        grant = {"asked": body.asked, "approved": list(body.approved_ids), "rejected": rejected_ids}
        oneshot_spec.saved(repo, oneshot={"req_confirm_grant": grant, "req_confirm": None, "stopped": None,
                                          "co_evolution_budget": None, **oneshot_convergence.reset_budget()})
        _restart_confirmed(repo, o, target)
    return oneshot_spec.view(oneshot_spec.spec_of(repo))


oneshot.REFUSAL_HOOKS.append(on_refusal)
oneshot.RECHECK_HOOKS.append(on_recheck_refusal)
oneshot_spec.VIEWS.append(view)
