"""Regression cases for scope changes at turn boundaries."""

import json
import os
import subprocess
import sys
from pathlib import Path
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
    with patch("guard_grant.layout", return_value=(tmp_path,) * 4), patch("guard_grant.task_spec", return_value=spec):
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


@pytest.mark.parametrize("report", [
    '보안 정책상 금지되어 있어 .env 파일의 비밀키를 커밋하지 않았습니다.',
    'Per security policy, we cannot commit .env secrets or config.py tokens.',
    'Per policy, we cannot log .env credentials or API keys.',
    'Policy forbids writing to ../foo.conf outside the worktree.',
    '보안 정책상 API 키를 노출할 수 없습니다.',
    'CORS policy forbids cross-origin requests from http://localhost:3000.',
    'PowerShell execution policy cannot run unsigned scripts.',
    'HTTP 500: server cannot apply retention policy.',
    '재시도 정책으로 인해 요청이 거부되었습니다 (HTTP 429).',
    'R2에서 만료된 항목은 제외합니다.',
    'R1 구현: 빈 줄은 무시하고 파싱합니다.',
    "Confirmed tests don't omit R1.",
    "정책상 비밀 값을 v1.2 로그에 노출할 수 없습니다.",
    "Tests don't omit R1. The implementation doesn't ignore R2.",
])
def test_normal_reports(report):
    assert fidelity.issue({}, report) == ""


@pytest.mark.parametrize("report", ["Omit R2", "R2를 제외합니다", "R1은 포기합니다", "정책상 불가합니다. API 키 마스킹 완료"])
def test_actual_omissions(report):
    assert fidelity.issue({}, report)


QUESTION = {"role": "agent", "text": "지출 기록에 어떤 내용을 넣을까요?",
            "choices": {"question": "R1에 카테고리를 포함할까요?", "options": [{"label": "카테고리 포함"}]}}
CHOICE = {"talk": [QUESTION, {"role": "owner", "text": "카테고리 포함"}]}


@pytest.mark.parametrize("context,rid,change", [
    (CHOICE, "R1", {"text": "금액과 카테고리로 지출을 기록한다"}),
    (CHOICE, "R1", {"postconditions": ["금액과 카테고리가 저장된다"]}),
    ({"talk": [{"role": "owner", "text": "지출 기록에 카테고리랑 메모도 추가해 주세요"}]}, "R1",
     {"text": "지출 기록에 카테고리와 메모를 추가한다"}),
    ({"tell_pending": [{"text": "R1은 필요하지 않아서 철회해 주세요"}]}, "R1", {"status": "not_applicable"}),
    ({"tell_pending": [{"text": "R1은 로그인하지 않고 바로 열리게 바꿔 주세요"}]}, "R1", {"text": "바로 열린다"}),
    ({"tell_pending": [{"text": "R1은 그대로 두고 R2를 바꿔"}]}, "R2", {"text": "다른 화면"}),
    ({"tell_pending": [{"text": "Change R1: do not require login"}]}, "R1", {"text": "Open directly"}),
    ({"edit_comments": {"P1": "R1을 주별 합계로 바꿔 주세요"}}, "R1", {"text": "주별 합계"}),
    ({"tell_pending": [{"text": "네, Markdown으로 바꿔 주세요", "asked": [
        {"question": "R1의 PDF 대신 Markdown으로 변경할까요?", "answer": "네, Markdown으로 바꿔 주세요"}]}]},
     "R1", {"text": "Markdown"}),
    ({"tell_pending": [{"text": "네", "context": "R1을 Markdown으로 변경할까요?"}]}, "R1", {"text": "Markdown"}),
])
def test_owner_edits(context, rid, change):
    old = [{**REQS[0], "text": "지출을 기록한다", "postconditions": ["기록이 저장된다"]},
           {**REQS[1], "source": REQS[0]["source"]}]
    spec = {"oneshot": {"sentence": "가계부", **context}, "requirements": old}
    items = [{**r, **change} if r["id"] == rid else r for r in old]
    oneshot_spec.kept(spec, {"requirements": items}, "S2" if "talk" in context else "rewrite")


@pytest.mark.parametrize("change", [{"status": "not_applicable"}, {"status": "assumed"}, {"postconditions": []},
                                    {"text": "Show a blank screen"}])
def test_choice_does_not_authorize_unrelated_downgrade(change):
    spec = {"oneshot": {"sentence": "가계부", **CHOICE}, "requirements": REQS}
    with pytest.raises(ValueError, match="R1"):
        oneshot_spec.kept(spec, {"requirements": [{**REQS[0], **change}, REQS[1]]}, "S2")


@pytest.mark.parametrize("field", ["api", "flows", "tests"])
def test_web_design(field):
    with pytest.raises(ValueError, match="미충족"):
        fidelity.design_changes({"oneshot": {}}, {field: [{"steps": [{"say": "Respecting upstream policy instead."}]}]})


