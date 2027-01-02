"""A repair the server's checks keep refusing never parks the run (owner, 2026-12-02).

A refused build check (`oneshot_build`) and a failed measurement (`oneshot_measure.decided`) go back to the build
with their reason. Two things are counted, not one:

- Progress. A reason not seen since the count last started is progress: the count starts again at 1, so a repair
  that keeps getting further is never stopped. Digits are ignored in the comparison (sizes, pids, times), and
  past `MAX_SEEN` distinct reasons nothing new counts as progress, so two reasons taking turns end too.
- Stuck. At the cap, the first time a reason holds the run, a deep search of its cause runs (`oneshot_research`,
  marked `auto`), and when it ends the build is sent on with its answer, the count started again. The same reason
  at the cap after that becomes evidence for design review. Once the owner starts that path, a new
  design/failure pair goes back to the designer automatically.
"""

from __future__ import annotations

import re
import time

from fastapi import HTTPException

from . import oneshot_gate_failure, oneshot_lost, oneshot_spec
from .oneshot_spec import oneshot_slice
from . import oneshot_convergence as convergence, oneshot_convergence_progress as progress, oneshot_stuck
from .oneshot_gate_failure import escalation_key as key

DIGITS = re.compile(r"\d+")
MAX_SEEN = 10


def counted(o: dict, field: str, why: str) -> dict:
    """`field` and its seen reasons after a refusal `why`, as fields to save: 1 on a reason new since the count
    last started (a count at 0 starts afresh), one more on one seen."""

    seen = list(o.get(f"{field}_seen") or []) if o.get(field) else []
    k = key(why)
    new = k not in seen and len(seen) < MAX_SEEN
    return {field: 1 if new else int(o.get(field) or 0) + 1, f"{field}_seen": [*seen, k] if new else seen}


def _safety_direction(why: str, analysis: dict) -> str:
    tests = ", ".join(analysis.get("failed_tests") or []) or "unknown test"
    return (
        "Not the owner's words: the server asks. The gate hit an LLM safety-filter false positive "
        f"on `{tests}`:\n\n{why}\n\n"
        "Search for similar real-world false-positive cases and legitimate mitigations (e.g. neutral prompt "
        "phrasing, explicit creative/test context, allowed API safety threshold settings, or switching/combining "
        "allowed model slots). Do NOT propose bypassing real safety policies or deleting assertions. "
        "Return 3 to 4 concrete, ranked mitigation candidates as a numbered list, plus short guidance on "
        "combining candidates if single steps stay blocked."
    )


def research_safety(repo: str, store, stage: str, why: str, analysis: dict) -> bool:
    """Launch targeted deep research for an LLM safety-filter false positive; `False` if unavailable."""

    return bool(stuck(repo, store, "safety_filter", stage, why, "gate", safety_analysis=analysis))


def _clear_research_folder(research_mod, repo: str, *, auto: bool = True, lane: str = "") -> None:
    folder = research_mod.store(repo, auto=auto, lane=lane).folder
    for old in folder.glob("*.md") if folder.is_dir() else ():
        old.unlink()


def stuck(repo: str, store, kind: str, stage: str, why: str, stop: str,
          *, safety_analysis: dict | None = None, reason_key: str = "") -> bool:
    """Research a new recurring failure (or safety filter false positive), then route repeats to design review."""

    from . import oneshot_research   # it imports this module's neighbours
    lane = oneshot_slice.lane()
    if safety_analysis is not None:
        direction = _safety_direction(why, safety_analysis)
        auto = {"kind": "safety_filter", "stage": stage, "why": why, "stop": stop,
                "lane": lane, "fingerprint": safety_analysis.get("fingerprint", "")}
    else:
        k = reason_key or key(why)
        direction = ("Not the owner's words: the server asks. The server's checks refused the build's repair "
                     f"several times for the same reason:\n\n{why}\n\nFind why it keeps failing, outside the approaches "
                     "the build already tried (the dossier lists them), and say the fix the build should make.")
        auto = {"kind": kind, "stage": stage, "why": why, "stop": stop, "lane": lane}

    def fresh(o: dict) -> None:
        _clear_research_folder(oneshot_research, repo, auto=True, lane=lane)
        extra = {} if safety_analysis is not None else {"escalated": [*(o.get("escalated") or []), k]}
        oneshot_spec.saved(repo, oneshot={"working": "research", **extra,
                                          "auto_research": {"direction": direction, "ts": time.time(), "state": "dossier",
                                                            "lane": lane, "rounds": [], "error": None, "auto": auto}})

    try:
        with oneshot_spec.worker_handoff(store, defer_to_turn=True) as o:
            if o is None:
                return False
            if safety_analysis is None and k in (o.get("escalated") or []):
                oneshot_stuck.reconsider(repo, store, stop, f"딥서칭 뒤에도 같은 이유로 막혔습니다. {why}", k)
                return True
            oneshot_research.begin(repo, fresh, auto=True)
        return True
    except HTTPException as exc:   # another auto-research on this same slot is running
        if safety_analysis is None:
            store.stop(stop, f"{why} — 자동 딥서칭을 시작하지 못했다: {exc.detail}")
        return False


