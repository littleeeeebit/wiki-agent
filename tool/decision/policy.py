"""What code does with a Jev answer: a policy per decision, never one threshold for all.

A Noul's probability is not a Choice's confidence, and a route is not a
grade, so each decision kind has its own thresholds. `verdict` turns an
answer into `yes`, `no` or `uncertain`; what each means is the caller's
(`main.knowledge`), and uncertain is never read as no.

The thresholds start as the prototype's 0.2/0.8, labelled provisional: they
were never fitted on this wiki. `tool/eval/policy.py` fits them on a labelled
calibration split and writes `eval/jev/<model>/policy.json`; a kind that file holds
for the model in use replaces the provisional one, and says it was fitted.
Fitted is a measured error rate on that split, not a claim that the model is
calibrated here — stage 10 holds the held-out evaluation.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path

from common.paths import RESOURCES

MODEL = "jev-1.14.0"
GEMINI = "gemini-decision-2"
MODELS = (MODEL, GEMINI)
PROVISIONAL_VERSION = "provisional-1"
ARTIFACT = Path("eval") / "jev" / "policy.json"

# `ask`: is a part of the query asked of the assistant, or material pasted with it (`main.knowledge.ASK`).
# `progress`: does the query ask about the repository's own progress (`main.knowledge.PROGRESS`).
# `relevance`: does a work start need a candidate file loaded (`main.file_filter`).
NOUL = ("route", "source", "useful", "conflict", "redirect", "coverage", "ask", "analysis", "progress", "relevance")
# `action` is stage 8's: which code-owned operation an owner function runs next (`main.decisions`).
CHOICE = ("repair", "relation", "answers", "faithful", "action")
KINDS = NOUL + CHOICE
# Kinds whose uncertain verdict code already takes a safe way, so the host fallback never hears them
# (`decision.contract.decide`; reliability PR 5, v3): an uncertain source is searched, an uncertain useful or
# conflict passage stays evidence (a conflict to weigh), an uncertain redirect is flagged untrusted, and an
# uncertain repair takes code's order. The host could only narrow or reorder these, never unblock an answer,
# and asking it cost a turn of about five seconds on most runs. `progress` stays the host's to settle: its no
# is what sent ten calibration fact answers to the claim check (answer-path.md, the owner's choice).
CODE_SETTLES = ("source", "useful", "conflict", "redirect", "repair")

# ponytail: the prototype's uncalibrated thresholds; `tool/eval/policy.py` replaces them per kind.
PROVISIONAL: dict[str, dict] = {
    **{kind: {"no": 0.2, "yes": 0.8} for kind in NOUL},
    **{kind: {"confidence": 0.6, "margin": 0.2} for kind in CHOICE},
}


def valid(kind: str, rule: object) -> bool:
    def unit(v):
        return type(v) in (int, float) and 0 <= v <= 1

    if not isinstance(rule, dict):
        return False
    if kind in NOUL:
        return unit(rule.get("no")) and unit(rule.get("yes")) and rule["no"] < rule["yes"]
    return unit(rule.get("confidence")) and unit(rule.get("margin"))


@dataclass(frozen=True)
class Policy:
    version: str
    rules: dict[str, dict]
    fitted: tuple[str, ...] = ()
    source: str = "provisional"
    problem: str = ""
    provenance: dict = field(default_factory=dict)

    def record(self) -> dict:
        """What a dossier and a replay keep: every rule, which were fitted,
        and from what data — the error tables stay in the artifact."""

        dataset = (self.provenance.get("dataset") or {}).get("sha256")
        return {"version": self.version, "rules": self.rules, "fitted": list(self.fitted),
                "source": self.source, "problem": self.problem, "dataset": dataset}


def provisional() -> Policy:
    return Policy(PROVISIONAL_VERSION, {k: dict(v) for k, v in PROVISIONAL.items()})


def model_path(model: str, path: Path) -> Path:
    """Only supported IDs may form paths. Historical scores keep their original location."""
    return path.parent / model / path.name if model in MODELS else path


def policy(model: str, path: Path | None = None, prompt_version: str | None = None,
           kind_versions: dict[str, str] | None = None) -> Policy:
    """The policy for `model` asked with `prompt_version`: fitted kinds from
    the artifact when it was fitted on that model and those prompts,
    provisional for the rest. An artifact that cannot be read, or is for
    another model or other prompts, leaves every kind provisional — and a
    rule that is not well formed leaves its kind provisional — each saying why.

    `kind_versions` binds a kind whose question lies outside `prompt_version`
    to its own prompt digest: its rule counts as fitted only when the
    artifact's `kind_versions` names the same digest (reliability PR 4)."""

    path = path or RESOURCES / model_path(model, ARTIFACT)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return provisional()
    except (OSError, ValueError):
        return Policy(PROVISIONAL_VERSION, provisional().rules, problem="unreadable_artifact")
    if not isinstance(data, dict) or data.get("model") != model:
        return Policy(PROVISIONAL_VERSION, provisional().rules, problem="artifact_for_another_model")
    if prompt_version is not None and data.get("prompt_version") != prompt_version:
        return Policy(PROVISIONAL_VERSION, provisional().rules, problem="artifact_for_other_prompts")
    rules = provisional().rules
    bound = data.get("kind_versions") if isinstance(data.get("kind_versions"), dict) else {}
    fitted = tuple(k for k, rule in (data.get("rules") or {}).items() if k in KINDS and valid(k, rule)
                   and (k not in (kind_versions or {}) or bound.get(k) == kind_versions[k]))
    for kind in fitted:
        rules[kind] = {n: data["rules"][kind][n] for n in PROVISIONAL[kind]}
    if not fitted:
        return Policy(PROVISIONAL_VERSION, rules, problem="no_valid_rule")
    body = json.dumps({"model": model, "rules": rules, "fitted": fitted}, sort_keys=True)
    version = "fitted-" + hashlib.sha256(body.encode()).hexdigest()[:12]
    try:
        where = path.resolve().relative_to(RESOURCES.resolve()).as_posix()
    except ValueError:
        where = path.name   # a record names no folder of this machine
    return Policy(version, rules, fitted, where,
                  provenance={k: data.get(k) for k in ("dataset", "prompt_version", "normalization_version",
                                                       "fitted_at", "costs", "errors")})


def verdict(pol: Policy, kind: str, value: float | dict) -> str:
    """`yes`, `no` or `uncertain` for a validated answer under `pol`.

    A Noul at or under `no` is no, at or over `yes` is yes. A Choice is
    accepted (`yes`) only when it names no deferral, is what its own
    probabilities rank first, its confidence reaches the rule, and it leads
    the runner-up by the margin; otherwise the choice is left to code
    (`uncertain`). A Score is accepted on its confidence.
    """

    rule = pol.rules[kind]
    if kind in NOUL:
        return "no" if value <= rule["no"] else "yes" if value >= rule["yes"] else "uncertain"
    ranked = sorted(value["probabilities"].values(), reverse=True) + [0.0, 0.0]
    if "choice" in value and (value["choice"] == "defer"
                              or value["probabilities"].get(value["choice"], 0.0) < ranked[0]):
        return "uncertain"
    if value["confidence"] < rule["confidence"] or ranked[0] - ranked[1] < rule["margin"]:
        return "uncertain"
    return "yes"
