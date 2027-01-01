"""What the owner holds when a oneshot is stuck (`docs/plans/oneshot/20-owner-unsticks-a-run.md`)."""

import time
from unittest.mock import MagicMock, patch

import pytest
import gpu_queue
from fastapi import HTTPException

from main import oneshot, oneshot_build, oneshot_sheet as sheet, oneshot_spec, oneshot_stuck, oneshot_tell, specs
from test_main import no_machine_settings  # noqa: F401 — the fixture is autouse
from test_oneshot_spec import DESIGN, REQS, world  # noqa: F401 — `world` is a fixture
from test_oneshot_tell import at, o, retold


def test_completed_review_is_not_queued_again(world, monkeypatch):  # noqa: F811
    at("build", stopped={"state": "build", "reason": "terminal_rejected", "detail": "failed T156"},
       retold=[{"review_key": "same", "changed": ["M4"], "ts": 10}])
    monkeypatch.setattr(oneshot_tell, "start", lambda store: pytest.fail("duplicate review"))
    oneshot_stuck.queue_review(oneshot_spec.spec_of("budget"), "same")
    assert not o().get("tell_pending")


@pytest.mark.parametrize("entry", ["reconsider", "terminal"])
def test_two_reviews_without_measurement_or_owner_input_require_direction(world, monkeypatch, entry):  # noqa: F811
    from main import oneshot_reference_result as terminal
    at("build", tests_head="b" * 40, working=None, retold=[
        {"review_key": str(i), "changed": ["M4"], "ts": i} for i in (10, 20)])
    monkeypatch.setattr(oneshot_tell, "start", lambda store: pytest.fail("third automatic review"))
    if entry == "terminal":
        terminal.close("budget", {"pins": "b" * 40, "evidence_sha256": "new"})
    else:
        for text in ("design wording A", "design wording B"):
            design = o()["design"]
            oneshot_spec.store("budget").put(design={**design, "assumptions": [{**a, "what": text} for a in design["assumptions"]]})
            oneshot_stuck.reconsider("budget", oneshot_spec.store("budget"), "build", "T156 blocks R110", "failure")
    assert o()["stopped"]["reason"] == "design_input" and "T156" in o()["stopped"]["detail"]
    assert "실측" in o()["stopped"]["detail"] and not o().get("tell_pending")
    assert oneshot_spec.resume("budget")["oneshot"]["stopped"]["reason"] == "design_input"


@pytest.mark.parametrize("reset", ["measures", "told"])
def test_measurement_or_new_owner_input_resets_automatic_review_budget(world, monkeypatch, reset):  # noqa: F811
    at("build", retold=[{"review_key": str(i), "changed": ["M4"], "ts": i} for i in (10, 20)],
       **{reset: [{"ts": 30, "text": "new authorized input"}]})
    started = []
    monkeypatch.setattr(oneshot_tell, "start", lambda store: started.append(store.key))
    oneshot_stuck.reconsider("budget", oneshot_spec.store("budget"), "build", "new failure", "new")
    assert started == ["spec:budget"]
    assert "0/2" in o()["tell_pending"][0]["text"] and "after_measure" in o()["tell_pending"][0]["text"]


def held(ts: float, proposed="spec-update", done=("R1: 그대로", "C1: T29 는 render_timeline 을 기다린다")) -> None:
    """The run stopped on a higher model's proposal the server held for the owner (`handoff.person`)."""

    oneshot_spec.saved("budget", done=["R1: 그대로"], out=[], escalations=[
        {"ts": ts, "rev": 1, "escalation": {"condition": "pinned contract tests contradict the design"},
         "answer": {"kind": "person", "proposed": proposed,
                    "value": {"rev": 1, "reason": "고정 테스트가 묶음 방식과 어긋난다", "goal": "g", "out": ["설치하지 않는다"],
                              "done": list(done)}}}])


def test_a_word_that_changes_contract_tests_takes_the_tests_turn_even_when_the_design_does_not_move(world):  # noqa: F811
    sent, _, _ = retold(sheet.parsed(DESIGN), REQS, pending=[{"text": "T29 를 고쳐라", "stage": "build", "contract": True}])
    assert sent == [("budget", "tests", "TESTS")] and o()["stage"] == "tests" and o()["retell_to"] == "build"
    sent, _, _ = retold(sheet.parsed(DESIGN), REQS)   # a plain word that moves nothing goes back to the build
    assert sent == [("budget", "build", "BUILD")]


