"""OneShot's outer search. A candidate is one work turn, never a tool call.

Keep the developer's workspace intact. Checkpoints are immutable Git references;
a rejected working copy is repairable, never evidence for a newer head.
"""
from __future__ import annotations

import time

from improvement import Experiment, digest

from . import oneshot_gate_failure, oneshot_slice
from .tracing import usage

# A sorted priority order is intentional. Only one challenger runs at a time in a lane.
METHODS = {
    "reuse": "Trace the unmet outcome to the existing shared implementation and repair it there.",
    "boundary": "Test a different hypothesis at the first failing interface. Inspect its producer and actual input.",
    "simplify": "Measure a smaller solution. Remove a redundant path or replace it with an existing facility.",
    "alternative": "Use a different implementation or decomposition, preserving the public contract.",
}
TEST_METHODS = {
    "reuse": "Trace the failing contract test to the shared real-service or fixture helper without weakening assertions.",
    "boundary": "Inspect the actual live or offline input at the failing interface and exercise the real contract path.",
    "simplify": "Keep the test setup minimal and deterministic without dropping assertions or accepting fallback/UNKNOWN states.",
    "alternative": "Verify the same design postcondition through an allowed real-service path without reducing coverage.",
}
STAGES = {"tests", "build", "build-front"}


def _told_key(word):
    if not isinstance(word, dict):
        return word
    # Keep only the owner's immutable request identity; post-hoc fields like `diagnosis`
    # or `into_turn` must not mutate the RRSI scope mid-cycle and wipe trial history.
    return {k: word[k] for k in ("ts", "text", "defect", "slice", "episode_id", "chapter_id") if k in word}


def scope(o, stage):
    word = next((w for w in reversed(o.get("told") or [])
                 if not w.get("slice") or w["slice"] == o.get("active_slice")), None)
    return digest([o.get("active_slice"), stage, o.get("design_head"), o.get("front_head"),
                   None if stage == "tests" else o.get("tests_head"), o.get("source_exclusions"),
                   (o.get("revision") or {}).get("checkpoint"), _told_key(word)])[:20]


def _failed_hypotheses(findings):
    out = []
    for f in findings or ():
        if not isinstance(f, dict) or f.get("severity") not in ("P0", "P1"):
            continue
        loc = str(f.get("location") or "")
        path = loc.split(":", 1)[0].strip()
        area = " ".join(str(f.get("area") or "").split())
        why = " ".join(str(f.get("reason") or "").split())[:140]
        if path or area or why:
            out.append({k: v for k, v in (("file", path), ("area", area), ("why", why)) if v})
        if len(out) >= 4:
            break
    return out


def _failure_memory(history, best):
    start = 0
    if best is not None:
        for i, item in enumerate(history):
            if item is best:
                start = i + 1
                break
    tail = [r for r in history[start:] if r.get("verdict") == "rejected"]
    file_counts = {}
    pruned = []
    seen = set()
    for r in reversed(tail):
        hyps = r.get("failed_hypotheses") or []
        files_in_trial = set()
        for h in hyps:
            if f := h.get("file"):
                files_in_trial.add(f)
            sig = (h.get("file", ""), h.get("area", ""), h.get("why", "")[:60])
            if len(pruned) < 4 and sig not in seen and any(sig):
                seen.add(sig)
                pruned.append({
                    "head": str(r.get("head") or "")[:10],
                    **({"summary": r["summary"]} if r.get("summary") else {}),
                    **h,
                })
        for f in files_in_trial:
            file_counts[f] = file_counts.get(f, 0) + 1
    hotspots = {f: n for f, n in file_counts.items() if n >= 2}
    return hotspots, list(reversed(pruned)), len(tail)


def junit_result(cases, suite):
    """Compare the same cases with the same skips. Keep no report contents or parameter values."""
    if not cases:
        return {}
    rows = sorted((tuple(row[:3]), row[3]) for row in cases)
    skipped = sum(outcome == "skipped" for _, outcome in rows)
    return {"suite": suite, "count": len(rows), "skipped": skipped,
            "cohort": digest([suite, [(key, outcome == "skipped") for key, outcome in rows]])[:20],
            "red": [i for i, (_, outcome) in enumerate(rows) if outcome in ("failure", "error")]}


