"""Review repairs run a pinned subset. Only the full gate can produce build evidence."""

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from main import oneshot_build as build, oneshot_contract as contract, oneshot_fix, oneshot_merge, oneshot_review as review, \
    oneshot_sheet as sheet, oneshot_slice, oneshot_spec, work
from oneshot_fixtures import git, o, spec, write
from test_main import no_machine_settings  # noqa: F401
from test_oneshot_build import APP, GATE, RUNNER, SEND, TESTS, Turn, built_world, check, elsewhere, report, told  # noqa: F401
from test_oneshot_review import P1, answers, reviewed, verdict  # noqa: F401
from test_oneshot_spec import world  # noqa: F401

QUICK = RUNNER + " -k test_spending_adds_to_the_total"


def test_execution_is_checked_and_legacy_plans_remain_full():
    test = {"id": "T1", "test_name": "test_one", "given": "x", "when": "y", "then": "z"}
    assert "execution" not in sheet._items("tests", [test])[0]
    build.check_design({"oneshot": {"version": 3}}, {"tests": [test]})
    with pytest.raises(ValueError, match="execution"):
        build.check_design({"oneshot": {"version": 4}}, {"tests": [test]})
    for value in ("review", "full"):
        assert sheet._items("tests", [{**test, "execution": value}])[0]["execution"] == value
    for bad in ({"execution": "quick"}, {"execution": "review", "after_measure": {}}):
        with pytest.raises(ValueError, match="execution"):
            sheet._items("tests", [{**test, **bad}])


@pytest.mark.parametrize("command", [RUNNER, "pytest", "pytest {report} {report}", "exit 0 && pytest {report}"])
def test_review_runner_obeys_the_same_command_contract(tmp_path, command):
    write(tmp_path, "test_budget.py", TESTS)
    with pytest.raises(ValueError, match="review_command"):
        build.declared(tmp_path, told(review_command=command))


def test_review_report_binds_parameter_cases_and_merged_regressions():
    a, b, live = ("C", "test_one[a]", "f"), ("C", "test_one[b]", "f"), ("C", "test_live", "f")
    prior = ("D", "test_old", "g")
    merged = {"id": "S1", "status": "merged", "cases": [list(prior)], "review_cases": [list(prior)]}
    s = {"oneshot": {"slices": [merged], "design": {"tests": [{"test_name": "test_one", "execution": "review"}]}}}
    selected = contract.review_cases(s, [a, b, live])
    assert selected == [a, b]
    good = [(*p, "passed") for p in [a, b, prior]]
    def problem(found):
        return contract.review_problem(s, [a, b, live], selected, found)
    assert not problem(good + [(*live, "skipped")])
    red = [(*a, "failure"), (*b, "error"), good[-1]]
    assert not contract.review_problem(s, [a, b, live], selected, red, initial=red)
    assert contract.review_problem(s, [a, b, live], selected, good, initial=red)
    for bad in [[], good[:-1], good + good, good + [(*live, "passed")],
                [*good[1:], (*a, "skipped")], [*good[1:], ("other", a[1], a[2], "passed")]]:
        assert problem(bad)
    assert oneshot_merge.gated({"review_head": "candidate"}, "candidate", {}).startswith("리뷰")
    assert not oneshot_slice.split({"review_head": "c", "review_runner": QUICK, "review_cases": []})[1]


def test_review_env_does_not_use_owner_or_measurement_credentials(tmp_path, monkeypatch):
    for key in ("OPENAI_API_KEY", "PRIVATE_KEY", "MEASURE_KEY", "ONESHOT_EVIDENCE_DIR", "ONESHOT_RUNTIME_TOOLS"):
        monkeypatch.setenv(key, "restricted")
    runtime = {"ONESHOT_RUNTIME_TOOLS": "resolved", "ONESHOT_RUNTIME_PATHS": "local"}
    with patch.object(build.oneshot_needs, "secret_needs", return_value=[("N1", {"env": "PRIVATE_KEY"})]), \
            patch.object(build.oneshot_needs, "runtime_env", return_value=runtime):
        env = build.review_env(tmp_path, {"oneshot": {}}, {"inputs": [{"kind": "secret", "env": "MEASURE_KEY"}]})
    assert "restricted" not in env.values() and runtime.items() <= env.items()


def test_fix_uses_the_landed_suite_with_the_targets_cases(tmp_path):
    a, b = ["A", "test_a", "a.py"], ["B", "test_b", "b.py"]
    first = {"id": "S1", "title": "one", "status": "merged", "merge": {"at": 1}, "contract": ["a.py"],
             "gate": {"command": "first"}, "runner": "old", "review_runner": "only-a", "cases": [a], "review_cases": [a]}
    second = {**first, "id": "S2", "merge": {"at": 2}, "cases": [b], "review_cases": [b], "contract": ["b.py"],
              "runner": "all", "gate": {"command": "full"}, "review_runner": "a-and-b", "runner_config": ["runner.py"]}
    s = {"oneshot": {"active_slice": "S3", "slices": [first, second, {"id": "S3"}]}}
    fix = oneshot_fix.record(s, tmp_path, "main", first, "build", "", [], "paused")["fixes"][0]
    assert fix["review_runner"] == "a-and-b" and fix["runner"] == "all" and fix["gate"]["command"] == "full"
    assert fix["review_cases"] == [a] and fix["contract"] == ["a.py", "runner.py"]
    assert first["contract"] == ["a.py"]
    assert not contract.review_problem(s, fix["cases"], fix["review_cases"], [(*a, "passed"), (*b, "passed")])


