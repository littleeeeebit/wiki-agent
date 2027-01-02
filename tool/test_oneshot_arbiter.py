"""Autonomous conflict arbiter tests: validation, RRSI context, caps, owner escalation, and restart recovery."""

from unittest.mock import patch

import pytest

from main import loop, oneshot, oneshot_arbiter, oneshot_review, oneshot_rrsi, oneshot_spec
from test_oneshot_review import P1, answers, no_machine_settings, o, reviewed, verdict, world  # noqa: F401


def _arbiter_block(payload: dict) -> str:
    import json
    return "```oneshot-arbiter\n" + json.dumps(payload, ensure_ascii=False) + "\n```"


def test_arbiter_eligibility_requires_configured_model_and_respects_caps():
    c = [{"key": "routing", "area": "routing", "why": "replaced", "findings": [P1], "answers": []}]
    assert not oneshot_arbiter.eligible({}, c)
    o_eval = {"models": {"evaluator": {"model": "codex:gpt-6.3-astra", "effort": "high"}}}
    assert oneshot_arbiter.eligible(o_eval, c)
    assert oneshot_arbiter.eligible({**o_eval, "arbiter_rounds": {"routing": 1}}, c)
    assert not oneshot_arbiter.eligible(
        {**o_eval, "arbiter_rounds": {"routing": oneshot_arbiter.MAX_AREA_ARBITRATIONS}}, c
    )
    assert not oneshot_arbiter.eligible(
        {**o_eval, "arbiter_rounds": {"other1": 4, "other2": 4}}, c
    )


def test_arbiter_verdict_enforces_strict_anti_reward_hacking_rules():
    c = [{"key": "routing", "area": "routing", "why": "replaced", "findings": [P1], "answers": []}]
    # Missing verification on architect -> refused.
    with pytest.raises(ValueError, match="verification"):
        oneshot_arbiter.verdict_of(
            {"rulings": {"routing": {"decision": "architect", "note": "규칙"}}}, c, {"R1"}
        )
    # Build dismissal without citing approved anchor -> refused.
    with pytest.raises(ValueError, match="요구·설계 번호"):
        oneshot_arbiter.verdict_of(
            {"rulings": {"routing": {"decision": "build", "note": "그냥 빌더가 맞다"}}}, c, {"R1"}
        )
    # Build dismissal on P0 -> refused even with anchor.
    c_p0 = [{"key": "routing", "area": "routing", "why": "replaced",
             "findings": [{**P1, "severity": "P0"}], "answers": []}]
    with pytest.raises(ValueError, match="P0"):
        oneshot_arbiter.verdict_of(
            {"rulings": {"routing": {"decision": "build", "note": "R1과 모순"}}}, c_p0, {"R1"}
        )
    # Valid build dismissal with cited anchor passes.
    ok_build = oneshot_arbiter.verdict_of(
        {"rulings": {"routing": {"decision": "build", "note": "R1 요구사항에 따라 허용된 동작"}}}, c, {"R1"}
    )
    assert ok_build["rulings"]["routing"]["decision"] == "build"
    # Valid architect ruling with verification and alternatives passes.
    ok_arch = oneshot_arbiter.verdict_of(
        {"rulings": {"routing": {
            "decision": "architect",
            "note": "연속 주제 범위 전체를 문맥으로 유지한다",
            "verification": ["3턴 반복 분야명에서도 1턴 기피 조건 유지"],
            "alternatives": ["LLM continuing 플래그 우선"],
        }}},
        c, {"R1"},
    )
    assert ok_arch["rulings"]["routing"]["alternatives"] == ["LLM continuing 플래그 우선"]


