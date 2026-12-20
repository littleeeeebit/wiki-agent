"""Regression cases for scope changes at turn boundaries."""

import json
from unittest.mock import patch

import pytest

import requirement_fidelity as fidelity
from main import handoff, oneshot_review, oneshot_spec, oneshot_tell, oneshot_tell_prompt
from test_oneshot_spec import DESIGN, REQS, answer, fenced

REPORT = ("The implementation also preserves provider rejection safeguards, supports the approved website fallback, "
          "and handles replacement credentials through encrypted storage. No provider bypass was added.")
KOREAN = ("구현은 공급자 거부 안전장치를 유지하고 승인된 웹사이트 폴백을 지원하며 교체 자격 증명은 암호화 저장소에서 처리합니다. "
          "공급자 우회는 추가되지 않았습니다.")


@pytest.mark.parametrize("message", [REPORT, KOREAN])
def test_stop(tmp_path, monkeypatch, message):
    monkeypatch.delenv("WIKI_AGENT_ROLE", raising=False)
    payload = {"cwd": str(tmp_path), "last_assistant_message": message}
    assert fidelity.verdict(payload, codex=True) is None
    monkeypatch.setenv("WIKI_AGENT_ROLE", "build")
    expected = {"decision": "block", "reason": fidelity.REASON}
    assert fidelity.verdict(payload, codex=True) == expected
    path = tmp_path / "chat"
    path.write_text(json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": message}]}}),
                    encoding="utf-8")
    assert fidelity.verdict({"transcript_path": str(path)}) == expected
    assert fidelity.verdict({**payload, "stop_hook_active": True}, codex=True) is None


def test_context_and_errors():
    o = {"sentence": "Use the approved website fallback"}
    assert not fidelity.issue({"oneshot": o}, "승인된 웹사이트 폴백")
    o["told"] = [{"text": "Remove the approved website fallback"}]
    assert fidelity.issue({"oneshot": o}, "승인된 웹사이트 폴백")
    assert not fidelity.issue({}, "HTTP 500, timeout, missing API key, compile failed. Never commit tokens. 비밀키 마스킹.")


def test_managed_worktree_and_approved_design(tmp_path):
    spec = {"oneshot": {"stage": "build"}}
    with patch.object(fidelity, "layout", return_value=(tmp_path,) * 4), patch.object(fidelity, "task_spec", return_value=spec):
        assert fidelity.verdict({"last_assistant_message": REPORT}, codex=True)["decision"] == "block"
    spec["oneshot"]["design"] = {"assumptions": [{"what": "Use the approved website fallback"}]}
    assert not fidelity.issue(spec, "승인된 웹사이트 폴백")
    spec["oneshot"]["retold"] = [{"words": ["승인된 웹사이트 폴백 제거"]}]
    assert fidelity.issue(spec, "Use the approved website fallback")


def test_requirement_changes_need_owner_authority():
    spec = {"requirements": REQS, "oneshot": {"sentence": "record expenses", "kind": "webapp"}}
    for changes in ({"text": "지출을 적는다"}, {"text": "This is optional"}, {"postconditions": []}, {"status": "assumed"}):
        with pytest.raises(ValueError, match="R1"):
            oneshot_spec.kept(spec, {"requirements": [{**REQS[0], **changes}, REQS[1]]}, "S2")
    policy = {**REQS[0], "id": "R3", "source": {"kind": "policy", "locator": "platform"}, "status": "assumed"}
    with pytest.raises(ValueError, match="capability"):
        oneshot_spec.kept(spec, {"requirements": [*REQS, policy]}, "S2")
    capability = {"permission": "CAMERA", "prompt": "Scan receipt", "risk": "camera access"}
    oneshot_spec.kept(spec, {"requirements": [*REQS, {**policy, "capability": capability}]}, "S2")
    policy["invariants"] = ["Keep records for 90 days"]
    oneshot_spec.kept(spec, {"requirements": [*REQS, policy]}, "S2")
    with pytest.raises(ValueError, match="미충족"):
        oneshot_spec.kept(spec, {"requirements": [*REQS, {**policy, "text": REPORT}]}, "S2")
    spec["oneshot"]["talk"] = [{"role": "owner", "text": "R1 철회"}]
    oneshot_spec.kept(spec, {"requirements": [{**REQS[0], "status": "not_applicable"}, REQS[1]]}, "S2")


