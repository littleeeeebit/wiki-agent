"""Tests for slice-independent 7-item cost estimate sheet, per-category budgets, single `[이대로 적용]`
endpoint, 2-trigger re-approval (`new_plan`, `budget_exhausted`), and launch enforcement."""

import json

from fastapi import HTTPException
import pytest

from main import (
    oneshot_budget as budget,
    oneshot_measure,
    oneshot_measure_plan,
    oneshot_pre_measure,
    oneshot_publish,
    oneshot_slice,
    oneshot_spec,
    specs,
)
from oneshot_fixtures import spec, write
from test_main import client as _client, no_machine_settings  # noqa: F401
from test_oneshot_fix_rescue import commit, project  # noqa: F401
from test_oneshot_slice import slice_checkout, sliced  # noqa: F401

REPO = "budget"


def _paid_plan(*, threshold=0.8, pre_usd=2.25, pre_calls=150, include_pre=True, include_paid_ep=True):
    metrics = [
        {"id": "local_ok", "what": "로컬 검증 통과", "unit": "", "requirements": ["R2"], "calls": [],
         "cost_tier": "free_local", "pass": {"op": "==", "value": True}},
        {"id": "portal_ok", "what": "계정 포털 접속", "unit": "", "requirements": ["R1"], "calls": ["X5"],
         "pass": {"op": "==", "value": True}},
        {"id": "sync_ok", "what": "로컬 Wi-Fi 동기화", "unit": "", "requirements": ["R1"], "calls": ["X6"],
         "pass": {"op": "==", "value": True}},
        {"id": "trace_ok", "what": "셀프 호스팅 트레이스 기록", "unit": "", "requirements": ["R1"], "calls": ["X8"],
         "pass": {"op": "==", "value": True}},
    ]
    episodes = [
        {"id": "local_ep", "what": "로컬 GPU 실행", "metrics": ["local_ok"], "minutes": 5},
        {"id": "portal_ep", "what": "계정 포털 및 로컬 동기화", "metrics": ["portal_ok", "sync_ok"], "minutes": 5},
        {"id": "tracing_ep", "what": "Docker 셀프 호스팅 트레이스", "metrics": ["trace_ok"], "minutes": 5},
    ]
    if include_paid_ep:
        metrics.append({
            "id": "llm_score", "what": "추천 품질 점수", "unit": "점", "requirements": ["R1"], "calls": ["X1", "X2"],
            "pass": {"op": ">=", "value": threshold},
        })
        episodes.append({
            "id": "paid_ep", "what": "외부 LLM 품질 평가", "metrics": ["llm_score"], "minutes": 5,
            "estimated_calls": 10,
            "why": "무료 테스트로 문장 품질을 재기 어렵습니다.",
            "positive": "추천 점수가 기준 이상이면 통과합니다.",
            "negative": "기준 미달이나 반복 오류가 나오면 수정합니다.",
        })
    plan = {
        "inputs": [],
        "during": [],
        "metrics": metrics,
        "episodes": episodes,
        "excluded_calls": [],
        "smoke": {"stages": []},
    }
    if include_pre:
        plan["pre_measure"] = [{
            "id": "rag-evaluation",
            "what": f"골든 질의 {pre_calls}건 검색·추천 품질 평가",
            "command": "python score.py {out}",
            "env": ["OPENAI_API_KEY"],
            "calls": ["X10"],
            "requirements": ["R29"],
            "minutes": 15,
            "estimated_usd": pre_usd,
            "estimated_calls": pre_calls,
            "models": ["gpt-4o-mini"],
            "why": "실제 검색·생성 품질은 유료 골든셋 평가가 필요합니다.",
            "positive": "검색 순위와 정답 근거 점수가 모두 기준 이상입니다.",
            "negative": "점수 미달이나 환각 응답이 늘어나면 개선이 필요합니다.",
            "artifacts": [{"id": "rep", "path": "report.json", "kind": "json", "required": True}],
        }]
    return plan


