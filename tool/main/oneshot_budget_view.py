"""Pure slice-independent 7-item cost estimate calculation and approval checks.

Only paid LLM and paid external API calls used for evaluation (`pre_measure` and `episodes`) appear
in the estimate sheet. Coding-agent work and free/self-hosted/local/account-only services are excluded.
Zero imports of `oneshot`, `oneshot_spec`, `oneshot_measure*`, `oneshot_publish`, or `oneshot_build` so
`oneshot_measure`, `oneshot_pre_measure`, `oneshot_publish`, and `oneshot_budget` can all share it
with zero import cycles.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from . import oneshot_eval_view, oneshot_measure_scope, oneshot_measurement_evidence, oneshot_slice

PLAN_FILE = ".wiki/measure.json"
HINT_LABELS = {
    "fewer_calls": "호출 수 줄이기",
    "cheaper_model": "더 싼 모델로 교체",
    "more_free_checks": "무료 검사로 최대한 대체",
    "more_samples": "표본 늘려 정확도 높이기",
}
SAVING_HINTS = frozenset({"fewer_calls", "cheaper_model", "more_free_checks"})
OP_LABELS = {
    ">=": "이상",
    ">": "초과",
    "<=": "이하",
    "<": "미만",
    "==": "일치",
    "=": "일치",
    "!=": "불일치",
}
LOCAL_TARGETS = (
    "local-bin://",
    "local-cli://",
    "http://127.0.0.1",
    "https://127.0.0.1",
    "http://localhost",
    "https://localhost",
    "file://",
    "unix://",
)
SELF_HOSTED_MARKERS = (
    "self-host",
    "selfhost",
    "셀프 호스팅",
    "셀프호스팅",
    "자체 호스팅",
    "docker",
    "127.0.0.1",
    "localhost",
    "로컬 http",
    "로컬 동기화",
    "lan peer",
    "lanpeer",
    "wi-fi",
)
PAID_API_MARKERS = (
    "llm",
    "openai",
    "anthropic",
    "claude",
    "gemini",
    "generativelanguage.googleapis",
    "deepseek",
    "mistral",
    "cohere",
    "perplexity",
    "elevenlabs",
    "embedding",
    "임베딩",
    "completion",
    "유료",
    "paid",
    "과금",
    "billing",
    "토큰",
    "token",
    "tts api",
    "stt api",
    "whisper api",
    "dall-e",
    "imagen",
    "veo",
    "tavily",
    "serpapi",
)
FREE_API_MARKERS = (
    "무료",
    "공개 api",
    "공공",
    "free tier",
    "free api",
    "public api",
    "open api",
    "tracing",
    "트레이스",
    "trace",
    "otel",
    "otlp",
    "telemetry",
    "observability",
)
SAMPLE_RE = re.compile(r"(\d{1,5})\s*(?:건|개|회|samples?|items?)", re.I)
UNIT_PER_SAMPLE_USD = 0.015
UNIT_PER_CALL_USD = 0.25
UNIT_AI_JUDGE_USD = 0.10
TOLERANCE_USD = 0.005


def _load_plan(spec: dict) -> dict | None:
    tree_raw = oneshot_slice.current(spec).get("worktree") or spec.get("worktree") or ""
    if not tree_raw:
        return None
    tree = Path(tree_raw)
    if not tree.is_dir():
        return None
    o = oneshot_slice.reading(spec)
    head = o.get("built_head") or ""
    rev = oneshot_measurement_evidence.plan_revision(spec, head) if head else "HEAD"
    try:
        data = oneshot_measurement_evidence.committed(tree, rev, PLAN_FILE)
        if data is None and (tree / PLAN_FILE).is_file():
            data = (tree / PLAN_FILE).read_bytes()
        if data is None:
            return None
        parsed = oneshot_measurement_evidence.strict(data.decode("utf-8"))
        return parsed if isinstance(parsed, dict) and isinstance(parsed.get("metrics"), list) else None
    except (OSError, ValueError, TypeError, RecursionError):
        return None


def _outside_by_id(spec: dict) -> dict[str, dict]:
    items = ((spec.get("oneshot") or {}).get("design") or {}).get("outside") or []
    return {str(x["id"]): x for x in items if isinstance(x, dict) and x.get("id")}


def _outside_blob(entry: dict) -> str:
    parts = [str(entry.get("target") or ""), str(entry.get("does") or "")]
    for need in entry.get("needs") or []:
        if isinstance(need, dict):
            parts.extend((str(need.get("what") or ""), str(need.get("env") or "")))
    return " ".join(parts).lower()


def _call_is_paid(entry: dict | None) -> bool:
    if entry is None:
        return True
    if not (entry.get("target") or entry.get("does") or entry.get("needs")):
        return True
    target = str(entry.get("target") or "").strip().lower()
    if target.startswith(LOCAL_TARGETS):
        return False
    blob = _outside_blob(entry)
    if any(k in blob for k in SELF_HOSTED_MARKERS):
        return False
    if any(k in blob for k in PAID_API_MARKERS):
        return True
    has_secret = any(isinstance(n, dict) and n.get("kind") == "secret" for n in entry.get("needs") or [])
    if not has_secret:
        return False
    return not any(k in blob for k in FREE_API_MARKERS)


def _metric_paid_calls(spec: dict, m: dict) -> list[str]:
    if m.get("cost_tier") in ("free_deterministic", "free_local", "owner") or m.get("person"):
        return []
    outside = _outside_by_id(spec)
    return [str(c) for c in m.get("calls") or [] if _call_is_paid(outside.get(str(c)))]


def _metric_is_paid(spec: dict, m: dict) -> bool:
    if m.get("cost_tier") in ("free_deterministic", "free_local", "owner") or m.get("person"):
        return False
    if m.get("calls"):
        return bool(_metric_paid_calls(spec, m))
    return m.get("cost_tier") == "paid_external"


def _pre_is_paid(spec: dict, entry: dict) -> bool:
    if entry.get("estimated_usd") is not None:
        return float(entry["estimated_usd"]) > 0
    outside = _outside_by_id(spec)
    calls = [str(c) for c in entry.get("calls") or []]
    if calls:
        return any(_call_is_paid(outside.get(c)) for c in calls)
    envs = " ".join(str(e) for e in entry.get("env") or []).lower()
    return any(k in envs for k in PAID_API_MARKERS) or bool(entry.get("models"))


def _metric_cost_tier(spec: dict, m: dict) -> str:
    if m.get("cost_tier") in ("free_deterministic", "free_local", "owner") or m.get("person"):
        return str(m.get("cost_tier") or "owner")
    if m.get("calls"):
        return "paid_external" if _metric_paid_calls(spec, m) else "free_external"
    return str(m.get("cost_tier") or "free_deterministic")


def _effective_evaluation(o: dict, plan: dict, ep: dict) -> dict | None:
    watch_eps = set((plan.get("watch") or {}).get("episodes") or [])
    if "evaluation" not in ep and ep.get("id") not in watch_eps:
        return None
    rule = ep.get("evaluation") or {}
    target = str(rule.get("target") or ("video" if ep.get("id") in watch_eps else "metrics"))
    gate = str(rule.get("gate") or ("metrics" if target == "metrics" else "ai"))
    policy = str(o.get("ai_eval") or "auto")
    ai_skipped = bool(rule.get("ai_skipped"))
    if gate in ("ai", "ai_owner") and (policy == "off" or (policy == "auto" and target == "text")):
        gate = "owner" if gate == "ai_owner" else "metrics"
        ai_skipped = True
    return {
        "target": target,
        "gate": gate,
        "criteria": [str(c).strip() for c in rule.get("criteria") or [] if str(c).strip()],
        "min_score": None if ai_skipped else rule.get("min_score"),
        "ai_skipped": ai_skipped,
    }


def _has_active_ai_eval(o: dict, plan: dict, episode: dict) -> bool:
    rule = _effective_evaluation(o, plan, episode)
    return bool(rule and rule["gate"] in ("ai", "ai_owner") and not rule["ai_skipped"])


def _canonical_metric(spec: dict, m: dict) -> dict:
    return {
        "id": m["id"],
        "what": " ".join(str(m.get("what") or "").split()),
        "unit": str(m.get("unit") or ""),
        "requirements": list(m.get("requirements") or []),
        "calls": list(m.get("calls") or []),
        "cost_tier": _metric_cost_tier(spec, m),
        "pass": m.get("pass"),
        "person": bool(m.get("person", False)),
    }


def _is_paid_episode(spec: dict, o: dict, plan: dict, episode: dict, metrics_by_id: dict[str, dict]) -> bool:
    ai_active = _has_active_ai_eval(o, plan, episode)
    if episode.get("estimated_usd") is not None and float(episode["estimated_usd"]) == 0:
        return ai_active
    if ai_active:
        return True
    return any(_metric_is_paid(spec, metrics_by_id[mid]) for mid in episode.get("metrics") or [] if mid in metrics_by_id)


def _norm_usd(value) -> float | None:
    return round(float(value), 4) if value is not None else None


def _norm_pre_fp(e: dict) -> dict:
    models = e.get("models")
    return {
        "id": e.get("id"),
        "what": str(e.get("what") or "").strip(),
        "calls": list(e.get("calls") or []),
        "requirements": list(e.get("requirements") or []),
        "estimated_usd": _norm_usd(e.get("estimated_usd")),
        "estimated_calls": e.get("estimated_calls"),
        "models": list(models) if models is not None else None,
    }


def _norm_ep_fp(spec: dict, o: dict, plan: dict, ep: dict, metrics_by_id: dict[str, dict]) -> dict:
    models = ep.get("models")
    return {
        "id": ep["id"],
        "what": " ".join(str(ep.get("what") or "").split()),
        "evaluation": _effective_evaluation(o, plan, ep),
        "metrics": [_canonical_metric(spec, metrics_by_id[mid]) for mid in ep.get("metrics") or [] if mid in metrics_by_id],
        "estimated_usd": _norm_usd(ep.get("estimated_usd")),
        "estimated_calls": ep.get("estimated_calls"),
        "models": list(models) if models is not None else None,
    }


def _fingerprint_payload(spec: dict, plan: dict) -> dict:
    o = oneshot_slice.reading(spec)
    metrics_by_id = {m["id"]: m for m in plan.get("metrics") or [] if isinstance(m, dict) and m.get("id")}
    pre = [_norm_pre_fp(e) for e in oneshot_measurement_evidence.slice_pre_measures(spec, plan) if _pre_is_paid(spec, e)]
    eps = [
        _norm_ep_fp(spec, o, plan, ep, metrics_by_id)
        for ep in oneshot_measure_scope.slice_episodes(spec, plan)
        if _is_paid_episode(spec, o, plan, ep, metrics_by_id)
    ]
    return {"pre_measure": pre, "episodes": eps}


def plan_fingerprint(spec: dict, plan: dict) -> str:
    """Stable hash of evaluation metrics, criteria, and paid calls — ignores unrelated code edits."""
    blob = json.dumps(_fingerprint_payload(spec, plan), sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()[:16]


def _estimate_pre(entry: dict) -> tuple[float, int, bool]:
    if entry.get("estimated_usd") is not None:
        return round(float(entry["estimated_usd"]), 2), int(entry.get("estimated_calls") or 0), False
    calls = entry.get("estimated_calls")
    if calls is None:
        m = SAMPLE_RE.search(str(entry.get("what") or ""))
        calls = int(m.group(1)) if m else max(1, len(entry.get("calls") or []))
    est = calls * UNIT_PER_SAMPLE_USD if calls >= 10 else max(1, len(entry.get("calls") or [])) * UNIT_PER_CALL_USD
    return round(est, 2), int(calls), True


def _estimate_episode(spec: dict, o: dict, plan: dict, episode: dict, metrics: list[dict]) -> tuple[float, int, bool]:
    if episode.get("estimated_usd") is not None:
        return round(float(episode["estimated_usd"]), 2), int(episode.get("estimated_calls") or 0), False
    paid_calls = {c for m in metrics for c in _metric_paid_calls(spec, m)}
    has_ai = _has_active_ai_eval(o, plan, episode)
    est_calls = episode.get("estimated_calls") or max(1, len(paid_calls) + (1 if has_ai else 0))
    est = round(len(paid_calls) * UNIT_PER_CALL_USD + (UNIT_AI_JUDGE_USD if has_ai else 0.0), 2)
    return max(0.05, est), int(est_calls), True


def _pre_spent(o: dict, entry_id: str, unit_est: float) -> float:
    total = 0.0
    for run in o.get("pre_measures") or []:
        if run.get("id") != entry_id or run.get("status") == "running":
            continue
        usd = run.get("usd")
        total += float(usd) if isinstance(usd, (int, float)) and not isinstance(usd, bool) else unit_est
    return round(total, 4)


def _episode_spent(o: dict, episode_id: str) -> float:
    total = 0.0
    for key in ("measures", "cut_measures"):
        for run in o.get(key) or []:
            ep = next((e for e in run.get("episodes") or [] if e.get("id") == episode_id), None)
            if not ep:
                continue
            total += sum(i.get("direct_usd", 0) for i in ep.get("inspections") or [])
            for kind in ("eye", "ear"):
                if rep := ep.get(kind):
                    total += oneshot_eval_view.direct_cost(rep)
    return round(total, 4)


def _format_criterion(metric: dict) -> str:
    p = metric.get("pass") or {}
    op = OP_LABELS.get(str(p.get("op") or ""), str(p.get("op") or ""))
    val = p.get("value")
    unit = metric.get("unit") or ""
    target = "통과(참)" if val is True else "실패 아님" if val is False else f"{val}{unit} {op}".strip()
    return f"{metric.get('what') or metric.get('id')}: {target}"


def _call_target_name(outside: dict[str, dict], cid: str) -> str:
    return str((outside.get(cid) or {}).get("target") or cid)


def _entry_model_names(outside: dict[str, dict], entry: dict) -> list[str]:
    raw_calls = [str(c) for c in entry.get("calls") or []]
    paid = [c for c in raw_calls if _call_is_paid(outside.get(c))] or raw_calls
    return [_call_target_name(outside, c) for c in paid] + [str(e) for e in entry.get("env") or []]


def _models_for(spec: dict, entry: dict | None, metrics: list[dict] | None = None) -> list[str]:
    if entry and entry.get("models"):
        return list(entry["models"])
    outside = _outside_by_id(spec)
    names = _entry_model_names(outside, entry) if entry is not None else []
    for m in metrics or ():
        names.extend(_call_target_name(outside, c) for c in _metric_paid_calls(spec, m))
    return list(dict.fromkeys(n for n in names if n)) or ["외부 유료 모델/API"]


def _pre_guide(spec: dict, entry: dict, est_usd: float, est_calls: int, is_est: bool) -> dict:
    reqs = ", ".join(entry.get("requirements") or []) or "품질 확인"
    est_tag = " (추정치)" if is_est else ""
    return {
        "why": entry.get("why") or f"무료 자동 테스트로는 확인하기 어려운 요구({reqs})를 실제 AI 평가로 검증합니다.",
        "what": entry.get("what") or entry["id"],
        "models": _models_for(spec, entry),
        "usage": f"예상 호출 {est_calls}건 · 약 {entry.get('minutes', 0)}분 · 예상 ${est_usd:.2f}{est_tag}",
        "criteria": f"산출물 {len(entry.get('artifacts') or [])}종을 생성하고 모든 필수 지표가 기준을 통과해야 합니다.",
        "positive": entry.get("positive") or "모든 필수 산출물이 정상 생성되고 평가 지표가 합격 기준을 충족하면 통과합니다.",
        "negative": entry.get("negative") or "산출물 누락·오류, 품질 기준 미달, 비용 대비 반복 실패가 발생하면 수정이 필요합니다.",
    }


def _episode_guide(
    spec: dict, o: dict, plan: dict, ep: dict, metrics: list[dict], est_usd: float, est_calls: int, is_est: bool,
) -> dict:
    rule = _effective_evaluation(o, plan, ep) or {}
    crit_lines = [_format_criterion(m) for m in metrics]
    if rule.get("min_score"):
        crit_lines.append(f"AI 평가 항목별 최소 {rule['min_score']}점 이상")
    crit_lines.extend(str(c) for c in rule.get("criteria") or [])
    est_tag = " (추정치)" if is_est else ""
    return {
        "why": ep.get("why") or "실제 외부 유료 모델·API 응답을 확인해야 품질과 동작을 검증할 수 있는 에피소드입니다.",
        "what": ep.get("what") or ep["id"],
        "models": _models_for(spec, None, metrics),
        "usage": f"예상 호출 약 {est_calls}회 · 무응답 제한 {ep.get('minutes', 0)}분 · 예상 ${est_usd:.2f}{est_tag}",
        "criteria": " / ".join(crit_lines) if crit_lines else "에피소드 실행 및 모든 연결 지표 통과",
        "positive": ep.get("positive") or "모든 지표가 통과하고 AI/사용자 기준을 충족하면 다음 단계로 진행합니다.",
        "negative": ep.get("negative") or "기준 점수 미달, 외부 API 오류 반복, 예상보다 빠른 예산 소진이 나타나면 조정합니다.",
    }


def _pre_cat(spec: dict, o: dict, entry: dict) -> dict:
    est_usd, est_calls, is_est = _estimate_pre(entry)
    return {
        "id": f"pre_measure:{entry['id']}",
        "kind": "pre_measure",
        "label": f"사전 평가 · {entry['id']}",
        "summary": entry.get("what") or entry["id"],
        "estimated_usd": est_usd,
        "spent_usd": _pre_spent(o, entry["id"], est_usd),
        "estimated": is_est,
        "estimated_calls": est_calls,
        "models": _models_for(spec, entry),
        "guide": _pre_guide(spec, entry, est_usd, est_calls, is_est),
    }


def _episode_cat(spec: dict, o: dict, plan: dict, ep: dict, ep_metrics: list[dict]) -> dict:
    est_usd, est_calls, is_est = _estimate_episode(spec, o, plan, ep, ep_metrics)
    return {
        "id": f"episode:{ep['id']}",
        "kind": "episode",
        "label": f"실측 에피소드 · {ep['id']}",
        "summary": ep.get("what") or ep["id"],
        "estimated_usd": est_usd,
        "spent_usd": _episode_spent(o, ep["id"]),
        "estimated": is_est,
        "estimated_calls": est_calls,
        "models": _models_for(spec, None, ep_metrics),
        "guide": _episode_guide(spec, o, plan, ep, ep_metrics, est_usd, est_calls, is_est),
    }


def _categories(spec: dict, plan: dict) -> list[dict]:
    o = oneshot_slice.reading(spec)
    cats = [
        _pre_cat(spec, o, entry)
        for entry in oneshot_measurement_evidence.slice_pre_measures(spec, plan)
        if _pre_is_paid(spec, entry)
    ]
    metrics_by_id = {m["id"]: m for m in plan.get("metrics") or [] if isinstance(m, dict) and m.get("id")}
    for ep in oneshot_measure_scope.slice_episodes(spec, plan):
        if _is_paid_episode(spec, o, plan, ep, metrics_by_id):
            ep_metrics = [metrics_by_id[mid] for mid in ep.get("metrics") or [] if mid in metrics_by_id]
            cats.append(_episode_cat(spec, o, plan, ep, ep_metrics))
    return cats


def _empty_guide() -> dict:
    msg = "유료 LLM·외부 유료 API 호출이 없어 무료 검사로만 진행됩니다."
    return {
        "why": msg,
        "what": "별도 유료 평가 항목 없음",
        "models": [],
        "usage": "예상 $0.00 (유료 호출 없음)",
        "criteria": "무료 자동 테스트와 로컬 검증으로 확인합니다.",
        "positive": "모든 무료 검증을 통과하면 다음 단계로 진행합니다.",
        "negative": "실패 시 코드를 수정하고 무료 검증을 다시 실행합니다.",
    }


def _overall_guide(categories: list[dict], total_est: float) -> dict:
    if not categories:
        return _empty_guide()
    models = list(dict.fromkeys(m for c in categories for m in c["models"]))
    return {
        "why": " / ".join(dict.fromkeys(c["guide"]["why"] for c in categories))[:500],
        "what": " / ".join(dict.fromkeys(c["guide"]["what"] for c in categories))[:500],
        "models": models,
        "usage": f"총 예상 ${total_est:.2f} (추정치 포함) · 항목 {len(categories)}개",
        "criteria": " / ".join(dict.fromkeys(c["guide"]["criteria"] for c in categories))[:500],
        "positive": " / ".join(dict.fromkeys(c["guide"]["positive"] for c in categories))[:400],
        "negative": " / ".join(dict.fromkeys(c["guide"]["negative"] for c in categories))[:400],
    }


def _cat_passed_for_head(o: dict, cat: dict) -> bool:
    head = o.get("built_head") or ""
    if not head:
        return False
    if cat["kind"] == "pre_measure":
        eid = cat["id"].removeprefix("pre_measure:")
        return (oneshot_measurement_evidence.pre_latest(o, head).get(eid) or {}).get("status") == "passed"
    if cat["kind"] == "episode":
        eid = cat["id"].removeprefix("episode:")
        last = next((m for m in reversed(o.get("measures") or []) if m.get("head") == head), None)
        return bool(last and any(e.get("id") == eid and e.get("ok") for e in last.get("episodes") or []))
    return False


def _cat_exhausted(o: dict, cat: dict, app_budgets: dict, *, target_category: str | None = None) -> bool:
    cap = float(app_budgets.get(cat["id"]) or 0)
    if cap <= 0:
        return False
    if cat["spent_usd"] > cap + TOLERANCE_USD:
        return True
    if cat["spent_usd"] >= cap - TOLERANCE_USD:
        return cat["id"] == target_category or not _cat_passed_for_head(o, cat)
    return False


def _is_exhausted(
    o: dict, approved: dict, categories: list[dict], spent_total: float, target_category: str | None,
) -> bool:
    app_total = float(approved.get("total_usd") or 0)
    app_budgets = approved.get("budgets") or {}
    total_over = app_total > 0 and (
        spent_total > app_total + TOLERANCE_USD
        or (bool(target_category) and spent_total >= app_total - TOLERANCE_USD)
    )
    return total_over or any(_cat_exhausted(o, c, app_budgets, target_category=target_category) for c in categories)


def _effective_approved(spec: dict, saved: dict, fp: str, categories: list[dict]) -> dict | None:
    approved = saved.get("approved")
    if approved and approved.get("plan_fingerprint") == fp:
        return approved
    s = oneshot_slice.current(spec)
    if s.get("resume_slice"):
        paused = oneshot_slice.find(spec, str(s["resume_slice"]))
        p_app = (paused.get("budget") or {}).get("approved") or {}
        if p_app:
            p_budgets = p_app.get("budgets") or {}
            if p_app.get("plan_fingerprint") == fp or (
                categories and p_app.get("total_usd") and all(c["id"] in p_budgets for c in categories)
            ):
                return {**p_app, "plan_fingerprint": fp}
    return approved


def _status_of(
    o: dict, saved: dict, categories: list[dict], fp: str, *, target_category: str | None = None,
    approved_override: dict | None = None,
) -> tuple[str, bool, str, float, float]:
    spent_total = round(sum(c["spent_usd"] for c in categories), 4)
    est_total = round(sum(c["estimated_usd"] for c in categories), 2)
    if o.get("working") and (saved.get("redesign") or {}).get("status") == "running":
        return "redesigning", False, "", est_total, spent_total
    if not categories:
        return "free_only", False, "", 0.0, 0.0
    approved = (saved.get("approved") if approved_override is None else approved_override) or {}
    if not approved or approved.get("plan_fingerprint") != fp:
        return "needs_approval", True, "new_plan", est_total, spent_total
    if _is_exhausted(o, approved, categories, spent_total, target_category):
        return "budget_exhausted", True, "budget_exhausted", est_total, spent_total
    return "approved", False, "", est_total, spent_total


def build_view(spec: dict, plan: dict | None = None, *, target_category: str | None = None) -> dict | None:
    """Build the always-accessible `BudgetView` dict for the active lane, or `None` if no plan exists."""
    if not spec.get("oneshot"):
        return None
    if plan is None:
        plan = _load_plan(spec)
    if not plan:
        return None
    cats = _categories(spec, plan)
    fp = plan_fingerprint(spec, plan)
    o = oneshot_slice.reading(spec)
    saved = o.get("budget") or {}
    approved = _effective_approved(spec, saved, fp, cats)
    status, needs_approval, trigger, est_total, spent_total = _status_of(
        o, saved, cats, fp, target_category=target_category, approved_override=approved or {},
    )
    approved_budgets = (approved or {}).get("budgets") or {}
    same_fp = bool(approved and approved.get("plan_fingerprint") == fp)
    rows = [{**c, "approved_usd": approved_budgets.get(c["id"]) if same_fp else None} for c in cats]
    return {
        "slice": o.get("active_slice") or "",
        "plan_fingerprint": fp,
        "status": status,
        "needs_approval": needs_approval,
        "trigger": trigger,
        "has_paid_eval": bool(cats),
        "estimated_total_usd": est_total,
        "approved_total_usd": approved.get("total_usd") if same_fp and cats else None,
        "spent_total_usd": spent_total,
        "categories": rows,
        "guide": _overall_guide(cats, est_total),
        "hints": [{"id": k, "label": v} for k, v in HINT_LABELS.items()],
        "redesign": saved.get("redesign"),
    }


def problem(spec: dict, plan: dict | None, *, category_id: str | None = None) -> str:
    """Return a plain-Korean blocking reason when paid evaluation needs approval, else empty."""
    bv = build_view(spec, plan, target_category=category_id)
    if not bv or not bv["needs_approval"]:
        return ""
    if bv["trigger"] == "budget_exhausted":
        return (
            f"승인된 예상 비용(${float(bv['approved_total_usd'] or 0):.2f})을 모두 사용했습니다 — "
            "견적서에서 예산을 조정하고 [이대로 적용]을 눌러 주세요."
        )
    return "새 평가 계획의 예상 비용 견적서 승인이 필요합니다 — 견적서를 확인하고 [이대로 적용]을 눌러 주세요."
