import json
import os
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from main import oneshot_build, oneshot_reference_result as terminal, oneshot_repair_diagnostic as diagnostic
from main import oneshot_sheet as sheet, oneshot_spec, oneshot_stuck, specs
from test_main import no_machine_settings  # noqa: F401
from test_oneshot_repair_diagnostic import save
from test_oneshot_spec import DESIGN, world  # noqa: F401


@pytest.fixture
def field(world, monkeypatch):  # noqa: F811
    repo = "budget"
    candidate, pins = "a" * 40, "b" * 40
    monkeypatch.setattr(diagnostic, "required", lambda spec: spec["repo"] == repo)
    monkeypatch.setattr(specs, "dirty", lambda path: False)
    monkeypatch.setattr(oneshot_build, "pinned", lambda path, o: "")
    save(world / "worker/src/main.json", {})
    build = diagnostic.build_id(world)
    oneshot_spec.saved(repo, oneshot={"stage": "build", "working": "build", "tests_head": pins})
    spec = oneshot_spec.spec_of(repo)
    app = diagnostic.oneshot_measure_app.folder(spec)
    folder = app / "agent/results/background-repair/gate" / candidate / pins
    data = app / "data/background-recovery"
    approved = diagnostic.load(diagnostic.RANGES)
    source, auth = approved["source_sha256"], approved["authorization_id"]
    reference = data / f"reference-acquisition-{source}.json"
    record = folder / "producer/media/stem-revisions/reference-acquisition/record.json"
    save(reference, {"state": "spent", "source_sha256": source, "authorization_id": auth + "-reference-only",
                     "ledger_path": str(reference), "record_path": str(record)})
    reason = "ReferenceAcquisitionRejected: central activity includes a gap or another voice"
    save(record, {"decision": "rejected", "source_sha256": source, "build_id": build, "authorization_id": auth + "-reference-only",
                  "ledger_sha256": diagnostic.digest(reference), "channel_passes": 2, "reasons": [reason],
                  "window_evaluations": [dict(channel=c, index=i, state="completed") for c in (0, 1) for i in range(4)]})
    calls = data / (diagnostic.RANGES_SHA256 + "-calls.json")
    save(calls, {"authorization_id": auth, "calls": []})
    proof = folder / "producer/diagnostic.json"
    save(proof, {"candidate": {"candidate_id": candidate, "build_id": build}, "failures": [reason], "t129": "not_run",
                 "source_sha256": source, "recovery_budget": {"consumed": 0, "limit": 42, "authorization_id": auth,
                                                            "ledger_sha256": diagnostic.digest(calls)}})
    save(folder / "completed.json", {"head": candidate, "pins": pins, "ledger": diagnostic.digest(calls),
                                     "diagnostic_sha256": diagnostic.digest(proof), "verdict": {"ok": False, "code": 1,
                                     "tail": reason + "\nthe gate was not started", "head": candidate}})
    save(world / terminal.HANDOFF, {"authorized_field_operation": {"field_result": {"candidate": candidate,
                                    "registration_accepted": False, "worker_error": reason}},
                                    "remaining_status": {"T156": "failed", "ordinary_gate": "not started", "T129": "unverified"}})
    for module, name in ((diagnostic, "prepare"), (oneshot_build, "resume"), (oneshot_build, "judged"),
                         (oneshot_build, "unless_stopped")):
        monkeypatch.setattr(module, name, lambda *args, **kw: pytest.fail("unexpected new execution"))
    return world, reference, calls


