"""Unit tests for mask=True normalization, cache-safe closed-catalog skill/tool routing,
deterministic button/guard preservation, joined host+decision cost telemetry, and the
offline replay/threshold-fitting script.
"""

from __future__ import annotations

import json
import threading
import time
from types import SimpleNamespace

import pytest

import decision
from common.budget import Budget
from common.language import language
from eval import skill_tool_routing as eval_script
from main import decisions, skill_tool_router, tracing, work


def _cfg(mode: str = "active", model: str = "jev-1.14.0", **over) -> decision.Config:
    return decision.Config(**{"mode": mode, "model": model, "key_source": "file", "key": "test-key", **over})


def _english_or_fail(texts: list[str], seconds: float, **kw) -> list[dict]:
    return [
        {"status": "original_english", "text": t, "version": "en"}
        if language(t) == "en"
        else {"status": "unavailable", "text": None, "reason": "no_key"}
        for t in texts
    ]


class NoulStandIn:
    """Stand-in transport answering Noul relevance scores by candidate name."""

    def __init__(self, scores: dict[str, float], model: str = "jev-1.14.0", usage: dict | None = None):
        self.scores = scores
        self.model = model
        self.usage = usage or {"input_tokens": 1000, "output_tokens": 20}
        self.requests: list[tuple[dict, dict]] = []

    def __call__(self, cfg):
        def evaluate(state, questions, trace, budget, stage):
            budget.call()
            self.requests.append((state, questions))
            trace.append({"stage": stage, "model": self.model, "usage": self.usage, "sent": True})
            names = {c["id"]: c["name"] for c in state["candidates"]}
            return {cid: self.scores.get(names[cid], 0.1) for cid in questions}
        return evaluate


class ActionStandIn:
    """Stand-in transport answering action Choice questions."""

    def __init__(self, choice: str, model: str = "jev-1.14.0"):
        self.choice = choice
        self.model = model
        self.states: list[dict] = []

    def __call__(self, cfg):
        def evaluate(state, questions, trace, budget, stage):
            budget.call()
            self.states.append(state)
            trace.append({"stage": stage, "model": self.model, "usage": {"input_tokens": 500, "output_tokens": 5},
                          "sent": True})
            options = list(questions["action"]["criteria"])
            pick = self.choice if self.choice in options else options[0]
            rest = 0.1 / max(1, len(options) - 1)
            return {"action": {"choice": pick, "confidence": 0.9,
                               "probabilities": {o: 0.9 if o == pick else rest for o in options}}}
        return evaluate


# -- mask=True normalization ----------------------------------------------------


def test_action_ask_masks_single_untranslated_string_and_falls_back_over_half(monkeypatch):
    monkeypatch.setattr(decisions.knowledge, "english", _english_or_fail)
    stand_in = ActionStandIn("dispatch")
    monkeypatch.setattr(decisions, "transport", stand_in)
    pol = decisions.policy(_cfg())

    # 1 of 4 strings fails -> masked, proceeds, no Hangul sent.
    res = decisions.ask(
        "work.start",
        {"dispatch": "Send turn now.", "evidence": "Gather evidence first."},
        {"task": "Start work.", "goal": "포트 이름 변경"},
        _cfg(),
        Budget(seconds=10, calls=2, candidates=10),
        pol,
    )
    assert res["status"] == "decided" and res["choice"] == "dispatch"
    assert len(stand_in.states) == 1
    assert not decisions.HANGUL.search(json.dumps(stand_in.states[0], ensure_ascii=False))
    assert "…" in stand_in.states[0]["goal"]
    assert res["call"]["cost_known"] is True
    assert res["call"]["cost_usd"] == pytest.approx(500 * 0.042 / 1_000_000)

    # 2 of 3 strings fail (>50%) -> normalization_failed fallback, nothing sent.
    res_fail = decisions.ask(
        "loop.fix",
        {"fix": "Send findings."},
        {"a": "한글 하나", "b": "한글 둘"},
        _cfg(),
        Budget(seconds=10, calls=2, candidates=10),
        pol,
    )
    assert res_fail["status"] == "unavailable" and res_fail["reason"] == "normalization_failed"
    assert len(stand_in.states) == 1


