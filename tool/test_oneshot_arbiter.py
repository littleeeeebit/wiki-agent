"""Autonomous conflict arbiter tests: validation, RRSI context, caps, owner escalation, and restart recovery."""

from unittest.mock import patch

import pytest

from main import loop, oneshot, oneshot_arbiter, oneshot_review, oneshot_rrsi, oneshot_spec
from test_oneshot_review import P1, answers, o, reviewed, verdict, world  # noqa: F401


def _arbiter_block(payload: dict) -> str:
    import json
    return "```oneshot-arbiter\n" + json.dumps(payload, ensure_ascii=False) + "\n```"


def test_arbiter_eligibility_requires_configured_model_and_respects_caps():
    c = [{"key": "routing", "area": "routing", "why": "replaced", "findings": [P1], "answers": []}]
    assert not oneshot_arbiter.eligible({}, c)
    o_eval = {"models": {"evaluator": {"model": "codex:gpt-6.3-astra", "effort": "high"}}}
    assert oneshot_arbiter.eligible(o_eval, c)
    assert not oneshot_arbiter.eligible({**o_eval, "arbiter_rounds": {"routing": 1}}, c)
    assert not oneshot_arbiter.eligible(
        {**o_eval, "arbiter_rounds": {"other1": 1, "other2": 1}}, c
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
    # RRSI context surfaces arbiter verification and alternative hypotheses on exploration.
    plan = {"scope": "s", "stage": "build", "round": 2, "base": head, "budget": 1, "method": "alternative",
            "targets": ["R1"], "explore": True, "incumbent": "", "prune": []}
    ctx = oneshot_rrsi.context(o(), plan)
    assert "Arbiter verification for `amount validation`" in ctx
    assert "별도 Refund 엔트리 타입으로 분리" in ctx
    assert sent  # build turn automatically dispatched without any manual click

    # A single post-arbiter refusal (e.g. an implementation bug in the new architecture) gets one normal repair
    # turn without interrupting the owner; a 2nd refusal on the SAME area hits the cap and opens the human board.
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
    assert started == [] and o()["stage"] == "conflict" and o()["working"] is None and o()["conflicts"]


def test_arbiter_escalate_owner_opens_human_conflict_board_with_note(reviewed):  # noqa: F811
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
        "decision": "escalate_owner",
        "note": "R1의 음수 금지와 환불 기록 요구가 제품 정책상 충돌합니다. 선택지: (1) 환불 별도 유형 (2) 음수 허용",
    }}})
    _, asking = answers(reply)
    with asking:
        oneshot_arbiter.arbitrate("budget")
    assert o()["stage"] == "conflict" and o()["working"] is None
    assert "제품 정책상 충돌" in o()["conflicts"][0]["arbiter_note"]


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
