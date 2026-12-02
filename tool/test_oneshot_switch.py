"""Plan 21a: a stopped run's models change, and the new model takes over from a server-written handoff."""

from __future__ import annotations

from unittest.mock import patch

import pytest
from fastapi import HTTPException

import setup_chat
from main import channels, oneshot, oneshot_spec, oneshot_switch, specs
from test_oneshot_spec import fenced, o, world  # noqa: F401 — `world` is the temporary worktree's fixture

CODEX = [{"id": "codex:gpt-6.2-sol", "is_default": True, "efforts": [{"id": e} for e in ("", "high")]}]
BEFORE = {"spec": {"model": "fable", "effort": "high"}, "build": {"model": "opus", "effort": "high"},
          "review": {"model": "codex:gpt-6.2-sol", "effort": "high"}, "critic": {"model": "", "effort": ""}}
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


def test_a_stopped_run_takes_new_models_and_its_work_cell_and_reviewer_follow(world, logins):
    stopped()
    oneshot_switch.switch_spec("budget", oneshot.Models(**AFTER))
    spec = specs.load("budget", oneshot.BRANCH)
    assert spec["oneshot"]["models"] == AFTER
    assert spec["cell"] == {**AFTER["build"], "fast": False} and spec["reviewer"] == AFTER["review"]
    assert spec["oneshot"]["switched"]["roles"] == ["build", "spec"]
    assert spec["oneshot"]["stopped"]["reason"] == "block"   # the switch never resumes: `[재개]` does


def test_a_switch_is_refused_while_a_turn_runs_with_nothing_changed_or_on_a_logged_out_cli(world, logins):
    oneshot_spec.saved("budget", oneshot={"models": BEFORE, "working": "build"})
    with pytest.raises(HTTPException) as running:
        oneshot_switch.switch_spec("budget", oneshot.Models(**AFTER))
    stopped(working=None)
    with pytest.raises(HTTPException) as same:
        oneshot_switch.switch_spec("budget", oneshot.Models(**BEFORE))
    logins["codex"] = False
    with pytest.raises(HTTPException) as out:
        oneshot_switch.switch_spec("budget", oneshot.Models(**AFTER))
    with pytest.raises(HTTPException) as critic:   # a Codex session cannot carry the screenshots yet
        oneshot_switch.switch_spec("budget", oneshot.Models(**{**BEFORE, "critic": {"model": "codex:gpt-6.2-sol", "effort": ""}}))
    assert (running.value.status_code, same.value.status_code, out.value.status_code, critic.value.status_code) == (409, 400, 409, 400)
    assert "Codex 에 로그인돼 있지 않다" in out.value.detail
    assert o()["models"] == BEFORE and not o().get("switched")


def test_the_new_model_gets_the_record_once_and_the_next_turn_goes_on_without_it(world, logins):
    stopped(gate="pytest -q", contract=["tests/test_budget.py"],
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
    for line in ("Goal: 가계부", "Gate command: `pytest -q`", "- `tests/test_budget.py`", "Claude 구독이 끝났다",
                 "- [P1] app.py:3: 합계가 틀린다"):
        assert line in first, line
    assert second == "Split the features."
    assert o()["switched"]["roles"] == ["build"]   # the build's session has not taken it yet
    assert o()["answering"]["split"] == AFTER["spec"]


def test_a_run_past_its_pr_switches_only_while_its_work_is_stopped(world, logins):
    oneshot_spec.saved("budget", oneshot={"models": BEFORE, "stage": "done"})
    with pytest.raises(HTTPException):
        oneshot_switch.switch_spec("budget", oneshot.Models(**AFTER))
    assert oneshot_spec.view(oneshot_spec.spec_of("budget"))["switchable"] is False
    oneshot_spec.saved("budget", stopped={"reason": "review", "detail": "리뷰어가 멈췄다"})
    assert oneshot_spec.view(oneshot_spec.spec_of("budget"))["switchable"] is True
    oneshot_switch.switch_spec("budget", oneshot.Models(**AFTER))
    assert specs.load("budget", oneshot.BRANCH)["reviewer"] == AFTER["review"]