@pytest.mark.parametrize("point", ["work.start", "loop.fix", "specs.check"])
def test_work_start_loop_fix_and_specs_check_mask_single_untranslated_string(monkeypatch, point):
    monkeypatch.setattr(decisions.knowledge, "english", _english_or_fail)
    stand_in = ActionStandIn("fix" if point == "loop.fix" else "none" if point == "specs.check" else "dispatch")
    monkeypatch.setattr(decisions, "transport", stand_in)
    opts = {
        "work.start": {"dispatch": "Send turn now.", "evidence": "Gather evidence first."},
        "loop.fix": {"fix": "Send findings.", "context": "Gather context first."},
        "specs.check": {"none": "Skip extra check.", "check:unit": "Run unit tests."},
    }[point]
    res = decisions.ask(
        point, opts, {"task": "Server decision.", "note": "단일 한글 메모"},
        _cfg(), Budget(seconds=10, calls=2, candidates=10), decisions.policy(_cfg()),
    )
    assert res["status"] == "decided"
    assert not decisions.HANGUL.search(json.dumps(stand_in.states[0], ensure_ascii=False))


# -- skill_tool_router catalog, narrowing, and single bounded Noul call ---------


def test_skill_catalog_indexes_all_tracked_skills():
    catalog = skill_tool_router.skill_catalog()
    names = {c["name"] for c in catalog}
    assert {"after-merge", "dashboard-design", "design-pass", "review-loop", "write-markdown"} <= names
    assert len(catalog) >= 11
    for item in catalog:
        assert item["kind"] == "skill"
        assert item["id"].startswith("skill:")
        assert item["path"].endswith("/SKILL.md")
        assert item["description"]


def test_tool_catalog_is_closed_and_excludes_deterministic_buttons_and_guards():
    checks = {
        "unit": {"cmd": "python -m pytest -q", "about": "Run unit tests"},
        "gate": {"cmd": "python -m ruff check .", "about": "Required gate"},
    }
    catalog = skill_tool_router.tool_catalog(checks, gate="python -m ruff check .")
    ids = {item["id"] for item in catalog}
    assert "tool:evidence_search" in ids
    assert "check:unit" in ids
    assert "check:gate" not in ids, "required gate is never an optional routed check"
    for item in catalog:
        assert item["operation"] in decisions.OPERATIONS
        assert item["name"] not in skill_tool_router.EXCLUDED_DETERMINISTIC
        assert item["id"] not in skill_tool_router.EXCLUDED_DETERMINISTIC


def test_narrow_uses_local_bm25_and_optional_hybrid_hits():
    catalog = skill_tool_router.skill_catalog()
    hits = skill_tool_router.narrow("polish dashboard layout charts", catalog, k=3, search_fn=lambda q, r: [])
    assert hits and hits[0]["name"] == "dashboard-design"
    assert len(hits) <= 3

    boosted = skill_tool_router.narrow(
        "clean up after merge", catalog, k=3,
        search_fn=lambda q, r: [{"path": "skills/write-markdown/SKILL.md"}],
    )
    assert any(item["name"] == "write-markdown" for item in boosted)
    assert skill_tool_router.narrow("zzzxqqqqnonexistent", catalog, k=3, search_fn=lambda q, r: []) == []


def test_route_skills_and_tools_make_one_bounded_noul_call_and_record_cost(monkeypatch):
    monkeypatch.setattr(decisions.knowledge, "english", _english_or_fail)
    stand_in = NoulStandIn({"dashboard-design": 0.92, "interface-design": 0.3, "evidence_search": 0.91})
    s_rec = skill_tool_router.route_skills(
        "redesign dashboard metrics layout", None, cfg=_cfg(),
        search_fn=lambda q, r: [], normalize=decisions.normalized, transport=stand_in,
    )
    assert len(stand_in.requests) == 1
    _state, qs = stand_in.requests[0]
    assert all(q["type"] == "noul" for q in qs.values())
    assert s_rec["status"] == "routed"
    assert s_rec["cache_safe"] is True and s_rec["mutates_tools_schema"] is False
    assert [s["name"] for s in s_rec["selected"]] == ["dashboard-design"]
    assert s_rec["jev"]["call"]["cost_known"] is True
    assert s_rec["jev"]["call"]["cost_usd"] == pytest.approx(1000 * 0.042 / 1_000_000)

    t_rec = skill_tool_router.route_tools(
        "search repository evidence and recorded decisions", None, cfg=_cfg(),
        search_fn=lambda q, r: [], normalize=decisions.normalized, transport=stand_in,
    )
    assert len(stand_in.requests) == 2
    assert t_rec["status"] == "routed"
    assert [t["name"] for t in t_rec["selected"]] == ["evidence_search"]