def _improved(history):
    if len(history) < 2:
        return False
    prev, curr = history[-2], history[-1]
    before, after = prev.get("checks") or {}, curr.get("checks") or {}
    if (bool(after) and before.get("cohort") == after["cohort"] and bool(after["red"])
            and set(after["red"]) < set(before["red"])):
        return True
    ev_prev, ev_curr = prev.get("evaluation") or {}, curr.get("evaluation") or {}
    if ev_prev.get("evidence") == "measure" and ev_curr.get("evidence") == "measure":
        prev_failed, curr_failed = set(ev_prev.get("failed") or ()), set(ev_curr.get("failed") or ())
        prev_scope = prev_failed | set(ev_prev.get("verified") or ())
        curr_scope = curr_failed | set(ev_curr.get("verified") or ())
        return bool(curr_scope) and prev_scope == curr_scope and bool(curr_failed) and curr_failed < prev_failed
    return False


def _criteria(o, stage, history):
    # Tests and metric names come from the server, never from a proposed achievement score.
    failed = (o.get("review_prep") or {}).get("failed") or (o.get("last_gate_failure") or {}).get("failed_tests") or []
    if stage == "tests" and (repair := o.get("fake_fix")):
        failed = [anchor for item in repair.get("items", []) for anchor in item.get("breaks", [])] or failed
    if o.get("fix") == "review" and o.get("reviews"):
        from . import oneshot_review
        findings = oneshot_review.blocking(o["reviews"][-1], o)
        failed = [anchor for f in findings for anchor in f.get("breaks", [])] or failed
    for record in reversed(o.get("measures") or []):
        if record.get("manual") or record.get("status") in ("stale", "input"):
            continue
        if record.get("status") == "failed" and record.get("head") == o.get("built_head"):
            failed = [*failed, *(m["id"] for m in record.get("metrics") or [] if m.get("ok") is False)]
        break
    row = oneshot_slice.current({"oneshot": o}) or o
    if not failed and stage == "build" and not history:
        pin = next((i for i in reversed((o.get("rrsi") or {}).get("history") or [])
                    if i["stage"] == "tests" and i["head"] == o.get("tests_head")), {})
        failed = (pin.get("evaluation") or {}).get("failed") or []
    if not failed and history and history[-1]["verdict"] == "rejected":
        failed = history[-1]["evaluation"].get("failed") or []
    if failed:
        tests = [t for t in (o.get("design") or {}).get("tests", []) if t.get("id") and t.get("test_name")]
        return list(dict.fromkeys(next((t["id"] for t in tests if t["test_name"] in name), name)
                                  for name in failed if isinstance(name, str)))
    if stage == "tests":
        return []
    return list(dict.fromkeys([*(row.get("modules") or []), *(row.get("requirements") or [])]))


def plan(o, stage, base, cap):
    """Adapt the existing RRSI edit schedule to the stage's remaining attempts."""
    if stage not in STAGES:
        return {}
    key = scope(o, stage)
    state = o.get("rrsi") or {}
    history = [r for r in state.get("history", []) if r["scope"] == key and r.get("evaluation")]
    if stage == "tests" and (repair := o.get("fake_fix")):
        # Pinned tests for a different build are not challengers to this targeted rewrite.
        history = [r for r in history if r.get("reviewed") == repair["head"]]
    # A pass before a later measurement/review refusal is a milestone, not a product win.
    n = len(history)
    cfg = {"rounds": max(1, n, cap - 1), "edits_min": 1, "edits_max": cap, "components": list(METHODS),
           "stall_window": 1, "prune_window": min(cap, 2), "delta": 0}
    directions = Experiment.directives(
        {"history": history, "contract": cfg, "trajectory": [0, *(r["evaluation"]["level"] for r in history)]},
        n)
    # Select from actual past outcomes. Equivalent evidence is ordered by known cost, never
    # by novelty, number of edits, number of tests or a model's self-reported confidence.
    choices = list(METHODS)
    recent = [r["method"] for r in history[-(len(choices) - 1):] if r["verdict"] != "accepted"]
    untried = [m for m in choices if m in directions["untried"]]
    improving = _improved(history)
    stalled = not improving and (directions["stalled"] or bool(history and history[-1]["verdict"] == "rejected"))
    if stalled:
        choices = untried or [m for m in choices if m not in recent]
    previous = [r for r in history if r["verdict"] == "accepted"]
    # An easier or different suite cannot displace a comparable result on cost.
    best = None
    for item in previous:
        if (not best or item["evaluation"]["level"] > best["evaluation"]["level"] or
                item.get("checks") == best.get("checks") and _rank(item) < _rank(best)):
            best = item
    method = best["method"] if best and best["method"] in choices else choices[0]
    if improving:
        method = history[-1]["method"]
    targets = _criteria(o, stage, history)
    budget = directions["edit_budget"]
    if stalled and len(targets) > budget and not (o.get("review_prep") or o.get("last_gate_failure") or o.get("fix")):
        tried = {t for r in history for t in r["targets"]}
        targets.sort(key=lambda t: t in tried)
    hotspots, pruned_hypotheses, post_best_rejects = _failure_memory(history, best)
    return {"scope": key, "stage": stage, "round": n + 1, "base": base, "budget": budget, "method": method,
            **({"reviewed": o["fake_fix"]["head"]} if stage == "tests" and o.get("fake_fix") else {}),
            "targets": targets[:budget], "explore": stalled, "incumbent": best["head"] if best else "",
            "prune": sorted(item["component"] for item in directions["prune"]),
            **({"hotspots": hotspots} if hotspots else {}),
            **({"pruned_hypotheses": pruned_hypotheses} if pruned_hypotheses else {}),
            **({"incumbent_stalled": True} if best and post_best_rejects >= 2 else {})}


