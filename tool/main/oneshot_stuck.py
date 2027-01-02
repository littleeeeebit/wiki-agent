"""What the owner holds when a oneshot is stuck (`docs/plans/oneshot/20-owner-unsticks-a-run.md`).

A higher model's proposal to change the design is shown on the stopped run, and `[제안 적용]` sends it as a design
word that always reaches the contract tests (`oneshot_tell.take(contract=True)`); `[재개]` alone would resend the
same build instruction. A running work turn of the run is stopped from the run's own screen, so words said during it
are taken in at once rather than after it.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import time
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from . import oneshot, oneshot_build, oneshot_contract, oneshot_preflight, oneshot_proposal_edit, oneshot_spec, oneshot_tell, work
from . import oneshot_convergence as convergence, oneshot_exclusions as exclusions

from . import oneshot_proposal_arbiter as arbiter, oneshot_slice

router = APIRouter()

# The proposal is the server's own composition, not the owner's typing: a longer bound than `MAX_TELL`, still one
# the design turn reads whole.
MAX_PROPOSAL = 30_000


def changes_of(value: dict) -> list:
    """A proposal's `changes`, each with an id and a before and after of which one names a change."""

    changes = value["changes"]
    if not isinstance(changes, list) or not changes or not all(
            isinstance(c, dict) and all(isinstance(c.get(k), str) for k in ("id", "before", "after"))
            and c["id"].strip() and (c["before"].strip() or c["after"].strip()) for c in changes):
        raise ValueError("변경 항목마다 id, before, after를 적어야 한다")
    return changes


def change_lines(value: dict, changes: list) -> list[str]:
    """The word's lines for the changed items, then any predicted impact the proposal names."""

    lines = [f"{c['id']}: {c['before'] or '(추가)'} → {c['after'] or '(삭제)'}" for c in changes if c["before"] != c["after"]]
    if not lines:
        raise ValueError("변경 전후가 같다 — 적용할 변경만 적어 주세요")
    if isinstance(impact := value.get("impact"), dict):
        for key, label in (("verification", "예상 검사 결과"), ("next_stage", "다음 단계"), ("remaining_risks", "남은 위험")):
            if impact.get(key):
                lines.append(f"{label} · {impact[key]}")
    return lines


def word(spec: dict, value: dict) -> str:
    """The design word a proposal amounts to: its reason, and the items it adds or changes against the task's."""

    if "changes" in value:
        return "\n\n".join([str(value.get("reason") or "").strip(), *change_lines(value, changes_of(value))]).strip()

    done = [x for x in value.get("done") or [] if isinstance(x, str) and x not in (spec.get("done") or [])]
    out = [x for x in value.get("out") or [] if isinstance(x, str) and x not in (spec.get("out") or [])]
    return "\n\n".join(part for part in (
        "상위 모델의 제안 — 구현 에이전트가 막혀 올린 보고에 대한 답이다. 주인이 이 제안을 설계에 넣는다.",
        f"이유: {str(value.get('reason') or '').strip()}",
        "고칠 것:\n" + "\n".join(f"- {x}" for x in done) if done else "",
        "하지 않을 것:\n" + "\n".join(f"- {x}" for x in out) if out else "") if part)


def repin_blocked(spec, why):
    if any(hold(spec, spec.get("escalations") or [], blocked=why) for hold in arbiter.OWNER_HANDLERS):
        return
    oneshot_spec.store(spec["repo"]).stop("block", why, reason_code="repin_critic_blocked")


def watch_fallback(o, requested):
    if "evaluator" not in (o.get("models") or {}) or "watch" not in oneshot.ROLES:
        return "", ""
    try:
        role = oneshot.ROLES["watch"]()
        requested(role["model"], role.get("effort", ""))
        return role["model"], role.get("effort", "")
    except Exception:
        return "", ""


def review_secret(run, text):
    return oneshot_build.review_secret(run, text)


def forbid(spec, value, verdict):
    if pattern := verdict.get("forbidden_pattern"):
        state = oneshot_build.rejected_pin(spec["oneshot"], value, pattern, {})
        oneshot_spec.saved(spec["repo"], oneshot={"rrsi": state})