def test_maintenance_resume_recovers_only_previously_accepted_fixtures_on_the_same_baseline(world):  # noqa: F811
    from main import update
    change = dict(id="T140", before="old", after="new", scope="fixtures")
    plan = dict(scope="plan", changes=[change, {**change, "id": "producer", "scope": "plan"}])
    maintenance = dict(scope="maintenance", changes=[{**change, "id": "target.stage-transition"}])
    def entry(value):
        return dict(escalation={"target": "target"}, conflict_key=["target", "maintenance", "candidate", "pin"],
                    answer={"value": value})
    o = dict(stage="build", tests_head="pin", stopped={"reason": "maintenance"}, told=[])
    spec = dict(oneshot=o, escalations=[entry(plan), entry(maintenance)])
    o["told"] = [{"text": oneshot_stuck.word(spec, v)} for v in (plan, maintenance)]
    o["stopped"]["detail"] = o["told"][-1]["text"]
    result = oneshot_stuck.approved_fixture_transition(spec)
    assert "T140" in result and "producer" not in result
    o["stopped"]["server"] = update.STARTED
    at(**o)
    oneshot_spec.saved("budget", escalations=spec["escalations"])
    with pytest.raises(HTTPException, match="유지보수"):
        oneshot_spec.resume("budget", oneshot_spec.Resume(confirm_ready=True))
    with patch.object(update, "STARTED", "updated"), patch.object(oneshot_tell, "start") as start:
        view = oneshot_spec.resume("budget")
    start.assert_called_once()
    pending = view["oneshot"]["tell_pending"][-1]
    assert pending["text"] == result and pending["fixtures_only"]
    o["tests_head"] = "new-pin"
    assert not oneshot_stuck.approved_fixture_transition(spec)
    o["tests_head"] = "pin"
    o["told"].pop(0)
    assert not oneshot_stuck.approved_fixture_transition(spec)


def test_fixture_only_approval_runs_the_tests_turn_without_a_design_model_call(world):  # noqa: F811
    pending = [{"text": "T29: update the fixture to the approved lifecycle", "stage": "build",
                "contract": True, "fixtures_only": True}]
    sent, commits, design_calls = retold(sheet.parsed(DESIGN), REQS, pending=pending)
    assert sent == [("budget", "tests", "TESTS")] and not commits and not design_calls
    assert o()["retold"][-1]["changed"] == [] and o()["retell_to"] == "build"


def test_the_tests_turn_after_a_rewrite_names_what_changed_and_forbids_tests_the_design_contradicts(world):  # noqa: F811
    at("tests", tests_head="t" * 40, retold=[{"words": ["w"], "said": ["w"], "changed": ["A1", "T29"], "ts": 1.0}])
    text = oneshot_tell.tests_told(o(), "BODY")
    assert "The design items that changed: A1, T29." in text and "assert a flow the design replaced" in text


def test_real_service_substitution_cannot_be_shown_or_applied_from_an_old_screen(world):  # noqa: F811
    at("build", stopped={"reason": "block", "detail": "spec-update"})
    held(1000.0)
    spec = oneshot_spec.spec_of("budget")
    spec["oneshot"]["design"]["outside"] = [{"id": "X1"}]
    spec["escalations"][-1]["answer"]["value"] = dict(scope="fixtures", reason="gateway",
        changes=[dict(id="T4", before="real service", after="루프백 테스트 더블을 추가한다")])
    specs.save(spec)
    assert oneshot_stuck.proposal(spec) is None
    with pytest.raises(HTTPException) as rejected:
        oneshot_stuck.apply("budget", oneshot_stuck.Shown(ts=1000.0))
    assert rejected.value.status_code == 409


