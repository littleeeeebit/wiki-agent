"""The vtuber-ko-dub adapter for its approved, bounded pre-gate audio diagnostic."""

import hashlib
import json
import os
import re
import shutil
import tempfile
from fractions import Fraction
from pathlib import Path, PureWindowsPath

import gpu_queue
from common import shell

from . import oneshot_kept, oneshot_measure_app, specs

PIN = ["vtuber-core::contract", "test_cached_background_repair_diagnostic_requires_complete_independent_evidence",
       "crates/core/tests/contract.rs"]
APPROVAL = 1796362099.05488
RANGES = Path(__file__).resolve().parents[2] / "adapters/vtuber-ko-dub/approved-ranges.json"
RANGES_SHA256 = "091af9925fc1b0aecf53738c706aa1b520beba7b62bfb0267c828fc67bc7e95b"
SNAPSHOT_SHA256 = "6fd7dacd92cbd6abdd79c852b264e85750d8edee2dda80780a64cd213a086421"
EVIDENCE = "VKD_BACKGROUND_REPAIR_EVIDENCE"
REQUEST = ('\nFor T156, the server can run the approved short diagnostic before the ordinary gate. '
           'Commit the candidate, then request the diagnostic without claiming a passing gate:\n'
           '```pre-gate-diagnostic\n{"test":"T156"}\n```\n'
           'Use the returned report through VKD_BACKGROUND_REPAIR_EVIDENCE. The server owns inference and its ledger.')


class MissingHistory(ValueError):
    """Only recovery of the original approval history can unblock this run."""


def required(spec: dict) -> bool:
    return (spec.get("repo"), spec.get("id")) == ("vtuber-ko-dub", "oneshot-initial") and PIN in spec["oneshot"].get("cases", [])


