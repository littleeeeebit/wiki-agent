"""Read-only spec-model interpreter for owner defect reports.

Translates an ordinary user's everyday symptom report (`defect=True`) into a compact, structured
`defect-brief/1` JSON before handing off to the builder, without mutating design documents or
contract tests.
"""

from __future__ import annotations

import json
import time
from contextlib import nullcontext
from pathlib import Path

from fastapi import HTTPException

from common import errorlog

from . import oneshot, oneshot_convergence, oneshot_omm_triage, oneshot_review, oneshot_rrsi, oneshot_slice, oneshot_spec
from .oneshot_profile import environment
from .query import ROOT

SCHEMA_VERSION = "defect-brief/1"
TRIAGE_PROMPT = (ROOT / "tool/prompts/oneshot-defect-triage.md").read_text(encoding="utf-8")


def _active_slice(o: dict) -> str:
    return str(o.get("active_slice") or "")


def unbriefed_defects(o: dict) -> list[dict]:
    """Pending owner defects on the active slice that do not yet carry a spec triage brief."""
    active = _active_slice(o)
    pending = [
        w for w in (o.get("defects_pending") or [])
        if isinstance(w, dict) and w.get("text") and (not active or not w.get("slice") or w.get("slice") == active)
        and not isinstance(w.get("brief"), dict)
    ]
    if pending:
        return pending
    return []


def _pending_of(spec: dict) -> list[dict]:
    cur = oneshot_slice.current(spec)
    o = spec.get("oneshot") or {}
    if cur and cur.get("defects_pending"):
        return unbriefed_defects({**cur, "active_slice": cur.get("id") or o.get("active_slice") or ""})
    return unbriefed_defects(o)


def eligible(spec: dict) -> bool:
    """Whether pending owner defects should pass through the read-only spec interpreter first."""
    o = oneshot_slice.reading(spec)
    top_o = spec.get("oneshot") or {}
    models = top_o.get("models") or o.get("models") or {}
    spec_model = str((models.get("spec") or {}).get("model") or "").strip()
    if not spec_model:
        return False
    tree = oneshot_review.tree_of(spec)
    if not tree or not tree.is_dir():
        return False
    return bool(_pending_of(spec))


def _clean_list(items, limit: int, max_len: int) -> list[str]:
    if not isinstance(items, list):
        return []
    out: list[str] = []
    for x in items:
        s = " ".join(str(x or "").split())[:max_len]
        if s and s not in out:
            out.append(s)
        if len(out) >= limit:
            break
    return out


def brief_of(value: object, *, passed: dict | None = None) -> dict:
    """Validate and normalize a fenced `oneshot-triage` JSON object."""
    if not isinstance(value, dict):
        raise ValueError("`oneshot-triage` 는 JSON 객체여야 합니다.")
    intent = " ".join(str(value.get("user_intent") or "").split())[:400]
    if not intent:
        raise ValueError("`user_intent` 에 사용자의 실제 의도를 적어 주세요.")
    eva = value.get("expected_vs_actual")
    if not isinstance(eva, dict):
        raise ValueError("`expected_vs_actual` 객체에 `expected` 와 `actual` 이 필요합니다.")
    expected = " ".join(str(eva.get("expected") or "").split())[:400]
    actual = " ".join(str(eva.get("actual") or "").split())[:400]
    if not expected or not actual:
        raise ValueError("`expected_vs_actual.expected` 와 `actual` 을 모두 비어 있지 않게 적어 주세요.")
    raw_bounds = value.get("suspected_boundaries")
    if not isinstance(raw_bounds, list) or not raw_bounds:
        raise ValueError("`suspected_boundaries` 에 최소 1개 이상의 의심 모듈·파일 경계를 적어 주세요.")
    boundaries: list[dict] = []
    for item in raw_bounds[:4]:
        if not isinstance(item, dict):
            continue
        mod = " ".join(str(item.get("module") or "").split())[:40]
        files = _clean_list(item.get("files"), limit=5, max_len=160)
        why = " ".join(str(item.get("why") or "").split())[:240]
        if not why or (not mod and not files):
            continue
        boundaries.append({
            **({"module": mod} if mod else {}),
            **({"files": files} if files else {}),
            "why": why,
        })
    if not boundaries:
        raise ValueError("`suspected_boundaries` 각 항목은 `module`/`files` 와 `why` 가 필요합니다.")
    repro = _clean_list(value.get("repro_steps"), limit=6, max_len=200)
    if not repro:
        raise ValueError("`repro_steps` 에 재현 절차를 1개 이상 적어 주세요.")
    preserve = _clean_list(value.get("must_preserve"), limit=6, max_len=200)
    if not preserve:
        raise ValueError("`must_preserve` 에 깨뜨리면 안 되는 불변식·계약을 1개 이상 적어 주세요.")
    reqs = _clean_list(value.get("affected_requirements"), limit=10, max_len=32)
    needs_design = value.get("needs_design_change")
    if not isinstance(needs_design, bool):
        raise ValueError("`needs_design_change` 는 true 또는 false 여야 합니다.")
    design_reason = " ".join(str(value.get("design_change_reason") or "").split())[:600]
    gap = value.get("measure_gap")
    keys = ("metric_id", "missed_scenario", "why_gate_passed", "required_gate_upgrade")
    # An unsupported optional upgrade must not cause another triage turn or lose the defect.
    if not isinstance(gap, dict) or not all(isinstance(gap.get(k), str) and gap[k].strip() for k in keys):
        gap = None
    else:
        metric = (passed or {}).get(gap["metric_id"].strip())
        if metric is None or (metric.get("requirements") and set(reqs).isdisjoint(metric["requirements"])):
            gap = None
    return {
        "schema": SCHEMA_VERSION,
        "user_intent": intent,
        "expected_vs_actual": {"expected": expected, "actual": actual},
        "affected_requirements": reqs,
        "suspected_boundaries": boundaries,
        "repro_steps": repro,
        "must_preserve": preserve,
        "needs_design_change": needs_design,
        **({"measure_gap": {k: gap[k].strip()[:600] for k in keys}} if gap else {}),
        **({"design_change_reason": design_reason} if needs_design and design_reason else {}),
    }


