"""Model-tier adaptive dynamic harness for OneShot.

Prevents one-size-fits-all scaffolding from either overwhelming lightweight models or handcuffing
frontier reasoning models into narrow one-by-one incremental micro-patches, while keeping quality
gates, contract pins, and anti-reward-hacking invariants equally strict across every tier.
"""

from __future__ import annotations

import re

from . import oneshot_slice


def measure_first_enabled(spec: dict, plan: dict) -> bool:
    """A real episode takes precedence over a preliminary static review at every model tier."""
    return oneshot_slice.verifying(spec) and bool(plan.get("episodes"))


_COMPACT_RE = re.compile(r"(?:^|[^a-z0-9])(flash|lite|mini|haiku|nano|small|8b|7b)(?:$|[^a-z0-9])")
_FRONTIER_FAMILIES = ("astra", "opus", "o3", "o4", "neon", "helium", "gpt-6", "gpt-5", "pro")
_HIGH_EFFORTS = {"high", "xhigh", "max"}
_LOW_EFFORTS = {"low", "minimal"}


def classify(model: str, effort: str = "") -> str:
    """Classify a `(model, effort)` pair into `frontier`, `standard`, or `compact`."""
    m = str(model or "").strip().lower()
    e = str(effort or "").strip().lower()
    if not m:
        return "default"
    if _COMPACT_RE.search(m):
        return "compact"
    if e in _LOW_EFFORTS:
        return "compact"
    if m.endswith(("-xhigh", "-max")) or ":xhigh" in m or ":max" in m:
        return "frontier"
    if any(fam in m for fam in _FRONTIER_FAMILIES):
        if e in _HIGH_EFFORTS:
            return "frontier"
        if ("astra" in m or "opus" in m) and e not in ("medium", "low", "minimal"):
            return "frontier"
        return "standard"
    if e in ("xhigh", "max"):
        return "frontier"
    return "standard"


def provider_of(model: str) -> str:
    return model.partition(":")[0] if model.startswith(("codex:", "agy:", "gemini:")) else "claude"


def role_model(o: dict, role: str = "build") -> tuple[str, str]:
    """Read `(model, effort)` configured for `role` (`build`, `review`, `spec`, etc.)."""
    models = (o.get("models") or {}) if isinstance(o, dict) else {}
    group = "build" if role in ("tests", "build", "build-front") else role
    cfg = models.get(group) or {}
    if not isinstance(cfg, dict):
        return "", ""
    return str(cfg.get("model") or "").strip(), str(cfg.get("effort") or "").strip()


def profile(o: dict, role: str = "build") -> dict:
    """Return the dynamic harness policy for the model configured on `role`."""
    model, effort = role_model(o, role)
    tier = classify(model, effort)
    if tier == "frontier":
        return {
            "tier": "frontier",
            "model": model,
            "effort": effort,
            "holistic_targets": True,
            "min_budget": 4,
            "unify_review_prep": True,
            "prefer_structural_fix": True,
            "prose_scaffolding": "minimal",
            "review_batch_strict": True,
            "probe_read_budget": 10,
        }
    if tier == "standard":
        return {
            "tier": "standard",
            "model": model,
            "effort": effort,
            "holistic_targets": False,
            "min_budget": 2,
            "unify_review_prep": False,
            "prefer_structural_fix": True,
            "prose_scaffolding": "balanced",
            "review_batch_strict": True,
            "probe_read_budget": 12,
        }
    if tier == "compact":
        return {
            "tier": "compact",
            "model": model,
            "effort": effort,
            "holistic_targets": False,
            "min_budget": 1,
            "unify_review_prep": False,
            "prefer_structural_fix": False,
            "prose_scaffolding": "guided",
            "review_batch_strict": True,
            "probe_read_budget": 12,
        }
    # Legacy/unconfigured runs preserve exact historic progressive narrowing (`3 -> 2 -> 1`).
    return {
        "tier": "default",
        "model": model,
        "effort": effort,
        "holistic_targets": False,
        "min_budget": 1,
        "unify_review_prep": False,
        "prefer_structural_fix": False,
        "prose_scaffolding": "balanced",
        "review_batch_strict": True,
        "probe_read_budget": 12,
    }
