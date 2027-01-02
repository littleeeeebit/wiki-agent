"""oneshot step 3c: the backend review, read-only, between agents and before any pull request.

See `docs/plans/oneshot/3-spec-backend.md` ("Backend review"). The review turn
(`oneshot.ask`) is a stand-in; Git runs in a temporary worktree.
"""

import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import HTTPException

from main import (loop, oneshot, oneshot_build, oneshot_critique, oneshot_review, oneshot_sheet as sheet,
                  oneshot_slice, oneshot_spec, query, specs, work)
from oneshot_fixtures import git, o
from test_main import no_machine_settings  # noqa: F401 — the fixture is autouse
from test_oneshot_spec import DESIGN, GLOSSARY, PROFILE, REQS, fenced, world  # noqa: F401 — `world` is a fixture


@pytest.fixture
def reviewed(world):  # noqa: F811 — the imported fixture, requested by name
    base = git(world, "rev-parse", "HEAD")
    (world / "budget_app.py").write_text("def add(amount):\n    return amount\n", encoding="utf-8")
    git(world, "add", "budget_app.py")
    git(world, "commit", "-m", "build")
    head = git(world, "rev-parse", "HEAD")
    oneshot_spec.saved("budget", start_head=base, requirements=REQS, oneshot={
        "glossary": GLOSSARY, "stage": "review", "design": sheet.parsed(DESIGN), "tests_head": base,
        "contract": ["test_budget.py"], "gate": "uv run pytest", "built_head": head, "working": "review",
        "profile": PROFILE, "measures": [approved(head)],
        "models": {"review": {"model": "agy:fixture", "effort": ""}}})
    sent = []
    with patch.object(oneshot_build, "send", lambda *a: sent.append(a)):
        yield world, head, sent


def approved(head: str, n: int = 1) -> dict:
    """The owner's approval of `head`'s real measurement, without which no review runs (`oneshot_measure`)."""

    return {"n": n, "head": head, "status": "owner", "metrics": [], "notes": "",
            "owner": {"approve": True, "note": "들어 봤다", "ts": 0}}


def verdict(head, kind="approve", *findings):
    return "읽었다.\n" + fenced("oneshot-review", {"verdict": kind, "head": head, "findings": list(findings)})


P1 = {"location": "budget_app.py:2", "severity": "P1", "reason": "음수 금액을 받는다", "evidence": "add(-1) 이 -1",
      "area": "amount validation", "breaks": ["R1"], "repro": "add(-1) 을 부르면 -1 이 합계에 들어간다"}
P2 = {"location": "budget_app.py:1", "severity": "P2", "reason": "이름이 짧다", "evidence": "1행"}


def answers(*texts):
    heard, queue = [], list(texts)

    def ask(store, role, system, text, where=None, images=()):
        heard.append((role, text, where))
        return queue.pop(0), {"cost_usd": 0.1}, False

    return heard, patch.object(oneshot, "ask", ask)


def test_an_approval_of_the_head_read_moves_to_split_with_the_input_frozen(reviewed):
    tree, head, _ = reviewed
    heard, asking = answers(verdict(head, "approve", P2))
    started = []
    with asking, patch.object(oneshot_spec, "start", lambda *a, **fields: started.append((a, fields))):
        oneshot_review.review("budget")
    (args, fields), = started
    assert args == ("budget", "split") and not fields
    assert o()["stage"] == "split" and o()["working"] == "split" and o()["reviews"][-1]["findings"] == [P2]
    role, text, where = heard[0]
    assert role == "review" and where != tree and not where.exists()   # its own checkout, removed after
    assert head in text and "test_spending_adds_to_the_total" in text
    assert "pr_diff" in text
    assert "지출을 적으면" in text   # the requirements travel in the prompt; the reviewer reads no record
    assert "budget_app.py" in next(oneshot_spec.store("budget").folder.glob("review-*.diff")).read_text(encoding="utf-8")
    assert (oneshot_spec.store("budget").folder / f"review-{head[:12]}.diff").exists()


def test_a_verdict_on_another_head_counts_as_none(reviewed):
    tree, head, _ = reviewed
    _, asking = answers(verdict("0" * 40), verdict("0" * 40))
    with asking:
        oneshot_review.review("budget")
    assert o()["stage"] == "review" and o()["stopped"]["reason"] == "block" and "HEAD" in o()["stopped"]["detail"]


@pytest.mark.parametrize("kind, findings, said", [
    ("approve", [P1], "승인했다"),
    ("refuse", [P2], "하나 이상"),
    ("refuse", [{**P1, "severity": "P4"}], "severity"),
    ("refuse", [{**P1, "area": " "}], "area"),
])
def test_a_verdict_its_findings_do_not_justify_is_refused(reviewed, kind, findings, said):
    _, head, _ = reviewed
    with pytest.raises(ValueError, match=said):
        oneshot_review.verdict_of({"verdict": kind, "head": head, "findings": findings}, head)


FAKE = {**P1, "location": "test_budget.py:3", "reason": "번역 API 를 부르지 않고 정해 둔 답을 돌려준다",
        "evidence": "3행의 stub", "area": "faked translation", "breaks": ["T1"], "fake": "the translation API",
        "file": "test_budget.py"}


def committed(tree: Path, *paths: str) -> str:
    """`paths` committed as test files on top of the build, the new HEAD the review reads and the owner approved."""

    for path in paths:
        (tree / path).parent.mkdir(parents=True, exist_ok=True)
        (tree / path).write_text("def test_it():\n    assert True\n", encoding="utf-8")
        git(tree, "add", path)
    git(tree, "commit", "-m", "tests")
    head = git(tree, "rev-parse", "HEAD")
    oneshot_spec.saved("budget", oneshot={"built_head": head, "measures": [approved(head)]})
    return head


@pytest.mark.parametrize("file, stops", [("test_budget.py", True), ("./test_budget.py", True), ("tests/test_own.py", False)])
def test_a_fake_in_a_pinned_contract_test_stops_for_the_owner_and_one_the_build_wrote_goes_to_it(reviewed, file, stops):
    # A pinned contract test is one no build turn may change: the 1st fake auto-returns to `tests` once,
    # and a repeated fake stops for the owner rather than entering a build repair round.
    tree, _, sent = reviewed
    head = committed(tree, "test_budget.py", "tests/test_own.py")
    _, asking = answers(verdict(head, "refuse", {**FAKE, "location": f"`{file}:3`", "file": file}))
    with asking:
        oneshot_review.review("budget")
    if not stops:
        assert o()["stage"] == "build" and len(sent) == 1 and "the translation API" in sent[0][2]
        return
    assert o()["stage"] == "tests" and o()["working"] == "tests" and o().get("stopped") is None
    assert o()["fake_fix"]["target_files"] == ["test_budget.py"] and len(sent) == 1 and sent[0][:2] == ("budget", "tests")
    assert "the translation API" in sent[0][2] and not o().get("refused")
    oneshot_spec.saved("budget", oneshot={"stage": "review", "working": "review"})
    _, asking_again = answers(verdict(head, "refuse", {**FAKE, "location": f"`{file}:3`", "file": file, "area": "rephrased fake area"}))
    with asking_again:
        oneshot_review.review("budget")
    stopped = o()["stopped"]
    assert stopped["reason"] == "fake" and f"{file} (`{file}:3`) the translation API" in stopped["detail"] and len(sent) == 1
    assert stopped["fake_review"]["kind"] == "repeat" and stopped["fake_review"]["auto_attempted"] is True
    finding, = o()["reviews"][-1]["findings"]
    assert finding["fake"] == "the translation API" and finding["file"] == file and finding["pinned"] and not o().get("refused")
    with pytest.raises(HTTPException) as refused:   # `[재개]` would only send the build what it may not change
        oneshot_spec.resume("budget")
    assert refused.value.status_code == 409 and stopped["detail"] in refused.value.detail


def test_every_pinned_fake_is_named_in_the_stop(reviewed):
    tree, _, sent = reviewed
    head = committed(tree, "test_budget.py")
    six = [{**FAKE, "location": f"test_budget.py:{n}", "fake": f"service {n}"} for n in range(1, 7)]
    # Pre-seed one automatic attempt so the next refusal surfaces all 6 fakes on the stop card.
    oneshot_spec.saved("budget", oneshot={"fake_attempts": {"test_budget.py|T1": 1}})
    _, asking = answers(verdict(head, "refuse", *six))
    with asking:
        oneshot_review.review("budget")
    assert all(f"service {n}" in o()["stopped"]["detail"] for n in range(1, 7)) and not sent


def test_a_pinned_file_is_the_same_file_on_disk_however_either_is_spelled(tmp_path):
    for path in ("tests/test_budget.py", "tests/test_straße.py", "other/test_budget.py", " lead.py", "lead.py"):
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text("", encoding="utf-8")
    (tmp_path.parent / "outside.py").write_text("", encoding="utf-8")
    pinned = lambda file, *pins: oneshot_review.pinned(tmp_path, file, pins)  # noqa: E731
    assert pinned("tests/test_budget.py", "./tests/test_budget.py") and pinned("./tests/test_budget.py", "tests/test_budget.py")
    assert pinned(str(tmp_path / "tests" / "test_budget.py"), "tests/test_budget.py")
    assert pinned("TESTS/test_budget.py", "tests/test_budget.py") is (os.name == "nt")   # the same file on Windows
    assert pinned(" lead.py", " lead.py") and not pinned(" lead.py", "lead.py") and not pinned("lead.py", " lead.py")
    assert not pinned("other/test_budget.py", "tests/test_budget.py") and not pinned("tests/test_straße.py", "tests/test_budget.py")
    for file in ("tests/test_budget.py:3", "../outside.py", "tests/test_strasse.py"):   # no file of the checkout
        with pytest.raises(ValueError):
            pinned(file, "tests/test_budget.py")
    # A lookup or comparison the disk will not settle asks the verdict again; it never reads as "not pinned".
    real = oneshot_review.faked_file
    for fail in ("tests/test_budget.py", "./tests/test_budget.py"):   # the fake's own lookup, then the pin's
        with patch.object(oneshot_review, "faked_file", lambda root, file: None if file == fail else real(root, file)),                 pytest.raises(ValueError):
            pinned("tests/test_budget.py", "./tests/test_budget.py")
    with patch.object(oneshot_review.os.path, "samefile", side_effect=PermissionError(13, "denied")), pytest.raises(ValueError):
        pinned("tests/test_budget.py", "./tests/test_budget.py")
    assert pinned("tests/test_budget.py", "nowhere.py", "tests/test_budget.py")   # a match settles it, whatever else
    assert oneshot_review.faked_file(tmp_path, "tests") is None and oneshot_review.faked_file(tmp_path, "") is None
    probed = []   # a path outside the checkout is refused unread; one the disk refuses to read is no file
    with patch.object(oneshot_review.os.path, "realpath", lambda p: probed.append(p) or str(p)):
        assert oneshot_review.faked_file(tmp_path, "../outside.py") is None and not probed
    with patch.object(Path, "is_file", lambda self: (_ for _ in ()).throw(PermissionError(13, "denied"))):
        assert oneshot_review.faked_file(tmp_path, "tests/test_budget.py") is None