def test_skill_and_tool_route_registered_in_points_owners_and_coverage():
    assert "skill.route" in decisions.POINTS and "tool.route" in decisions.POINTS
    owner_points = {o["point"] for o in decisions.OWNERS}
    assert {"skill.route", "tool.route"} <= owner_points
    cov = decisions.coverage(_cfg("off"))
    assert {"skill.route", "tool.route"} <= set(cov["points"])
    assert {"skill.route", "tool.route"} <= {i["point"] for i in cov["items"]}


def test_bind_turn_context_is_cache_safe_in_off_shadow_and_active(tmp_path, monkeypatch):
    monkeypatch.setattr(decisions, "LOGS", tmp_path / "actions")
    monkeypatch.setattr(decisions.knowledge, "english", _english_or_fail)
    stand_in = NoulStandIn({"dashboard-design": 0.95, "evidence_search": 0.9})
    log = ("proj", "spec1")

    off_text, off_meta = skill_tool_router.bind_turn_context(
        "dashboard layout", None, log=log, cfg=_cfg("off"), keep=decisions.keep,
        normalize=decisions.normalized, transport=stand_in, search_fn=lambda q, r: [],
    )
    assert off_text == "" and off_meta["mutates_tools_schema"] is False and stand_in.requests == []

    shadow_text, shadow_meta = skill_tool_router.bind_turn_context(
        "dashboard layout", None, log=log, cfg=_cfg("shadow"), keep=decisions.keep,
        normalize=decisions.normalized, transport=stand_in, search_fn=lambda q, r: [],
    )
    assert shadow_text == "" and shadow_meta["cache_safe"] is True
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline and len(decisions.history(log)) < 2:
        time.sleep(0.05)
    assert len(decisions.history(log)) == 2

    active_text, active_meta = skill_tool_router.bind_turn_context(
        "dashboard layout evidence search", None, log=log, cfg=_cfg("active"), phase="mid-session",
        keep=decisions.keep, normalize=decisions.normalized, transport=stand_in, search_fn=lambda q, r: [],
    )
    assert "mid-session appended context" in active_text
    assert "top-level tools schema unchanged" in active_text
    assert "dashboard-design" in active_text
    assert active_meta["mutates_tools_schema"] is False


# -- joined host + decision cost & cache telemetry ------------------------------


def test_pricing_table_marks_jev_114_and_gemini_decision_2_cost_known():
    assert tracing.cost_for("jev-1.14.0", {"input_tokens": 1_000_000, "output_tokens": 500}) == 0.042
    assert tracing.cost_for("gemini-decision-2", {"input_tokens": 1_000_000, "output_tokens": 0}) == 0.10
    assert tracing.cost_for("jev-1.13.0", {"input_tokens": 1000, "output_tokens": 10}) is None
    assert tracing.cost_for("unknown-model", {"input_tokens": 1000, "output_tokens": 10}) is None
    assert tracing.cost_for("jev-1.14.0", {}) is None


@pytest.mark.parametrize("provider,tokens,cost_usd,expect_known", [
    ("claude", {"in": 1200, "out": 300, "cache_read": 5000, "cache_write": 200}, 0.045, True),
    ("codex", {"in": 800, "out": 150, "cache_read": 2400}, None, False),
    ("agy", {"in": 900, "out": 100, "cache_read": 1500, "cache_write": 50}, None, False),
])
def test_record_host_usage_joins_with_decision_calls_in_actions_and_summary(
    tmp_path, monkeypatch, provider, tokens, cost_usd, expect_known,
):
    monkeypatch.setattr(decisions, "LOGS", tmp_path / "actions")
    log = ("proj", f"spec-{provider}")
    decisions.keep(log, {
        "schema_version": decisions.RECORD,
        "id": "r1",
        "ts": time.time(),
        "point": "skill.route",
        "jev": {
            "call": tracing.call(
                "source_select", "jev", "jev", model="jev-1.14.0",
                tokens={"input_tokens": 1000, "output_tokens": 10},
                cost_usd=tracing.cost_for("jev-1.14.0", {"input_tokens": 1000, "output_tokens": 10}),
            ),
        },
    })
    rec = decisions.record_host_usage(
        log, {"model": f"{provider}-model", "tokens": tokens, "cost_usd": cost_usd, "ms": 2500},
        provider=provider, turn="t1", state_revision="1.2",
    )
    assert rec["schema_version"] == decisions.HOST_USAGE
    assert rec["cost_known"] is expect_known
    assert len(decisions.history(log)) == 1, "history() keeps returning action-record/1 rows only"

    summary = json.loads(decisions.summary_file(log).read_text(encoding="utf-8"))
    assert summary["schema_version"] == tracing.TASK_SUMMARY
    assert summary["decision"]["cost_usd_known"] == pytest.approx(0.000042)
    assert summary["decision"]["cost_unknown"] == 0
    assert summary["host"]["tokens"]["cache_read"] == tokens["cache_read"]
    assert summary["joined"]["tokens"]["input"] == 1000 + tokens["in"]
    assert summary["cache"]["by_provider"][provider]["cache_read"] == tokens["cache_read"]
    expected_total_cost = round(0.000042 + (cost_usd or 0.0), 8)
    assert summary["joined"]["cost_usd_known"] == pytest.approx(expected_total_cost)