def _setup_budget_world(ns, plan, *, active="S3", pre_req="R29", s3_reqs=("R1", "R29")):
    tree = ns.tree
    write(tree, ".wiki/measure.json", json.dumps(plan, ensure_ascii=False))
    head = commit(tree, "Commit measure plan")
    original = spec()
    original["requirements"] = [
        {"id": "R1", "text": "외부 LLM 추천"},
        {"id": "R2", "text": "로컬 실행"},
        {"id": pre_req, "text": "골든셋 품질"},
    ]
    original["oneshot"]["design"]["outside"] = [
        {"id": "X1", "target": "Gemini API", "does": "paid LLM completion", "failure": "stop", "depends_on": ["R1"],
         "needs": [{"id": "N1", "kind": "secret", "env": "GEMINI_API_KEY", "what": "Gemini API 키"}]},
        {"id": "X2", "target": "PublicCatalogApi", "does": "무료 API 중계 서버로 공개 카탈로그 조회",
         "failure": "stop", "depends_on": ["R1"],
         "needs": [{"id": "N2", "kind": "secret", "env": "PUBLIC_CATALOG_KEY", "what": "공개 API 키"}]},
        {"id": "X5", "target": "MunicipalPortal", "does": "사용자 계정으로 도서관 포털 조회",
         "failure": "stop", "depends_on": ["R1"],
         "needs": [{"id": "N5", "kind": "account", "what": "도서관 회원 계정"}]},
        {"id": "X6", "target": "LanPeerSync", "does": "같은 Wi-Fi 로컬 HTTP 동기화",
         "failure": "stop", "depends_on": ["R1"], "needs": []},
        {"id": "X8", "target": "SelfHostedTracing", "does": "Docker에서 셀프 호스팅 중인 OTLP 트레이스 서버",
         "failure": "stop", "depends_on": ["R1"],
         "needs": [{"id": "N6", "kind": "secret", "env": "TRACE_PUBLIC_KEY", "what": "셀프 호스팅 트레이스 공개 키"},
                   {"id": "N7", "kind": "secret", "env": "TRACE_SECRET_KEY", "what": "셀프 호스팅 트레이스 비밀 키"}]},
        {"id": "X10", "target": "OpenAI RAG Eval", "does": "OpenAI API evaluation", "failure": "stop", "depends_on": [pre_req],
         "needs": [{"id": "N10", "kind": "secret", "env": "OPENAI_API_KEY", "what": "OpenAI API 키"}]},
    ]
    original["oneshot"]["design"]["modules"] = [
        {"id": "M1", "name": "Recommender", "contract": "recommend()", "does": "llm", "stores": "",
         "inputs": {}, "outputs": {}, "errors": [], "state": "", "depends_on": ["R1"], "calls": ["X1"]},
        {"id": "M2", "name": "LocalGpu", "contract": "render()", "does": "gpu", "stores": "",
         "inputs": {}, "outputs": {}, "errors": [], "state": "", "depends_on": ["R2"], "calls": []},
    ]
    original["oneshot"].update(
        stage="slices",
        active_slice=active,
        slices=[
            {
                "id": "S3", "title": "LLM Eval", "modules": ["M1"], "requirements": list(s3_reqs),
                "depends_on": [], "status": "active" if active == "S3" else "merged",
                "stage": "measure" if active == "S3" else "merged",
                "head": head, "slice_base": ns.base, "base": ns.base, "worktree": str(tree),
                "contract": [], "cases": [], "measures": [], "reviews": [], "pre_measures": [],
                "verify": {"smoke": [], "measure": ["R1"]},
                **({"merge": {"commit": head, "base": "main", "at": 100.0, "how": "human"}} if active != "S3" else {}),
            },
            {
                "id": "S4", "title": "Local Only", "modules": ["M2"], "requirements": ["R2"],
                "depends_on": ["S3"], "status": "active" if active == "S4" else "queued",
                "stage": "measure" if active == "S4" else "",
                "head": head, "slice_base": head, "base": head, "worktree": str(tree),
                "contract": [], "cases": [], "measures": [], "reviews": [], "pre_measures": [],
                "verify": {"smoke": [], "measure": ["R2"]},
            },
        ],
    )
    specs.save(original)
    return tree, head


