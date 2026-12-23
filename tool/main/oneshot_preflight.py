"""Server evidence before a build can ask the owner to change a contract."""

import json
import re
from pathlib import Path

from . import oneshot_contract as contract, oneshot_slice


def allocation(design, rows):
    """Replay the plan without legacy pins, which would otherwise conceal a misplaced test."""
    run = {"design": design, "slices": [{**s, "cases": []} for s in rows]}
    return {row["id"]: [t["id"] for t in contract.planned(
        {"oneshot": {**run, "active_slice": row["id"]}})] for row in rows}


def check_design(spec, design):
    rows = spec["oneshot"].get("slices") or design.get("slices")
    if not rows or not design.get("modules"):
        return
    plan = allocation(design, rows)
    ready = oneshot_slice.available_modules(rows)
    modules = {m["id"] for m in design["modules"]}
    for test in design.get("tests", []):
        required = modules.intersection(test.get("depends_on") or [])
        assigned = [sid for sid, ids in plan.items() if test["id"] in ids]
        if required and (len(assigned) != 1 or not required <= ready[assigned[0]]):
            raise ValueError(f"{test['id']} 검사는 {sorted(required)} 모듈이 모두 준비된 뒤 한 번 배정해야 합니다.")


def future_modules(o):
    rows = o.get("slices") or []
    ready = oneshot_slice.available_modules(rows).get(o.get("active_slice"))
    if ready is None:
        return {}
    owners = {mid: row["id"] for row in rows for mid in row.get("modules", []) if mid not in ready}
    return {key: owners[m["id"]] for m in o["design"].get("modules", []) if m["id"] in owners
            for key in (m["id"], m.get("name")) if key}


def probe(path: Path, run, spec: dict) -> dict:
    """Only the previously pinned runner can execute. Never run a command supplied in a proposal."""
    from . import oneshot_build as build, oneshot_measure_plan as measure

    o = spec.get("oneshot") or {}
    if o.get("stage") != "build" or not o.get("tests_head") or not o.get("runner") or not o.get("cases"):
        return {}
    if run.halt.is_set():
        raise ValueError("명세 변경 전 검사를 중지했습니다.")
    if why := build.pinned(path, o):
        raise ValueError(why)
    build.provision.requested(path, o)
    unavailable = set()
    found = build.junit(path, run, spec, o["runner"], unavailable=unavailable)
    due = contract.deferred(o)
    failed, missing = [], []
    for test in contract.planned(spec):
        pins = [case for case in o["cases"] if contract.named(test["test_name"], case[1])]
        if not pins or contract.green(pins, found, due):
            failed.append(test["id"])
            if any(case[1] in unavailable for case in pins):
                missing.append(test["id"])
    try:
        measure.planned(path, spec, "HEAD")
        plan = True
    except ValueError:
        plan = False
    dirty = bool(build.specs.dirty(path))
    return {"head": build.head(path), "pin": o["tests_head"], "slice": o.get("active_slice"),
            "cases": len(o["cases"]), "failed": failed, "unavailable": missing, "measurement_ready": plan,
            "dirty": dirty,
            "allocation": allocation(o["design"], o.get("slices") or []), "future_modules": future_modules(o)}


def misplaced(check, ids):
    if not check.get("allocation") or check.get("slice") not in check["allocation"]:
        return []
    current = check["allocation"].get(check["slice"], [])
    return sorted(set(ids) - set(current))


def guidance(why, check):
    text = (why + " Keep the approved criteria. Resolve the underlying cause in the current stage and run the real "
            "checks. Verify the next smoke and measurement prerequisites. Server evidence: " + json.dumps(check))
    return "```guidance\n" + json.dumps({"text": text}) + "\n```"


def redirect(check, escalation):
    target = str(escalation.get("target", ""))
    targets = re.findall(r"\bT\d+\b", target)
    future = check.get("future_modules", {})
    if later := {key: future[key] for key in re.findall(r"\w+", target) if key in future}:
        return (f"These project modules belong to other slices: {later}. Keep their contracts and tests with "
                "their owners. Remove the premature call from this path and verify the current slice independently.")
    if later := misplaced(check, targets):
        return f"These checks belong outside this slice: {later}. Follow the server allocation {check['allocation']}."
    if set(targets).intersection(check.get("unavailable", [])):
        return ("The live dependency is unavailable. Reuse an installed runtime or declare just the missing input "
                "in setup-manifest.json, start its service, then verify the same operation. Keep the assertions.")
    if targets and check and not set(targets).intersection(check["failed"]):
        return "The server reran the targeted cases successfully. Continue from that result."
    return ""


def problem(spec, value, check):
    if not isinstance(value, dict):
        return ""
    raw = value.get("changes", [])
    changes = [c for c in raw if isinstance(c, dict)] if isinstance(raw, list) else []
    if value.get("scope") == "fixtures" and not check and (spec["oneshot"].get("design") or {}).get("outside"):
        return "Reproduce the failure against the real service before changing its contract tests."
    if not check:
        return ""
    ids = [c["id"] for c in changes if re.fullmatch(r"T\d+", str(c.get("id", "")))]
    if later := misplaced(check, ids):
        return f"Do not rewrite checks from another slice: {later}."
    if value.get("scope") == "fixtures" and (not ids or len(ids) != len(changes) or not set(ids) <= set(check["failed"])):
        return "A fixture correction needs a reproduced failure for each targeted test in the current slice."
    if value.get("scope") == "fixtures" and set(ids).intersection(check.get("unavailable", [])):
        return "Restore the missing runtime or connection and rerun the affected checks with the real service."
    impact = value.get("impact")
    if not isinstance(impact, dict) or any(not isinstance(impact.get(k), str) or not impact[k].strip()
                                           for k in ("verification", "next_stage", "remaining_risks")):
        return "Predict the verification result, next stage and remaining risks before proposing a change."
    return ""