def test_technical_conflict_auto_arbitrates_feeds_rrsi_and_escalates_on_recurrence(reviewed):  # noqa: F811
    _, head, sent = reviewed
    oneshot_spec.saved("budget", oneshot={
        "models": {"evaluator": {"model": "codex:gpt-6.3-astra", "effort": "high"},
                   "review": {"model": "agy:gemini-4-neon-xhigh", "effort": ""}},
        "replaced": ["amount validation"],
        "reviews": [{"verdict": "refuse", "head": "old1", "findings": [P1]}],
    })
    # Review refuses an already-replaced area -> automatically dispatches arbiter instead of stopping for human.
    started = []
    _, asking = answers(verdict(head, "refuse", P1))
    with asking, patch.object(oneshot_arbiter, "begin", lambda repo: started.append(repo)), \
         patch.object(loop, "settings", lambda: {"rounds": 10, "review_effort": "high"}):
        oneshot_review.review("budget")
    assert started == ["budget"] and o()["stage"] == "conflict" and o()["working"] == "arbiter"

    # Run the arbiter with an architectural ruling + verification + alternative hypothesis.
    arbiter_reply = _arbiter_block({"rulings": {"amount validation": {
        "decision": "architect",
        "note": "음수 금액은 지출에서 즉시 거부하고 환불 경로와 분리한다",
        "verification": ["add(-1) 예외 발생", "add(100) 정상 합산"],
        "alternatives": ["별도 Refund 엔트리 타입으로 분리"],
    }}})
    heard, asking = answers(arbiter_reply)
    with asking:
        oneshot_arbiter.arbitrate("budget")
    assert "Contested areas" in heard[0][1] and "budget_app.py" in heard[0][1]
    assert o()["stage"] == "build" and o()["fix"] == "review" and not o().get("conflicts")
    ruling = o()["rulings"]["amount validation"]
    assert ruling["by"] == "arbiter" and ruling["keep"] == "owner"
    assert o()["arbiter_rounds"]["amount validation"] == 1
    assert "[자동 중재]" in oneshot_review.rulings_text(o())
    assert "add(-1) 예외 발생" in oneshot_review.rulings_text(o())
    # RRSI context surfaces arbiter verification and alternative hypotheses in structured JSON on exploration.
    plan = {"scope": "s", "stage": "build", "round": 2, "base": head, "budget": 1, "method": "alternative",
            "targets": ["R1"], "explore": True, "incumbent": "", "prune": []}
    ctx = oneshot_rrsi.context(o(), plan)
    assert "```rrsi-context" in ctx and '"area":"amount validation"' in ctx
    assert "별도 Refund 엔트리 타입으로 분리" in ctx
    assert sent  # build turn automatically dispatched without any manual click

    # A single post-arbiter refusal gets one normal repair turn; a 2nd refusal triggers RE-ARBITRATION (round 2/3)
    # instead of interrupting the human after only 1 arbitration!
    started.clear()
    sent.clear()
    oneshot_spec.saved("budget", oneshot={"stage": "review", "working": "review", "built_head": head})
    _, asking = answers(verdict(head, "refuse", P1))
    with asking, patch.object(oneshot_arbiter, "begin", lambda repo: started.append(repo)), \
         patch.object(loop, "settings", lambda: {"rounds": 10, "review_effort": "high"}):
        oneshot_review.review("budget")
    assert started == [] and o()["stage"] == "build" and not o().get("conflicts") and sent

    oneshot_spec.saved("budget", oneshot={"stage": "review", "working": "review", "built_head": head})
    _, asking = answers(verdict(head, "refuse", P1))
    with asking, patch.object(oneshot_arbiter, "begin", lambda repo: started.append(repo)), \
         patch.object(loop, "settings", lambda: {"rounds": 10, "review_effort": "high"}):
        oneshot_review.review("budget")
    assert started == ["budget"] and o()["stage"] == "conflict" and o()["working"] == "arbiter"

    # Round 2 re-arbitration includes RE-ARBITRATION guidance and surfaces RRSI alternatives even when explore=False.
    heard2, asking2 = answers(_arbiter_block({"rulings": {"amount validation": {
        "decision": "architect",
        "note": "단일 LedgerEntry 구조체로 지출/환불 부호 규칙을 분리한다",
        "verification": ["Expense(-1) 거부", "Refund(100) 허용"],
        "alternatives": ["SignedAmount 값 객체 도입"],
    }}}))
    with asking2:
        oneshot_arbiter.arbitrate("budget")
    assert "RE-ARBITRATION" in heard2[0][1]
    assert o()["arbiter_rounds"]["amount validation"] == 2
    assert o()["rulings"]["amount validation"]["arbiter_round"] == 2
    non_explore_plan = {"scope": "s", "stage": "build", "round": 3, "base": head, "budget": 1, "method": "reuse",
                        "targets": ["R1"], "explore": False, "incumbent": "", "prune": []}
    ctx2 = oneshot_rrsi.context(o(), non_explore_plan)
    assert "SignedAmount 값 객체 도입" in ctx2 and '"action":"prune_failed_patches_and_apply_structural_rule"' in ctx2

    # Once MAX_AREA_ARBITRATIONS (3) is exhausted, eligible() returns False until manually retried via conflict/arbitrate.
    started.clear()
    oneshot_spec.saved("budget", oneshot={
        "stage": "review", "working": "review", "built_head": head,
        "arbiter_rounds": {"amount validation": oneshot_arbiter.MAX_AREA_ARBITRATIONS},
        "reviews": [*o()["reviews"], {"verdict": "refuse", "head": "h_post2", "findings": [P1]}],
    })
    _, asking = answers(verdict(head, "refuse", P1))
    with asking, patch.object(oneshot_arbiter, "begin", lambda repo: started.append(repo)), \
         patch.object(loop, "settings", lambda: {"rounds": 10, "review_effort": "high"}):
        oneshot_review.review("budget")
    assert started == [] and o()["stage"] == "conflict" and o()["working"] is None and o()["conflicts"]

    # Manual re-arbitrate button extends cap by 1 and dispatches arbiter again without manual side-picking.
    retried = []
    with patch.object(oneshot_arbiter, "begin", retried.append):
        oneshot_arbiter.retry("budget")
    assert retried == ["budget"] and o()["working"] == "arbiter"
    assert o()["arbiter_rounds"]["amount validation"] == oneshot_arbiter.MAX_AREA_ARBITRATIONS - 1


