"""Server-owned proof of active model files and their actual contract case outcomes."""

import hashlib
import json
import time

from . import oneshot_runtime as runtime
from .oneshot_names import named


def active_rows(folder, o):
    rows = runtime.selected(folder, o)[0]
    forbidden = [item for item in (o.get("rrsi") or {}).get("forbidden_paths") or []
                 if item.get("reason") == "superseded_fixture_pin"]
    for row in rows:
        if "model" not in row:
            continue
        digest = runtime.model_parts(row["model"])[-1]
        if any(item.get("area") in row["tests"] and digest in (item.get("artifact_digests") or []) for item in forbidden):
            raise ValueError("이미 폐기된 모델 아티팩트 해시를 다시 고정할 수 없습니다")
    return rows


def _verified(row):
    item = row["model"]
    repo, revision, file, size, digest = runtime.model_parts(item)
    dest = runtime.model_file(item, fetch=False)
    if not dest or not runtime.verified(dest, size, digest):
        raise ValueError(f"{row['need']} 모델 파일의 크기와 SHA-256을 확인할 수 없습니다.")
    return {"need": row["need"], "repo": repo, "revision": revision, "file": file, "bytes": size,
            "sha256": digest, "verified": True, "path": str(dest)}


def record(run, root, found, unavailable_cases):
    report = getattr(run, "repin_report", None)
    if report is None:
        return
    unavailable = set()
    unavailable_cases(root, unavailable)
    report.update(cases=found, unavailable=unavailable)


def _outcome(test, report, deferred):
    tid = test["id"]
    cases = [c for c in report.get("cases", []) if named(test["test_name"], c[1])]
    if not cases or any(c[1] in report["unavailable"] for c in cases):
        raise ValueError(f"{tid} 모델 검사를 실제로 실행했는지 확인할 수 없습니다.")
    results = set()
    for case in cases:
        if case[3] == "skipped" and tuple(case[:3]) in deferred:
            continue
        if case[3] not in ("passed", "failure", "error"):
            raise ValueError(f"{tid} 모델 검사를 건너뛸 수 없습니다.")
        results.add(case[3])
    if "error" in results:
        return "failed_error"
    if "failure" in results:
        return "failed_assertion"
    return "passed" if results else None


def _manifests(path, files, o):
    digests, rows = {}, []
    for name in files:
        file = path / name
        if file.name == "setup-manifest.json":
            digests[name] = hashlib.sha256(file.read_bytes()).hexdigest()
            rows.extend(active_rows(file.parent, o))
    return digests, rows


def collect(path, o, files, report, tests, deferred):
    digests, rows = _manifests(path, files, o)
    if not digests:
        return None
    models = [_verified(row) for row in rows if "model" in row]
    targets = {tid for row in rows for tid in row["tests"]}
    ctx = o.get("auto_repin_context") or {}
    if ctx.get("previous_manifest_digests") and not any(
            "model" in row and set(row["tests"]).intersection(ctx["targets"]) for row in rows):
        raise ValueError("수정 대상 검사에 사용할 모델 파일을 확인할 수 없습니다.")
    outcomes = {}
    for test in tests:
        if test["id"] in targets and (outcome := _outcome(test, report, deferred)):
            outcomes[test["id"]] = outcome
    digest = next(iter(digests.values())) if len(digests) == 1 else hashlib.sha256(
        json.dumps(digests, sort_keys=True).encode()).hexdigest()
    return {"executed_by": "server", "ts": time.time(), "manifest_sha256": digest, "models": models,
            "case_outcomes": outcomes}


def context(o):
    witness = o.get("repin_witness") or {}
    if not witness or witness.get("tests_head") != o.get("tests_head"):
        return ""
    return "\n\nServer-verified model pins and contract results (use ONESHOT_RUNTIME_PATHS):\n" + json.dumps(
        witness, ensure_ascii=False)
