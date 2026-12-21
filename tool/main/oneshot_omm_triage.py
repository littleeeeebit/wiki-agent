"""Build prompts and evidence checks against the host's immutable pipeline snapshots."""

import json
import re
from pathlib import PurePosixPath

from common.answer_blocks import question_block

from . import oneshot_chapter_engine as engine
from .oneshot_chapter_engine import outstanding as defects

# Registered by the measurement service, which owns the plan and active lane.
context_for = None

INSTRUCTIONS = """
Inspect retained evidence upstream first. Compare the input and output at each boundary.
Fix only the first faulty node's owns and its regression tests. List every changed path. For an unattributed symptom return one fenced
oneshot-diagnosis JSON block before done-report:
{"root_cause":"node-id","checked_upstream":[{"node":"node-id","evidence":"relative path and observation",
"verdict":"ok or fault"}],"why":"Korean explanation of the boundary","owns_touched":["relative file"],"ambiguous":false}
Cite an actual retained intermediate file or log by relative path for every check. Check dependencies first.
Use final-verify only after every upstream node in the affected episodes passes. If evidence cannot separate candidates,
set ambiguous true, list both checked nodes and their evidence, leave the tree unchanged and
ask the owner using a choices block with their IDs instead of committing a guess.
"""


def latest(o):
    return max([*(o.get("measures") or [])[-1:], *(o.get("cut_measures") or [])[-1:]],
               key=lambda r: r.get("ts", 0), default={})


def pending(spec):
    o = spec["oneshot"]
    last = latest(o)
    if not o.get("built_head"):
        return False
    rejected = (o.get("fix") == "measure" and (last.get("owner") or {}).get("approve") is False
                and (not last.get("diagnosis") or last["diagnosis"].get("ambiguous")))
    if not rejected and not any(not w.get("chapter_id") for w in defects(o)):
        return False
    board = engine.load_workbench(context_for(spec)[0], spec["repo"])
    return not engine.pin_for(board, last, spec)


def evidence(spec):
    record = latest(spec["oneshot"])
    folder = context_for(spec)[1]
    base = engine.run_folder(folder / "measure", record) if record else None
    files = {}
    if base:
        for key, item in engine.results(base).items():
            for artifact in engine.artifacts(base, item, {}):
                if artifact["path"].startswith("intermediate/"):
                    files[artifact["path"]] = key
        for path in [*sorted(base.glob("*.log")), base / "report.json", base / "program-logs/oneshot-state.json"]:
            name = path.relative_to(base).as_posix()
            if engine.safe_file(base, name):
                files[name] = None
    if not files:
        base = folder / "smoke"
        for log in sorted(base.glob("*/*/smoke.log")):
            name = log.relative_to(base).as_posix()
            if engine.safe_file(base, name):
                files[name] = None
    return base, files


def nodes(spec, head):
    plan = context_for(spec, head)
    return engine.derive_chapters(plan, spec)


def pipeline_context(spec, head=None, max_bytes=24000):
    o = spec["oneshot"]
    head = head or o.get("built_head")
    if not head or not spec.get("worktree") or not spec.get("repo"):
        return ""
    rows = nodes(spec, head)
    base, files = evidence(spec)
    fields = ("episode", "id", "parent", "title", "depends_on", "flow", "owns", "metrics", "task_patterns", "artifacts")
    data = dict(head=head, evidence_head=latest(o).get("head"), directory=str(base or ""),
                files=files, nodes=[{k: r[k] for k in fields if k in r} for r in rows])
    prefix = "\n.omm/pipeline/bindings.json (host snapshot or plan fallback)\n"
    budget = max_bytes - len(prefix.encode()) - 1
    return prefix + compact(data, budget) + "\n" if budget >= 2 else ""


def compact(data, budget):
    def encoded():
        return json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()

    if len(encoded()) > budget:
        data["nodes"] = [{k: r[k] for k in ("id", "title", "owns", "depends_on") if k in r}
                         for r in data["nodes"]]
    if len(encoded()) > budget:
        data["truncated"] = True
        data["files"] = {}
    while len(encoded()) > budget and data["nodes"]:
        data["nodes"].pop()
    return encoded().decode() if len(encoded()) <= budget else "{}"


def prompt(spec):
    o = spec["oneshot"]
    if o.get("fix") != "measure" and not engine.current_defects(o):
        return ""
    cases = [w["feedback"] for w in defects(o) if w.get("feedback")]
    return pipeline_context(spec) + (json.dumps(cases, ensure_ascii=False) if cases else "") + INSTRUCTIONS


