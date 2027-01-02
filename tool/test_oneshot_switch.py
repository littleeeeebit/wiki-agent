"""Plan 21a: a stopped run's models change, and the new model takes over from a server-written handoff."""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi import HTTPException

import setup_chat
from main import channels, oneshot, oneshot_spec, oneshot_switch, specs
from test_main import no_machine_settings  # noqa: F401 — isolate the spec store per test
from test_oneshot_spec import fenced, o, world  # noqa: F401 — `world` is the temporary worktree's fixture

CODEX = [{"id": "codex:gpt-6.2-sol", "is_default": True, "efforts": [{"id": e} for e in ("", "high")]}]
BEFORE = {"spec": {"model": "fable", "effort": "high"}, "build": {"model": "opus", "effort": "high"},
          "review": {"model": "codex:gpt-6.2-sol", "effort": "high"}, "critic": {"model": "", "effort": ""},
          "evaluator": {"model": "", "effort": ""}}
AFTER = {**BEFORE, "spec": {"model": "codex:gpt-6.2-sol", "effort": "high"},
         "build": {"model": "codex:gpt-6.2-sol", "effort": ""}}


@pytest.fixture
def logins():
    """Which CLIs report a login; the check never calls a model."""

    seen = {"claude": True, "codex": True}
    with patch.object(setup_chat, "logged_in", lambda who: seen[who]), \
         patch.object(channels, "codex_models", lambda: CODEX):
        yield seen


def stopped(**more) -> None:
    oneshot_spec.saved("budget", oneshot={"models": BEFORE, **more})
    oneshot_spec.store("budget").stop("block", "모델 턴이 실패했다 — Claude 구독이 끝났다")


def test_a_stopped_run_takes_new_models_and_its_work_cell_and_reviewer_follow(world, logins):  # noqa: F811
    stopped()
    oneshot_switch.switch_spec("budget", oneshot.Models(**AFTER))
    spec = specs.load("budget", oneshot.BRANCH)
    assert spec["oneshot"]["models"] == AFTER
    assert spec["cell"] == {**AFTER["build"], "fast": False} and spec["reviewer"] == AFTER["review"]
    assert spec["oneshot"]["switched"]["roles"] == ["build", "spec"]
    assert spec["oneshot"]["stopped"]["reason"] == "block"   # the switch never resumes: `[재개]` does


def test_a_switch_is_refused_while_a_turn_runs_with_nothing_changed_or_on_a_logged_out_cli(world, logins):  # noqa: F811
    oneshot_spec.saved("budget", oneshot={"models": BEFORE, "working": "build"})
    with pytest.raises(HTTPException) as running:
        oneshot_switch.switch_spec("budget", oneshot.Models(**AFTER))
    stopped(working=None)
    with pytest.raises(HTTPException) as same:
        oneshot_switch.switch_spec("budget", oneshot.Models(**BEFORE))
    logins["codex"] = False
    with pytest.raises(HTTPException) as out:
        oneshot_switch.switch_spec("budget", oneshot.Models(**AFTER))
    assert (running.value.status_code, same.value.status_code, out.value.status_code) == (409, 400, 409)
    assert "codex 에 로그인돼 있지 않다" in out.value.detail   # the provider's own name, never a Codex-or-Claude guess
    assert o()["models"] == BEFORE and not o().get("switched")
    logins["codex"] = True   # a Codex critic: its session carries the screenshots (plan 21b)
    oneshot_switch.switch_spec("budget", oneshot.Models(**{**BEFORE, "critic": {"model": "codex:gpt-6.2-sol", "effort": ""}}))
    assert o()["models"]["critic"]["model"] == "codex:gpt-6.2-sol" and o()["switched"]["roles"] == ["critic"]


