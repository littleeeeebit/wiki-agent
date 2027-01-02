"""Server-observed convergence outcomes and the short, turn-local resume context."""

import hashlib
import json
import re
import subprocess
from pathlib import Path

from common import errorlog, masked
from common.process import background_options

from .oneshot_gate_failure import escalation_key

NO_COMMIT_STALL_LIMIT = 3
MAX_STALLED_CYCLES = 5
MAX_NO_PROGRESS_TURNS = 8
FAILURE_WINDOW = 16
MAX_CONVERGENCE_RESEARCH = 2

_TEMP = re.compile(r"(?i)(?:[a-z]:)?/(?:[^\s:/]+/)*(?:tmp|temp)/[^\s:]+")
_HASH = re.compile(r"(?i)\b(?:0x[0-9a-f]+|[0-9a-f]{7,64})\b")
_DURATION = re.compile(r"(?i)\b\d+(?:\.\d+)?\s*(?:ns|us|ms|s|seconds?|minutes?)\b")
_SYMBOL = re.compile(r"\b[a-zA-Z_]\w*_\d+\b")


def _normalized(line):
    line = _TEMP.sub("<tmp>", line.replace("\\", "/"))
    line = _DURATION.sub("<time>", _HASH.sub("<hash>", line))
    # The escalation key folds digits. Distinct named symbols still identify different defects.
    return [escalation_key(line), _SYMBOL.findall(line)]


def failure_signature(kind: str, *, why: str = "", failed_ids=(), episode: str = "", head_moved: bool = True) -> str:
    ids = sorted({str(i).strip().lower().replace("\\", "/") for i in failed_ids if i})
    reason = [] if ids else [_normalized(line) for line in why.splitlines() if line.strip()]
    data = json.dumps([kind, episode, bool(head_moved), ids, reason], separators=(",", ":"))
    return f"{kind}:{hashlib.sha256(data.encode()).hexdigest()[:16]}"


def clear_progress():
    """Only the builder's window. Keep the research and design limits across automatic handoffs."""
    return {
        "stalled_cycles": 0,
        "no_commit_stalls": 0,
        "no_progress_turns": 0,
        "recent_failure_sigs": [],
        "best_failure_count": None,
        "convergence_shift_used": False,
    }


def _failed_checks(checks, gate, head):
    """Use the server's JUnit cohort, falling back only to evidence recorded against this commit."""
    if checks.get("red"):
        return [f"{checks.get('cohort', '')}/{index}" for index in checks["red"]]
    if head and head == gate.get("head"):
        return list(dict.fromkeys(gate.get("failed_tests") or []))
    return []


def build_outcome(o, checks, why, head, shift, *, binary_progress=None):
    moved = bool(head and head != "unread" and head != o.get("turn_head"))
    failed = _failed_checks(checks or {}, o.get("last_gate_failure") or {}, head)
    return record_outcome(o, kind="build", why=why, failed_ids=failed, failure_count=len(failed) or None,
                          head_moved=moved, shift=shift, binary_progress=binary_progress)


def build_failure(o):
    """A turn refused before dispatch still has the last server diagnosis."""
    gate = o.get("last_gate_failure") or {}
    if message := gate.get("detail") or gate.get("matched"):
        return message
    if gate.get("failed_tests"):
        return ", ".join(gate["failed_tests"])
    retry = o.get("last_build_retry") or []
    if len(retry) > 1:
        return retry[1]
    if o.get("fix") == "measure":
        return (o.get("measures") or [{}])[-1].get("error") or ""
    return ""


def with_previous(o, previous):
    """Seed a first repair from the observed failure that sent it back, including legacy records."""
    sigs = o.get("recent_failure_sigs") or []
    if not previous or any(sig.startswith(previous["kind"] + ":") for sig in sigs):
        return o
    return {**o, "recent_failure_sigs": [*sigs, failure_signature(**previous)][-FAILURE_WINDOW:]}


def record_outcome(o: dict, *, kind: str, why: str = "", failed_ids=(), failure_count: int | None = None,
                   episode: str = "", head_moved: bool = True, improved: bool = False,
                   shift: bool = False, regressed: bool = False, binary_progress: bool | None = None) -> dict:
    """Use the host's promotion decision when supplied. Counts and signatures are legacy signals only."""
    sig = failure_signature(kind, why=why, failed_ids=failed_ids, episode=episode, head_moved=head_moved)
    sigs = o.get("recent_failure_sigs") or []
    best = o.get("best_failure_count")
    if binary_progress is None:
        improved = improved or (head_moved and failure_count is not None and best is not None and 0 < failure_count < best)
    else:
        improved = binary_progress
    if improved:
        return {**clear_progress(), "recent_failure_sigs": [sig], "best_failure_count": failure_count}

    stalled = int(o.get("stalled_cycles") or 0)
    used = bool(o.get("convergence_shift_used"))
    no_commit = 0
    if not head_moved:
        stalled += 1
        no_commit = int(o.get("no_commit_stalls") or 0) + 1
    elif binary_progress is False:
        # The first observation establishes a baseline before any repair.
        if sigs or stalled or o.get("no_progress_turns"):
            stalled += 1
        used = used or shift
    elif not regressed and sig not in sigs:
        stalled = 0
    elif shift and not used:
        stalled, used = 0, True
    else:
        stalled += 1
    if head_moved and failure_count is not None and failure_count > 0:
        best = failure_count if best is None else min(best, failure_count)
    return {
        "stalled_cycles": stalled,
        "no_commit_stalls": no_commit,
        "no_progress_turns": int(o.get("no_progress_turns") or 0) + 1,
        "recent_failure_sigs": [*sigs, sig][-FAILURE_WINDOW:],
        "best_failure_count": best,
        "convergence_shift_used": used,
    }


