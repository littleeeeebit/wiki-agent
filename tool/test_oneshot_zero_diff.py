"""Targeted fixes with no new commit, using the isolated slice repository and bare origin."""

import hashlib
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from main import (oneshot, oneshot_answers, oneshot_build as build, oneshot_fix, oneshot_measure as measure, oneshot_measure_plan,
                  oneshot_measure_scope as scope, oneshot_measurement_evidence as evidence, oneshot_publish as publish,
                  oneshot_review as review, oneshot_slice as slices, oneshot_smoke, oneshot_spec, specs)
from oneshot_fixtures import git, o, spec, write
from test_main import no_machine_settings  # noqa: F401
from test_oneshot_build import Turn
from test_oneshot_fix_rescue import REPO, active, commit, dependent, prepare, project, start_owner_fix  # noqa: F401
from test_oneshot_slice import save_slice, slice_checkout, sliced  # noqa: F401


def test_choice_is_a_question_unless_an_exclusive_contract_changed(project):  # noqa: F811
    tree, _, _ = prepare(project)
    target = slices.merged(spec())[0]
    why = f"{target['requirements'][0]} failed"
    question = '```choices\n{"question":"Retry?","options":[{"label":"Retry","note":"' + why + '"}]}\n```'
    with slices.at(active()["id"]):
        current = oneshot_spec.spec_of(REPO)
        assert build.fix_turn(tree, Turn(), current, "build", why + "\n" + question) is None
        assert build.fix_turn(tree, Turn(), current, "build", question.replace("question", "invalid")) is None
        assert build.judged_turn(tree, Turn(), current, question, "build", None, "") is None
        assert active()["stopped"]["reason"] == "asked" and not o().get("fixes")
        name = target["contract"][0]
        write(tree, name, "# changed\n")
        with pytest.raises(build.ProtocolRefusal, match=name):
            build.fix_turn(tree, Turn(), current, "build", question)
        assert active()["id"] == current["oneshot"]["active_slice"] and not o().get("fixes")


def test_transport_and_external_errors_do_not_create_fixes(project):  # noqa: F811
    prepare(project)
    target = slices.merged(spec())[0]
    name, req = target["contract"][0], target["requirements"][0]
    owners = {name: {target["id"]}}
    with slices.at(active()["id"]):
        current = oneshot_spec.spec_of(REPO)
        for error in ("HTTP 0", "connection refused", "ECONNREFUSED", "unreachable", "timed out",
                      "connection reset", "failed to connect", "dns error", "WebException"):
            why = f"{req} failed: {error}"
            assert oneshot_fix.implicated(current, owners, why, ()) == {}
            assert build.failed_check_fix(current, "build", why, None) is None
        for error in ("HTTP 503", "invalid_api_key", "content_filter"):
            assert build.failed_check_fix(current, "build", f"{req} failed in {name}: {error}", None) is None
        smoke = ("스모크 실패 — stage: 명령이 1 로 끝났다\nexport failed (HTTP 0)\n"
                 f"otherwise {req} verification will fail while endpoint is unreachable.")
        assert oneshot_fix.implicated(current, owners, smoke, ()) == {}
        assert build.failed_check_fix(current, "build", smoke, None) is None
        assert oneshot_fix.implicated(current, owners, f"{req} failed: unreachable code", ()) == {target["id"]: [req]}
        assert not o().get("fixes")
        assert oneshot_fix.implicated(current, owners, f"{why} in {name}", ())
        assert not oneshot_fix.implicated(current, owners, why, [name])
        assert oneshot_fix.implicated(current, owners, why + f"\n{req} assertion failed", ())


def test_transport_clauses_stay_with_their_failure_line(dependent):  # noqa: F811
    current = spec()
    first, second = slices.merged(current)
    req, other = first["requirements"][0], second["requirements"][0]

    def hits(text):
        return oneshot_fix.implicated(current, {}, oneshot_fix.failures(text), ())

    for text in (f"{req} failed, connection refused", f"{req} failed; timed out",
                 f"{req} check failed, ECONNREFUSED", f"{req} verification failed. Endpoint is unreachable."):
        assert hits(text) == {}
        assert hits(f"{text}\n{other} assertion failed") == {second["id"]: [other]}
    assert hits(f"{req} passed, {other} failed") == {second["id"]: [other]}
    assert hits(f"{req} failed: unreachable code") == {first["id"]: [req]}
    assert hits(f"{req} failed, connection refused test passed") == {first["id"]: [req]}


def _inline(store, work, fn, args, fields):
    store.put(**fields, working=work, stopped=None)
    fn(*args)


