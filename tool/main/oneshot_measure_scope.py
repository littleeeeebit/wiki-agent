"""Pure slice-scoped measurement rules shared across fix attribution, budget, smoke, and review.

Imports only stdlib and `oneshot_slice` so `oneshot_budget_view`, `oneshot_fix`, `oneshot_smoke`,
`oneshot_measure*`, `oneshot_review`, and `oneshot_build` can share one source of truth with zero cycles.
"""

from __future__ import annotations

import json
from pathlib import PurePosixPath
from typing import Iterable

from . import oneshot_slice

_OWNER_GATES = frozenset({"owner", "ai_owner"})


def _dedup(items: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(str(x) for x in items if x))


def parse_failed_metrics(text: str) -> list[dict]:
    """Parse failed metric dicts from `implicated_by['text']` JSON `[error_or_null, [metric, ...]]`."""
    if not text or not isinstance(text, str):
        return []
    try:
        parsed = json.loads(text)
    except (ValueError, TypeError, RecursionError):
        return []
    if not (isinstance(parsed, list) and len(parsed) >= 2 and isinstance(parsed[1], list)):
        return []
    return [m for m in parsed[1] if isinstance(m, dict) and m.get("id")]


def _module_ids_for_calls(design: dict, call_set: set[str]) -> list[str]:
    return _dedup(
        m["id"]
        for m in design.get("modules") or []
        if isinstance(m, dict) and m.get("id") and (set(map(str, m.get("calls") or [])) & call_set)
    )


def _api_ids_for_calls(design: dict, call_set: set[str]) -> list[str]:
    api_ids = {str(a["id"]) for a in design.get("api") or [] if isinstance(a, dict) and a.get("id")}
    return _dedup(
        dep
        for x in design.get("outside") or []
        if isinstance(x, dict) and str(x.get("id")) in call_set
        for dep in x.get("depends_on") or []
        if str(dep) in api_ids
    )


def modules_for_calls(design: dict, calls: Iterable[str]) -> list[str]:
    """Return ordered unique module (or API) IDs responsible for `calls` in `design`."""
    call_set = {str(c) for c in calls if c}
    if not call_set:
        return []
    if "modules" in design:
        return _module_ids_for_calls(design, call_set)
    return _api_ids_for_calls(design, call_set)


def _slices_matching_field(slices: list[dict], field: str, wanted: set[str]) -> set[str]:
    return {s["id"] for s in slices if set(map(str, s.get(field) or [])) & wanted}


def metric_owner_slices(spec: dict, metric: dict, *, calls_only: bool = False) -> set[str]:
    """Map a metric to owning slice IDs, preferring explicit `calls -> module` over `requirements`."""
    o = spec.get("oneshot") or {}
    slices = [s for s in o.get("slices") or [] if isinstance(s, dict) and s.get("id")]
    design = o.get("design") or {}
    calls = {str(c) for c in metric.get("calls") or [] if c}
    if calls and "modules" in design:
        mids = set(modules_for_calls(design, calls))
        owners = _slices_matching_field(slices, "modules", mids)
        if owners or calls_only:
            return owners
    if calls_only:
        return set()
    mreqs = {str(r) for r in metric.get("requirements") or [] if r}
    return _slices_matching_field(slices, "requirements", mreqs)


def _empty_context() -> dict:
    return {
        "is_measure_fix": False, "worker": "", "failed_metrics": [], "metric_ids": [],
        "calls": [], "requirements": [], "modules": [], "chapters": [], "chapter_ids": [],
        "chapter_owns": [], "episode_ids": [], "needs_owner": False,
    }


def _context_chapters(plan: dict, imp: dict, metric_ids: set[str]) -> list[dict]:
    explicit = set(_dedup([*(imp.get("chapter_ids") or ()), imp.get("chapter_id") or ""]))
    return [
        c for c in plan.get("chapters") or []
        if isinstance(c, dict) and c.get("id")
        and (str(c["id"]) in explicit or bool(set(map(str, c.get("metrics") or [])) & metric_ids))
    ]


