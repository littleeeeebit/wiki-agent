"""Close the R112 implementation turn from its retained, server-owned negative diagnostic."""

import json
import re
from pathlib import Path

from common import masked

from . import oneshot, oneshot_owner_data, specs, oneshot_measure_app, oneshot_repair_diagnostic as diagnostic, oneshot_spec
from . import oneshot_build, oneshot_reference_closure as closure

OUTCOME = "terminal_rejected"
TARGET = "R112"
MAINTENANCE = "server-terminal-reference-result"
HANDOFF = "docs/reference-acquisition-build-handoff.json"
DETAIL = "화자 4 등록 후보의 거부 결과와 실행 이력을 보존했습니다. 재시도 가능 · T156 실패 · 일반 검사 미실행 · T129 미검증"
STALE = "stale"   # `checked`: the report names a diagnostic of an older source; the server runs a fresh one itself


class Stale(ValueError):
    """The retained diagnostic ran on another source than the tree now holds."""


def review_context(path: Path, result: dict) -> str:
    if result.get("target") != TARGET or not (path / HANDOFF).is_file():
        return ""
    try:
        handoff = diagnostic.load(path / HANDOFF)
    except (OSError, ValueError) as exc:
        return f"\nProject design handoff unavailable: {exc}"
    field = handoff.get("field_result", handoff.get("authorized_field_operation", {}).get("field_result", {}))
    if not isinstance(field, dict) or field.get("candidate") != (result.get("producing_candidate") or result.get("candidate")):
        return ""
    keys = ("remaining_status", "terminal_closure_implementation") if handoff.get("terminal_closure_implementation") else (
        "remaining_status", "next_design_review")
    return ("\nProject design handoff (terminal_closure_implementation supersedes historical follow_up and "
            "next_design_review suggestions): ") + json.dumps(
        {key: handoff[key] for key in keys if handoff.get(key)}, ensure_ascii=False)


def maintenance(spec: dict) -> bool:
    from .oneshot_stuck import word
    o = spec["oneshot"]
    last = (spec.get("escalations") or [{}])[-1]
    if not diagnostic.required(spec) or (last.get("escalation") or {}).get("target") != MAINTENANCE:
        return False
    value = (last.get("answer") or {}).get("value") or {}
    stop = o.get("stopped") or {}
    return (o.get("stage") == "build" and stop.get("reason") == "maintenance" and value.get("scope") == "maintenance"
            and stop.get("detail") == word(spec, value)
            and any(w.get("text") == stop["detail"] for w in o.get("told", [])))