def test_the_new_model_gets_the_record_once_and_the_next_turn_goes_on_without_it(world, logins):  # noqa: F811
    stopped(gate="pytest -q", contract=["tests/test_budget.py"],
            broken="old failure <!-- wiki:model-profile:claude -->old guidance<!-- /wiki:model-profile -->",
            measures=[{"n": 9, "head": "abc", "status": "failed", "error": "full dub failed", "folder": "m9-abc"}],
            cut_measures=[{"n": 10, "head": "def", "why": "owner stopped", "folder": "m10-def-cut1"}],
            reviews=[{"verdict": "changes", "findings": [{"severity": "P1", "location": "app.py:3", "reason": "합계가 틀린다"}]}])
    oneshot_switch.switch_spec("budget", oneshot.Models(**AFTER))
    sent = []

    def ask(store, role, system, text, *a, **k):
        sent.append(text)
        return fenced("oneshot-features", {"ok": True}), {"cost_usd": 0.1, "asked": AFTER["spec"]}, True

    with patch.object(oneshot, "ask", ask):
        for _ in range(2):
            assert oneshot.turned(oneshot_spec.store("budget"), "split", "system", "Split the features.",
                                  "oneshot-features", lambda v: v) == {"ok": True}
    first, second = sent
    assert first.startswith("# You take over this run") and first.endswith("Split the features.")
    assert "old failure" in first and "old guidance" not in first and "wiki:model-profile" not in first
    for line in ("Goal: 가계부", "Gate command: `pytest -q`", "- `tests/test_budget.py`", "Claude 구독이 끝났다",
                 "- [P1] app.py:3: 합계가 틀린다", "full dub failed", "measure/m9-abc", "owner stopped", "measure/m10-def-cut1"):
        assert line in first, line
    assert second == "Split the features."
    assert o()["switched"]["roles"] == ["build"]   # the build's session has not taken it yet
    assert o()["answering"]["split"] == AFTER["spec"]


def test_a_run_past_its_pr_switches_only_while_its_work_is_stopped(world, logins):  # noqa: F811
    oneshot_spec.saved("budget", oneshot={"models": BEFORE, "stage": "done"})
    with pytest.raises(HTTPException):
        oneshot_switch.switch_spec("budget", oneshot.Models(**AFTER))
    assert oneshot_spec.view(oneshot_spec.spec_of("budget"))["switchable"] is False
    oneshot_spec.saved("budget", stopped={"reason": "review", "detail": "리뷰어가 멈췄다"})
    assert oneshot_spec.view(oneshot_spec.spec_of("budget"))["switchable"] is True
    oneshot_switch.switch_spec("budget", oneshot.Models(**AFTER))
    assert specs.load("budget", oneshot.BRANCH)["reviewer"] == AFTER["review"]


def test_the_handoff_keeps_the_stop_after_resume_clears_it_and_lists_the_runs_commits(world, logins):  # noqa: F811
    import subprocess
    base = subprocess.run(["git", "rev-parse", "HEAD"], cwd=world, capture_output=True, text=True).stdout.strip()
    subprocess.run(["git", "commit", "--allow-empty", "-m", "add the ledger"], cwd=world, check=True, capture_output=True)
    stopped(stage="build")
    oneshot_spec.saved("budget", start_head=base)
    oneshot_switch.switch_spec("budget", oneshot.Models(**AFTER))
    oneshot_spec.saved("budget", oneshot={"stopped": None,   # `[재개]` clears the stop before the build reads it
                                          "front_head": base,   # R2 approved: the screens as the parser saves them
                                          "front": {"screens": [{"id": "S1", "route": "/", "purpose": "한 달 지출을 본다"}]}})
    text = oneshot_switch.lead(oneshot_spec.store("budget"), "build")
    for line in ("Claude 구독이 끝났다", "add the ledger", "- `S1` `/`: 한 달 지출을 본다", "Stage now: `build`"):
        assert line in text, line


def test_a_switch_saved_meanwhile_or_a_live_deep_search_refuses_the_switch(world, logins):  # noqa: F811
    import threading
    stopped()

    def meanwhile(model):   # another window's switch lands during this one's login check
        oneshot_spec.saved("budget", oneshot={"models": {**BEFORE, "critic": {"model": "sonnet", "effort": ""}}})
        return ""

    with patch.object(oneshot_switch, "provider_ready", meanwhile), pytest.raises(HTTPException) as stale:
        oneshot_switch.switch_spec("budget", oneshot.Models(**AFTER))
    assert stale.value.status_code == 409 and o()["models"]["critic"]["model"] == "sonnet"
    gate = threading.Event()
    worker = threading.Thread(target=gate.wait, daemon=True)
    worker.start()
    try:
        with patch.dict(oneshot._workers, {"research:budget": worker}):
            assert oneshot_spec.view(oneshot_spec.spec_of("budget"))["switchable"] is False
            with pytest.raises(HTTPException) as busy:
                oneshot_switch.switch_spec("budget", oneshot.Models(**{**AFTER, "critic": {"model": "sonnet", "effort": ""}}))
    finally:
        gate.set()
    assert busy.value.status_code == 409


