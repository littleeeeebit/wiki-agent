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
    monkeypatch.setattr(diagnostic, "prepare", lambda *args: report)
    response = oneshot_build.built(tmp_path, SimpleNamespace(), spec, diagnostic.REQUEST)
    assert isinstance(response, oneshot_answers.Again) and str(report) in response


@pytest.mark.parametrize("defect", ["ranges", "anchor", "ordinal", "budget"])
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
        value["calls"] = [{**value["calls"][0], "call_ordinal": i + 1, "key": str(i)}
                          for i in range(43 if defect == "budget" else 2)]
        if defect == "ordinal":
            value["calls"][1]["call_ordinal"] = 1
    save(path, value)
    with pytest.raises(ValueError):
        diagnostic.authority(app / "data", spec)


def test_render_bound_checks_keep_the_original_ranges_on_failure(approved):
    spec, app, _ = approved
    auth, _ = diagnostic.authority(app / "data", spec)
    first, second = auth["fixed_ranges"][:2]
    audio = {"sample_rate": 44100, "sha256": "artifact"}
    evidence = {"render_revision": 4, "complete": True, "audio": audio, "checked_ranges": [first["core"], second["core"]],
                "residual_speech": [{"span": second["core"]}], "uncertain": []}
    report = {"render_evidence": [{"render_revision": 4, "reconciliation": "matched", "background": [audio]}],
              "background_evidence": [evidence], "reported_spans": [], "unverified": []}
    diagnostic.link_ranges(report, auth)
    assert [s["range_id"] for s in report["reported_spans"]] == [f["id"] for f in auth["fixed_ranges"]]
    assert [s["verdict"] for s in report["reported_spans"]] == ["resolved", *["unverified"] * 13]
    report["render_evidence"].clear()
    report["reported_spans"].clear()
    diagnostic.link_ranges(report, auth)
    assert all(s["verdict"] == "unverified" for s in report["reported_spans"])


@pytest.mark.parametrize("outcome", ["ready", "cancelled", "failed"])
def test_gate_uses_one_diagnostic_and_preserves_interrupted_attempts(approved, monkeypatch, tmp_path, outcome):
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
    events = []

    def command(_, path, halt, *, argv, **kwargs):
        events.append(argv[0])
        if argv[0] == "cargo" and outcome == "cancelled":
            halt.set()
            return 1, "", "stop"
        if argv[0] == "node":
            audio = {"sha256": "final", "sample_rate": 44100}
            out = Path(argv[-1])
            invocation = diagnostic.load(out / "diagnostic-run.json")
            assert invocation["prior_calls"] == diagnostic.load(ledger)["calls"]
            assert diagnostic.load(out / "smoke-execution.json")["exit_code"] == (1 if outcome == "failed" else 0)
            save(out / "diagnostic.json",
                 {"source_sha256": frozen["source_sha256"], "build_id": invocation["candidate"]["build_id"],
                  "failures": [], "unverified": [], "reported_spans": [],
                  "recovery_ledger": {"sha256": diagnostic.digest(ledger)},
                  "render_evidence": [{"render_revision": 4, "reconciliation": "matched", "background": [audio]}],
                  "background_evidence": [{"audio": audio, "complete": True, "render_revision": 4,
                                          "checked_ranges": [x["core"] for x in frozen["fixed_ranges"]],
                                          "residual_speech": [], "uncertain": []}]})
        return (1 if outcome == "failed" else 0), "", ""

    monkeypatch.setattr(specs, "gate", command)
    monkeypatch.setattr(oneshot_build.oneshot_spec, "store", lambda _: SimpleNamespace(folder=app.parent))
    monkeypatch.setattr(oneshot_build.oneshot_needs, "hidden", lambda *a: {})
    monkeypatch.setattr(oneshot_build.oneshot_calls, "ran", lambda *a: None)

    def judge(path, commands, halt, note, *, env, **kw):
        events.append(env[diagnostic.EVIDENCE])
        assert kw["expect"] == head
        return {"ok": True, "head": head}

    monkeypatch.setattr(specs, "judge", judge)
    if outcome == "cancelled":
        with pytest.raises(ValueError, match="T156"):
            oneshot_build.judged(tmp_path, run, spec, ["gate"], {})
        assert events == ["cargo"]
        run.halt.clear()
        with pytest.raises(ValueError, match="이전 진단"):
            diagnostic.prepare(tmp_path, run, spec, head)
        assert len(diagnostic.load(ledger)["calls"]) == 1
        return
    verdict = oneshot_build.judged(tmp_path, run, spec, ["gate"], {})
    selected = verdict["gate_evidence"][diagnostic.EVIDENCE]
    assert events == ["cargo", "node", selected]
    assert str(diagnostic.prepare(tmp_path, run, spec, head)) == selected and len(events) == 3
    if outcome == "failed":
        assert not verdict["ok"] and diagnostic.load(Path(selected))["failures"]
        return
    spec["oneshot"]["runner"] = "runner"
    def junit(*args, gate_evidence):
        assert gate_evidence[diagnostic.EVIDENCE] == selected
        return [(*diagnostic.PIN, "passed")]
    monkeypatch.setattr(oneshot_build, "junit", junit)
    assert not oneshot_build.held(tmp_path, run, spec, verdict)
    save(ledger, {**diagnostic.load(ledger), "calls": []})
    with pytest.raises(ValueError, match="원장"):
        diagnostic.prepare(tmp_path, run, spec, head)
    assert events == ["cargo", "node", selected]