def report(path: Path, spec: dict, request: dict | None = None) -> dict:
    """The agent identifies the run. Only the server receipt and durable ledgers establish its outcome."""
    if not diagnostic.required(spec):
        raise ValueError("이 작업에는 R112 종료 근거가 없습니다")
    handoff = diagnostic.load(path / HANDOFF)
    latest = "field_result" in handoff
    field = handoff.get("field_result") if latest else handoff.get("authorized_field_operation", {}).get("field_result", {})
    if not isinstance(field, dict):
        raise ValueError("종료 보고의 실행 결과 형식이 다릅니다")
    o = spec["oneshot"]
    current_pins, current_head, now = o.get("tests_head"), oneshot_build.head(path), diagnostic.build_id(path)
    candidate, pins = field.get("candidate"), field.get("pins") if latest else current_pins
    for rev in (candidate, pins, current_pins, current_head):
        if not isinstance(rev, str) or not re.fullmatch(r"[0-9a-f]{40}", rev):
            raise ValueError("실행 후보와 고정 검사 커밋이 필요합니다")
    closed = closure.approved(o, handoff)
    closure.clean(path, o)
    reported = closure.candidate(path, current_head, candidate, request) if closed else candidate
    claimed = {"target": TARGET, "candidate": reported, "outcome": OUTCOME}
    if ((request is not None and request != claimed)
            or (field.get("outcome") != OUTCOME if latest else field.get("registration_accepted") is not False)
            or not handoff.get("remaining_status")):
        raise ValueError("보존한 등록 거부 결과와 보고가 일치하지 않습니다")
    app = oneshot_measure_app.folder(spec).resolve()
    folder = app / "agent/results/background-repair/gate" / candidate / pins
    if latest:
        proof = Path((field.get("diagnostic") or {}).get("path", "")).resolve()
        attempt = proof.parent.parent
        if not attempt.is_relative_to(folder):
            raise ValueError("종료 보고의 서버 실행 위치가 다릅니다")
        relative = attempt.relative_to(folder)
        if (proof != attempt / "producer/diagnostic.json" or relative.parts and
                (len(relative.parts) != 2 or relative.parts[0] != "attempts"
                 or not re.fullmatch(r"[0-9a-f]{32}", relative.parts[1]))):
            raise ValueError("종료 보고의 서버 실행 위치가 다릅니다")
        folder = attempt
    receipt = diagnostic.load(folder / "completed.json")
    proof = folder / "producer/diagnostic.json"
    if latest and diagnostic.digest(proof) != field["diagnostic"].get("sha256"):
        raise ValueError("종료 보고의 진단 해시가 다릅니다")
    observed = diagnostic.load(proof)
    verdict = receipt.get("verdict") or {}
    build = observed.get("candidate") or {}
    if (receipt.get("head") != candidate or receipt.get("pins") != pins or verdict.get("head") != candidate
            or verdict.get("ok") is not False or verdict.get("code") != 1 or "gate_cases" in verdict
            or "the gate was not started" not in verdict.get("tail", "") or not observed.get("failures")
            or observed.get("t129") != "not_run" or receipt.get("diagnostic_sha256") != diagnostic.digest(proof)
            or build.get("candidate_id") != candidate):
        raise ValueError("현재 빌드와 일치하는 서버의 T156 거부 기록이 필요합니다")
    ran = build.get("build_id")
    if not isinstance(ran, str) or not re.fullmatch(r"[0-9a-f]{64}", ran):
        raise ValueError("진단 생산 빌드 지문이 필요합니다")
    data = app / "data/background-recovery"
    approved = diagnostic.load(diagnostic.approved_ranges(data / "approved-ranges.json"))
    source, auth = approved["source_sha256"], approved["authorization_id"]
    reference = data / f"reference-acquisition-{source}.json"
    ledger = diagnostic.load(reference)
    record = Path(ledger.get("record_path") or "").resolve()
    if (ledger.get("state") not in ("spent", "recorded") or ledger.get("source_sha256") != source
            or ledger.get("authorization_id") != auth + "-reference-only"
            or Path(ledger.get("ledger_path") or "") != reference or observed.get("source_sha256") != source
            or not record.is_relative_to(app / "agent/results/background-repair/gate")
            or (not latest and record.parent != (folder / "producer/media/stem-revisions/reference-acquisition").resolve())):
        raise ValueError("승인된 참조 분리 원장과 근거 위치가 일치하지 않습니다")
    acquired = diagnostic.load(record)
    calls = data / (diagnostic.RANGES_SHA256 + "-calls.json")
    history = diagnostic.load(calls)
    budget = observed.get("recovery_budget") or {}
    windows = acquired.get("window_evaluations") or []
    reason = field.get("reason") if latest else field.get("worker_error")
    if (acquired.get("decision") != "rejected" or (not latest and acquired.get("build_id") != build["build_id"])
            or not isinstance(reason, str) or not reason.startswith("ReferenceAcquisitionRejected:")
            or (not latest and reason not in (acquired.get("reasons") or [])) or reason not in verdict["tail"]
            or acquired.get("channel_passes") != 2 or len(windows) != 8
            or {(w.get("channel"), w.get("index")) for w in windows if w.get("state") == "completed"}
            != {(channel, index) for channel in range(2) for index in range(4)}
            or acquired.get("source_sha256") != source or acquired.get("authorization_id") != ledger["authorization_id"]
            or acquired.get("ledger_sha256") != diagnostic.digest(reference)
            or history.get("authorization_id") != auth or budget.get("authorization_id") != auth
            or not isinstance(history.get("calls"), list) or budget.get("consumed") != len(history["calls"])
            or budget.get("limit") not in (42, None)
            or not receipt.get("ledger") == budget.get("ledger_sha256") == diagnostic.digest(calls)):
        raise ValueError("참조 거부 근거 또는 WeSep 원장이 서버 기록과 일치하지 않습니다")
    if latest:
        record = selection(field, folder, record, acquired, pins, build["build_id"], source)
        if closed and (diagnostic.load(record).get("checks") or {}).get("complete") is not True:
            raise ValueError("종결에는 품질 검사를 완료한 거부 근거가 필요합니다")
    if ran != now and not closed:
        if done := diagnosed(app / "agent/results/background-repair/gate", path, current_pins, now):
            proof = done / "producer/diagnostic.json"
            raise ValueError(f"지금 소스의 T156 진단은 이미 실행됐습니다 ({done}) — 같은 소스로 다시 돌리지 않습니다. " + (
                "그 결과를 field_result 로 적고 terminal-report 를 내세요" if proof.is_file() else
                "그 실행은 진단 결과를 남기지 못했습니다. 원인을 고쳐 커밋한 뒤 pre-gate-diagnostic 으로 다시 요청하세요"))
        raise Stale(f"T156 진단 뒤에 소스가 바뀌었습니다 (진단한 빌드 {ran[:12]}, 지금 {now[:12]}) — "
                    "옛 진단으로는 종료 보고를 할 수 없어 서버가 지금 HEAD 로 새 T156 진단을 실행합니다")
    return {**claimed, "build_id": now, "pins": current_pins,
            "producing_candidate": candidate, "producing_pins": pins, "producing_build_id": ran,
            **({"closure": OUTCOME} if closed else {}), "reason": reason, "evidence": str(record),
            "evidence_sha256": diagnostic.digest(record), "diagnostic": str(proof), "diagnostic_sha256": receipt["diagnostic_sha256"],
            "reference_ledger": str(reference), "reference_ledger_sha256": acquired["ledger_sha256"],
            "reference_consumed": 1, "wesep_consumed": budget["consumed"],
            "wesep_limit": budget.get("limit"), "wesep_ledger_sha256": receipt["ledger"],
            "checks": {"R112": OUTCOME, "T156": "failed", "ordinary_gate": "not_run", "T129": "not_run"}}