def test_arbiter_escalate_owner_requires_product_options_and_passes_them_to_ui(reviewed):  # noqa: F811
    _, head, _ = reviewed
    conflict = {"key": "amount validation", "area": "amount validation", "why": "answered",
                "findings": [P1], "answers": []}
    # escalate_owner without at least 2 concrete product options is rejected by validation.
    with pytest.raises(ValueError, match="2개 이상"):
        oneshot_arbiter.verdict_of(
            {"rulings": {"amount validation": {"decision": "escalate_owner", "note": "정책 충돌"}}},
            [conflict], set(),
        )
    oneshot_spec.saved("budget", oneshot={
        "stage": "conflict", "working": "arbiter", "built_head": head,
        "models": {"evaluator": {"model": "codex:gpt-6.3-astra", "effort": "high"}},
        "reviews": [{"verdict": "refuse", "head": head, "findings": [P1]}],
        "conflicts": [conflict],
    })
    reply = _arbiter_block({"rulings": {"amount validation": {
        "decision": "escalate_owner",
        "note": "R1의 음수 금지와 환불 기록 요구가 제품 정책상 충돌합니다.",
        "options": [
            {"label": "환불을 별도 유형으로 기록 (권장)", "summary": "지출은 항상 양수로 유지하고 환불 타입을 추가", "keep": "owner", "note": "지출은 양수만 허용하고 환불은 별도 kind='refund'로 저장"},
            {"label": "음수 금액 입력 허용", "summary": "기존 지출 모델에서 음수 입력을 환불로 처리", "keep": "build", "note": "음수 입력을 환불로 허용한다"},
        ],
    }}})
    _, asking = answers(reply)
    with asking:
        oneshot_arbiter.arbitrate("budget")
    assert o()["stage"] == "conflict" and o()["working"] is None
    assert "제품 정책상 충돌" in o()["conflicts"][0]["arbiter_note"]
    opts = o()["conflicts"][0]["arbiter_options"]
    assert len(opts) == 2 and opts[0]["label"].startswith("환불을 별도 유형") and opts[1]["keep"] == "build"