def test_a_held_proposal_is_shown_on_the_stopped_run_with_only_what_it_changes(world):  # noqa: F811
    at("build", stopped={"reason": "block", "detail": "상위 모델이 원샷 설계를 바꾸자고 답했다"})
    held(1000.0)
    shown = oneshot_spec.view(specs.load("budget", oneshot.BRANCH))["proposal"]
    assert shown["ts"] == 1000.0 and "C1: T29" in shown["text"] and "R1: 그대로" not in shown["text"]
    assert "설치하지 않는다" in shown["text"] and "묶음 방식" in shown["text"]
    held(1000.0, proposed="guidance")   # only a design change waits on the owner here
    assert oneshot_spec.view(specs.load("budget", oneshot.BRANCH))["proposal"] is None
    held(1000.0)
    at("build", stopped=None, working="build")   # resumed: the run no longer waits on it
    assert oneshot_spec.view(specs.load("budget", oneshot.BRANCH))["proposal"] is None


def test_applying_the_proposal_sends_it_as_a_contract_word_and_the_stopped_run_rewrites_at_once(world):  # noqa: F811
    at("build", stopped={"reason": "block", "detail": "x"})
    now = time.time()
    held(now)
    with pytest.raises(HTTPException) as stale:
        oneshot_stuck.apply("budget", oneshot_stuck.Shown(ts=now - 1))   # another proposal than the one shown
    assert stale.value.status_code == 409
    with patch.object(oneshot_spec, "start") as started:
        oneshot_stuck.apply("budget", oneshot_stuck.Shown(ts=now))
    word = o()["tell_pending"][-1]
    assert word["contract"] is True and "C1: T29" in word["text"] and started.called
    assert oneshot_spec.view(specs.load("budget", oneshot.BRANCH))["proposal"] is None   # answered by that word


def test_an_overlong_legacy_proposal_can_be_edited_without_losing_the_contract_turn(world):  # noqa: F811
    at("build", stopped={"reason": "block", "detail": "held"})
    held(1000.0, done=["x" * (oneshot_stuck.MAX_PROPOSAL + 1)])
    with patch.object(oneshot_stuck.oneshot_proposal_edit, "schedule") as schedule:
        assert oneshot_stuck.apply("budget", oneshot_stuck.Shown(ts=1000))["proposal"]["editing"] == "needed"
        schedule.assert_called_once_with("budget", 1000)
    with pytest.raises(HTTPException, match="같은 빌드"):
        oneshot_spec.resume("budget")
    with patch.object(oneshot_spec, "start"):
        oneshot_stuck.apply("budget", oneshot_stuck.Shown(ts=1000, text="R7: change one window"))
    assert o()["tell_pending"][-1]["contract"] and o()["tell_pending"][-1]["text"] == "R7: change one window"
    with pytest.raises(HTTPException, match="지금 것이 아니다"):
        oneshot_stuck.apply("budget", oneshot_stuck.Shown(ts=1000, text="second"))


def test_a_delta_preserves_a_real_edit_with_the_same_requirement_id():
    text = oneshot_stuck.word({"done": ["R7: old"]}, {"reason": "evidence", "done": ["R8: noisy restatement"],
                              "changes": [{"id": "R7", "before": "old", "after": "new"}]})
    assert "R7: old → new" in text and "R8" not in text


