"""Build prompts and evidence checks against the host's immutable pipeline snapshots."""

import json
import re
from pathlib import Path

from common.answer_blocks import question_block

from . import oneshot_chapter_engine as engine
from . import oneshot_harness
from .oneshot_chapter_engine import outstanding as defects
from .oneshot_refusal import ProtocolRefusal

# Registered by the measurement service, which owns the plan and active lane.
context_for = None

UPSTREAM = """
Inspect retained evidence upstream first. Compare the input and output at each boundary.
Focus on the first faulty node and any shared or dependent code needed to fix the cause cleanly.
"""

DIAGNOSIS = """
Stop checked_upstream at the first faulty boundary (omit nodes that depend on a "fault" node).
List every committed changed path since the repair anchor{anchor} (excluding hook/ignored metadata) in owns_touched.
Include earlier commits in this continued repair, even if they predate the latest attempt.
Use one fenced oneshot-diagnosis JSON block before done-report when required.
{"root_cause":"node-id","checked_upstream":[{"node":"node-id","evidence":"relative path and observation",
"verdict":"ok or fault"}],"why":"Korean explanation of the boundary","owns_touched":["relative file"],"ambiguous":false}
Reuse retained observations in dependency order. Cite the exact supplied relative path from files for each
intermediate artifact or log. Never substitute another host folder or claim an older observation as a current pass.
Use final-verify only after every upstream node in the affected episodes passes.
Choose between implementation tactics within one node yourself and finish the repair in scope.
Only when evidence cannot distinguish two different causal nodes, set ambiguous true, list both checked nodes
and their evidence, leave the tree unchanged and ask the owner via choices with both IDs. Omit done-report then.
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


def retained(base):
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
    return files


def smoke_observation(o):
    from . import oneshot_smoke
    return oneshot_smoke.observation(o)


def smoke_guidance(o):
    observation = smoke_observation(o)
    if not observation:
        return ""
    return ("\nHost smoke failure (fault only): " + json.dumps(observation, ensure_ascii=False)
            + "\nStart evidence with the exact smoke-fault reference only for the faulty node in checked_upstream. "
              "Keep valid upstream artifact references. Isolate the failing local stage using existing inputs "
              "before the next ordinary host run. Do not repeat paid setup or read private logs.\n")


def evidence(spec):
    failure = smoke_observation(spec["oneshot"])
    base, files = _retained_evidence(spec, failure)
    if failure:
        return base, {failure["reference"]: failure["stage"], **files}
    return base, files


def _retained_evidence(spec, failure):
    o = spec["oneshot"]
    record = latest(o)
    folder = context_for(spec)[1]
    root = folder / "measure"
    base = engine.run_folder(root, record)
    files = retained(base)
    sources = {}
    if files and record.get("head") == o.get("built_head"):
        sources[base] = files
    for test in engine.stage_folders(root, o).values():
        if artifacts := retained(test):
            sources[test] = artifacts
    if len(sources) > 1:
        return root, {f"{path.name}/{name}": node for path, items in sources.items() for name, node in items.items()}
    if sources:
        return next(iter(sources.items()))
    if not files:
        from . import oneshot_smoke
        head = oneshot_smoke.latest_failure(o).get("head") if failure else o.get("built_head")
        base, keys = oneshot_smoke.cached_stages(spec, folder / "smoke", head)
        if failure:
            for stage, key in keys.items():
                if stage == failure["stage"]:
                    break
                name = f"{stage}/{key[:16]}/smoke.log"
                if engine.safe_file(base, name) and engine.safe_file(base, f"{stage}/{key[:16]}/{oneshot_smoke.DONE}"):
                    files[name] = None
            return base, files
        logs = [base / stage / key[:16] / "smoke.log" for stage, key in keys.items()] if keys else base.glob("*/*/smoke.log")
        for log in sorted(logs):
            name = log.relative_to(base).as_posix()
            if engine.safe_file(base, name):
                files[name] = None
    return base, files


def nodes(spec, head):
    plan = context_for(spec, head)
    return engine.derive_chapters(plan, spec)


def pipeline_context(spec, head=None, max_bytes=12000):
    o = spec["oneshot"]
    head = head or o.get("built_head")
    if not head or not spec.get("worktree") or not spec.get("repo"):
        return ""
    rows = nodes(spec, head)
    base, files = evidence(spec)
    fields = ("episode", "id", "parent", "title", "depends_on", "flow", "owns", "metrics", "task_patterns", "artifacts", "smoke_stage")
    record = latest(o)
    source = record.get("head") if base and base.parent.name == "measure" and base.name == record.get("folder") else o.get("built_head")
    data = dict(head=head, evidence_head=source, directory=str(base or ""),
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
        # Drop repetitive per-node `owns` paths before discarding citable evidence `files` or truncating nodes.
        data["nodes"] = [{k: r[k] for k in ("id", "title", "depends_on") if k in r}
                         for r in data["nodes"]]
        data["owns_omitted"] = True
    if len(encoded()) > budget:
        data["nodes"] = [{k: r[k] for k in ("id", "depends_on") if k in r}
                         for r in data["nodes"]]
    if len(encoded()) > budget:
        data["truncated"] = True
        files = data.get("files") or {}
        if files:
            kept = {}
            data["files"] = kept
            for k, v in files.items():
                kept[k] = v
                if len(encoded()) > budget:
                    del kept[k]
                    break
    while len(encoded()) > budget and data["nodes"]:
        data["nodes"].pop()
    return encoded().decode() if len(encoded()) <= budget else "{}"


INSTRUCTIONS_FOCUSED = """
Focused frontier diagnosis mode: cite the faulty node (`verdict: "fault"`) with its actual retained
intermediate artifact or log path (plus any direct upstream node you verified as `"ok"`). You do NOT need
to list unrelated transitive ancestor nodes unless blaming `final-verify`. Keep `owns_touched` exact.
"""


def _focused_mode(o: dict) -> bool:
    if oneshot_harness.profile(o, "build")["tier"] == "frontier":
        return True
    last_brief = o.get("last_defect_brief")
    return isinstance(last_brief, dict) and isinstance(last_brief.get("brief"), dict)


def requires_diagnosis(o: dict) -> bool:
    """Keep structured evidence for stalled repairs, repeated rejections and unresolved ambiguity."""
    from . import oneshot_rrsi

    if oneshot_harness.profile(o, "build")["tier"] != "frontier":
        return True
    if (o.get("measure_fails") or 0) > 1:
        return True
    if any((row.get("diagnosis") or {}).get("ambiguous") for row in (latest(o), *defects(o))):
        return True
    votes = [r["owner"].get("approve") for r in o.get("measures") or [] if r.get("owner")]
    # The prompt precedes the new trial. Use settled outcomes from this repair for both prompt and validation.
    scope = oneshot_rrsi.scope(o, "build")
    trials = [r["verdict"] for r in (o.get("rrsi") or {}).get("history", [])
              if r.get("scope") == scope and r.get("verdict") in ("accepted", "rejected")]
    return votes[-2:] == [False, False] or trials[-2:] == ["rejected", "rejected"]


def instructions(spec: dict, *, required_only=False) -> str:
    from .oneshot_build import repair_anchor

    o = spec["oneshot"]
    required = requires_diagnosis(o)
    if required_only and not required:
        return ""
    anchor = f" `{repair_anchor(o, Path(spec['worktree']))}`" if o.get("built_head") and spec.get("worktree") else ""
    rule = ("For an unattributed symptom, include oneshot-diagnosis." if required else
            "For a committed repair, explain the cause and regression checks in done-report. "
            "The separate oneshot-diagnosis block is optional. Include it if there are no changes since the "
            "repair anchor or if you need to ask the owner about an ambiguous cause.")
    return UPSTREAM + rule + DIAGNOSIS.replace("{anchor}", anchor) + (INSTRUCTIONS_FOCUSED if _focused_mode(o) else "")


def prompt(spec):
    o = spec["oneshot"]
    if o.get("fix") != "measure" and not defects(o):
        return smoke_guidance(o)
    cases = [w["feedback"] for w in defects(o) if w.get("feedback")]
    return pipeline_context(spec) + (json.dumps(cases, ensure_ascii=False) if cases else "") + instructions(spec) + smoke_guidance(o)


def _allowed_owners(node, rows):
    owners = {None, node}
    cur = node
    visited = {node}
    while isinstance(rows.get(cur), dict):
        parent = rows[cur].get("parent")
        if not isinstance(parent, str) or parent in visited:
            break
        owners.add(parent)
        visited.add(parent)
        cur = parent
    return owners


def _sample_paths(items, limit=8):
    shown = ", ".join(items[:limit])
    return f"{shown} 외 {len(items) - limit}개" if len(items) > limit else shown


def _check_upstream_item(item, rows, files, seen, errors, *, require_deps: bool = True):
    node = item.get("node") if isinstance(item, dict) else None
    verdict = item.get("verdict") if isinstance(item, dict) else None
    if not isinstance(node, str) or node not in rows:
        errors.append(f"checked_upstream의 노드와 판정을 확인하세요. (알 수 없는 노드: {node!r})")
        return None, None
    if node in seen:
        errors.append(f"checked_upstream의 노드와 판정을 확인하세요. (중복 노드: {node})")
        return None, None
    if verdict not in ("ok", "fault"):
        errors.append(f"checked_upstream의 노드와 판정을 확인하세요. ({node}: {verdict!r})")
    owners = _allowed_owners(node, rows)
    proof = item.get("evidence")
    if isinstance(proof, str) and "smoke-fault:" in proof:
        ref = proof.strip().split()[0]
        bound = {key for key, row in rows.items() if row.get("smoke_stage", key) == files.get(ref)}
        if (verdict != "fault" or not ref.startswith("smoke-fault:") or ref not in files
                or (bound and node not in bound)):
            errors.append(f"{node} 단계의 현재 스모크 실패 참조는 해당 단계의 결함 근거로만 사용할 수 있습니다.")
    elif not isinstance(proof, str) or not any(k in proof and owner in owners for k, owner in files.items()):
        allowed = sorted(k for k, owner in files.items() if owner in owners and not k.startswith("smoke-fault:"))
        hint = f" (허용 경로 예: {_sample_paths(allowed)})" if allowed else ""
        errors.append(f"{node} 단계에서 확인한 실제 산출물이나 로그 경로를 적어 주세요.{hint}")
    deps = rows[node]["depends_on"]
    if require_deps and (missing := [k for k in deps if k not in seen]):
        errors.append(f"{node} 단계의 상류를 먼저 확인하세요. 누락된 상류: {', '.join(missing)}")
    if faulted := [k for k in deps if seen.get(k) == "fault"]:
        errors.append(
            f"{node} 단계의 상류를 먼저 확인하세요. 이미 결함(fault)으로 판정된 상류({', '.join(faulted)})의 "
            "하류 노드는 checked_upstream에 넣지 마세요."
        )
    return node, verdict


def _collect_checked_rows(value, rows, files, errors, *, require_deps: bool = True):
    checks = value.get("checked_upstream")
    if not isinstance(checks, list) or not checks:
        errors.append("checked_upstream에 실제 단계와 확인한 파일이 필요합니다.")
        return {}
    seen = {}
    for item in checks:
        node, verdict = _check_upstream_item(item, rows, files, seen, errors, require_deps=require_deps)
        if node is not None:
            seen[node] = verdict
    return seen


def checked_rows(value, rows, files):
    errors = []
    seen = _collect_checked_rows(value, rows, files, errors)
    if errors:
        raise ProtocolRefusal("\n".join(errors))
    return seen


def target_episodes(o):
    reported = {w["episode_id"] for w in defects(o) if not w.get("chapter_id") and w.get("episode_id")}
    last = latest(o)
    if reported:
        return reported
    if last.get("episode"):
        return {last["episode"]}
    return {e["id"] for e in last.get("episodes") or [] if e.get("id")}


def _missing_final_nodes(rows, seen, episodes):
    return sorted(
        k for k, row in rows.items()
        if seen.get(k) != "ok" and (not episodes or not row.get("episode") or row["episode"] in episodes)
    )


def validate(value, rows, files, final, changed, episodes=None, *, anchor="", focused: bool = False):
    if not isinstance(value, dict) or not isinstance(value.get("ambiguous"), bool):
        raise ProtocolRefusal("oneshot-diagnosis 블록과 ambiguous 판정이 필요합니다.")
    errors = []
    root = value.get("root_cause")
    root_valid = isinstance(root, str) and root in {*rows, engine.FINAL}
    if not root_valid:
        errors.append("root_cause에 현재 파이프라인의 노드 ID를 지정하세요.")
    if not isinstance(value.get("why"), str) or not re.search("[가-힣]", value["why"]):
        errors.append("why에 증상이 생긴 경계를 한국어로 설명하세요.")
    require_deps = not focused or root == engine.FINAL
    seen = _collect_checked_rows(value, rows, files, errors, require_deps=require_deps)
    touched = value.get("owns_touched")
    touched_valid = isinstance(touched, list) and all(map(engine.relative, touched))
    if not touched_valid:
        errors.append("owns_touched에 변경한 파일의 상대 경로를 적어 주세요.")
    if root == engine.FINAL and (missing := _missing_final_nodes(rows, seen, episodes)):
        errors.append(f"final-verify 전에 모든 상류 단계를 확인하세요. (미확인: {_sample_paths(missing)})")
    if root_valid and touched_valid:
        _collect_scope_errors(value, root, rows, seen, touched, changed, final, errors, anchor=anchor)
    if errors:
        raise ProtocolRefusal("\n".join(errors))
    return value


def check(spec, final, value, touched, *, anchor=""):
    o = spec["oneshot"]
    if not value:
        _, files = evidence(spec)
        hint = f" (허용 경로 예: {_sample_paths(sorted(files))})" if files else ""
        raise ProtocolRefusal(
            "단계 미지정 증상에 oneshot-diagnosis 블록이 필요합니다 "
            "(root_cause, checked_upstream, why, owns_touched, ambiguous)." + hint
        )
    rows = {r["id"]: r for r in nodes(spec, o["built_head"])}
    _, files = evidence(spec)
    validate(value, rows, files, final, touched, target_episodes(o), anchor=anchor, focused=_focused_mode(o))
    fields = {"last_diagnosis": value}
    last = latest(o)
    for key in ("measures", "cut_measures", "told"):
        if o.get(key):
            fields[key] = [{**r, "diagnosis": value} if r is last or key == "told" and r in defects(o) else r
                           for r in o[key]]
    return fields


def _collect_scope_errors(value, root, rows, seen, touched, changed, final, errors, *, anchor=""):
    if value["ambiguous"]:
        question = question_block(final)
        candidates = [node for node in seen if re.search(r"(?<![\w-])" + re.escape(node) + r"(?![\w-])", question)]
        reasons = []
        if changed or touched:
            reasons.append(f"변경 파일 있음: {_sample_paths(sorted(set(changed) | set(touched)))}")
        if len(candidates) < 2:
            reasons.append(f"후보 2개 미만 ({len(candidates)}개)")
        if "done-report" in final:
            reasons.append("done-report 포함됨")
        if reasons:
            errors.append(f"경합하는 두 후보와 근거를 제시하고 변경 없이 choices로 질문하세요. ({'; '.join(reasons)})")
    elif set(changed) != set(touched):
        parts = []
        if anchor:
            parts.append(f"기준 {anchor[:12]}..HEAD")
        missing = sorted(set(changed) - set(touched))
        extra = sorted(set(touched) - set(changed))
        if missing:
            parts.append(f"누락: {_sample_paths(missing, limit=10)}")
        if extra:
            parts.append(f"실제 변경 아님: {_sample_paths(extra, limit=10)}")
        errors.append(f"owns_touched에 실제 변경 파일을 기록하세요. ({'; '.join(parts)})")
    elif root != engine.FINAL:
        if seen.get(root) != "fault":
            errors.append(f"원인 단계({root})의 결함 근거가 필요합니다.")


def verify_scope(value, root, rows, seen, touched, changed, final, *, anchor=""):
    errors = []
    _collect_scope_errors(value, root, rows, seen, touched, changed, final, errors, anchor=anchor)
    if errors:
        raise ProtocolRefusal("\n".join(errors))
