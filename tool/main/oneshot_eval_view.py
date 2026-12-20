"""Read-only evaluation history. The running measurement still owns every transition."""

from common import errorlog

from .oneshot_measurement_evidence import deferred, next_mode, owner_approval
from .oneshot_profile import ledger


def evaluation_spend(o):
    spend = ledger(o.get("spend"))
    total = 0.0
    for run in o.get("measures") or []:
        for kind in ("eye", "ear"):
            # An episode's eye is also copied to the run with its episode id.
            reports = [e[kind] for e in run.get("episodes") or [] if e.get(kind)]
            if not reports and run.get(kind):
                reports.append(run[kind])
            total += sum(r["usd"] for r in reports if type(r.get("usd")) in (int, float))
    # CLI judges also use the turn ledger. Only their reported dollars overlap the two columns.
    return {"eval_usd": round(total, 6), "unknown_calls": spend["unknown"],
            "measured_usd": spend["measured_usd"] - spend.get("watch_usd", 0.0),
            **{k: spend[k] for k in ("estimated_usd", "subscription_calls", "legacy_usd") if k in spend}}


def cut_summary(cut):
    last = (cut.get("episodes") or [{}])[-1]
    safe = errorlog.safe({k: cut.get(k) for k in ("n", "head", "ts", "mode")} | {
        "episode": cut.get("episode") or last.get("id") or cut.get("from"),
        "reason": str(cut.get("reason") or cut.get("why") or ""),
        "error": str(cut.get("error") or last.get("error") or "")})
    return {**safe, "reason": safe["reason"][:400], "error": safe["error"][:400]}


def counts(metrics, results):
    out = {}
    for group in ("metrics", "free", "paid", "owner"):
        members = [m["id"] for m in metrics if group == "metrics" or m["cost_tier"].startswith(group)]
        out[group + "_total"] = len(members)
        out[group + "_passed"] = sum(mid in results for mid in members)
    return out


def approved_heads(runs, approval, episodes):
    heads = {}
    if approval and not approval.get("episodes"):
        heads = {e["id"]: approval["head"] for e in episodes}
    for run in runs:
        for episode in run.get("episodes") or []:
            if decision := episode.get("owner"):
                heads[episode["id"]] = run.get("head") if decision.get("approve") else None
            elif run is approval:
                heads[episode["id"]] = run["head"]
    return heads


def current_status(o, last, running):
    if running:
        if running.get("approval") or (running.get("mode") == "owner" and running.get("cut") and not running.get("ended")):
            return "needs_owner"
        return "running"
    if last.get("status") == "failed" or (last.get("owner") or {}).get("approve") is False:
        return "failed"
    if o.get("stage") == "measure" and not o.get("working"):
        if next_mode(o) == "owner" or last.get("status") == "input":
            return "needs_owner"
        if last.get("status") == "owner" and not last.get("owner") and last.get("head") == o.get("built_head"):
            return "needs_owner"
    return "active"


def active_track(o, last, running, episodes, heads):
    ids = [e["id"] for e in episodes]
    current = (running or {}).get("episode") or o.get("episode_from") or last.get("episode")
    if current in ids:
        return current
    return next((i for i in ids if not heads.get(i)), ids[0])


def tracks(o, plan, running, approval):
    episodes = plan.get("episodes") or []
    if not episodes:
        return []
    runs = o.get("measures") or []
    last = (runs or [{}])[-1]
    heads = approved_heads(runs, approval, episodes)
    passed = {m["id"] for m in last.get("metrics") or [] if m.get("ok")
              and (last.get("mode") != "auto" or not m.get("person"))}
    status = current_status(o, last, running)
    current = active_track(o, last, running, episodes, heads)
    out = []
    for index, episode in enumerate(episodes, 1):
        eid = episode["id"]
        rule = episode.get("evaluation") or {}
        gate = rule.get("gate", "metrics")
        head = heads.get(eid)
        state = "approved" if head else "queued"
        if eid == current and (not head or status != "active"):
            state = status
        metrics = [m for m in plan["metrics"] if m["id"] in episode["metrics"]]
        out.append({"index": index, "id": eid, "what": episode["what"], "minutes": episode["minutes"],
                    "status": state, "approved_head": head, **counts(metrics, passed),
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
                                          "note": errorlog.redact(approval["owner"].get("note", "")),
                                          "stale": approval["head"] != o.get("built_head")},
            "tracks": tracks(o, plan, running, approval),
            "contract_summary": {"cases": len(o.get("cases") or []), "files": len(o.get("contract") or []),
                                 "after_measure": bindings}}