@pytest.mark.parametrize("origin", ["builder", "maintenance"])
def test_terminal_rejection_survives_restart_duplicate_and_false_success(field, origin, monkeypatch):
    tree, reference, calls = field
    repo = "budget"
    before = (reference.read_bytes(), calls.read_bytes())
    spec = lambda: oneshot_spec.spec_of(repo)  # noqa: E731
    request = {"target": "R112", "outcome": "terminal_rejected", "candidate": "a" * 40}
    cleanup = '```test-cleanup\n{"audited":["worker/tests/test_a.py"],"removed":[]}\n```\n'   # owed by a code change
    final = cleanup + "```terminal-report\n" + json.dumps(request) + "\n```"
    run = SimpleNamespace(checked=False, passed=False)
    monkeypatch.setattr(specs, "note", lambda *args: None)
    if origin == "maintenance":
        value = dict(scope="maintenance", changes=[dict(id=terminal.MAINTENANCE, before="old", after="new")])
        approval = oneshot_stuck.word(spec(), value)
        oneshot_spec.saved(repo, escalations=[dict(escalation={"target": terminal.MAINTENANCE}, answer={"value": value})],
                           oneshot={"working": None, "told": [{"text": approval, "ts": 2}],
                                    "stopped": {"reason": "maintenance", "state": "build", "detail": approval}})
        oneshot_spec.resume(repo)
    else:
        assert oneshot_build.judged_turn(tree, run, spec(), final, "build", None, "") is None
        assert run.checked and not run.passed
    result = spec()["oneshot"]["terminal_result"]
    assert result["checks"] == {"R112": "terminal_rejected", "T156": "failed", "ordinary_gate": "not_run", "T129": "not_run"}
    assert result["reference_consumed"] == 1 and result["wesep_consumed"] == 0
    oneshot_spec.recover()
    assert spec()["oneshot"]["terminal_result"] == result
    success = '```done-report\n{"items":[{"item":"R112","pass":true}]}\n```'
    for text in (final, final + "\n" + success, success):
        assert oneshot_build.judged_turn(tree, run, spec(), text, "build", None, "") is None
        o = spec()["oneshot"]
        assert o["terminal_result"] == result and o["stopped"]["reason"] == terminal.OUTCOME
        assert o["stage"] == "build" and o["working"] is None and not run.passed
    assert oneshot_build.built(tree, run, spec(), success)
    assert (reference.read_bytes(), calls.read_bytes()) == before


def test_report_after_a_source_change_runs_a_fresh_diagnostic(field, monkeypatch):
    # vtuber-ko-dub 2026-12-06: the builder changed worker/src after the diagnostic, then reported that old run; the
    # refusal stopped the run and every resume repeated the report. The server now runs the new diagnostic itself.
    tree, _, _ = field
    save(tree / "worker/src/main.json", {"changed": True})
    sent, ran = [], []
    monkeypatch.setattr(specs, "note", lambda *args: None)
    monkeypatch.setattr(oneshot_build, "unless_stopped", lambda run, repo, then: sent.append(repo))
    monkeypatch.setattr(oneshot_build, "pinned", lambda path, o: "")
    monkeypatch.setattr(diagnostic, "prepare", lambda path, run, spec, head: ran.append(head) or {
        "ok": False, "reason": "exit 1", "tail": "ReferenceAcquisitionRejected: new\nthe gate was not started"})
    run = SimpleNamespace(checked=False, passed=False, halt=threading.Event())
    final = '```terminal-report\n{"target":"R112","outcome":"terminal_rejected","candidate":"' + "a" * 40 + '"}\n```'
    oneshot_build.judged_turn(tree, run, oneshot_spec.spec_of("budget"), final, "build", None, "")
    o = oneshot_spec.spec_of("budget")["oneshot"]
    assert ran == [oneshot_build.head(tree)] and sent == ["budget"]
    assert not o.get("stopped") and "terminal_result" not in o
    assert "ReferenceAcquisitionRejected: new" in run.stop_detail
    # The same stale report again, once this source's diagnostic is retained: refused, never run a second time.
    spec = oneshot_spec.spec_of("budget")
    folder = diagnostic.oneshot_measure_app.folder(spec) / "agent/results/background-repair/gate"
    folder = folder / ran[0] / spec["oneshot"]["tests_head"] / "attempts" / ("d" * 32)
    started = {"candidate": {"build_id": diagnostic.build_id(tree)}}   # `prepare` writes it before the producer runs
    save(folder / "options.json", started)
    save(folder / "producer/diagnostic.json", started)
    oneshot_build.judged_turn(tree, run, spec, final, "build", None, "")
    assert len(ran) == 1 and sent == ["budget", "budget"] and "field_result" in run.stop_detail
    # Review round 2: a later execution of the same source that failed before writing any diagnostic counts too.
    failed = folder.parent / ("e" * 32) / "options.json"
    save(failed, started)
    os.utime(failed, (failed.stat().st_atime, failed.stat().st_mtime + 60))
    oneshot_build.judged_turn(tree, run, spec, final, "build", None, "")
    assert len(ran) == 1 and "남기지 못했습니다" in run.stop_detail and "field_result" not in run.stop_detail