def _episode_needs_owner(plan: dict, episode: dict) -> bool:
    rule = episode.get("evaluation") or {}
    watch_eps = set(map(str, (plan.get("watch") or {}).get("episodes") or []))
    return (
        rule.get("gate") in _OWNER_GATES
        or "listen" in episode
        or str(episode.get("id")) in watch_eps
    )


def _plan_context(plan: dict, imp: dict, worker: str, failed: list[dict], metric_ids: list[str]) -> dict:
    mid_set = set(metric_ids)
    chapters = _context_chapters(plan, imp, mid_set)
    chapter_eps = {str(c.get("episode")) for c in chapters if c.get("episode")}
    if imp.get("episode_id"):
        chapter_eps.add(str(imp["episode_id"]))
    matched_eps = [
        e for e in plan.get("episodes") or []
        if isinstance(e, dict) and e.get("id")
        and (str(e["id"]) in chapter_eps or bool(set(map(str, e.get("metrics") or [])) & mid_set))
    ]
    needs_owner = (
        worker == "owner"
        or any(bool(m.get("person")) for m in failed)
        or any(_episode_needs_owner(plan, e) for e in matched_eps)
    )
    return {
        "chapters": chapters,
        "chapter_ids": _dedup(c["id"] for c in chapters),
        "chapter_owns": _dedup(p for c in chapters for p in c.get("owns") or []),
        "episode_ids": _dedup(e["id"] for e in matched_eps),
        "needs_owner": needs_owner,
    }


def _default_plan_info(worker: str, failed: list[dict]) -> dict:
    return {
        "chapters": [], "chapter_ids": [], "chapter_owns": [], "episode_ids": [],
        "needs_owner": worker == "owner" or any(bool(m.get("person")) for m in failed),
    }


def _failed_field(failed: list[dict], key: str) -> list[str]:
    return _dedup(v for m in failed for v in m.get(key) or [])


def fix_measure_context(spec: dict, plan: dict | None = None) -> dict:
    """Lazily derive measurement-fix metadata from `implicated_by`, `design`, and `.wiki/measure.json`."""
    fix = oneshot_slice.current(spec)
    if not fix.get("resume_slice"):
        return _empty_context()
    imp = fix.get("implicated_by") or {}
    worker = str(imp.get("worker") or "")
    failed = parse_failed_metrics(str(imp.get("text") or ""))
    owner_scoped = worker == "owner" and bool(
        imp.get("source") == "measure" or imp.get("episode_id") or imp.get("chapter_id"))
    if not (worker == "measure" or failed or owner_scoped):
        return {**_empty_context(), "worker": worker}
    design = (spec.get("oneshot") or {}).get("design") or {}
    metric_ids = _dedup(imp.get("metric_ids") or [m["id"] for m in failed])
    calls = _dedup(imp.get("calls") or _failed_field(failed, "calls"))
    reqs = _failed_field(failed, "requirements")
    modules = _dedup([*modules_for_calls(design, calls), *(imp.get("modules") or [])])
    plan_info = (
        _plan_context(plan, imp, worker, failed, metric_ids)
        if isinstance(plan, dict) else _default_plan_info(worker, failed)
    )
    return {
        "is_measure_fix": True, "worker": worker, "failed_metrics": failed,
        "metric_ids": metric_ids, "calls": calls, "requirements": reqs, "modules": modules,
        **plan_info,
    }


def is_measurement_fix(spec: dict) -> bool:
    return bool(fix_measure_context(spec, None)["is_measure_fix"])


def _expand_chapter_deps(plan: dict, selected: set[str]) -> set[str]:
    chapters = [c for c in plan.get("chapters") or [] if isinstance(c, dict) and c.get("id")]
    by_id = {str(c["id"]): c for c in chapters}
    todo = [str(c["id"]) for c in chapters if str(c.get("episode") or "") in selected]
    seen: set[str] = set()
    out = set(selected)
    while todo:
        cid = todo.pop()
        if cid in seen or cid not in by_id:
            continue
        seen.add(cid)
        row = by_id[cid]
        if row.get("episode"):
            out.add(str(row["episode"]))
        todo.extend(str(d) for d in row.get("depends_on") or [] if d)
    return out