def _dispatch_handoff(repo, store, tier, kind, stage, detail, stop, reason):
    try:
        with oneshot_spec.worker_handoff(store, defer_to_turn=True) as current:
            if current is None:
                return True
            if not progress.has_agent(oneshot_spec.spec_of(repo)):
                return False
            if tier == "design":
                return oneshot_stuck.reconsider(repo, store, stop, detail, reason, automatic=True)
            runs = int(current.get("convergence_research_runs") or 0)
            if runs >= progress.MAX_CONVERGENCE_RESEARCH or reason in (current.get("escalated") or []):
                return False
            store.put(convergence_research_runs=runs + 1)
            return stuck(repo, store, kind, stage, detail, stop, reason_key=reason)
    except (HTTPException, OSError, ValueError):
        return False


convergence.DISPATCH = _dispatch_handoff


def _resume_safety(repo: str, current: dict, r: dict, auto: dict, build_mod) -> tuple[str, str]:
    research_word = r["rounds"][-1]["word"]
    prev = dict(current.get("safety_mitigation") or {})
    mitigation = {
        **prev, "status": "mitigating", "fingerprint": auto.get("fingerprint") or prev.get("fingerprint", ""),
        "research_done": True, "research_word": research_word[:4000],
        "candidates": oneshot_gate_failure.extract_candidates(research_word),
        "tried": list(prev.get("tried") or []),
    }
    spec = oneshot_spec.saved(repo, oneshot={
        **progress.clear_progress(), "safety_mitigation": mitigation, "attempts": 0, "working": "build", "stopped": None})
    return "build", oneshot_gate_failure.format_safety_prompt(mitigation) + "\n\n" + build_mod.build_text(spec)


def _pick_auto_record(raw_spec: dict, raw_o: dict, effective_lane: str) -> dict:
    if effective_lane and effective_lane != oneshot_slice.SCREEN:
        return (oneshot_slice.find(raw_spec, effective_lane) or {}).get("auto_research") or {}
    r = raw_o.get("auto_research") or {}
    if not r.get("auto") and raw_o.get("active_slice"):
        return (oneshot_slice.current(raw_spec) or {}).get("auto_research") or r
    return r


def _resolve_auto_research(repo: str, lane: str | None) -> tuple[dict, str]:
    raw_spec = oneshot_spec.raw(repo)
    raw_o = raw_spec["oneshot"]
    effective_lane = lane if lane is not None else oneshot_slice.lane()
    r = _pick_auto_record(raw_spec, raw_o, effective_lane)
    if not r.get("auto") and (raw_o.get("research") or {}).get("auto"):
        r = raw_o["research"]
    auto = r.get("auto") or {}
    resolved = auto.get("lane") or r.get("lane") or effective_lane
    if not resolved and raw_o.get("slices") and not raw_o.get("screen"):
        resolved = raw_o.get("active_slice") or ""
    return r, resolved


def investigation(r, hide):
    why = progress.safe_text(r["auto"]["why"], hide)
    finding = progress.safe_text(r["rounds"][-1]["word"], hide)
    return (f"The server repeatedly refused this repair:\n\n{why}\n\n"
            f"Investigation finding (a lead, not a verified cause or permission to relax requirements):\n\n{finding}\n\n")


def investigation_key(o, r):
    last = (o.get("measures") or [{}])[-1]
    return [r.get("ts"), o.get("built_head"), last.get("n"), last.get("status")]


def resumed(repo: str, *, lane: str | None = None) -> None:
    """When an `auto` deep search ends: the build sent on with its answer, or, if it did not finish, the owner's
    stop with why."""

    from . import oneshot_answers, oneshot_build, oneshot_measure, oneshot_owner_data
    r, resolved_lane = _resolve_auto_research(repo, lane)
    if not (auto := r.get("auto")):
        return
    with oneshot_slice.at(resolved_lane):
        store = oneshot_spec.store(repo)
        if r.get("state") != "done" or not r.get("rounds"):
            store.stop(detail=f"{auto['why']} — 자동 딥서칭이 끝나지 않았다: {r.get('error') or r.get('state')}",
                       **oneshot_lost.reason(r.get("error") or "", auto["stop"]))   # its provider lost (plan 21c)
            return
        with oneshot_spec.worker_handoff(store) as current:
            if current is None:
                return
            if auto["kind"] == "safety_filter":
                target_stage, prompt = _resume_safety(repo, current, r, auto, oneshot_build)
            else:
                fields = {"fix": "measure", "measure_fails": 0} if auto["kind"] == "measure" else {}
                target_stage = "build" if auto["kind"] == "measure" else auto["stage"]
                spec = oneshot_spec.saved(repo, oneshot={**fields, **progress.clear_progress(), "attempts": 0,
                                                         "working": target_stage, "stopped": None})
                body = (oneshot_measure.fixing(spec) or oneshot_build.build_text(spec)) if auto["kind"] == "measure" else (
                    (oneshot_build.build_text(spec) if target_stage == "build" else "")
                    + oneshot_owner_data.resources_text(spec))
                prompt = investigation(r, oneshot_build.resume_mask(spec)) + body
        # Research resets the attempt count, but the next turn still retries a refusal.
        text = oneshot_answers.composed(prompt, None)
        if auto["kind"] == "measure" and r.get("ts"):
            text.investigation = investigation_key(spec["oneshot"], r)
        oneshot_build.send(repo, target_stage, text)
