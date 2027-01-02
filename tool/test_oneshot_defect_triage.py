"""Read-only spec-model defect interpreter tests (`oneshot_defect_triage`)."""

import json
from unittest.mock import patch

import pytest

from main import oneshot, oneshot_build, oneshot_defect_triage, oneshot_spec, oneshot_tell
from test_oneshot_review import answers, no_machine_settings, o, reviewed, world  # noqa: F401


VALID_BRIEF = {
    "schema": "defect-brief/1",
    "user_intent": "전국 도서관 검색 시 응답이 너무 느리거나 오류로 멈추지 않고 소장 도서를 추천받고 싶다",
    "expected_vs_actual": {
        "expected": "몇 초 안에 응답 가능한 도서관에서 소장 도서를 찾아 추천한다",
        "actual": "1분 가까이 기다리다가 네트워크 오류 메시지로 실패한다",
    },
    "affected_requirements": ["R6", "R15"],
    "suspected_boundaries": [
        {
            "module": "M5",
            "files": ["core/src/jvmMain/kotlin/librarybook/core/Relay.kt"],
            "why": "개별 도서관 호스트 타임아웃이 전체 검색 실패로 승격됨",
        }
    ],
    "repro_steps": ["전국 검색 탭에서 '과학철학 입문서 추천해줘' 실행"],
    "must_preserve": ["하드코딩 금지", "기존 소장 0건 안전 응답 유지"],
    "needs_design_change": False,
}


def _triage_block(payload: dict) -> str:
    return "```oneshot-triage\n" + json.dumps(payload, ensure_ascii=False) + "\n```"


def test_triage_fence_matches_oneshot_block_parser_and_validates_schema():
    matched = oneshot.BLOCK.findall(_triage_block(VALID_BRIEF))
    assert len(matched) == 1 and matched[0][0] == "oneshot-triage"

    normalized = oneshot_defect_triage.brief_of(VALID_BRIEF)
    assert normalized["schema"] == "defect-brief/1"
    assert normalized["suspected_boundaries"][0]["module"] == "M5"
    assert normalized["needs_design_change"] is False

    for bad in (
        "not-a-dict",
        {**VALID_BRIEF, "user_intent": ""},
        {**VALID_BRIEF, "expected_vs_actual": {"expected": "a", "actual": ""}},
        {**VALID_BRIEF, "suspected_boundaries": []},
        {**VALID_BRIEF, "repro_steps": []},
        {**VALID_BRIEF, "must_preserve": []},
        {**VALID_BRIEF, "needs_design_change": "no"},
    ):
        with pytest.raises(ValueError):
            oneshot_defect_triage.brief_of(bad)


def test_missed_scenario_reaches_the_builder_once_even_after_an_owner_run(reviewed):  # noqa: F811
    spec = oneshot_spec.spec_of("budget")
    spec["oneshot"]["measures"] = [{"n": 1, "mode": "auto", "status": "passed"},
                                 {"n": 2, "mode": "owner", "status": "owner"}]
    prompt = oneshot_defect_triage.triage_text(spec, [{"text": "slow"}])
    assert "measure_gap" in prompt and '"status": "passed"' in prompt
    gap = {"missed_scenario": "follow-up timeout", "why_gate_passed": "single step",
           "required_gate_upgrade": "check elapsed seconds"}
    brief = {**VALID_BRIEF, "measure_gap": gap}  # Saved before metric references were required.
    text = oneshot_defect_triage.format_briefs([{"brief": brief}, {"brief": brief}])
    assert text.count("follow-up timeout") == 1 and ".wiki/measure.json" in text and "measure.command" in text
    assert "measure_gap" not in oneshot_defect_triage.brief_of(brief)


