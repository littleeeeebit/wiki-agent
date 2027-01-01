"""Server evidence before a build can ask the owner to change a contract.

The evidence the server can hand the author: the slice allocation of the plan, the modules a later slice owns, and
the checks that stop a proposal contradicting that evidence. The probe and the design check that need the build
and the contract live in `oneshot_build`; this module only reads the slice plan.
"""

import json
import re

from . import oneshot_slice

CALL_GUIDANCE = (
    "Use the current metric.calls permissions from the committed baseline over old rejections. "
    "Each metric may list its mapped out-of-slice calls. Permission proves neither execution nor plan validity. "
    "Preserve real call coverage and frozen tests. Reconcile local implementation or unpinned checks in build."
)


def future_modules(o):
    rows = o.get("slices") or []
    avail = oneshot_slice.available_modules(rows)
    sid = o.get("active_slice")
    ready = avail.get(sid)
    if ready is None and sid:
        fix = oneshot_slice.find({"oneshot": o}, sid)
        if fix.get("resume_slice"):
            ready = set(fix["modules"]) if fix.get("revision") else avail.get(fix.get("slice"))
    if ready is None:
        return {}
    owners = {mid: row["id"] for row in rows for mid in row.get("modules", []) if mid not in ready}
    return {key: owners[m["id"]] for m in o["design"].get("modules", []) if m["id"] in owners
            for key in (m["id"], m.get("name")) if key}


def summary(check):
    pending = sorted(set(check.get("after_measure", {})) - set(check["failed"]))
    return (f"명세 변경 전 고정 검사 {check['cases']}개 확인"
            + (f" · 통과 {', '.join(check['passed'])}" if check.get("passed") else "")
            + (f" · 실패 {', '.join(check['failed'])}" if check["failed"] else "")
            + (f" · 실측 후 검사 {', '.join(pending)}" if pending else "")
            + (" · 계획 오류" if check.get("plan_valid") is False else "")
            + " · 기동 검사 미실행")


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
    if escalation.get("scope") == "plan" and target.endswith(".calls") and (permissions := check.get("inherited_calls")):
        # Only answer a direct permission question, never a mention in the conflict or history.
        question = str(escalation.get("question", "")).strip()
        active = re.escape(check.get("slice") or "current")
        request = re.fullmatch(
            rf"(?i:can|may) (?:{re.escape(target)} include |the server (?:authorize|allow) (?:inherited )?)"
            rf"(X\d+)(?: (?:\w+ )*coverage in the (?:current|{active}) measurement plan)?"
            r"(?: while preserving [\w -]+)?\?", question)
        if request and request[1] in permissions.get(target.removesuffix(".calls"), []):
            context = question + " " + str(escalation.get("conflict", ""))
            if set(re.findall(r"\bX\d+\b", context)) == {request[1]}:
                return f"{target} may include {request[1]}. " + CALL_GUIDANCE
    targets = re.findall(r"\bT\d+\b", target)
    future = check.get("future_modules", {})
    if later := {key: future[key] for key in re.findall(r"\w+", target) if key in future}:
        return (f"These project modules belong to other slices: {later}. Keep their contracts and tests with "
                "their owners. Remove the premature call from this path and verify the current slice independently.")
    # Episode pins require evidence here without transferring ownership of the test definition.
    if later := misplaced(check, set(targets) - set(check.get("after_measure", {}))):
        return f"These checks belong outside this slice: {later}. Follow the server allocation {check['allocation']}."
    if set(targets).intersection(check.get("unavailable", [])):
        return ("The live dependency is unavailable. Reuse an installed runtime or declare just the missing input "
                "in setup-manifest.json, start its service, then verify the same operation. Keep the assertions.")
    if targets and check and not set(targets).intersection(check["failed"]):
        pending = {t: episode for t, episode in check.get("after_measure", {}).items() if t in targets}
        if pending:
            return (f"These pinned checks await real episode evidence in this slice: {pending}. "
                    "The ordinary runner skipped them as required. Keep their assertions and timing.")
        return "The server verified that the targeted cases passed. Continue from that result."
    return ""


