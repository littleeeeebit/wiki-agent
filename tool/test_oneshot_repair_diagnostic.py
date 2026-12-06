import hashlib
import json
import threading
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest

from main import oneshot_answers, oneshot_build, oneshot_measure, oneshot_repair_diagnostic as diagnostic, specs


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def test_registration_preserves_an_existing_file_and_leaves_no_partial_copy(tmp_path):
    path = tmp_path / "registered.json"
    diagnostic.install(path, b"original")
    diagnostic.install(path, b"different")
    assert path.read_bytes() == b"original" and list(tmp_path.iterdir()) == [path]


@pytest.fixture
def approved(tmp_path, monkeypatch):
    spec = {"repo": "vtuber-ko-dub", "id": "oneshot-initial",
            "oneshot": {"cases": [diagnostic.PIN], "tests_head": "b" * 40,
                        "told": [{"ts": diagnostic.APPROVAL, "text": "Authorize bounded WeSep"}]}}
    app = tmp_path / "measure-app"
    monkeypatch.setattr(diagnostic.oneshot_measure_app, "folder", lambda _: app)
    with pytest.raises(diagnostic.MissingHistory):
        diagnostic.authority(app / "data", spec)
    ranges = app / "data/background-recovery/approved-ranges.json"
    frozen, sha = diagnostic.load(ranges), diagnostic.digest(ranges)
    ledger = ranges.with_name(sha + "-calls.json")
    identity = frozen["authorization_id"]
    anchor = ranges.with_name("recovery-" + hashlib.sha256(identity.encode()).hexdigest())
    assert not ledger.exists() and not anchor.exists() and not (app / "data/recovery-authorization.json").exists()
    save(anchor, {"manifest": sha, "ledger": str(ledger.resolve()), "authorization_id": identity})
    save(ledger, {"authorization_id": identity, "calls": [{"call_ordinal": 1, "key": "prior", "state": "reserved",
                                                           "job_id": "j1", "target_id": "speaker", "channel": 0}]})
    return spec, app, ledger


def test_only_the_registered_run_and_exact_pin_request_this_diagnostic(approved):
    spec, _, _ = approved
    assert diagnostic.required(spec)
    assert not diagnostic.required({**spec, "id": "new-run"})
    assert not diagnostic.required({**spec, "oneshot": {"cases": [diagnostic.PIN[:2]]}})
    assert specs.blocks(diagnostic.REQUEST)[1] == [{"name": "pre-gate-diagnostic", "value": {"test": "T156"}}]
    assert diagnostic.requested(spec, diagnostic.REQUEST)
    assert not diagnostic.requested(spec, diagnostic.REQUEST * 2)


def test_approved_measurement_binding_removes_only_the_exact_pre_gate_requirement(approved):
    spec, _, _ = approved
    classname, name, file = diagnostic.PIN
    test = {"id": "T156", "test_name": name,
            "after_measure": {"episode": "dub13", "classname": classname, "file": file}}
    spec["oneshot"]["design"] = {"tests": [test]}
    assert not diagnostic.required(spec) and not diagnostic.requested(spec, diagnostic.ASKED)
    test["after_measure"]["file"] = "other.rs"
    assert diagnostic.required(spec)


def test_existing_authority_and_call_identity_survive_preparation(approved):
    spec, app, ledger = approved
    before = ledger.read_bytes()
    auth, selected = diagnostic.authority(app / "data", spec)
    assert selected == ledger and ledger.read_bytes() == before
    assert len(auth["fixed_ranges"]) == 14 and auth["max_extraction_calls"] == 42
    spec["oneshot"]["told"] = []
    with pytest.raises(ValueError, match="승인 기록"):
        diagnostic.authority(app / "data", spec)


def test_builder_can_request_the_server_diagnostic_before_its_done_report(approved, monkeypatch, tmp_path):
    spec, _, _ = approved
    monkeypatch.setattr(oneshot_answers, "unchanged", lambda *args: "")
    monkeypatch.setattr(oneshot_build, "pinned", lambda *args: "")
    monkeypatch.setattr(oneshot_build, "head", lambda tree: "a" * 40)
    report = tmp_path / "gate-evidence.json"
    save(report, {})
    monkeypatch.setattr(diagnostic, "prepare", lambda *args: {"ok": True, "head": "a" * 40, "diagnostic": str(report),
                                                              "diagnostic_sha256": diagnostic.digest(report),
                                                              "gate_cases": [(*diagnostic.PIN, "passed")]})
    monkeypatch.setattr(specs, "dirty", lambda p: False)
    response = oneshot_build.built(tmp_path, SimpleNamespace(), spec, diagnostic.REQUEST)
    assert isinstance(response, oneshot_answers.Again) and str(report) in response