def test_timing_is_resolved_from_pinned_case_then_saved_through_retell(world):  # noqa: F811
    import subprocess
    from main import oneshot_contract as contract
    test = sheet.parsed(DESIGN)["tests"][0]
    pin = ["suite", test["test_name"], "contract.py"]
    plan = world / ".wiki/measure.json"
    plan.parent.mkdir(exist_ok=True)
    plan.write_text('{"episodes":[{"id":"audio"}]}', encoding="utf-8")
    subprocess.run(["git", "add", ".wiki/measure.json"], cwd=world, check=True)
    subprocess.run(["git", "commit", "-m", "episode"], cwd=world, check=True)
    timing = {"test": test["id"], "episode": "audio"}
    at("build", cases=[pin, pin])
    with pytest.raises(ValueError, match="2개"):
        contract.proposed_binding(oneshot_spec.spec_of("budget"), timing)
    at("build", cases=[pin], stopped={"reason": "block"})
    request = oneshot_stuck.Timing(**timing)
    preview = oneshot_stuck.timing("budget", request)["binding"]
    assert preview["name"] == pin[1] and preview["file"] == pin[2]
    with pytest.raises(HTTPException, match="다시 읽어"):
        oneshot_stuck.timing("budget", oneshot_stuck.Timing(**timing, confirmed={**preview, "file": "old.py"}))
    held(1000)
    spec = oneshot_spec.spec_of("budget")
    spec["escalations"][-1]["answer"]["value"].update(scope="timing", timing=timing, changes=[
        {"id": test["id"], "before": "ordinary gate", "after": "after audio"}])
    specs.save(spec)
    shown = oneshot_stuck.proposal(spec)
    assert "suite" in shown["text"] and "contract.py" in shown["text"]
    with patch.object(oneshot_tell, "take", return_value={}) as take:
        oneshot_stuck.apply("budget", oneshot_stuck.Shown(ts=1000, text="New design\n" + shown["text"]))
        assert take.call_args.kwargs["contract"] and not take.call_args.kwargs.get("binding")
    with patch.object(oneshot_spec, "start"):
        oneshot_stuck.apply("budget", oneshot_stuck.Shown(ts=1000, text=shown["text"]))
    sent, commits, asked = retold(sheet.parsed(DESIGN), REQS, cases=[pin], pending=o()["tell_pending"])
    assert commits and not asked and sent == [("budget", "tests", "TESTS")]
    spec = oneshot_spec.spec_of("budget")
    assert contract.deferred(spec["oneshot"]) == {tuple(pin): "audio"}
    block = sheet.table("webapp")["tests"][0]
    changed = oneshot_tell.by_change(spec, {block: [{**test, "then": "edited"}]}, "webapp")
    assert changed[block][0]["after_measure"]["episode"] == "audio"


def test_timing_set_requires_every_preview_before_one_contract_retell(world):  # noqa: F811
    from main import oneshot_contract as contract

    design = sheet.parsed(DESIGN)
    pins = [["suite", t["test_name"], "contract.py"] for t in design["tests"]]
    requests = [oneshot_stuck.Timing(test=t["id"], episode=e)
                for t, e in zip(design["tests"], ("audio", "video"))]
    at("build", cases=pins, tests_head="t" * 40, stopped={"reason": "block"})
    before = o()
    plan = MagicMock(returncode=0, stdout='{"episodes":[{"id":"audio"},{"id":"video"}]}')
    with patch("main.oneshot_files.git", return_value=plan):
        previews = oneshot_stuck.timing("budget", requests)["bindings"]
        assert [p["name"] for p in previews] == [pin[1] for pin in pins]
        for request, preview in zip(requests, previews):
            request.confirmed = preview
        requests[-1].confirmed = {**previews[-1], "file": "stale.py"}
        with patch.object(oneshot_tell, "start") as start:
            with pytest.raises(HTTPException, match="다시 읽어"):
                oneshot_stuck.timing("budget", requests)
            assert o() == before
            requests[-1].confirmed = previews[-1]
            oneshot_stuck.timing("budget", requests)
        start.assert_called_once()
        pending = o()["tell_pending"]
        assert len(pending) == 1 and all(pin[1] in pending[0]["text"] for pin in pins)
        sent, commits, asked = retold(design, REQS, cases=pins, pending=pending)
    assert len(commits) == 1 and not asked and sent == [("budget", "tests", "TESTS")]
    assert contract.deferred(o()) == {tuple(pin): req.episode for pin, req in zip(pins, requests)}


