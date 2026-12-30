"""The vtuber-ko-dub adapter for its approved, bounded pre-gate audio diagnostic."""

import hashlib
import json
import os
import re
import tempfile
from pathlib import Path, PureWindowsPath

import gpu_queue
from common import shell

from . import oneshot_convergence_pause as pause
from . import oneshot_contract, oneshot_kept, oneshot_measure_app, specs

PIN = ["vtuber-core::contract", "test_cached_background_repair_diagnostic_requires_complete_independent_evidence",
       "crates/core/tests/contract.rs"]
APPROVAL = 1796362099.05488
RANGES = Path(__file__).resolve().parents[2] / "adapters/vtuber-ko-dub/approved-ranges.json"
RANGES_SHA256 = "091af9925fc1b0aecf53738c706aa1b520beba7b62bfb0267c828fc67bc7e95b"
SNAPSHOT_SHA256 = "6fd7dacd92cbd6abdd79c852b264e85750d8edee2dda80780a64cd213a086421"
EVIDENCE = "VKD_BACKGROUND_REPAIR_EVIDENCE"
RUNNER = "node scripts/test.mjs {report} --contracts"
ASKED = '```pre-gate-diagnostic\n{"test":"T156"}\n```\n'
REQUEST = ('\nFor T156, the server can run the approved short diagnostic before the ordinary gate. '
           'Commit the candidate, then request the diagnostic without claiming a passing gate:\n' + ASKED +
           'The server supplies the evidence, runs the ordinary gate once and retains its JUnit result. Submit the done-report after success. '
           'Preserve all prior results and ledgers without resetting them. Never reopen an owner-approved terminal closure. '
           'For a rejected R112 reference, record the latest result as top-level field_result in docs/reference-acquisition-build-handoff.json. '
           'Close the build turn with a single terminal-report JSON block containing target "R112", outcome "terminal_rejected" '
           'and candidate (the full field commit). The server reads the retained evidence and ledgers. '
           'An approved R112::terminal-rejection may preserve a completed historical quality rejection: report the '
           'implementation candidate without a new diagnostic, selection or evaluation. Otherwise a diagnostic of '
           'an older source makes the server run a fresh diagnostic of HEAD instead.')


class MissingHistory(ValueError):
    """Only recovery of the original approval history can unblock this run."""


def required(spec: dict) -> bool:
    return ((spec.get("repo"), spec.get("id")) == ("vtuber-ko-dub", "oneshot-initial")
            and PIN in spec["oneshot"].get("cases", []) and tuple(PIN) not in oneshot_contract.deferred(spec["oneshot"]))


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


def approved_ranges(local_ranges: Path) -> Path:
    source = RANGES if RANGES.exists() else local_ranges
    if not oneshot_kept.plain(source) or digest(source) != RANGES_SHA256:
        raise ValueError(f"T156 승인 자료의 SHA-256이 다릅니다 · {source}")
    return source


def authority(data: Path, spec: dict) -> tuple[dict, Path]:
    if not any(t.get("ts") == APPROVAL and t.get("text") == "Authorize bounded WeSep"
               for t in spec["oneshot"].get("told", [])):
        raise ValueError("T156 기존 WeSep 승인 기록을 확인할 수 없습니다")
    local_ranges = data / "background-recovery" / "approved-ranges.json"
    source = approved_ranges(local_ranges)
    approved = load(source)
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
    if (not isinstance(calls, list) or any(not isinstance(c, dict)
            or type(c.get("call_ordinal")) is not int or c["call_ordinal"] != index
            or not all(isinstance(c.get(k), str) and c[k] for k in ("key", "job_id", "target_id"))
            or type(c.get("channel")) is not int or c["channel"] not in (0, 1)
            for index, c in enumerate(calls, 1))):
        raise MissingHistory("T156 호출 원장의 실제 호출 순번·식별자를 확인할 수 없습니다")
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


def _t156_request(path: Path, data: Path) -> gpu_queue.Request:
    return gpu_queue.Request(compute="exclusive", keys=gpu_queue.conflicts(roots=[path, data]))