@pytest.mark.parametrize("exit_code", [0, 101])
def test_invalid_review_gate_never_falls_back_to_full(built_world, exit_code):  # noqa: F811
    tree, _ = built_world
    pin = ["C", "test_one", ""]
    oneshot_spec.saved("budget", oneshot={"review_runner": QUICK, "cases": [pin], "review_cases": [pin]})
    result = {"ok": not exit_code, "head": "candidate", "code": exit_code, "tail": "", "reason": str(exit_code)}
    with patch.object(build.specs, "judge", return_value=result) as judge, patch.object(build, "junit") as rerun, \
            patch.object(build.oneshot_calls, "ran") as charged:
        why = build._review_build(tree, Turn(), spec(), {}, {}, None)
        assert ("101" if exit_code else "test_one") in why
        assert judge.call_count == 1 and "-k test_spending" in judge.call_args.args[1][0]
        rerun.assert_not_called()
        charged.assert_not_called()
    assert not o().get("review_head") and not o().get("built_head")


def test_only_the_approved_repair_runs_full_verification(built_world):  # noqa: F811
    tree, sent = built_world
    design = o()["design"]
    for test in design["tests"]:
        test["execution"] = "review" if test["test_name"] in QUICK else "full"
    oneshot_spec.saved("budget", oneshot={"design": design})
    write(tree, "test_budget.py", TESTS)
    check(tree)()
    assert "review_command" in sent[-1][2] and o()["stage"] == "tests"
    check(tree, told(review_command=QUICK))()
    assert o()["gate"] == GATE and len(o()["review_cases"]) == 1 and len(o()["cases"]) == 2
    previous = git(tree, "rev-parse", "HEAD")
    oneshot_spec.saved("budget", oneshot={"fix": "review", "built_head": previous,
                                          "reviews": [{"verdict": "refuse", "head": previous, "findings": [P1]}]})
    # The full-only test would fail. Repeat the review without ever publishing this HEAD.
    for i, code in enumerate((APP.replace("return []", "return None"), APP)):
        write(tree, "app.py", code)
        git(tree, "add", "app.py")
        git(tree, "commit", "-m", f"repair {i}")
        candidate = git(tree, "rev-parse", "HEAD")
        with patch.object(review, "begin") as begin, patch("main.oneshot_publish.begin") as publish:
            check(tree, report())()
            begin.assert_called_once_with("budget")
            publish.assert_not_called()
        assert o()["review_head"] == candidate and o()["built_head"] == previous
        assert o()["stage"] == "review" and not o().get("review")
        assert not (oneshot_spec.store("budget").folder / "smoke").exists()
        if not i:
            review.decided("budget", oneshot_spec.store("budget"), spec(),
                           {"head": candidate, "verdict": "refuse", "findings": [P1]})()
            assert o()["fix"] == "review" and review.standing(o())["head"] == candidate
            assert QUICK in sent[-1][2]
    spend = o()["spend"]
    def launch(path, chat, text, release, turn, *, replay):
        assert turn.verify_head == candidate and replay == ""
        elsewhere(lambda: work.run_turn(path, turn, text, release, replay=replay))
    chat = SimpleNamespace(id="c", parent_id=None, repo=str(tree))
    with patch.object(build, "send", SEND), patch.object(work, "session", return_value=chat), \
            patch.object(build.specs, "owner", lambda _: spec()), patch.object(build.specs.channels, "repo_for", return_value=tree), \
            patch.object(work, "remember"), patch("main.oneshot_publish.begin") as publish, \
            patch.object(work, "begin", launch), patch("main.query.config", return_value={"model": "window", "effort": "e"}):
        review.decided("budget", oneshot_spec.store("budget"), spec(),
                       {"head": candidate, "verdict": "approve", "findings": []})()
        assert o()["stage"] == "measure" and o()["built_head"] == candidate, o().get("stopped")
        publish.assert_called_once_with("budget")
    assert o()["spend"] == spend and not o().get("inflight")
    assert not o()["review_head"] and o()["working"] == "publish" and o()["reviews"][-1]["verdict"] == "refuse"
    assert list((oneshot_spec.store("budget").folder / "smoke" / "total").glob("*/made"))


def test_preliminary_review_reads_the_candidate_without_claiming_old_measurements(reviewed):  # noqa: F811
    tree, old, sent = reviewed
    write(tree, "changed.py", "x = 1\n")
    git(tree, "add", "changed.py")
    git(tree, "commit", "-m", "candidate")
    head = git(tree, "rev-parse", "HEAD")
    oneshot_spec.saved("budget", oneshot={"review_head": head})
    heard, asking = answers(verdict(head))
    with asking, patch.object(build, "send") as send, patch.object(review, "measured_text") as measured:
        review.review("budget")
        measured.assert_not_called()
        send.assert_called_once_with("budget", "build", "", verify_head=head)
    assert "Preliminary" in heard[0][1] and head in heard[0][1]
    assert not o().get("review") and not o().get("reviews") and o()["built_head"] == old
    with patch.object(build, "send") as resume:
        build.resume("budget")
        resume.assert_called_once_with("budget", "build", "", verify_head=head)
    run = Turn()
    run.verify_head = head
    git(tree, "commit", "--allow-empty", "-m", "moved")
    assert not build._verification_pending(spec())
    assert "바뀌었다" in build.built(tree, run, spec(), "")
    build.judged_turn(tree, run, spec(), "", "build", {}, "gate failure")
    assert not o().get("review_head") and not o().get("fix")
