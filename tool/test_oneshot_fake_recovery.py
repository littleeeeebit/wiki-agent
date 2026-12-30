"""Tests for pinned-fake auto-recovery, decision cards, upstream slice fixes, and stop policy."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import HTTPException

from main import (
    oneshot,
    oneshot_build,
    oneshot_fake,
    oneshot_fake_api,
    oneshot_fix,
    oneshot_research,
    oneshot_review,
    oneshot_slice,
    oneshot_spec,
    oneshot_stop_policy,
    oneshot_tell,
    specs,
)
from oneshot_fixtures import git
from test_main import no_machine_settings  # noqa: F401
from test_oneshot_review import FAKE, P1, answers, approved, committed, o, reviewed, verdict  # noqa: F401
from test_oneshot_spec import world  # noqa: F401


def _sibling_p1(loc: str = "app/budget.py:12", area: str = "retry limit") -> dict:
    return {
        **P1,
        "location": loc,
        "reason": "HTTP 429 재시도 누락",
        "evidence": "12행에서 즉시 예외를 던진다",
        "area": area,
        "breaks": ["R1"],
    }


def _seed_slice_world(tmp_path: Path, reviewed_fixture) -> tuple[Path, str]:
    tree, _, _ = reviewed_fixture
    s1_test = tree / "tests" / "test_s1.py"
    s1_helper = tree / "tests" / "support_relay.py"
    s2_test = tree / "test_budget.py"
    s1_test.parent.mkdir(parents=True, exist_ok=True)
    s1_test.write_text("def test_s1():\n    assert True\n", encoding="utf-8")
    s1_helper.write_text("class SyntheticRelay:\n    pass\n", encoding="utf-8")
    s2_test.write_text("def test_budget():\n    assert True\n", encoding="utf-8")
    git(tree, "add", "tests/test_s1.py", "tests/support_relay.py", "test_budget.py")
    git(tree, "commit", "-m", "slices")
    head = git(tree, "rev-parse", "HEAD")

    s1 = {
        "id": "S1", "title": "Core", "modules": ["M1"], "requirements": ["R1"], "depends_on": [],
        "verify": {"smoke": [], "measure": []}, "status": "merged", "stage": "merged",
        "contract": ["tests/test_s1.py", "tests/support_relay.py"],
        "cases": [["tests.test_s1", "test_s1", "tests/test_s1.py"]],
        "runner": "pytest -q {report}", "runner_root": "", "gate": {"command": "pytest", "passed": True},
        "head": head, "tests_head": head, "merge": {"commit": head, "at": 10.0},
    }
    s2 = {
        "id": "S2", "title": "Search", "modules": ["M1"], "requirements": ["R1"], "depends_on": ["S1"],
        "verify": {"smoke": [], "measure": []}, "status": "review", "stage": "review",
        "worktree": str(tree), "branch": "oneshot-initial-s2", "base": head, "slice_base": head,
        "head": head, "tests_head": head, "contract": ["test_budget.py"],
        "cases": [["test_budget", "test_budget", "test_budget.py"]],
        "runner": "pytest -q {report}", "runner_root": "", "gate": {"command": "pytest", "passed": True},
        "measures": [approved(head)], "reviews": [], "answers": [], "rulings": {},
    }
    spec = specs.load("budget", oneshot.BRANCH)
    spec["oneshot"]["slices"] = [s1, s2]
    spec["oneshot"]["active_slice"] = "S2"
    spec["oneshot"]["fixes"] = []
    specs.save(spec)
    return tree, head


def _cross_slice_review(tmp_path, fixture, *, empty=True):
    tree, head = _seed_slice_world(tmp_path, fixture)
    spec = oneshot_spec.raw("budget")
    o = spec["oneshot"]
    prior, active = o["slices"]
    prior.update(modules=["P1"], tests=["T7", "T8"], runner_root="tests", cases=[
        ["suite", "test_s1[case]", "test_s1.py"], ["suite", "unrelated_s1_case", "test_s1.py"]])
    active.update(modules=["P2"], tests=["T3"], working="review")
    active["gate"]["head"] = head
    if empty:
        active.update(tests=[], cases=[], contract=[])
    template = o["design"]["tests"][0]
    o["design"]["tests"] = [
        dict(template, id="T7", test_name="test_s1", depends_on=["P1", "P2"], given="approved simulation"),
        dict(template, id="T8", test_name="unrelated_s1_case", depends_on=["P1", "R1"]),
        dict(template, id="T3", test_name="test_budget", depends_on=["P2"]),
    ]
    specs.save(spec)
    return tree, head, {**FAKE, "file": "tests/test_s1.py", "location": "tests/test_s1.py:1", "breaks": ["T7", "P2"]}


def test_review_without_local_tests_accepts_a_related_merged_case(tmp_path, reviewed):  # noqa: F811
    _, head, finding = _cross_slice_review(tmp_path, reviewed)
    sibling = _sibling_p1(area=finding["area"])
    heard, ask = answers(verdict(head, "refuse", finding, sibling))
    with oneshot_slice.at("S2"), ask:
        oneshot_review.review("budget")
        lane = oneshot_spec.spec_of("budget")["oneshot"]
        assert lane["stopped"]["reason"] == "fake", lane.get("stopped")
        card = lane["stopped"]["fake_review"]
        assert (card["owner_slice"], card["other_indices"]) == ("S1", [1])
        assert not lane["contract"] and not lane["tests"] and lane["measures"] == [approved(head)]
        assert len(heard) == 1
        text = heard[0][1]
        assert "T7" in text and "approved simulation" in text and "tests/test_s1.py" in text
        assert "T8" not in text and "unrelated_s1_case" not in text
        oneshot_fake_api.fake_decision("budget", oneshot_fake_api.FakeDecision(action="keep_active", head=head))
        sent = reviewed[2]
        assert len(sent) == 1 and sent[0][1] == "build" and _sibling_p1()["reason"] in sent[0][2]


def test_explicit_design_conflict_requires_a_decision_before_rewriting(reviewed):  # noqa: F811
    tree, _, sent = reviewed
    head = committed(tree, "test_budget.py")
    _, ask = answers(verdict(head, "refuse", {**FAKE, "design_conflict": True}, P1))
    with ask:
        oneshot_review.review("budget")
    card = o()["stopped"]["fake_review"]
    assert not sent and not card["auto_attempted"] and card["other_indices"] == [1]
    assert card["items"][0]["design_conflict"]


def test_merged_ids_are_bound_to_their_case_and_never_expand_normal_anchors(tmp_path, reviewed):  # noqa: F811
    tree, head, finding = _cross_slice_review(tmp_path, reviewed, empty=False)
    with oneshot_slice.at("S2"):
        spec = oneshot_spec.spec_of("budget")
        rules = oneshot_review.ruled(spec, tree, head)
        assert rules["tests"] == {"T3"} and "T7" not in rules["anchors"]
        rules.update(spec=spec, seen=tree, contract=spec["oneshot"]["contract"])

        def validate(f):
            return oneshot_review.verdict_of({"verdict": "refuse", "head": head, "findings": [f]}, head, rules=rules)

        assert validate({**finding, "file": "./tests/test_s1.py"})["findings"][0]["owner_slice"] == "S1"
        for bad in ({**finding, "breaks": ["T3"]}, {**finding, "breaks": ["T7", "T8"]},
                    {**finding, "file": "test_budget.py"}, {**finding, "file": "tests/support_relay.py"},
                    {**finding, "file": "budget_app.py"}, {**P1, "breaks": ["T7"]}):
            with pytest.raises(ValueError, match="breaks"):
                validate(bad)
        with pytest.raises(ValueError, match="T7"):
            validate({**finding, "breaks": ["R1"]})
        assert validate({**FAKE, "breaks": ["T3"]})["findings"][0]["pinned"]


def test_two_invalid_reviews_keep_both_reasons(tmp_path, reviewed):  # noqa: F811
    _, head, finding = _cross_slice_review(tmp_path, reviewed)
    heard, ask = answers(*(verdict(head, "refuse", {**finding, "breaks": ids}) for ids in (["T8"], ["P2"])))
    with oneshot_slice.at("S2"), ask:
        oneshot_review.review("budget")
        stop = oneshot_spec.spec_of("budget")["oneshot"]["stopped"]
        assert len(heard) == 2 and stop["reason"] == "block"
        assert "T8" in stop["detail"] and "T7" in stop["detail"]


def test_each_owner_gets_a_separate_decision_and_ordinary_findings_survive(reviewed):  # noqa: F811
    _, head, sent = reviewed
    upstream = [{**FAKE, "area": sid, "file": f"{sid}.py", "owner_slice": sid, "owner_is_case_file": True}
                for sid in ("S1", "S5")]
    local = {**FAKE, "pinned": True}
    builder = {**FAKE, "area": "own test", "file": "own.py", "pinned": False}
    found = {"head": head, "verdict": "refuse", "findings": [local, *upstream, P1, builder]}
    action = oneshot_fake.plan_review_action(oneshot_spec.spec_of("budget"), [found], found)
    card = action["fake_review"]
    assert card["owner_slice"] == "S1" and card["other_indices"] == [3, 4]
    oneshot_spec.store("budget").put(reviews=[found], working=None, stopped={
        "reason": "fake", "state": "review", "detail": action["detail"], "fake_review": card})

    def decide(owner):
        return oneshot_fake_api.fake_decision("budget", oneshot_fake_api.FakeDecision(
            action="keep_active" if owner else "keep", head=head, owner_slice=owner))

    view = decide("S1")["fake_review"]
    assert view["owner_slice"] == "S5" and view["remaining_count"] == 1
    with pytest.raises(HTTPException, match="바뀌었습니다"):
        decide("S1")
    view = decide("S5")["fake_review"]
    assert view["kind"] == "repeat" and view["items"][0]["file"] == local["file"]
    assert not sent
    decide(None)
    assert len(sent) == 1 and sent[0][1] == "build"
    assert P1["reason"] in sent[0][2] and "own.py" in sent[0][2]


def test_auto_fake_recovery_preserves_sibling_findings_through_build_turn(reviewed):  # noqa: F811
    tree, _, sent = reviewed
    head = committed(tree, "test_budget.py")
    sibling = _sibling_p1()
    _, asking = answers(verdict(head, "refuse", FAKE, sibling))
    with asking:
        oneshot_review.review("budget")

    assert o()["stage"] == "tests" and o()["working"] == "tests" and o().get("stopped") is None
    ff = o()["fake_fix"]
    assert ff["target_files"] == ["test_budget.py"] and ff["other_indices"] == [1]
    assert sent and sent[-1][1] == "tests" and "test_budget.py" in sent[-1][2]

    # Simulate `tested()` finishing: `fake_fix` moves sibling indices into `pending_review_findings`.
    oneshot_spec.saved("budget", oneshot={
        "stage": "build", "working": None, "tests_head": head,
        "fake_fix": None, "fix": "review",
        "pending_review_findings": {"head": ff["head"], "indices": ff["other_indices"]},
    })
    turn = oneshot_tell.next_build(oneshot_spec.spec_of("budget"))
    assert "HTTP 429 재시도 누락" in turn and "the translation API" not in turn
    assert getattr(turn, "refusal")["sent"] == [1]


def test_fake_decision_rewrite_and_keep_with_legacy_reconstruction_and_trapped_defects(reviewed):  # noqa: F811
    tree, _, sent = reviewed
    head = committed(tree, "test_budget.py")
    sibling = _sibling_p1()
    review_entry = {
        "verdict": "refuse", "head": head, "ts": 200.0,
        "findings": [{**FAKE, "pinned": True}, sibling],
    }
    early_defect = {"text": "이전 결함", "stage": "build", "ts": 100.0, "defect": True}
    trapped_defect = {"text": "가짜 멈춤 복붙", "stage": "review", "ts": 250.0, "defect": True}
    # Legacy shape: no `stopped["fake_review"]` key.
    oneshot_spec.saved("budget", oneshot={
        "stage": "review", "working": None, "reviews": [review_entry],
        "defects_pending": [early_defect, trapped_defect],
        "stopped": {"reason": "fake", "state": "review", "detail": "고정한 계약 테스트에 가짜가 있어 빌드가 고칠 수 없다"},
    })

    view = oneshot_spec.view(oneshot_spec.spec_of("budget"))
    assert view["stop_policy"]["decision_required"] is True
    assert view["stop_policy"]["can_resume"] is False
    assert view["fake_review"]["kind"] == "repeat"
    assert view["fake_review"]["trapped_defects_count"] == 1
    assert view["fake_review"]["other_count"] == 1

    # Rewrite with note clears trapped post-review defect, keeps earlier defect, and passes note into tests prompt.
    oneshot_fake_api.fake_decision("budget", oneshot_fake_api.FakeDecision(
        action="rewrite", head=head, note="실제 API 로 호출하세요",
    ))
    assert o()["stage"] == "tests" and o().get("stopped") is None
    assert o()["defects_pending"] == [early_defect]
    assert "실제 API 로 호출하세요" in sent[-1][2]

    # Put back on legacy fake stop without sibling findings -> `keep` saves ruling and starts review.
    trapped_after = {"text": "가짜 멈춤 복붙", "stage": "review", "ts": 350.0, "defect": True}
    oneshot_spec.saved("budget", oneshot={
        "stage": "review", "working": None, "defects_pending": [trapped_after],
        "reviews": [{"verdict": "refuse", "head": head, "ts": 300.0, "findings": [{**FAKE, "pinned": True}]}],
        "stopped": {"reason": "fake", "state": "review", "detail": "legacy fake"},
    })
    with patch.object(oneshot_review, "begin") as begin_review:
        oneshot_fake_api.fake_decision("budget", oneshot_fake_api.FakeDecision(
            action="keep", head=head, note="오류 주입 하네스입니다",
        ))
    assert begin_review.called
    assert o()["defects_pending"] == []
    assert o()["fake_rulings"][FAKE["area"]][FAKE["file"]]["note"] == "오류 주입 하네스입니다"
    assert oneshot_review.ruled_out(o(), FAKE)
    assert not oneshot_review.ruled_out(o(), {**FAKE, "file": "another.py"})
    assert not oneshot_review.ruled_out(o(), {**FAKE, "severity": "P0"})

    # A future fake P1 on that file is rejected by `held()`.
    with pytest.raises(ValueError, match="주인이"):
        oneshot_review.held(FAKE, oneshot_review.ruled(oneshot_spec.spec_of("budget"), tree, head))


@pytest.mark.parametrize("already_replaced", [False, True])
def test_keep_preserves_same_area_implementation_conflict(reviewed, already_replaced):  # noqa: F811
    tree, _, sent = reviewed
    head = committed(tree, "test_budget.py")
    sibling = _sibling_p1(area=FAKE["area"])
    oneshot_spec.saved("budget", oneshot={
        "stage": "review", "working": None,
        "replaced": [sibling["area"]] if already_replaced else [],
        "reviews": [{"verdict": "refuse", "head": head, "ts": 100.0, "findings": [{**FAKE, "pinned": True}, sibling]}],
        "stopped": {"reason": "fake", "state": "review", "detail": "legacy fake"},
    })
    oneshot_fake_api.fake_decision("budget", oneshot_fake_api.FakeDecision(action="keep", head=head, note="예외 허용"))
    if already_replaced:
        assert not sent and o()["stage"] == "conflict"
        assert [f["reason"] for f in o()["conflicts"][0]["findings"]] == [sibling["reason"]]
        return
    assert o()["stage"] == "build" and o()["working"] == "build"
    assert sent and sent[-1][1] == "build" and "HTTP 429 재시도 누락" in sent[-1][2]

    # Refusing the replacement still needs the owner's ruling on the implementation.
    refused = {"head": head, "verdict": "refuse", "findings": [sibling]}
    state = {**o(), "replaced": [sibling["area"]]}
    conflicts = oneshot_review.conflicted(state, refused)
    assert len(conflicts) == 1 and conflicts[0]["why"] == "replaced"
    oneshot_spec.saved("budget", oneshot={"stage": "conflict", "working": None, "conflicts": conflicts,
                                          "reviews": [*state["reviews"], refused]})
    oneshot_review.rule("budget", oneshot_review.Rulings(head=head, rulings={sibling["area"]: {"keep": "review"}}))
    assert not oneshot_review.conflicted(o(), refused)
    assert not oneshot_review.ruled_out(o(), sibling)
    assert oneshot_review.ruled_out(o(), FAKE)
    assert "예외 허용" in sent[-1][2]


def test_merged_helper_resolves_to_active_test_and_case_file_stops_upstream(reviewed, tmp_path):  # noqa: F811
    tree, head, case_fake = _cross_slice_review(tmp_path, reviewed, empty=False)
    helper_fake = {**FAKE, "location": "tests/support_relay.py:1", "file": "tests/support_relay.py", "breaks": ["T3"]}
    with oneshot_slice.at("S2"):
        spec = oneshot_spec.spec_of("budget")
        rules = oneshot_review.ruled(spec, tree, head)
        rules.update(seen=tree, spec=spec, contract=spec["oneshot"]["contract"])
        found = oneshot_review.verdict_of(
            {"verdict": "refuse", "head": head, "findings": [helper_fake]},
            head, rules=rules,
        )
        assert found["findings"][0]["owner_slice"] == "S1"
        assert found["findings"][0]["owner_is_case_file"] is False
        action = oneshot_fake.plan_review_action(oneshot_spec.spec_of("budget"), [found], found)
        assert action and action["mode"] == "auto_rewrite"
        ff = action["fake_fix"]
        assert ff["target_files"] == ["test_budget.py"]
        assert ff["helper_files"] == ["tests/support_relay.py"]
        assert "Do NOT modify earlier merged slices' helper file(s)" in oneshot_fake.tests_prompt(ff)

        # Now flag S1's own case file: must stop with kind="upstream" and support keep_active / fix_upstream.
        found_up = oneshot_review.verdict_of(
            {"verdict": "refuse", "head": head, "findings": [case_fake, _sibling_p1()]},
            head, rules=rules,
        )
        assert found_up["findings"][0]["owner_is_case_file"] is True
        action_up = oneshot_fake.plan_review_action(oneshot_spec.spec_of("budget"), [found, found_up], found_up)
        assert action_up and action_up["mode"] == "stop"
        oneshot_spec.store("budget").put(reviews=[found, found_up], working=None, stopped={
            "reason": "fake", "state": "review",
            "detail": action_up["detail"], "fake_review": action_up["fake_review"],
        })
        stopped = oneshot_spec.spec_of("budget")["oneshot"]["stopped"]
        assert stopped["reason"] == "fake" and stopped["fake_review"]["kind"] == "upstream"
        assert stopped["fake_review"]["owner_slice"] == "S1"

        # Test `fix_upstream` creates F1 at `stage="tests"` with unlocked_contracts and saves pending_review_findings on S2.
        with patch.object(oneshot_build, "_synced_main", return_value=(head, "")), \
             patch.object(oneshot_build, "start_fix") as start_fix, \
             patch.object(specs.channels, "repo_for", return_value=str(tree)):
            oneshot_fake_api.fake_decision("budget", oneshot_fake_api.FakeDecision(
                action="fix_upstream", head=head, note="S1 가짜 제거",
            ))
        assert start_fix.called
        raw_after = oneshot_spec.raw("budget")["oneshot"]
        fix = raw_after["fixes"][-1]
        assert fix["stage"] == "tests" and fix["unlocked_contracts"] == ["tests/test_s1.py"]
        assert fix["tests"] == ["T7", "T8"]
        s2_after = oneshot_slice.find(oneshot_spec.raw("budget"), "S2")
        assert s2_after["pending_review_findings"]["indices"] == [1]
        assert s2_after["fix"] == "review"

        # Scope allows ONLY the unlocked contract test file, not other S1 contracts or production files.
        with oneshot_slice.at(fix["id"]):
            fix_spec = oneshot_spec.spec_of("budget")
            blocked = oneshot_fix.scope(specs.sh, tree, fix_spec, ["tests/test_s1.py", "tests/support_relay.py", "app.py"])
            assert blocked == ["app.py", "tests/support_relay.py"]


@pytest.mark.parametrize("reason", ["budget", "confirm_requirements", "fake", "kind", "rekind", "maintenance", "result_kept"])
def test_stop_policy_blocks_all_side_channels_on_decision_required_stops(reviewed, reason):  # noqa: F811
    _, _, _ = reviewed
    stopped = {"reason": reason, "state": "review", "detail": f"{reason} detail"}
    oneshot_spec.saved("budget", oneshot={"stage": "review", "working": None, "stopped": stopped})
    policy = oneshot_stop_policy.capabilities(stopped)
    assert policy["decision_required"] is True
    assert policy["can_resume"] is (reason == "maintenance")
    assert policy["can_tell_design"] is False
    assert policy["can_tell_defect"] is False
    assert policy["can_research"] is False

    for fn in (
        lambda: oneshot_tell.tell("budget", oneshot_tell.Tell(text="설계 변경")),
        lambda: oneshot_tell.tell("budget", oneshot_tell.Tell(text="결함 보고", defect=True)),
        lambda: oneshot_tell.apply("budget"),
        lambda: oneshot_tell.as_defects("budget"),
        lambda: oneshot_research.ask("budget", oneshot_research.Ask(text="딥서칭")),
    ):
        with pytest.raises(HTTPException) as exc:
            fn()
        assert exc.value.status_code == 409

    if reason not in ("result_kept", "maintenance"):
        with pytest.raises(HTTPException) as exc:
            oneshot_spec.resume("budget")
        assert exc.value.status_code == 409


def test_normal_review_stop_defect_starts_build_carrying_defect_and_standing_findings(reviewed):  # noqa: F811
    tree, _, sent = reviewed
    head = committed(tree, "test_budget.py")
    sibling = _sibling_p1()
    oneshot_spec.saved("budget", oneshot={
        "stage": "review", "working": None,
        "reviews": [{"verdict": "refuse", "head": head, "ts": 100.0, "findings": [sibling]}],
        "stopped": {"reason": "review", "state": "review", "detail": "cap", "capped": head},
    })
    oneshot_tell.tell("budget", oneshot_tell.Tell(text="버튼이 안 눌린다", defect=True))
    assert o()["stage"] == "build" and o()["working"] == "build" and o().get("stopped") is None
    assert o()["refused"] == 0 and o()["fix"] == "review"
    assert sent and sent[-1][1] == "build"
    assert "HTTP 429 재시도 누락" in sent[-1][2] and "버튼이 안 눌린다" in sent[-1][2]


def test_tests_junit_classifies_external_errors_without_assertion_false_positive(reviewed, tmp_path):  # noqa: F811
    tree, _, _ = reviewed
    spec = oneshot_spec.spec_of("budget")
    run = SimpleNamespace(halt=SimpleNamespace(wait=lambda _s: False, is_set=lambda: False))

    auth_xml = (
        '<testsuite><testcase classname="t" name="t1"><error message="HTTP 401 invalid_api_key">'
        'invalid_api_key</error></testcase></testsuite>'
    )
    assert_xml = (
        '<testsuite><testcase classname="t" name="t1"><failure message="AssertionError: expected HTTP 401">'
        'AssertionError</failure></testcase></testsuite>'
    )
    transient_xml = (
        '<testsuite><testcase classname="t" name="t1"><error message="HTTP 503 Service Unavailable">'
        'Service Unavailable</error></testcase></testsuite>'
    )

    def make_fake_gate(xml_text: str):
        calls = []

        def fake_gate(cmd, *_a, **_kw):
            calls.append(cmd)
            # Extract report path from command string (last single-quoted token).
            report_path = Path(cmd.split("'")[-2])
            report_path.write_text(xml_text, encoding="utf-8")
            return 1, "FAILED", ""

        return fake_gate, calls

    fake_auth, _ = make_fake_gate(auth_xml)
    with patch.object(specs, "gate", side_effect=fake_auth):
        with pytest.raises(oneshot_build.OwnerAction):
            oneshot_build.junit(tree, run, spec, "pytest {report}", classify_external=True, again=True)

    # Initial tests-first run (`again=False`) must NOT stop on parsed failures.
    fake_auth2, _ = make_fake_gate(auth_xml)
    with patch.object(specs, "gate", side_effect=fake_auth2):
        found = oneshot_build.junit(tree, run, spec, "pytest {report}", classify_external=True, again=False)
        assert found and found[0][3] == "error"

    # Normal assertion failure mentioning HTTP 401 must NOT trigger OwnerAction.
    fake_assert, _ = make_fake_gate(assert_xml)
    with patch.object(specs, "gate", side_effect=fake_assert):
        found = oneshot_build.junit(tree, run, spec, "pytest {report}", classify_external=True, again=True)
        assert found and found[0][3] == "failure"

    # Transient external error retries once then raises OwnerAction.
    fake_transient, calls = make_fake_gate(transient_xml)
    with patch.object(specs, "gate", side_effect=fake_transient):
        with pytest.raises(oneshot_build.OwnerAction):
            oneshot_build.junit(tree, run, spec, "pytest {report}", classify_external=True, again=True)
    assert len(calls) == 2

    # Ensure JSON helper imports remain usable for future fixtures.
    assert json.loads('{"ok": true}')["ok"] is True


@pytest.mark.parametrize("kind", ["webapp", "android", "desktop", "kinds"])
def test_all_tests_and_review_prompts_document_fault_injection_exception(kind):
    tests_text = oneshot.prompt("tests", kind)
    review_text = oneshot.prompt("review", kind)
    assert "fault-injection harness" in tests_text and "happy-path flows" in tests_text
    assert "fault-injection harness" in review_text and "earlier merged slice" in review_text


@pytest.mark.parametrize("working", [None, "review"])
def test_diverted_review_redirects_defects_to_repair_build_and_skips_fake_stop(reviewed, working):  # noqa: F811
    tree, _, sent = reviewed
    head = committed(tree, "test_budget.py")
    defect = {"text": "재검토 전에 발견된 결함", "stage": "review", "ts": 150.0, "defect": True}
    oneshot_spec.saved("budget", oneshot={
        "stage": "review", "working": working, "stopped": None,
        "built_head": head, "defects_pending": [defect], "told": [defect],
        "reviews": [{"verdict": "refuse", "head": head, "ts": 100.0, "findings": [_sibling_p1()]}],
    })
    assert oneshot_tell.diverted(oneshot_spec.store("budget"), "review") is True
    assert o()["stage"] == "build" and o()["working"] == "build" and o()["fix"] == "review"
    assert sent and sent[-1][1] == "build" and "재검토 전에 발견된 결함" in sent[-1][2]

    sent.clear()
    oneshot_spec.saved("budget", oneshot={
        "stage": "review", "working": None, "defects_pending": [defect],
        "stopped": {"reason": "fake", "state": "review", "detail": "fake stop"},
    })
    assert oneshot_tell.diverted(oneshot_spec.store("budget"), "review") is False
    assert sent == []


def test_owner_fix_refuses_decision_required_stop(reviewed, tmp_path):  # noqa: F811
    _seed_slice_world(tmp_path, reviewed)
    with oneshot_slice.at("S2"):
        oneshot_spec.saved("budget", oneshot={
            "stage": "review", "working": None,
            "stopped": {"reason": "fake", "state": "review", "detail": "fake stop"},
        })
    with pytest.raises(ValueError, match="가짜 검사 결정 카드"):
        oneshot_build.owner_fix("budget", "이전 조각을 고쳐라")


def test_tested_completes_fake_fix_and_isolates_excluded_secrets_when_measure_plan_exists(reviewed, tmp_path, monkeypatch):  # noqa: F811
    tree, head = _seed_slice_world(tmp_path, reviewed)
    plan_file = tree / ".wiki" / "measure.json"
    plan_file.parent.mkdir(parents=True, exist_ok=True)
    plan_file.write_text(json.dumps({"inputs": [], "excluded_calls": [{"call": "X1", "why": "not S2"}]}), encoding="utf-8")
    git(tree, "add", ".wiki/measure.json")
    git(tree, "commit", "-m", "add measure plan")

    fake_fix = oneshot_fake.build_fake_fix(head, 1, [oneshot_fake._normalize_item({**FAKE, "file": "test_budget.py"}, ["test_budget.py"])], [1])
    with oneshot_slice.at("S2"):
        spec = oneshot_spec.spec_of("budget")
        spec["oneshot"]["design_head"] = head
        spec["oneshot"]["design"]["outside"] = [{
            "id": "X1", "target": "gemini", "does": "llm", "failure": "stop", "depends_on": ["R1"],
            "needs": [{"id": "N1", "kind": "secret", "env": "GEMINI_API_KEY", "what": "Gemini"}],
        }]
        spec["oneshot"]["design"]["tests"] = [{
            "id": "T1", "test_name": "test_budget", "given": "g", "when": "w", "then": "t", "depends_on": ["R1"],
        }]
        specs.save(spec)
        monkeypatch.setenv("GEMINI_API_KEY", "should-be-excluded")
        env = oneshot_build._tests_gate_env(tree, oneshot_spec.spec_of("budget"))
        assert env is not None and "GEMINI_API_KEY" not in env

        oneshot_spec.saved("budget", oneshot={
            "stage": "tests", "working": "tests", "tests_head": head,
            "retell_to": "build", "fake_fix": fake_fix, "unlocked_contracts": ["test_budget.py"],
        })
        (tree / "test_budget.py").write_text("def test_budget():\n    assert 1 == 1\n", encoding="utf-8")
        runner = '```oneshot-runner\n{"command": "pytest -q --junitxml={report}", "contract": ["test_budget.py"], "config": []}\n```'
        observed = []

        def fake_junit(*args):
            observed.append(oneshot_build._TESTS_JUNIT.get())
            return [("test_budget", "test_budget", "test_budget.py", "passed")]

        monkeypatch.setattr(oneshot_build, "junit", fake_junit)
        run = SimpleNamespace(
            halt=SimpleNamespace(is_set=lambda: False),
            put=lambda *_: None,
            chat=SimpleNamespace(id="t", parent_id=""),
        )
        why = oneshot_build.tested(tree, run, oneshot_spec.spec_of("budget"), runner)
        assert why == ""
        assert observed and observed[0]["classify_external"] is True and observed[0]["again"] is True
        after = oneshot_spec.spec_of("budget")["oneshot"]
        assert after.get("fake_fix") is None and after.get("unlocked_contracts") is None
        assert after["fix"] == "review"
        assert after["pending_review_findings"] == {"head": head, "indices": [1]}


def test_fake_fix_tests_text_scopes_to_flagged_tests_and_omits_frozen_runner_setup(reviewed, tmp_path):  # noqa: F811
    _, head = _seed_slice_world(tmp_path, reviewed)
    fake_fix = oneshot_fake.build_fake_fix(head, 1, [
        oneshot_fake._normalize_item({**FAKE, "file": "test_budget.py", "breaks": ["T1"]}, ["test_budget.py"])
    ], [1])
    with oneshot_slice.at("S2"):
        spec = oneshot_spec.spec_of("budget")
        spec["oneshot"].update(
            runner="pytest -q {report}",
            review_runner="pytest -m review -q {report}",
            fake_fix=fake_fix,
        )
        spec["oneshot"]["design"]["tests"] = [
            {"id": "T1", "test_name": "test_budget", "given": "g", "when": "w", "then": "t",
             "depends_on": ["R1"], "execution": "review"},
            {"id": "T99", "test_name": "test_unrelated_other", "given": "g2", "when": "w2", "then": "t2",
             "depends_on": ["R1"], "execution": "review"},
        ]
        prompt = oneshot_build.tests_text(spec)
    assert "test_budget" in prompt and "test_unrelated_other" not in prompt
    assert "Add review_command to oneshot-runner" not in prompt
    assert "Never weaken contract assertions" in prompt