def _rank(item):
    # Only compare cost after evidence. Unknown token counts must not be imputed as zero.
    return (-item["evaluation"]["level"], item["tokens"] is None or bool(item.get("partial")),
            item["tokens"] if item["tokens"] is not None else float("inf"), item["seconds"])


def context(o, decision):
    if not decision:
        return ""
    prev = [r for r in (o.get("rrsi") or {}).get("history", []) if r["scope"] == decision["scope"]
            and r.get("reviewed") == decision.get("reviewed")]
    if prev and prev[-1]["verdict"] == "blocked":
        return ("\nThe last check did not evaluate a product change. Resolve only the reported blocker. "
                "Preserve the current candidate. For report or server errors, do not edit unrelated code, "
                "repeat completed work, or search for new designs. Submit the corrected report.\n\n")
    recent = []
    for r in prev[-4:]:
        checks = r.get("checks")
        failures = f"{len(checks['red'])}/{checks['count']} failed" if checks else ""
        failed_ids = ((r.get("evaluation") or {}).get("failed") or [])[:5]
        failed_note = f"failed={failed_ids}" if failed_ids else ""
        summary_note = f"({r['summary']})" if r.get("summary") else ""
        cost = r["tokens"] if r["tokens"] is not None else "?"
        parts = [r["method"], r["head"][:10], r["verdict"], summary_note, failed_note or r.get("issue", ""),
                 str(r["targets"])[:120], failures, f"{r['seconds']}s", f"{cost} tokens"]
        recent.append(" ".join(p for p in parts if p))
    guide = TEST_METHODS[decision["method"]] if decision["stage"] == "tests" else METHODS[decision["method"]]
    integrity = ("Never weaken contract assertions, delete existing checks, or accept UNKNOWN/error fallbacks "
                 "on happy paths to make a test pass. ") if decision["stage"] == "tests" else ""
    arbiter_notes = []
    for r in (o.get("rulings") or {}).values():
        if r.get("by") != "arbiter":
            continue
        alts = r.get("alternatives") or []
        checks = r.get("verification") or []
        ar = int(r.get("arbiter_round") or 0)
        if checks:
            arbiter_notes.append(f"Arbiter verification for `{r.get('area')}`: " + "; ".join(checks[:3]) + ".")
        if (decision["explore"] or ar >= 2) and alts:
            arbiter_notes.append(f"Arbiter alternative hypotheses for `{r.get('area')}`: " + " | ".join(alts[:2]) + ".")
        if ar >= 2:
            arbiter_notes.append(
                f"Re-arbitration round {ar} for `{r.get('area')}`: prune previously failed patch patterns and switch cleanly to the structural rule."
            )
    memory_notes = []
    if pruned_hyps := decision.get("pruned_hypotheses"):
        items = []
        for h in pruned_hyps[:4]:
            head_tag = f"{h['head']} ({h['summary']})" if h.get("summary") else h.get("head", "")
            where = " ".join(p for p in (h.get("file", ""), f"[{h['area']}]" if h.get("area") else "") if p)
            why = h.get("why", "")
            items.append(" ".join(p for p in (head_tag, "->", where + (":" if where and why else ""), why) if p))
        memory_notes.append(
            "Failed approaches already rejected (prune these patch patterns; do not repeat them): "
            + " | ".join(items)[:640] + "."
        )
    if hotspots := decision.get("hotspots"):
        top = ", ".join(f"`{f}` ({n}x)" for f, n in sorted(hotspots.items(), key=lambda kv: (-kv[1], kv[0]))[:3])
        memory_notes.append(
            f"Hotspot stall shift: {top} failed repeatedly under incremental patching without advancing verification level. "
            "Stop adding special-case guards/regexes to the same function; trace the upstream producer/contract or replace the mechanism cleanly."
        )
    if decision.get("incumbent_stalled") and decision.get("incumbent"):
        memory_notes.append(
            f"Verified incumbent `{decision['incumbent'][:12]}` already passed earlier checks; compare cleanly against it "
            "and discard speculative edits from rejected intermediate commits that caused regressions."
        )
    return ("\nOneShot experiment. " + guide + " " + integrity
            + f"Priorities {decision['targets']}. At most {decision['budget']} independent changes in this "
              "candidate. This is a limit, never a request to invent new work. If the candidate already "
              "satisfies the requirements, submit it now. Do not refactor unrelated code. Group dependent "
              "files together. All assigned requirements and checks still apply. "
            + (f"Compare to verified {decision['incumbent']}. " if decision["incumbent"] else "")
            + ("Test a different cause. Do not repeat failed experiments. " if decision["explore"] else "")
            + (f"Test removal of superseded work from {decision['prune']}. " if decision["prune"] else "")
            + (" ".join(memory_notes) + " " if memory_notes else "")
            + (" ".join(arbiter_notes) + " " if arbiter_notes else "")
            + "Use focused reads of relevant symbols and short test diagnostics. Reuse known evidence "
              "for unchanged files. Read required documents fully, paging large ones. Search externally "
              "only for missing evidence. Never repeat verified calls or unconditionally rerun the full gate."
            + (" Recent trials: " + " | ".join(recent) if recent else "") + "\n\n")


