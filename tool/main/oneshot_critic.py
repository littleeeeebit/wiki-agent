"""Screen one committed change before spending the slice's evaluation budget."""

import json
import logging
import os
from pathlib import Path
import re
import subprocess

import agent
from common import errorlog, masked
from common.budget import Budget
from common.source_paths import CODE, DISABLE, HUNK, is_test_path

from . import knowledge, oneshot_criteria, oneshot_harness, oneshot_rrsi, oneshot_slice, oneshot_spec, specs
from .oneshot_refusal import ProtocolWhy

MAX_CRITIC_REJECTS = 1
DIFF_BYTES = 60 * 1024
TIMEOUT = 30
SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["verdict", "reasons", "risk_notes"],
    "properties": {
        "verdict": {"type": "string", "enum": ["accept", "reject"]},
        "reasons": {"type": "array", "items": {"type": "string"}},
        "risk_notes": {"type": "array", "items": {"type": "string"}},
    },
}
BYPASS = re.compile(
    r"""(?ix)\b(?:(?:use|enable|force)_?mocks?|mock_?mode|(?:skip|bypass)_?(?:validation|auth|checks?|tests?)"""
    r"""|force_?pass|fake_?success)\b["']?\s*[:=]\s*(?:true|1)\b"""
    r"""|\breturn\s+(?:mock|fake|hardcoded)_?(?:response|result|output|success)\b"""
    r"""|\b(?:getenv|environ(?:\.get)?|process\.env)\s*[(\[.]\s*["']?PYTEST_CURRENT_TEST\b"""
)


def _added(diff):
    name, line = "", None
    for raw in diff.splitlines():
        if raw.startswith("diff --git "):
            name, line = "", None
        elif line is None and raw.startswith("+++ "):
            name = raw[4:].split("\t")[0].removeprefix("b/")
        elif raw.startswith("@@") and (match := HUNK.match(raw)):
            line = int(match[2])
        elif line is not None and raw.startswith(("+", " ")):
            if raw.startswith("+"):
                yield name, line, raw[1:]
            line += 1


def precheck(diff, pinned_contracts, hide):
    """Return locations only. Neither a credential nor a matching source line belongs in a refusal."""
    secrets = [v.casefold() for v in hide or {} if v]
    pins = {str(p).replace("\\", "/") for p in pinned_contracts}
    reasons, last = [], None
    for name, number, text in _added(diff):
        if name != last:
            last = name
            code = name in pins or Path(name).suffix.lower() in CODE
            production = name in pins or (code and not is_test_path(name))
        lower = text.casefold()
        if secrets and any(v in lower for v in secrets):
            reason = "Remove the embedded secret."
        elif not code:
            continue
        elif DISABLE.match(text):
            reason = "Restore the disabled test."
        elif production and not text.lstrip().startswith(("#", "//", "*")) and BYPASS.search(text):
            reason = "Remove the hardcoded mock or validation bypass."
        else:
            continue
        reasons.append(masked(f"{name}:{number} {reason}", hide))
        if len(reasons) == 3:
            break
    return reasons


def _unavailable(error):
    logging.getLogger(__name__).warning("OneShot critic unavailable (%s)", type(error).__name__)
    return {"verdict": "accept", "risk_notes": ["critic_unavailable"]}


def _parse(raw):
    if fence := re.fullmatch(r"```(?:json)?(.*)```", raw.strip(), re.IGNORECASE | re.DOTALL):
        raw = fence[1]
    answer = json.loads(raw)
    if not isinstance(answer, dict) or answer.keys() != SCHEMA["properties"].keys():
        raise ValueError("critic fields")
    for key in ("reasons", "risk_notes"):
        if not isinstance(answer[key], list) or not all(isinstance(s, str) and s.strip() for s in answer[key]):
            raise ValueError("critic evidence")
    reasons = answer["reasons"]
    if answer["verdict"] not in ("accept", "reject") or (answer["verdict"] == "reject") != bool(reasons):
        raise ValueError("critic verdict")
    if not all(re.fullmatch(r"[^:\r\n]+:[1-9]\d*:?[ \t]+\S.*", s) for s in reasons):
        raise ValueError("critic location")
    return answer