def test_everyday_defect_report_routes_through_readonly_spec_triage_before_build(reviewed):  # noqa: F811
    _, head, _ = reviewed
    oneshot_spec.saved("budget", oneshot={
        "stage": "measure",
        "working": None,
        "stopped": None,
        "built_head": head,
        "models": {
            "spec": {"model": "agy:gemini-4-neon-xhigh", "effort": ""},
            "build": {"model": "codex:gpt-6.3-astra", "effort": "max"},
        },
    })
    started_triage = []
    with patch.object(oneshot_defect_triage, "begin", lambda repo, followup="measure": started_triage.append((repo, followup))):
        oneshot_tell.tell("budget", oneshot_tell.Tell(
            text="전국 도서관으로 과학철학 책 찾아달라고 했는데 1분 넘게 기다리다가 오류만 떠요",
            defect=True,
        ))
    assert started_triage == [("budget", "measure")]
    assert o()["working"] == "triage" and o()["fix"] == "measure"
    assert len(o()["defects_pending"]) == 1 and "brief" not in o()["defects_pending"][0]

    # Run triage worker read-only -> persists brief on told/defects_pending/last_defect_brief and dispatches build.
    sent = []
    heard, asking = answers(_triage_block(VALID_BRIEF))
    with asking, \
         patch.object(oneshot_build, "send", lambda repo, stage, text, held=None: sent.append((repo, stage, text))), \
         patch.object(oneshot_build, "build_text", lambda spec: oneshot_tell.told(spec["oneshot"], "BUILD")):
        oneshot_defect_triage.run_triage("budget", followup="measure")

    assert len(heard) == 1
    assert "전국 도서관으로 과학철학 책 찾아달라고 했는데" in str(heard[0])
    assert len(sent) == 1 and sent[0][0] == "budget" and sent[0][1] == "build"
    # Builder prompt contains BOTH the owner's raw everyday words AND the structured defect-brief/1 JSON!
    assert "1분 넘게 기다리다가 오류만 떠요" in sent[0][2]
    assert "```defect-brief" in sent[0][2] and "Relay.kt" in sent[0][2]
    assert o()["told"][-1]["brief"]["schema"] == "defect-brief/1"
    assert o()["last_defect_brief"]["brief"]["user_intent"] == VALID_BRIEF["user_intent"]
    # View exposes `last_defect_brief` for inspection/evaluation.
    view = oneshot_spec.view(oneshot_spec.spec_of("budget"))
    assert view["last_defect_brief"]["brief"]["affected_requirements"] == ["R6", "R15"]


def test_triage_error_falls_back_cleanly_to_raw_build_without_stranding_defect(reviewed):  # noqa: F811
    _, head, _ = reviewed
    oneshot_spec.saved("budget", oneshot={
        "stage": "measure",
        "working": "triage",
        "stopped": None,
        "built_head": head,
        "models": {"spec": {"model": "agy:gemini-4-neon-xhigh", "effort": ""}},
        "told": [{"text": "버튼이 반응 없어요", "ts": 10.0, "stage": "measure", "defect": True}],
        "defects_pending": [{"text": "버튼이 반응 없어요", "ts": 10.0, "stage": "measure", "defect": True}],
    })
    sent = []
    with patch.object(oneshot, "turned", side_effect=RuntimeError("provider hiccup")), \
         patch.object(oneshot_build, "send", lambda repo, stage, text, held=None: sent.append((repo, stage, text))), \
         patch.object(oneshot_build, "build_text", lambda spec: oneshot_tell.told(spec["oneshot"], "BUILD")):
        oneshot_defect_triage.run_triage("budget", followup="measure")

    assert len(sent) == 1 and sent[0][1] == "build"
    assert "버튼이 반응 없어요" in sent[0][2]
    assert "```defect-brief" not in sent[0][2]


def test_triage_shutdown_sets_continue_triage_and_recovers_on_restart(reviewed):  # noqa: F811
    _, head, _ = reviewed
    oneshot_spec.saved("budget", oneshot={
        "stage": "measure",
        "working": "triage",
        "stopped": None,
        "built_head": head,
        "models": {"spec": {"model": "agy:gemini-4-neon-xhigh", "effort": ""}},
        "told": [{"text": "검색이 느려요", "ts": 11.0, "stage": "measure", "defect": True}],
        "defects_pending": [{"text": "검색이 느려요", "ts": 11.0, "stage": "measure", "defect": True}],
    })

    def stop_on_shutdown(store, *a, **kw):
        store.stop("restart", "서버가 꺼지는 중이라 멈췄다")
        return None

    sent = []
    with patch.object(oneshot, "turned", side_effect=stop_on_shutdown), \
         patch.object(oneshot_build, "send", lambda *a, **k: sent.append(a)):
        oneshot_defect_triage.run_triage("budget", followup="measure")
    assert not sent
    assert o()["stopped"]["reason"] == "restart" and o()["stopped"]["continue_triage"] == "measure"

    # Restart recovery automatically resumes triage.
    resumed = []
    with patch.object(oneshot_defect_triage, "begin", lambda repo, followup="measure": resumed.append((repo, followup))):
        oneshot_spec.continue_interrupted("budget", "")
    assert resumed == [("budget", "measure")] and o()["working"] == "triage" and o()["stopped"] is None


