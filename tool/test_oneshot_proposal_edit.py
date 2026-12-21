"""The design model edits an oversized held proposal before the owner approves it."""

import json
from unittest.mock import patch

import pytest

from main import handoff, oneshot, oneshot_proposal_edit as edit, oneshot_spec, oneshot_stuck as stuck
from test_handoff import Run
from test_main import no_machine_settings  # noqa: F401
from test_oneshot_spec import world  # noqa: F401
from test_oneshot_stuck import held
from test_oneshot_tell import at, o


def block(name, value):
    return f"```{name}\n{json.dumps(value, ensure_ascii=False)}\n```"


def test_a_new_oversized_escalation_starts_the_editor_without_opening_the_screen(world):  # noqa: F811
    at("build", working="build")
    proposal = {"reason": "반복을 줄인다", "changes": [{"id": "T129", "before": "", "after": "조건 " * 10100}]}
    threads = []
    with patch.object(edit.threading.Thread, "start", lambda t: threads.append(t)), \
            patch.object(oneshot, "ask", return_value=(block("oneshot-edit", {"unable": "조건을 모두 담을 수 없다"}), {}, True)):
        handoff.applied(world, world, Run(), oneshot_spec.spec_of("budget"), [], {"ts": 321}, block("spec-update", proposal))
        assert len(threads) == 1 and o()["stopped"]
        threads[0].run()
    view = stuck.proposal(oneshot_spec.spec_of("budget"))
    assert view["editing"] == "failed" and view["text"] == stuck.word({}, proposal)


def test_the_design_model_rewrites_and_checks_the_full_original_before_the_owner_can_apply(world):  # noqa: F811
    author = {"model": "codex:gpt-6-astra", "effort": "high"}
    at("build", stopped={"reason": "block"}, design_author=author)
    held(1000, done=["T129 " + "현재 빌드의 증거를 확인한다. " * 2000 + "200ms 이내."])
    spec = oneshot_spec.spec_of("budget")
    original = stuck.proposal(spec)["text"]
    compact = "묶음 방식과 어긋난 고정 테스트를 고친다. T129에서 현재 빌드의 증거와 200ms 이내 조건을 확인한다. 설치하지 않는다."
    seen = []

    def ask(store, role, system, text, **kwargs):
        assert role == "design" and oneshot.role_config(role, store) == author and kwargs["tools"] == ""
        req = json.loads(text)
        assert req["original"] == original and len(original) > stuck.MAX_PROPOSAL
        seen.append(system)
        if system == edit.WRITE:
            return block("oneshot-edit", {"text": compact}), {}, True
        assert req["edited"] == compact
        return block("oneshot-equivalence", {"equivalent": True, "differences": [], "coverage": [
            "고친다", "묶음 방식과 어긋난 고정 테스트", "T129", "현재 빌드의 증거와 200ms 이내 조건", "설치하지 않는다", "설치하지 않는다"]}), {}, True

    threads = []
    with patch.object(edit.threading.Thread, "start", lambda t: threads.append(t)), patch.object(oneshot, "ask", ask):
        edit.schedule("budget", 999)
        edit.schedule("budget", 1000)
        edit.schedule("budget", 1000)
        assert len(threads) == 1 and stuck.proposal(spec)["editing"] == "running"
        threads[0].run()
        edit.schedule("budget", 1000)
        assert len(threads) == 1
    fresh = oneshot_spec.spec_of("budget")
    view = stuck.proposal(fresh)
    assert view["editing"] == "ready", view.get("edit_error")
    assert view["text"] == compact and view["original"] == original and view["editing"] == "ready"
    assert seen == [edit.WRITE, edit.CHECK] and not o().get("tell_pending")
    assert fresh["escalations"][-1]["answer"] == spec["escalations"][-1]["answer"]
    assert stuck.apply("budget", stuck.Shown(ts=1000, text=original))["proposal"]["text"] == compact
    assert not o().get("tell_pending")
    with patch.object(oneshot_spec, "start"):
        stuck.apply("budget", stuck.Shown(ts=1000, text=view["text"]))
    assert o()["tell_pending"][-1]["text"] == compact and o()["tell_pending"][-1]["contract"]