def prepare(path: Path, run, spec: dict, head: str) -> dict:
    """One producer invocation owns both the diagnostic and the pinned ordinary gate."""
    from xml.etree import ElementTree
    from . import oneshot_build, oneshot_calls, oneshot_measure
    from .oneshot_listening import adapter_env

    path = path.resolve()
    app = oneshot_measure_app.folder(spec).resolve()
    data, results = app / "data", app / "agent/results/background-repair"
    o = spec["oneshot"]
    pins = o["tests_head"]
    if not all(re.fullmatch(r"[0-9a-f]{40}", rev or "") for rev in (head, pins)):
        raise ValueError("T156 실행 후보와 계약 커밋 식별자가 필요합니다")
    if pins == "7b605380177f622a10060da5cf8378005db31312":
        raise ValueError("T156 진단 전에 승인된 두 픽스처를 tests 단계에서 다시 고정해야 합니다")
    if o.get("runner") != RUNNER or o.get("gate") != RUNNER.replace("{report}", oneshot_build.REPORT):
        raise ValueError("T156 생산자의 일반 검사와 고정된 테스트 명령이 다릅니다")

    def check_candidate():
        if (run.halt.is_set() or oneshot_build.head(path) != head or specs.dirty(path)
                or oneshot_build.pinned(path, o)):
            raise ValueError("T156 실행 후보 또는 고정 테스트가 바뀌었거나 실행이 중단됐습니다")

    folder = results / "gate" / head / pins
    out, receipt = folder / "producer", folder / "completed.json"
    report, junit = out / "diagnostic.json", folder / "gate.xml"
    check_candidate()
    with pause.launched(spec["repo"], "T156", run.halt, say=lambda s: specs.note(run, s),
                            request=_t156_request(path, data)) as holder, gpu_queue.grant_scope(holder):
        check_candidate()
        auth, ledger = authority(data, spec)
        for saved_receipt in (receipt, *sorted((folder / "attempts").glob("*/completed.json"))):
            if not saved_receipt.exists():
                continue
            saved = load(saved_receipt)
            saved_report = saved_receipt.parent / "producer/diagnostic.json"
            if (saved["head"] != head or saved["pins"] != pins
                    or saved["diagnostic_sha256"] != (digest(saved_report) if saved_report.exists() else None)):
                raise ValueError(f"T156 보관한 검사 결과와 현재 후보·근거·원장이 다릅니다 · {saved_receipt.parent}")
            if saved["verdict"].get("ok") and saved["ledger"] == digest(ledger):
                return saved["verdict"]
        if folder.exists():
            import uuid
            folder = folder / "attempts" / uuid.uuid4().hex
            out, receipt = folder / "producer", folder / "completed.json"
            report, junit = out / "diagnostic.json", folder / "gate.xml"
        cached = results / "rerun1/input"
        snapshot = results / "readonly-20261204b/before.json"
        if digest(snapshot) != SNAPSHOT_SHA256:
            raise ValueError("T156 승인 당시 캐시 자료 목록이 달라졌습니다")
        for name, expected in load(snapshot).items():
            parts = PureWindowsPath(name).parts
            if parts[0] == "input" and ".." not in parts and digest(results.joinpath("rerun1", *parts)) != expected:
                raise ValueError(f"T156 보관된 입력의 해시가 다릅니다 · {name}")
        descriptor = data / "recovery-authorization.json"
        install(descriptor, json.dumps(auth, ensure_ascii=False).encode())
        if load(descriptor) != auth:
            raise MissingHistory("T156 진단 준비 중 제품의 승인 등록이 달라졌습니다")
        env, hide = oneshot_measure.env_of(spec, oneshot_measure.planned(path, spec, head))
        env.update(adapter_env())
        for name in (EVIDENCE, "ONESHOT_EPISODE", "ONESHOT_EVIDENCE_DIR", "ONESHOT_EVIDENCE_HEAD", "ONESHOT_CONTRACT_PINS"):
            env.pop(name, None)

        def execute(argv):
            if oneshot_build.tools(o) is not None:
                declared = (o.get("toolpaths") or {}).get("paths") or {}
                if not declared.get(argv[0]):
                    raise ValueError(f"T156 서버 실행 도구 경로가 확정되지 않았습니다 · {argv[0]}")
                argv = [declared[argv[0]], *argv[1:]]
            return specs.judge(path, [shell.command_line(argv)], run.halt, lambda s: specs.note(run, s),
                               env=env, hide=hide, expect=head, argv=argv, timeout=7200)

        build = execute(["cargo", "build", "--locked", "--offline", "--jobs", "2", "--bin", "vtuber-smoke",
                         "--target-dir", str(path / "target")])
        if not build["ok"]:
            return build
        check_candidate()
        candidate = {"candidate_id": head, "build_id": build_id(path),
                     "executable_sha256": digest(path / "target/debug/vtuber-smoke.exe")}
        folder.mkdir(parents=True)
        options = folder / "options.json"
        oneshot_kept.written(options, json.dumps({"root": str(path), "input": str(cached), "out": str(out),
                             "data": str(data), "agent_dir": str(app / "agent"), "candidate": candidate,
                             "gate_report": str(junit)}, ensure_ascii=False))
        try:
            verdict = execute(["node", "scripts/background-repair-gate.mjs", str(options)])
            auth, ledger = authority(data, spec)
            check_candidate()
            lines = verdict["tail"].strip().splitlines()
            try:
                result = json.loads(lines[-1]) if lines else {}
            except ValueError:
                result = {}
            valid = (isinstance(result, dict) and result.get("candidate") == candidate
                     and result.get("diagnostic") == str(report) and result.get("measured_pass") is False
                     and type(result.get("exit_code")) is int and result["exit_code"] == verdict["code"])
            if valid:
                evidence = load(report)
                valid = (evidence.get("build_id") == candidate["build_id"] and evidence.get("source_sha256") == auth["source_sha256"]
                         and evidence.get("failures") == [] and evidence.get("unverified") == []
                         and (evidence.get("recovery_ledger") or {}).get("sha256") == digest(ledger))
            if valid and oneshot_kept.plain(junit):
                found = oneshot_calls.listed(ElementTree.parse(junit).getroot())
                if any(secret in field for secret in hide for case in found for field in case[:3]):
                    raise ValueError("T156 일반 검사 사례 이름에 비밀 값이 들어 있습니다")
                oneshot_calls.reached(spec, found)
                verdict.update(gate_cases=found, diagnostic=str(report), diagnostic_sha256=digest(report))
            elif verdict["ok"]:
                verdict.update(ok=False, reason="T156 생산자 결과 또는 일반 검사 JUnit을 확인할 수 없습니다")
            oneshot_kept.written(receipt, json.dumps({"head": head, "pins": pins, "ledger": digest(ledger),
                                 "diagnostic_sha256": digest(report) if report.exists() else None,
                                 "verdict": verdict}, ensure_ascii=False))
            return verdict
        finally:
            junit.unlink(missing_ok=True)