def test_unbound_or_changed_evidence_never_closes_the_turn(field):
    tree, _, calls = field
    spec = oneshot_spec.spec_of("budget")
    with pytest.raises(ValueError):
        terminal.report(tree, spec, {"target": "R112", "candidate": "f" * 40, "outcome": terminal.OUTCOME})
    calls.write_text("{}", encoding="utf8")
    with pytest.raises(ValueError):
        terminal.report(tree, spec)
    assert "terminal_result" not in oneshot_spec.spec_of("budget")["oneshot"]


def test_packaged_terminal_report_checks_the_retained_approval_digest(field, monkeypatch):
    tree, reference, _ = field
    retained = reference.with_name("approved-ranges.json")
    retained.write_bytes(diagnostic.RANGES.read_bytes())
    monkeypatch.setattr(diagnostic, "RANGES", tree / "absent-in-package.json")
    spec = oneshot_spec.spec_of("budget")
    assert terminal.report(tree, spec)["outcome"] == terminal.OUTCOME
    retained.write_bytes(retained.read_bytes() + b" ")
    with pytest.raises(ValueError, match="SHA-256"):
        terminal.report(tree, spec)


def test_recorded_execution_history_is_valid_without_spending_a_right(field):
    tree, reference, _ = field
    ledger = diagnostic.load(reference)
    save(reference, {**ledger, "state": "recorded"})
    record = Path(ledger["record_path"])
    save(record, {**diagnostic.load(record), "ledger_sha256": diagnostic.digest(reference)})
    result = terminal.report(tree, oneshot_spec.spec_of("budget"))
    assert result["outcome"] == terminal.OUTCOME and result["reference_ledger_sha256"] == diagnostic.digest(reference)


def test_saved_rejection_opens_design_review_once_and_carries_project_evidence(field, monkeypatch):
    tree, reference, calls = field
    before = reference.read_bytes(), calls.read_bytes()
    spec = oneshot_spec.spec_of("budget")
    result = terminal.report(tree, spec)
    terminal.close("budget", result)
    handoff = diagnostic.load(tree / terminal.HANDOFF)
    save(tree / terminal.HANDOFF, {**handoff, "next_design_review": {"observation": "three trailing silent frames"}})
    # The worker boundary is stubbed. Exercise the real decision, persistence and duplicate checks.
    started = []
    monkeypatch.setattr(oneshot_stuck.oneshot_tell, "start", lambda store: started.append(store.key))
    choice = oneshot_stuck.ReviewDecision(key=result["evidence_sha256"])
    view = oneshot_stuck.design_review("budget", choice)
    assert started == ["spec:budget"] and view["oneshot"]["terminal_result"] == result
    assert "three trailing silent frames" in view["oneshot"]["tell_pending"][0]["text"]
    with pytest.raises(HTTPException):
        oneshot_stuck.design_review("budget", choice)
    assert before == (reference.read_bytes(), calls.read_bytes())