def apply_auto(spec, path, run, entry, value, verdict, deferred):
    """Queue the approved subset under the lane lock. Return the worker only to the turn finalizer."""
    repo, lane = spec["repo"], oneshot_slice.lane()
    scope = value.get("scope", "design")
    text = word(spec, value)
    binding = None
    if scope == "timing":
        suffix, binding = timing_binding(spec, value)
        text += suffix
    digests = oneshot_build.pin_digests(path, spec["oneshot"])
    with oneshot._lock:
        current = oneshot_spec.spec_of(repo)
        o = current["oneshot"]
        if run.halt.is_set() or any(o.get(k) != spec["oneshot"].get(k)
                                    for k in ("stage", "tests_head", "design_head", "active_slice", "co_evolution_budget")):
            raise ValueError("검토 중 작업이 바뀌어 자동 변경을 적용하지 않았습니다.")
        budget, context = arbiter.context(current, entry, value, verdict, digests)
        audit = {**entry, "answer": {"kind": "auto_applied", "proposed": "spec-update", "value": value,
                                     "arbiter": verdict, "deferred_change_ids": deferred},
                 "slice": o.get("active_slice") or ""}
        fields = {"co_evolution_budget": budget, "auto_repin_context": context, "escalation": audit,
                  "rrsi": oneshot_build.rejected_pin(o, value, (entry.get("escalation") or {}).get("conflict"), digests)}
        oneshot_tell.take(repo, text, contract=scope != "plan", fixtures_only=scope == "fixtures", binding=binding,
                          plan_only=scope == "plan", auto_approved=True, auto_meta=fields)
        run.checked = True

    def start_retell():
        with oneshot_slice.at(lane):
            oneshot_tell.start(oneshot_spec.store(repo))
    return oneshot_build.unless_stopped(run, repo, start_retell)


def proposal_text(spec: dict, last: dict, text: str) -> tuple[str, dict]:
    if last.get("source") == "pin-check" and text:
        count = len(last["answer"]["value"]["changes"])
        return (f"고정 계약 파일 {count}개의 변경을 계약 테스트 단계에서 검토합니다. "
                "아래 전체 파일 목록과 내용 해시에 대한 검토를 승인합니다."), {"pin_details": text}
    if len(text) <= MAX_PROPOSAL:
        return text, {}
    saved = last.get("proposal_edit") or {}
    if saved.get("source") != text:
        saved = {}
    if saved.get("text"):
        return saved["text"], {"editing": "ready", "original": text}
    if (spec["repo"], last["ts"]) in oneshot_proposal_edit.ACTIVE:
        return text, {"editing": "running"}
    if saved.get("error"):
        return text, {"editing": "failed", "edit_error": saved["error"]}
    return text, {"editing": "needed"}


def builder_changed(o: dict, since: float) -> bool:
    switched = o.get("switched") or {}
    return switched.get("ts", 0) > since and "build" in (switched.get("roles") or [])


def timing_binding(spec: dict, value: dict) -> tuple[str, dict]:
    """A `timing` proposal resolved to its pinned test and episode: the word's suffix and its `binding`."""

    test, resolved = oneshot_contract.proposed_binding(spec, value.get("timing"))
    name = next(t["test_name"] for t in spec["oneshot"]["design"]["tests"] if t["id"] == test)
    return f"\n\n{test} · {resolved['classname']}::{name} · {resolved['file']} → {resolved['episode']}", {
        "test": test, **resolved}


def maintenance_edit(spec: dict, last: dict, text: str) -> tuple[dict, bool]:
    """A maintenance proposal's edit — its kind and update state — and whether its smoke input changed."""

    candidate = maintenance_request(spec, text)
    change = {"kind": candidate["oneshot"]["stopped"]["kind"], "requires_update": server_transition(candidate)}
    return change, not change["requires_update"] and oneshot_build.smoke_input_changed(spec, last)


def _held_proposal(spec, o):
    last = (spec.get("escalations") or [None])[-1]
    answer = (last or {}).get("answer") or {}
    if not o.get("stopped") or o.get("stage") not in oneshot_tell.OPEN or answer.get("kind") != "person" or answer.get("proposed") != "spec-update" \
            or not isinstance(answer.get("value"), dict):
        return None
    if any(w.get("ts", 0) >= last["ts"] for w in o.get("told") or []):   # the owner answered it with a word
        return None
    return last


def proposal_instruction(spec, value):
    try:
        return word(spec, value)
    except (KeyError, ValueError, TypeError):
        return value.get("reason", "")


def card_view(spec, card):
    """Project saved choices without reassigning an option ID to a different owner action."""
    if card.get("scope") != "plan":
        return card
    value = card["technical_details"]["raw_proposal"]
    timing = value.get("timing")
    if (isinstance(timing, dict) and set(timing) == {"test", "episode"}
            and all(isinstance(v, str) and v.strip() for v in timing.values())):
        return card
    options = [opt for opt in card["options"] if opt["action_scope"] != "timing"]
    if not any(opt["action_scope"] == "plan" for opt in options):
        options.append({"id": "original_plan", "action_scope": "plan", "recommended": False,
                        "instruction": proposal_instruction(spec, value),
                        "label": "제안대로 실측 준비부터 하기",
                        "summary": "결과를 직접 확인할 수 있도록 실측 방법을 먼저 마련합니다.",
                        "tradeoff": "기존 검사 기준과 승인 시점은 그대로 유지합니다."})
    return {**card, "options": options}