@pytest.mark.parametrize("scope", ["plan", "maintenance"])
def test_measurement_proposals_go_to_the_responsible_stage(world, scope):  # noqa: F811
    at("build", stopped={"reason": "block"}, tests_head="b" * 40, gate="pytest", contract=["test_budget.py"])
    held(1000)
    spec = oneshot_spec.spec_of("budget")
    spec["escalations"][-1]["answer"]["value"].update(scope=scope, changes=[
        {"id": "episode-listening", "before": "single source", "after": "per episode"}])
    specs.save(spec)
    with patch.object(oneshot_spec, "start"):
        oneshot_stuck.apply("budget", oneshot_stuck.Shown(ts=1000))
    if scope == "plan":
        sent, commits, asked = retold(sheet.parsed(DESIGN), REQS, pending=o()["tell_pending"])
        assert sent == [("budget", "build", "BUILD")] and not commits and not asked
    else:
        assert o()["stopped"]["reason"] == "maintenance" and not o().get("tell_pending")
        with pytest.raises(HTTPException, match="유지보수"):
            oneshot_spec.resume("budget")
        from main import query, update, work
        detail = o()["stopped"]["detail"]
        work.remember(world, "assistant", "blocked on old server", session_id="stale-sess", model="agy:gemini-4-neon-high")
        assert query.resumable(work.recall(world), "agy") == "stale-sess"
        with patch.object(update, "STARTED", "updated"), patch.object(oneshot_build, "send") as send:
            oneshot_spec.resume("budget")
        assert detail in send.call_args.args[2]
        assert not o()["stopped"] and "maintenance_handoff" not in oneshot_spec.spec_of("budget")
        assert query.resumable(work.recall(world), "agy") is None


@pytest.mark.parametrize("direct", [False, True])
def test_owner_confirmation_releases_only_the_current_maintenance_request(world, direct):  # noqa: F811
    at("build", stopped={"reason": "block"}, tests_head="b" * 40, gate="pytest", contract=["test_budget.py"])
    held(1000)
    spec = oneshot_spec.spec_of("budget")
    entry = spec["escalations"][-1]
    entry["escalation"] = {"target": "host"}
    entry["answer"]["value"].update(scope="maintenance", kind="environment",
                                    changes=[{"id": "service", "before": "off", "after": "on"}])
    specs.save(spec)
    with patch.object(oneshot_build, "send") as send:
        view = oneshot_stuck.apply("budget", oneshot_stuck.Shown(
            ts=1000, text="Start service", mode="build" if direct else "maintenance"))
        if not direct:
            assert not view["maintenance"]["can_resume"] and view["maintenance"]["can_confirm_ready"]
            for defect in (False, True):
                with pytest.raises(HTTPException, match="유지보수"):
                    oneshot_tell.tell("budget", oneshot_tell.Tell(text="change", defect=defect))
            with pytest.raises(HTTPException, match="유지보수"):
                oneshot_spec.resume("budget", oneshot_spec.Resume(confirm_ready=True, handoff_id=1))
            assert not send.called and not o().get("defects_pending") and not o().get("tell_pending")
            view = oneshot_spec.resume("budget", oneshot_spec.Resume(confirm_ready=True))
        assert not view.get("stopped") and send.call_args.args[1] == "build"
        assert "Start service" in send.call_args.args[2]
        assert o()["maintenance_confirmations"][-1]["target"] == "host"


@pytest.mark.parametrize("retold", [False, True])
def test_maintenance_preserves_the_tests_turn_before_and_after_pinning(world, retold):  # noqa: F811
    pins = {"tests_head": "pinned", "retold": [{"changed": ["T1"]}]} if retold else {}
    at("tests", stopped={"reason": "block"}, **pins)
    held(1000)
    spec = oneshot_spec.spec_of("budget")
    spec["escalations"][-1]["answer"]["value"].update(scope="maintenance", kind="server")
    specs.save(spec)
    assert oneshot_stuck.proposal(spec)["kind"] == "server"
    with patch.object(oneshot_build, "send") as send:
        view = oneshot_stuck.apply("budget", oneshot_stuck.Shown(ts=1000, text="Check test runner", mode="build"))
    assert view["stage"] == view["working"] == send.call_args.args[1] == "tests"
    assert "Check test runner" in send.call_args.args[2] and o()["maintenance_confirmations"]


@pytest.mark.parametrize("reason", ["inflight", "held", "probe"])
def test_refused_direct_application_preserves_the_whole_proposal(world, reason):  # noqa: F811
    at("build", stopped={"reason": "block"}, inflight={"turn": "closing"} if reason == "inflight" else None)
    held(1000)
    spec = oneshot_spec.spec_of("budget")
    spec["escalations"][-1]["answer"]["value"].update(scope="maintenance")
    specs.save(spec)
    before = oneshot_spec.spec_of("budget")
    verify = MagicMock(side_effect=HTTPException(409, "probe failed"))
    with patch.object(oneshot_spec, "held", return_value=reason == "held"), \
            patch.object(oneshot_stuck, "readiness_check", return_value=verify if reason == "probe" else None), \
            pytest.raises(HTTPException) as caught:
        oneshot_stuck.apply("budget", oneshot_stuck.Shown(ts=1000, mode="build"))
    assert caught.value.status_code == 409 and oneshot_spec.spec_of("budget") == before
    assert verify.called == (reason == "probe")