@pytest.mark.parametrize("defect", ["ranges", "anchor", "ordinal"])
def test_bad_bindings_are_refused_before_a_call(approved, defect):
    spec, app, ledger = approved
    folder = ledger.parent
    if defect == "ranges":
        path = folder / "approved-ranges.json"
        value = diagnostic.load(path)
        value["fixed_ranges"][0]["core"]["start_sample"] += 1
    elif defect == "anchor":
        path = next(folder.glob("recovery-*"))
        value = {**diagnostic.load(path), "ledger": "different"}
    else:
        path, value = ledger, diagnostic.load(ledger)
        value["calls"] = [{**value["calls"][0], "call_ordinal": i + 1, "key": str(i)} for i in range(2)]
        if defect == "ordinal":
            value["calls"][1]["call_ordinal"] = 1
    save(path, value)
    with pytest.raises(ValueError):
        diagnostic.authority(app / "data", spec)


def test_call_history_has_no_exhaustible_allowance_and_keeps_repeated_jobs(approved):
    spec, app, ledger = approved
    value = diagnostic.load(ledger)
    value["calls"] = [{**value["calls"][0], "call_ordinal": i + 1} for i in range(45)]
    save(ledger, value)
    before = ledger.read_bytes()
    assert diagnostic.authority(app / "data", spec)[1] == ledger
    assert ledger.read_bytes() == before


@pytest.mark.parametrize("outcome", ["ready", "gate-failure", "unverified", "mismatch", "missing-case", "cancelled",
                                     "retry-success"])