@pytest.fixture
def built_fix(project, monkeypatch):  # noqa: F811
    prepare(project)
    start_owner_fix(project)
    fix = active()
    head = fix["slice_base"]
    save_slice(REPO, fix["id"], stage="measure", working="publish", head=head,
               gate={"command": "pytest", "head": head, "passed": True},
               verify={**fix["verify"], "measure": fix["requirements"]},
               regression={"head": head, "ok": True}, smoke={"head": head, "stages": fix["verify"]["smoke"]})
    monkeypatch.setattr(oneshot, "start_worker", _inline)
    monkeypatch.setattr(review, "verdict", lambda *a: {"head": head, "verdict": "approve", "findings": []})
    with slices.at(fix["id"]):
        yield active()


@pytest.mark.parametrize("retry", [False, True])
def test_zero_diff_approval_cleans_orphan_and_resumes(built_fix, project, retry):  # noqa: F811
    fix = built_fix
    tree = Path(fix["worktree"])
    if retry:
        git(tree, "push", "origin", fix["branch"])
        oneshot_spec.store(REPO).stop("fix-publish", "draft failed")
    else:
        oneshot_spec.saved(REPO, oneshot={"auto_merge": None})
        assert o()["auto_merge"] is None
    prompt = review.review_text(oneshot_spec.spec_of(REPO), fix["head"], "empty")
    assert "targeted fix has zero changes" in prompt and fix["implicated_by"]["text"] in prompt
    with patch.object(publish, "published", side_effect=AssertionError), patch.object(
            review, "pre_problem", side_effect=AssertionError), patch.object(review, "measured_text", side_effect=AssertionError):
        if retry:
            assert build.retry_fix(REPO, active())
        else:
            publish.publish(REPO)
    closed = slices.find(spec(), fix["id"])
    assert closed["merge"]["how"] == "no_change" and not closed["pr"]
    assert closed["merge"]["commit"] == fix["slice_base"] == git(project.repo, "rev-parse", "main")
    assert not tree.exists() and not git(project.repo, "ls-remote", "origin", f"refs/heads/{fix['branch']}")
    assert active()["id"] == fix["resume_slice"] and not active()["paused"]
    assert project.sent[-1] == (active()["id"], "build")
    assert closed not in slices.merged_parts(spec())
    assert [pin["slice"] for pin in slices.screen_record(spec())["pins"]] == [fix["slice"]]
    with patch.object(oneshot_fix, "_diff_name_status", side_effect=AssertionError):
        oneshot_fix._add_fix_owners(specs.sh, project.repo, spec(), {})


def test_no_change_gate_propagates_scope_error(built_fix):
    fix = built_fix
    save_slice(REPO, fix["id"], stage="review", working=None, review={"head": fix["head"], "verdict": "approve"})
    with patch.object(build, "check_scope", side_effect=ValueError("scope error")):
        assert build._gate(REPO, oneshot_spec.spec_of(REPO), active(), Path(fix["worktree"])) == "scope error"


def test_refusal_requires_commit_then_publishes_real_fix(built_fix, project, monkeypatch):  # noqa: F811
    fix = built_fix
    tree = Path(fix["worktree"])
    source = next(name for name in oneshot_fix.ownership(specs.sh, tree, spec()) if name not in fix["contract"])
    finding = {"severity": "P1", "area": "result", "reason": "wrong value", "location": f"{source}:1"}
    with patch.object(review, "verdict", return_value={"head": fix["head"], "verdict": "refuse", "findings": [finding]}):
        publish.publish(REPO)
    assert active()["fix"] == "review" and project.sent[-1] == (fix["id"], "build")
    assert oneshot_answers.unchanged(tree, active())
    write(tree, source, "VALUE = 3\n")
    head = commit(tree, "Correct result")
    assert not oneshot_answers.unchanged(tree, active())
    save_slice(REPO, fix["id"], stage="measure", head=head, working="publish", fix=None)
    monkeypatch.setattr(measure, "start", lambda *a: None)
    publish.publish(REPO)
    pr = active()["pr"]
    assert pr["base"] == "main" and project.prs[pr["number"]]["head"] == head
    with patch.object(publish, "published", side_effect=AssertionError):
        measure._ensure_published(REPO, oneshot_spec.spec_of(REPO))


def _decline_measurement(ns, *, measurable):
    prepare(ns)
    target = slices.merged(spec())[0]
    if measurable:
        save_slice(REPO, target["id"], verify={**target["verify"], "measure": target["requirements"]})
    note = f"{target['requirements'][0]} failed"
    run = {"n": 1, "head": active()["head"], "status": "owner", "owner": {"approve": False, "note": note}}
    with slices.at(active()["id"]):
        current = oneshot_spec.saved(REPO, oneshot={"stage": "measure"})
        measure.declined(REPO, current, [run])()
    fix = active()
    assert fix["implicated_by"]["source"] == o()["told"][-1]["source"] == "measure"
    return fix