def test_new_rejection_retains_history_and_allows_another_attempt_of_the_same_build(field, monkeypatch):
    tree, _, _ = field
    first = terminal.report(tree, oneshot_spec.spec_of("budget"))
    terminal.close("budget", first)
    oneshot_spec.saved("budget", oneshot={"working": "build", "stopped": None,
                       "retold": [{"words": ["review"], "review_key": first["evidence_sha256"], "changed": ["R1"]}]})
    second = {**first, "candidate": "c" * 40, "build_id": "d" * 64, "evidence_sha256": "e" * 64}
    monkeypatch.setattr(oneshot_stuck.oneshot_tell, "start", lambda store: None)
    o = terminal.close("budget", second)["oneshot"]
    assert o["terminal_history"] == [first] and o["terminal_result"] == second
    assert o["tell_pending"][0]["review_key"] == second["evidence_sha256"]
    third = {**second, "evidence_sha256": "f" * 64}
    assert terminal.close("budget", third)["oneshot"]["terminal_history"] == [first, second]


def test_explicit_resume_preserves_the_rejection_and_starts_a_new_build_turn(field, monkeypatch):
    tree, reference, calls = field
    before = reference.read_bytes(), calls.read_bytes()
    result = terminal.report(tree, oneshot_spec.spec_of("budget"))
    terminal.close("budget", result)
    started = []
    monkeypatch.setattr(oneshot_build, "resume", lambda repo: started.append(repo))
    o = oneshot_spec.resume("budget")["oneshot"]
    assert started == ["budget"] and o["working"] == "build" and o["stopped"] is None
    assert o["terminal_result"] == result and before == (reference.read_bytes(), calls.read_bytes())


def selection_field(field, attempt=False):
    tree, _, _ = field
    spec = oneshot_spec.spec_of("budget")
    original = terminal.report(tree, spec)
    terminal.close("budget", original)
    candidate, pins = "c" * 40, spec["oneshot"]["tests_head"]
    folder = diagnostic.oneshot_measure_app.folder(spec) / "agent/results/background-repair/gate" / candidate / pins
    if attempt:
        folder /= "attempts/" + "d" * 32
    reason = "ReferenceAcquisitionRejected: a word is uncertain"
    source = diagnostic.load(diagnostic.RANGES)["source_sha256"]
    plan = dict(selection_build_id=original["build_id"], selection_pins=pins, source_sha256=source,
                selected={"revision": 2}, candidate_span={"start_sample": 1, "end_sample": 10})
    evidence = folder / "producer/smoke/work/recovery-enrollments/retained-selection/rejected.json"
    save(evidence, {**plan, "plan": plan, "source_kind": "retained_reference_selection", "decision": "rejected",
                    "complete": False, "reasons": [reason], "failed_checks": [reason],
                    "acquisition_record_path": original["evidence"], "acquisition_record_sha256": original["evidence_sha256"],
                    "acquisition_ledger_sha256": original["reference_ledger_sha256"]})
    previous = diagnostic.oneshot_measure_app.folder(spec) / "agent/results/background-repair/gate" / original["candidate"] / pins
    proof = folder / "producer/diagnostic.json"
    observed = diagnostic.load(previous / "producer/diagnostic.json")
    save(proof, {**observed, "candidate": {"candidate_id": candidate, "build_id": original["build_id"]}})
    receipt = diagnostic.load(previous / "completed.json")
    save(folder / "completed.json", {**receipt, "head": candidate, "diagnostic_sha256": diagnostic.digest(proof),
                                   "verdict": {**receipt["verdict"], "head": candidate,
                                               "tail": reason + "\nthe gate was not started"}})
    handoff = diagnostic.load(tree / terminal.HANDOFF)
    latest = dict(candidate=candidate, outcome=terminal.OUTCOME, build_id=original["build_id"], pins=pins, reason=reason,
                  source_sha256=source, evidence={"path": str(evidence), "sha256": diagnostic.digest(evidence)},
                  diagnostic={"path": str(proof), "sha256": diagnostic.digest(proof)})
    save(tree / terminal.HANDOFF, {**handoff, "field_result": latest})
    return spec, original, folder, evidence, latest, handoff