def exhausted(o):
    return (int(o.get("no_commit_stalls") or 0) >= NO_COMMIT_STALL_LIMIT
            or int(o.get("stalled_cycles") or 0) >= MAX_STALLED_CYCLES
            or int(o.get("no_progress_turns") or 0) >= MAX_NO_PROGRESS_TURNS)


def has_agent(spec):
    models = (spec.get("oneshot") or {}).get("models") or {}
    for name in ("spec", "evaluator", "build"):
        slot = models.get(name)
        if isinstance(slot, dict):
            slot = slot.get("model")
        if slot:
            return True
    return False


def handoff_tier(o, reason_key, *, auto_reviews, max_auto_reviews):
    running = (o.get("auto_research") or {}).get("state") in ("dossier", "searching", "critiquing")
    if (int(o.get("convergence_research_runs") or 0) < MAX_CONVERGENCE_RESEARCH
            and reason_key not in (o.get("escalated") or []) and not running):
        return "research"
    if auto_reviews < max_auto_reviews and not o.get("tell_pending"):
        return "design"
    return "owner"


def safe_text(value, hide):
    return masked(errorlog.redact(str(value or "")), hide)


def resume_handoff(o: dict, hide: dict | None = None) -> dict | None:
    """Snapshot only the evidence needed by the next turn before the stop is released."""
    if not (stop := o.get("stopped")):
        return None
    card = stop.get("card") or {}
    handoff = {"reason": safe_text(stop.get("reason"), hide),
               "detail": safe_text(stop.get("detail"), hide)[:400]}
    for field, limit in (("failed_hypotheses", 5), ("regressed_invariants", 10), ("artifacts", 5)):
        handoff[field] = [safe_text(x, hide) for x in (card.get(field) or [])[:limit]]
    return handoff


def _git(path, *args):
    try:
        done = subprocess.run(["git", "--no-optional-locks", *args], cwd=path, timeout=15, capture_output=True,
                              encoding="utf-8", errors="replace", **background_options())
        return done.stdout.rstrip("\n") if not done.returncode else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def _checkout(path, base):
    if not path or not Path(path).is_dir():
        return "", "", []
    head = _git(path, "rev-parse", "--verify", "HEAD")
    if not head:
        return "", "", []
    count = _git(path, "rev-list", "--count", "--end-of-options", f"{base}..{head}") if base else ""
    status = _git(path, "status", "--porcelain", "--no-renames", "-z", "--untracked-files=all")
    return head, count, [line[3:] for line in status.split("\0") if line]


def continuation_header(path, spec, o, stage, handoff=None, hide=None, *, prior_gate_failure=None) -> str:
    """Read the live checkout. The stopped record may predate manual edits or commits."""
    base = o.get("slice_base") or o.get("base") or spec.get("base") or o.get("tests_head") or o.get("design_head")
    head, count, dirty = _checkout(path, base)
    gate = prior_gate_failure or o.get("last_gate_failure") or {}
    if not (handoff or gate or dirty or (count and count != "0")):
        return ""
    noun = "commit" if count == "1" else "commits"
    lines = [f"Continue {stage} from HEAD {head or 'unknown'} ({count or 'unknown'} {noun} since base).",
             "Keep completed work and local edits. Fix only unresolved blockers. Do not repeat completed actions."]
    if dirty:
        lines.append(f"Dirty paths ({len(dirty)}): " + _short(", ".join(dirty[:10]), hide, 130))
    lines.extend(_evidence(handoff, gate, hide))
    return safe_text("\n".join(lines), hide)[:800]


def _short(value, hide, limit):
    return " ".join(safe_text(value, hide).split())[:limit]


def _evidence(handoff, gate, hide):
    if handoff:
        yield "Prior stop: " + _short(handoff.get("reason"), hide, 50)
    if gate:
        failures = ", ".join(gate.get("failed_tests") or [])
        detail = gate.get("detail") or gate.get("matched") or gate.get("summary")
        yield "Last gate: " + _short(failures, hide, 70) + " " + _short(detail, hide, 85)
    if handoff:
        for name, field in (("Failed hypotheses", "failed_hypotheses"), ("Regressions", "regressed_invariants"),
                            ("Artifacts", "artifacts")):
            if values := handoff.get(field):
                yield name + ": " + _short(" / ".join(values), hide, 90)
        if handoff.get("detail"):
            yield _short(handoff["detail"], hide, 400)