def proposal(spec: dict) -> dict | None:
    """The last escalation's design change the server held for the owner, while the run is stopped on it at a stage
    that takes a design word (`oneshot_tell.OPEN`) and no word was said since."""

    o = spec["oneshot"]
    if card := o.get("proposal_card"):
        return {"card": card_view(spec, card), "ts": card["escalation_ts"], "scope": card["scope"],
                "blocks_resume": True, "text": "", "condition": ""}
    if not (last := _held_proposal(spec, o)):
        return None
    answer = last["answer"]
    if last.get("source") == "pin-check":
        from . import oneshot_pins
        unlocked = oneshot_pins.review_cited_unit_tests(o)
        changes = answer["value"].get("changes") or []
        if changes and all(isinstance(c, dict) and c.get("id") in unlocked for c in changes):
            return None
    elif oneshot_preflight.problem(spec, answer["value"], last.get("preflight") or {}):
        return None
    if (check := last.get("preflight")) and (check.get("slice") != o.get("active_slice") or
                                             check["pin"] != o.get("tests_head")):
        return None
    binding = None
    try:
        text = word(spec, answer["value"]).strip()
        if answer["value"].get("scope") == "timing":
            suffix, binding = timing_binding(spec, answer["value"])
            text += suffix
    except ValueError as exc:
        text = ""
        condition = str(exc)
    else:
        escalation = last.get("escalation") or {}
        condition = str(escalation.get("condition") or escalation.get("conflict") or "")
    text, edit = proposal_text(spec, last, text)
    new_input = False
    if answer["value"].get("scope") == "maintenance" and text:
        change, new_input = maintenance_edit(spec, last, text)
        edit.update(change)
    return {"ts": last["ts"], "text": text, "limit": MAX_PROPOSAL, "condition": condition, **edit,
            "scope": answer["value"].get("scope", "design"),
            **flags(spec, last, answer["value"], binding, new_input)}


def flags(spec: dict, last: dict, value: dict, binding, new_input: bool) -> dict:
    """A proposal's flags: a pin conflict, a fixtures-only change, its binding, and whether a resume is blocked."""

    o = spec["oneshot"]
    return {"pin_conflict": last.get("source") == "pin-check",
            "fixtures_only": value.get("scope") == "fixtures" and bool(value.get("changes")),
            **({"binding": binding} if binding else {}),
            "blocks_resume": not (o.get("defects_pending") or o.get("tell_pending")
                                  or builder_changed(o, last["ts"]) or new_input)}


def maintenance_request(spec: dict, text: str) -> dict:
    """Prepare the proposed stop in memory so a failed resume leaves the proposal intact."""
    from . import update

    state, entry = spec["oneshot"], spec["escalations"][-1]
    ts = time.time()
    kind = entry["answer"]["value"].get("kind")
    stop = {"reason": "maintenance", "state": state["stage"], "detail": text, "server": update.STARTED,
            "target": (entry.get("escalation") or {}).get("target", ""), "handoff_id": ts,
            "kind": kind if kind in ("server", "resource", "environment") else "unknown"}
    told = [*(state.get("told") or []), {"text": text, "ts": ts, "stage": state["stage"]}]
    return {**spec, "oneshot": {**state, "stopped": stop, "told": told}}


def server_transition(spec: dict) -> bool:
    from . import oneshot_reference_result

    try:
        return bool(approved_measurement_restart(spec) or approved_plan_commit(spec) or oneshot_reference_result.maintenance(spec)
                    or approved_fixture_transition(spec))
    except HTTPException:
        # A stale checkpoint must still go through the guarded restart path.
        return True


def _maintenance_target(spec: dict) -> str:
    stop = spec["oneshot"].get("stopped") or {}
    entry = (spec.get("escalations") or [{}])[-1]
    return stop.get("target") or (entry.get("escalation") or {}).get("target") or ""


def readiness_check(spec: dict):
    """Select without running a probe during view rendering or under the run lock."""
    if _maintenance_target(spec).partition(".")[0] == "gpu_queue":
        return oneshot_spec.verify_queue
    return None