def diagnosed(gate: Path, path: Path, pins: str, build: str) -> Path | None:
    """The newest server execution of this very source, if one started: its `options.json`, written before the producer
    runs, names the build, so a run that failed before leaving any diagnostic counts too. A stale report repeated on it
    is refused, not run again, so the same refusal reaches the build's repeat check instead of another execution."""
    from .oneshot_build import head
    folder = gate / head(path) / pins
    started = [o.parent for o in (folder / "options.json", *folder.glob("attempts/*/options.json")) if o.is_file()
               and (diagnostic.load(o).get("candidate") or {}).get("build_id") == build]
    return max(started, key=lambda f: (f / "options.json").stat().st_mtime) if started else None


def selection(field: dict, folder: Path, acquisition: Path, acquired: dict, pins: str, build_id: str, source: str) -> Path:
    evidence = field.get("evidence") or {}
    record = Path(evidence.get("path", "")).resolve()
    if not record.is_relative_to(folder / "producer") or diagnostic.digest(record) != evidence.get("sha256"):
        raise ValueError("최신 등록 거부 근거의 위치 또는 해시가 다릅니다")
    observed = diagnostic.load(record)
    plan = observed.get("plan") or {}
    # A product reports every failed check, joined; each one must be among the record's own.
    reasons = field["reason"].split("; ")
    # The pins are proven by where the server put the run (`folder` carries them), not by the
    # product's own `selection_pins`: the server never hands the product its pins, so it can only guess.
    if (observed.get("source_kind") != "retained_reference_selection" or observed.get("decision") != "rejected"
            or observed.get("complete") is not False or not set(reasons) <= set(observed.get("reasons") or [])
            or not set(reasons) <= set(observed.get("failed_checks") or [])
            or field.get("build_id") != build_id or field.get("pins") != pins or field.get("source_sha256") != source
            or observed.get("selection_build_id") != build_id
            or observed.get("source_sha256") != source or plan.get("selection_build_id") != build_id
            or Path(observed.get("acquisition_record_path", "")).resolve() != acquisition
            or observed.get("acquisition_record_sha256") != diagnostic.digest(acquisition)
            or observed.get("acquisition_ledger_sha256") != acquired["ledger_sha256"]
            or any(observed.get(k) != plan.get(k) for k in ("selected", "candidate_span", "source_sha256"))):
        raise ValueError("최신 등록 거부 근거가 현재 후보·검사·원본과 다릅니다")
    return record