@pytest.mark.parametrize("attempt", [False, True])
def test_latest_selection_rejection_uses_its_receipt_and_preserves_the_acquisition(field, attempt):
    tree, reference, calls = field
    before = reference.read_bytes(), calls.read_bytes()
    spec, original, folder, evidence, latest, handoff = selection_field(field, attempt)
    candidate, reason = latest["candidate"], latest["reason"]
    request = dict(target="R112", candidate=candidate, outcome=terminal.OUTCOME)
    result = terminal.report(tree, spec, request)
    assert result["candidate"] == candidate and result["reason"] == reason
    assert result["evidence"] == str(evidence.resolve())
    assert terminal.close("budget", result)["oneshot"]["terminal_history"] == [original]
    assert before == (reference.read_bytes(), calls.read_bytes())
    with pytest.raises(ValueError):
        terminal.report(tree, spec, {**request, "candidate": original["candidate"]})
    # vtuber-ko-dub 2026-12-06: the product wrote the pins it was coded against and both failed checks, joined
    both = reason + "; ReferenceAcquisitionRejected: reference length or background contrast failed"
    extra = both + "; ReferenceAcquisitionRejected: other"   # in the tail, never in the record
    stale = {**diagnostic.load(evidence), "reasons": both.split("; "), "failed_checks": both.split("; ")}
    stale["selection_pins"] = stale["plan"]["selection_pins"] = "e" * 40
    save(evidence, stale)
    latest.update(reason=both, evidence={"path": str(evidence), "sha256": diagnostic.digest(evidence)})
    save(folder / "completed.json", {**diagnostic.load(folder / "completed.json"), "verdict": {
        **diagnostic.load(folder / "completed.json")["verdict"], "tail": extra + "\nthe gate was not started"}})
    save(tree / terminal.HANDOFF, {**handoff, "field_result": latest})
    assert terminal.report(tree, spec, request)["reason"] == both
    save(tree / terminal.HANDOFF, {**handoff, "field_result": {**latest, "reason": extra}})
    with pytest.raises(ValueError, match="최신 등록 거부 근거가 현재"):
        terminal.report(tree, spec, request)
    save(evidence, {**stale, "selection_build_id": "f" * 64})
    latest["evidence"]["sha256"] = diagnostic.digest(evidence)
    save(tree / terminal.HANDOFF, {**handoff, "field_result": latest})
    with pytest.raises(ValueError):
        terminal.report(tree, spec, request)


@pytest.fixture
def closed_field(field, monkeypatch):
    from main import oneshot_pins
    tree, _, _ = field
    spec, original, folder, evidence, latest, handoff = selection_field(field, attempt=True)
    save(evidence, {**diagnostic.load(evidence), "checks": {"complete": True}})
    latest["evidence"]["sha256"] = diagnostic.digest(evidence)
    save(tree / terminal.HANDOFF, {**handoff, "field_result": latest,
                                  "terminal_closure_implementation": {"effect": "ReferenceSelectionClosed"}})
    contract = "worker/tests/contract.json"
    save(tree / contract, {"assertions": "unchanged"})
    specs.sh(["git", "add", "."], tree)
    assert specs.sh(["git", "commit", "-m", "Pin the contract"], tree).returncode == 0
    pins = oneshot_build.head(tree)
    save(tree / "worker/src/main.json", {"terminal": "ReferenceSelectionClosed"})
    specs.sh(["git", "add", "."], tree)
    assert specs.sh(["git", "commit", "-m", "Implement approved closure"], tree).returncode == 0
    implementation = oneshot_build.head(tree)
    save(tree / "docs/note.json", {"preserved": True})
    specs.sh(["git", "add", "."], tree)
    assert specs.sh(["git", "commit", "-m", "Record implementation"], tree).returncode == 0
    spec = oneshot_spec.saved("budget", oneshot={"tests_head": pins, "contract": [contract],
        "working": None, "stopped": {"state": "build", "reason": "maintenance", "detail": "closure"},
        "design": {**sheet.parsed(DESIGN), "modules": [{"id": "M4", "name": "Reference selection", "stores": "",
            "contract": "R112::terminal-rejection: ReferenceSelectionClosed", "inputs": {}, "outputs": {},
            "errors": [], "state": "", "calls": []}]},
        "retold": [{"review_key": original["evidence_sha256"], "changed": ["M4"]}]})
    monkeypatch.setattr(specs, "dirty", lambda path: bool(specs.status(path).stdout.strip()))
    monkeypatch.setattr(oneshot_build, "pinned", oneshot_pins.pinned)
    monkeypatch.setattr(oneshot_stuck, "queue_review", lambda *a, **k: pytest.fail("closure must not auto-review"))
    return field, spec, latest, implementation


