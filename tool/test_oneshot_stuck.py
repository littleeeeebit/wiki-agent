"""What the owner holds when a oneshot is stuck (`docs/plans/oneshot/20-owner-unsticks-a-run.md`)."""

import time
from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException

from main import oneshot, oneshot_build, oneshot_sheet as sheet, oneshot_spec, oneshot_stuck, oneshot_tell, specs
from test_main import no_machine_settings  # noqa: F401 — the fixture is autouse
from test_oneshot_spec import DESIGN, REQS, world  # noqa: F401 — `world` is a fixture
from test_oneshot_tell import at, o, retold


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


def test_the_tests_turn_after_a_rewrite_names_what_changed_and_forbids_tests_the_design_contradicts(world):  # noqa: F811
    at("tests", tests_head="t" * 40, retold=[{"words": ["w"], "said": ["w"], "changed": ["A1", "T29"], "ts": 1.0}])
    text = oneshot_tell.tests_told(o(), "BODY")
    assert "The design items that changed: A1, T29." in text and "assert a flow the design replaced" in text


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


def test_the_runs_screen_stops_its_running_work_turn_and_refuses_when_none_runs(world):  # noqa: F811
    at("build", working="build")
    tree = str(specs.load("budget", oneshot.BRANCH)["worktree"])
    oneshot_build.work._runs[tree] = MagicMock(done=False, turn="t-1")
    with patch.object(oneshot_stuck.work, "stop") as stopped:
        oneshot_stuck.stop("budget")
    assert stopped.call_args.args[0].path == tree and stopped.call_args.args[0].turn == "t-1"
    oneshot_build.work._runs[tree] = MagicMock(done=True, turn="t-1")
    with pytest.raises(HTTPException) as none:
        oneshot_stuck.stop("budget")
    assert none.value.status_code == 409
    oneshot_build.work._runs.pop(tree, None)