def requested(spec: dict, final: str) -> bool:
    if not required(spec):
        return False
    blocks = [b for b in specs.blocks(final)[1] if b["name"] == "pre-gate-diagnostic"]
    return len(blocks) == 1 and blocks[0].get("value") == {"test": "T156"}


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def build_id(path: Path) -> str:
    """Match the product's crates/core/build.rs over the sources actually compiled."""
    result = hashlib.sha256()
    names = sorted(p.relative_to(path).as_posix() for folder in ("crates/core/src", "worker/src")
                   for p in (path / folder).rglob("*") if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc")
    if not names:
        raise ValueError("T156 후보 소스 지문을 만들 수 없습니다")
    for name in names:
        result.update(name.encode() + b"\0" + (path / name).read_bytes() + b"\0")
    return result.hexdigest()


def load(path: Path) -> dict:
    if not oneshot_kept.plain(path):
        raise ValueError(f"T156 자료를 확인할 수 없습니다 · {path}")
    value = oneshot_kept.strict(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"T156 자료 형식 오류 · {path}")
    return value


def checked_report(path: Path) -> dict:
    if digest(path) != load(path.with_name("completed.json")).get("report"):
        raise ValueError(f"T156 진단 보고서가 일반 검사 중 변경됐습니다 · {path}")
    return load(path)


def install(path: Path, content: bytes) -> None:
    """Publish complete registration data without replacing a concurrently restored file."""
    temp = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    part = Path(temp.name)
    try:
        with temp:
            temp.write(content)
        if os.name == "nt":
            part.rename(path)   # on Windows this never overwrites
        else:
            os.link(part, path)
    except FileExistsError:
        pass
    finally:
        part.unlink(missing_ok=True)


def authority(data: Path, spec: dict) -> tuple[dict, Path]:
    if not any(t.get("ts") == APPROVAL and t.get("text") == "Authorize bounded WeSep"
               for t in spec["oneshot"].get("told", [])):
        raise ValueError("T156 기존 WeSep 승인 기록을 확인할 수 없습니다")
    local_ranges = data / "background-recovery" / "approved-ranges.json"
    source = RANGES if RANGES.exists() else local_ranges
    approved = load(source)
    if digest(source) != RANGES_SHA256:
        raise ValueError(f"T156 승인 자료의 SHA-256이 다릅니다 · {source}")
    descriptor = data / "recovery-authorization.json"
    if descriptor.exists():
        auth = load(descriptor)
        manifest = Path(auth.get("ranges_manifest", ""))
        if not manifest.is_absolute():
            raise ValueError("T156 원래 승인 명세의 절대 경로가 필요합니다")
    else:
        manifest = local_ranges
        manifest.parent.mkdir(parents=True, exist_ok=True)
        if not manifest.exists():
            install(manifest, source.read_bytes())
        auth = {**approved, "ranges_manifest": str(manifest), "ranges_manifest_sha256": RANGES_SHA256}
    frozen = load(manifest)
    if (any(frozen.get(k) != approved[k] for k in ("source_sha256", "fixed_ranges"))
            or any(auth.get(k) != frozen.get(k) for k in ("authorization_id", "source_sha256", "fixed_ranges"))
            or auth.get("authorization_id") != approved["authorization_id"]
            or auth.get("max_extraction_calls") != 42 or digest(manifest) != auth.get("ranges_manifest_sha256")):
        raise MissingHistory("T156 승인 구간·원본 해시 또는 원장 연결이 기존 승인과 다릅니다")
    ledger = manifest.with_name(auth["ranges_manifest_sha256"] + "-calls.json")
    anchor = manifest.with_name("recovery-" + hashlib.sha256(auth["authorization_id"].encode()).hexdigest())
    if not ledger.exists() or not anchor.exists():
        raise MissingHistory(f"T156 기존 호출 이력이 필요합니다 · 원장 {ledger} · 연결 기록 {anchor}")
    binding, history = load(anchor), load(ledger)
    if (binding.get("authorization_id") != auth["authorization_id"] or binding.get("manifest") != digest(manifest)
            or Path(binding.get("ledger") or "") != ledger.resolve() or history.get("authorization_id") != auth["authorization_id"]):
        raise MissingHistory("T156 영구 호출 원장의 기존 승인 연결이 다릅니다")
    calls = history.get("calls")
    if (not isinstance(calls, list) or len(calls) > 42 or any(not isinstance(c, dict)
            or type(c.get("call_ordinal")) is not int or c["call_ordinal"] != index
            or not all(isinstance(c.get(k), str) and c[k] for k in ("key", "job_id", "target_id"))
            or type(c.get("channel")) is not int or c["channel"] not in (0, 1)
            for index, c in enumerate(calls, 1)) or len({c["key"] for c in calls}) != len(calls)):
        raise MissingHistory("T156 호출 원장의 실제 호출 순번·식별자 또는 총 42회 한도를 확인할 수 없습니다")
    # The worker can finish a reservation; its identity and the already spent prefix must survive a later build.
    witness = local_ranges.parent / "observed-calls.json"
    binding = {"authorization_id": auth["authorization_id"], "manifest": digest(manifest), "ledger": str(ledger.resolve())}
    reservations = [[c.get(k) for k in ("call_ordinal", "key", "job_id", "target_id", "channel")] for c in calls]
    observed = {**binding, "reservations": reservations}
    if witness.exists():
        prior = load(witness)
        if (any(prior.get(k) != v for k, v in binding.items()) or not isinstance(prior.get("reservations"), list)
                or reservations[:len(prior["reservations"])] != prior["reservations"]):
            raise MissingHistory(f"T156 기존 원장의 소비 이력이 줄었거나 바뀌었습니다 · {ledger}")
        if observed == prior:
            return auth, ledger
    witness.parent.mkdir(parents=True, exist_ok=True)
    oneshot_kept.written(witness, json.dumps(observed, ensure_ascii=False))
    return auth, ledger


def link_ranges(report: dict, auth: dict) -> None:
    """Join approved source-clock intervals to independent checks of an actual final render."""
    checks = [c for c in report.get("background_evidence", [])
              if c.get("complete") is True and c.get("audio") and any(
                  r.get("reconciliation") == "matched" and c["render_revision"] == r.get("render_revision")
                  and c["audio"] in r.get("background", []) for r in report.get("render_evidence", []))]
    for fixed in auth["fixed_ranges"]:
        core, spans, ids, defect = fixed["core"], [], set(), False
        for check in checks:
            audio = check["audio"]
            rate = audio["sample_rate"]
            start, end = (core[k] * rate for k in ("start_sample", "end_sample"))
            # Product check coordinates are absolute on the rendered audio's own sample clock.
            if any(f["span"]["start_sample"] * 44100 < end and start < f["span"]["end_sample"] * 44100
                   for f in [*check["residual_speech"], *check["uncertain"]]):
                defect = True
            for s in check["checked_ranges"]:
                if s["start_sample"] * 44100 < end and start < s["end_sample"] * 44100:
                    spans.append((Fraction(s["start_sample"], rate), Fraction(s["end_sample"], rate)))
                    ids.add(audio["sha256"])
        through = Fraction(core["start_sample"], 44100)
        for begin, end in sorted(spans):
            if begin > through:
                break
            through = max(through, end)
        verdict = "resolved" if through >= Fraction(core["end_sample"], 44100) and not defect else "unverified"
        prior = [s for s in report["reported_spans"] if s.get("range_id") == fixed["id"]]
        if not prior:
            report["reported_spans"].append({"range_id": fixed["id"], "core": core, "verdict": verdict,
                                             "evidence_ids": sorted(ids)})
        elif (len(prior) != 1 or prior[0].get("core") != core or prior[0].get("verdict") != "resolved"
              or not prior[0].get("evidence_ids") or not set(prior[0]["evidence_ids"]) <= ids):
            verdict = "unverified"
        if verdict != "resolved":
            report["unverified"].append("fixed range: " + fixed["id"])


def prepare(path: Path, run, spec: dict, head: str) -> Path:
    """Produce once per candidate and pin. A partial run retains its artifacts and spent calls."""

    from . import oneshot_build, oneshot_measure

    app = oneshot_measure_app.folder(spec)
    data, results = app / "data", app / "agent/results/background-repair"
    pins = spec["oneshot"]["tests_head"]
    if not all(re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", rev or "") for rev in (head, pins)):
        raise ValueError("T156 실행 후보와 계약 커밋 식별자가 필요합니다")
    out = results / "gate" / head / pins
    report, receipt = out / "gate-evidence.json", out / "completed.json"
    if not head or oneshot_build.head(path) != head or specs.dirty(path):
        raise ValueError("T156 진단에는 커밋된 깨끗한 후보가 필요합니다")
    with gpu_queue.launched("T156", run.halt, say=lambda s: specs.note(run, s)):
        auth, ledger = authority(data, spec)
        if receipt.exists():
            saved = load(receipt)
            if saved == {"head": head, "report": digest(report), "ledger": digest(ledger),
                         "manifest": auth["ranges_manifest_sha256"]}:
                return report
            raise ValueError(f"T156 보관한 진단과 현재 원장이 다릅니다 · {out}")
        if out.exists():
            raise ValueError(f"T156 이전 진단의 결과를 확인하세요 · {out}")
        cached = results / "rerun1/input"
        received = load(cached / "received.json")
        if (received.get("audio") != {"file": "audio.webm", "duration_ms": 92061}
                or digest(cached / "audio.webm") != auth["source_sha256"]):
            raise ValueError("T156 승인된 92.061초 캐시 원본을 확인할 수 없습니다")
        env, hide = oneshot_measure.env_of(spec, oneshot_measure.planned(path, spec, head))
        if run.halt.is_set() or oneshot_build.head(path) != head or specs.dirty(path):
            raise ValueError("T156 실행 전에 후보가 바뀌었거나 실행이 중단됐습니다")
        out.mkdir(parents=True)
        snapshot = results / "readonly-20261204b/before.json"
        if digest(snapshot) != SNAPSHOT_SHA256:
            raise ValueError("T156 승인 당시 캐시 자료 목록이 달라졌습니다")
        for name, expected in load(snapshot).items():
            parts = PureWindowsPath(name).parts
            if parts[0] == "input" and ".." not in parts:
                target = out.joinpath(*parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(results.joinpath("rerun1", *parts), target)
                if digest(target) != expected:
                    raise ValueError(f"T156 보관된 입력의 해시가 다릅니다 · {name}")
        if digest(out / "input/audio.webm") != auth["source_sha256"]:
            raise ValueError("T156 실행용 원본의 해시가 달라졌습니다")
        descriptor = data / "recovery-authorization.json"
        if not descriptor.exists():
            install(descriptor, json.dumps(auth, ensure_ascii=False).encode())
        if load(descriptor) != auth:
            raise MissingHistory("T156 진단 준비 중 제품의 승인 등록이 달라졌습니다")
        candidate = {"candidate_id": head, "build_id": build_id(path)}
        invocation = {"candidate": candidate, "recovery_authorization": auth, "recovery_ledger_path": str(ledger),
                      "prior_calls": load(ledger)["calls"]}
        oneshot_kept.written(out / "diagnostic-run.json", json.dumps(invocation, ensure_ascii=False))
        stages = (["cargo", "run", "--locked", "--offline", "--jobs", "2", "--bin", "vtuber-smoke", "--", "dub",
                   str(out / "input"), str(out / "smoke"), str(data)],
                  ["node", "scripts/background-repair-report.mjs", str(out)])
        issues = []
        try:
            for argv in stages:
                if run.halt.is_set():
                    raise ValueError(f"T156 진단 중단 · {out}")
                specs.note(run, f"T156 진단 · {argv[0]} · {out}")
                code, tail, cut = specs.gate(shell.command_line(argv), path, run.halt, env=env, hide=hide, argv=argv,
                                             timeout=7200, idle=1800)
                if argv[0] == "cargo":
                    oneshot_kept.written(out / "smoke-execution.json", json.dumps({"exit_code": code, "error": cut}))
                if code != 0 or cut:
                    issues.append(f"{argv[0]} · {cut or code} · {tail[-600:]}")
        finally:
            authority(data, spec)
        actual = load(out / "diagnostic.json")
        if actual.get("source_sha256") != auth["source_sha256"]:
            raise ValueError(f"T156 보고서의 원본 식별자가 다릅니다 · {out}")
        if actual.get("build_id") != candidate["build_id"] or actual.get("candidate", candidate) != candidate:
            actual["unverified"].append("compiled diagnostic candidate")
        link_ranges(actual, auth)
        if (actual.get("recovery_ledger") or {}).get("sha256") != digest(ledger):
            actual["unverified"].append("permanent call ledger")
        actual["failures"].extend(issues)
        if oneshot_build.head(path) != head or specs.dirty(path) or run.halt.is_set():
            raise ValueError(f"T156 진단 도중 후보가 바뀌었거나 중단됐습니다 · {out}")
        # A finished negative report goes to the ordinary JUnit case as well.
        oneshot_kept.written(report, json.dumps(actual, ensure_ascii=False))
        oneshot_kept.written(receipt, json.dumps({"head": head, "report": digest(report), "ledger": digest(ledger),
                                                  "manifest": auth["ranges_manifest_sha256"]}))
        return report