def _expand_retry_deps(plan: dict, selected: set[str]) -> set[str]:
    episodes = [e for e in plan.get("episodes") or [] if isinstance(e, dict) and e.get("id")]
    by_id = {str(e["id"]): e for e in episodes}
    out = set(selected)
    todo = list(selected)
    seen: set[str] = set()
    while todo:
        eid = todo.pop()
        if eid in seen or eid not in by_id:
            continue
        seen.add(eid)
        retry = (by_id[eid].get("evaluation") or {}).get("retry")
        if retry == "all":
            return {str(e["id"]) for e in episodes}
        if isinstance(retry, list):
            for dep in retry:
                dep_id = str(dep)
                if dep_id in by_id and dep_id not in out:
                    out.add(dep_id)
                    todo.append(dep_id)
    return out


def _expand_episode_deps(plan: dict, selected: set[str], *, follow_chapters: bool) -> list[dict]:
    expanded = set(selected)
    while True:
        before = len(expanded)
        if follow_chapters:
            expanded = _expand_chapter_deps(plan, expanded)
        expanded = _expand_retry_deps(plan, expanded)
        if len(expanded) == before:
            break
    return [e for e in plan.get("episodes") or [] if isinstance(e, dict) and str(e.get("id")) in expanded]


def _deferred_episodes(spec: dict) -> set[str]:
    part_design, _ = oneshot_slice.part(spec)
    return {
        str(binding["episode"])
        for t in part_design.get("tests") or []
        if isinstance(t, dict) and isinstance(binding := t.get("after_measure"), dict) and binding.get("episode")
    }


def _fix_episodes(spec: dict, plan: dict, ctx: dict) -> list[dict] | None:
    if not (ctx["is_measure_fix"] and ctx["episode_ids"]):
        return None
    selected = set(ctx["episode_ids"])
    by_id = {str(c["id"]): c for c in plan.get("chapters") or [] if isinstance(c, dict) and c.get("id")}
    todo = [d for c in ctx["chapters"] for d in c.get("depends_on") or [] if d]
    seen: set[str] = set()
    while todo:
        cid = str(todo.pop())
        if cid in seen or cid not in by_id:
            continue
        seen.add(cid)
        if by_id[cid].get("episode"):
            selected.add(str(by_id[cid]["episode"]))
        todo.extend(by_id[cid].get("depends_on") or [])
    return _expand_episode_deps(plan, selected, follow_chapters=False)


def _slice_selected_episode_ids(plan: dict, episodes: list[dict], needed_reqs: set[str],
                                deferred_eps: set[str]) -> set[str]:
    metric_ids = {
        str(m["id"])
        for m in plan.get("metrics") or []
        if isinstance(m, dict) and m.get("id") and (set(map(str, m.get("requirements") or [])) & needed_reqs)
    }
    return {
        str(e["id"])
        for e in episodes
        if isinstance(e, dict) and e.get("id")
        and (str(e["id"]) in deferred_eps or bool(set(map(str, e.get("metrics") or [])) & metric_ids))
    }


def _new_defect(o, approved, *slices):
    since = approved["owner"].get("ts") or approved.get("ts") or 0
    return o.get("defects_pending") or any(
        w.get("defect") and (not w.get("ts") or w["ts"] > since)
        and (not w.get("slice") or w["slice"] in slices) for w in o.get("told") or [])


def review_approval(o, plan):
    """The build records ancestry once. Recheck owner intent at both selection and handoff."""
    repair = o.get("build_repair") or {}
    if repair.get("kind") != "review" or repair.get("head") != o.get("built_head") or not repair.get("approved_head"):
        return None
    last = next((m for m in reversed(o.get("measures") or []) if m.get("owner")), None)
    if (not last or last["head"] != repair["approved_head"] or last["owner"].get("approve") is not True
            or last.get("status") not in ("owner", "passed") or last.get("partial") or last.get("manual")
            or last.get("error") or last.get("violations") or _new_defect(o, last, o.get("active_slice")) or not plan
            or plan.get("display_only") or plan.get("during") or any(m.get("person") for m in plan.get("metrics") or [])):
        return None
    if any(PurePosixPath(p).suffix.lower() in {".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg", ".wav",
                                                ".mp3", ".flac", ".ogg", ".mp4", ".webm", ".mov", ".css"}
           for p in repair["files"]):
        return None
    return last