def maintenance_state(spec: dict) -> dict:
    from . import update

    o = spec["oneshot"]
    stop = o.get("stopped") or {}
    if stop.get("reason") != "maintenance":
        return {}
    target = _maintenance_target(spec)
    probe = readiness_check(spec) is not None
    required = server_transition(spec)
    same_server = bool(update.STARTED) and update.STARTED == stop.get("server")
    needs_update = same_server and (required or stop.get("kind") == "server")
    waiting = needs_update or (same_server and not probe)
    reason = "유지보수 변경을 적용한 서버에서 재개해 주세요." if required else "유지보수 변경을 적용하거나 환경 조치를 마친 뒤 확인해 주세요."
    return {"can_resume": not waiting and not probe, "can_check": probe and not needs_update,
            "can_confirm_ready": waiting and not required,
            "needs_server_update": needs_update,
            "target": target, "handoff_id": stop.get("handoff_id"),
            "reason": reason if waiting else ""}


oneshot_spec.VIEWS.append(lambda spec: {"proposal": proposal(spec), "maintenance": maintenance_state(spec) or None})


def review_key(spec: dict) -> str | None:
    o = spec["oneshot"]
    stop = o.get("stopped") or {}
    if o.get("working") or o.get("stage") not in oneshot_tell.OPEN:
        return None
    if stop.get("reason") == "terminal_rejected":
        return (o.get("terminal_result") or {}).get("evidence_sha256")
    return stop.get("review_key")


oneshot_spec.VIEWS.append(lambda spec: {"design_review": review_key(spec)})


class ReviewDecision(BaseModel):
    key: str
    keep: bool = False


@router.post("/api/oneshot/spec/{repo}/design-review")
@oneshot_spec.on_displayed_lane
def design_review(repo: str, body: ReviewDecision) -> dict:
    oneshot_build.unstuck(repo)
    with oneshot._lock:
        spec = oneshot_spec.spec_of(repo)
        o = spec["oneshot"]
        if not body.key or review_key(spec) != body.key or o.get("tell_pending"):
            raise HTTPException(409, "검토할 실행 결과가 달라졌습니다.")
        if body.keep:
            return oneshot_spec.view(oneshot_spec.saved(repo, oneshot={"stopped": {
                **o["stopped"], "reason": "result_kept", "review_key": None}}))
        if o["stopped"].get("reason") == "design_input":
            raise HTTPException(409, "새 입력이나 변경 조건을 먼저 알려 주세요.")
        queue_review(spec, body.key)
        return oneshot_spec.view(oneshot_spec.spec_of(repo))


def queue_review(spec: dict, key: str, *, automatic: bool = False) -> None:
    """Called under the run lock. Preserve the failed attempt and hand its evidence to the design author."""
    repo, o = spec["repo"], spec["oneshot"]
    if any(w.get("review_key") == key for w in [*(o.get("tell_pending") or []), *(o.get("retold") or [])]):
        return
    stop = o["stopped"]
    if automatic and convergence.automatic_reviews(o) >= convergence.MAX_AUTO_REVIEWS:
        oneshot_spec.saved(repo, oneshot={"working": None, "stopped": {
            **stop, "reason": "design_input", "review_key": key, "detail": stop["detail"] + "\n" + convergence.INPUT}})
        return
    evidence = stop["detail"]
    if result := o.get("terminal_result"):
        evidence += "\n" + json.dumps(result, ensure_ascii=False)
        from . import oneshot_reference_result
        evidence += oneshot_reference_result.review_context(Path(spec["worktree"]), result)
    prior = [r["changed"] for r in (o.get("retold") or [])[-3:] if r.get("review_key")]
    if prior:
        evidence += "\nDesign items changed in previous reviews: " + json.dumps(prior)
    text = ("Reconsider the design using this failed attempt and the prior design reviews. Preserve the original "
            "verdicts and execution history. Do not infer renewed rights from retries. Use retained evidence first. Revise only within the approved scope. "
            "If another input or authorization is necessary, leave the design intact.\n" + convergence.context(spec) + "\n" + evidence)
    word = {"text": text, "ts": time.time(), "stage": o["stage"], "review_key": key, "contract": True}
    oneshot_spec.saved(repo, oneshot={"tell_pending": [*(o.get("tell_pending") or []), word]})
    if oneshot_tell.parked(spec):
        oneshot_tell._waiting[str(spec["worktree"])] = repo
    else:
        oneshot_tell.start(oneshot_spec.store(repo))