def test_a_weaker_edit_goes_back_to_the_editor_with_the_difference():
    source = "T129 requires the source; private clips must stay local."
    calls = []
    def ask(system, req):
        calls.append(system)
        if system == edit.CHECK:
            ok = "local" in req["edited"]
            return block("oneshot-equivalence", {"equivalent": ok, "coverage": [req["edited"]],
                                                 "differences": [] if ok else ["missing privacy rule"]})
        if "correction" in req:
            assert "privacy rule" in req["correction"] and req["original"] == source
            return block("oneshot-edit", {"text": "T129: require source; private clips local."})
        return block("oneshot-edit", {"text": "T129: require source."})
    assert "local" in edit.edited(source, 45, ask)
    assert calls == [edit.WRITE, edit.CHECK, edit.WRITE, edit.CHECK]


@pytest.mark.parametrize("candidate", ["no measurements", "T129 201ms", "T129 200ms " + "x" * 80])
def test_missing_literals_or_another_oversized_edit_never_reaches_approval(candidate):
    def ask(system, request):
        assert system == edit.WRITE
        return block("oneshot-edit", {"text": candidate})
    with pytest.raises(ValueError):
        edit.edited("T129 must stay within 200ms", 24, ask)


@pytest.mark.parametrize("coverage", [[], ["absent quote", "private"], ["private"]])
def test_approval_without_evidence_for_each_original_line_is_refused(coverage):
    def ask(system, request):
        if system == edit.WRITE:
            return block("oneshot-edit", {"text": "Run locally; stay private."})
        return block("oneshot-equivalence", {"equivalent": True, "differences": [], "coverage": coverage})
    with pytest.raises(ValueError, match="각 항목"):
        edit.edited("Run locally.\nKeep clips private.", 30, ask)


@pytest.mark.parametrize("sliced", [False, True])
def test_a_failed_edit_keeps_the_original_and_waits_for_an_explicit_retry(world, sliced):  # noqa: F811
    stop = {"reason": "block"}
    if sliced:
        at("build", active_slice="S1", slices=[{"id": "S1", "stage": "build", "stopped": stop}])
    else:
        at("build", stopped=stop)
    held(1000, done=["가" * (stuck.MAX_PROPOSAL + 1)])
    threads = []
    with patch.object(edit.threading.Thread, "start", lambda t: threads.append(t)), \
            patch.object(oneshot, "ask", side_effect=RuntimeError("quota")):
        stuck.shorten("budget", stuck.EditRequest(ts=1000))
        threads[0].run()
        view = oneshot_spec.view(oneshot_spec.spec_of("budget"))["proposal"]
        assert view["editing"] == "failed" and "quota" in view["edit_error"] and len(view["text"]) > view["limit"]
        stuck.shorten("budget", stuck.EditRequest(ts=1000))
        assert len(threads) == 1
        stuck.shorten("budget", stuck.EditRequest(ts=1000, retry=True))
        assert len(threads) == 2
        held(2000, done=["new proposal"])
        threads[1].run()
        fresh = oneshot_spec.spec_of("budget")
        assert oneshot_spec.view(fresh)["proposal"]["ts"] == 2000 and "proposal_edit" not in fresh["escalations"][-1]


@pytest.mark.parametrize("length", [12375, 15345, 29999, 30000, 30001])
def test_composed_unicode_limit_on_shorten_and_apply(world, length):  # noqa: F811
    at("build", stopped={"reason": "block"})
    held(1000, done=["x"])
    n = len(stuck.proposal(oneshot_spec.spec_of("budget"))["text"])
    held(1000, done=["🎧" + "가" * (length - n)])
    try:
        with patch.object(edit.threading.Thread, "start") as start, patch.object(oneshot_spec, "start"):
            shown = stuck.shorten("budget", stuck.EditRequest(ts=1000))["proposal"]
            assert len(shown["text"]) == length
            stuck.apply("budget", stuck.Shown(ts=1000))
            assert start.call_count == int(length > 30000)
            assert bool(o().get("tell_pending")) == (length <= 30000)
    finally:
        edit.ACTIVE.discard(("spec:budget", 1000))
        edit.ACTIVE.discard(("budget", 1000))