def close(repo: str, result: dict) -> dict:
    with oneshot._lock:
        spec = oneshot_spec.spec_of(repo)
        o = spec["oneshot"]
        if o.get("stage") != "build" or o.get("tests_head") != result["pins"]:
            raise ValueError("종료 보고의 빌드 단계 또는 고정 검사가 달라졌습니다")
        previous = o.get("terminal_result")
        history = o.get("terminal_history") or []
        detail = ("승인된 참조 경로 종결을 기록했습니다. T156 실패 · 일반 검사 미실행 · T129 미검증. "
                  "남은 요구사항의 방향을 알려 주거나 설계 재검토를 요청하세요." if result.get("closure") == OUTCOME else DETAIL)
        if previous == result:
            if o.get("working") == "build" and not o.get("stopped"):
                return oneshot_spec.saved(repo, oneshot={"working": None, "stopped": {
                    "state": "build", "reason": OUTCOME, "detail": detail}})
            return spec
        spec = oneshot_spec.saved(repo, oneshot={"working": None, "terminal_result": result,
                                  "terminal_history": [*history, previous] if previous else history,
                                  "stopped": {"state": "build", "reason": OUTCOME, "detail": detail}})
        reviewed = {r["review_key"] for r in o.get("retold") or [] if r.get("review_key")}
        key = result["evidence_sha256"]
        if result.get("closure") != OUTCOME and reviewed and key not in reviewed:
            from . import oneshot_stuck, oneshot_convergence as convergence
            if convergence.automatic_reviews(o) >= convergence.MAX_AUTO_REVIEWS:
                return oneshot_spec.saved(repo, oneshot={"stopped": {"state": "build", "reason": "design_input",
                    "review_key": key, "detail": detail + "\n" + convergence.INPUT}})
            oneshot_stuck.queue_review(spec, key, automatic=True)
            return oneshot_spec.spec_of(repo)
        return spec


def checked(path: Path, run, spec: dict, final: str, hide, why: str) -> bool | str:
    """True: the terminal turn is handled. `STALE`: the report names a diagnostic of an older source, and the build
    runs a fresh one as if the builder had asked for it. Otherwise the turn's refusal, `why` or this report's own,
    for the build's ordinary refusal path to tell the builder and count: a stop here left the builder unaware, and
    every resume repeated the same report (vtuber-ko-dub 2026-12-06)."""
    repo = spec["repo"]
    blocks = specs.blocks(final)[1]
    stopped = (spec["oneshot"].get("stopped") or {}).get("reason") == OUTCOME
    if stopped or any(b["name"] == "terminal-report" for b in blocks):
        try:
            # A turn that changed code owes `test-cleanup` too (vtuber-ko-dub 2026-12-06): it may ride along.
            blocks = [b for b in blocks if b["name"] != "test-cleanup"]
            if why or len(blocks) != 1 or blocks[0]["name"] != "terminal-report" or not isinstance(blocks[0].get("value"), dict):
                raise ValueError(why or "거부된 실행은 terminal-report 하나로만 보고할 수 있습니다 (test-cleanup 만 함께 둘 수 있습니다)")
            result = report(path, spec, blocks[0]["value"])
            if problem := oneshot_owner_data.close(repo, oneshot_spec.store(repo), getattr(run, "token", None)):
                raise ValueError(problem)
            close(repo, result)
        except (ValueError, OSError) as exc:
            if not stopped and isinstance(exc, Stale):
                specs.note(run, str(exc))
                return STALE
            if not stopped:
                return str(exc) or type(exc).__name__
            specs.note(run, masked(str(exc), hide))
        run.checked = True
        return True
    return why