@pytest.mark.parametrize("finding, said", [
    ({**FAKE, "severity": "P2"}, "`fake`"), ({**FAKE, "fake": " "}, "`fake`"), ({**FAKE, "fake": ["x"]}, "`fake`"),
    # A fake is fixed now: never deferred to a device or a kind's later build, where it would pass the review.
    ({**FAKE, "later": {"kind": "android", "what": "x"}}, "`later`"),
    ({**FAKE, "device": {"kind": "android", "requirement": "R1", "check": "x"}}, "`device`"),
    ({**FAKE, "breaks": ["R1"]}, "설계 테스트 번호"),   # it names the design test the fake stands in for
    ({**FAKE, "file": "tests/test_gone.py"}, "`file`"), ({**FAKE, "file": "test_budget.py:3"}, "`file`"),   # a file it read
])
def test_a_fake_mark_is_a_blocking_p1_that_names_its_test_and_what_it_stands_in_for(reviewed, tmp_path, finding, said):
    _, head, _ = reviewed
    rules = {"anchors": {"T1", "R1"}, "tests": {"T1"}, "kinds": {"android"}, "seen": tmp_path}
    (tmp_path / "test_budget.py").write_text("", encoding="utf-8")
    with pytest.raises(ValueError, match=said):
        oneshot_review.verdict_of({"verdict": "refuse", "head": head, "findings": [finding, P1]}, head,
                                  {"android": {"R1"}}, rules)


@pytest.mark.parametrize("kind", ["webapp", "android", "desktop", "kinds"])
def test_every_review_prompt_refuses_a_fake_inside_a_test_file(kind):
    text = oneshot.prompt("review", kind)
    assert "stand-in" in text and "inside a test file" in text and "whose `fake` says" in text and "its `file` is" in text
    assert "P1 though the person never meets it" in text


def test_a_refusal_goes_to_the_build_each_time_until_the_round_cap_stops_the_run(reviewed):
    tree, head, sent = reviewed
    with patch.object(loop, "settings", lambda: {"rounds": 3, "review_effort": "high"}):
        for n in (1, 2):   # the second refusal used to stop the run: the repair loop ended after one round
            _, asking = answers(verdict(head, "refuse", P1))
            with asking:
                oneshot_review.review("budget")
            assert o()["stage"] == "build" and o()["refused"] == n and o()["attempts"] == 0 and len(sent) == n
            assert sent[-1][:2] == ("budget", "build") and "음수 금액을 받는다" in sent[-1][2] and "test_budget.py" in sent[-1][2]
            oneshot_spec.saved("budget", oneshot={"stage": "review", "working": "review"})
        _, asking = answers(verdict(head, "refuse", P1))
        with asking:
            oneshot_review.review("budget")
        assert o()["stopped"]["reason"] == "review" and len(sent) == 2 and len(o()["reviews"]) == 3
        resumed = []   # `[재개]` at the cap repairs the refused HEAD; reading it again would only repeat
        with patch.object(oneshot_build, "resume", resumed.append), \
             patch.object(oneshot_review, "begin", lambda repo: pytest.fail("the refused HEAD was read again")):
            oneshot_spec.resume("budget")
    assert resumed == ["budget"] and o()["stage"] == "build" and o()["working"] == "build" and o()["refused"] == 0
    assert "음수 금액을 받는다" in oneshot_review.build_turn(specs.load("budget", oneshot.BRANCH))


def test_capped_probe_keeps_candidate_pending_until_gate_and_demands_resolution_in_final_review(reviewed):
    import threading
    from types import SimpleNamespace
    from main import oneshot_rrsi as search

    tree, head, _ = reviewed
    previous = [{"verdict": "refuse", "head": h, "findings": [P1]} for h in ("one", "two")]
    item = {"stage": "build", "head": head, "scope": search.scope(o(), "build"), "verdict": "pending",
            "seconds": 8, "audit": {"patch_sig": "changes"}}
    spec = oneshot_spec.saved("budget", oneshot={"review_head": head, "reviews": previous,
                                                "rrsi": {"history": [item]}})
    finding = {**P1, "evidence": "deferred evidence from candidate"}
    with patch.object(oneshot_spec, "saved", wraps=oneshot_spec.saved) as saved, patch.object(oneshot_build, "send") as send:
        oneshot_review.decided("budget", oneshot_spec.store("budget"), spec,
                               {"verdict": "refuse", "head": head, "findings": [finding]})()
        assert saved.call_count == 1
        send.assert_called_once_with("budget", "build", "", verify_head=head)
    state = o()["rrsi"]
    assert state["history"][-1]["verdict"] == "pending" and not state.get("forbidden_paths")
    assert state["deferred_p1"] == {f"{head}:0": finding}
    run = SimpleNamespace(verify_head=head, passed=True, halt=threading.Event())
    result = search.complete({**o(), "review_head": None}, run, {}, 5)
    assert result["rrsi"]["history"][-1]["verdict"] == "accepted"
    spec = oneshot_spec.saved("budget", oneshot={"review_head": None, "stage": "review", **result})
    rules = oneshot_review.ruled(spec, tree, head)
    text = oneshot_review.review_text(spec, head, "full diff", rules)
    assert "full diff" in text and finding["evidence"] in text and "resolutions" in text
    allow = {"head": head, "verdict": "approve"}
    with pytest.raises(ValueError, match="resolutions"):
        oneshot_review.verdict_of(allow, head, rules=rules)
    assert not search.update(spec, {"reviews": [allow]})
    proof = {f"{head}:0": "budget_app.py:2 입력 경계에서 음수 거부 확인"}
    accepted = oneshot_review.verdict_of({**allow, "resolutions": proof}, head, rules=rules)
    oneshot_spec.saved("budget", oneshot={"reviews": [*previous, accepted]})
    assert o()["rrsi"]["selected"] == head and not o()["rrsi"].get("deferred_p1")


def test_repeated_speculative_filters_after_measurement_require_arbitration_without_approval(reviewed):
    _, head, _ = reviewed
    finding = {**P1, "blocking_basis": "heuristic", "recall_risk": "small valid pool could become empty"}
    refuse = {"head": head, "verdict": "refuse", "findings": [finding]}
    assert oneshot_review.verdict_of(refuse, head)["findings"] == [finding]
    before = {**o(), "reviews": [refuse]}
    for change in ({"area": "other"}, {"location": "other.py:1"}):
        found = {**refuse, "findings": [{**finding, **change}]}
        assert oneshot_review.conflicted(before, found)[0]["why"] == "stalled"
        assert not oneshot_review.conflicted({**before, "measures": []}, found)
    for change in ({"severity": "P0"}, {"fake": "service"}, {"reason": "contract weakened"},
                   {"reason": "security"}, {"reason": "forbidden source"}, {"reason": "hard-coded"},
                   {"blocking_basis": "runtime"}):
        found = {**refuse, "findings": [{**finding, **change}]}
        assert not oneshot_review.conflicted(before, found)
        assert not oneshot_review.conflicted(before, {**found, "findings": [finding, *found["findings"]]})
        assert oneshot_review.blocking(found, before)
    oneshot_spec.saved("budget", oneshot={"reviews": [refuse]})
    oneshot_review.decided("budget", oneshot_spec.store("budget"), oneshot_spec.spec_of("budget"), refuse)
    assert o()["stage"] == "conflict" and o()["conflicts"] and not o().get("review")


def test_an_area_refused_again_and_again_is_remembered_and_its_mechanism_replaced_without_stopping(reviewed):
    _, head, sent = reviewed
    moved = {**P1, "location": "budget_app.py:9", "reason": "0 원을 받는다", "area": "Amount  Validation"}
    other = {**P1, "location": "budget_app.py:4", "reason": "합계가 넘친다", "area": "total sum"}
    heard = []
    with patch.object(loop, "settings", lambda: {"rounds": 10, "review_effort": "high"}):
        for n, found in enumerate(([P1], [moved, other], [moved]), 1):
            said, asking = answers(verdict(head, "refuse", *found))
            with asking:
                oneshot_review.review("budget")
            heard.append(said[0][1])
            oneshot_spec.saved("budget", oneshot={"stage": "review", "working": "review"})
    assert "Earlier refusals" not in heard[0] and "음수 금액을 받는다" in heard[1] and "합계가 넘친다" in heard[2]
    assert "replace the mechanism" not in sent[1][2] and "음수 금액을 받는다" in sent[1][2]   # the same area, twice
    assert "`amount validation` 3 times" in sent[2][2] and "replace the mechanism" in sent[2][2]
    assert "합계가 넘친다" not in sent[2][2].split("Earlier refusals")[1]   # another area's history is not this one's
    assert not o().get("stopped") and o()["refused"] == 3   # an agent turn, never a stop for the person


def test_a_refusal_from_before_areas_is_listed_without_one_and_counts_towards_nothing(reviewed):
    _, head, sent = reviewed
    legacy = {k: P1[k] for k in ("location", "severity", "reason", "evidence")}
    oneshot_spec.saved("budget", oneshot={"reviews": [{"verdict": "refuse", "head": "old", "findings": [legacy]}] * 2})
    said, asking = answers(verdict(head, "refuse", P1))
    with asking:
        oneshot_review.review("budget")
    assert '"area"' not in said[0][1].split("Earlier refusals")[1].split("```")[1]   # nothing empty to copy
    assert "without an `area` gets one of yours" in said[0][1]
    assert "replace the mechanism" not in sent[0][2] and not o().get("stopped")