def gate_commands(path: Path, run, spec: dict, commands: list[str], candidate: str) -> tuple[dict, list[str]]:
    """Run the pre-gate producer once and retain only subsequent adapter commands."""
    from . import oneshot_build
    backend = oneshot_build.run_as(spec["oneshot"]["gate"], spec["oneshot"], path)
    if not commands or commands[0] != backend:
        raise ValueError("T156 생산자와 요청된 일반 검사 명령이 다릅니다")
    producer = prepare(path, run, spec, candidate)
    if not producer["ok"] or len(commands) == 1:
        return producer, []
    if spec["oneshot"].get("stage") == "build-front":
        return producer, commands[1:]   # already split from the validated backend prefix
    suffixes = []
    for command in commands[1:]:
        if command == backend:
            continue
        prefix = command.removeprefix(backend).lstrip()
        if prefix == command.lstrip() or not prefix.startswith("&&"):
            raise ValueError("T156 이후 어댑터 검사에 고정된 일반 검사 접두사가 없습니다")
        suffixes.append(prefix[2:].lstrip())
    return producer, suffixes


def build_report(path: Path, run, spec: dict, final: str) -> str | None:
    from . import oneshot_answers as sent, oneshot_build
    o = spec["oneshot"]
    if requested(spec, final):
        if why := sent.unchanged(path, o, getattr(run, "token", None)) or oneshot_build.pinned(path, o):
            return why
        verdict = prepare(path, run, spec, oneshot_build.head(path))
        if not verdict["ok"]:
            return f"T156 사전 진단·일반 검사 실패 — {verdict['reason']}\n{verdict['tail']}"
        if why := oneshot_build.held(path, run, spec, verdict):
            return why
        return sent.Again(f"일반 검사 완료 · {verdict['diagnostic']} · 완료 보고를 제출하세요")
    return None