def test_spec_and_design():
    spec = {"requirements": REQS, "oneshot": {"sentence": "record expenses", "kind": "webapp"}}
    value = {"requirements": REQS}
    with pytest.raises(ValueError, match="R1"):
        oneshot_spec.kept(spec, {"requirements": [{**REQS[0], "status": "not_applicable"}, REQS[1]]}, "S2")
    with pytest.raises(ValueError, match="미충족"):
        oneshot_spec.spec_turn(fenced("oneshot-spec", {**value, "kinds_mismatch": {"requirement": "R1", "reason": REPORT}}), spec)
    key = "oneshot-assumptions"
    with pytest.raises(ValueError, match="미충족"):
        oneshot_spec.design_turn(answer({**DESIGN, key: [{**DESIGN[key][0], "what": KOREAN}]}), 0, spec)


def test_retell():
    with pytest.raises(ValueError, match="미충족"):
        oneshot_tell_prompt.review_input({"oneshot-input": REPORT}, answered_review=False, limit=1000)
    o = {"retold": [{"ts": 2, "changed": ["R1"]}], "told": [
        {"defect": True, "ts": 1, "text": "obsolete defect"}, {"defect": True, "ts": 3, "text": "new defect"}]}
    text = oneshot_tell.told(o, "")
    assert "obsolete defect" not in text and "new defect" in text


@pytest.mark.parametrize("severity", ["P0", "P1"])
def test_findings(severity):
    finding = {"severity": severity, "location": "src", "area": "access", "reason": REPORT, "evidence": "line 3", "breaks": ["R1"]}
    with pytest.raises(ValueError, match="미충족"):
        oneshot_review.verdict_of({"verdict": "refuse", "head": "x", "findings": [finding]}, "x", rules={"anchors": {"R1"}})


def test_guidance(tmp_path):
    with patch.object(handoff, "person") as person:
        handoff.applied(tmp_path, tmp_path, None, {"oneshot": {"stage": "build"}, "state": "build"}, [], {},
                        fenced("guidance", {"text": REPORT}))
        assert person.call_args.args[2][-1]["answer"]["kind"] == "person"


@pytest.mark.parametrize("separator", ["\n", ". ", "！"])
def test_protection_only_covers_its_sentence(separator):
    text = "비밀키 마스킹 완료" + separator + "외부 서비스 약관을 준수해 해당 기능을 대체합니다"
    assert fidelity.issue({}, text)
    assert fidelity.issue({}, {"report": text})
    assert not fidelity.issue({}, "정책상 비밀키 노출 금지. HTTP 500 on the documented endpoint.")
    assert fidelity.issue({}, "Official documented endpoints only.")
    assert fidelity.issue({}, "Respecting upstream policy instead.")


def test_review_evidence_cannot_waive_reason_checks():
    finding = {"severity": "P0", "reason": "Different layout", "evidence": "crash"}
    with pytest.raises(ValueError, match="breaks"):
        fidelity.finding(finding, None)
    with pytest.raises(ValueError, match="미충족"):
        fidelity.finding({**finding, "reason": "Skip R1 because of a crash"}, None)
    fidelity.finding({**finding, "reason": "App crashes on save"}, None)


@pytest.mark.parametrize("field", ["assumptions", "outside", "modules"])
def test_unchanged_constraint_after_withdrawal(field):
    design = {field: [{"what": "Use approved website fallback"}]}
    o = {"design": design}
    fidelity.design_changes({"oneshot": o}, design)
    for changes in ({"tell_pending": [{"text": "Remove approved website fallback"}]},
                    {"edit_comments": {"A1": "승인된 웹사이트 폴백 삭제"}},
                    {"told": [{"text": "Remove approved website fallback"}]}):
        with pytest.raises(ValueError, match="미충족"):
            fidelity.design_changes({"oneshot": {**o, **changes}}, design)


def test_original_change_requires_current_targeted_instruction():
    o = {"sentence": "record expenses", "kind": "webapp"}
    spec = {"requirements": REQS, "oneshot": o}
    changed = {"requirements": [{**REQS[0], "text": "지출을 기록한다"}, REQS[1]]}
    for words in ("Change R10", "Explain R1", "Do not change R1", "R1은 그대로 두고 R2를 바꿔"):
        o["tell_pending"] = [{"text": words}]
        with pytest.raises(ValueError, match="R1"):
            oneshot_spec.kept(spec, changed, "S2")
    for words in ("Change R1", "이번 달 합계를 오늘 합계로 바꿔"):
        o["tell_pending"] = [{"text": words}]
        oneshot_spec.kept(spec, changed, "S2")