def test_producer_owns_one_gate_and_reuses_successful_retry_receipt(approved, monkeypatch, tmp_path, outcome):
    spec, app, ledger = approved
    head = "a" * 40
    raw = tmp_path / "cached"
    raw.write_bytes(b"test source")
    frozen = diagnostic.load(diagnostic.RANGES)
    frozen["source_sha256"] = diagnostic.digest(raw)
    local = tmp_path / "fixture-ranges.json"
    save(local, frozen)
    monkeypatch.setattr(diagnostic, "RANGES", local)
    monkeypatch.setattr(diagnostic, "RANGES_SHA256", diagnostic.digest(local))
    folder = ledger.parent
    (folder / "approved-ranges.json").write_bytes(local.read_bytes())
    sha = diagnostic.digest(local)
    ledger = ledger.rename(folder / (sha + "-calls.json"))
    anchor = next(folder.glob("recovery-*"))
    save(anchor, {**diagnostic.load(anchor), "manifest": sha, "ledger": str(ledger.resolve())})
    cached = app / "agent/results/background-repair/rerun1/input"
    save(cached / "received.json", {"audio": {"file": "audio.webm", "duration_ms": 92061}})
    (cached / "audio.webm").write_bytes(raw.read_bytes())
    snapshot = cached.parents[1] / "readonly-20261204b/before.json"
    save(snapshot, {str(p.relative_to(cached.parent)): diagnostic.digest(p) for p in cached.iterdir()})
    monkeypatch.setattr(diagnostic, "SNAPSHOT_SHA256", diagnostic.digest(snapshot))
    monkeypatch.setattr(oneshot_build, "head", lambda p: head)
    source = tmp_path / "crates/core/src/lib.rs"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"source")
    monkeypatch.setattr(specs, "dirty", lambda p: False)
    monkeypatch.setattr(diagnostic.gpu_queue, "launched", lambda *a, **k: nullcontext())
    monkeypatch.setattr(oneshot_measure, "planned", lambda *a: {})
    monkeypatch.setattr(oneshot_measure, "env_of", lambda *a: ({}, {}))
    monkeypatch.setattr(specs, "note", lambda *a: None)
    run = SimpleNamespace(halt=threading.Event())
    o = spec["oneshot"]
    gate = diagnostic.RUNNER.replace("{report}", oneshot_build.REPORT)
    o.update(runner=diagnostic.RUNNER, gate=gate)
    monkeypatch.setattr(oneshot_build, "pinned", lambda *a: "")
    exe = tmp_path / "target/debug/vtuber-smoke.exe"
    exe.parent.mkdir(parents=True)
    events = []

    def execute(path, commands, halt, note, *, argv, expect, **kw):
        assert expect == head and path == tmp_path
        events.append(argv[0])
        code, tail = 0, ""
        if argv[0] == "cargo":
            assert argv[1] == "build"
            exe.write_bytes(b"built executable")
        else:
            assert argv[1] == "scripts/background-repair-gate.mjs" and Path(argv[2]).is_absolute()
            options = diagnostic.load(Path(argv[2]))
            out = Path(options["out"])
            assert not out.exists() and Path(options["input"]) == cached
            candidate = options["candidate"]
            assert candidate == {"candidate_id": head, "build_id": diagnostic.build_id(path),
                                 "executable_sha256": diagnostic.digest(exe)}
            assert diagnostic.EVIDENCE not in kw["env"]
            evidence = out / "diagnostic.json"
            if outcome == "cancelled":
                save(out / "diagnostic-run.json", options)
                halt.set()
                return {"ok": False, "code": None, "reason": "stopped", "tail": "", "head": head}
            save(evidence, {"build_id": candidate["build_id"], "source_sha256": frozen["source_sha256"],
                            "recovery_ledger": {"sha256": diagnostic.digest(ledger)}, "failures": [], "unverified": []})
            if outcome == "unverified" or (outcome == "retry-success" and events.count("node") == 1):
                code, tail = 1, "short diagnostic failed or remains unverified; the gate was not started"
            else:
                code = 7 if outcome == "gate-failure" else 0
                case = '<testcase classname="%s" name="%s" file="%s"/>' % tuple(diagnostic.PIN)
                Path(options["gate_report"]).write_text("<testsuite>" + ("" if outcome == "missing-case" else case)
                                                       + "</testsuite>", encoding="utf-8")
                tail = json.dumps({"candidate": {} if outcome == "mismatch" else candidate, "diagnostic": str(evidence),
                                   "exit_code": code, "measured_pass": False})
        return {"ok": code == 0, "code": code, "tail": tail, "head": head, "reason": "" if not code else "failed"}

    monkeypatch.setattr(specs, "judge", execute)
    def run_gate():
        return oneshot_build.judged(tmp_path, run, spec, [gate], {})
    if outcome == "cancelled":
        with pytest.raises(ValueError, match="중단"):
            run_gate()
        run.halt.clear()
        with pytest.raises(ValueError, match="중단"):
            run_gate()
        assert events == ["cargo", "node", "cargo", "node"] and len(diagnostic.load(ledger)["calls"]) == 1
        return
    verdict = run_gate()
    if outcome == "retry-success":
        assert not verdict["ok"]
        assert run_gate()["ok"]
        receipts = list(app.rglob("completed.json"))
        assert len(receipts) == 2
        original = next(receipt for receipt in receipts if "attempts" not in receipt.parts)
        before = original.read_bytes()
        assert run_gate()["ok"]
        assert original.read_bytes() == before
        assert events == ["cargo", "node", "cargo", "node"]
        attempt = next(receipt for receipt in receipts if "attempts" in receipt.parts)
        save(attempt.parent / "producer/diagnostic.json", {"changed": True})
        with pytest.raises(ValueError, match="보관한 검사 결과"):
            run_gate()
        return
    assert verdict["ok"] == (outcome in ("ready", "missing-case"))
    assert verdict["code"] == (7 if outcome == "gate-failure" else 1 if outcome == "unverified" else 0)
    if verdict["ok"]:
        assert bool(oneshot_build.held(tmp_path, run, spec, verdict)) == (outcome == "missing-case")
    assert run_gate()["ok"] == verdict["ok"]
    assert events == ["cargo", "node"] * (1 if verdict["ok"] else 2)
    if not verdict["ok"]:
        assert len(list(app.rglob("completed.json"))) == 2
    assert not list(app.rglob("gate.xml"))
    save(ledger, {**diagnostic.load(ledger), "calls": []})
    with pytest.raises(ValueError, match="원장"):
        run_gate()
