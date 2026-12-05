"""Close the R112 implementation turn from its retained, server-owned negative diagnostic."""

import json
import re
from pathlib import Path

from common import masked

from . import oneshot, oneshot_owner_data, specs, oneshot_measure_app, oneshot_repair_diagnostic as diagnostic, oneshot_spec

OUTCOME = "terminal_rejected"
TARGET = "R112"
MAINTENANCE = "server-terminal-reference-result"
HANDOFF = "docs/reference-acquisition-build-handoff.json"
DETAIL = "화자 4 등록 후보가 거부되어 구현 턴을 종료했습니다. 참조 분리 1/1회 소비 · T156 실패 · 일반 검사 미실행 · T129 미검증"


def review_context(path: Path, result: dict) -> str:
    if result.get("target") != TARGET or not (path / HANDOFF).is_file():
        return ""
    try:
        handoff = diagnostic.load(path / HANDOFF)
    except (OSError, ValueError) as exc:
        return f"\nProject design handoff unavailable: {exc}"
    if handoff.get("authorized_field_operation", {}).get("field_result", {}).get("candidate") != result["candidate"]:
        return ""
    return "\nProject design handoff: " + json.dumps(handoff.get("next_design_review") or {}, ensure_ascii=False)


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
    field = handoff.get("authorized_field_operation", {}).get("field_result", {})
    candidate, pins = field.get("candidate"), spec["oneshot"].get("tests_head")
    for rev in (candidate, pins):
        if not isinstance(rev, str) or not re.fullmatch(r"[0-9a-f]{40}", rev):
            raise ValueError("실행 후보와 고정 검사 커밋이 필요합니다")
    claimed = {"target": TARGET, "candidate": candidate, "outcome": OUTCOME}
    if ((request is not None and request != claimed) or field.get("registration_accepted") is not False
            or not handoff.get("remaining_status")):
        raise ValueError("보존한 등록 거부 결과와 보고가 일치하지 않습니다")
    app = oneshot_measure_app.folder(spec).resolve()
    folder = app / "agent/results/background-repair/gate" / candidate / pins
    receipt = diagnostic.load(folder / "completed.json")
    proof = folder / "producer/diagnostic.json"
    observed = diagnostic.load(proof)
    verdict = receipt.get("verdict") or {}
    build = observed.get("candidate") or {}
    if (receipt.get("head") != candidate or receipt.get("pins") != pins or verdict.get("head") != candidate
            or verdict.get("ok") is not False or verdict.get("code") != 1 or "gate_cases" in verdict
            or "the gate was not started" not in verdict.get("tail", "") or not observed.get("failures")
            or observed.get("t129") != "not_run" or receipt.get("diagnostic_sha256") != diagnostic.digest(proof)
            or build.get("candidate_id") != candidate or build.get("build_id") != diagnostic.build_id(path)):
        raise ValueError("현재 빌드와 일치하는 서버의 T156 거부 기록이 필요합니다")
    data = app / "data/background-recovery"
    approved = diagnostic.load(diagnostic.approved_ranges(data / "approved-ranges.json"))
    source, auth = approved["source_sha256"], approved["authorization_id"]
    reference = data / f"reference-acquisition-{source}.json"
    ledger = diagnostic.load(reference)
    record = Path(ledger.get("record_path") or "").resolve()
    if (ledger.get("state") != "spent" or ledger.get("source_sha256") != source
            or ledger.get("authorization_id") != auth + "-reference-only"
            or Path(ledger.get("ledger_path") or "") != reference or observed.get("source_sha256") != source
            or record.parent != (folder / "producer/media/stem-revisions/reference-acquisition").resolve()):
        raise ValueError("승인된 참조 분리 원장과 근거 위치가 일치하지 않습니다")
    acquired = diagnostic.load(record)
    calls = data / (diagnostic.RANGES_SHA256 + "-calls.json")
    history = diagnostic.load(calls)
    budget = observed.get("recovery_budget") or {}
    windows = acquired.get("window_evaluations") or []
    reason = field.get("worker_error")
    if (acquired.get("decision") != "rejected" or acquired.get("build_id") != build["build_id"]
            or not isinstance(reason, str) or not reason.startswith("ReferenceAcquisitionRejected:")
            or reason not in (acquired.get("reasons") or []) or reason not in verdict["tail"]
            or acquired.get("channel_passes") != 2 or len(windows) != 8
            or {(w.get("channel"), w.get("index")) for w in windows if w.get("state") == "completed"}
            != {(channel, index) for channel in range(2) for index in range(4)}
            or acquired.get("source_sha256") != source or acquired.get("authorization_id") != ledger["authorization_id"]
            or acquired.get("ledger_sha256") != diagnostic.digest(reference)
            or history.get("authorization_id") != auth or budget.get("authorization_id") != auth
            or not isinstance(history.get("calls"), list) or budget.get("consumed") != len(history["calls"])
            or budget.get("limit") != 42 or not (0 <= len(history["calls"]) <= 42)
            or not receipt.get("ledger") == budget.get("ledger_sha256") == diagnostic.digest(calls)):
        raise ValueError("참조 거부 근거 또는 WeSep 원장이 서버 기록과 일치하지 않습니다")
    return {**claimed, "build_id": build["build_id"], "pins": pins, "reason": reason, "evidence": str(record),
            "evidence_sha256": diagnostic.digest(record), "diagnostic": str(proof), "diagnostic_sha256": receipt["diagnostic_sha256"],
            "reference_ledger": str(reference), "reference_ledger_sha256": acquired["ledger_sha256"],
            "reference_consumed": 1, "wesep_consumed": budget["consumed"],
            "wesep_limit": 42, "wesep_ledger_sha256": receipt["ledger"],
            "checks": {"R112": OUTCOME, "T156": "failed", "ordinary_gate": "not_run", "T129": "not_run"}}