def _review_episodes(spec, plan, episodes):
    from .oneshot_kept import automated_pass
    o = spec["oneshot"]
    approved = review_approval(o, plan)
    if not approved or not plan.get("chapters"):
        return episodes
    # Validate the previous approval before applying this repair's narrower scope.
    prior = {**spec, "oneshot": {**o, "build_repair": None}}
    if not automated_pass(plan, {**approved, "owner": None}, spec=prior):
        return episodes
    selected = _deferred_episodes(spec)
    for path in o["build_repair"]["files"]:
        owners = {c["episode"] for c in plan["chapters"]
                  if any(PurePosixPath(path).full_match(g) for g in c.get("owns") or [])}
        if not owners or path == ".wiki/measure.json":
            return episodes
        selected.update(owners)
    return _expand_episode_deps(plan, selected, follow_chapters=True) or episodes


def speculative_episodes(spec, plan):
    """Replay the failure, its prerequisites, and every invariant used for comparison."""
    o = spec["oneshot"]
    last = o["measures"][-1]
    metrics = set((o.get("best_measured") or {}).get("passed_metrics", []))
    metrics.update(m["id"] for m in last.get("metrics", []) if m.get("ok") is False and m.get("id"))
    scoped = slice_episodes(spec, plan)
    selected = {e["id"] for e in scoped if e.get("tier") == "replay" or e["id"] == last.get("episode")
                or metrics.intersection(e["metrics"])}
    episodes = _expand_episode_deps({**plan, "episodes": scoped}, selected, follow_chapters=True)
    # A speculative branch cannot ask for an owner decision or run a shared media evaluator.
    if any(_episode_needs_owner(plan, e) or (e.get("evaluation") or {}).get("target", "metrics") != "metrics"
           or (e.get("evaluation") or {}).get("inspection") for e in episodes):
        return []
    return episodes


def slice_episodes(spec: dict, plan: dict | None) -> list[dict]:
    """Episodes in scope for the active slice or measurement fix (unsliced runs keep all episodes)."""
    return sorted(_lane_episodes(spec, plan), key=lambda e: e.get("tier") != "replay")


def _lane_episodes(spec, plan):
    episodes = list((plan or {}).get("episodes") or [])
    if not episodes or not isinstance(plan, dict):
        return []
    if (spec.get("oneshot") or {}).get("build_repair") and (selected := _review_episodes(spec, plan, episodes)) != episodes:
        return selected
    active = oneshot_slice.current(spec)
    if not active or active.get("revision"):
        return episodes
    if active.get("resume_slice"):
        if (scoped := _fix_episodes(spec, plan, fix_measure_context(spec, plan))) is not None:
            return scoped
        active = oneshot_slice.find(spec, str(active.get("slice") or "")) or active
    verify = active.get("verify") if isinstance(active.get("verify"), dict) else {}
    if verify.get("measure") == []:
        return []
    needed_reqs = {str(r) for r in verify.get("measure") or [] if r}
    deferred_eps = _deferred_episodes(spec)
    if not needed_reqs and not deferred_eps:
        return episodes
    selected = _slice_selected_episode_ids(plan, episodes, needed_reqs, deferred_eps)
    return _expand_episode_deps(plan, selected, follow_chapters=True) if selected else episodes


def metric_in_slice_scope(spec: dict, metric: dict, plan: dict | None = None) -> bool:
    """True when `metric` is judged for the active lane (False only when exclusively owned by future slices)."""
    active = oneshot_slice.current(spec)
    if not active or active.get("revision"):
        return True
    merged_ids = {s["id"] for s in oneshot_slice.merged(spec)}
    if active.get("resume_slice"):
        ctx = fix_measure_context(spec, plan)
        if ctx["is_measure_fix"] and ctx["metric_ids"]:
            if str(metric.get("id")) in set(ctx["metric_ids"]):
                return True
            owners = metric_owner_slices(spec, metric)
            return bool(owners & merged_ids) if owners else True
        active = oneshot_slice.find(spec, str(active.get("slice") or "")) or active
    mreqs = {str(r) for r in metric.get("requirements") or [] if r}
    needed = {str(r) for r in (active.get("verify") or {}).get("measure") or [] if r}
    if mreqs & needed:
        return True
    owners = metric_owner_slices(spec, metric)
    if not owners:
        return True
    return bool(owners & ({active["id"]} | merged_ids))