def test_the_screen_reads_the_caps_and_the_worktree_it_follows_from_the_server(reviewed):
    tree, _, _ = reviewed
    with patch.object(loop, "settings", lambda: {"rounds": 5, "review_effort": "high"}):
        shown = oneshot_spec.view(specs.load("budget", oneshot.BRANCH))
    assert shown["limits"] == {"attempts": oneshot_build.MAX_ATTEMPTS, "refusals": 5,
                               "critiques": oneshot_critique.MAX_ROUNDS}
    assert shown["worktree"] and str(tree).replace("\\", "/") in shown["worktree"].replace("\\", "/")


@pytest.mark.parametrize("raised", [False, True])
def test_resume_routes_on_how_the_review_stopped_not_on_todays_cap(reviewed, raised):
    tree, head, sent = reviewed
    with patch.object(loop, "settings", lambda: {"rounds": 1, "review_effort": "high"}):
        _, asking = answers(verdict(head, "refuse", P1))
        with asking:
            oneshot_review.review("budget")
    assert o()["stopped"]["reason"] == "review" and o()["stopped"]["capped"] == head and not sent
    if raised:   # the cap stop restarted instead: no longer a cap stop, so the review reads the HEAD again
        oneshot_spec.saved("budget", oneshot={"working": "review"})
        oneshot_spec.recover()
        assert o()["stopped"]["reason"] == "restart" and o()["refused"] == 1
    routed = []
    with patch.object(loop, "settings", lambda: {"rounds": 12, "review_effort": "high"}), \
         patch.object(oneshot_build, "resume", lambda repo: routed.append("build")), \
         patch.object(oneshot_review, "begin", lambda repo: routed.append("review")):
        oneshot_spec.resume("budget")   # raising the cap after the stop changes nothing
    assert routed == (["review"] if raised else ["build"])


def test_a_head_other_than_the_one_the_build_passed_is_not_reviewed(reviewed):
    tree, _, _ = reviewed
    (tree / "late.py").write_text("x = 1\n", encoding="utf-8")
    git(tree, "add", "late.py")
    git(tree, "commit", "-m", "late")
    heard, asking = answers()
    with asking:
        oneshot_review.review("budget")
    assert o()["stage"] == "build" and o()["stopped"]["reason"] == "gate" and not heard


@pytest.mark.parametrize("change", ["commit", "edit"])
def test_a_tree_changed_while_the_review_read_it_goes_back_to_the_builds_checks(reviewed, change):
    tree, head, sent = reviewed

    def ask(store, role, system, text, where=None, images=()):
        (tree / "late.py").write_text("x = 1\n", encoding="utf-8")
        if change == "commit":
            git(tree, "add", "late.py")
            git(tree, "commit", "-m", "late")
        return verdict(head), {"cost_usd": 0.1}, False

    with patch.object(oneshot, "ask", ask):
        oneshot_review.review("budget")
    assert o()["stage"] == "build" and o()["stopped"]["reason"] == "gate" and "바뀌었다" in o()["stopped"]["detail"]
    assert not sent


def test_the_review_holds_its_worktree_until_the_verdict_is_saved(reviewed):
    tree, head, sent = reviewed
    held = []

    def ask(store, role, system, text, where=None, images=()):
        with pytest.raises(HTTPException):
            query.hold(work._busy, query._lock, str(tree), "busy")
        return verdict(head, "refuse", P1), {"cost_usd": 0.1}, False

    with patch.object(oneshot, "ask", ask),          patch.object(oneshot_build, "send", lambda *a: held.append(str(tree) in work._busy)):
        oneshot_review.review("budget")
    assert held == [False]   # released before the build turn takes the tree


@pytest.mark.parametrize("kind", ["approve", "refuse"])
def test_an_instruction_queued_while_the_review_held_the_tree_goes_once_after_it(reviewed, kind):
    tree, head, sent = reviewed
    begun = []

    def ask(store, role, system, text, where=None, images=()):
        work._queued[str(tree)] = work.Order(path=str(tree), text="다음 지시")   # queued while the review held it
        return verdict(head, kind, *([P1] if kind == "refuse" else [])), {"cost_usd": 0.1}, False

    def build(*a):   # the build turn takes the tree, as `send` does
        sent.append(a)
        query.hold(work._busy, query._lock, str(tree), "", kind="turn")

    handed = []
    try:
        with patch.object(oneshot, "ask", ask), patch.object(oneshot_build, "send", build), \
             patch.object(oneshot_spec, "handoff", lambda *a: handed.append(a)), \
             patch.object(work, "session", lambda *a: SimpleNamespace(id="c", parent_id=None)), \
             patch.object(work, "begin", lambda path, chat, text, release, run, *, uploads=None: (begun.append(text), release())):
            oneshot_review.review("budget")
        if kind == "approve":   # the split holds the tree next and sends the instruction when it lets go
            assert handed == [("budget", "split")] and not begun and work._queued[str(tree)].text == "다음 지시"
        else:   # the refusal's build turn goes first; the instruction waits for that turn's end
            assert sent and not begun and work._queued[str(tree)].text == "다음 지시"
    finally:
        work._queued.pop(str(tree), None)
        work._busy.pop(str(tree), None)


def test_a_review_that_fails_still_lets_the_tree_go_and_sends_the_queued_instruction(reviewed):
    tree, _, _ = reviewed
    begun = []

    def fails(*a):
        work._queued[str(tree)] = work.Order(path=str(tree), text="다음 지시")
        raise subprocess.TimeoutExpired(["git", "rev-parse", "HEAD"], 60)

    try:
        with patch.object(oneshot_review, "verdict", fails), \
             patch.object(work, "session", lambda *a: SimpleNamespace(id="c", parent_id=None)), \
             patch.object(work, "begin", lambda path, chat, text, release, run, *, uploads=None: (begun.append(text), release())), \
             pytest.raises(subprocess.TimeoutExpired):
            oneshot_review.review("budget")
        assert begun == ["다음 지시"] and str(tree) not in work._busy
    finally:
        work._queued.pop(str(tree), None)


def test_a_busy_worktree_stops_the_review_before_it_reads(reviewed):
    tree, _, _ = reviewed
    release = query.hold(work._busy, query._lock, str(tree), "busy")
    heard, asking = answers()
    try:
        with asking:
            oneshot_review.review("budget")
    finally:
        release()
    assert o()["stopped"]["reason"] == "block" and not heard


def test_a_server_that_dies_before_the_refusals_build_turn_resumes_it_with_the_findings(reviewed):
    tree, head, sent = reviewed
    seen = []
    _, asking = answers(verdict(head, "refuse", P1))
    with asking, patch.object(oneshot_build, "send", lambda *a: seen.append(o()["working"])):
        oneshot_review.review("budget")   # the build turn never left: the server went down
    assert seen == ["build"]
    oneshot_spec.recover()
    assert o()["stopped"]["reason"] == "restart"
    oneshot_spec.resume("budget")
    assert sent[-1][:2] == ("budget", "build") and "음수 금액을 받는다" in sent[-1][2]


def test_resuming_a_stopped_review_counts_refusals_afresh(reviewed):
    oneshot_spec.store("budget").stop("review", "두 번 거부")
    oneshot_spec.saved("budget", oneshot={"refused": 2})
    begun = []
    with patch.object(oneshot_review, "begin", begun.append):
        oneshot_spec.resume("budget")
    assert begun == ["budget"] and o()["refused"] == 0


def test_the_review_role_reads_the_review_loops_model():
    with patch.object(loop, "review_model", lambda: "codex:gpt-6.1-sol"), \
         patch.object(loop, "settings", lambda: {"review_effort": "high"}):
        assert oneshot.role_config("review") == {"model": "codex:gpt-6.1-sol", "effort": "high"}
        assert oneshot.codex_role("review") is True


def test_a_p1_names_what_it_breaks_and_a_p0_may_stand_without(reviewed):
    _, head, _ = reviewed
    rules = {"anchors": {"R1", "E1"}}
    bare = {k: v for k, v in P1.items() if k not in ("breaks", "repro")}
    with pytest.raises(ValueError, match="breaks"):   # breaking no approved request: a P2
        oneshot_review.verdict_of({"verdict": "refuse", "head": head, "findings": [bare]}, head, rules=rules)
    with pytest.raises(ValueError, match="R9"):   # an id the design does not hold
        oneshot_review.verdict_of({"verdict": "refuse", "head": head, "findings": [{**bare, "breaks": ["R9"]}]}, head,
                                  rules=rules)
    with pytest.raises(ValueError, match="breaks"):
        oneshot_review.verdict_of({"verdict": "refuse", "head": head, "findings": [{**bare, "severity": "P0"}]}, head,
                                  rules=rules)
    crash = {**bare, "severity": "P0", "reason": "App crashes on save"}
    assert oneshot_review.verdict_of({"verdict": "refuse", "head": head, "findings": [crash]}, head, rules=rules)[
        "findings"] == [crash]


def test_an_area_refused_twice_needs_a_repro_for_its_next_finding(reviewed):
    _, head, _ = reviewed
    rules = {"anchors": {"R1"}, "repeated": {"amount validation"}}
    plain = {k: v for k, v in P1.items() if k != "repro"}
    for f in (plain, {**plain, "severity": "P0"}):   # the bar rises for a P0 too
        with pytest.raises(ValueError, match="repro"):
            oneshot_review.verdict_of({"verdict": "refuse", "head": head, "findings": [f]}, head, rules=rules)
    assert oneshot_review.verdict_of({"verdict": "refuse", "head": head, "findings": [P1]}, head, rules=rules)


def test_while_repairs_do_not_converge_a_new_areas_p1_points_at_a_changed_line(reviewed):
    _, head, _ = reviewed
    rules = {"anchors": {"R1"}, "known": {"amount validation"}, "changed": {"budget_app.py": [(5, 9)]}, "since": "a" * 40}
    new = {**P1, "area": "total sum"}

    def judged(*findings):
        return oneshot_review.verdict_of({"verdict": "refuse", "head": head, "findings": list(findings)}, head, rules=rules)

    bare = {k: v for k, v in new.items() if k != "repro"}
    with pytest.raises(ValueError, match="바뀐 줄"):
        judged(bare)   # line 2, read last round and unchanged since, and nothing shows it on this HEAD
    assert judged(new)   # anchored and reproduced on this HEAD: a contract break is never held back
    assert judged({**bare, "location": "`budget_app.py:7`"})   # on a changed line
    assert judged({**new, "severity": "P0"})   # a P0 is never held back
    assert judged(P1)   # an earlier area is checked wherever the fix moved it