def complete(o, run, done, seconds):
    state = o.get("rrsi") or {}
    if verified := getattr(run, "verify_head", ""):
        # A quick review and the later server gate belong to one experiment. The gate has no model cost.
        pending = (state.get("history") or [{}])[-1]
        if not (pending.get("verdict") == "pending" and pending.get("head") == verified
                and pending.get("scope") == scope(o, "build")):
            return {}
        accepted = bool(getattr(run, "passed", False) and o.get("built_head") == verified and not o.get("review_head"))
        trial = {**pending, "checks": getattr(run, "checks", {}), "seconds": round(pending["seconds"] + seconds, 1),
                 "verdict": "interrupted" if run.halt.is_set() else "accepted" if accepted else "rejected",
                 "evaluation": {"level": int(accepted), "evidence": "gate"}, "gain": int(accepted)}
        return {"rrsi": {**state, "history": [*state["history"][:-1], trial], "selected": ""}}
    decision = (o.get("inflight") or {}).get("experiment")
    if not decision:
        return {}
    reports = [done.get("meta") or {}, *(m for _, _, m in run.author_calls)]
    costs = [usage(report.get("tokens")) or {} for report in reports]
    totals = [c["input"] + c["output"] for c in costs if c.get("input", -1) >= 0 and c.get("output", -1) >= 0]
    tokens = sum(totals) if len(totals) == len(costs) and all(totals) else None
    stage = decision["stage"]
    accepted = bool(getattr(run, "passed", False)) and not o.get("review_head")
    why = getattr(run, "stop_detail", "") or ""
    head = (o.get("tests_head") if stage == "tests" else o.get("built_head")) if accepted else getattr(run, "trial_head", "")
    accepted = bool(accepted and head and decision["scope"] == scope(o, stage))
    provisional = not accepted and not why and not o.get("stopped") and bool(o.get("review_head"))
    result = "accepted" if accepted else "rejected" if why else "pending" if provisional else "blocked"
    if run.halt.is_set():
        result = "interrupted"
    elif why and (getattr(run, "protocol_only", False) or (
            stage == "build" and head == decision["base"] and not getattr(run, "checks", None)
            and not o.get("last_gate_failure"))):
        result = "blocked"
    decided = result in ("accepted", "rejected")
    level = int(result == "accepted")
    previous = next((r for r in reversed(state.get("history", []))
                     if r["scope"] == decision["scope"] and r.get("evaluation")), None)
    if not head:
        head = (o.get("review_head") if provisional else "") or getattr(run, "trial_head", "")
    if stage == "build" or stage == "tests" and accepted:
        state = {**state, "selected": ""}
    summary = " ".join(str(getattr(run, "trial_summary", "") or "").split())[:100]
    failed_eval = getattr(run, "failed_cases", None) or (
        [] if accepted else (o.get("review_prep") or {}).get("failed") or
        (o.get("last_gate_failure") or {}).get("failed_tests") or [])
    gate_hyps = ([{"area": stage, "why": ("Failed checks: " + ", ".join(str(x) for x in failed_eval[:4]))[:140]}]
                 if result == "rejected" and failed_eval else [])
    item = {**decision, "head": head or "", "ts": time.time(), "verdict": result,
            **({"summary": summary} if summary else {}),
            **({"failed_hypotheses": gate_hyps} if gate_hyps else {}),
            "tokens": tokens, "seconds": round(seconds, 1), "edits": [{"component": decision["method"]}],
            "checks": getattr(run, "checks", {}), "partial": any(r.get("tokens_partial") for r in reports),
            "issue": digest(oneshot_gate_failure.escalation_key(str(why)))[:12] if why else "",
            "evaluation": {"level": level, "evidence": stage, "failed": failed_eval} if decided else None,
            "gain": level - (previous["evaluation"]["level"] if previous else 0)}
    return {"rrsi": {**state, "history": [*state.get("history", []), item]}}