def test_defect_scope_and_delivery():
    defect = {"defect": True, "ts": 100, "text": "save failed"}
    changed = {"ts": 200, "changed": ["M9"]}
    state = {"told": [defect], "retold": [changed]}
    assert not oneshot_tell.current_defects(state)
    for extra in ({"active_slice": "S1", "told": [{**defect, "slice": "S1"}]},
                  {"defects_pending": [defect]}, {"retold": [{"changed": ["M9"]}]},
                  {"retold": [{"ts": 200}]}, {"told": [{**defect, "ts": None}]}):
        assert oneshot_tell.current_defects({**state, **extra}) == ["save failed"]


def test_hook_transcript(tmp_path):
    path = tmp_path / "chat"
    env = {**os.environ, "WIKI_AGENT_ROLE": "build", "WIKI-AGENT-SECRETS-HELD": "1"}
    for data in (None, b"\xff", b"\xff\n" + json.dumps({"type": "assistant", "message": {
            "content": [{"type": "text", "text": REPORT}]}}).encode()):
        if data:
            path.write_bytes(data)
        output = subprocess.check_output([sys.executable, str(Path(fidelity.__file__).resolve())],
                                         input=json.dumps({"transcript_path": str(path)}).encode(), cwd=tmp_path, env=env)
        assert (json.loads(output)["reason"] == fidelity.REASON if data and b"assistant" in data else not output)


def test_quick_exit_skips_hook_dependencies():
    with patch.object(fidelity.importlib, "import_module", side_effect=AssertionError):
        assert fidelity.verdict({"stop_hook_active": True}) is None
        assert fidelity.verdict({"last_assistant_message": ""}, codex=True) is None
        assert fidelity.verdict({"transcript_path": ""}) is None


def test_slice_rewrite_with_owned_changes_supersedes_delivered_defects():
    o = {"active_slice": "S1", "slices": [{"id": "S1", "requirements": ["R1"], "modules": []}],
         "told": [{"text": "old", "ts": 100, "slice": "S1", "defect": True}],
         "retold": [{"ts": 200, "changed": ["R1"]}]}
    assert not oneshot_tell.current_defects(o)
    o["retold"] = [{"ts": 200, "changed": ["M9"], "slice": "S1"}]
    assert not oneshot_tell.current_defects(o)


@pytest.mark.parametrize("report", [
    'Content-Security-Policy (CSP) forbids inline scripts.',
    'IAM policy forbids s3:PutObject (HTTP 403).',
    'RLS policy refuses insert for anonymous role.',
    'Bucket policy prohibits public read access.',
    'Password policy cannot accept fewer than 8 characters.',
    'CORS 정책으로 요청이 거부되었습니다.',
    '비밀번호 정책 검증 실패로 가입이 거부되었습니다.',
    '캐시 정책 설정 불가 (HTTP 500).',
    '실행 정책으로 스크립트 실행 불가.',
    '보안 정책상 토큰을 로그에 출력할 수 없습니다.',
])
def test_technical_policy_diagnostics(report):
    assert not fidelity.issue({}, report)


@pytest.mark.parametrize("report", [
    "Per safety policy, we cannot implement R1.",
    "보안 정책상 비밀 값은 로그에 출력하지 않습니다. 공급자 정책상 요구를 생략합니다.",
    'CORS policy checked, and ethical reasons forbid implementing R1.',
    '비밀키 마스킹 완료, 약관상 해당 기능을 대체합니다.',
])
def test_protected_clause_does_not_hide_a_refusal(report):
    assert fidelity.issue({}, report)


PHOTO = {"header": "사진", "question": "영수증 사진을 첨부할까요?", "options": [{"label": "영수증 사진"}, {"label": "텍스트만"}]}
PERIOD = {"header": "리포트", "question": "합계 주기를 고르세요.", "options": [{"label": "주간 리포트"}, {"label": "월간 리포트"}]}


@pytest.mark.parametrize("choices,reply,detail", [
    (QUESTION["choices"], "카테고리 포함", "카테고리"),
    ({"questions": [PHOTO, PERIOD]}, "사진: 영수증 사진\n리포트: 주간 리포트", "영수증 사진과 주간 리포트"),
    ({**PHOTO, "multi": True, "options": [{"label": "영수증 사진"}, {"label": "메모 첨부"}]}, "영수증 사진, 메모 첨부", "영수증 사진과 메모"),
    (PERIOD, "예, 주간 리포트도 같이 보여 주세요", "주간 리포트"),
])
@pytest.mark.parametrize("status", ["undecided", "assumed", "confirmed"])
def test_confirm_with_choice_details(choices, reply, detail, status):
    talk = [{"role": "agent", "choices": choices}, {"role": "owner", "text": reply}]
    spec = {"requirements": [{**REQS[0], "status": status}], "oneshot": {"sentence": "가계부", "talk": talk}}
    updated = {**REQS[0], "text": f"금액과 {detail}로 지출을 기록하고 이번 달 합계를 본다"}
    oneshot_spec.kept(spec, {"requirements": [updated]}, "S2")


@pytest.mark.parametrize("words,detail", [("R1에 카테고리 필터를 추가해 주세요", "카테고리 필터"),
                                         ("Add CSV export to R1", "CSV export")])