def test_owner_decline_keeps_gate_and_smoke_only_plan_valid(project):  # noqa: F811
    fix = _decline_measurement(project, measurable=False)
    assert fix["verify"]["measure"] == []
    assert not oneshot_measure_plan.unnamed([], fix)
    with slices.at(fix["id"]), patch.object(measure, "build_check", return_value="") as check:
        current = oneshot_spec.spec_of(REPO)
        assert not slices.verifying(current)
        assert oneshot_smoke.smoked(Path(fix["worktree"]), Turn(), current) == ""
        check.assert_called_once()


def test_owner_measurement_decline_requires_fresh_approval(project, monkeypatch):  # noqa: F811
    fix = _decline_measurement(project, measurable=True)
    assert fix["verify"]["measure"] == fix["requirements"]
    monkeypatch.setattr(publish.oneshot_budget_view, "problem", lambda *a: "")
    with slices.at(fix["id"]):
        head = fix["slice_base"]
        current = oneshot_spec.saved(REPO, oneshot={"stage": "measure", "working": "publish", "head": head})
        assert scope.is_measurement_fix(current) and not evidence.zero_diff_fix_skips_measure(current)
        assert scope.fix_measure_context(current)["needs_owner"]
        episodes = [{"id": "check"}]
        assert scope.slice_episodes(current, {"episodes": episodes}) == episodes
        prompt = review.review_text(current, head, "empty")
        assert "targeted measurement fix." in prompt and "metrics []" not in prompt
        with patch.object(publish, "published", side_effect=AssertionError), patch.object(measure, "start") as start:
            publish.publish(REPO)
            start.assert_called_once_with(REPO, measure.Start(head=head))
        save_slice(REPO, fix["id"], stage="review", measures=[{"n": 1, "mode": "auto", "status": "passed", "head": head}])
        with patch.object(review, "verdict", side_effect=AssertionError):
            review.review(REPO)
        assert active()["stopped"]["reason"] == "measure" and not active()["merge"]


def test_measurement_fix_without_pr_needs_evidence_before_approval(built_fix, monkeypatch):
    fix = built_fix
    raw = spec()
    slices.current(raw)["implicated_by"]["worker"] = "measure"
    specs.save(raw)
    monkeypatch.setattr(publish.oneshot_budget_view, "problem", lambda *a: "")
    monkeypatch.setattr(measure, "planned", lambda *a: {"inputs": []})
    monkeypatch.setattr(measure, "env_of", lambda *a: ({}, {}))
    with patch.object(publish, "published", side_effect=AssertionError), patch.object(measure, "start") as start:
        publish.publish(REPO)
        start.assert_called_once_with(REPO, measure.Start(head=fix["head"]))
        with patch.object(measure, "prepare_stages", return_value=None) as stages:
            measure.measure(REPO)
            stages.assert_called_once()
        save_slice(REPO, fix["id"], stage="review")
        review.review(REPO)
        assert active()["stopped"]["reason"] == "measure" and not active()["merge"]
        record = {"n": 1, "head": fix["head"], "status": "passed", "owner": {"approve": True}}
        current = measure.to_review(REPO, [record])
        assert publish.commented(current, record) == ""
        review.review(REPO)
    assert slices.find(spec(), fix["id"])["merge"]["how"] == "no_change"


def test_zero_diff_measurement_fix_reuses_only_unchanged_production(built_fix, tmp_path):
    raw = spec()
    fix = slices.current(raw)
    fix["implicated_by"]["worker"] = "measure"
    tree = Path(fix["worktree"])
    head = fix["head"]
    entry = {"id": "evaluation", "artifacts": [{"id": "output", "path": "result.txt"}]}
    run = {"id": entry["id"], "n": 1, "head": head, "status": "passed",
           "report_sha256": hashlib.sha256(b"{}").hexdigest(),
           "artifacts": [{**entry["artifacts"][0], "bytes": 2, "sha256": hashlib.sha256(b"ok").hexdigest()}]}
    prior = {"id": "prior", "status": "merged", "head": head, "merge": {"commit": head, "how": "human"},
             "slice": fix["slice"], "resume_slice": fix["resume_slice"], "pre_measures": [run]}
    raw["oneshot"]["fixes"].insert(0, prior)
    folder = tmp_path / f"spec-{REPO}-{fix['id']}"
    saved = folder.parent / f"spec-{REPO}-{prior['id']}" / "pre-measure" / str(run["n"])
    for name in ("pre-measure.log", "pre-measure.log.times"):
        write(saved, name, "")
    write(saved, "manifest.json", json.dumps(run))
    write(saved, "report.json", "{}")
    write(saved, "files/result.txt", "ok")
    assert evidence._reusable_pre_measure(raw, tree, head, folder, entry)
    write(tree, "production.py", "value = 2\n")
    fix["slice_base"] = fix["head"] = commit(tree, "Change production before the next fix")
    assert evidence.zero_diff_fix(raw)
    assert not evidence._reusable_pre_measure(raw, tree, fix["head"], folder, entry)


