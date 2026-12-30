"""Read-only proposal review. The caller holds the tree and owns the eventual transition."""

import hashlib
import json
from pathlib import Path
import re
import threading
import time

from agent import ChatSession
import requirement_fidelity as fidelity
from . import oneshot_harness as harness, oneshot_preflight, oneshot_slice

OWNER_HANDLERS: list = []  # Registered by the product decision router.
MAX_AUTO_REPIN_PER_TARGET = 1
MAX_AUTO_REPIN_PER_SLICE = 3
TIMEOUT = 60
FLAGS = {"no_threshold_relaxation", "no_fake_or_bypass", "grounded_in_preflight", "minimal_scope", "no_product_tradeoff"}
AUTO = ("auto_apply", "split_and_apply")
SCOPES = ("design", "fixtures", "plan", "timing")
PROMPT = (Path(__file__).parents[1] / "prompts/oneshot-proposal-arbiter.md").read_text(encoding="utf-8")


def target(o, author, scope, watch=None):
    if not author:
        return None
    candidates = []
    for role in ("evaluator", "review", "critic"):
        model, effort = harness.role_model(o, role)
        if not model and role == "evaluator" and watch:
            model, effort = watch()
        if not model:
            continue
        if harness.provider_of(model) != harness.provider_of(author):
            return model, effort
        if role in ("evaluator", "review") or author != model:
            candidates.append((model, effort))
    if candidates and scope in ("fixtures", "plan", "timing"):
        return candidates[0]
    return None


def _protected(spec, value):
    ids = {r["id"] for r in spec.get("requirements") or [] if (r.get("source") or {}).get("kind") == "original"}
    outside = (spec["oneshot"].get("design") or {}).get("outside") or []
    ids.update(n.get("id") for n in outside if isinstance(n, dict))
    return any(c["id"] in ids for c in value["changes"])


def _text(obj, key, limit):
    val = obj.get(key)
    if not isinstance(val, str) or not val.strip() or len(val) > limit:
        raise ValueError(key)
    return val.strip()


def _options(data):
    _text(data, "tradeoff_summary", 400)
    items = data.get("options")
    if not isinstance(items, list) or not 2 <= len(items) <= 4:
        raise ValueError("options")
    for item in items:
        if not isinstance(item, dict) or item.get("action_scope") not in (*SCOPES, "keep_strict"):
            raise ValueError("action_scope")
        for key in ("label", "summary", "tradeoff", "instruction"):
            _text(item, key, 1800)


def _filtered(value, ids):
    return {**value, "changes": [c for c in value["changes"] if c["id"] in ids]}


def _check_auto(data, value, spec, preflight):
    given = data.get("apply_change_ids")
    ids = [c["id"] for c in value["changes"]]
    if not isinstance(given, list) or not given or not all(isinstance(s, str) for s in given):
        raise ValueError("apply_change_ids")
    if len(given) != len(set(given)) or len(ids) != len(set(ids)) or _protected(spec, value):
        raise ValueError("original or duplicate")
    if data["decision"] == "split_and_apply":
        if not set(given) < set(ids) or oneshot_preflight.problem(spec, _filtered(value, given), preflight):
            raise ValueError("invalid subset")
    elif set(given) != set(ids):
        raise ValueError("missing target")


def verdict_of(raw, value, spec, preflight=None):
    match = re.fullmatch(r"```oneshot-proposal-arbiter[ \t]*\r?\n(.*?)\r?\n```", raw.strip(), re.S)
    if not match:
        raise ValueError("one fenced verdict required")
    data = json.loads(match[1])
    keys = {"decision", "invariants_preserved", "apply_change_ids", "rationale", "guidance_text",
            "forbidden_pattern", "tradeoff_summary", "options"}
    if not isinstance(data, dict) or set(data) != keys:
        raise ValueError("verdict keys")
    flags = data["invariants_preserved"]
    if not isinstance(flags, dict) or set(flags) != FLAGS or any(type(b) is not bool for b in flags.values()):
        raise ValueError("invariants_preserved")
    decision = data["decision"]
    _text(data, "rationale", 400)
    if not all(isinstance(data[k], str) for k in ("guidance_text", "forbidden_pattern", "tradeoff_summary")):
        raise ValueError("text fields")
    if not all(isinstance(data[k], list) for k in ("apply_change_ids", "options")):
        raise ValueError("list fields")
    if decision in AUTO:
        if not all(flags.values()):
            raise ValueError("contradictory approval")
        _check_auto(data, value, spec, preflight or {})
    elif decision == "reject_to_build":
        fidelity.check(spec, _text(data, "guidance_text", 1800))
    elif decision == "escalate_owner":
        _options(data)
    else:
        raise ValueError("decision")
    return data


def _ask(path, model, effort, prompt, halt, usage):
    chat = ChatSession(path, tools="Read,Glob,Grep", isolated=True, model=model, effort=effort, system=PROMPT)
    try:
        result = ""
        for event in chat.say(prompt, halt):
            meta = event.meta or {}
            if event.kind == "error" or meta.get("error"):
                raise RuntimeError("arbiter provider")
            if event.kind == "done":
                usage.update({k: meta[k] for k in ("tokens", "cost_usd", "cost_partial") if k in meta})
                result = event.text
        return result
    finally:
        chat.close()