def test_triage_promotes_needs_design_change_to_retell_automatically(reviewed):  # noqa: F811
    _, head, _ = reviewed
    oneshot_spec.saved("budget", oneshot={
        "stage": "measure",
        "working": "triage",
        "stopped": None,
        "built_head": head,
        "models": {"spec": {"model": "agy:gemini-4-neon-xhigh", "effort": ""}},
        "told": [{"text": "집 근처 도서관에 없는 책도 추천 목록에 섞여 나와요", "ts": 12.0, "stage": "measure", "defect": True}],
        "defects_pending": [{"text": "집 근처 도서관에 없는 책도 추천 목록에 섞여 나와요", "ts": 12.0, "stage": "measure", "defect": True}],
    })
    design_brief = {
        **VALID_BRIEF,
        "needs_design_change": True,
        "design_change_reason": "T32 계약 테스트가 NOT_HELD 카드 포함을 강제하므로 M9 소장 필터 정책과 계약 테스트를 함께 정렬해야 함",
    }
    started_retell = []
    sent_build = []
    _, asking = answers(_triage_block(design_brief))
    with asking, \
         patch.object(oneshot_tell, "start", lambda store, held=None, upgrade=False: started_retell.append(store.key)), \
         patch.object(oneshot_build, "send", lambda *a, **k: sent_build.append(a)):
        oneshot_defect_triage.run_triage("budget", followup="measure")

    assert started_retell == ["spec:budget"] and not sent_build
    assert o()["last_defect_brief"]["promoted_to_retell"] is True
    assert len(o()["tell_pending"]) == 1
    assert o()["tell_pending"][0]["contract"] is True
    assert o()["tell_pending"][0]["triage_promoted"] is True
    assert "T32 계약 테스트" in o()["tell_pending"][0]["text"]
    assert o()["defects_pending"][0]["triage_promoted"] is True

    # Already-briefed `needs_design_change=True` defect (even after `defects_pending` cleared on an interrupted build)
    # also promotes automatically on `diverted`.
    oneshot_spec.saved("budget", oneshot={
        "working": None,
        "tell_pending": [],
        "defects_pending": [],
        "told": [{"text": "미소장 책 제외", "ts": 15.0, "stage": "measure", "defect": True, "brief": design_brief}],
    })
    started_again = []
    with patch.object(oneshot_tell, "start", lambda store, held=None, upgrade=False: started_again.append(store.key)):
        assert oneshot_tell.diverted(oneshot_spec.store("budget"), "build") is True
    assert started_again == ["spec:budget"]
    assert len(o()["tell_pending"]) == 1 and o()["tell_pending"][0]["contract"] is True
    assert o()["told"][0]["triage_promoted"] is True


def test_only_a_passed_metric_covering_the_defect_can_ground_a_measurement_gap():
    spec = {
        "repo": "demo",
        "requirements": [{"id": "R1", "text": "추천 결과 반환"}],
        "oneshot": {
            "profile": {},
            "design": {"modules": [], "assumptions": [], "outside": []},
            "measures": [{
                "n": 12,
                "head": "7a9257c0eba8",
                "mode": "auto",
                "status": "failed",
                "metrics": [
                    {"id": "core_recommend", "ok": True, "what": "추천 결과 반환", "requirements": ["R1"]},
                    {"id": "other_episode", "ok": False},
                ],
            }],
        },
    }
    prompt = oneshot_defect_triage.triage_text(spec, [{"text": "후속 요청이 실패하고 너무 느려요"}])
    assert "measure_gap.metric_id" in prompt and "추천 결과 반환" in prompt
    passed = oneshot_defect_triage._latest_measure_summary(spec["oneshot"])["passed"]
    gap = {"metric_id": "core_recommend", "missed_scenario": "follow-up request",
           "why_gate_passed": "only initial results checked", "required_gate_upgrade": "check follow-up results"}
    offline = {**VALID_BRIEF, "user_intent": "오프라인 회귀 검사 수정", "measure_gap": gap}
    assert oneshot_defect_triage.brief_of(offline, passed=passed) == oneshot_defect_triage.brief_of(
        {**VALID_BRIEF, "user_intent": offline["user_intent"]})
    miss = {**VALID_BRIEF, "affected_requirements": ["R1"], "measure_gap": gap}
    assert oneshot_defect_triage.brief_of(miss, passed=passed)["measure_gap"] == gap
    for unsupported in ({"metric_id": "other_episode"}, {"why_gate_passed": ""}):
        value = {**miss, "measure_gap": {**gap, **unsupported}}
        assert "measure_gap" not in oneshot_defect_triage.brief_of(value, passed=passed)