def test_restart_recovers_approved_fix_and_preserves_moved_remote(built_fix, project):  # noqa: F811
    fix = built_fix
    paused = slices.find(spec(), fix["resume_slice"])
    ref = f"refs/heads/{fix['branch']}"
    git(project.repo, "push", "origin", f"{paused['head']}:{ref}")
    save_slice(REPO, fix["id"], stage="review", working=None, review={"head": fix["head"], "verdict": "approve"})
    build.recover_slices(REPO, o())
    assert slices.find(spec(), fix["id"])["merge"]["how"] == "no_change"
    assert git(project.repo, "ls-remote", "origin", ref).split()[0] == paused["head"]
    assert active()["id"] == paused["id"]


def test_integration_keeps_only_unresolved_refusal(project):  # noqa: F811
    tree, before, base = prepare(project)
    refused = {"head": before, "verdict": "refuse", "findings": [
        {"severity": "P1", "area": "keep"}, {"severity": "P2"}, {"severity": "P1", "device": "later"},
        {"severity": "P0", "later": "later"}, {"severity": "P1", "area": "Resolved"},
    ]}
    paused = dict(active(), fix="review", reviews=[refused], rulings={"resolved": {"keep": "build"}})
    fix = {"merge": {"commit": base}}
    same = oneshot_fix.integrate(specs.sh, project.repo, paused, fix)
    assert same["fix"] == "review" and not same["pending_review_findings"]
    write(project.repo, "other.py", "value = 1\n")
    fix["merge"]["commit"] = commit(project.repo, "Update upstream")
    merged = oneshot_fix.integrate(specs.sh, project.repo, paused, fix)
    assert merged["fix"] == "review" and merged["pending_review_findings"] == {"head": before, "indices": [0]}
    write(tree, "repair.py", "result = 1\n")
    paused["head"] = commit(tree, "Address refusal")
    repaired = oneshot_fix.integrate(specs.sh, project.repo, paused, fix)
    assert repaired["fix"] is None and not repaired["pending_review_findings"]
    assert repaired.keys() <= slices.SLICE_FIELDS


def test_integrated_repair_waits_for_next_contract_decision(project):  # noqa: F811
    _, before, base = prepare(project)
    stop = {"reason": "fake", "state": "build", "fake_review": {"owner_slice": "S2"}}
    pending = {"head": before, "indices": [3], "next_stop": stop}
    paused = dict(active(), fix="review", pending_review_findings=pending)
    write(project.repo, "other.py", "value = 1\n")
    landed = commit(project.repo, "Repair first owner")
    fields = oneshot_fix.integrate(specs.sh, project.repo, paused, {"merge": {"commit": landed}})
    assert fields["head"] != before and fields["working"] is None and fields["stopped"] == stop
    assert fields["pending_review_findings"] == {"head": before, "indices": [3]}


def test_resume_repairs_follow_the_unchanged_head():
    pending = {"head": "prior", "indices": [1]}
    assert oneshot_fix._resume_repair({"pending_review_findings": pending}, "a", "b") == ("review", pending)
    for reason in ("plan", "moved", "measure"):
        paused = {"fix": reason, "measures": [{"head": "a"}]}
        assert oneshot_fix._resume_repair(paused, "a", "a") == (reason, None)
        assert oneshot_fix._resume_repair(paused, "a", "b") == (None, None)
    assert oneshot_fix._resume_repair({"fix": "measure", "measures": [{"head": "b"}]}, "a", "a") == (None, None)
    assert oneshot_fix._resume_repair({"fix": "measure", "measures": [None]}, "a", "a") == (None, None)


def test_review_with_no_remaining_blockers_is_cleared():
    refused = {"head": "a", "verdict": "refuse", "findings": [{"severity": "P1", "area": "Resolved"}]}
    paused = {"fix": "review", "reviews": [refused], "rulings": {"resolved": {"keep": "build"}}}
    for head in ("a", "b"):
        assert oneshot_fix._resume_repair(paused, "a", head) == (None, None)