def test_a_review_loop_repair_carries_the_handoff_once_and_another_spec_none(world, logins):  # noqa: F811
    stopped(stage="done")
    oneshot_spec.saved("budget", stopped={"reason": "review", "detail": "리뷰어가 멈췄다"})
    oneshot_switch.switch_spec("budget", oneshot.Models(**AFTER))
    assert o()["switched"]["roles"] == ["build", "spec"]   # past the PR each review round's instruction is whole
    lead, took = oneshot_switch.carried(specs.load("budget", oneshot.BRANCH))
    assert "리뷰어가 멈췄다" in lead
    took()
    assert oneshot_switch.carried(specs.load("budget", oneshot.BRANCH))[0] == ""
    assert oneshot_switch.carried({"repo": "other"})[0] == ""


def test_a_proposal_is_not_handed_over_as_approved_and_a_failing_history_leaves_the_handoff_whole(world, logins):  # noqa: F811
    stopped(stage="build", design={"kind": "web"})   # a design with no `design_head` is still a proposal
    oneshot_spec.saved("budget", start_head="0" * 40)
    oneshot_switch.switch(oneshot_spec.store("budget"), oneshot.Models(**AFTER), "budget")   # the stub renders no view
    with patch.object(oneshot_switch, "git", side_effect=OSError("the folder is gone")):
        text = oneshot_switch.lead(oneshot_spec.store("budget"), "build")
    assert "approved design" not in text and "Stage now: `build`" in text and "Claude 구독이 끝났다" in text


def test_a_switch_waits_for_the_owners_worktree_turn_and_a_failed_acknowledgement_stays_owed(world, logins):  # noqa: F811
    from main import work
    stopped()
    tree = str(Path(specs.load("budget", oneshot.BRANCH)["worktree"]))
    spelled = tree.upper() if os.name == "nt" else tree   # the picker's spelling of the same directory
    with patch.dict(work._busy, {spelled: object()}):
        view = oneshot_spec.view(oneshot_spec.spec_of("budget"))
        assert (view["switchable"], view["ending"]) == (False, True)   # the screen reads on until the turn ends
        with pytest.raises(HTTPException) as busy:
            oneshot_switch.switch_spec("budget", oneshot.Models(**AFTER))
    assert busy.value.status_code == 409 and not o().get("switched")
    oneshot_switch.switch_spec("budget", oneshot.Models(**AFTER))
    assert tree not in work._busy   # the switch never takes the tree, so no queued instruction waits on it
    store = oneshot_spec.store("budget")
    with patch.object(store, "put", side_effect=OSError("disk full")):
        oneshot_switch.taken(store, "build")   # logged, never raised into the sent turn's cleanup
    assert "build" in o()["switched"]["roles"]


def test_a_run_record_whose_bootstrap_made_the_spec_takes_no_switch():
    assert oneshot_switch.switchable({"stopped": {"reason": "restart"}, "steps": {}}, "r-none") is True
    assert oneshot_switch.switchable({"stopped": {"reason": "restart"}, "steps": {"spec": 1}}, "r-none") is False
    assert oneshot_switch.ending("r-none") is False   # only the owner's `[재개]` moves it: the screen polls nothing


def test_past_the_pr_the_review_loops_stop_reads_on_while_a_turn_holds_the_tree(world, logins):  # noqa: F811
    from main import work
    stopped(stage="done", stopped=None)
    oneshot_spec.saved("budget", stopped={"reason": "review", "detail": "리뷰어가 멈췄다"})
    tree = str(Path(specs.load("budget", oneshot.BRANCH)["worktree"]))
    with patch.dict(work._busy, {tree: object()}):
        view = oneshot_spec.view(oneshot_spec.spec_of("budget"))
    assert (view["switchable"], view["ending"]) == (False, True)
    view = oneshot_spec.view(oneshot_spec.spec_of("budget"))
    assert (view["switchable"], view["ending"]) == (True, False)


def test_a_spec_switch_lets_a_design_revision_run_on_the_new_spec_model(world, logins):  # noqa: F811
    from main import oneshot_tell
    stopped(design_author={"model": "fable", "effort": "high"})
    oneshot_switch.switch(oneshot_spec.store("budget"), oneshot.Models(**AFTER), "budget")
    assert o()["design_author"] is None
    assert oneshot.role_config("design", oneshot_tell.authored(oneshot_spec.store("budget")))["model"] == "codex:gpt-6.2-sol"