def bounded(call, run, deadline, model, usage):
    """One independent inference with a hard wall-clock limit and propagation of the parent stop."""
    stop, done = threading.Event(), threading.Event()
    result = []

    def invoke():
        try:
            result.append(call(stop))
        except Exception:
            pass  # An empty result is always unavailable.
        finally:
            done.set()

    start = time.monotonic()
    if start >= deadline or run.halt.is_set():
        raise TimeoutError
    try:
        threading.Thread(target=invoke, daemon=True, name="contract-audit").start()
        while not done.wait(0.05):
            if run.halt.is_set() or time.monotonic() >= deadline:
                raise TimeoutError
        if not result or not result[0] or run.halt.is_set() or time.monotonic() >= deadline:
            raise RuntimeError("review unavailable")
        return result[0]
    finally:
        stop.set()
        if hasattr(run, "author_calls"):
            run.author_calls.append((model.startswith("codex:"), time.monotonic() - start, dict(usage)))


def _spent(o, targets):
    budget = o.get("co_evolution_budget") or {}
    if budget.get("slice_total", 0) >= MAX_AUTO_REPIN_PER_SLICE:
        return True
    for name in targets:
        item = (budget.get("by_target") or {}).get(name) or {}
        if item.get("design_head") == o.get("design_head") and item.get("count", 0) >= MAX_AUTO_REPIN_PER_TARGET:
            return True
    return False


def _owner(reason):
    return {"decision": "escalate_owner", "reason_code": reason}


def _evidence(spec, entry, value, excerpts):
    o = spec["oneshot"]
    design, requirements = oneshot_slice.part(spec)
    return json.dumps({"requirements": requirements, "design": design, "preflight": entry.get("preflight"),
                       "escalation": entry.get("escalation"), "excerpts": excerpts(), "proposal": value,
                       "forbidden_paths": (o.get("rrsi") or {}).get("forbidden_paths"),
                       "budget": o.get("co_evolution_budget")}, ensure_ascii=False)


def _review(path, run, spec, entry, value, selected, prompt, secret):
    model, effort = selected
    deadline = time.monotonic() + TIMEOUT
    if secret(prompt):
        return _owner("arbiter_unavailable")
    for _ in range(2):
        usage = {"prompt_chars": len(prompt), "tool_counts": {}}
        raw = bounded(lambda halt: _ask(path, model, effort, prompt, halt, usage), run, deadline, model, usage)
        if secret(raw):
            return _owner("arbiter_unavailable")
        try:
            data = verdict_of(raw, value, spec, entry.get("preflight"))
        except ValueError:
            prompt += "\nInvalid verdict. Check the schema, evidence and consistency and return one fenced block."
            continue
        return {**data, "model": model, "provider": harness.provider_of(model),
                "reason_code": "tradeoff" if data["decision"] == "escalate_owner" else ""}
    return _owner("arbiter_unavailable")


def adjudicate(path, run, spec, entry, value, *, author, excerpts, excluded, secret, watch=None):
    """Adjudicate without mutating a run or invoking a writer while its worktree is held."""
    scope = value.get("scope", "design")
    if scope == "maintenance" or entry.get("source") == "pin-check":
        return None
    try:
        if fidelity.issue(spec, value) or excluded(json.dumps(value, ensure_ascii=False)):
            return {"decision": "reject_to_build", "guidance_text": "Keep the approved sources and requirements. "
                    "Repair the implementation without changing the protected constraint.", "reason_code": "policy"}
        o = spec["oneshot"]
        ids = [c["id"] for c in value["changes"]]
        if _protected(spec, value):
            return _owner("tradeoff")
        if _spent(o, ids):
            return _owner("budget_exhausted")
        selected = target(o, author, scope, watch)
        if not selected or not ids or o.get("tell_pending"):
            return _owner("arbiter_unavailable")
        verdict = _review(path, run, spec, entry, value, selected, _evidence(spec, entry, value, excerpts), secret)
        if excluded(verdict.get("guidance_text", "")):
            return _owner("arbiter_unavailable")
        return verdict
    except Exception:
        return _owner("arbiter_unavailable")


def approved(value, verdict):
    ids = verdict["apply_change_ids"]
    pending = [c["id"] for c in value["changes"] if c["id"] not in ids]
    if not pending:
        return value, []
    # Free-form impact/reason can refer to deferred edits. Never feed those back as directions.
    return {**_filtered(value, ids), "reason": "Apply only the listed corrections.", "impact": {}}, pending


def context(spec, entry, value, verdict, digests):
    o, ts = spec["oneshot"], entry["ts"]
    budget = o.get("co_evolution_budget") or {"reset_boundary_ts": ts, "slice_total": 0, "by_target": {}}
    targets = [c["id"] for c in value["changes"]]
    by_target = dict(budget["by_target"])
    for name in targets:
        by_target[name] = {"design_head": o.get("design_head"), "last_ts": ts, "count": 1,
                           "last_artifact_sha256": next(iter(digests.get(name, [])), "")}
    budget = {**budget, "slice_total": budget["slice_total"] + 1, "by_target": by_target}
    design, requirements = oneshot_slice.part(spec)
    expected = {t["id"]: t for t in design.get("tests") or []}
    source = json.dumps(value, sort_keys=True, ensure_ascii=False).encode()
    meta = {"escalation_ts": ts, "proposal_hash": hashlib.sha256(source).hexdigest(), "targets": targets,
            "scope": value.get("scope", "design"), "auto_approved": True, "repin_rejects": 0,
            "arbiter_model": verdict["model"], "arbiter_provider": verdict["provider"],
            "expected_invariants": expected, "approved_proposal": value, "requirements": requirements,
            "source_exclusions": o.get("source_exclusions") or [],
            "assumptions": design.get("assumptions") or [], "outside": design.get("outside") or [],
            "previous_manifest_digests": sorted({d for name in targets for d in digests.get(name, [])})}
    return budget, meta