def test_seven_item_guide_and_free_only_slice_isolation(project, monkeypatch):  # noqa: F811
    plan = _paid_plan()
    _setup_budget_world(project, plan, active="S3")
    with oneshot_slice.at("S3"):
        bv = budget.build_view(oneshot_spec.spec_of(REPO), plan)
        assert bv is not None and bv["has_paid_eval"] is True
        assert bv["needs_approval"] is True and bv["trigger"] == "new_plan"
        cat_ids = [c["id"] for c in bv["categories"]]
        assert "agent" not in cat_ids  # coding-agent cost must never appear
        assert "pre_measure:rag-evaluation" in cat_ids
        assert "episode:paid_ep" in cat_ids
        assert "episode:local_ep" not in cat_ids  # free local episode hidden
        assert "episode:portal_ep" not in cat_ids  # account-only portal & LAN sync hidden
        assert "episode:tracing_ep" not in cat_ids  # self-hosted Docker tracing hidden
        paid_ep = next(c for c in bv["categories"] if c["id"] == "episode:paid_ep")
        assert paid_ep["models"] == ["Gemini API"]  # free public catalog API excluded
        for key in ("why", "what", "models", "usage", "criteria", "positive", "negative"):
            assert bv["guide"][key]
        assert "0.8점 이상" in bv["guide"]["criteria"]

    # S4 with only free local episode -> free_only, no paid items, apply returns 409.
    free_plan = _paid_plan(include_pre=False, include_paid_ep=False)
    _setup_budget_world(project, free_plan, active="S4")
    monkeypatch.setattr(budget, "_load_plan", lambda spec: free_plan)
    with oneshot_slice.at("S4"):
        bv4 = budget.build_view(oneshot_spec.spec_of(REPO), free_plan)
        assert bv4 is not None and bv4["status"] == "free_only"
        assert bv4["categories"] == [] and bv4["estimated_total_usd"] == 0.0 and bv4["spent_total_usd"] == 0.0
        assert bv4["has_paid_eval"] is False and bv4["needs_approval"] is False
        assert budget.problem(oneshot_spec.spec_of(REPO), free_plan) == ""
        resp = _client().post(f"/api/oneshot/spec/{REPO}/budget/apply", json={
            "plan_fingerprint": bv4["plan_fingerprint"], "budgets": {}, "hints": [], "note": "",
        })
        assert resp.status_code == 409


def test_optional_estimate_fields_preserved_by_measure_plan():
    plan = _paid_plan()
    plan["episodes"][-1].update(estimated_usd=1.25, models=["gemini-3.5-flash-lite"])
    checked = oneshot_measure_plan.episodes_of(
        plan["episodes"], [m["id"] for m in plan["metrics"]],
    )
    paid_ep = next(e for e in checked if e["id"] == "paid_ep")
    assert paid_ep["estimated_usd"] == 1.25
    assert paid_ep["estimated_calls"] == 10
    assert paid_ep["models"] == ["gemini-3.5-flash-lite"]
    assert paid_ep["positive"] and paid_ep["negative"] and paid_ep["why"]
    with pytest.raises(ValueError, match="estimated_usd"):
        oneshot_measure_plan._estimate_fields({"estimated_usd": -1}, "episodes[0]")


def test_two_reapproval_triggers_and_top_up(project, monkeypatch):  # noqa: F811
    plan = _paid_plan(threshold=0.8, pre_usd=2.0)
    tree, head = _setup_budget_world(project, plan, active="S3")
    monkeypatch.setattr(budget, "_load_plan", lambda spec: plan)
    with oneshot_slice.at("S3"):
        bv = budget.build_view(oneshot_spec.spec_of(REPO), plan)
        budgets = {c["id"]: c["estimated_usd"] for c in bv["categories"]}
        resp = _client().post(f"/api/oneshot/spec/{REPO}/budget/apply", json={
            "plan_fingerprint": bv["plan_fingerprint"], "budgets": budgets, "hints": [], "note": "",
        })
        assert resp.status_code == 200, resp.text
        assert budget.problem(oneshot_spec.spec_of(REPO), plan) == ""

        # Code-only commit keeping identical evaluation metrics/criteria -> NO re-approval.
        write(tree, "app.py", "x = 2\n")
        new_head = commit(tree, "Fix unrelated bug")
        oneshot_spec.saved(REPO, oneshot={"head": new_head})
        assert budget.problem(oneshot_spec.spec_of(REPO), plan) == ""

        # Changing pass criterion -> Trigger 1 (`new_plan`).
        changed_plan = _paid_plan(threshold=0.9, pre_usd=2.0)
        bv_new = budget.build_view(oneshot_spec.spec_of(REPO), changed_plan)
        assert bv_new["needs_approval"] is True and bv_new["trigger"] == "new_plan"

        # Exhausting approved spend on original plan -> Trigger 2 (`budget_exhausted`).
        oneshot_spec.saved(REPO, oneshot={
            "head": head,
            "pre_measures": [{"n": 1, "id": "rag-evaluation", "head": head, "status": "passed", "usd": 2.5}],
        })
        bv_ex = budget.build_view(oneshot_spec.spec_of(REPO), plan)
        assert bv_ex["needs_approval"] is True and bv_ex["trigger"] == "budget_exhausted"

        # Submitting unchanged exhausted amounts with no hints/note returns 400 (no accidental redesign).
        ex_budgets = {c["id"]: (c["approved_usd"] if c.get("approved_usd") is not None else c["estimated_usd"])
                      for c in bv_ex["categories"]}
        resp_noop = _client().post(f"/api/oneshot/spec/{REPO}/budget/apply", json={
            "plan_fingerprint": bv_ex["plan_fingerprint"], "budgets": ex_budgets, "hints": [], "note": "",
        })
        assert resp_noop.status_code == 400

        # Raising exhausted budget with NO hints/note -> immediate top-up approval!
        topped = {**budgets, "pre_measure:rag-evaluation": 5.0}
        resp2 = _client().post(f"/api/oneshot/spec/{REPO}/budget/apply", json={
            "plan_fingerprint": bv_ex["plan_fingerprint"], "budgets": topped, "hints": [], "note": "",
        })
        assert resp2.status_code == 200, resp2.text
        assert budget.problem(oneshot_spec.spec_of(REPO), plan) == ""