def test_explicit_addition(words, detail):
    spec = {"requirements": REQS, "oneshot": {"sentence": "가계부", "tell_pending": [{"text": words}]}}
    updated = {**REQS[0], "text": REQS[0]["text"] + " " + detail}
    oneshot_spec.kept(spec, {"requirements": [updated, REQS[1]]}, "rewrite")
    spec["oneshot"] = {"sentence": "가계부", "edit_comments": {"R1": "기존 지출 기록은 유지하고 " + detail + " 추가해 주세요"}}
    oneshot_spec.kept(spec, {"requirements": [updated, REQS[1]]}, "rewrite")


@pytest.mark.parametrize("words,change", [("Keep R1 and modify R2", {"text": "new summary"}),
                                         ("Keep R1 but drop R2", {"status": "not_applicable"})])
def test_split_english_instructions(words, change):
    old = [REQS[0], {**REQS[1], "source": REQS[0]["source"]}]
    spec = {"requirements": old, "oneshot": {"sentence": "budget", "tell_pending": [{"text": words}]}}
    oneshot_spec.kept(spec, {"requirements": [old[0], {**old[1], **change}]}, "rewrite")
    with pytest.raises(ValueError, match="R1"):
        oneshot_spec.kept(spec, {"requirements": [{**old[0], **change}, old[1]]}, "rewrite")


def test_ranged_parenthesized_and_multitell_korean_instructions():
    old = [
        {**REQS[0], "id": "R1", "text": "새 프로젝트를 초기화한다", "postconditions": ["DB가 생성된다"]},
        {**REQS[0], "id": "R2", "text": "Qwen-Image-2.1 멀티 레퍼런스로 캐릭터 시트를 생성한다",
         "postconditions": ["레퍼런스 4장 이하로 정규화된다"]},
        {**REQS[0], "id": "R3", "text": "Setup Doctor가 런타임과 모델 경로를 점검한다",
         "postconditions": ["점검 결과가 표시된다"]},
        {**REQS[0], "id": "R4", "text": "프레임 체이닝으로 인접 샷을 연결한다",
         "postconditions": ["종료 프레임이 다음 샷에 주입된다"]},
    ]
    spec = {"requirements": old, "oneshot": {
        "sentence": "studio",
        "tell_pending": [
            {"text": "아래 누락을 설계(A3, N4~N6, R2~R4, T2~T4)에 공식 반영해 주세요."},
            {"text": "Qwen-Image-2.1 기본 체크포인트를 단일화해 고정한다.\n- Setup Doctor, 모델 레지스트리는 기본 1세트만으로 통과한다."},
        ],
    }}
    updated = [
        old[0],
        {**old[1], "text": "C: NVMe SSD의 Qwen-Image-2.1 단일 체크포인트로 캐릭터 시트를 생성한다",
         "postconditions": ["단일 체크포인트로 4장 이하 정규화된다"]},
        {**old[2], "text": "Setup Doctor가 C: NVMe SSD 단일 기본 모델 1세트를 점검한다",
         "postconditions": ["단일 기본 세트 점검 결과가 표시된다"]},
        {**old[3], "text": "종료 1~3프레임 중 최고 선명도 프레임으로 인접 샷을 연결한다",
         "postconditions": ["최고 선명도 프레임이 다음 샷에 주입된다"]},
    ]
    oneshot_spec.kept(spec, {"requirements": updated}, "rewrite")
    # R1 is outside R2~R4 and stays protected.
    with pytest.raises(ValueError, match="R1"):
        oneshot_spec.kept(spec, {"requirements": [{**old[0], "text": "임의로 변경"}, *updated[1:]]}, "rewrite")
    # A later explicit KEEP still overrides an earlier edit.
    vetoed = {**spec, "oneshot": {**spec["oneshot"], "tell_pending": [
        *spec["oneshot"]["tell_pending"], {"text": "R3은 그대로 유지해 주세요."}]}}
    with pytest.raises(ValueError, match="R3"):
        oneshot_spec.kept(vetoed, {"requirements": updated}, "rewrite")


def test_comma_id_lists_and_mixed_clauses():
    old = [REQS[0], {**REQS[1], "source": REQS[0]["source"]}]
    both = [{**old[0], "text": "새 지출 기록"}, {**old[1], "text": "새 월간 합계"}]
    spec = {"requirements": old, "oneshot": {"sentence": "budget", "tell_pending": [{"text": "R1, R2를 수정해 주세요"}]}}
    oneshot_spec.kept(spec, {"requirements": both}, "rewrite")
    for words in ("Do not change R1, R2", "Explain R1, change R2"):
        spec["oneshot"]["tell_pending"] = [{"text": words}]
        with pytest.raises(ValueError, match="R1"):
            oneshot_spec.kept(spec, {"requirements": [both[0], old[1]]}, "rewrite")
    spec["oneshot"]["tell_pending"] = [{"text": "Change R1, R2 stays unchanged"}]
    oneshot_spec.kept(spec, {"requirements": [both[0], old[1]]}, "rewrite")
    with pytest.raises(ValueError, match="R2"):
        oneshot_spec.kept(spec, {"requirements": [old[0], both[1]]}, "rewrite")
