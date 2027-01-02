"""Read-only evaluation history. The running measurement still owns every transition."""

from pathlib import Path

from common import errorlog

from . import oneshot_exclusions as exclusions
from .oneshot_measurement_evidence import deferred, next_mode, owner_approval
from .oneshot_profile import ledger

# Status polls use the keys published by the smoke worker for this store without launching Git.
SMOKE_KEYS: dict[Path, tuple] = {}
SMOKE_DONE = ".smoke-done"   # written last so a stage cut halfway is never reused


def direct_cost(report):
    # Older eyes saved the configured model, ears the bare Gemini model or a Codex id.
    source = report.get("usd_source")
    if source is None:
        model = report.get("model") or ""
        if model and not model.startswith(("gemini:", "gemini-")):
            return 0
        if report.get("backend") in ("frame_sequence", "frames_audio"):
            return 0
    elif source != "direct":
        return 0
    return report["usd"] if type(report.get("usd")) in (int, float) else 0


def direct_spend(run):
    episodes = run.get("episodes") or []
    total = sum(i.get("direct_usd", 0) for e in episodes for i in e.get("inspections") or [])
    for kind in ("eye", "ear"):
        # Episode verdicts can also appear as a copy at the top of the run.
        reports = [e[kind] for e in episodes if e.get(kind)]
        total += sum(direct_cost(r) for r in reports) if reports else direct_cost(run.get(kind) or {})
    return total


def evaluation_spend(o):
    spend = ledger(o.get("spend"))
    # The ledger includes every CLI judge, even a failed inspection without a report.
    watch = spend.get("watch_usd", 0.0)
    direct = sum(direct_spend(run) for key in ("measures", "cut_measures") for run in o.get(key) or [])
    return {"eval_usd": round(watch + direct, 6), "unknown_calls": spend["unknown"],
            "measured_usd": max(0.0, round(spend["measured_usd"] - watch, 6)),
            **{k: spend[k] for k in ("estimated_usd", "subscription_calls", "legacy_usd") if k in spend}}


def cut_summary(cut):
    last = (cut.get("episodes") or [{}])[-1]
    safe = errorlog.safe({k: cut.get(k) for k in ("n", "head", "ts", "mode")} | {
        "episode": cut.get("episode") or last.get("id") or cut.get("from"),
        "reason": str(cut.get("reason") or cut.get("why") or ""),
        "error": str(cut.get("error") or last.get("error") or "")})
    return {**safe, "reason": safe["reason"][:400], "error": safe["error"][:400]}


def counts(metrics, run):
    results = {m["id"] for m in run.get("metrics") or [] if m.get("ok")
               and (run.get("mode") != "auto" or not m.get("person"))}
    out = {}
    for group in ("metrics", "free", "paid", "owner"):
        members = [m["id"] for m in metrics if group == "metrics" or m["cost_tier"].startswith(group)]
        out[group + "_total"] = len(members)
        out[group + "_passed"] = sum(mid in results for mid in members)
    return out


def approved_heads(runs, episodes):
    heads = {}
    for run in runs:
        for episode in run.get("episodes") or []:
            if decision := episode.get("owner"):
                heads[episode["id"]] = run.get("head") if decision.get("approve") else None
        if decision := run.get("owner"):
            for episode in run.get("episodes") or episodes:
                heads[episode["id"]] = run.get("head") if decision.get("approve") else None
    return heads


def current_status(o, last, running):
    if running:
        if running.get("approval") or (running.get("mode") == "owner" and running.get("cut") and not running.get("ended")):
            return "needs_owner"
        return "running"
    if o.get("working") == "measure":
        return "running"
    if last.get("status") == "stale":
        return "stale"
    if o.get("stopped") and last.get("status") != "input":
        return "stopped"
    if last.get("status") == "failed" or (last.get("owner") or {}).get("approve") is False:
        return "failed"
    if o.get("working") in ("tests", "build"):
        return "running"
    if o.get("stage") == "measure":
        if next_mode(o) == "owner" or last.get("status") == "input":
            return "needs_owner"
        if last.get("status") == "owner" and not last.get("owner") and last.get("head") == o.get("built_head"):
            return "needs_owner"
    return "ready"


def active_track(o, last, running, episodes, heads):
    ids = [e["id"] for e in episodes]
    current = (running or {}).get("episode") or exclusions.episode(o) or last.get("episode")
    if current in ids:
        return current
    if not running and o.get("working") not in ("measure", "build", "tests") and (
            last.get("status") in ("passed", "owner") or last.get("owner")):
        measured = {e["id"] for e in last.get("episodes") or []}
        if measured:
            ids = [i for i in ids if i in measured]
    return next((i for i in ids if not heads.get(i)), ids[0] if ids else None)


def tracks(o, plan, running):
    episodes = plan.get("episodes") or []
    if not episodes:
        return []
    runs = [r for r in o.get("measures") or [] if exclusions.current(o, r)]
    last = (runs or [{}])[-1]
    heads = approved_heads(runs, episodes)
    latest = {e["id"]: run for run in runs for e in run.get("episodes") or []}
    if len(episodes) == 1 and not last.get("episodes"):
        latest[episodes[0]["id"]] = last
    status = current_status(o, last, running)
    current = active_track(o, last, running, episodes, heads)
    out = []
    for index, episode in enumerate(episodes, 1):
        eid = episode["id"]
        rule = episode.get("evaluation") or {}
        gate = rule.get("gate", "metrics")
        head = heads.get(eid)
        state = "approved" if head else "queued"
        if eid == current and (not head or status != "ready"):
            state = status
        metrics = [m for m in plan["metrics"] if m["id"] in episode["metrics"]]
        out.append({"index": index, "id": eid, "what": episode["what"], "minutes": episode["minutes"],
                    "status": state, "approved_head": head, **counts(metrics, latest.get(eid, {})),
                    "evaluation_target": rule.get("target", "metrics"), "evaluation_gate": gate,
                    "owner_gate_summary": {"owner": "직접 확인 후 승인", "ai_owner": "AI 평가 후 직접 승인"}.get(
                        gate, "전체 자동 실측 통과 후 확인")})
    return out


def evaluation_view(o, plan, running):
    approval = owner_approval(o)
    bindings = {}
    for (_, case, _), eid in deferred(o).items():
        bindings.setdefault(eid, []).append(case)
    return {"eval_spend": evaluation_spend(o), "cut_measures": [cut_summary(c) for c in o.get("cut_measures") or []],
            "owner_approval": approval and {"n": approval.get("n"), "head": approval["head"],
                                          "ts": approval["owner"].get("ts", approval.get("ts")),
                                          "note": errorlog.redact(approval["owner"].get("note") or ""),
                                          "stale": approval["head"] != o.get("built_head")},
            "tracks": tracks(o, plan, running),
            "contract_summary": {"cases": len(o.get("cases") or []), "files": len(o.get("contract") or []),
                                 "after_measure": bindings}}