def test_a_round_after_two_that_did_not_converge_reads_the_changed_lines_and_records_it(reviewed):
    tree, head, sent = reviewed
    other = {**P1, "location": "budget_app.py:1", "area": "total sum"}
    oneshot_spec.saved("budget", oneshot={"reviews": [{"verdict": "refuse", "head": head, "findings": [P1]},
                                                      {"verdict": "refuse", "head": head, "findings": [P1, other]}]})
    (tree / "budget_app.py").write_text("def add(amount):\n    if amount < 0:\n        raise ValueError\n"
                                        "    return amount\n", encoding="utf-8")
    git(tree, "commit", "-am", "fix")
    later = git(tree, "rev-parse", "HEAD")
    oneshot_spec.saved("budget", oneshot={"built_head": later, "measures": [approved(head), approved(later, 2)]})
    said, asking = answers(verdict(later, "refuse", {**P1, "location": "budget_app.py:3"}))
    with asking, patch.object(loop, "settings", lambda: {"rounds": 10, "review_effort": "high"}):
        oneshot_review.review("budget")
    text = said[0][1]
    assert "not converging" in text and f"since `{head}`" in text and "budget_app.py: 2-3" in text
    assert "two rounds or more: `amount validation`." in text and "carries `repro`" in text   # `total sum` once
    assert "may name: A1, E1, F1, P1, P2, R1, R2, T1, T2." in text
    last = o()["reviews"][-1]
    assert last["focus"] == "narrow" and last["added"] == 4 and last["findings"][0]["breaks"] == ["R1"]


def test_a_round_that_converges_reads_the_whole_build_as_before(reviewed):
    tree, head, _ = reviewed
    oneshot_spec.saved("budget", oneshot={"reviews": [{"verdict": "refuse", "head": head, "findings": [P1, P1]},
                                                      {"verdict": "refuse", "head": head, "findings": [P1]}]})
    said, asking = answers(verdict(head, "refuse", P1))
    with asking, patch.object(loop, "settings", lambda: {"rounds": 10, "review_effort": "high"}):
        oneshot_review.review("budget")
    assert "not converging" not in said[0][1] and o()["reviews"][-1]["focus"] == "full"


def test_a_repro_is_a_sentence_never_an_empty_shape(reviewed):
    _, head, _ = reviewed
    for repro in ({"notes": ""}, "  ", ["a"]):
        with pytest.raises(ValueError, match="repro"):
            oneshot_review.verdict_of({"verdict": "refuse", "head": head, "findings": [{**P1, "repro": repro}]}, head,
                                      rules={"anchors": {"R1"}})


def test_the_changed_lines_read_every_path_git_writes_and_every_kind_of_hunk(world):  # noqa: F811
    for name in ("a b.py", "한글.py", "plain.py"):
        (world / name).write_text("one\ntwo\nthree\n", encoding="utf-8")
    git(world, "add", "-A")
    git(world, "commit", "-m", "base")
    since = git(world, "rev-parse", "HEAD")
    (world / "a b.py").write_text("one\nTWO\nthree\n", encoding="utf-8")
    (world / "한글.py").write_text("one\ntwo\nthree\n++counter;\n", encoding="utf-8")
    (world / "plain.py").write_text("two\nthree\n", encoding="utf-8")   # its first line deleted
    git(world, "commit", "-am", "repair")
    changed = oneshot_review.changed_lines(world, since, git(world, "rev-parse", "HEAD"))
    assert changed["a b.py"] == [(2, 2)] and changed["한글.py"] == [(4, 4)] and changed["plain.py"] == [(1, 1)]
    assert oneshot_review.touched("a b.py:2", changed) and oneshot_review.touched("`plain.py:1`", changed)
    assert not oneshot_review.touched("plain.py:2", changed)
    assert oneshot_review.touched("./a b.py:2", changed) and oneshot_review.canonical(r"a\b/../c.py") == "a/c.py"


def test_the_added_lines_count_a_line_that_starts_with_two_plus_signs(reviewed):
    tree, _, _ = reviewed
    (tree / "count.js").write_text("++counter;\n", encoding="utf-8")
    git(tree, "add", "count.js")
    git(tree, "commit", "-m", "count")
    oneshot_spec.saved("budget", oneshot={"built_head": git(tree, "rev-parse", "HEAD")})
    s = specs.load("budget", oneshot.BRANCH)
    with oneshot_review.seen_at(s, oneshot_spec.store("budget")) as seen:
        assert oneshot_review.frozen(s, seen)[2] == 3   # budget_app.py's two lines and this


def test_large_review_indexes_the_numbered_diff_without_copying_source(reviewed):
    tree, _, _ = reviewed
    (tree / "many rows.js").write_text("reviewBody()\n" * 520, encoding="utf-8")
    git(tree, "add", "many rows.js")
    git(tree, "commit", "-m", "many")
    oneshot_spec.saved("budget", oneshot={"built_head": git(tree, "rev-parse", "HEAD")})
    s = specs.load("budget", oneshot.BRANCH)
    with oneshot_review.seen_at(s, oneshot_spec.store("budget")) as seen:
        _, how, added = oneshot_review.frozen(s, seen)
        lines = oneshot_review.read_tools.diff_file(seen).read_text(encoding="utf-8").splitlines()
    first = next(i for i, line in enumerate(lines, 1) if line.startswith("diff --git a/many rows.js "))
    assert added == 522 and f"{first}-{len(lines)} +520 -0 many rows.js" in how
    assert "reviewBody" not in how


def test_first_final_refusal_anchors_delta_and_only_new_unrelated_p1_is_demoted(reviewed):
    tree, first, _ = reviewed
    store = oneshot_spec.store("budget")
    spec = oneshot_spec.spec_of("budget")
    with oneshot_review.seen_at(spec, store) as seen:
        oneshot_review.frozen(spec, seen)
        assert "budget_app.py" in oneshot_review.read_tools.diff_file(seen).read_text(encoding="utf-8")
    (tree / "repair.py").write_text("amount = 1\n", encoding="utf-8")
    git(tree, "add", "repair.py")
    git(tree, "commit", "-m", "repair")
    head = git(tree, "rev-parse", "HEAD")
    prior = {"verdict": "refuse", "head": first, "findings": [P1]}
    spec = oneshot_spec.saved("budget", oneshot={"built_head": head, "reviews": [prior]})
    rules = oneshot_review.ruled(spec, tree, head)
    with oneshot_review.seen_at(spec, store) as seen:
        _, how, _ = oneshot_review.frozen(spec, seen, rules)
        delta = oneshot_review.read_tools.diff_file(seen).read_text(encoding="utf-8")
    assert "prior final review" in how and "repair.py" in delta and "budget_app.py" not in delta
    assert rules["since"] == first and rules["changed"] == {"repair.py": [(1, 1)]}
    new = {**P1, "area": "unrelated"}
    findings = [new, {**new, "severity": "P0"}, {**new, "location": "repair.py:1"}, P1,
                {**new, "repro": "Calling add(2) reads the new repair.py amount and returns 1."}]
    def judge(items):
        return oneshot_review.verdict_of({"head": head, "verdict": "refuse", "findings": items}, head, rules=rules)
    assert [f["severity"] for f in judge(findings)["findings"]] == ["P2", "P0", "P1", "P1", "P1"]
    assert judge([new])["verdict"] == "approve"


@pytest.mark.parametrize("case", ["probe", "unrelated", "empty"])
def test_final_review_falls_back_to_full_diff_without_an_audited_ancestor_delta(reviewed, case):
    tree, first, _ = reviewed
    if case != "empty":
        (tree / "other.py").write_text("x = 1\n", encoding="utf-8")
        git(tree, "add", "other.py")
    git(tree, "commit", "--allow-empty", "-m", "next")
    head = git(tree, "rev-parse", "HEAD")
    other = git(tree, "commit-tree", "HEAD^^{tree}", "-m", "unrelated") if case == "unrelated" else first
    prior = {"verdict": "refuse", "head": other, "findings": [P1], "is_probe": case == "probe"}
    spec = oneshot_spec.saved("budget", oneshot={"built_head": head, "reviews": [prior]})
    with oneshot_review.seen_at(spec, oneshot_spec.store("budget")) as seen:
        oneshot_review.frozen(spec, seen)
        assert "budget_app.py" in oneshot_review.read_tools.diff_file(seen).read_text(encoding="utf-8")
    assert oneshot_review.ruled(spec, tree, head)["changed"] is None