def _latest_measure_summary(o: dict) -> dict:
    runs = [m for m in (o.get("measures") or []) if not m.get("manual") and m.get("mode", "auto") == "auto"]
    if not runs:
        return {}
    last = runs[-1]
    from .oneshot_measure_episodes import judged_metrics
    metrics = judged_metrics(last, "auto")
    return {
        "n": last.get("n"),
        "head": str(last.get("head") or "")[:12],
        "status": last.get("status"),
        **{k: last[k] for k in ("timings", "violations") if last.get(k)},
        "passed": {m["id"]: {k: m[k] for k in ("what", "requirements", "calls") if m.get(k)}
                   for m in metrics if m.get("ok") is True and m.get("id")},
        "failed": [m.get("id") for m in metrics if m.get("ok") is False],
    }


def triage_text(spec: dict, defects: list[dict], *, measure_sum=None) -> str:
    o = spec["oneshot"]
    reading = oneshot_slice.reading(spec)
    design, reqs, _ = oneshot_review._review_part(spec)
    raw_texts = [w["text"] for w in defects if isinstance(w, dict) and w.get("text")]
    tel = oneshot_rrsi.telemetry(reading)
    memory = {
        k: tel[k]
        for k in ("resolved_invariants", "forbidden_paths", "active_hotspots", "incumbent")
        if tel.get(k)
    }
    if measure_sum is None:
        measure_sum = _latest_measure_summary(reading)
    omm_ctx = ""
    try:
        omm_ctx = oneshot_omm_triage.pipeline_context(spec, max_bytes=6000)
    except Exception:
        omm_ctx = ""
    return (
        "Interpret the owner's raw defect report(s) into a structured read-only `oneshot-triage` JSON.\n\n"
        f"Owner's raw report(s):\n```json\n{json.dumps(raw_texts, ensure_ascii=False, indent=2)}\n```\n\n"
        f"Approved requirements:\n```json\n{json.dumps(reqs, ensure_ascii=False)}\n```\n\n"
        f"Design modules & assumptions:\n```json\n"
        f"{json.dumps({k: design.get(k) for k in ('modules', 'assumptions', 'outside') if design.get(k)}, ensure_ascii=False)}"
        f"\n```\n\n"
        f"Environment:\n{environment(o)}\n"
        + (f"\nLatest automated measurement summary:\n```json\n{json.dumps(measure_sum, ensure_ascii=False)}\n```\n"
           if measure_sum else "")
        + ("\nFor full and partial passes, omit `measure_gap` unless the owner observed a user-facing failure "
           "within a passed metric's scope. Cite its exact ID from passed in `measure_gap.metric_id` and include "
           "the matching affected requirement when provided. Reuse existing checks for resumes, budget "
           "clarifications, offline regressions and requests for evidence about other behavior.\n")
        + (f"\nRRSI memory (disjoint resolved_invariants vs forbidden_paths):\n```json\n"
           f"{json.dumps(memory, ensure_ascii=False)}\n```\n" if memory else "")
        + omm_ctx
        + oneshot_convergence.directive(reading)
        + "\nInspect only the relevant source files read-only to confirm exact module/file boundaries, "
          "then output one fenced `oneshot-triage` block.\n"
    )