@pytest.mark.parametrize("stage", ["measure", "r2", "board", "review", "critique"])
def test_confirming_maintenance_keeps_the_current_stage_and_confirmation(world, stage):  # noqa: F811
    at(stage, stopped={"reason": "maintenance", "detail": "host", "target": "service"})
    with patch.object(oneshot, "start_worker", side_effect=lambda store, work, fn, args, fields:
                      store.put(**fields, working=work, stopped=None)):
        oneshot_spec.resume("budget", oneshot_spec.Resume(confirm_ready=True))
    assert not o()["stopped"] and o()["stage"] == stage
    assert o()["maintenance_confirmations"][-1]["target"] == "service"


@pytest.mark.parametrize("required", [True, False])
def test_queue_probe_does_not_replace_a_server_update(world, required):  # noqa: F811
    from main import update
    at("build", stopped={"reason": "maintenance", "target": "gpu_queue.storage", "kind": "server",
                         "detail": "host", "server": "same"})
    spec = oneshot_spec.spec_of("budget")
    with patch.object(update, "STARTED", "same"), patch.object(gpu_queue, "check_storage") as probe, \
            patch.object(oneshot_stuck, "server_transition", return_value=required):
        state = oneshot_stuck.maintenance_state(spec)
        assert state["needs_server_update"] and not state["can_check"] and not state["can_resume"]
        with pytest.raises(HTTPException):
            oneshot_stuck.maintenance_handoff(spec)
        if required:
            with pytest.raises(HTTPException):
                oneshot_stuck.maintenance_handoff(spec, True)
            probe.assert_not_called()
        else:
            oneshot_stuck.maintenance_handoff(spec, True)
            probe.assert_called_once()


@pytest.mark.parametrize("legacy", [True, False])
def test_queue_handoff_requires_storage_check_even_after_an_unrelated_update(world, legacy):  # noqa: F811
    from main import update
    at("build", tests_head="b" * 40, gate="pytest", contract=["test_budget.py"],
       stopped={"reason": "maintenance", "target": "gpu_queue.publish", "detail": "host",
                "kind": "server", "server": "old"})
    if legacy:
        spec = oneshot_spec.spec_of("budget")
        target = spec["oneshot"]["stopped"].pop("target")
        spec["escalations"] = [{"escalation": {"target": target}}]
        specs.save(spec)
    with patch.object(update, "STARTED", "new"), patch.object(gpu_queue, "check_storage") as probe, \
            patch.object(oneshot_build, "send") as send:
        assert oneshot_stuck.maintenance_state(oneshot_spec.spec_of("budget"))["can_check"]
        probe.assert_not_called()
        probe.side_effect = PermissionError("denied")
        with pytest.raises(HTTPException, match="GPU"):
            oneshot_spec.resume("budget")
        assert o()["stopped"]["reason"] == "maintenance" and not send.called
        probe.side_effect = None
        oneshot_spec.resume("budget")
        assert probe.call_count == 2 and not o()["stopped"] and send.call_args.args[1] == "build"


def test_empty_server_revision_preserves_normal_resume_and_server_warning_is_explicit(world):  # noqa: F811
    from main import update
    at("build", stopped={"reason": "maintenance", "server": "same", "kind": "server", "detail": "host"})
    with patch.object(update, "STARTED", "same"):
        state = oneshot_stuck.maintenance_state(oneshot_spec.spec_of("budget"))
        assert state["needs_server_update"] and state["can_confirm_ready"] and not state["can_resume"]
    with patch.object(update, "STARTED", ""), patch.object(oneshot_build, "resume") as resume:
        oneshot_spec.resume("budget")
        resume.assert_called_once_with("budget", maintenance="host")


