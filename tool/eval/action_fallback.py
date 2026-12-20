"""Replay recorded loop.fix decisions with Gemini Decision 2 as the second opinion.

python tool/eval/action_fallback.py [--live] RAW/actions/REPO/TASK.jsonl ...
Only --live sends the verified review headings to the decision APIs. No host runs.
Host agreement is a comparison with the old route, not a correctness label.
"""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import decision  # noqa: E402
from common.budget import ACTION, Budget  # noqa: E402
from main import decisions, loop, tracing  # noqa: E402


def input_digest(state, options):
    question = decision.choice(decisions.PROMPTS["loop.fix"], {**options, decision.DEFER: decisions.DEFERRED})
    questions = {"action": {"decision": "action", "candidate": None, "question": question}}
    return tracing.digest({"state": state, "questions": questions})


def cases(log):
    spec = log.parents[2] / "specs" / log.parent.name / log.with_suffix(".json").name
    task = json.loads(spec.read_text(encoding="utf-8"))
    rounds = loop.counted(task)
    for line in log.read_text(encoding="utf-8").splitlines():
        record = json.loads(line)
        old = record.get("jev") or {}
        if (record.get("point") != "loop.fix" or old.get("model") != "jev-1.14.0"
                or not old.get("answer") or record["mode"] != "active"):
            continue
        for i, review in enumerate(rounds):
            n = review["n"]
            if record["occasion"] == f"fix:{n}:{review['head']}":
                break
        else:
            raise ValueError(f"{log.stem}: recorded round missing")
        previous = rounds[i - 1].get("disposition") if i else []
        against = [d["finding"] for d in previous or [] if d["action"] == "disagree"]
        findings = [f["head"] for f in loop._serious_items(review)]
        state = {"task": "A review refused the merge; the server is about to send its findings to the "
                         "agent that fixes them.", "round": n, "rounds_left": max(0, loop.cap(task) - n),
                 "findings": findings, "disputed_before": [f for f in findings if any(loop.same(f, a) for a in against)]}
        options = {c["id"]: c["about"] for c in record["offered"]}
        if input_digest(state, options) != old["call"]["input_digest"]:
            raise ValueError(f"{log.stem} R{n}: original English input could not be verified")
        yield state, options, old


def replay(state, options, old, cfg):
    budget = Budget(**ACTION)
    if cfg.mode != "shadow" or not decision.second_opinion(cfg):
        raise ValueError("Replay needs Jev in shadow mode with both API keys")
    pol = decisions.policy(cfg)
    result = decisions.ask("loop.fix", options, state, cfg, budget, pol)
    if (result["status"] not in ("decided", "uncertain") or result["model"] != cfg.model
            or result["call"]["input_digest"] != old["call"]["input_digest"]):
        raise ValueError(f"{cfg.model}: {result['status']} {result['reason']} or replay mismatch")
    review = result["second"]
    answer = review["original"]["action"] if review else result["answer"]
    unsure = decision.verdict(pol, "action", answer) == "uncertain"
    if budget.used["calls"] != 1 + unsure or bool(result["second_call"]) != unsure:
        raise ValueError("Unexpected number of provider calls")
    if review and (review["model"] != decision.GEMINI or not review["answers"]):
        raise ValueError(f"Gemini failed: {review['reason_code']}")
    first = {**answer, "accepted": None if unsure else result["choice"], "ms": result["call"]["duration_ms"]}
    second = {**review["answers"]["action"], "accepted": result["choice"], "ms": review["elapsed_ms"]} if review else None
    host = old.get("fallback") or {}
    return {"digest": old["call"]["input_digest"], "original": old["answer"], "jev": first, "gemini": second,
            "route": result["choice"] or "host", "calls": budget.used["calls"], "ms": result["elapsed_ms"],
            "host": host.get("said", {}).get("action"),
            "host_ms": host.get("elapsed_ms")}


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("logs", type=Path, nargs="+")
    parser.add_argument("--live", action="store_true")
    args = parser.parse_args()
    inputs = [case for log in args.logs for case in cases(log)]
    if not inputs:
        parser.error("No active Jev 1.14 loop.fix records")
    if args.live:
        from dataclasses import replace
        cfg = replace(decision.config(), mode="shadow")
        for case in inputs:
            print(json.dumps(replay(*case, cfg)), flush=True)
    else:
        print(f"Verified {len(inputs)} inputs. No requests sent.")