def format_briefs(defects: list[dict], *, active_gap: dict | None = None) -> str:
    """Compact structured rendering of spec-interpreted defect briefs for the builder prompt."""
    briefs = []
    for w in defects:
        if isinstance(w, dict) and isinstance(w.get("brief"), dict):
            brief = w["brief"]
            if active_gap is not None and "measure_gap" in brief and brief["measure_gap"] != active_gap:
                brief = {k: v for k, v in brief.items() if k != "measure_gap"}
            if brief not in briefs:
                briefs.append(brief)
    if not briefs:
        return ""
    payload = briefs[-1] if len(briefs) == 1 else briefs
    return (
        "\n\nRead-only spec triage brief (structured interpretation of the owner's everyday report; "
        "verify ALL suspected boundaries against actual code/logs, resolve the entire causal chain generically "
        "in one cohesive pass without hardcoding, add/run focused automated regression tests covering every "
        "`repro_steps` scenario, and preserve every `must_preserve` invariant):\n```defect-brief\n"
        + json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        + "\n```\n"
        + ("In this repair, fix the product and strengthen `.wiki/measure.json` and the `measure.command` "
           "script only as required by the active `measure_gap`. Keep every existing assertion and threshold.\n"
           if any(b.get("measure_gap") for b in briefs) else "")
    )


def begin(repo: str, followup: str = "measure") -> None:
    """Start one read-only defect-triage worker on the active lane."""
    try:
        oneshot.start_worker(oneshot_spec.store(repo), "triage", run_triage, (repo, followup), {})
    except HTTPException:
        oneshot_spec.store(repo).stop(
            "restart",
            "서버가 꺼지는 중이라 결함 해석을 시작하지 못했다",
            continue_triage=followup,
        )


def _attach_brief(items: list[dict], keys: set[tuple], brief: dict, meta: dict, promoted: bool = False) -> list[dict]:
    return [
        {**w, "brief": brief, "brief_meta": meta, **({"triage_promoted": True} if promoted else {})}
        if isinstance(w, dict) and (w.get("ts"), w.get("text")) in keys
        else w
        for w in items
    ]


def _promotion_word(o: dict, defects: list[dict], brief: dict, ts: float) -> dict:
    from . import oneshot_tell

    raw = " / ".join(w["text"] for w in defects if w.get("text"))
    reason = str(brief.get("design_change_reason") or "").strip()
    expected = str((brief.get("expected_vs_actual") or {}).get("expected") or "").strip()
    reqs = ", ".join(brief.get("affected_requirements") or ())
    bounds = "; ".join(
        f"{b.get('module', '?')}({', '.join(b.get('files') or ())}): {b.get('why', '')}"
        for b in (brief.get("suspected_boundaries") or ())[:4]
    )
    preserve = "; ".join(brief.get("must_preserve") or ())
    text = (
        f"[결함 해석 자동 승격 · 설계/계약 정렬 필요]\n"
        f"주인의 결함 보고 원문: {raw}\n"
        f"설계·계약 변경 사유: {reason}\n"
        + (f"영향 요구사항: {reqs}\n" if reqs else "")
        + (f"확인된 코드 경계(중복 재탐색 최소화): {bounds}\n" if bounds else "")
        + f"기대 동작: {expected}\n"
        + (f"반드시 보존할 불변식: {preserve}" if preserve else "")
    )[:oneshot_tell.MAX_TELL]
    return oneshot_tell.with_slice(o, {
        "text": text,
        "stage": o.get("stage") or "measure",
        "ts": ts,
        "contract": True,
        "triage_promoted": True,
    })