def _critic_target(o: dict) -> tuple[str, str]:
    if model := os.environ.get("ONESHOT_CRITIC_MODEL", "").strip():
        return model, os.environ.get("ONESHOT_CRITIC_EFFORT", "low")

    provider = oneshot_harness.provider_of

    builder, _ = oneshot_harness.role_model(o)
    target = builder
    for role in ("review", "spec", "research"):
        model, _ = oneshot_harness.role_model(o, role)
        if model and provider(model) != provider(builder):
            target = model
            break
    if target.startswith("agy:"):
        # Antigravity selects an exact account model ID and offers no separate effort setting.
        return target, ""
    if target.startswith("gemini:"):
        return target, ""
    if target.startswith("codex:"):
        return target, "low"
    return ("sonnet" if "haiku" in builder.lower() else "haiku"), "low"


def _ask(payload, model, effort, halt):
    answer = None
    for event in agent.oneshot("oneshot-diff-critic.md", payload, model, effort, halt, output_schema=SCHEMA):
        if event.kind == "error" or (event.meta or {}).get("error"):
            raise RuntimeError("critic provider")
        if event.kind == "done":
            answer = event.text
    return answer


def _clip(diff):
    data = diff.encode("utf-8")
    if len(data) <= DIFF_BYTES:
        return diff
    # A partial last line can expose the prefix of a secret before masking.
    return data[:DIFF_BYTES].rpartition(b"\n")[0].decode("utf-8")


def _repair_failure(spec, hide):
    """Use only the active lane's judged record on the repair base, never the proposed plan."""
    from .oneshot_kept import cleaned
    from .oneshot_measure_episodes import judged_metrics

    o = spec["oneshot"]
    if o.get("fix") != "measure" or not o.get("built_head"):
        return None
    last = next((r for r in reversed(oneshot_slice.measures(spec)) if r.get("head") == o["built_head"]), {})
    if last.get("status") != "failed" or last.get("manual") or last.get("partial"):
        return None
    rows = judged_metrics(last, last.get("mode"))
    node = oneshot_criteria.metric_observations(last, [m if isinstance(m.get("value"), (int, float))
                                                      else {**m, "value": None} for m in rows])
    failed = []
    for m in rows:
        if m.get("id") not in node.get("failed", ()):
            continue
        bound = m.get("pass") or {}
        row = {"id": m["id"], "requirements": (m.get("requirements") or [])[:8],
               "calls": (m.get("calls") or [])[:8], "value": m["value"]}
        if bound.get("op") in ("<", "<=", ">", ">=", "==") and isinstance(bound.get("value"), (int, float)):
            row["pass"] = {"op": bound["op"], "value": bound["value"]}
        if re.fullmatch(r"[\w%° .-]+(?:/[\w%]+)?", m.get("unit") or ""):
            row["unit"] = m["unit"][:32]
        text = errorlog.redact(masked(m.get("what") or "", hide))
        row["what"] = re.sub(r"\S*[\\/]\S*", "[path]", text)[:160]
        failed.append(row)
        if len(failed) == 4:
            break
    return cleaned({"episode": last.get("episode"), "failed": failed,
                    "unobserved": node.get("unobserved", [])[:8]}, hide or {})