def owner_rejected_measure(o: dict | None) -> bool:
    """True while repairing after the owner rejected a real-service measurement of the current build."""

    if not o or o.get("stage") != "measure" or o.get("fix") != "measure":
        return False
    last = (o.get("measures") or [None])[-1]
    return bool(last and last.get("head") == o.get("built_head") and (last.get("owner") or {}).get("approve") is False)


def _review_fixture_allowed(o: dict | None, changes: list, failed: set[str]) -> bool:
    if not o or o.get("fix") != "review" or not changes:
        return False
    config = {str(p).replace("\\", "/").lstrip("./") for p in (o.get("runner_config") or [])}
    editable = [str(p).replace("\\", "/").lstrip("./") for p in (o.get("contract") or []) if str(p).replace("\\", "/").lstrip("./") not in config]
    if not editable:
        return False
    bases = {p.rsplit("/", 1)[-1]: p for p in editable}
    for change in changes:
        cid = str(change.get("id") or "").replace("\\", "/").lstrip("./")
        if not cid:
            return False
        if cid in failed or cid in editable:
            continue
        if any(cid == base or cid.startswith(base + ":") or cid.startswith(base + ".") for base in bases):
            continue
        return False
    return True


def _owner_measure_fixture_allowed(o: dict | None, ids: list, changes: list) -> bool:
    if not owner_rejected_measure(o) or not changes:
        return False
    config = {str(p).replace("\\", "/").lstrip("./") for p in (o.get("runner_config") or [])}
    editable = [str(p).replace("\\", "/").lstrip("./") for p in (o.get("contract") or [])
                if str(p).replace("\\", "/").lstrip("./") not in config]
    bases = {p.rsplit("/", 1)[-1]: p for p in editable}
    planned_ids = {str(t.get("id")) for t in ((o.get("design") or {}).get("tests") or [])
                   if isinstance(t, dict) and t.get("id")}
    allowed_ids = planned_ids | {str(t) for t in (o.get("tests") or []) if t}
    for change in changes:
        cid = str(change.get("id") or "").replace("\\", "/").lstrip("./")
        if not cid:
            return False
        if re.fullmatch(r"T\d+", cid) and (not allowed_ids or cid in allowed_ids):
            continue
        if cid in editable or any(cid == base or cid.startswith(base + ":") or cid.startswith(base + ".")
                                  for base in bases):
            continue
        return False
    return True


def fixture_problem(value: dict, check: dict, ids: list, changes: list, *, o: dict | None = None) -> str:
    """Why a `fixtures` proposal does not match the preflight evidence, or empty."""

    if value.get("scope") != "fixtures":
        return ""
    failed = set((check or {}).get("failed") or ())
    if _review_fixture_allowed(o, changes, failed) or _owner_measure_fixture_allowed(o, ids, changes):
        return ""
    if not ids or len(ids) != len(changes) or not set(ids) <= failed:
        return "A fixture correction needs a reproduced failure for each targeted test in the current slice."
    if set(ids).intersection((check or {}).get("unavailable") or ()):
        return "Restore the missing runtime or connection and rerun the affected checks with the real service."
    return ""


def problem(spec, value, check):
    if not isinstance(value, dict):
        return ""
    o = oneshot_slice.reading(spec) if isinstance(spec.get("oneshot"), dict) else {}
    raw = value.get("changes", [])
    changes = [c for c in raw if isinstance(c, dict)] if isinstance(raw, list) else []
    owner_rejected = owner_rejected_measure(o)
    if value.get("scope") == "fixtures" and not check and not owner_rejected and (o.get("design") or {}).get("outside"):
        return "Reproduce the failure against the real service before changing its contract tests."
    if not check and not (owner_rejected and value.get("scope") == "fixtures"):
        return ""
    ids = [c["id"] for c in changes if re.fullmatch(r"T\d+", str(c.get("id", "")))]
    if check and (later := misplaced(check, ids)):
        return f"Do not rewrite checks from another slice: {later}."
    if why := fixture_problem(value, check or {}, ids, changes, o=o):
        return why
    impact = value.get("impact")
    if not isinstance(impact, dict) or any(not isinstance(impact.get(k), str) or not impact[k].strip()
                                           for k in ("verification", "next_stage", "remaining_risks")):
        return "Predict the verification result, next stage and remaining risks before proposing a change."
    return ""