def promote_pending_brief(store: oneshot.Store, o: dict) -> dict | None:
    """If an already-saved active defect brief flagged `needs_design_change=True` without being promoted yet
    (whether still in `defects_pending` or already moved into active `told` after an interrupted build),
    enqueue it into `tell_pending` (`contract=True`) so `diverted` starts `retell` before any build turn."""
    from . import oneshot_tell

    active = _active_slice(o)
    pool = [*(o.get("defects_pending") or ()), *oneshot_tell._current_defect_records(o)]
    seen_keys: set[tuple] = set()
    pending: list[dict] = []
    for w in pool:
        if not isinstance(w, dict) or not isinstance(w.get("brief"), dict):
            continue
        if w["brief"].get("needs_design_change") is not True or w.get("triage_promoted"):
            continue
        if active and w.get("slice") and w.get("slice") != active:
            continue
        key = (w.get("ts"), w.get("text"))
        if key not in seen_keys:
            seen_keys.add(key)
            pending.append(w)
    if not pending:
        return None
    brief = pending[-1]["brief"]
    ts = time.time()
    keys = {(w.get("ts"), w.get("text")) for w in pending}
    word = _promotion_word(o, pending, brief, ts)
    repo = store.key.removeprefix("spec:").split(":", 1)[0]
    last = o.get("last_defect_brief")
    saved = oneshot_spec.saved(repo, oneshot={
        "told": [
            {**w, "triage_promoted": True} if isinstance(w, dict) and (w.get("ts"), w.get("text")) in keys else w
            for w in (o.get("told") or [])
        ],
        "defects_pending": [
            {**w, "triage_promoted": True} if isinstance(w, dict) and (w.get("ts"), w.get("text")) in keys else w
            for w in (o.get("defects_pending") or [])
        ],
        "tell_pending": [*(o.get("tell_pending") or []), word],
        **({"last_defect_brief": {**last, "promoted_to_retell": True}} if isinstance(last, dict) else {}),
    })
    return saved["oneshot"]


def run_triage(repo: str, followup: str = "measure") -> None:
    """Run read-only spec interpretation on pending defects, save the brief, and either promote to
    `retell` (when `needs_design_change` is True so pinned contract tests align first) or dispatch build repair."""
    from . import oneshot_tell

    def body(store, spec, tree):
        defects = _pending_of(spec)
        if not defects:
            return lambda: oneshot_tell.dispatch_mended(repo, followup)
        head = oneshot_review.head_of(spec)
        ctx = oneshot_review.seen_at(spec, store) if head else nullcontext(tree)
        brief = None
        try:
            with ctx as seen:
                summary = _latest_measure_summary(oneshot_slice.reading(spec))
                brief = oneshot.turned(
                    store, "triage", TRIAGE_PROMPT, triage_text(spec, defects, measure_sum=summary),
                    "oneshot-triage", lambda value: brief_of(value, passed=summary.get("passed")), seen,
                )
        except Exception as exc:
            errorlog.record("defect-triage", exc, repo=repo)
            brief = None

        if brief is None:
            stop = store.get().get("stopped") or {}
            if stop.get("reason") == "restart":
                store.put(stopped={**stop, "continue_triage": followup})
                return None

        def save():
            promote = bool(brief and brief.get("needs_design_change"))
            if brief is not None:
                o = oneshot_spec.spec_of(repo)["oneshot"]
                keys = {(w.get("ts"), w.get("text")) for w in defects}
                cfg = oneshot.role_config("triage", store)
                meta = {"model": cfg.get("model") or "", "effort": cfg.get("effort") or "", "ts": time.time()}
                fields: dict = {
                    "told": _attach_brief(o.get("told") or [], keys, brief, meta, promoted=promote),
                    "defects_pending": _attach_brief(o.get("defects_pending") or [], keys, brief, meta, promoted=promote),
                    "last_defect_brief": {
                        "ts": meta["ts"],
                        "model": meta["model"],
                        "raw": [w["text"] for w in defects],
                        "brief": brief,
                        "promoted_to_retell": promote,
                    },
                }
                if promote:
                    word = _promotion_word(o, defects, brief, meta["ts"])
                    fields["tell_pending"] = [*(o.get("tell_pending") or []), word]
                    fields["working"] = None
                    fields["stopped"] = None
                oneshot_spec.saved(repo, oneshot=fields)
            if promote:
                # Runs after `holding` releases the worktree lock: rewrites design + pinned contract tests first,
                # then automatically runs `tests` -> `build` carrying both raw words and `defect-brief/1`.
                return lambda: (oneshot_tell.start(oneshot_spec.store(repo)), True)[1]
            # Returns the post-release build-dispatch callable (`holding` releases tree first, then calls it).
            return oneshot_tell.dispatch_mended(repo, followup)

        return save

    spec = oneshot_spec.spec_of(repo)
    passed = "review_head" if oneshot_slice.reading(spec).get("review_head") else "built_head"
    if oneshot_review.head_of(spec):
        oneshot_review.holding(
            repo, "결함 해석", body, passed=passed,
            again=lambda r, st, why, b: oneshot_tell.dispatch_mended(r, followup),
        )
    else:
        store = oneshot_spec.store(repo)
        save = body(store, spec, Path(spec["worktree"]))
        following = save() if callable(save) else None
        if callable(following):
            following()