@pytest.mark.parametrize("confirm", [True, False])
def test_maintenance_resumes_the_frontend_build_with_the_handoff(world, confirm):  # noqa: F811
    from main import oneshot_front_build, update
    at("build-front", stopped={"reason": "maintenance", "state": "build-front",
                               "server": update.STARTED if confirm else "older", "detail": "Recheck dependencies"})
    with patch.object(oneshot_front_build, "front_text", return_value="Frontend"), \
            patch.object(oneshot_build, "send") as send:
        view = oneshot_spec.resume("budget", oneshot_spec.Resume(confirm_ready=confirm))
    assert view["stage"] == view["working"] == send.call_args.args[1] == "build-front"
    assert "Recheck dependencies" in send.call_args.args[2]


def test_maintenance_reuse_ignores_product_head_until_cleared(world, monkeypatch):  # noqa: F811
    import subprocess
    from main import handoff, update
    from test_handoff import ESCALATION, Run, block
    at("build", models={"spec": {"model": "opus"}})
    oneshot_spec.saved("budget", author={"model": "opus"})
    raw = block("escalation", {**ESCALATION, "target": "host", "scope": "maintenance"})
    answer = block("spec-update", {"scope": "maintenance", "reason": "setup",
                   "changes": [{"id": "service", "before": "off", "after": "on"}]})
    with patch.object(handoff, "ask", return_value=answer) as ask:
        for n, server in enumerate(("one", "one", "two", "two", "two", "two", "", "")):
            monkeypatch.setattr(update, "STARTED", server)
            if n == 1:
                subprocess.run(["git", "commit", "--allow-empty", "-m", "new candidate"], cwd=world, check=True)
            if n == 3:
                proposal = oneshot_stuck.proposal(oneshot_spec.spec_of("budget"))
                oneshot_stuck.apply("budget", oneshot_stuck.Shown(ts=proposal["ts"]))
                with patch.object(oneshot_stuck, "readiness_check", return_value=lambda spec: "ready"), \
                        patch.object(oneshot_build, "resume"):
                    oneshot_spec.resume("budget")
                assert o()["maintenance_confirmations"][-1]["target"] == "host"
            if n == 4:
                oneshot_spec.saved("budget", oneshot={"design_head": "changed"})
            if n == 5:
                oneshot_spec.saved("budget", oneshot={"models": {"spec": {"model": "different"}}})
            oneshot_spec.saved("budget", oneshot={"working": "build", "stopped": None})
            handoff.escalated(world, world, Run(), oneshot_spec.spec_of("budget"), raw)
            assert ask.call_count == max(1, n)


@pytest.mark.parametrize("scope,target", [("fixtures", "recovery_authorization"), ("plan", "episode-listening")])
def test_same_checkout_and_target_reuse_the_stored_decision(world, scope, target):  # noqa: F811
    import subprocess
    from main import handoff
    from test_handoff import ESCALATION, Run, block
    at("build", models={"spec": {"model": "opus"}})
    oneshot_spec.saved("budget", author={"model": "opus"})
    raw = block("escalation", {**ESCALATION, "target": target, "scope": scope})
    answer = block("spec-update", {"scope": scope, "reason": "approved requirement",
                   "changes": [{"id": target, "before": "old", "after": "new"}]})
    with patch.object(handoff, "ask", return_value=answer) as ask:
        for n in range(3):
            if n == 2:
                subprocess.run(["git", "commit", "--allow-empty", "-m", "new candidate"], cwd=world, check=True)
            oneshot_spec.saved("budget", oneshot={"working": "build", "stopped": None})
            handoff.escalated(world, world, Run(), oneshot_spec.spec_of("budget"), raw)
            fresh = oneshot_spec.spec_of("budget")
            assert oneshot_stuck.proposal(fresh)["scope"] == scope
            assert ask.call_count == (2 if n == 2 else 1)
            assert ("reused" in fresh["escalations"][-1]) == (n == 1)


