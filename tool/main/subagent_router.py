"""Observe two closed choices in one Gemini Decisions call. No recommendation leaves the action log."""

from dataclasses import replace
from functools import partial
import threading
import time
import uuid

import decision
import translate
from common import errorlog, masked
from common.budget import Budget, Cancelled, Exhausted, QUESTION
from common.paths import RESOURCES

from . import tracing
from .subagent_tiers import CATALOG, T1, T2

DEPTH = "subagent.depth"
LEAF = "subagent.leaf"
PROMPTS = {
    DEPTH: "What reasoning does the work described in the input require?",
    LEAF: "Which single assignment could usefully be separated from the coordinator's work?",
}
DEPTH_OPTIONS = {T1: "A narrow task with settled requirements and a local, directly checkable result.",
                 T2: "Deep analysis, coordination, uncertain tradeoffs or reasoning across multiple constraints."}
NONE = "Keep the work together when no listed assignment clearly fits."
IDS = ("opt_a", "opt_b", "opt_c", "opt_d")
MAX_CHARS = 4000
ARTIFACT = RESOURCES / "eval/jev/subagent-policy.json"


def options(role):
    return {DEPTH: DEPTH_OPTIONS, LEAF: {**{k: v.task for k, v in CATALOG[role].items()}, "none": NONE}}


def questions(role, occasion):
    """Rotate the rubric bindings across observations. Decode each answer with its own recorded map."""
    questions, bindings = {}, {}
    for point, rubrics in options(role).items():
        ids = list(rubrics)
        offset = int(tracing.digest([occasion, point]), 16) % len(ids)
        bound = dict(zip(IDS[:len(ids)], ids[offset:] + ids[:offset], strict=True))
        bindings[point] = bound
        questions[point] = {"decision": "action", "candidate": None, "question": decision.choice(
            PROMPTS[point], {key: rubrics[value] for key, value in bound.items()})}
    return questions, bindings


VERSION = tracing.digest({role: questions(role, "") for role in CATALOG})


def policy():
    rule = decision.policy(decision.GEMINI, ARTIFACT, prompt_version=VERSION)
    if "action" not in rule.fitted and rule.problem in ("", "no_valid_rule"):
        return replace(rule, problem="subagent_policy_unfitted")
    return rule


def _ask(role, prompt, cfg, occasion, revision, halt):
    pol = policy()
    questions_, bindings = questions(role, occasion)
    offered = [key for mapping in bindings.values() for key in mapping]
    budget = Budget(seconds=min(QUESTION["seconds"], cfg.limits["seconds"]), calls=1,
                    candidates=min(len(offered), cfg.limits["candidates"]), cancel=halt)
    common = {"mode": "shadow", "role": role, "occasion": occasion, "state_revision": revision,
              "prompt_version": VERSION, "policy": pol.record(), "selected": None, "proposal": None,
              "input_digest": tracing.digest(prompt)}
    try:
        budget.check()
        if budget.take(len(offered)) < len(offered):
            raise Exhausted("candidates")
        [outcome] = translate.english([prompt], min(time.monotonic() + 4, budget.deadline), held={}, cancel=halt)
        if outcome.get("request") or outcome.get("cached"):
            call = tracing.call("normalize", "translator", "cache" if outcome.get("cached") else "translator",
                                model=translate.MODEL, sent=[prompt], state_revision=revision, outcome=outcome["status"])
            common["normalization_call"] = call
        budget.check()
        if outcome["status"] not in ("original_english", "translated"):
            raise decision.JevError("normalization_failed")
        common["normalization_version"] = outcome.get("version") or outcome["status"]
        req = decision.request("subagent", {"role": role, "task": outcome["text"][:MAX_CHARS]},
                               questions_, allowed=offered, model=decision.GEMINI, prompt_version=VERSION,
                               normalization_version=common["normalization_version"], policy_version=pol.version,
                               budget=budget, trace_id=occasion)
        res = decision.checked(req, decision.decide(req, partial(decision.evaluate, cfg), budget, [], pol))
        call = tracing.jev_call(req, res, state_revision=revision)
        jev = {"request_id": req["request_id"], "model": res["model"] or cfg.model, "call": call,
               "usage": res["usage"], "elapsed_ms": res["elapsed_ms"], "status": res["status"],
               "reason": res["reason_code"]}
    except (Cancelled, Exhausted, decision.JevError) as exc:
        res = {"answers": {}, "verdicts": {}}
        jev = {"status": "cancelled" if halt.is_set() else "unavailable", "reason": str(exc), "call": None}
    for point, mapping in bindings.items():
        answer, verdict = res["answers"].get(point), res["verdicts"].get(point)
        choice = mapping[answer["choice"]] if verdict == "yes" else None
        yield {**common, "schema_version": "action-record/1", "id": uuid.uuid4().hex, "ts": time.time(),
               "point": point, "bindings": mapping, "predicted": choice, "budget": budget.record(),
               "jev": {**jev, "answer": answer, "verdict": verdict, "choice": choice}}


def observe(run, cfg, role, prompt, revision, keep):
    """The work thread joins this observation after releasing the checkout and dispatching follow-ups."""
    key = cfg.key if cfg.model == decision.GEMINI else cfg.gemini_key
    if cfg.mode == "off" or cfg.problem or not key or run.halt.is_set():
        return

    def record():
        try:
            hide = dict(getattr(run.chat, "hide", None) or {})
            hide.update({s: "[redacted]" for s in (cfg.key, key, *translate.keys(), *tracing.secrets()) if s})
            clean = masked(prompt, hide)
            gemini = decision.Config("shadow", decision.GEMINI, cfg.key_source, key=key, limits=cfg.limits)
            for row in _ask(role, errorlog.redact(clean)[:MAX_CHARS], gemini, run.turn, revision, run.halt):
                keep(row)
        except Exception as exc:  # A shadow failure cannot invalidate the work turn.
            errorlog.record("subagent-shadow", type(exc).__name__, turn=run.turn)

    try:
        worker = threading.Thread(target=record, name="subagent-shadow", daemon=True)
        worker.start()
        run.shadow = worker
    except RuntimeError as exc:
        errorlog.record("subagent-shadow", type(exc).__name__, turn=run.turn)