@pytest.mark.parametrize("origin", ["builder", "maintenance", "producing"])
def test_cross_pin_completed_rejection_closes_on_current_implementation(closed_field, origin):
    field, spec, latest, implementation = closed_field
    tree, reference, calls = field
    preserved = {p: p.read_bytes() for p in (reference, calls, Path(latest["diagnostic"]["path"]), Path(latest["evidence"]["path"]))}
    request = None if origin == "maintenance" else dict(target="R112", outcome=terminal.OUTCOME,
        candidate=implementation if origin == "builder" else latest["candidate"])
    if request is None:
        value = dict(scope="maintenance", changes=[dict(id=terminal.MAINTENANCE, before="old", after="new")])
        approval = oneshot_stuck.word(spec, value)
        oneshot_spec.saved("budget", escalations=[dict(escalation={"target": terminal.MAINTENANCE}, answer={"value": value})],
            oneshot={"told": [{"text": approval, "ts": 2}], "stopped": {"reason": "maintenance", "state": "build", "detail": approval}})
        oneshot_spec.resume("budget")
        result = oneshot_spec.spec_of("budget")["oneshot"]["terminal_result"]
    else:
        run = SimpleNamespace(checked=False, passed=False)
        final = "```terminal-report\n" + json.dumps(request) + "\n```"
        assert oneshot_build.judged_turn(tree, run, spec, final, "build", None, "") is None
        assert run.checked and not run.passed
        result = oneshot_spec.spec_of("budget")["oneshot"]["terminal_result"]
    assert result["closure"] == terminal.OUTCOME
    assert result["candidate"] == (request["candidate"] if request else oneshot_build.head(tree))
    assert result["pins"] == spec["oneshot"]["tests_head"] != result["producing_pins"] == latest["pins"]
    assert result["build_id"] == diagnostic.build_id(tree) != result["producing_build_id"] == latest["build_id"]
    assert result["producing_candidate"] == latest["candidate"]
    assert result["checks"] == {"R112": terminal.OUTCOME, "T156": "failed", "ordinary_gate": "not_run", "T129": "not_run"}
    terminal.close("budget", result)
    oneshot_spec.recover()
    o = oneshot_spec.spec_of("budget")["oneshot"]
    assert o["stopped"]["reason"] == terminal.OUTCOME and not o.get("tell_pending") and not o.get("working")
    assert all(p.read_bytes() == contents for p, contents in preserved.items())


def test_closed_review_context_keeps_current_direction_and_producing_identity(closed_field):
    field, spec, latest, _ = closed_field
    tree, _, _ = field
    result = terminal.report(tree, spec)
    handoff = diagnostic.load(tree / terminal.HANDOFF)
    handoff["next_design_review"] = {"obsolete": "evaluate the rejected interval again"}
    handoff["remaining_status"]["follow_up"] = "T156 and R110 still need owner direction"
    save(tree / terminal.HANDOFF, handoff)
    context = terminal.review_context(tree, result)
    assert "ReferenceSelectionClosed" in context and "R110" in context and "obsolete" not in context
    assert result["candidate"] != latest["candidate"] == result["producing_candidate"]