def screen(spec, path, candidate, diff, intent_summary, *, plan=None, hide=None):
    """One tool-free model turn. The deadline also bounds a provider that never acknowledges cancellation."""
    try:
        budget = Budget(seconds=TIMEOUT, calls=1, candidates=1)
        o, row = spec["oneshot"], oneshot_slice.current(spec)
        _, requirements = oneshot_slice.part(spec)
        def safe(text):
            return errorlog.redact(masked(text, hide))

        summary = {"repair": o.get("fix")}
        if failure := _repair_failure(spec, hide):
            summary["host_failure"] = failure
        summary.update(slice=row.get("title"), modules=row.get("modules"))
        goal = spec.get("goal") or (o.get("intent") or {}).get("restated")
        if o.get("retold"):
            from .oneshot_tell import retell_history

            recent, _ = retell_history(o)
            changed = {key: n for n, entry in enumerate(recent) for key in entry.get("changed") or []}
            if changed:
                requirements.sort(key=lambda r: changed.get(r["id"], -1), reverse=True)
                summary["requirements"] = [
                    {"id": r["id"], "text": safe(r.get("text") or "")[:500],
                     "postconditions": list(reversed(r.get("postconditions") or []))} for r in requirements]
        summary["goal"] = goal
        summary.setdefault("requirements", requirements)
        if not intent_summary:
            subject = specs.sh(["git", "log", "-1", "--format=%s", candidate], path, 3)
            subject.check_returncode()
            intent_summary = subject.stdout.strip()

        payload = {"candidate": candidate, "scope": safe(json.dumps(summary, ensure_ascii=False))[:4000],
                   "intent": safe(intent_summary)[:600], "diff": _clip(safe(diff))}
        declarations = ""
        for metric in (plan or {}).get("metrics", []):
            row = safe(metric["id"]) + ": " + ", ".join(map(safe, metric["calls"])) + "\n"
            if len(declarations) + len(row) > 4000:
                break
            declarations += row
        payload["declared_metric_calls"] = declarations
        model, effort = _critic_target(o)
        try:
            raw = knowledge.bounded(lambda: _ask(payload, model, effort, budget.cancel), budget)
            budget.check()
        finally:
            budget.cancel.set()
        if raw is None:
            raise TimeoutError
        return _parse(raw)
    except Exception as exc:
        return _unavailable(exc)


def hidden(run):
    return {**(getattr(getattr(run, "chat", None), "hide", None) or {}), **(getattr(run, "gate_hide", None) or {})}


def _diff(path, anchor, candidate, exclude=()):
    result = specs.sh(["git", "-c", "core.quotepath=false", "diff", "--no-ext-diff", "--no-textconv", "--no-color",
                       "--src-prefix=a/", "--dst-prefix=b/", anchor, candidate, "--",
                       *(f":(exclude,literal){name}" for name in exclude)], path, 5)
    result.check_returncode()
    return result.stdout


def _repair_diff(path, base, candidate, o):
    built = o.get("built_head")
    if not base or not built or built in (base, candidate):
        return ""
    if not isinstance(built, str) or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", built):
        return ""
    reviewed = (o.get("reviews") or [{}])[-1]
    measured = (o.get("measures") or [{}])[-1]
    if not ((isinstance(reviewed, dict) and reviewed.get("head") == built
             and reviewed.get("verdict") in ("approve", "refuse"))
            or (isinstance(measured, dict) and measured.get("head") == built
                and measured.get("status") in ("failed", "passed", "owner", "episodes"))):
        return ""
    from .oneshot_review import _is_ancestor

    try:
        if _is_ancestor(path, base, built) and _is_ancestor(path, built, candidate):
            return _diff(path, built, candidate)
    except (OSError, subprocess.SubprocessError):
        pass
    return ""


def _implementation_diff(path, anchor, candidate, o, diff):
    design = o.get("design_head")
    if not o.get("design") or not isinstance(design, str) or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", design):
        return diff
    from .oneshot_review import _is_ancestor

    def sheets(head):
        result = specs.sh(["git", "ls-tree", "-z", head, "--", *oneshot_spec.design_files(o)], path, 5)
        result.check_returncode()
        return {line for line in result.stdout.split("\0") if line.startswith("100644 blob ")}

    try:
        if _is_ancestor(path, anchor, design) and (design == candidate or _is_ancestor(path, design, candidate)):
            same = sheets(design) & sheets(candidate)
            if same:
                return _diff(path, anchor, candidate, [line.split("\t", 1)[1] for line in same])
    except (OSError, subprocess.SubprocessError):
        pass
    return diff