def annotate_metrics(spec: dict | None, found: dict, plan: dict | None = None) -> dict:
    """Mark future-slice-only metrics as `informational: True` without dropping them from the report."""
    if not spec or not isinstance(found, dict) or not isinstance(found.get("metrics"), list):
        return found
    for metric in found["metrics"]:
        if isinstance(metric, dict) and not metric_in_slice_scope(spec, metric, plan):
            metric["informational"] = True
    return found


def _same_automated_pass(plan, episodes, run):
    from .oneshot_kept import automated_episodes_pass

    if (run.get("ear") or run.get("eye") or not automated_episodes_pass(plan, run, episodes)
            or any(e.get("owner") or e.get("ear") or e.get("eye") for e in run["episodes"])):
        return False
    metrics = {m["id"]: m for m in plan["metrics"]}
    for row in run["metrics"]:
        metric = metrics[row["id"]]
        # The server stores the criteria alongside each result. JSON distinguishes true from 1.
        if not metric.get("pass") or json.dumps({k: row.get(k) for k in metric}, sort_keys=True) != json.dumps(metric, sort_keys=True):
            return False
    return True


def _build_fix_approval(spec, fix, plan, record):
    from .oneshot_measurement_evidence import build_fix_source, missing_evidence

    o = spec["oneshot"]
    approved = build_fix_source(o, fix["slice"])
    if (not approved or not approved.get("head") or not approved.get("n") or approved.get("status") not in ("owner", "passed")
            or not plan or plan.get("display_only") or o.get("revision") or _new_defect(o, approved, fix["id"], fix["slice"])
            or any(m.get("owner") and not m["owner"].get("reused_from") for m in o.get("measures") or [])
            or record.get("mode") != "auto" or not record.get("head") or record["head"] != o.get("built_head")
            or missing_evidence(o, record)):
        return None
    episodes = slice_episodes(spec, plan)
    if (any((e.get("evaluation") or {}).get("target", "metrics") != "metrics" for e in episodes)
            or not _same_automated_pass(plan, episodes, {**approved, "owner": None})
            or not _same_automated_pass(plan, episodes, record)):
        return None
    return {**approved["owner"], "reused_from": {"slice": fix["slice"], "head": approved["head"],
                                                "n": approved["n"], "reason": "build_fix_pass"}}


def inherited_fix_approval(spec: dict, plan: dict | None, record: dict) -> dict | None:
    """Reuse the original owner decision for an eligible automated repair."""
    from .oneshot_kept import automated_episodes_pass
    o = spec["oneshot"]
    if (o.get("build_repair") or {}).get("kind") == "review":
        approved = review_approval(o, plan)
        if not approved or record.get("head") != o.get("built_head") or record.get("status") != "passed" or record.get("mode") != "auto":
            return None
        if not automated_episodes_pass(plan, record, slice_episodes(spec, plan)):
            return None
        return {**approved["owner"], "reused_from": {"head": approved["head"], "n": approved["n"], "reason": "review_fix_pass"}}
    fix = oneshot_slice.current(spec)
    if not fix.get("resume_slice") or fix.get("revision"):
        return None
    if record.get("status") != "passed" or record.get("ear") or record.get("eye"):
        return None
    ctx = fix_measure_context(spec, plan)
    if ctx["worker"] == "build":
        return _build_fix_approval(spec, fix, plan, record)
    if not ctx["is_measure_fix"] or ctx["needs_owner"]:
        return None
    target = oneshot_slice.find(spec, str(fix.get("slice") or ""))
    approved = next(
        (m for m in reversed(target.get("measures") or [])
         if isinstance(m, dict) and (m.get("owner") or {}).get("approve") is True),
        None,
    )
    if not approved:
        return None
    return {
        **(approved.get("owner") or {}),
        "approve": True,
        "reused_from": {
            "slice": target["id"],
            "head": approved.get("head") or "",
            "n": approved.get("n"),
            "reason": "automated_fix_pass",
        },
    }