def test_followup_review_lists_only_files_changed_since_previous_reviewed_head(reviewed):
    tree, first_head, _ = reviewed
    (tree / "followup.js").write_text("export const ok = true;\n", encoding="utf-8")
    git(tree, "add", "followup.js")
    git(tree, "commit", "-m", "followup fix")
    second_head = git(tree, "rev-parse", "HEAD")
    oneshot_spec.saved("budget", oneshot={
        "built_head": second_head,
        "reviews": [{"head": first_head, "verdict": "refuse", "findings": [P1]}],
    })
    s = specs.load("budget", oneshot.BRANCH)
    with oneshot_review.seen_at(s, oneshot_spec.store("budget")) as seen:
        _, how, _ = oneshot_review.frozen(s, seen)
    assert f"Files changed since the last reviewed HEAD `{first_head[:12]}`" in how
    assert "+1 -0 followup.js" in how
    assert "+2 -0 budget_app.py" not in how.split("Files changed since the last reviewed HEAD", 1)[1]

    # When a later build already passed preliminary review/gate (built_head) and a measurement fix commits on top,
    # the incremental index anchors on that verified built_head instead of the older refused head.
    (tree / "measure_fix.js").write_text("export const fixed = true;\n", encoding="utf-8")
    git(tree, "add", "measure_fix.js")
    git(tree, "commit", "-m", "fix measure")
    third_head = git(tree, "rev-parse", "HEAD")
    oneshot_spec.saved("budget", oneshot={
        "built_head": second_head, "review_head": third_head,
        "rrsi": {"history": [{"head": second_head, "probe": "checked", "evaluation": {"level": 1}}]},
        "reviews": [{"head": first_head, "verdict": "refuse", "findings": [P1]}],
    })
    s2 = specs.load("budget", oneshot.BRANCH)
    with oneshot_review.seen_at(s2, oneshot_spec.store("budget")) as seen:
        _, how2, _ = oneshot_review.frozen(s2, seen)
        probe_diff = oneshot_review.read_tools.diff_file(seen).read_text(encoding="utf-8")
    assert f"Incremental preliminary diff since the previously verified HEAD `{second_head[:12]}`" in how2
    assert f"Files changed since the previously verified HEAD `{second_head[:12]}`" in how2
    tail = how2.split("Files changed since the previously verified HEAD", 1)[1]
    assert "+1 -0 measure_fix.js" in tail and "followup.js" not in tail
    assert "measure_fix.js" in probe_diff and "followup.js" not in probe_diff

    # The final review anchors on the last final refusal, never just the later verified build.
    oneshot_spec.saved("budget", oneshot={"built_head": third_head, "review_head": None})
    s3 = specs.load("budget", oneshot.BRANCH)
    with oneshot_review.seen_at(s3, oneshot_spec.store("budget")) as seen:
        _, how3, _ = oneshot_review.frozen(s3, seen)
        full_diff = oneshot_review.read_tools.diff_file(seen).read_text(encoding="utf-8")
    assert "Incremental preliminary diff" not in how3
    assert "followup.js" in full_diff and "measure_fix.js" in full_diff


def test_cleanly_interrupted_review_auto_resumes_on_restart(reviewed):
    _, head, _ = reviewed
    oneshot_spec.saved("budget", oneshot={
        "stage": "review", "working": None, "inflight": None, "built_head": head,
        "stopped": {"reason": "restart", "state": "review", "detail": "서버가 꺼지는 중이라 멈췄다",
                    "continue_review": head},
    })
    assert ("budget", "") in oneshot_spec.recover()
    resumed = []
    with patch.object(oneshot_spec, "resume_run", lambda repo, body, spec, **kw: resumed.append((repo, kw.get("automatic")))):
        oneshot_spec.continue_interrupted("budget", "")
    assert resumed == [("budget", True)]


def test_a_quoted_path_keeps_its_escapes_and_its_literal_hangul():
    assert oneshot_review.unquoted(r"a\t한글.py") == "a\t한글.py"
    assert oneshot_review.unquoted(r"\355\225\234.py") == "한.py" and oneshot_review.unquoted(r'q\"\\.py') == 'q"\\.py'


def test_a_requirement_reached_through_another_is_one_a_p1_may_name():
    spec = {"oneshot": {"design": {"modules": [{"id": "M1", "depends_on": ["R1"]}]}},
            "requirements": [{"id": "R1", "depends_on": ["R2"]}, {"id": "R2", "depends_on": ["R3"]}, {"id": "R3"},
                             {"id": "R9"}]}
    assert oneshot_review.anchors(spec) == {"M1", "R1", "R2", "R3"}   # R9: nothing of the design reaches it


@pytest.mark.parametrize("kinds, cap", [(["android"], True), (["web", "desktop"], True), (["web"], False)])
def test_a_device_kind_anchors_an_unapproved_permission_at_its_capability_list(kinds, cap):
    spec = {"oneshot": {"intent": {"kinds": kinds}, "design": {"modules": []}}, "requirements": []}
    assert ("CAP" in oneshot_review.anchors(spec)) is cap   # an empty capability list is still citable


def test_a_changed_lines_diff_that_times_out_reads_the_whole_patch(tmp_path):
    def slow(*a, **k):
        raise subprocess.TimeoutExpired(["git", "diff"], 120)

    with patch.object(specs, "sh", slow):
        assert oneshot_review.changed_lines(tmp_path, "a", "b") is None


def test_a_line_count_git_cannot_make_is_left_unknown(reviewed):
    _, head, _ = reviewed
    real = specs.sh

    for failed in (SimpleNamespace(returncode=1, stdout="", stderr="no"), subprocess.TimeoutExpired(["git"], 120)):
        def numstat(argv, *a, failed=failed, **k):
            if "--numstat" not in argv:
                return real(argv, *a, **k)
            if isinstance(failed, Exception):
                raise failed
            return failed

        oneshot_spec.saved("budget", oneshot={"stage": "review", "working": "review", "stopped": None})
        _, asking = answers(verdict(head, "refuse", P1))
        with asking, patch.object(specs, "sh", numstat), \
             patch.object(loop, "settings", lambda: {"rounds": 10, "review_effort": "high"}):
            oneshot_review.review("budget")
        assert "added" not in o()["reviews"][-1] and o()["stage"] == "build"   # read, refused, never stopped


ANSWER = {"area": "amount validation", "location": "budget_app.py:2", "evidence": "음수는 환불이다 — R1",
          "test": "test_budget.py::test_a_refund_is_negative", "breaks": ["R1"]}


def test_an_answered_area_is_rebutted_or_left_out_and_two_answered_rounds_go_to_the_owner(reviewed):
    _, head, sent = reviewed
    past = [{"verdict": "refuse", "head": f"old{n}", "findings": [P1]} for n in (1, 2)]
    oneshot_spec.saved("budget", oneshot={"reviews": past, "answers": [
        {**ANSWER, "round": n, "head": f"old{n}"} for n in (1, 2)]})
    rebutted = {**P1, "rebuttal": "환불 경로는 R1 의 지출이 아니다 — budget_app.py:2 가 둘을 섞는다"}
    heard, asking = answers(verdict(head, "refuse", P1), verdict(head, "refuse", rebutted))
    with asking, patch.object(loop, "settings", lambda: {"rounds": 10, "review_effort": "high"}):
        oneshot_review.review("budget")
    assert "음수는 환불이다" in heard[0][1] and "rebuttal" in heard[1][1]   # read, and asked again without one
    assert o()["stage"] == "conflict" and not sent and not o().get("stopped")
    assert not o().get("refused")   # a refusal sent to the owner uses up no round of the cap
    (c,) = o()["conflicts"]
    assert c["why"] == "answered" and len(c["answers"]) == 2
    with pytest.raises(HTTPException, match="직접 정하려면"):
        oneshot_review.rule("budget", oneshot_review.Rulings(head=head, rulings={c["key"]: {"keep": "owner"}}))
    begun = []
    with patch.object(oneshot_review, "begin", begun.append):
        oneshot_review.rule("budget", oneshot_review.Rulings(head=head, rulings={c["key"]: {"keep": "build"}}))
    assert begun == ["budget"] and o()["stage"] == "review" and o()["rulings"][c["key"]]["keep"] == "build"
    heard, asking = answers(verdict(head, "refuse", rebutted), verdict(head, "approve", {**P1, "severity": "P2"}))
    with asking:
        oneshot_review.review("budget")
    assert "빌더 쪽" in heard[0][1] and "P2" in heard[1][1] and o()["stage"] == "split"


def test_a_build_resumed_at_the_cap_replaces_a_stuck_mechanism_once_and_remembers_it(reviewed):
    tree, head, _ = reviewed
    oneshot_spec.saved("budget", oneshot={"stage": "build", "fix": "review", "reviews": [   # as the capped `[재개]` saves it
        {"verdict": "refuse", "head": h, "findings": [P1]} for h in ("old1", "old2", head)]})
    assert "replace the mechanism" in oneshot_review.build_turn(specs.load("budget", oneshot.BRANCH))
    assert o()["replacing"] == ["amount validation"] and not o().get("replaced")
    # A turn that never ran (a crash, a refused turn) is told again: nothing counts as replaced before a pass.
    assert "replace the mechanism" in oneshot_review.build_turn(specs.load("budget", oneshot.BRANCH))
    from main import oneshot_answers
    (tree / "budget_app.py").write_text("def add(amount):\n    return max(amount, 0)\n", encoding="utf-8")
    git(tree, "commit", "-am", "the mechanism replaced")   # the build that passes changed the refused line
    oneshot_spec.saved("budget", oneshot=oneshot_answers.passed(tree, o(), []))
    assert o()["replaced"] == ["amount validation"] and not o().get("replacing")
    assert "replace the mechanism" not in oneshot_review.build_turn(specs.load("budget", oneshot.BRANCH))


def test_no_review_runs_without_the_owner_approving_this_heads_measurement(reviewed):
    _, head, _ = reviewed
    oneshot_spec.saved("budget", oneshot={"measures": [{**approved(head), "owner": {"approve": False, "note": "끊긴다"}}]})
    heard, asking = answers(verdict(head, "approve"))
    with asking:
        oneshot_review.review("budget")
    assert not heard and o()["stage"] == "measure" and o()["stopped"]["reason"] == "measure"
    s = specs.load("budget", oneshot.BRANCH)
    assert "원샷" in loop.oneshot_profile.in_run(s)   # nor through Review Loop, which would read PR #1 unmeasured


def test_the_reviewer_reads_only_the_approved_head_never_a_commit_made_since(reviewed):
    tree, head, _ = reviewed
    (tree / "later.py").write_text("x = 1\n", encoding="utf-8")
    git(tree, "add", "later.py")
    git(tree, "commit", "-m", "after the approval")
    heard, asking = answers(verdict(head, "approve"))
    with asking:   # past the hold's first look, as if the commit landed in between
        with patch.object(oneshot_review, "moved", side_effect=["", oneshot_review.moved(
                specs.load("budget", oneshot.BRANCH), tree)]):
            oneshot_review.review("budget")
    assert not heard and o()["stage"] == "build" and o()["stopped"]["reason"] == "gate"


def test_the_reviewer_reads_the_committed_head_while_the_worktree_changes(reviewed):
    tree, head, _ = reviewed
    committed, read = (tree / "budget_app.py").read_text(encoding="utf-8"), []

    def ask(store, role, system, text, where=None, images=()):
        (tree / "budget_app.py").write_text("changed = True\n", encoding="utf-8")   # restored before the turn ends
        try:
            read.append((git(where, "rev-parse", "HEAD"), (where / "budget_app.py").read_text(encoding="utf-8")))
            return verdict(head, "approve"), {"cost_usd": 0.1}, False
        finally:
            (tree / "budget_app.py").write_text(committed, encoding="utf-8")

    with patch.object(oneshot, "ask", ask), patch.object(oneshot_spec, "start", lambda *a, **k: None):
        oneshot_review.review("budget")
    assert read == [(head, committed)] and o()["stage"] == "split"


