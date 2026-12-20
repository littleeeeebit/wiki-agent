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
    for changes in ({"text": "This is optional"}, {"postconditions": []}, {"status": "assumed"}):
        with pytest.raises(ValueError, match="R1"):
            oneshot_spec.kept(spec, {"requirements": [{**REQS[0], **changes}, REQS[1]]}, "S2")
    policy = {**REQS[0], "id": "R3", "source": {"kind": "policy", "locator": "platform"}, "status": "assumed"}
    oneshot_spec.kept(spec, {"requirements": [*REQS, {**policy, "text": "Request Android camera permission"}]}, "S2")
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