def checked_rows(value, rows, files):
    checks = value.get("checked_upstream")
    if not isinstance(checks, list) or not checks:
        raise ValueError("checked_upstream에 실제 단계와 확인한 파일이 필요합니다.")
    seen = {}
    for item in checks:
        node = item.get("node") if isinstance(item, dict) else None
        if not isinstance(node, str) or node not in rows or node in seen or item.get("verdict") not in ("ok", "fault"):
            raise ValueError("checked_upstream의 노드와 판정을 확인하세요.")
        proof = item.get("evidence")
        if not isinstance(proof, str) or not any(k in proof and owner in (None, node) for k, owner in files.items()):
            raise ValueError(f"{node} 단계에서 확인한 실제 산출물이나 로그 경로를 적어 주세요.")
        if not all(seen.get(k) == "ok" for k in rows[node]["depends_on"]):
            raise ValueError(f"{node} 단계의 상류를 먼저 확인하세요.")
        seen[node] = item["verdict"]
    return seen


def target_episodes(o):
    reported = {w["episode_id"] for w in defects(o) if not w.get("chapter_id") and w.get("episode_id")}
    last = latest(o)
    if reported:
        return reported
    if last.get("episode"):
        return {last["episode"]}
    return {e["id"] for e in last.get("episodes") or [] if e.get("id")}


def validate(value, rows, files, final, changed, episodes=None):
    if not isinstance(value, dict) or not isinstance(value.get("ambiguous"), bool):
        raise ValueError("oneshot-diagnosis 블록과 ambiguous 판정이 필요합니다.")
    root = value.get("root_cause")
    if not isinstance(root, str) or root not in {*rows, engine.FINAL}:
        raise ValueError("root_cause에 현재 파이프라인의 노드 ID를 지정하세요.")
    if not isinstance(value.get("why"), str) or not re.search("[가-힣]", value["why"]):
        raise ValueError("why에 증상이 생긴 경계를 한국어로 설명하세요.")
    seen = checked_rows(value, rows, files)
    touched = value.get("owns_touched")
    if not isinstance(touched, list) or not all(map(engine.relative, touched)):
        raise ValueError("owns_touched에 변경한 파일의 상대 경로를 적어 주세요.")
    if root == engine.FINAL and any(seen.get(k) != "ok" for k, row in rows.items()
                                    if not episodes or not row.get("episode") or row["episode"] in episodes):
        raise ValueError("final-verify 전에 모든 상류 단계를 확인하세요.")
    verify_scope(value, root, rows, seen, touched, changed, final)
    return value


def check(spec, final, value, touched):
    o = spec["oneshot"]
    if not value:
        raise ValueError("단계 미지정 증상에 oneshot-diagnosis 블록이 필요합니다.")
    rows = {r["id"]: r for r in nodes(spec, o["built_head"])}
    _, files = evidence(spec)
    validate(value, rows, files, final, touched, target_episodes(o))
    fields = {"last_diagnosis": value}
    last = latest(o)
    for key in ("measures", "cut_measures", "told"):
        if o.get(key):
            fields[key] = [{**r, "diagnosis": value} if r is last or key == "told" and r in defects(o) else r
                           for r in o[key]]
    return fields


def regression_test(path):
    return bool({"test", "tests", "__tests__"}.intersection(path.parts[:-1]) or
                re.fullmatch(r"test_.*[.]py|.*_test[.](py|rs|go)|.*[.](test|spec)[.].+", path.name))


def verify_scope(value, root, rows, seen, touched, changed, final):
    if value["ambiguous"]:
        question = question_block(final)
        candidates = [node for node in seen if re.search(r"(?<![\w-])" + re.escape(node) + r"(?![\w-])", question)]
        if changed or touched or len(candidates) < 2 or "done-report" in final:
            raise ValueError("경합하는 두 후보와 근거를 제시하고 변경 없이 choices로 질문하세요.")
    elif set(changed) != set(touched):
        raise ValueError("owns_touched에 실제 변경 파일을 기록하세요.")
    elif root != engine.FINAL:
        if seen.get(root) != "fault":
            raise ValueError("원인 단계의 결함 근거가 필요합니다.")
        verify_ownership(root, rows, touched)


def verify_ownership(root, rows, touched):
    owns = rows[root]["owns"]
    paths = {PurePosixPath(p) for p in touched}
    owned = {p for p in paths if any(p.full_match(pattern) for pattern in owns)}
    others = {pattern for k, row in rows.items() if k != root for pattern in row["owns"]}
    outside = paths - owned
    if (owns and (not owned or not all(map(regression_test, outside)))
            or any(p.full_match(pattern) for p in outside for pattern in others)):
        raise ValueError("원인 단계의 owns 및 관련 회귀 테스트만 수정하고 실제 변경 파일을 기록하세요.")