def test_single_apply_lower_and_higher_and_hints_trigger_redesign(project, monkeypatch):  # noqa: F811
    plan = _paid_plan(pre_usd=3.0)
    _setup_budget_world(project, plan, active="S3")
    sent = []
    monkeypatch.setattr(budget, "_load_plan", lambda spec: plan)
    monkeypatch.setitem(oneshot_spec.ENTRIES, "budget_redesign", lambda repo, prompt: sent.append((repo, prompt)))

    with oneshot_slice.at("S3"):
        bv = budget.build_view(oneshot_spec.spec_of(REPO), plan)
        base_budgets = {c["id"]: c["estimated_usd"] for c in bv["categories"]}

        # Lower budget ($3 -> $1) -> auto-redesign direction = "lower".
        lowered = {**base_budgets, "pre_measure:rag-evaluation": 1.0}
        resp = _client().post(f"/api/oneshot/spec/{REPO}/budget/apply", json={
            "plan_fingerprint": bv["plan_fingerprint"], "budgets": lowered, "hints": [], "note": "",
        })
        assert resp.status_code == 200, resp.text
        redesign = oneshot_spec.spec_of(REPO)["oneshot"]["budget"]["redesign"]
        assert redesign["status"] == "running" and redesign["direction"] == "lower"
        assert sent and "Lower the evaluation cost" in sent[-1][1]

        # Reset working & test higher budget ($3 -> $6) -> direction = "higher".
        oneshot_spec.saved(REPO, oneshot={"working": None, "budget": {}})
        higher = {**base_budgets, "pre_measure:rag-evaluation": 6.0}
        resp2 = _client().post(f"/api/oneshot/spec/{REPO}/budget/apply", json={
            "plan_fingerprint": bv["plan_fingerprint"], "budgets": higher, "hints": [], "note": "",
        })
        assert resp2.status_code == 200, resp2.text
        redesign2 = oneshot_spec.spec_of(REPO)["oneshot"]["budget"]["redesign"]
        assert redesign2["direction"] == "higher"
        assert "raise evaluation precision" in sent[-1][1]

        # Unchanged amount + saving hint chip -> direction = "lower".
        oneshot_spec.saved(REPO, oneshot={"working": None, "budget": {}})
        resp3 = _client().post(f"/api/oneshot/spec/{REPO}/budget/apply", json={
            "plan_fingerprint": bv["plan_fingerprint"], "budgets": base_budgets,
            "hints": ["cheaper_model", "fewer_calls"], "note": "싼 모델로 줄여 줘",
        })
        assert resp3.status_code == 200, resp3.text
        redesign3 = oneshot_spec.spec_of(REPO)["oneshot"]["budget"]["redesign"]
        assert redesign3["direction"] == "lower" and "싼 모델로 줄여 줘" in sent[-1][1]