def reconsider(repo: str, store, stop: str, detail: str, reason: str, *, automatic: bool = False) -> bool:
    """A researched failure can recur on a different design. Never auto-review the same pair twice."""
    with oneshot._lock:
        spec = oneshot_spec.spec_of(repo)
        o = spec["oneshot"]
        last_input = (o.get("told") or [{}])[-1].get("text")
        state = [o["stage"], o.get("design"), spec.get("requirements"), last_input, reason]
        key = hashlib.sha256(json.dumps(state, sort_keys=True).encode()).hexdigest()
        reviewed = {r["review_key"] for r in o.get("retold") or [] if r.get("review_key")}
        if key in reviewed or convergence.automatic_reviews(o) >= convergence.MAX_AUTO_REVIEWS:
            store.stop("design_input", detail + "\n" + convergence.INPUT, review_key=key)
        else:
            store.stop(stop, detail, review_key=key)
            if automatic or reviewed:
                queue_review(oneshot_spec.spec_of(repo), key, automatic=True)
        return True


def maintenance_handoff(spec: dict, confirm_ready: bool = False) -> str:
    from .oneshot_profile import turn_stage

    o = spec["oneshot"]
    stop = o["stopped"]
    if stop["reason"] != "maintenance":
        if stop.get("source") == "gpu_queue":
            oneshot_spec.verify_queue(spec)
        return ""
    if confirm_ready and server_transition(spec):
        raise HTTPException(409, "이 유지보수 전환은 서버 변경을 적용한 뒤 일반 재개로 진행하세요.")
    state = maintenance_state(spec)
    if state["needs_server_update"] and not confirm_ready:
        raise HTTPException(409, state["reason"])
    if verify := readiness_check(spec):
        return stop["detail"] + "\n\n" + verify(spec)
    if confirm_ready:
        return stop.get("detail", "") + "\n\nThe owner confirmed readiness. Continue the current stage and verify the result."
    if not state["can_resume"]:
        raise HTTPException(409, state["reason"])
    return stop.get("detail", "") if turn_stage(o) in ("tests", *oneshot_tell.BUILDS) else ""


def approved_measurement_restart(spec: dict) -> bool:
    """Only the accepted maintenance change for this failed measurement can discard its resume point."""
    o = spec["oneshot"]
    stop = o.get("stopped") or {}
    if stop.get("reason") != "maintenance" or o.get("stage") != "measure":
        return False
    entry = (spec.get("escalations") or [{}])[-1]
    value = (entry.get("answer") or {}).get("value") or {}
    changes = value.get("changes") or []
    if value.get("scope") != "maintenance" or len(changes) != 1 or changes[0].get("id") != "measurement_checkpoint_restart":
        return False
    _check_failed_measurement(spec, entry, value)
    return True


def _check_failed_measurement(spec, entry, value):
    o = spec["oneshot"]
    stop = o.get("stopped") or {}
    last = (o.get("measures") or [{}])[-1]
    approval = (o.get("told") or [{}])[-1]
    key = entry.get("conflict_key") or []
    if not exclusions.current(o, last):
        raise HTTPException(409, "프로젝트 제외 결정 뒤에 측정한 결과가 필요합니다.")
    if (stop.get("detail") != word(spec, value) or approval.get("text") != stop["detail"]
            or key[2:5] != [o.get("built_head"), o.get("tests_head"), o.get("design_head")]
            or o.get("fix") != "measure" or last.get("mode") != "auto" or last.get("status") != "failed"
            or last.get("head") != o.get("built_head") or last.get("tests_head") != o.get("tests_head")
            or not last.get("episode") or last["episode"] != o.get("episode_from")
            or not 0 < last.get("ts", 0) <= entry.get("ts", 0) <= approval.get("ts", 0)):
        raise HTTPException(409, "승인한 실측 재시작 요청과 현재 빌드, 고정 검사 또는 실패 기록이 다릅니다.")


def _same_plan_target(spec, entry, prior):
    key, before = entry.get("conflict_key") or [], prior.get("conflict_key") or []
    return (len(key) >= 5 and len(before) >= 5 and bool(key[0])
            and before[0] == key[0] == _maintenance_target(spec) and before[3:5] == key[3:5])


def _approved_producer_path(spec, entries):
    o = spec["oneshot"]
    entry = entries[-1]
    prior = entries[-2] if len(entries) > 1 else {}
    plan = (prior.get("answer") or {}).get("value") or {}
    paths = plan.get("changes") or []
    told = o.get("told") or []
    accepted = told[-2] if len(told) > 1 else {}
    if (not exclusions.current(o, accepted)
            or plan.get("scope") != "plan" or len(paths) != 1
            or not _same_plan_target(spec, entry, prior)
            or not o.get("active_slice") or accepted.get("slice") != o["active_slice"]
            or accepted.get("stage") != "measure" or accepted.get("text") != word(spec, plan)
            or not 0 < prior.get("ts", 0) <= accepted.get("ts", 0) <= o["measures"][-1]["ts"]):
        raise HTTPException(409, "승인한 계획의 단일 파일과 실측 실패, 통합할 커밋을 확인하세요.")
    return paths[0]["id"]


