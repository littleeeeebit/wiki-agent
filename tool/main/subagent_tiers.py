"""Code owns T0 checks. A T2 coordinator can send one bounded turn to a T1 worker or T2 advisor."""

from contextlib import closing, contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass
import threading

from common.budget import Budget

from . import gate_tail

T0 = "T0"
T1 = "T1"
T2 = "T2"


@dataclass(frozen=True)
class Leaf:
    tier: str
    task: str


CATALOG = {
    "spec": {
        "scout": Leaf(T1, "Locate relevant repository files and existing conventions."),
        "intake_extract": Leaf(T1, "Extract stated requirements and missing inputs from the request."),
        "deep_researcher": Leaf(T2, "Investigate a design question across sources and reconcile conflicting evidence."),
    },
    "build": {
        "mechanical_finisher": Leaf(T1, "Audit tests for cleanup or write the pull request summary from the diff."),
        "fresh_debugger": Leaf(T2, "Diagnose and fix a recurring check failure from its evidence in a fresh context."),
    },
    "review": {
        "facet_screener": Leaf(T1, "Screen the diff for relevant review criteria."),
        "domain_auditor": Leaf(T2, "Trace a domain invariant through callers and check the evidence."),
    },
    "ui": {
        "fast": Leaf(T1, "Apply a settled design, repair its format or make a local visual edit."),
        "main": Leaf(T2, "Diagnose screens, design the visual system or coordinate changes across screens."),
    },
    "refactor": {
        "local": Leaf(T1, "Make mechanical or file-local changes within existing contracts."),
        "structural": Leaf(T2, "Restructure modules or implement a specified contract migration."),
    },
}
REFACTOR = {"L0": "local", "L1": "local", "L2": "structural", "L3": "structural"}


def effort(leaf: Leaf, role: dict, efforts_of) -> str:
    """Keep the pin if the provider has no lower effort or its catalog is offline."""
    base = role.get("effort") or ""
    model = role.get("model")
    if leaf.tier != T1 or base in ("low", "minimal") or not model or model.startswith("agy:"):
        return base
    try:
        supported = efforts_of(model)
    except (RuntimeError, OSError, ValueError):
        return base
    return next((e for e in ("low", "minimal", "medium") if e in supported), base)


_active = ContextVar("active_leaf", default=False)
TURN_SECONDS = 600  # Same ceiling as a native host turn, shared across any provider retries.


@contextmanager
def turn(role, name, create, text, halt, *, parent=None, seconds=None):
    """Own exactly one new conversation through stream consumption and cancellation."""
    if _active.get() or getattr(parent, "leaf_depth", 0):
        raise ValueError("A leaf cannot spawn another agent (maximum depth 1)")
    leaf = CATALOG[role][name]
    limit = TURN_SECONDS if seconds is None else min(seconds, TURN_SECONDS)
    budget = Budget(seconds=limit, calls=1, candidates=0, cancel=halt, call_seconds=limit)
    budget.check()
    token = _active.set(True)
    try:
        chat = create(leaf)
        try:
            chat.leaf_depth = 1
            chat.reasoning_tier, chat.subagent_leaf = leaf.tier, name
            with _deadline(chat, budget):
                events = chat.say(text, halt)
                with closing(events) if hasattr(events, "close") else nullcontext():
                    yield chat, events
            budget.check()
        finally:
            chat.close()
    finally:
        _active.reset(token)


@contextmanager
def _deadline(chat, budget):
    def expire():
        budget.cancel.set()
        chat.stop(budget.cancel)

    timer = threading.Timer(budget.call(), expire)
    timer.start()
    try:
        yield
    finally:
        timer.cancel()
        timer.join()


def attempts(previous: dict | None, current: dict) -> int:
    """Only consecutive failures of the same executed command and named tests count."""
    if current["ok"] or not current.get("code"):
        return 0
    if not previous or previous.get("ok") or not previous.get("code"):
        return 1

    def invariant(row):
        return (row.get("name"), row.get("failed_command") or row["cmd"], gate_tail.failures(row))

    return previous.get("attempts", 1) + 1 if invariant(previous) == invariant(current) else 1