def test_a_finding_handed_to_a_later_build_names_its_area_so_a_ruling_matches_it(reviewed):
    _, head, _ = reviewed
    nameless = {k: v for k, v in P1.items() if k != "area"} | {"later": {"kind": "webapp", "what": "x"}}
    with pytest.raises(ValueError, match="area"):
        oneshot_review.verdict_of({"verdict": "approve", "head": head, "findings": [nameless]}, head,
                                  rules={"ruled": {"amount validation"}, "kinds": {"webapp"}})


def test_review_loops_own_paths_leave_an_unfinished_oneshot_alone(reviewed):
    oneshot_spec.saved("budget", pr={"number": 1, "url": "u"}, state="PR #1", oneshot={"stage": "pr", "measures": []})
    s = specs.load("budget", oneshot.BRANCH)
    kicked = []
    with patch.object(loop, "mine", lambda sid: (SimpleNamespace(name="budget"), s)), \
            patch.object(loop, "_loops", {}), patch.object(loop.threading, "Thread", lambda *a, **k: kicked.append(a)):
        with pytest.raises(HTTPException, match="원샷"):
            loop.review_again(s["id"])
        loop.rereview("budget", s)
        loop.kick("budget", s["id"])
    assert not kicked and not specs.load("budget", oneshot.BRANCH).get("review_again")
    listed = json.dumps([{"number": 1, "title": "원샷", "headRefName": oneshot.BRANCH, "headRefOid": "a" * 40,
                          "url": "u", "isCrossRepository": False}])
    with patch.object(loop, "project", lambda: "budget"), patch.object(loop, "current_repo", lambda: Path(".")), \
            patch.object(loop.specs, "sh", lambda *a, **k: subprocess.CompletedProcess(a, 0, listed, "")), \
            patch.object(loop, "by_pr", lambda name: {1: s}):
        assert loop.prs()["rows"] == []   # the picker never shows an unfinished Oneshot's PR
    fork = json.dumps([{"number": 2, "title": "포크", "headRefName": oneshot.BRANCH, "headRefOid": "b" * 40,
                        "url": "u2", "isCrossRepository": True, "headRepositoryOwner": {"login": "x"}}])
    with patch.object(loop, "project", lambda: "budget"), patch.object(loop, "current_repo", lambda: Path(".")), \
            patch.object(loop.specs, "sh", lambda *a, **k: subprocess.CompletedProcess(a, 0, fork, "")), \
            patch.object(loop, "by_pr", lambda name: {}), patch.object(loop, "unlinked", lambda *a: s):
        rows = loop.prs()["rows"]   # a fork's branch of the same name is listed, and refused as a fork
    assert [r["number"] for r in rows] == [2] and not rows[0]["pickable"] and rows[0]["why"].startswith("포크")


def test_a_ruling_for_the_builder_never_drops_a_p0_and_later_work_survives_every_verdict(reviewed):
    _, head, sent = reviewed
    p0 = {**P1, "severity": "P0", "reason": "합계가 깨진다"}
    o_ = {"rulings": {"amount validation": {"keep": "build"}}}
    assert oneshot_review.ruled_out(o_, P1) and not oneshot_review.ruled_out(o_, p0)
    handed = {**P1, "later": {"kind": "webapp", "what": "x"}}   # a ruled P1 is not passed on to a later build either
    with pytest.raises(ValueError, match="빌더 쪽"):
        oneshot_review.verdict_of({"verdict": "approve", "head": head, "findings": [handed]}, head,
                                  rules={"ruled": {"amount validation"}, "kinds": {"webapp"}})
    kept = {"kind": "webapp", "what": "자막 창", "location": "x", "reason": "y"}
    oneshot_spec.saved("budget", oneshot={"later": [kept]})
    _, asking = answers(verdict(head, "approve", P2))
    with asking, patch.object(oneshot_spec, "start", lambda *a, **f: None):
        oneshot_review.review("budget")
    assert o()["stage"] == "split" and o()["later"] == [kept]


def test_a_head_refused_in_an_earlier_round_is_never_built_on_again(reviewed):
    tree, head, _ = reviewed
    from main import oneshot_answers
    rounds = {"reviews": [{"verdict": "refuse", "head": head, "findings": [P1]},
                          {"verdict": "refuse", "head": "newer", "findings": [P1]}]}
    assert "커밋이 하나도 늘지 않았다" in oneshot_answers.unchanged(tree, rounds)   # reset back to the older one
    failed = {"measures": [{**approved(head), "status": "failed", "owner": None}]}
    assert "실측이 실패했거나" in oneshot_answers.unchanged(tree, failed)
    pin = [{"test": "test_budget.py::test_pin"}]
    assert oneshot_answers.ran([("test_budget", "test_pin", "test_budget.py", "passed")], pin, {}) == ""
    assert "돌지 않음" in oneshot_answers.ran([], pin, {})
    assert "failed" in oneshot_answers.ran([("test_budget", "test_pin", "test_budget.py", "failed")], pin, {})
    two = [("test_budget.TestA", "test_pin", "test_budget.py", "failed"), ("test_budget.TestB", "test_pin", "test_budget.py", "passed")]
    assert oneshot_answers.ran(two, [{"test": "test_budget.py::TestB::test_pin"}], {}) == ""   # the class it names
    assert "failed" in oneshot_answers.ran(two, [{"test": "test_budget.py::TestA::test_pin"}], {})


def test_an_answer_names_a_test_in_a_file_its_turn_committed(reviewed):
    tree, head, _ = reviewed
    from main import oneshot_answers

    def answered(s, final):   # as the check of the turn `t` reads it
        return oneshot_answers.answered(tree, s, final, "t")

    for name in ("test_pin.py", "test_other.py"):
        (tree / name).write_text("def test_old():\n    assert True\n", encoding="utf-8")
        git(tree, "add", name)
    git(tree, "commit", "-m", "pins")
    refused = git(tree, "rev-parse", "HEAD")
    settled = {**P1, "area": "refund wording", "location": "budget_app.py:1"}   # the owner ruled it for the builder
    twin = {**P1, "severity": "P0", "reason": "합계가 깨진다"}   # P1's spot; a ruling for the builder never drops a P0
    ruled = {"refund wording": {"keep": "build"}, "amount validation": {"keep": "build"}}
    oneshot_spec.saved("budget", oneshot={"built_head": refused, "rulings": ruled, "reviews": [
        {"verdict": "refuse", "head": refused, "findings": [P1, settled, twin]}]})
    s = specs.load("budget", oneshot.BRANCH)
    with pytest.raises(ValueError, match="하나만"):   # no turn sent it yet, as for a plan-repair turn
        answered(s, "```oneshot-answers\n[]\n```\n")
    due = oneshot_review.replacing("budget", o(), o()["reviews"][-1])   # as the turn's text is composed
    assert oneshot_answers.composed("the refusal's turn", due).refusal == due   # what `send` binds to the turn `t`
    oneshot_spec.saved("budget", oneshot={"sent_refusal": {**due, "turn": "t"}})
    assert oneshot_answers.carried(o(), SimpleNamespace(token="u")) == (None, "")   # a turn it was never sent to
    assert oneshot_answers.carried(o(), SimpleNamespace(person=True)) == (None, "")   # a person's turn has none
    kept, more = oneshot_answers.carried(o(), SimpleNamespace(token="t"))   # the retry or the guidance after `t`
    assert kept["head"] == refused and "amount validation" in more and "refund wording" not in more
    assert "합계가 깨진다" in more and "음수 금액을 받는다" not in more   # the P0 it was sent, never the P1 at its spot
    # A turn that ends on the refused HEAD is offered the answer only when that refusal was sent to it.
    assert "oneshot-answers" in oneshot_answers.unchanged(tree, o(), "t")
    assert "oneshot-answers" not in oneshot_answers.unchanged(tree, o(), "u")
    (tree / "test_pin.py").write_text("def test_old():\n    assert True\n\ndef test_refund():\n    pass\n", encoding="utf-8")
    git(tree, "commit", "-am", "a new pin")
    (tree / "test_other.py").write_text("def test_late():\n    pass\n", encoding="utf-8")   # never committed

    def answer(test, area="amount validation"):
        return "```oneshot-answers\n" + json.dumps([{
            "area": area, "location": "budget_app.py:2", "evidence": "환불", "breaks": ["R1"],
            "test": test}]) + "\n```\n"
    s = specs.load("budget", oneshot.BRANCH)
    with pytest.raises(ValueError, match="새로 더한"):
        answered(s,answer("test_other.py::test_late"))
    git(tree, "rm", "-q", "--cached", "test_other.py")
    git(tree, "commit", "-m", "the other file deleted")
    with pytest.raises(ValueError, match="HEAD 에 없다"):   # in the diff, but not in the commit the review reads
        answered(s,answer("test_other.py::test_old"))
    (tree / "test_other.py").unlink()
    (tree / "test_other.py").mkdir()
    (tree / "test_other.py" / "test_in.py").write_text("def test_old():\n    pass\n", encoding="utf-8")
    git(tree, "add", "test_other.py/test_in.py")
    git(tree, "commit", "-m", "a folder where the file was")
    with pytest.raises(ValueError, match="HEAD 에 없다"):   # a folder at that path is no test file
        answered(s,answer("test_other.py::test_old"))
    with pytest.raises(ValueError, match="위치가 아니다"):   # its area was sent, but no finding at that location
        answered(s, answer("test_pin.py::test_refund").replace("budget_app.py:2", "budget_app.py:9"))
    with pytest.raises(ValueError, match="하나만"):   # another turn than the one it was sent to
        oneshot_answers.answered(tree, s, answer("test_pin.py::test_refund"), "u")
    assert answered(s, answer("test_pin.py::test_refund"))[0]["test"].endswith("test_refund")
    with pytest.raises(ValueError, match="이번 거절의 영역이 아니다"):   # the settled area was never sent
        answered(s,answer("test_pin.py::test_refund", "refund wording"))
    # A build that passes ends what the refusal sent: a later turn for something else answers none of it.
    assert oneshot_answers.passed(tree, s["oneshot"], [])["sent_refusal"] is None