def approved_plan_commit(spec: dict) -> dict | None:
    """Bind one approved producer change to this fix's failed measurement and the earlier plan approval."""
    o = spec["oneshot"]
    entries = spec.get("escalations") or []
    if not entries or (o.get("stopped") or {}).get("reason") != "maintenance":
        return None
    entry = entries[-1]
    value = (entry.get("answer") or {}).get("value") or {}
    changes = value.get("changes") or []
    if value.get("scope") != "maintenance" or not any(
            c.get("id") == "wiki-agent-server/plan-to-slice-integration" for c in changes):
        return None
    _check_failed_measurement(spec, entry, value)
    heads = set(re.findall(r"(?<![A-Za-z0-9])[0-9a-f]{40}(?![A-Za-z0-9])", changes[0].get("after", "")))
    if (value.get("kind") != "server" or len(changes) != 1 or len(heads) != 1
            or o.get("stage") != "measure" or not o.get("resume_slice") or o.get("defects_pending")
            or o.get("tell_pending") or o.get("owner_note") or o.get("plan_commit")):
        raise HTTPException(409, "승인한 계획의 단일 파일과 실측 실패, 통합할 커밋을 확인하세요.")
    return {"head": heads.pop(), "parent": o["built_head"], "path": _approved_producer_path(spec, entries)}


def _accepted_instructions(o):
    return {w.get("text") for w in o.get("told") or [] if exclusions.current(o, w)}


def approved_fixture_transition(spec: dict, *, replay=False) -> str:
    """Recover the approved fixture subset when a maintenance decision requests the tests stage."""
    o = spec["oneshot"]
    entries = spec.get("escalations") or []
    if not entries or (not replay and (o.get("stage") != "build" or (o.get("stopped") or {}).get("reason") != "maintenance")):
        return ""
    last = entries[-1]
    target = (last.get("escalation") or {}).get("target")
    value = (last.get("answer") or {}).get("value") or {}
    if not target or value.get("scope") != "maintenance" or not any(
            c.get("id") == target + ".stage-transition" for c in value.get("changes", [])):
        return ""
    accepted = _accepted_instructions(o)
    maintenance = word(spec, value)
    if maintenance not in accepted or (not replay and maintenance != o["stopped"].get("detail")):
        return ""
    for entry in reversed(entries[:-1]):
        key = entry.get("conflict_key") or []
        if (len(key) < 4 or key[0] != target or key[3] != o.get("tests_head")
                or (entry.get("escalation") or {}).get("target") != target):
            continue
        prior = (entry.get("answer") or {}).get("value") or {}
        changes = [c for c in prior.get("changes", []) if c.get("scope") == "fixtures"]
        if changes and word(spec, prior) in accepted:
            instruction = word(spec, {"reason": "승인된 고정 테스트 자료만 교정하고 기존 승인 기준으로 다시 고정합니다.", "changes": changes})
            if replay:
                # A tests turn started before fixture_from was persisted can recover the approved starting commit.
                latest = last.get("conflict_key") or []
                retold = (o.get("retold") or [{}])[-1]
                if (o.get("stage") == "tests" and retold.get("words") == [instruction] and len(latest) >= 4
                        and latest[0] == target and latest[3] == o.get("tests_head")):
                    return latest[2]
                return ""
            return instruction
    return ""


class InheritedPin(BaseModel, extra="forbid"):
    candidate: str
    path: str
    before: str
    after: str
    design_head: str
    tests_head: str | None = None
    retire_sha256: str | None = None

    @property
    def stage(self):
        return "build" if self.retire_sha256 is not None else "tests"


class Shown(BaseModel):
    ts: float   # the proposal the owner's screen shows
    text: str | None = None
    mode: Literal["maintenance", "build"] = "maintenance"
    inherited_pin: InheritedPin | None = None
    handoff_id: float | None = None


class EditRequest(BaseModel):
    ts: float
    retry: bool = False


class Timing(BaseModel):
    test: str
    episode: str
    confirmed: dict | None = None