@pytest.mark.parametrize("scope", ["plan", "fixtures", "design"])
def test_any_free_edit_requires_design_review(world, scope):  # noqa: F811
    at("build", stopped={"reason": "block", "detail": "fixture"})
    held(1000)
    spec = oneshot_spec.spec_of("budget")
    spec["escalations"][-1]["answer"]["value"].update(
        scope=scope, changes=[{"id": "T1", "before": "old", "after": "new"}])
    specs.save(spec)
    with patch.object(oneshot_tell, "take", return_value={}) as take:
        original = oneshot_stuck.proposal(spec)["text"]
        oneshot_stuck.apply("budget", oneshot_stuck.Shown(ts=1000, text=original))
        assert take.call_args.kwargs["fixtures_only"] == (scope == "fixtures")
        assert take.call_args.kwargs.get("plan_only", False) == (scope == "plan")
        for text in ("Require a shorter wait\n" + original, original.replace("new", "500ms"), original + "\n1. Change latency"):
            oneshot_stuck.apply("budget", oneshot_stuck.Shown(ts=1000, text=text))
            assert take.call_args.kwargs["contract"] and not take.call_args.kwargs["fixtures_only"]
            assert not take.call_args.kwargs.get("plan_only")


@pytest.mark.parametrize("edit", ["unchanged", "replace", "append"])
def test_new_design_items_require_a_rewrite_even_with_the_original_fixture(world, edit):  # noqa: F811
    at("build", stopped={"reason": "block", "detail": "fixture"})
    held(1000)
    spec = oneshot_spec.spec_of("budget")
    spec["escalations"][-1]["answer"]["value"].update(
        scope="fixtures", changes=[{"id": "T1", "before": "old fixture", "after": "correct fixture"}])
    specs.save(spec)
    shown = oneshot_stuck.proposal(spec)
    requirement = "R1: change the latency bound to 500ms"
    text = {"unchanged": shown["text"], "replace": requirement, "append": shown["text"] + "\n" + requirement}[edit]
    with patch.object(oneshot_tell, "take", return_value={}) as take:
        oneshot_stuck.apply("budget", oneshot_stuck.Shown(ts=1000, text=text))
    assert take.call_args.kwargs["fixtures_only"] is (edit == "unchanged")


def test_the_runs_screen_stops_only_the_work_turn_it_shows(world):  # noqa: F811
    at("build", working="build")
    tree = str(specs.load("budget", oneshot.BRANCH)["worktree"])
    oneshot_build.work._runs[tree] = MagicMock(done=False, turn="t-1", token="shown")
    with patch.object(oneshot_stuck.work, "stop") as stopped:
        oneshot_stuck.stop("budget", oneshot_stuck.Running(turn="shown"))
        assert stopped.call_args.args[0].path == tree and stopped.call_args.args[0].turn == "t-1"   # the work run's id
        stopped.reset_mock()
        for run in (MagicMock(done=False, turn="t-2", token="later"), MagicMock(done=True, turn="t-1", token="shown")):
            oneshot_build.work._runs[tree] = run   # a later turn on the same tree, or the shown one already over
            with pytest.raises(HTTPException) as refused:
                oneshot_stuck.stop("budget", oneshot_stuck.Running(turn="shown"))
            assert refused.value.status_code == 409
        assert not stopped.called
    oneshot_build.work._runs.pop(tree, None)


def test_a_proposal_is_shown_only_where_a_design_word_is_taken(world):  # noqa: F811
    at("pr", stopped={"reason": "block", "detail": "x"})
    held(1000.0)
    assert oneshot_spec.view(specs.load("budget", oneshot.BRANCH))["proposal"] is None


def test_a_proposal_applied_while_its_turn_still_closes_goes_in_when_the_turn_lets_go(world):  # noqa: F811
    now = time.time()
    at("build", stopped={"reason": "block", "detail": "x"}, inflight={"role": "build", "turn": "closing", "sent": now})
    held(now)
    tree = str(specs.load("budget", oneshot.BRANCH)["worktree"])
    with patch.object(oneshot_spec, "start") as started:
        oneshot_stuck.apply("budget", oneshot_stuck.Shown(ts=now))
        assert not started.called and o()["tell_pending"][-1]["contract"]   # the closing turn still holds the run
        oneshot_spec.saved("budget", oneshot={"inflight": None})   # its end clears its mark
        oneshot_build.Turn.alive.discard("closing")
        oneshot_tell.freed(tree)   # and lets the tree go
        assert started.called