def update(spec, fields):
    """Enrich the same candidate with downstream evidence, inside the existing atomic save."""
    o = spec["oneshot"]
    state = o.get("rrsi") or {}
    key = scope(o, "build")
    history = list(state.get("history", []))
    head = o.get("built_head")
    if not history:
        return {}
    if quick := o.get("review_head"):
        trial = history[-1]
        review = (fields.get("reviews") or [{}])[-1]
        if (review.get("head") == quick == trial["head"] and review.get("verdict") == "refuse"
                and trial["verdict"] == "pending" and (trial["scope"] == key or trial.get("stage") == "build")):
            findings = review.get("findings") or []
            failed = list(dict.fromkeys(
                anchor for f in findings if f.get("severity") in ("P0", "P1")
                for anchor in (f.get("breaks") or []) if isinstance(anchor, str)
            ))
            hyps = _failed_hypotheses(findings)
            issue = digest([(f.get("severity"), f.get("location")) for f in findings])[:12] if findings else ""
            history[-1] = {**trial, "scope": key, "verdict": "rejected", "issue": issue,
                           **({"failed_hypotheses": hyps} if hyps else {}),
                           "evaluation": {"level": 0, "evidence": "review", "failed": failed}}
            return {"rrsi": {**state, "history": history, "selected": ""}}
        return {}
    if not head:
        return {}
    index = next((i for i in reversed(range(len(history))) if history[i]["scope"] == key
                  and history[i]["head"] == head and history[i].get("evaluation")), None)
    if index is None:
        return {}
    item = dict(history[index])
    result = dict(item["evaluation"])
    if measures := fields.get("measures"):
        m = measures[-1]
        if (m.get("manual") or m.get("head") != head or m.get("status") not in ("passed", "failed", "owner")
                or m.get("tests_head") and m["tests_head"] != o.get("tests_head")):
            return {}
        # Saving a comment error after review is not a new measurement.
        prior = (o.get("measures") or [{}])[-1]
        if result.get("level") == 3 and all(prior.get(k) == m.get(k) for k in (
                "n", "ts", "head", "status", "metrics", "owner", "tests_head")):
            return {}
        metrics = [r for r in m.get("metrics", []) if r.get("id")]
        result.update(evidence="measure", failed=[r["id"] for r in metrics if r.get("ok") is False],
                      verified=[r["id"] for r in metrics if r.get("ok") is True])
        declined = (m.get("owner") or {}).get("approve") is False
        if m["status"] == "failed" or result["failed"] or declined:
            item["issue"] = digest([m.get("episode"), result["failed"], declined])[:12]
            item["verdict"], result["level"] = "rejected", 1
            if result["failed"]:
                item["failed_hypotheses"] = [{"area": "measure", "why": ("Failed metrics: " + ", ".join(result["failed"][:4]))[:140]}]
        elif m["status"] == "passed" or (m.get("owner") or {}).get("approve") is True:
            item["verdict"], result["level"] = "accepted", 2
        else:
            item["verdict"] = "pending"
        state = {**state, "selected": ""}
    elif reviews := fields.get("reviews"):
        review = reviews[-1]
        if review.get("head") != head:
            return {}
        result["evidence"] = "review"
        if review.get("verdict") == "approve":
            from . import oneshot_merge, oneshot_measurement_evidence as evidence
            row = oneshot_slice.current(spec)
            measured = evidence.measured(o, head)
            if row:
                why = oneshot_merge.gated(row, head, {"verifying": oneshot_slice.verifying(spec),
                                                       "measured": bool(measured)})
            else:
                why = not measured
            if why or result.get("failed") or item["verdict"] != "accepted":
                return {}
            item["verdict"], result["level"] = "accepted", 3
            state = {**state, "selected": head}
        else:
            findings = review.get("findings") or []
            result["failed"] = list(dict.fromkeys(
                anchor for f in findings if f.get("severity") in ("P0", "P1")
                for anchor in (f.get("breaks") or []) if isinstance(anchor, str)
            ))
            if hyps := _failed_hypotheses(findings):
                item["failed_hypotheses"] = hyps
            item["issue"] = digest([(f.get("severity"), f.get("location")) for f in findings])[:12]
            item["verdict"] = "rejected"
            state = {**state, "selected": ""}
    else:
        return {}
    item["evaluation"] = result
    item["gain"] = result["level"] - next((r["evaluation"]["level"] for r in reversed(history[:index])
                                            if r["scope"] == key and r.get("evaluation")), 0)
    history[index] = item
    return {"rrsi": {**state, "history": history}}