def test_a_replacement_counts_only_where_the_turn_changed_the_refused_lines_and_did_not_answer(reviewed):
    tree, head, _ = reviewed
    from main import oneshot_answers
    o_ = {"replacing": ["amount validation"], "reviews": [{"verdict": "refuse", "head": head, "findings": [P1]}]}
    assert oneshot_answers.passed(tree, o_, [])["replaced"] == []   # nothing changed at budget_app.py:2
    (tree / "budget_app.py").write_text("def add(amount):\n    return max(amount, 0)\n", encoding="utf-8")
    git(tree, "commit", "-am", "new mechanism")
    assert oneshot_answers.passed(tree, o_, [{"area": "Amount validation"}])["replaced"] == []   # answered instead
    assert oneshot_answers.passed(tree, o_, [])["replaced"] == ["amount validation"]


def test_a_pin_is_a_case_the_refused_run_did_not_report_in_the_answers_file(reviewed):
    tree, _, _ = reviewed
    from main.oneshot_answers import ran, runner_root
    pin = [{"test": "test_pin.py::test_new"}]
    old = ("suite.test_pin", "test_new", "test_pin.py")
    o_ = {"run_cases": [list(old)]}   # the refused build's run reported this case already
    assert "이전 실행에도" in ran([(*old, "passed")], pin, o_, tree)   # an old test is not new
    for spelt in ("./test_pin.py", str(tree / "test_pin.py")):   # another spelling of the same file is the same case
        assert "이전 실행에도" in ran([(old[0], old[1], spelt, "passed")], pin, {"run_cases": [list(old)]}, tree)
    assert "이전 실행에도" in ran([(old[0], old[1], "", "passed")], pin, {"run_cases": [list(old)]}, tree)   # no file now
    assert "이전 실행에도" in ran([(*old, "passed")], pin, {"run_cases": [[old[0], old[1], ""]]}, tree)   # none before
    assert o_["run_cases"] == [list(old)] or o_["run_cases"] == [old]   # this run's cases, for the next round
    o_ = {"run_cases": []}
    for case in [("suite.refund.test", "test_new", "test_pin.py"), ("x", "test_new", ""),   # any naming, or no file
                 ("t", "test_new", str(tree / "test_pin.py"))]:   # an absolute path, read as the gate reads it
        assert ran([(*case, "passed")], pin, o_, tree) == ""
    assert "돌지 않음" in ran([("pkg.test_pin", "test_new", "pkg/test_pin.py", "passed")], pin, o_, tree)   # elsewhere
    case = [("test_budget", "test_x", "test_budget.py", "passed")]   # the runner reports from `web`
    assert ran(case, [{"test": "web/test_budget.py::test_x"}], {"runner_root": "web"}) == ""
    assert "돌지 않음" in ran(case, [{"test": "web/test_budget.py::test_x"}], {})
    old_run = {"contract": ["web/test_budget.py"], "cases": [["test_budget", "test_y", "test_budget.py"]]}
    assert runner_root(old_run) == "web" and runner_root({**old_run, "runner_root": ""}) == ""
    both = {"contract": ["test_budget.py", "web/test_budget.py"], "cases": [["test_budget", "test_y", "test_budget.py"]]}
    assert runner_root(both) == ""   # an exact path is the root itself, not the other folder
    parent = {"contract": ["web/tests/test_budget.py", "shared/test_support.py"],
              "cases": [["a", "x", "tests/test_budget.py"], ["b", "y", "../shared/test_support.py"]]}
    assert runner_root(parent) == "web"   # `../` read from the root, as `oneshot_build.source` reads it
    (tree / "tools" / "web").mkdir(parents=True)
    (tree / "tools" / "web" / "run.py").write_text("", encoding="utf-8")
    git(tree, "add", "tools/web/run.py")
    git(tree, "commit", "-m", "a runner folder that holds no contract file")
    deep = {"contract": ["test_budget.py", "tools/test_support.py"],
            "cases": [["a", "x", "../../test_budget.py"], ["b", "y", "../test_support.py"]]}
    assert runner_root(deep, tree) == "tools/web" and runner_root(deep) == ""   # any folder HEAD tracks a file in


def test_a_replacement_counts_once_the_findings_file_is_not_what_the_refusal_read(reviewed):
    tree, head, _ = reviewed
    from main import oneshot_answers
    o_ = {"replacing": ["amount validation"], "reviews": [{"verdict": "refuse", "head": head, "findings": [P1]}]}
    (tree / "other.py").write_text("X = 1\n", encoding="utf-8")
    git(tree, "add", "other.py")
    git(tree, "commit", "-m", "another file only")
    assert oneshot_answers.passed(tree, o_, [])["replaced"] == []   # budget_app.py as the refusal read it
    text = (tree / "budget_app.py").read_text(encoding="utf-8")
    (tree / "budget_app.py").write_text(text.replace("return", "return  "), encoding="utf-8")   # whitespace only
    git(tree, "commit", "-am", "spacing")
    assert oneshot_answers.passed(tree, o_, [])["replaced"] == ["amount validation"]   # each byte counts


def test_an_owner_ruling_for_the_review_goes_to_the_build_with_their_words(reviewed):
    _, head, sent = reviewed
    oneshot_spec.saved("budget", oneshot={"stage": "conflict", "working": None, "reviews": [
        {"verdict": "refuse", "head": head, "findings": [P1]}], "conflicts": [
        {"key": "amount validation", "area": "amount validation", "why": "replaced", "findings": [P1], "answers": []}]})
    oneshot_review.rule("budget", oneshot_review.Rulings(head=head, rulings={
        "amount validation": {"keep": "owner", "note": "음수는 따로 환불 버튼으로 받는다"}}))
    assert o()["stage"] == "build" and o()["fix"] == "review"
    assert "음수는 따로 환불 버튼으로 받는다" in sent[-1][2] and "음수 금액을 받는다" in sent[-1][2]


def test_a_finding_for_a_later_kind_build_does_not_block_and_reaches_that_build(reviewed):
    _, head, sent = reviewed
    later = {**P1, "area": "overlay", "reason": "자막 창이 없다", "later": {"kind": "desktop", "what": "자막 창을 만든다"}}
    with pytest.raises(ValueError, match="later"):   # a kind this run never builds
        oneshot_review.verdict_of({"verdict": "refuse", "head": head, "findings": [P1, {**later, "later": {
            "kind": "android", "what": "x"}}]}, head, rules={"kinds": {"webapp"}})
    _, asking = answers(verdict(head, "refuse", P1, {**later, "later": {"kind": "webapp", "what": "자막 창을 만든다"}}))
    with asking, patch.object(loop, "settings", lambda: {"rounds": 10, "review_effort": "high"}):
        oneshot_review.review("budget")
    assert "자막 창이 없다" not in sent[-1][2].split("```json")[1].split("```")[0]
    assert o()["later"][0]["kind"] == "webapp"
    assert "자막 창을 만든다" in oneshot_review.later_text(o(), ["webapp"]) and not oneshot_review.later_text(o(), ["android"])


# -- Step 26: one slice's review ------------------------------------------------------


def slice_design() -> dict:
    """`DESIGN`'s parsed design with one more endpoint, serving a requirement no slice here owns, its slice's
    outside call, and a third slice's test and outside call that name the shared requirement R1 through that
    endpoint alone."""

    design = sheet.parsed(DESIGN)
    design["api"] = [*design["api"], {"id": "P3", "method": "DELETE", "path": "/spendings/{id}",
                                      "does": "지출 한 건을 지운다", "request": {}, "response": {}, "errors": [],
                                      "depends_on": ["R3"]}]
    design["outside"] = [
        {"id": "X1", "target": "환율 API", "does": "환율을 받아 온다", "failure": "환율을 못 받으면 1로 계산한다",
         "depends_on": ["R2", "P2"]},
        {"id": "X3", "target": "정산 API", "does": "정산 결과를 보낸다", "failure": "다음에 다시 보낸다",
         "depends_on": ["R1", "P3"]}]
    design["tests"] = [*design["tests"], {"id": "T3", "test_name": "test_a_spending_is_deleted", "given": "지출 하나",
                                          "when": "지우면", "then": "목록에서 빠진다", "depends_on": ["R1", "P3"]}]
    return design


def slice_reqs() -> list:
    return [*REQS, {"id": "R3", "text": "지출 한 건을 지울 수 있다",
                    "source": {"kind": "decision", "locator": "답 3"}, "status": "confirmed"}]


def slice_refusal(head: str, reason: str, area: str) -> dict:
    return {"verdict": "refuse", "head": head, "findings": [
        {"location": "budget_app.py:1", "severity": "P1", "reason": reason, "evidence": "1행", "area": area,
         "breaks": ["R2"]}]}