def close(repo: str, result: dict) -> dict:
    with oneshot._lock:
        spec = oneshot_spec.spec_of(repo)
        o = spec["oneshot"]
        if o.get("stage") != "build" or o.get("tests_head") != result["pins"]:
            raise ValueError("종료 보고의 빌드 단계 또는 고정 검사가 달라졌습니다")
        previous = o.get("terminal_result")
        history = o.get("terminal_history") or []
        if any(r["build_id"] == result["build_id"] for r in history) or (
                previous and previous["build_id"] == result["build_id"] and previous != result):
            raise ValueError("이미 보존한 종료 결과와 다릅니다")
        if previous == result:
            if o.get("working") == "build" and not o.get("stopped"):
                return oneshot_spec.saved(repo, oneshot={"working": None, "stopped": {
                    "state": "build", "reason": "design_input", "review_key": result["evidence_sha256"],
                    "detail": DETAIL + " 같은 후보입니다. 다른 입력이나 변경 조건을 알려 주세요."}})
            return spec
        spec = oneshot_spec.saved(repo, oneshot={"working": None, "terminal_result": result,
                                  "terminal_history": [*history, previous] if previous else history,
                                  "stopped": {"state": "build", "reason": OUTCOME, "detail": DETAIL}})
        if any(r.get("review_key") for r in o.get("retold") or []):
            from . import oneshot_stuck
            oneshot_stuck.queue_review(spec, result["evidence_sha256"])
            return oneshot_spec.spec_of(repo)
        return spec


def checked(path: Path, run, spec: dict, final: str, hide, why: str) -> bool:
    repo = spec["repo"]
    blocks = specs.blocks(final)[1]
    stopped = (spec["oneshot"].get("stopped") or {}).get("reason") == OUTCOME
    if stopped or any(b["name"] == "terminal-report" for b in blocks):
        try:
            if why or len(blocks) != 1 or blocks[0]["name"] != "terminal-report" or not isinstance(blocks[0].get("value"), dict):
                raise ValueError(why or "거부된 실행은 단독 terminal-report 로만 보고할 수 있습니다")
            result = report(path, spec, blocks[0]["value"])
            if problem := oneshot_owner_data.close(repo, oneshot_spec.store(repo), getattr(run, "token", None)):
                raise ValueError(problem)
            close(repo, result)
        except (ValueError, OSError) as exc:
            specs.note(run, masked(str(exc), hide))
            if not stopped:
                oneshot_spec.store(repo).stop("block", masked(str(exc), hide))
        run.checked = True
        return True
    return False