def test_work_record_turn_usage_runs_at_exit_boundary(tmp_path, monkeypatch):
    monkeypatch.setattr(decisions, "LOGS", tmp_path / "actions")
    spec = {"repo": "proj", "id": "exit-spec", "rev": 2, "history": [], "refactor": {"files": ["src"]}}
    run = SimpleNamespace(turn="t9", halt=threading.Event(), false_done_flag=False, diff_base="base",
                          chat=SimpleNamespace(is_codex=False, model="claude-opus"))
    fake_specs = SimpleNamespace(owner=lambda p: spec)
    monkeypatch.setattr(work, "diff_git", lambda _, command, *a: (
        "src/allowed.py\0private/changed.py\0" if command == "diff" else "src2/untracked.py\0"))
    saved = work._finish_usage(
        tmp_path, run,
        {"model": "claude-opus", "tokens": {"in": 500, "out": 80, "cache_read": 4000}, "cost_usd": 0.02},
        fake_specs, "", True,
    )
    row, = decisions._rows(("proj", "exit-spec"))
    assert saved["out_of_scope_churn"] == row["call"]["out_of_scope_churn"] == 2
    assert "private" not in json.dumps(row)
    summary = decisions.task_summary(("proj", "exit-spec"))
    assert summary["host"]["calls"] == 1
    assert summary["host"]["tokens"]["cache_read"] == 4000
    assert summary["host"]["cost_usd_known"] == pytest.approx(0.02)


def test_failed_turn_keeps_only_closed_metrics_once_even_without_token_counts(tmp_path, monkeypatch):
    monkeypatch.setattr(decisions, "LOGS", tmp_path / "actions")
    spec = {"repo": "proj", "id": "failed", "rev": 2, "history": []}
    run = SimpleNamespace(turn="turn", halt=threading.Event(), false_done_flag=False,
                          chat=SimpleNamespace(is_codex=True, model="codex:gpt-6.1-sol"))
    run.halt.set()
    meta = dict(model="gpt-6.1-sol", subagent_leaf="private", reasoning_tier="private",
                redundant_verify_ratio=float("nan"), out_of_scope_churn="private", false_done_flag="private",
                text="private", tool_calls=-1)
    fake = SimpleNamespace(owner=lambda _: spec)
    for sent in (True, False):
        work._finish_usage(tmp_path, run, meta, fake, "private", sent)
    decisions.record_turn_usage(spec, run, {"unsent": True}, "codex", "")
    row, = decisions._rows(("proj", "failed"))
    assert "private" not in json.dumps(row)
    assert row["model_profile_id"] == "codex-gpt6" and row["reasoning_tier"] == "T2"
    assert row["cancelled"] and not row["false_done_flag"] and row["token_usage"] is None
    assert all(row[k] is None for k in ("out_of_scope_churn", "redundant_verify_ratio", "subagent_leaf", "tool_calls"))


# -- offline replay & threshold-fitting script ----------------------------------