def test_a_spec_switch_sends_a_builds_escalation_to_the_new_spec_model_and_keeps_the_recorded_author(world, logins):  # noqa: F811
    from main import handoff
    stopped(stage="build", design_head="0" * 40)
    oneshot_spec.saved("budget", author={"model": "fable", "effort": "high"})   # pinned at the R1 approval
    spec = specs.load("budget", oneshot.BRANCH)
    assert handoff.author_of(spec)["model"] == "fable"
    oneshot_switch.switch(oneshot_spec.store("budget"), oneshot.Models(**AFTER), "budget")
    spec = specs.load("budget", oneshot.BRANCH)
    assert (handoff.author_of(spec), spec["author"]["model"]) == (AFTER["spec"], "fable")
    lead, _ = oneshot_switch.carried(spec, "spec")   # the escalation is the new spec model's first turn
    assert "Claude 구독이 끝났다" in lead
    default = {"model": "claude:default", "effort": ""}   # `Claude 기본`: the route stays, on the CLI's default
    assert handoff.author_of({**spec, "oneshot": {**spec["oneshot"], "models": {**AFTER, "spec": default}}}) == default


def test_a_legacy_approved_spec_keeps_the_route_it_had_and_a_refused_answer_keeps_the_handoff(world, logins):  # noqa: F811
    from main import handoff
    stopped(stage="build", design_head="0" * 40, design_author={"model": "fable", "effort": "high"})   # no `author`
    oneshot_switch.switch(oneshot_spec.store("budget"), oneshot.Models(**{**AFTER, "spec": {"model": "claude:default", "effort": ""}}),
                          "budget")
    spec = specs.load("budget", oneshot.BRANCH)
    assert handoff.author_of(spec) == {"model": "claude:default", "effort": ""}   # the route it had, on the CLI default
    record = lambda kind: {"escalations": [{"ts": 1, "answer": {"kind": kind}}]}   # noqa: E731
    assert [handoff.served(record(k), 1) for k in ("refused", "stopped", "failed", "person", "guidance", "spec-update")] \
        == [False, False, False, False, True, True]   # only an applied answer takes the handoff
    assert handoff.served({}, 1) is False
    earlier = {**spec, "oneshot": {**spec["oneshot"], "spec_switched": True}}   # an earlier build's flag: no route
    assert handoff.author_of(earlier) == {} and handoff.author_of({**earlier, "author": {"model": "fable"}}) == {"model": "claude:default", "effort": ""}


def test_a_legacy_spec_with_no_route_gets_none_from_a_switch(world, logins):  # noqa: F811
    from main import handoff
    stopped(stage="build", design_head="0" * 40, models={**BEFORE, "spec": {"model": "", "effort": ""}})
    oneshot_switch.switch(oneshot_spec.store("budget"), oneshot.Models(**AFTER), "budget")
    assert handoff.author_of(specs.load("budget", oneshot.BRANCH)) == {}


def test_a_spec_switch_gives_no_route_to_a_finished_task_that_had_none(world, logins):  # noqa: F811
    from main import handoff
    stopped(stage="done")
    oneshot_spec.saved("budget", stopped={"reason": "review", "detail": "리뷰어가 멈췄다"})
    oneshot_switch.switch(oneshot_spec.store("budget"), oneshot.Models(**AFTER), "budget")
    assert handoff.author_of(specs.load("budget", oneshot.BRANCH)) == {}   # the owner still decides


@pytest.mark.usefixtures("world")
def test_handoff_uses_the_new_test_contract_and_leaves_superseded_research_in_history():
    stopped(stage="tests")
    oneshot_spec.saved("budget", requirements=[{"id": "R1", "text": "new requirement", "postconditions": ["ok"]}],
                       done=["gate", "R1: stale requirement"], oneshot={
                           "active_slice": "F2", "source_exclusions": [{"terms": ["retired"], "ts": 10}],
                           "research": {"rounds": [{"word": "stale research", "ts": 5}]},
                           "fixes": [{"id": "F2", "stage": "tests", "resume_slice": "S1",
                                      "revision": {"checkpoint": "v"}, "requirements": ["R1"], "gate": {"command": "gate"}}]})
    with oneshot_spec.oneshot_slice.at("F2"):
        text = oneshot_switch.document(oneshot_spec.store("budget"))
    assert "new requirement" in text and "stale" not in text
    assert oneshot_spec.raw("budget")["oneshot"]["research"]["rounds"][0]["word"] == "stale research"