def test_a_slices_review_diffs_from_its_slice_base_and_reads_only_its_own_part(reviewed):
    tree, _, _ = reviewed
    merged = git(tree, "rev-parse", "HEAD")   # S1's own commit, merged to main before S2 was cut
    (tree / "merged_only.py").write_text("def earlier():\n    return 1\n", encoding="utf-8")
    git(tree, "add", "merged_only.py")
    git(tree, "commit", "-m", "S1 merged")
    slice_base = git(tree, "rev-parse", "HEAD")
    (tree / "budget_app.py").write_text("def add(amount):\n    return amount + 0\n", encoding="utf-8")
    git(tree, "add", "budget_app.py")
    git(tree, "commit", "-m", "S2 builds")
    head = git(tree, "rev-parse", "HEAD")
    oneshot_spec.saved("budget", requirements=slice_reqs(), oneshot={
        "design": slice_design(), "measures": [],
        "reviews": [slice_refusal(merged, "다른 조각의 거절", "other area")],
        "slices": [
            {"id": "S1", "title": "걷는 뼈대", "status": "merged", "modules": ["P1"], "requirements": ["R1"],
             "contract": ["test_budget.py"], "tests_head": merged, "slice_base": merged, "head": merged,
             "cases": []},
            {"id": "S2", "title": "달별 목록", "status": "active", "modules": ["P2"], "requirements": ["R2"],
             "contract": ["test_budget.py"], "tests_head": slice_base, "slice_base": slice_base, "head": head,
             "verify": {"smoke": ["separate"], "measure": ["R2"]}, "measures": [approved(head)],
             "reviews": [slice_refusal(slice_base, "이 조각의 이전 거절", "old area")]},
        ], "active_slice": "S2"})
    heard, asking = answers(verdict(head, "approve"))
    with asking:
        oneshot_review.review("budget")
    # A slice's allow stays in the slice lane and waits for its own merge (auto when authorized at R1).
    assert o()["stage"] == "review"
    approved_ = next(s for s in o()["slices"] if s["id"] == "S2")
    assert approved_["review"]["verdict"] == "approve" and approved_["reviews"][-1]["head"] == head
    role, text, where = heard[0]
    frozen = next(oneshot_spec.store("budget").folder.glob("review-*.diff")).read_text(encoding="utf-8")
    assert "budget_app.py" in frozen and "merged_only.py" not in frozen   # slice_base..HEAD, never start_head..HEAD
    assert f"slice base `{slice_base}`" in text
    assert "이 조각의 이전 거절" in text and "다른 조각의 거절" not in text
    # Its own part of the design and requirements: what P2 reaches, and what rests on its items. P1, P3 and R3 stay
    # in the committed design files, and so do the other slices' test and outside call that only share R1.
    assert "고른 달의 지출 목록을 돌려준다" in text and "지출 한 건을 적는다" not in text
    assert "test_a_month_lists_its_spendings" in text and "test_spending_adds_to_the_total" not in text
    assert "환율을 받아 온다" in text       # the outside call resting on the slice's own endpoint
    assert "test_a_spending_is_deleted" not in text and "정산 결과를 보낸다" not in text
    assert "지출 한 건을 지운다" not in text and "지출 한 건을 지울 수 있다" not in text
    assert "지난 달 지출을 고르면 그 달 목록이 보인다" in text   # R2, the slice's own requirement
    assert "지출을 적으면 이번 달 합계에 더해진다" in text       # R1, which R2 depends on
    assert "docs/design/backend.md" in text and "docs/design/api.yaml" in text


@pytest.mark.parametrize("stale", [False, True])
def test_a_slice_is_reviewed_at_its_own_head_in_its_own_worktree(world, stale):  # noqa: F811
    base = git(world, "rev-parse", "HEAD")
    other = world.parent / "slice2"
    git(world, "worktree", "add", "-b", "oneshot-initial-s2", str(other), base)
    (other / "budget_app.py").write_text("def add(amount):\n    return amount\n", encoding="utf-8")
    git(other, "add", "budget_app.py")
    git(other, "commit", "-m", "S2 builds")
    head = git(other, "rev-parse", "HEAD")
    oneshot_spec.saved("budget", start_head=base, requirements=REQS, oneshot={
        "glossary": GLOSSARY, "stage": "review", "design": sheet.parsed(DESIGN), "tests_head": base,
        "contract": ["test_budget.py"], "gate": "uv run pytest", "working": "review", "profile": PROFILE,
        "models": {"review": {"model": "agy:fixture", "effort": ""}},
        # an older run-level commit (S1's, or the monolith's): the slice's own head is the one reviewed
        **({"built_head": base} if stale else {}),
        "slices": [
            {"id": "S1", "title": "걷는 뼈대", "status": "merged", "modules": ["P1"], "requirements": ["R1"],
             "contract": ["test_budget.py"], "tests_head": base, "slice_base": base, "head": base},
            {"id": "S2", "title": "달별 목록", "status": "active", "modules": ["P2"], "requirements": ["R2"],
             "branch": "oneshot-initial-s2", "worktree": str(other), "contract": ["test_budget.py"],
             "tests_head": base, "slice_base": base, "head": head, "verify": {"smoke": [], "measure": []}},
        ], "active_slice": "S2"})
    heard, asking = answers(verdict(head, "approve"))
    with asking:
        oneshot_review.review("budget")
    s2 = next(s for s in o()["slices"] if s["id"] == "S2")
    assert o()["stage"] == "review" and s2["reviews"][-1]["head"] == head
    role, text, where = heard[0]
    assert where != other and not where.exists()   # its own checkout of the slice's head, removed after
    frozen = next(oneshot_spec.store("budget").folder.glob("review-*.diff")).read_text(encoding="utf-8")
    assert "budget_app.py" in frozen              # the slice worktree's commit, never the run's stale head


@pytest.mark.parametrize("verify, measured, stage", [
    ({"smoke": ["separate"], "measure": []}, False, "review"),    # gate and smoke alone: no measurement needed
    ({"smoke": [], "measure": ["R2"]}, False, "measure"),         # it measures, and this head has none approved
    ({"smoke": [], "measure": ["R2"]}, True, "review"),           # its own slice's approved measurement counts
    (None, False, "measure"),                                     # no verify at all: the gate stays
    ({"smoke": [], "measure": None}, False, "measure"),           # an unfinished verify never skips the gate
])
def test_a_slice_is_reviewed_without_a_measurement_only_when_its_verify_names_none(reviewed, verify, measured, stage):
    tree, head, _ = reviewed
    slice_ = {"id": "S2", "title": "달별 목록", "status": "active", "modules": ["P2"], "requirements": ["R2"],
              "contract": ["test_budget.py"], "tests_head": head, "slice_base": head, "head": head,
              "measures": [approved(head)] if measured else []}
    if verify is not None:
        slice_["verify"] = verify
    oneshot_spec.saved("budget", oneshot={"measures": [], "slices": [slice_], "active_slice": "S2"})
    heard, asking = answers(verdict(head, "approve"))
    with asking, patch.object(oneshot_review.oneshot_build, "merge_begin"):
        oneshot_review.review("budget")
    assert o()["stage"] == stage
    if stage == "measure":
        assert "실측" in o()["stopped"]["detail"] and not heard
    elif measured:
        assert "The owner ran this HEAD against the real services" in heard[0][1]


CORE_DESIGN = {
    "modules": [
        {"id": "M1", "name": "PageReader", "contract": "화면의 글자 상자를 읽는다", "calls": ["X2", "X3"],
         "depends_on": ["R2"]},
        {"id": "M2", "name": "SeenBoxes", "contract": "이미 번역한 상자인지 알려 준다", "calls": ["X1"], "depends_on": ["R1"]},
    ],
    "outside": [
        {"id": "X1", "target": "번역 API", "does": "일본어 대사를 한국어로 옮긴다", "failure": "원문을 둔다", "depends_on": ["R1"]},
        {"id": "X2", "target": "권한 창", "does": "화면 읽기 권한을 묻는다", "failure": "권한 없이 계속한다", "depends_on": ["R2"]},
        {"id": "X3", "target": "알림 API", "does": "번역이 끝났다고 알린다", "failure": "무시한다", "depends_on": ["R1"]},
    ],
    "assumptions": [
        {"id": "A1", "what": "페이지 넘김을 스크롤 양으로 가른다", "why": "주인이 둘 다 읽는다", "rejected": "설정",
         "depends_on": ["R1"]},
        {"id": "A2", "what": "권한은 첫 화면에서 묻는다", "why": "늦게 묻으면 반쯤 읽은 화면이 남는다", "rejected": "나중에",
         "depends_on": ["R2"]},
    ],
    "tests": [
        {"id": "T1", "test_name": "test_a_box_already_translated_is_skipped", "given": "번역한 상자", "when": "다시 보이면",
         "then": "번역을 부르지 않는다", "depends_on": ["R1", "M2"]},
        {"id": "T2", "test_name": "test_a_screen_is_read_once", "given": "화면 한 장", "when": "읽으면", "then": "상자를 준다",
         "depends_on": ["R2", "M1"]},
    ],
    "api": [
        {"id": "P1", "method": "GET", "path": "/seen", "does": "이미 본 상자를 돌려준다", "depends_on": ["R1", "M2"]},
        {"id": "P2", "method": "POST", "path": "/read", "does": "화면을 읽는다", "depends_on": ["R2", "M1"]},
    ],
}


def test_a_core_slices_part_follows_module_calls_and_requirement_anchored_items():
    # A core design links its outside calls through a module's `calls`, not its depends_on: the part follows both,
    # and the assumptions, tests and endpoints resting on the slice's own items or requirement come with it. The
    # other slice's module, its calls, assumption, test and endpoint stay out, and so does X3, which another
    # module calls and whose depends_on names only the shared requirement R1.
    spec_ = {"requirements": [{"id": "R1", "text": "새 말풍선만 번역한다"}, {"id": "R2", "text": "화면을 읽는다"}],
             "oneshot": {"design": CORE_DESIGN, "active_slice": "S2", "slices": [
                 {"id": "S1", "title": "화면 읽기", "status": "merged"},
                 {"id": "S2", "title": "가린 말풍선", "status": "active", "modules": ["M2"], "requirements": ["R1"]}]}}
    design, reqs = oneshot_slice.part(spec_)
    shown = {it["id"] for items in design.values() for it in items}
    assert shown == {"M2", "X1", "A1", "T1", "P1"} and [r["id"] for r in reqs] == ["R1"]


def test_earlier_text_compacts_superseded_and_older_reasons_while_keeping_latest_and_areas():
    long_old = "A" * 500
    long_resolved = "B" * 500
    long_latest = "C" * 500
    reviews = [
        {"verdict": "refuse", "findings": [
            {"severity": "P1", "area": "router-scope", "location": "a.py:1", "reason": long_old},
            {"severity": "P1", "area": "card-prose", "location": "b.py:2", "reason": long_resolved},
        ]},
        {"verdict": "refuse", "findings": [
            {"severity": "P1", "area": "router-scope", "location": "a.py:9", "reason": long_latest},
        ]},
    ]
    text = oneshot_review.earlier_text(reviews)
    payload = json.loads(text.split("```json\n")[1].split("\n```")[0])
    assert len(payload) == 3
    assert payload[0]["area"] == "router-scope" and len(payload[0]["reason"]) < 200
    assert payload[1]["area"] == "card-prose" and len(payload[1]["reason"]) < 260
    assert payload[2]["area"] == "router-scope" and payload[2]["reason"] == long_latest