def test_budget_enforced_on_publish_measure_launch_and_pre_measure_start(project, monkeypatch):  # noqa: F811
    plan = _paid_plan()
    _, head = _setup_budget_world(project, plan, active="S3")
    monkeypatch.setattr(oneshot_publish, "published", lambda repo: {"number": 3, "url": "https://github.test/3"})
    with oneshot_slice.at("S3"):
        cur_spec = oneshot_spec.spec_of(REPO)
        with pytest.raises(HTTPException) as exc1:
            oneshot_measure.launch(REPO, cur_spec, plan)
        assert exc1.value.status_code == 409 and "견적서" in str(exc1.value.detail)

        monkeypatch.setattr(oneshot_pre_measure, "measuring", lambda r: (oneshot_spec.spec_of(r), plan, ""))
        monkeypatch.setattr(budget, "_load_plan", lambda spec: plan)
        with pytest.raises(HTTPException) as exc2:
            oneshot_pre_measure.start(REPO, oneshot_pre_measure.Start(id="rag-evaluation", head=head))
        assert exc2.value.status_code == 409 and "견적서" in str(exc2.value.detail)

        oneshot_publish.publish(REPO)
        stopped = oneshot_spec.spec_of(REPO)["oneshot"].get("stopped") or {}
        assert stopped.get("reason") == "budget"


def test_raw_vs_checked_fingerprint_exact_cap_pass_stuck_redesign_and_resume(project, monkeypatch):  # noqa: F811
    raw_plan = _paid_plan(pre_usd=2.0)
    # Remove explicit cost_tier from raw metric to simulate raw .wiki/measure.json relying on calls default.
    for m in raw_plan["metrics"]:
        if m["id"] == "llm_score":
            m.pop("cost_tier", None)
    checked_metrics, _ = oneshot_measure_plan.metrics_of(
        raw_plan, {"R1", "R2", "R29"}, {"X1", "X2", "X5", "X6", "X8", "X10"}, {"id": "S3", "requirements": ["R1", "R29"]},
    )
    checked_episodes = oneshot_measure_plan.episodes_of(raw_plan["episodes"], [m["id"] for m in checked_metrics])
    checked_plan = {**raw_plan, "metrics": checked_metrics, "episodes": checked_episodes}

    _, head = _setup_budget_world(project, raw_plan, active="S3")
    monkeypatch.setattr(budget, "_load_plan", lambda spec: raw_plan)
    resumed = []
    monkeypatch.setitem(oneshot_spec.ENTRIES, "budget_resume", lambda repo: resumed.append(repo))

    with oneshot_slice.at("S3"):
        cur = oneshot_spec.spec_of(REPO)
        bv_raw = budget.build_view(cur, raw_plan)
        bv_chk = budget.build_view(cur, checked_plan)
        assert bv_raw["plan_fingerprint"] == bv_chk["plan_fingerprint"]
        assert [c["id"] for c in bv_raw["categories"]] == [c["id"] for c in bv_chk["categories"]]
        assert "episode:paid_ep" in [c["id"] for c in bv_raw["categories"]]
        assert "episode:tracing_ep" not in [c["id"] for c in bv_chk["categories"]]
        assert "episode:portal_ep" not in [c["id"] for c in bv_chk["categories"]]
        assert "agent" not in [c["id"] for c in bv_chk["categories"]]

        # Simulate a "budget" stop at measure stage -> approving invokes budget_resume.
        oneshot_spec.saved(REPO, oneshot={"stage": "measure", "stopped": {"reason": "budget", "detail": "승인 대기"}})
        budgets = {c["id"]: c["estimated_usd"] for c in bv_raw["categories"]}
        resp = _client().post(f"/api/oneshot/spec/{REPO}/budget/apply", json={
            "plan_fingerprint": bv_raw["plan_fingerprint"], "budgets": budgets, "hints": [], "note": "",
        })
        assert resp.status_code == 200, resp.text
        assert resumed == [REPO]

        # Pre-measure passed while spending EXACTLY its approved cap ($2.0):
        # launching episodes is NOT blocked, but re-launching the depleted pre_measure IS blocked.
        oneshot_spec.saved(REPO, oneshot={
            "built_head": head,
            "pre_measures": [{"n": 1, "id": "rag-evaluation", "head": head, "status": "passed", "usd": 2.0}],
        })
        assert budget.problem(oneshot_spec.spec_of(REPO), checked_plan) == ""
        assert "비용" in budget.problem(
            oneshot_spec.spec_of(REPO), checked_plan, category_id="pre_measure:rag-evaluation",
        )

        # Stuck redesign.status == "running" with working == None must NOT lock the UI in redesigning.
        oneshot_spec.saved(REPO, oneshot={
            "working": None,
            "budget": {
                **oneshot_spec.spec_of(REPO)["oneshot"]["budget"],
                "redesign": {"status": "running", "direction": "lower", "target_total_usd": 1.0, "hints": [], "note": ""},
            },
        })
        assert budget.build_view(oneshot_spec.spec_of(REPO), checked_plan)["status"] != "redesigning"