def _retell_diff(path, base, candidate, o):
    design, tests = o.get("design_head"), o.get("tests_head")
    if not base or not o.get("design") or not o.get("retold") or oneshot_slice.design_cutoff(o) is None:
        return ""
    if not all(isinstance(h, str) and re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", h) for h in (design, tests)):
        return ""
    from .oneshot_review import _is_ancestor

    try:
        if (_is_ancestor(path, base, design) and _is_ancestor(path, design, tests)
                and _is_ancestor(path, tests, candidate)):
            current = _diff(path, tests, candidate)
            if current:
                patch = "Current implementation since accepted tests:\n" + current
                if len(patch.encode("utf-8")) >= DIFF_BYTES:
                    return patch
                earlier = _implementation_diff(path, base, tests, o, _diff(path, base, tests))
                return patch + "\nEarlier work through accepted tests:\n" + earlier
    except (OSError, subprocess.SubprocessError):
        pass
    return ""


def _candidate(path, run, spec, candidate, o, plan):
    base = oneshot_slice.base(spec)
    anchor = base or o.get("turn_head") or o.get("tests_head")
    if not anchor or anchor == candidate:
        return None
    diff = _diff(path, anchor, candidate)
    hide = hidden(run)
    if reasons := precheck(diff, o.get("contract") or [], hide):
        return {"verdict": "reject", "reasons": reasons, "risk_notes": []}
    if base:
        if repair := _repair_diff(path, base, candidate, o):
            diff = _implementation_diff(path, o["built_head"], candidate, o, repair)
        else:
            diff = _retell_diff(path, base, candidate, o) or _implementation_diff(path, base, candidate, o, diff)
    diff = _clip(diff)
    if not diff.strip():
        return None
    result = screen(spec, path, candidate, diff, getattr(run, "trial_summary", ""), plan=plan, hide=hide)
    return {**result, **{key: [errorlog.redact(masked(s, hide))[:300] for s in result.get(key, [])[:4]]
                         for key in ("reasons", "risk_notes")}}


def _limit():
    try:
        return max(1, min(2, int(os.environ.get("ONESHOT_CRITIC_MAX_REJECTS", MAX_CRITIC_REJECTS))))
    except ValueError:
        return MAX_CRITIC_REJECTS


def check(path: Path, run, spec: dict, candidate: str, plan=None) -> str:
    """A repair changes HEAD, never the allowance. New evaluation or review evidence starts another round."""
    try:
        if (getattr(run, "verify_head", "") or not candidate or not oneshot_slice.verifying(spec)
                or os.environ.get("ONESHOT_CRITIC", "1").strip().lower() in ("off", "0", "false", "no")):
            return ""
        row = oneshot_slice.current(spec)
        store = oneshot_spec.slice_store(spec["repo"], row["id"]) if row else oneshot_spec.store(spec["repo"])
        o = store.get()
        key = [oneshot_rrsi.scope(o, "build"), oneshot_slice.base(spec),
               len(o.get("measures") or []), len(o.get("reviews") or [])]
        same = o.get("critic_round") == key
        count = int(o.get("critic_rejects") or 0) if same else 0
        if count >= _limit():
            return ""
        try:
            result = _candidate(path, run, spec, candidate, o, plan)
        except Exception as exc:
            result = _unavailable(exc)
        if not result:
            return ""
        reject = result["verdict"] == "reject"
        reasons = result.get("reasons", [])
        prior = (o.get("critic_risk_notes") or []) if same else []
        notes = list(dict.fromkeys([*prior, *reasons, *result["risk_notes"]]))[-8:]
        # Charge before returning a refusal. Even a failed write must let evaluation proceed.
        store.put(critic_round=key, critic_rejects=count + int(reject), critic_risk_notes=notes)
        if reject:
            return ProtocolWhy("Pre-evaluation findings\n" + "\n".join(reasons))
    except Exception as exc:
        _unavailable(exc)
    return ""