def test_arbiter_build_ruling_returns_to_review_and_interrupted_arbiter_auto_resumes(reviewed):  # noqa: F811
    _, head, _ = reviewed
    conflict = {"key": "amount validation", "area": "amount validation", "why": "answered",
                "findings": [P1], "answers": []}
    oneshot_spec.saved("budget", oneshot={
        "stage": "conflict", "working": "arbiter", "built_head": head,
        "models": {"evaluator": {"model": "codex:gpt-6.3-astra", "effort": "high"}},
        "reviews": [{"verdict": "refuse", "head": head, "findings": [P1]}],
        "conflicts": [conflict],
    })
    reply = _arbiter_block({"rulings": {"amount validation": {
        "decision": "build",
        "note": "R1 계약에서 환불 음수는 명시적 허용 범위이므로 리뷰 지적을 기각한다",
    }}})
    begun = []
    _, asking = answers(reply)
    with asking, patch.object(oneshot_review, "begin", begun.append):
        oneshot_arbiter.arbitrate("budget")
    assert begun == ["budget"] and o()["stage"] == "review" and o()["rulings"]["amount validation"]["keep"] == "build"

    # Server restart during arbiter auto-resumes cleanly.
    oneshot_spec.saved("budget", oneshot={
        "stage": "conflict", "working": None, "inflight": None, "built_head": head,
        "conflicts": [conflict],
        "stopped": {"reason": "restart", "state": "conflict", "detail": "중단", "continue_arbiter": head},
    })
    assert ("budget", "") in oneshot_spec.recover()
    restarted = []
    with patch.object(oneshot_arbiter, "begin", restarted.append):
        oneshot_spec.continue_interrupted("budget", "")
    assert restarted == ["budget"]
    assert oneshot.role_config("arbiter", oneshot_spec.store("budget"))["model"] == "codex:gpt-6.3-astra"


def test_repeated_refusal_after_owner_ruling_triggers_stalled_conflict_instead_of_looping(reviewed):  # noqa: F811
    _, head, _ = reviewed
    oneshot_spec.saved("budget", oneshot={
        "models": {"evaluator": {"model": "codex:gpt-6.3-astra", "effort": "high"}},
        "rulings": {"amount validation": {"area": "amount validation", "keep": "owner", "note": "rule", "round": 1, "by": "owner"}},
        # Round 2 was the 1st refusal after the round-1 owner ruling; the next refusal (round 3) must surface `stalled`.
        "reviews": [
            {"verdict": "refuse", "head": "h1", "findings": [P1]},
            {"verdict": "refuse", "head": "h2", "findings": [P1]},
        ],
    })
    conflicts = oneshot_review.conflicted(o(), {"verdict": "refuse", "head": head, "findings": [P1]})
    assert len(conflicts) == 1 and conflicts[0]["why"] == "stalled"
    assert oneshot_arbiter.eligible(o(), conflicts)


def test_rotating_area_labels_on_same_hotspot_file_route_to_arbiter(reviewed):  # noqa: F811
    _, head, _ = reviewed
    oneshot_spec.saved("budget", oneshot={
        "models": {"evaluator": {"model": "codex:gpt-6.3-astra", "effort": "high"}},
        "reviews": [
            {"verdict": "refuse", "head": f"h{i}", "ts": float(i), "findings": [{**P1, "area": f"variant area {i}"}]}
            for i in range(1, 5)
        ],
    })
    conflicts = oneshot_review.conflicted(
        o(), {"verdict": "refuse", "head": head, "findings": [{**P1, "area": "brand new label"}]}
    )
    assert len(conflicts) == 1 and conflicts[0]["key"] == "brand new label" and conflicts[0]["why"] == "stalled"
    assert oneshot_arbiter.eligible(o(), conflicts)

    # After a passed automatic measurement, a fresh post-measurement defect fix gets a normal repair round
    # before stale pre-measurement hotspot counts route it to the arbiter.
    oneshot_spec.saved("budget", oneshot={
        "measures": [{"n": 1, "ts": 10.0, "status": "passed", "metrics": [{"id": "m1", "ok": True}]}],
    })
    post_measure = oneshot_review.conflicted(
        o(), {"verdict": "refuse", "head": head, "findings": [{**P1, "area": "brand new label"}]}
    )
    assert post_measure == []