def test_offline_eval_script_fits_thresholds_and_restricts_output_dir(tmp_path):
    results_dir = tmp_path / "eval" / "jev" / "results"
    fixtures = tmp_path / "fixtures.jsonl"
    rows = [
        {"schema_version": decisions.RECORD, "point": "work.files",
         "kept": [{"path": "a.py", "p": 0.9, "label": 1}, {"path": "b.py", "p": 0.3, "label": 0}],
         "dropped": [{"path": "c.py", "p": 0.1, "label": 0}]},
        {"schema_version": decisions.RECORD, "point": "skill.route",
         "selected": [{"id": "skill:dashboard-design", "p": 0.9, "label": 1}],
         "rejected": [{"id": "skill:retrospect", "p": 0.2, "label": 0}]},
        {"schema_version": decisions.RECORD, "point": "tool.route",
         "selected": [{"id": "tool:evidence_search", "p": 0.85, "label": 1}],
         "rejected": [{"id": "tool:diff_audit", "p": 0.15, "label": 0}]},
        {"schema_version": decisions.HOST_USAGE,
         "call": tracing.host_call({"model": "claude", "tokens": {"in": 100, "out": 20, "cache_read": 900},
                                    "cost_usd": 0.01}, provider="claude")},
    ]
    fixtures.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")

    with pytest.raises(ValueError, match="refusing to write outside"):
        eval_script.safe_output(tmp_path / "outside.json", results_dir=results_dir)

    out = results_dir / "run.json"
    code = eval_script.main([
        "--fixtures", str(fixtures),
        "--actions-dir", str(tmp_path / "none"),
        "--results-dir", str(results_dir),
        "--out", str(out),
    ])
    assert code == 0 and out.is_file()
    report = json.loads(out.read_text(encoding="utf-8"))
    assert report["offline"] is True
    for point in ("work.files", "skill.route", "tool.route"):
        fit = report["points"][point]["fit"]
        assert fit["fitted"] is True
        assert fit["best"]["no"] < fit["best"]["yes"]
        assert fit["best"]["f1"] == 1.0
    assert report["telemetry"]["cache"]["read_tokens"] == 900
    assert report["points"]["work.files"]["fit"]["best"]["wilson_95"]["n"] == 3
    assert report["points"]["skill.route"]["fit"]["best"]["wilson_95"]["n"] == 2
    assert report["points"]["tool.route"]["fit"]["best"]["wilson_95"]["n"] == 2


# -- Round 1 regressions (F1-F4) ------------------------------------------------


def test_empty_done_spec_does_not_crash_routing_or_start_state(tmp_path, monkeypatch):
    monkeypatch.setattr(decisions, "LOGS", tmp_path / "actions")
    monkeypatch.setattr(decisions, "hosted", lambda repo, model: _cfg("off"))
    spec = {"repo": "r", "id": "s", "rev": 1, "goal": "Add feature", "out": [], "done": [],
            "grounds": {}, "decisions": [], "history": []}
    run = SimpleNamespace(turn="t1", halt=threading.Event(), chat=SimpleNamespace(model="claude:default"),
                          routed=False)
    assert decisions.mid_session_context(spec, tmp_path, run, "hello") == "hello"
    state = decisions.start_state(spec)
    assert state["specification"]["command"] == ""
    assert decisions._gate_of(spec) == ""


def test_fix_turn_and_already_routed_context_never_route_twice(tmp_path, monkeypatch):
    monkeypatch.setattr(decisions, "LOGS", tmp_path / "actions")
    monkeypatch.setattr(decisions.knowledge, "english", _english_or_fail)
    stand_in = NoulStandIn({"dashboard-design": 0.95, "evidence_search": 0.9})
    monkeypatch.setattr(decisions, "transport", stand_in)
    monkeypatch.setattr(decisions, "hosted", lambda repo, model: _cfg("active"))
    spec = {"repo": "r", "id": "s", "rev": 1, "goal": "g", "out": [], "done": ["pytest"],
            "grounds": {}, "decisions": [], "history": []}
    run_routed = SimpleNamespace(turn="t2", halt=threading.Event(), chat=SimpleNamespace(model="claude:default"),
                                 routed=True)
    # Shadow/active fix turn already routed by loop.fix_turn: run.routed suppresses a second call.
    assert decisions.mid_session_context(spec, tmp_path, run_routed, "fix dashboard layout") == "fix dashboard layout"
    assert stand_in.requests == []

    # Already-embedded guidance block also suppresses re-routing even when run.routed is False.
    run_plain = SimpleNamespace(turn="t3", halt=threading.Event(), chat=SimpleNamespace(model="claude:default"),
                                routed=False)
    already = "fix body\n\nRouted closed-catalog guidance (mid-session appended context; top-level tools schema unchanged):\n- Skill `dashboard-design`"
    assert decisions.mid_session_context(spec, tmp_path, run_plain, already) == already
    assert stand_in.requests == []
    text, meta = skill_tool_router.bind_turn_context(
        already, tmp_path, log=("r", "s"), cfg=_cfg("active"), keep=decisions.keep,
        normalize=decisions.normalized, transport=stand_in, search_fn=lambda q, r: [],
    )
    assert text == "" and meta["skills"] is None and stand_in.requests == []