@router.post("/api/oneshot/spec/{repo}/timing")
@oneshot_spec.on_displayed_lane
def timing(repo: str, body: Timing | list[Timing]) -> dict:
    """Preview or confirm the entire set on one lane before queuing a single contract rewrite."""
    batch = isinstance(body, list)
    items = body if batch else [body]
    if not items or len({item.test for item in items}) != len(items):
        raise HTTPException(400, "검사를 중복 없이 하나 이상 선택해 주세요.")
    apply = items[0].confirmed is not None
    if any((item.confirmed is not None) != apply for item in items):
        raise HTTPException(400, "모든 검사를 함께 미리 보거나 함께 확인해 주세요.")
    with oneshot._lock:
        spec = oneshot_spec.spec_of(repo)
        o = spec["oneshot"]
        previews, changed, lines = [], [], []
        for item in items:
            try:
                test, bound = oneshot_contract.proposed_binding(spec, {"test": item.test, "episode": item.episode})
            except ValueError as exc:
                raise HTTPException(409, str(exc)) from None
            case = next(t for t in o["design"]["tests"] if t["id"] == test)
            binding = {"test": test, **bound}
            preview = {**binding, "name": case["test_name"], "design_head": o.get("design_head"),
                       "tests_head": o.get("tests_head")}
            previews.append(preview)
            if apply and preview != item.confirmed:
                raise HTTPException(409, "확인한 검사 또는 설계가 달라졌습니다. 다시 읽어 주세요")
            if apply and case.get("after_measure") != bound:
                changed.append(binding)
                lines.append(f"{test} · {bound['classname']}::{case['test_name']} · {bound['file']} 검사를 {bound['episode']} 실측 후에 실행합니다.")
        if not changed:
            result = {"bindings": previews} if batch else {"binding": previews[0]}
            return {**result, "applied": True} if apply else result
        if batch:
            lines.append("기존 검사 기준을 유지하고 같은 빌드에서 해당 회차의 실제 실측 결과로 검사합니다. 근거가 없으면 실패로 처리합니다.")
        return oneshot_tell.take(repo, "\n".join(lines), contract=True, binding=changed if batch else changed[0])


def _shown(spec, ts):
    shown = proposal(spec)
    if shown is None or shown.get("card") or shown["ts"] != ts:
        raise HTTPException(409, "화면의 제안이 지금 것이 아니다 — 새로 읽어라")
    return shown


@router.post("/api/oneshot/spec/{repo}/proposal/shorten")
@oneshot_spec.on_displayed_lane
def shorten(repo: str, body: EditRequest) -> dict:
    oneshot_proposal_edit.schedule(repo, body.ts, retry=body.retry)
    return {"proposal": proposal(oneshot_spec.spec_of(repo))}


def approval_fields(o):
    fields = {"told": o["told"]}
    grant = o["told"][-1].get("inherited_pin") or {}
    if grant.get("retire_sha256"):
        fields["contract"] = [*o["contract"], grant["path"]]
    return fields


def _with_inherited_pin(spec, body):
    o = spec["oneshot"]
    s = oneshot_slice.current(spec)
    pin = body.inherited_pin
    if (o.get("stage") != pin.stage or o.get("working") or o.get("inflight") or not s or not s.get("worktree")
            or (pin.stage == "build" and (not pin.tests_head or pin.tests_head != o.get("tests_head")))
            or oneshot_spec.raw(spec["repo"])["oneshot"].get("active_slice") != s["id"]):
        raise HTTPException(409, "현재 멈춘 조각의 단계와 테스트 커밋을 확인하세요.")
    grant = {**pin.model_dump(exclude_none=True), "proposal_ts": body.ts, "target": o["stopped"]["target"],
             "run": o.get("run"), "slice": s["id"], "base": s.get("slice_base"), "tests_head": o.get("tests_head")}
    told = [*o["told"][:-1], {**o["told"][-1], "inherited_pin": grant}]
    candidate = {**spec, "oneshot": {**o, "told": told}}
    try:
        oneshot_build.approved_inherited_pin(Path(candidate["worktree"]), candidate, applying=True)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise HTTPException(409, str(exc)) from None
    return candidate


def _resume_inherited_pin(repo, body):
    with oneshot._lock:
        spec = oneshot_spec.spec_of(repo)
        o = spec["oneshot"]
        stop = o.get("stopped") or {}
        action = (o.get("told") or [{}])[-1]
        entry = (spec.get("escalations") or [{}])[-1]
        answer = entry.get("answer") or {}
        value = answer.get("value") or {}
        if (body.mode != "build" or not body.inherited_pin or body.text is not None
                or stop.get("reason") != "maintenance" or stop.get("kind") != "server" or stop.get("state") != body.inherited_pin.stage
                or stop.get("handoff_id") != body.handoff_id or action.get("ts") != body.handoff_id
                or action.get("stage") != body.inherited_pin.stage or not action.get("text") or action["text"] != stop.get("detail")
                or "inherited_pin" in action or entry.get("ts") != body.ts or body.ts > body.handoff_id
                or not stop.get("target") or stop["target"] != (entry.get("escalation") or {}).get("target")
                or answer.get("kind") != "person" or answer.get("proposed") != "spec-update"
                or not isinstance(value, dict) or value.get("scope") != "maintenance" or value.get("kind") != "server"
                or not maintenance_state(spec).get("can_resume")):
            raise HTTPException(409, "재개할 서버 유지보수 요청과 승인한 제안을 다시 확인하세요.")
        candidate = _with_inherited_pin(spec, body)
    return oneshot_spec.resume_run(repo, oneshot_spec.Resume(handoff_id=body.handoff_id), candidate, expected=spec)