def test_rejection_already_reviewed_does_not_call_the_queue(field, monkeypatch):
    tree, _, _ = field
    result = terminal.report(tree, oneshot_spec.spec_of("budget"))
    oneshot_spec.saved("budget", oneshot={"retold": [{"review_key": result["evidence_sha256"]}]})
    monkeypatch.setattr(oneshot_stuck, "queue_review", lambda *a, **k: pytest.fail("duplicate review"))
    o = terminal.close("budget", result)["oneshot"]
    assert o["stopped"]["reason"] == terminal.OUTCOME and not o.get("tell_pending")


@pytest.mark.parametrize("damage", ["dirty", "pins", "unrelated", "older_source", "ignored_source", "root", "receipt", "diagnostic", "selection", "acquisition", "wesep", "passed", "gate_cases", "incomplete", "unapproved"])
def test_terminal_closure_preserves_trust_boundaries(closed_field, damage):
    field, spec, latest, implementation = closed_field
    tree, reference, calls = field
    proof, evidence = Path(latest["diagnostic"]["path"]), Path(latest["evidence"]["path"])
    handoff = diagnostic.load(tree / terminal.HANDOFF)
    request = dict(target="R112", outcome=terminal.OUTCOME, candidate=implementation)
    if damage in ("dirty", "pins"):
        save(tree / ("worker/tests/contract.json" if damage == "pins" else "new.json"), {"tampered": True})
        if damage == "pins":
            specs.sh(["git", "add", "."], tree)
            specs.sh(["git", "commit", "-m", "Change pins"], tree)
    elif damage == "ignored_source":
        (tree / ".gitignore").write_text("worker/src/generated.json\n", encoding="utf-8")
        specs.sh(["git", "add", "."], tree)
        specs.sh(["git", "commit", "-m", "Ignore generated source"], tree)
        save(tree / "worker/src/generated.json", {"compiled": "additional source"})
    elif damage in ("unrelated", "older_source"):
        request["candidate"] = "f" * 40 if damage == "unrelated" else spec["oneshot"]["tests_head"]
    elif damage == "unapproved":
        spec["oneshot"]["design"] = {}
        request["candidate"] = latest["candidate"]
    elif damage in ("receipt", "passed", "gate_cases"):
        receipt = diagnostic.load(proof.parent.parent / "completed.json")
        if damage == "receipt":
            receipt["pins"] = spec["oneshot"]["tests_head"]
        else:
            receipt["verdict"].update({"ok": True} if damage == "passed" else {"gate_cases": []})
        save(proof.parent.parent / "completed.json", receipt)
    elif damage == "incomplete":
        save(evidence, {**diagnostic.load(evidence), "checks": {"complete": False}})
        handoff["field_result"]["evidence"]["sha256"] = diagnostic.digest(evidence)
        save(tree / terminal.HANDOFF, handoff)
        specs.sh(["git", "add", "."], tree)
        specs.sh(["git", "commit", "-m", "Retain incomplete result"], tree)
    elif damage == "root":
        handoff["field_result"]["diagnostic"]["path"] = str(tree / "producer/diagnostic.json")
        save(tree / terminal.HANDOFF, handoff)
        specs.sh(["git", "add", "."], tree)
        specs.sh(["git", "commit", "-m", "Retain unrelated proof"], tree)
    else:
        damaged = {"diagnostic": proof, "selection": evidence, "acquisition": Path(diagnostic.load(reference)["record_path"]), "wesep": calls}[damage]
        save(damaged, {})
    with pytest.raises((ValueError, OSError)):
        terminal.report(tree, spec, request)