def test_loop_told_forwards_routed_flag_to_turn(tmp_path, monkeypatch):
    from main import loop as loops

    seen: list[bool] = []
    monkeypatch.setattr(loops, "turn", lambda lp, sp, p, t, *, routed=False: (seen.append(routed), "ok")[1])
    lp = SimpleNamespace(born="", repo="r", sid="s", halt=threading.Event(), refused=False)
    plan_spec = {"id": "s", "repo": "r", "planning": {"phase": "draft"}}
    assert loops.told(lp, plan_spec, tmp_path, "fix", routed=True) == "ok"
    assert seen == [True]


def test_korean_prompts_normalize_before_bm25_narrowing_and_normalize_once(tmp_path, monkeypatch):
    monkeypatch.setattr(decisions, "LOGS", tmp_path / "actions")
    translations = {
        "대시보드 레이아웃 정리": "clean up dashboard layout",
        "기존 결정 기록 검색": "search existing decision records",
        "대시보드 레이아웃과 기존 결정 기록 검색": "dashboard layout and search existing decision records",
    }
    norm_calls: list[str] = []

    def fake_normalize(state, seconds, *, cancel=None, mask=True):
        out = {}
        for k, v in state.items():
            if isinstance(v, str) and v in translations:
                norm_calls.append(v)
                out[k] = translations[v]
            else:
                out[k] = v
        return out, "tr:1"

    stand_in = NoulStandIn({"dashboard-design": 0.94, "evidence_search": 0.92})
    s_rec = skill_tool_router.route_skills(
        "대시보드 레이아웃 정리", None, cfg=_cfg("active"),
        search_fn=lambda q, r: [], normalize=fake_normalize, transport=stand_in,
    )
    assert s_rec["status"] == "routed"
    assert [s["name"] for s in s_rec["selected"]] == ["dashboard-design"]

    t_rec = skill_tool_router.route_tools(
        "기존 결정 기록 검색", None, cfg=_cfg("active"),
        search_fn=lambda q, r: [], normalize=fake_normalize, transport=stand_in,
    )
    assert t_rec["status"] == "routed"
    assert [t["name"] for t in t_rec["selected"]] == ["evidence_search"]

    norm_calls.clear()
    text, _meta = skill_tool_router.bind_turn_context(
        "대시보드 레이아웃과 기존 결정 기록 검색", None, log=("proj", "ko"), cfg=_cfg("active"),
        keep=decisions.keep, normalize=fake_normalize, transport=stand_in, search_fn=lambda q, r: [],
    )
    assert "dashboard-design" in text and "evidence_search" in text
    assert norm_calls == ["대시보드 레이아웃과 기존 결정 기록 검색"]


def test_fit_thresholds_wilson_reports_actual_sample_count():
    items = [{"id": f"p{i}", "p": 0.9, "label": 1} for i in range(10)] + [
        {"id": f"n{i}", "p": 0.1, "label": 0} for i in range(10)
    ]
    fit = eval_script.fit_thresholds("skill.route", items)
    assert fit["fitted"] is True
    w = fit["best"]["wilson_95"]
    assert w["n"] == 20 and w["value"] == 1.0
    assert w["low"] > 0.80, f"expected 20-sample Wilson lower bound > 0.80, got {w}"


def test_long_prompt_is_bounded_before_normalization_and_jev_state():
    huge = ("대시보드 레이아웃 " * 200) + ("x" * 30_000) + " tail-marker"
    seen_norm, seen_state = [], []

    def fake_normalize(state, seconds, *, cancel=None, mask=True):
        if isinstance(state.get("prompt"), str):
            seen_norm.append(state["prompt"])
        return {**state, "prompt": "dashboard layout tail-marker"}, "tr:1"

    def fake_transport(cfg):
        def evaluate(state, questions, trace, budget, stage):
            seen_state.append(state["prompt"])
            trace.append({"model": cfg.model, "sent": True, "usage": {"input_tokens": 100, "output_tokens": 10}})
            return {k: 0.9 for k in questions}
        return evaluate

    rec = skill_tool_router.route_skills(
        huge, None, cfg=_cfg("active"), search_fn=lambda q, r: [],
        normalize=fake_normalize, transport=fake_transport,
    )
    assert rec["status"] == "routed"
    assert seen_norm and all(len(p) <= skill_tool_router.MAX_PROMPT_CHARS for p in seen_norm)
    assert seen_state and all(len(p) <= skill_tool_router.MAX_PROMPT_CHARS for p in seen_state)
    assert "tail-marker" in seen_norm[0]