@router.post("/api/oneshot/spec/{repo}/proposal/apply")
@oneshot_spec.on_displayed_lane
def apply(repo: str, body: Shown) -> dict:
    if body.handoff_id is not None:
        return _resume_inherited_pin(repo, body)
    with oneshot._lock:   # the proposal checked is the proposal sent
        spec = oneshot_spec.spec_of(repo)
        shown = _shown(spec, body.ts)
        if body.inherited_pin and (shown.get("scope") != "maintenance" or shown.get("kind") != "server"):
            raise HTTPException(409, "멈춘 단계의 서버 유지보수 제안만 승인할 수 있습니다.")
        if shown.get("scope") == "timing" and body.text is None:
            raise HTTPException(409, "고정된 검사와 에피소드를 확인하고 표시된 제안을 승인하세요")
        text = (shown["text"] if body.text is None else body.text).strip()
        if not text:
            raise HTTPException(400, "적용할 설계 변경을 적어 주세요")
        if len(text) > MAX_PROPOSAL:
            if text == shown.get("original"):
                return oneshot_spec.view(oneshot_spec.spec_of(repo))   # the caller still shows the unedited source
            if text == shown["text"] and shown.get("editing") in ("needed", "running"):
                if shown["editing"] == "needed":
                    oneshot_proposal_edit.schedule(repo, body.ts)
                return oneshot_spec.view(oneshot_spec.spec_of(repo))
            if text == shown["text"] and shown.get("edit_error"):
                raise HTTPException(409, f"원문을 유지했습니다. 설계 모델에 다시 요청할 수 있습니다. {shown['edit_error']}")
            raise HTTPException(409, f"제안이 {MAX_PROPOSAL}자를 넘는다 — 줄여서 설계 변경으로 보내라")
        if shown.get("pin_conflict") and text != shown["text"]:
            raise HTTPException(409, "서버가 확인한 고정 파일 목록이 달라졌습니다. 제안을 다시 확인하세요.")
        scope = shown.get("scope")
        if scope == "maintenance":
            candidate = maintenance_request(spec, text)
            if body.inherited_pin:
                candidate = _with_inherited_pin(candidate, body)
            if body.mode == "maintenance":
                approval = {"stopped": candidate["oneshot"]["stopped"], **approval_fields(candidate["oneshot"])}
                return oneshot_spec.view(oneshot_spec.saved(repo, oneshot=approval))
        else:
            if text != shown["text"]:
                return oneshot_tell.take(repo, text, contract=True, fixtures_only=False)
            if scope == "timing" and not shown.get("binding"):
                raise HTTPException(409, "고정된 검사와 에피소드를 다시 확인하세요.")
            return oneshot_tell.take(repo, shown.get("pin_details", text), contract=scope != "plan",
                                     **({"plan_only": True} if scope == "plan" else {}),
                                     **({"binding": shown["binding"]} if shown.get("binding") else {}),
                                     fixtures_only=shown["fixtures_only"])
    return oneshot_spec.resume_run(repo, oneshot_spec.Resume(confirm_ready=True), candidate, expected=spec)


class Running(BaseModel):
    turn: str   # the work turn the owner's screen shows (`inflight.turn`, a `oneshot_build.Turn`'s token)


@router.post("/api/oneshot/spec/{repo}/stop")
@oneshot_spec.on_displayed_lane
def stop(repo: str, body: Running) -> dict:
    """The run's running work turn ended, as the task window's stop does; its stage stops where `[재개]` resumes it,
    and words waiting are taken in then. Only the turn the screen shows: a later one on the same tree is not it."""

    path = str(oneshot_spec.spec_of(repo).get("worktree") or "")
    run = work._runs.get(path)
    if not path or run is None or run.done or getattr(run, "token", None) != body.turn:
        raise HTTPException(409, "화면의 작업 턴이 지금 도는 턴이 아니다 — 새로 읽어라")
    work.stop(work.Stop(path=path, turn=run.turn))
    return oneshot_spec.view(oneshot_spec.spec_of(repo))