def release_problem(spec, row):
    """Never let an unselected or superseded candidate use the winner's authority."""
    history = (row.get("rrsi") or {}).get("history") or []
    trials = [item for item in history if item["stage"] == "build"]
    if not trials:
        return ""   # A run started before the controller, or an unchanged inherited build.
    head = row.get("head") or ""
    key = scope(oneshot_slice.view(spec, row["id"]), "build")
    if (not head or row["rrsi"].get("selected") != head or not any(
            trial["scope"] == key and trial["head"] == head and trial["verdict"] == "accepted"
            and (trial.get("evaluation") or {}).get("level") == 3 for trial in trials)):
        return "현재 설계와 커밋을 함께 검증한 RRSI 채택 기록이 필요합니다."
    return ""


def evaluation_prompt(requirements):
    """Give the independent reviewer the current task's criteria without revealing a preferred winner."""
    ids = [r["id"] for r in requirements if r.get("id")]
    return ("\nGround the review in the owner's outcomes " + ", ".join(ids or []) +
            ". Derive observable success and failure cases from each relevant postcondition. Use the diff and "
            "current runtime evidence independently of the worker's claims. Distinguish simulated tests from "
            "real use, and unmeasured outcomes from observed failures. Look for a counterexample outside "
            "the examples shown, including changed inputs, repeated use and adverse conditions where relevant. "
            "Prioritize new or relaxed checks. Trace an ordinary input through the changed decision to the "
            "user-visible result. Where multiple claims are shown, keep one well supported while changing "
            "another to be plausible but false or unsupported. Reverse the roles. Trace missing, contradictory "
            "and partially correct inputs separately. Check if a true premise, matching term, prior result, "
            "or nonempty field lets an unrelated claim through. Compare each claim to its own evidence. "
            "Do not demand verbatim wording when a paraphrase is supported. Distinguish model suggestions "
            "from facts the program must verify. Follow shortcuts through callers and fallback paths. "
            "For each real violation give a reproducible input, expected and actual result and source lines "
            "in the blocking finding. Never say you executed a static trace. "
            "Inspect for leakage, canned answers, narrowed coverage or proxies hiding a regression. Do not "
            "average a hard failure away. For subjective qualities cite concrete user-visible evidence, "
            "uncertainty and tradeoffs. Keep the existing review format.\n")
