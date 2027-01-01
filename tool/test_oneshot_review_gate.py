"""Review repairs run a pinned subset. Only the full gate can authorize final review."""

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from main import oneshot_build as build, oneshot_contract as contract, oneshot_fix, oneshot_merge, oneshot_review as review, \
    oneshot_sheet as sheet, oneshot_slice, oneshot_smoke, oneshot_spec, oneshot_tell, work
from oneshot_fixtures import git, o, spec, write
from test_main import no_machine_settings  # noqa: F401
from test_oneshot_build import APP, GATE, RUNNER, SEND, TESTS, Turn, built_world, check, elsewhere, report, told  # noqa: F401
from test_oneshot_review import P1, answers, approved, reviewed, verdict  # noqa: F401
from test_oneshot_spec import fenced, world  # noqa: F401

QUICK = RUNNER + " -k test_spending_adds_to_the_total"
FULL = GATE + " && git rev-parse HEAD"


@pytest.fixture
def gate_slice(built_world):  # noqa: F811
    tree, sent = built_world
    design = o()["design"]
    for test in design["tests"]:
        test["execution"] = "review" if test["test_name"] in QUICK else "full"
    pins = [["test_budget", t["test_name"], ""] for t in design["tests"]]
    write(tree, "test_budget.py", TESTS)
    git(tree, "add", "test_budget.py")
    git(tree, "commit", "-m", "pin tests")
    base = build.head(tree)
    write(tree, "app.py", APP)
    git(tree, "add", "app.py")
    git(tree, "commit", "-m", "candidate")
    row = dict(id="S1", stage="build", working="build", worktree=str(tree), tests_head=base,
               contract=["test_budget.py"], modules=["P1", "P2"], requirements=["R1", "R2"],
               verify={"measure": ["R1"], "smoke": ["total"]}, runner=RUNNER, gate={"command": FULL},
               cases=pins, review_runner=QUICK, review_cases=pins[:1], turn_head=base)
    oneshot_spec.saved("budget", oneshot={"design": design, "active_slice": "S1", "slices": [row]})
    with oneshot_slice.at("S1"):
        yield tree, build.head(tree), sent


def _private_gate_case(tmp_path, monkeypatch):
    case = oneshot_spec.spec_of("budget")
    state = case["oneshot"]
    state.update(run="private-run", gate=GATE, measure_given={"REFERENCE": {"what": "local reference", "value": "local-input"}})
    plan = {"app": {"run": {"env": {"LOCAL_DATA": "{data}"}}}, "episodes": [{"id": "total"}],
            "inputs": [{"kind": "text", "env": "REFERENCE", "what": "local reference"}]}
    root = tmp_path / "notes"
    monkeypatch.setenv("WIKI_ONESHOT_PLANS", str(root))
    producer = next(t for t in state["design"]["tests"] if t["execution"] == "full")
    write(root, "budget/private-run/gate.json", json.dumps(
        {"input_env": "REFERENCE", "data_env": "LOCAL_DATA", "producer": producer["id"]}))
    return case, plan, producer


def test_private_gate_handoff_distinguishes_invalid_plan_from_missing_input(gate_slice, tmp_path, monkeypatch):
    tree, _, _ = gate_slice
    case, plan, _ = _private_gate_case(tmp_path, monkeypatch)
    turn = Turn()
    turn.chat.hide = {"private-token": "[N1]"}
    turn.stage, turn.verify_head, turn.repo, turn.experiment = "build", "", "budget", {}
    error = ValueError("inputs[0] guide local-input private-token C:/private/data")
    with patch.object(build.measure_plan, "planned", side_effect=error) as read, \
            patch.object(build.oneshot_needs, "secrets", return_value={}), \
            patch.object(build.oneshot_owner_data, "begin", return_value=""), \
            patch.object(build.oneshot_switch, "taken"), patch.object(build.rrsi, "context", return_value=""), \
            patch.object(work, "begin") as dispatch:
        build._begin_turn(tree, None, case, case["oneshot"], "Author guidance", "", turn, None)
    read.assert_called_once_with(tree, case, "HEAD")
    text = dispatch.call_args.args[2]
    assert "Author guidance" in text and "Repair the plan first" in text and "inputs[0] guide" in text
    assert not any(raw in text for raw in ("local-input", "private-token", "C:/private/data"))
    with patch.object(build.measure_plan, "planned", return_value=plan):
        note = build._gate_input_note(tree, case, turn)
        assert "host full gate binds" in note and "local-input" not in note
        case["oneshot"]["measure_given"] = {}
        assert not build._gate_input_note(tree, case, turn)


def test_private_producer_uses_full_gate_before_cold_consumer(gate_slice, tmp_path, monkeypatch):
    tree, _, _ = gate_slice
    case, plan, producer = _private_gate_case(tmp_path, monkeypatch)
    state = case["oneshot"]
    offline = build.review_env(tree, case, plan)
    assert "REFERENCE" not in offline and Path(offline["LOCAL_DATA"]).is_dir()
    assert not build._full_gate_binding(case, plan, FULL, build._runner_suffix(FULL, case, tree))  # Extra shell command.
    with patch("main.oneshot_measure.planned", return_value=plan), \
            patch.object(build, "_offline_build", side_effect=AssertionError("cold consumer")), \
            patch.object(build.specs, "judge", side_effect=InterruptedError("stop at launch")) as launch:
        with pytest.raises(InterruptedError, match="stop at launch"):
            build.built(tree, Turn(), case, report())
        assert launch.call_count == 1
        env, hide = launch.call_args.kwargs["env"], launch.call_args.kwargs["hide"]
        assert env["REFERENCE"] == "local-input" and env["LOCAL_DATA"] == offline["LOCAL_DATA"]
        assert env["REFERENCE"] in hide and env["LOCAL_DATA"] in hide
    state["slices"][0]["tests"] = [t["id"] for t in state["design"]["tests"] if t is not producer]
    assert not build._gate_binding(case, plan)
    state["slices"].append({"id": "S0", "status": "merged", "stage": "merged",
                            "cases": [["test_budget", producer["test_name"], ""]]})
    assert build._gate_binding(case, plan)


def test_preflight_consumes_full_report_after_startup_refusal(gate_slice, tmp_path, monkeypatch):
    tree, head, _ = gate_slice
    case, plan, _ = _private_gate_case(tmp_path, monkeypatch)
    with patch("main.oneshot_measure.planned", return_value=plan), \
            patch.object(build.oneshot_critic, "check", return_value=""), \
            patch("main.oneshot_measure.check_startup", return_value="startup refused"), \
            patch.object(build, "judged", wraps=build.judged) as judge, \
            patch.object(build, "junit", side_effect=AssertionError("duplicate test command")):
        assert build.built(tree, Turn(), case, report()) == "startup refused"
        check = build.probe(tree, Turn(), case)
        assert check["head"] == head and not check["failed"]
        assert set(check["passed"]) == {t["id"] for t in case["oneshot"]["design"]["tests"]}
        assert not build.probe(tree, Turn(), case)  # Consumed. No private input access on a miss.
        assert judge.call_count == 1


def test_gate_evidence_is_bound_to_the_candidate_and_tier():
    legacy = {"gate": {"head": "a", "passed": True}}
    quick = {"gate": {**legacy["gate"], "tier": "fast"}}
    assert not review._needs_full_gate(legacy, "a")
    assert review._needs_full_gate(legacy, "b")
    assert review._needs_full_gate(quick, "a")
    assert not review._needs_full_gate({**quick, "full_gate_head": "a"}, "a")
    assert not review._needs_full_gate({**quick, "review_head": "b"}, "b")
    assert not review._needs_full_gate({}, "a")
    stale = {**quick, "head": "a", "smoke": {"head": "a"}, "regression": {"head": "a", "ok": True}}
    assert oneshot_merge.gated(stale, "a", {})
    assert build._ready_for_review({}, stale)


@pytest.mark.parametrize("fix", [None, "measure", "review"])
def test_measured_slice_runs_only_the_offline_suite_until_final_review(gate_slice, fix):
    tree, head, _ = gate_slice
    store = oneshot_spec.store("budget")
    store.put(stage="measure" if fix == "measure" else "build", fix=fix, built_head=store.get()["tests_head"])
    with patch.object(build, "_run_build_gate", side_effect=AssertionError("premature full suite")), \
            patch.object(build, "judged", wraps=build.judged) as judge, \
            patch("main.oneshot_measure.check_startup", return_value="") as startup, \
            patch.object(oneshot_smoke, "smoked", wraps=oneshot_smoke.smoked) as smoke:
        assert not build.built(tree, Turn(), oneshot_spec.spec_of("budget"), report())
        assert judge.call_count == 1 and judge.call_args.kwargs == {"review": True, "expect": head}
        assert judge.call_args.args[3] == [QUICK.replace("{report}", build.REPORT)]
        startup.assert_called_once()
        smoke.assert_called_once()
    row = oneshot_slice.current(spec())
    assert row["stage"] == "measure" and row["working"] == "publish" and row["head"] == head
    assert row["gate"]["tier"] == "fast" and row["gate"]["cases"] == 1 and row["gate"]["command"] == QUICK
    assert not row.get("full_gate_head") and not row.get("regression") and not row["fix"]
    assert store.get()["gate"] == FULL
    if fix:
        return
    cache = oneshot_smoke.cache_folder(spec(), store.folder / "smoke")
    assert list((cache / "total").glob("*/made"))
    store.put(stage="review", working="review", measures=[approved(head)])
    approval = {"head": head, "verdict": "approve", "findings": []}
    with patch.object(build, "_run_build_gate", wraps=build._run_build_gate) as gate, \
            patch("main.oneshot_smoke.smoked", side_effect=AssertionError("duplicate smoke")), \
            patch("main.oneshot_measure.start", side_effect=AssertionError("duplicate measure")), \
            patch.object(build, "merge_allowed") as merge, \
            patch.object(review, "verdict", side_effect=[None, approval]) as reviewer:
        review.review("budget")
        assert reviewer.call_args.args[1]["oneshot"]["full_gate_head"] == head
        review.review("budget")  # An interrupted reviewer reuses this exact pass.
        assert gate.call_count == 1 and gate.call_args.args[3] == FULL
        assert gate.call_args.args[1].verify_head == head and reviewer.call_count == 2
        merge.assert_called_once_with("budget")
        assert store.get()["review"] == approval
    full = oneshot_slice.current(spec())
    assert full["gate"]["tier"] == "full" and full["gate"]["command"] == FULL and full["gate"]["cases"] == 2
    assert full["regression"] == {"head": head, "ok": True, "cases": 0}
    assert full["smoke"] == row["smoke"] and full["measures"] == [approved(head)]
    assert len(full["run_cases"]) == 2 and "full_gate_head" not in o()


def test_separate_app_build_follows_full_runner_once_on_same_head(gate_slice):
    tree, head, _ = gate_slice
    case = oneshot_spec.spec_of("budget")
    case["oneshot"].update(gate=GATE, fix="full_gate")
    plan = {"app": {"build": "python package.py"}, "episodes": [{"id": "total"}], "inputs": []}
    events = []

    def checked(path, run, spec, gate, *args):
        events.append(("full", gate))
        return {"head": head}, ""

    def package(path, run, spec, commands, *, env, expect):
        events.append(("package", commands, expect))
        assert env == build.build_gate_env(case, plan)
        return {"ok": True}

    with patch("main.oneshot_measure.planned", return_value=plan), \
            patch.object(build, "_checked_full_gate", side_effect=checked), \
            patch.object(build, "judged", side_effect=package), \
            patch("main.oneshot_measure.check_startup", side_effect=InterruptedError("stop before startup")):
        with pytest.raises(InterruptedError, match="stop before startup"):
            build.built(tree, Turn(), case, report())
    assert events == [("full", GATE), ("package", [plan["app"]["build"]], head)]


@pytest.mark.parametrize("source", ["explicit", "suffix", "failed"])
def test_fast_gate_desktop_packages_the_offline_candidate_before_startup_and_smoke(gate_slice, source):
    tree, head, _ = gate_slice
    s = oneshot_spec.spec_of("budget")
    runner = "python --version && " + RUNNER.replace(f'"{sys.executable}"', "python")
    suffix = "python artifacts/package.py suffix && python --version"
    s["oneshot"].update(intent={"kinds": ["desktop"]}, stack=[{"part": "build", "tools": [{"name": "python"}]}],
                        toolpaths={"paths": {"python": sys.executable}}, runner=runner,
                        review_runner=QUICK.replace(f'"{sys.executable}"', "python"),
                        gate=runner.replace("{report}", build.REPORT) + " && " + suffix)
    app = {"run": {"folder": "artifacts", "program": "app.exe"}}
    if source != "suffix":
        app["build"] = f"python artifacts/package.py {source}"
    plan = {"app": app, "episodes": [{"id": "total"}], "inputs": []}
    write(tree, "artifacts/app.exe", "stale")
    write(tree, "artifacts/package.py", """import sys
from pathlib import Path
if sys.argv[1] == "failed":
    sys.exit(1)
Path("artifacts/app.exe").write_text(sys.argv[1], encoding="utf-8")
""")

    def fresh(*_):
        assert (tree / "artifacts/app.exe").read_text(encoding="utf-8") == source
        return ""

    with patch("main.oneshot_measure.planned", return_value=plan), \
            patch.object(build, "_checked_full_gate", side_effect=AssertionError("unexpected full gate")), \
            patch.object(build, "judged", wraps=build.judged) as judge, \
            patch("main.oneshot_measure.check_startup", side_effect=fresh) as startup, \
            patch.object(oneshot_smoke, "smoked", side_effect=fresh) as smoke:
        why = build.built(tree, Turn(), s, report())
        offline, package = judge.call_args_list
        assert offline.kwargs == {"review": True, "expect": head}
        assert package.args[3] == [build.run_as(app.get("build", suffix), s["oneshot"], tree)]
        assert package.kwargs == {"env": build.build_gate_env(s, plan), "expect": head}
        if source == "failed":
            assert "앱 빌드 실패" in why and not startup.called and not smoke.called
            assert oneshot_slice.current(spec())["stage"] == "build"
            return
        assert not why and startup.called and smoke.called
    row = oneshot_slice.current(spec())
    assert row["stage"] == "measure" and row["gate"]["tier"] == "fast" and row["gate"]["cases"] == 1
    assert row["gate"]["head"] == head and not row.get("full_gate_head")


def test_fast_gate_desktop_refuses_a_different_commit_after_the_reuse_check(tmp_path):
    with patch.object(build, "_package_command", side_effect=AssertionError("changed candidate")):
        why = build._package_candidate(tmp_path, Turn(), {}, {"app": {}}, "", "other", "checked")
    assert "커밋" in why


@pytest.mark.parametrize("change, fast", [
    ("app.py", False), ("tests/package.json", False), ("README.md", True), ("tests/test_extra.py", True),
    ("missing-folder", False), ("missing-head", False), ("bad-head", False),
])
def test_fast_gate_desktop_requires_a_reusable_full_build_without_packaging(gate_slice, change, fast):
    tree, head, _ = gate_slice
    store = oneshot_spec.store("budget")
    base = store.get()["tests_head"] if change == "app.py" else head
    if change in ("missing-head", "bad-head"):
        base = None if change == "missing-head" else "0" * 40
    elif change not in ("app.py", "missing-folder"):
        write(tree, change, "")
        git(tree, "add", change)
        git(tree, "commit", "-m", "edit " + change)
        head = build.head(tree)
    if change != "missing-folder":
        write(tree, "artifacts/app.exe", "built" if fast else "stale")
    store.put(gate={"command": GATE}, full_gate_head=base)
    plan = {"app": {"run": {"folder": "artifacts"}}, "episodes": [{"id": "total"}], "inputs": []}

    def gate(path, run, s, commands, env, **kwargs):
        assert commands == [QUICK.replace("{report}", build.REPORT) if fast else GATE]
        if not fast:
            write(path, "artifacts/app.exe", "built")
        pins = s["oneshot"]["review_cases" if fast else "cases"]
        return {"ok": True, "head": head, "gate_cases": [(*pin, "passed") for pin in pins]}

    def fresh(*_):
        assert (tree / "artifacts/app.exe").read_text(encoding="utf-8") == "built"
        return ""

    with patch("main.oneshot_measure.planned", return_value=plan), \
            patch.object(build, "judged", side_effect=gate) as judge, \
            patch("main.oneshot_measure.check_startup", side_effect=fresh), \
            patch.object(oneshot_smoke, "smoked", side_effect=fresh):
        assert not build.built(tree, Turn(), oneshot_spec.spec_of("budget"), report())
        judge.assert_called_once()
    row = oneshot_slice.current(spec())
    assert row["stage"] == "measure" and row["gate"]["tier"] == ("fast" if fast else "full")
    assert row.get("full_gate_head") == (None if fast else head)


@pytest.mark.parametrize("mode", ["answers", "full_gate", "no_selector", "verify"])
def test_immediate_full_gate_for_measured_slice(gate_slice, mode):
    tree, head, _ = gate_slice
    store = oneshot_spec.store("budget")
    run = Turn()
    if mode == "no_selector":
        design = o()["design"]
        for test in design["tests"]:
            test["execution"] = "full"
        store.put(design=design, review_runner="", review_cases=[])
    elif mode == "verify":
        run.verify_head = head
        store.put(fix="verify", review_head=head)
    elif mode == "full_gate":
        store.put(fix="full_gate")
    replies = [{"test": "test_new.py::test_new"}] if mode == "answers" else []
    found = [(*case, "passed") for case in store.get()["cases"]] + [("C", "test_new", "test_new.py", "passed")]
    with patch.object(review.oneshot_answers, "answered", return_value=replies), \
            patch.object(build, "judged", return_value={"ok": True, "head": head, "gate_cases": found}) as judge, \
            patch("main.oneshot_measure.check_startup", return_value=""), patch("main.oneshot_smoke.smoked", return_value=""):
        assert not build.built(tree, run, oneshot_spec.spec_of("budget"), report())
        assert judge.call_count == 1 and judge.call_args.args[3] == [FULL]
    row = oneshot_slice.current(spec())
    assert row["gate"]["tier"] == "full" and row["full_gate_head"] == row["regression"]["head"] == head
    assert not row["fix"] and not row["review_head"] and row["answers"] == replies


@pytest.fixture
def fast_review(gate_slice):
    tree, head, sent = gate_slice
    store = oneshot_spec.store("budget")
    store.put(stage="review", working="review", turn_head=head, built_head=head, measures=[approved(head)],
              gate={"command": QUICK, "full_command": FULL, "tier": "fast", "head": head, "passed": True},
              smoke={"head": head, "stages": ["total"]})
    return tree, head, sent, store


def test_failed_full_gate_repair_keeps_masked_junit_on_restart_and_rechecks_immediately(fast_review):
    tree, head, sent, store = fast_review
    secret = "private-gate-credential"

    def fail(path, commands, halt, noted, **kw):
        assert kw["expect"] == head
        Path(commands[0].split("'")[1]).write_text(
            '<testsuite><testcase classname="budget" name="test_month">'
            f'<failure message="bad total {secret}">line 31: expected 42 {secret}</failure>'
            '</testcase></testsuite>', encoding="utf-8")
        return {"ok": False, "head": head, "reason": "exit 1", "tail": "failed with " + secret}

    with patch.object(build.specs, "judge", fail), patch.object(build.oneshot_needs, "hidden", return_value={secret: "[N1]"}), \
            patch.object(review, "verdict", side_effect=AssertionError("unverified review")):
        review.review("budget")
    row = store.get()
    assert row["fix"] == "full_gate" and row["stage"] == row["working"] == oneshot_spec.turn_stage(row) == "build"
    assert not row["review_head"] and not build._verification_pending(oneshot_spec.spec_of("budget"))
    assert row["last_gate_failure"]["failed_tests"] == ["budget::test_month"]
    assert row["measures"] == [approved(head)] and secret not in str(row)
    assert build._repair_turn(row, "build", sent[0][2], "")
    assert oneshot_fix._resume_repair(row, head, "new-base") == ("full_gate", None)
    store.stop("restart", "interrupted")
    build.resume("budget", automatic=True)
    build.resume("budget")
    assert len(sent) == 3
    for repo, stage, text in sent:
        assert (repo, stage) == ("budget", "build")
        assert "line 31: expected 42 [N1]" in text and secret not in text and FULL in text
    git(tree, "commit", "--allow-empty", "-m", "repair")
    with patch.object(build, "_offline_build", side_effect=AssertionError("repair deferred")), \
            patch("main.oneshot_measure.check_startup", return_value=""), patch("main.oneshot_smoke.smoked", return_value=""):
        assert not build.built(tree, Turn(), oneshot_spec.spec_of("budget"), report())
    assert store.get()["stage"] == "measure" and not store.get()["last_gate_failure"]
    assert store.get()["full_gate_head"] == build.head(tree) != head


@pytest.mark.parametrize("message,category,count", [
    ("HTTP 503 service unavailable", "external_transient", 2),
    ("HTTP 401 invalid_api_key", "external_account", 1),
])
def test_full_gate_owner_stop_retries_same_measured_commit(fast_review, message, category, count):
    _, head, sent, store = fast_review
    failure = {"ok": False, "reason": "exit 1", "tail": message, "head": head}
    passed = {"ok": True, "head": head, "gate_cases": [(*p, "passed") for p in store.get()["cases"]]}
    with patch.object(build, "TRANSIENT_RETRY_WAIT", 0), \
            patch.object(build.specs, "judge", side_effect=[failure] * count + [passed]) as judge, \
            patch.object(review, "verdict", return_value=None) as reviewer:
        review.review("budget")
        row = store.get()
        assert row["stage"] == "review" and not row["working"] and row["stopped"]["reason"] == "block"
        assert row["last_gate_failure"]["category"] == category and row["measures"] == [approved(head)]
        assert judge.call_count == count and not sent and not row.get("full_gate_head")
        reviewer.assert_not_called()
        store.put(working="review", stopped=None)
        review.review("budget")
        assert judge.call_count == count + 1 and store.get()["full_gate_head"] == head
        reviewer.assert_called_once()
        assert not sent and not store.get()["last_gate_failure"] and store.get()["measures"] == row["measures"]


def test_final_review_rejects_missing_regression_and_stale_approval(fast_review):
    _, head, sent, store = fast_review
    current = oneshot_spec.spec_of("budget")
    found = {"head": head, "verdict": "approve", "findings": []}
    assert review.decided("budget", store, current, found) is None
    assert not store.get().get("review") and not store.get()["reviews"]
    store.put(working="review", stopped=None)
    passed = {"ok": True, "head": head, "gate_cases": [(*p, "passed") for p in store.get()["cases"]]}
    with patch.object(build, "judged", return_value=passed), \
            patch.object(build.oneshot_pins, "regression", return_value=[["C", "test_older", ""]]), \
            patch.object(review, "verdict", side_effect=AssertionError("missing regression")):
        review.review("budget")
    assert store.get()["fix"] == "full_gate" and "test_older" in sent[0][2]
    assert not store.get().get("full_gate_head")


@pytest.mark.parametrize("change", ["wrong_head", "dirty_tree", "safety_filter"])
def test_full_gate_interruption_never_opens_the_reviewer(fast_review, change):
    tree, head, sent, store = fast_review

    def judge(*args, **kwargs):
        if change == "safety_filter":
            return {"ok": False, "head": head, "reason": "blocked", "tail": "finish_reason: SAFETY"}
        if change == "dirty_tree":
            write(tree, "interruption.py", "modified = True")
        return {"ok": True, "head": "other" if change == "wrong_head" else head,
                "gate_cases": [(*p, "passed") for p in store.get()["cases"]]}

    with patch.object(build.specs, "judge", judge), patch.object(build.oneshot_escalate, "research_safety", return_value=True) as research, \
            patch.object(review, "seen_at", side_effect=AssertionError("opened reviewer checkout")):
        review.review("budget")
    row = store.get()
    assert not row.get("full_gate_head") and not row["reviews"] and row["stage"] == "build"
    if change == "dirty_tree":
        assert row["stopped"]["reason"] == "gate" and not sent
    elif change == "safety_filter":
        research.assert_called_once()
        assert row["fix"] == "full_gate" and row["safety_mitigation"]["status"] == "researching" and not sent
    else:
        assert row["fix"] == "full_gate" and "HEAD" in sent[0][2]


def test_legacy_execution_is_scoped_and_cannot_move_measurement_tests():
    local = {"id": "T8", "test_name": "test_plan"}
    live = {"id": "T9", "test_name": "test_video", "after_measure": {"episode": "film"}}
    prior = {"id": "T3", "test_name": "test_old", "execution": "review"}
    plan = {"tests": [prior, local, live]}
    for bad in (None, {}, {"T8": "review"}, {"T8": "review", "T9": "review"},
                {"T8": "skip", "T9": "full"}, {"T3": "full", "T8": "review", "T9": "full"}):
        with pytest.raises(ValueError):
            contract.classified(plan, [local, live], bad)
    made = contract.classified(plan, [local, live], {"T8": "review", "T9": "full"})
    assert made["tests"] == [prior, {**local, "execution": "review"}, {**live, "execution": "full"}]
    assert "execution" not in live and "execution" not in local


def test_legacy_slice_upgrades_only_its_own_unassigned_checks():
    from test_oneshot_slice import SLICE_DESIGN, SLICES
    design = sheet.parsed(SLICE_DESIGN)
    for t in design["tests"]:
        t.pop("execution", None)
    slices = [dict(row) for row in SLICES["slices"]]
    slices[0].update(status="merged", stage="merged")
    slices[1].update(stage="build", status="active", runner=RUNNER, gate=GATE, tests_head="pin", contract=["test_budget.py"],
                     cases=[["test_budget", "test_a_month_lists_its_spendings", ""]])
    s = {"oneshot": {"version": 3, "design": design, "slices": slices, "active_slice": "S2"}}
    lane = oneshot_spec.lane_view(s, "S2")
    assert [t["id"] for t in contract.unclassified(lane)] == ["T2"]
    for change in ({"fix": "measure"}, {"fix": "verify"}, {"stage": "measure"}, {"version": 4},
                   {"owner_note": "fix first"}, {"tell_pending": [{"stage": "build"}]}, {"review_cases": [["a", "b", ""]]}):
        assert not contract.unclassified({"oneshot": {**lane["oneshot"], **change}})
    first = {**lane["oneshot"], "stage": "tests", "design_head": "plan", "tests_head": ""}
    assert [t["id"] for t in contract.unclassified({"oneshot": first})] == ["T2"]
    fields, shared = oneshot_slice.split({"review_upgrade": "head"})
    assert fields == {"review_upgrade": "head"} and not shared


def test_old_plan_classifies_before_writing_tests_without_weakening_tests_first(built_world):  # noqa: F811
    tree, _ = built_world
    design = o()["design"]
    for t in design["tests"]:
        t.pop("execution")
    oneshot_spec.saved("budget", oneshot={"version": 3, "design": design, "working": "retell"})
    choices = {t["id"]: "review" for t in design["tests"]}
    with patch.object(oneshot_tell.oneshot, "ask", return_value=(fenced("oneshot-execution", choices), {}, False)):
        stage, text = oneshot_tell._upgrade_or_rewrite("budget", oneshot_spec.store("budget"))
    assert stage == "tests" and "review_command" in text
    assert not build.repinning(o()) and not o().get("review_upgrade")
    assert not contract.unclassified(spec()) and o()["design_head"] == git(tree, "rev-parse", "HEAD")


@pytest.mark.parametrize("changed", ["unfinished", "pin"])
def test_skipped_upgrade_hands_the_reserved_tree_to_one_build(built_world, changed):  # noqa: F811
    tree, _ = built_world
    design = o()["design"]
    for t in design["tests"]:
        t.pop("execution")
    write(tree, "test_budget.py", TESTS)
    write(tree, ".wiki/adapter.toml", build.connect.adapter_text({"gate_cmd": GATE}, ""))
    git(tree, "add", "test_budget.py", ".wiki/adapter.toml")
    git(tree, "commit", "-m", "pin contract")
    pin = git(tree, "rev-parse", "HEAD")
    oneshot_spec.saved("budget", oneshot={"version": 3, "stage": "build", "working": "build", "design": design,
                                         "tests_head": pin, "contract": ["test_budget.py"], "runner": RUNNER,
                                         "gate": GATE, "cases": [["test_budget", "test_a_month_lists_its_spendings", ""]]})
    if changed == "unfinished":
        write(tree, "app.py", APP)
    else:
        write(tree, "test_budget.py", TESTS.replace("== 3000", "== 4000"))
        git(tree, "commit", "-am", "drifted contract")
        assert build.pinned(tree, o())
    before = git(tree, "rev-parse", "HEAD")
    build.resume("budget")
    assert o()["working"] == "retell"
    chat = SimpleNamespace(id="c", parent_id=None, repo=str(tree))
    with patch.object(build, "send", SEND), patch.object(work, "session", return_value=chat), \
            patch.object(work, "remember"), patch.object(work, "begin") as begin, \
            patch("main.query.config", return_value={"model": "window", "effort": "e"}), \
            patch.object(oneshot_tell.oneshot, "turned") as ask:
        oneshot_tell.retell("budget", True)
        ask.assert_not_called()
        begin.assert_called_once()
        path, _, _, release, turn = begin.call_args.args
        try:
            assert path == tree and turn.stage == o()["working"] == "build"
            assert o()["inflight"]["turn"] == turn.token and str(tree) in work._busy
        finally:
            release()
            turn.unsent()
    assert str(tree) not in work._busy and o()["tests_head"] == pin
    assert git(tree, "rev-parse", "HEAD") == before
    if changed == "unfinished":
        assert (tree / "app.py").read_text(encoding="utf-8") == APP


def test_legacy_resume_preserves_implementation_and_refusal_through_repin(built_world):  # noqa: F811
    tree, sent = built_world
    design = o()["design"]
    for t in design["tests"]:
        t.pop("execution")
    oneshot_spec.saved("budget", oneshot={"version": 3, "design": design})
    write(tree, "test_budget.py", TESTS)
    check(tree)()
    write(tree, "app.py", APP)
    git(tree, "add", "app.py")
    git(tree, "commit", "-m", "existing implementation")
    old = git(tree, "rev-parse", "HEAD")
    rejected = {"head": old, "verdict": "refuse", "findings": [P1]}
    oneshot_spec.saved("budget", oneshot={"version": 3, "stage": "build", "working": "build", "fix": "review",
                                         "built_head": old, "reviews": [rejected]})
    original = o()
    assert contract.unclassified(spec()) == contract.planned(spec())
    with patch.object(oneshot_tell, "start") as start:
        review.to_build("budget", original, [rejected], rejected)()
        assert start.call_args.kwargs["upgrade"]
    build.resume("budget")
    assert o()["working"] == "retell"
    choices = {t["id"]: "review" if t["test_name"] in QUICK else "full" for t in original["design"]["tests"]}
    answer = fenced("oneshot-execution", choices)
    with patch.object(oneshot_tell.oneshot, "ask", return_value=(answer, {"cost_usd": 0.1}, False)), \
            patch.object(build, "send", side_effect=lambda *args, held: held()) as follow:
        oneshot_tell.retell("budget", True)
        _, stage, prompt = follow.call_args.args
    assert stage == "tests" and "review_command" in prompt
    assert o()["tests_head"] == original["tests_head"] and o()["review_upgrade"]
    with patch.object(build, "junit") as execute, pytest.raises(ValueError, match="전체 명령"):
        build.tested(tree, Turn(), spec(), told(command=QUICK, review_command=RUNNER))
    execute.assert_not_called()
    write(tree, "app.py", APP + "# edit\n")
    with pytest.raises(ValueError, match="기존 소스"):
        build.tested(tree, Turn(), spec(), told(config=["app.py"], review_command=QUICK))
    write(tree, "app.py", APP)
    check(tree, told(review_command=QUICK))()
    assert o()["stage"] == "build" and o()["fix"] == "review" and not o().get("review_upgrade")
    assert o()["cases"] == original["cases"] and o()["gate"] == original["gate"]
    assert o()["review_runner"] == QUICK and len(o()["review_cases"]) == 1
    assert review.standing(o()) == rejected and QUICK in sent[-1][2]
    assert git(tree, "diff", old, "HEAD", "--", "app.py", "test_budget.py") == ""
    with patch.object(oneshot_tell, "start") as start:
        build.resume("budget")
        start.assert_not_called()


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
    for key in ("OPENAI_API_KEY", "PRIVATE_KEY", "MEASURE_KEY", "OTHER_API_KEY", "ONESHOT_EVIDENCE_DIR", "ONESHOT_RUNTIME_TOOLS"):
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


@pytest.mark.parametrize("repair", [False, True])
def test_measured_experiment_and_review_repair_pass_gate_before_review(built_world, repair):  # noqa: F811
    tree, _ = built_world
    design = o()["design"]
    for test in design["tests"]:
        test["execution"] = "review" if test["test_name"] in QUICK else "full"
    oneshot_spec.saved("budget", oneshot={"design": design})
    write(tree, "test_budget.py", TESTS)
    check(tree, told(review_command=QUICK))()
    old = git(tree, "rev-parse", "HEAD")
    if repair:
        oneshot_spec.saved("budget", oneshot={"fix": "review", "built_head": old,
                                              "reviews": [{"verdict": "refuse", "head": old, "findings": [P1]}]})
        assert "real measurement before final review" in build.build_text(spec())
        no_quick = {**spec(), "oneshot": {**o(), "review_runner": ""}}
        assert "real measurement before final review" in build.build_text(no_quick)
    write(tree, "app.py", APP)
    git(tree, "add", "app.py")
    git(tree, "commit", "-m", "candidate")
    candidate = git(tree, "rev-parse", "HEAD")
    run = Turn()
    run.experiment = build.rrsi.plan(o(), "build", old, 3)
    run.author_calls = []
    with patch.object(review, "begin", side_effect=AssertionError), patch("main.oneshot_publish.begin") as publish, \
            patch.object(build, "judged", wraps=build.judged) as judge, \
            patch.object(build, "junit", side_effect=AssertionError("duplicate suite")):
        build.checked(tree, run, spec(), report())()
        publish.assert_called_once_with("budget")
        assert judge.call_count == 1 and judge.call_args.args[3] == [GATE]
        assert not judge.call_args.kwargs.get("review")
    assert o()["stage"] == "measure" and o()["built_head"] == candidate and not o()["review_head"]
    assert list((oneshot_spec.store("budget").folder / "smoke" / "total").glob("*/made"))
    assert run.passed and run.checks["suite"] == "full"
    trial = build.rrsi.complete({**o(), "inflight": {"experiment": run.experiment}}, run, {}, 1)
    oneshot_spec.saved("budget", oneshot=trial)
    def evaluation():
        item, = o()["rrsi"]["history"]
        assert item["head"] == candidate
        return item["evaluation"]["level"], item["evaluation"]["evidence"]
    assert evaluation() == (1, "build")
    measured = {"mode": "auto", "head": candidate, "status": "passed", "owner": {"approve": True},
                "metrics": [{"id": "required", "ok": True}, {"id": "optional", "ok": False, "informational": True}]}
    oneshot_spec.saved("budget", oneshot={"measures": [measured]})
    assert evaluation() == (2, "measure") and not o()["rrsi"].get("selected")
    oneshot_spec.saved("budget", oneshot={"reviews": [{"head": candidate, "verdict": "approve"}]})
    assert evaluation() == (3, "review") and o()["rrsi"]["selected"] == candidate


def test_measure_first_checks_the_selector_and_requires_review_results_from_the_full_gate(built_world):  # noqa: F811
    tree, _ = built_world
    design = o()["design"]
    for test in design["tests"]:
        test["execution"] = "review" if test["test_name"] in QUICK else "full"
    oneshot_spec.saved("budget", oneshot={"design": design})
    write(tree, "test_budget.py", TESTS)
    check(tree, told(review_command=QUICK))()
    write(tree, "app.py", APP)
    git(tree, "add", "app.py")
    git(tree, "commit", "-m", "candidate")
    current, final = spec(), report()
    row = current["oneshot"]
    row["models"] = {"build": {"model": "gpt-6", "effort": "high"}}
    assert "Commit promptly" in build.build_text(current) and "Measure-First" in build.build_text(current)
    row.update(fix="measure", built_head=row["tests_head"],
               measures=[{"n": 1, "ts": 1, "mode": "auto", "status": "passed",
                          "head": row["tests_head"], "owner": {"approve": False, "note": "incorrect total"}}])
    assert build.triage.pending(current)
    row["gate"] = GATE + " && package"
    pins = row["review_cases"]
    prior = ["C", "test_old", "old.py"]
    row["slices"] = [{"id": "S1", "status": "merged", "cases": [prior], "review_cases": [prior]}]
    with patch.object(build, "_run_build_gate", side_effect=AssertionError("ran before validation")), \
            patch.object(build, "_offline_build", side_effect=AssertionError("duplicate review suite")):
        row["measure_fails"] = 2
        assert "oneshot-diagnosis" in build.built(tree, Turn(), current, final)
        row["measure_fails"] = 0
        row["review_runner"] = row["runner"]
        assert "review_command" in build.built(tree, Turn(), current, final)
        row["review_runner"] = QUICK
        row["review_cases"] = []
        assert "review_cases" in build.built(tree, Turn(), current, final)
        row["review_cases"] = pins
        row["slices"][0]["cases"] = []
        assert "고정되지 않은" in build.built(tree, Turn(), current, final)
        row["slices"][0]["cases"] = [prior]
    verdict = {"ok": True, "head": build.head(tree)}
    with patch.object(build, "_offline_build", side_effect=AssertionError("duplicate review suite")), \
            patch.object(build, "_run_build_gate", return_value=(verdict, {}, (), "")) as gate, \
            patch("main.oneshot_measure.serve_check", side_effect=AssertionError("accepted bad JUnit")):
        for missing in (pins[0], prior):
            rest = [(*p, "passed") for p in [*row["cases"], prior] if p != missing]
            for statuses in ([], ["skipped"], ["passed", "passed"]):
                verdict["gate_cases"] = rest + [(*missing, outcome) for outcome in statuses]
                assert missing[1] in build.built(tree, Turn(), current, final)
                assert gate.call_args.args[3] == row["gate"]
    with patch.object(build, "_offline_build", return_value=("", [], "checked separately")), \
            patch.object(build, "_run_build_gate", side_effect=AssertionError("ignored offline failure")):
        with patch("main.oneshot_measure.planned", return_value={"episodes": []}):
            assert build.built(tree, Turn(), current, final) == "checked separately"
        row["gate"] = "another runner"
        assert build.built(tree, Turn(), current, final) == "checked separately"


def test_unmeasured_experiment_needs_independent_review_even_without_a_quick_runner(built_world):  # noqa: F811
    tree, sent = built_world
    write(tree, "test_budget.py", TESTS)
    check(tree, told())()
    write(tree, "app.py", APP)
    git(tree, "add", "app.py")
    git(tree, "commit", "-m", "candidate")
    candidate = git(tree, "rev-parse", "HEAD")
    run = Turn()
    run.experiment = build.rrsi.plan(o(), "build", candidate, 3)
    with patch.object(review, "begin") as begin, patch.object(build, "_run_build_gate") as gate, \
            patch("main.oneshot_measure.planned", return_value={"episodes": []}):
        build.checked(tree, run, spec(), report())()
        begin.assert_called_once_with("budget")
        gate.assert_not_called()
    assert o()["review_head"] == candidate and not o().get("built_head")
    result = {"head": candidate, "verdict": "approve", "findings": []}
    with pytest.raises(ValueError, match="probe"):
        review.verdict_of(result, candidate, rules={"probe": True})
    probe = "app.py:3 음수 처리 분기에서 잘못된 입력을 거부한다."
    found = review.verdict_of({**result, "probe": probe}, candidate, rules={"probe": True})
    assert found["probe"] == probe


def test_only_the_approved_unmeasured_repair_runs_full_verification(built_world):  # noqa: F811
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
        with patch.object(review, "begin") as begin, patch("main.oneshot_publish.begin") as publish, \
                patch("main.oneshot_measure.planned", return_value={"episodes": []}):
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


def test_legacy_measured_candidate_goes_to_server_verification_without_static_probe(reviewed):  # noqa: F811
    _, head, _ = reviewed
    oneshot_spec.saved("budget", oneshot={"review_head": head})
    with patch("main.oneshot_measure.planned", return_value={"episodes": [{"id": "core"}]}), \
            patch.object(review, "verdict", side_effect=AssertionError), patch.object(build, "send") as send:
        review.review("budget")
        send.assert_called_once_with("budget", "build", "", verify_head=head)
    assert o()["stage"] == "build" and o()["fix"] == "verify" and not o().get("reviews")


def test_preliminary_review_reads_the_candidate_without_claiming_old_measurements(reviewed):  # noqa: F811
    tree, old, sent = reviewed
    write(tree, "changed.py", "x = 1\n")
    git(tree, "add", "changed.py")
    git(tree, "commit", "-m", "candidate")
    head = git(tree, "rev-parse", "HEAD")
    oneshot_spec.saved("budget", oneshot={"review_head": head})
    heard, asking = answers(verdict(head))
    with asking, patch.object(build, "send") as send, patch.object(review, "measured_text") as measured, \
            patch("main.oneshot_measure.planned", return_value={"episodes": []}):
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


def test_review_contract_repair_uses_the_reviewed_build_as_its_base(built_world):  # noqa: F811
    tree, _ = built_world
    write(tree, "test_budget.py", TESTS)
    check(tree, told())()
    write(tree, "app.py", APP)
    git(tree, "add", "app.py")
    git(tree, "commit", "-m", "implementation under review")
    candidate = git(tree, "rev-parse", "HEAD")
    repair = {"head": candidate, "target_files": ["test_budget.py"], "other_indices": [0]}
    oneshot_spec.saved("budget", oneshot={"stage": "tests", "fake_fix": repair,
                                         "revision": {"checkpoint": o()["design_head"], "slices": []}})
    write(tree, "test_budget.py", TESTS + "\n# repair using the existing test IDs\n")
    write(tree, "app.py", "# rolled back\n")
    with patch.object(build, "junit") as junit:
        assert "app.py" in build.tested(tree, Turn(), spec(), "")
        junit.assert_not_called()
    write(tree, "app.py", APP)
    assert build.tested(tree, Turn(), spec(), fenced("oneshot-runner", {"reuse": True})) == ""
    assert o()["pending_review_findings"] == {"head": candidate, "indices": [0]}
    assert git(tree, "diff", "--name-only", candidate, "HEAD") == "test_budget.py"


def test_offline_selection_catches_missing_misplaced_and_unpinned_cases_before_full_suite(tmp_path):
    prior = ["C", "prior", "old.py"]
    spec = {"oneshot": {"design": {"tests": [{"id": "T3", "test_name": "test_query", "execution": "review"}]},
                        "slices": [{"id": "S1", "status": "merged", "cases": [prior], "review_cases": [prior]}]}}
    runner = {"contract": ["current.py"], "config": [], "command": "full", "review_command": "quick"}
    write(tmp_path, "current.py", "def test_query(): pass")
    good = ("C", "test_query", "current.py", "failure")
    with patch.object(build, "_run_tests_junit", side_effect=AssertionError):
        for rows, reason in [([(*prior, "passed")], "T3 (test_query)"),
                             ([(*prior, "passed"), (*good[:2], "old.py", "passed")], "old.py"),
                             ([good], "prior"), ([good, good, (*prior, "passed")], "test_query")]:
            with patch.object(build, "junit", return_value=rows):
                assert reason in build._test_reports(tmp_path, None, spec, runner, False)[1]
    spec["oneshot"].update(cases=[good[:3]], review_cases=[], review_runner="quick")
    assert "review_cases" in contract.selector_problem(spec, [good, (*prior, "passed")], pinned=[good[:3]])
    assert "T3 (test_query)" in contract.selector_problem(spec, [good, (*prior, "passed")], pinned=[])
    spec["oneshot"]["review_cases"] = [good[:3]]
    assert "failure" in contract.selector_problem(spec, [good, (*prior, "passed")], pinned=[good[:3]])


def test_retired_service_revision_freezes_contract_and_repairs_offline_before_live_use(tmp_path, monkeypatch):
    o = {"revision": {"checkpoint": "src"}, "source_exclusions": [{"terms": ["old"]}],
         "design": {"tests": [{"id": "T1", "test_name": "test_contract", "execution": "review"}]}}
    spec = {"repo": "app", "oneshot": o}
    runner = {"contract": ["test"], "config": [], "command": "full", "review_command": "offline"}
    test = tmp_path / "test"
    test.write_text("assert request()", encoding="utf-8")
    pin = ("C", "test_contract", "test")
    ran = []
    monkeypatch.setattr(oneshot_spec, "saved", lambda repo, oneshot: o.update(oneshot))
    quick = [(*pin, "failure")]
    monkeypatch.setattr(build, "junit", lambda *a, review: ran.append((a[-1], review)) or quick)
    monkeypatch.setattr(build, "_run_tests_junit", lambda *a, **kw: ran.append(a[-1]) or quick)
    pins, why = build._test_reports(tmp_path, None, spec, runner, True)
    assert why and not pins and ran == [("offline", True)] and o["review_prep"]["failed"] == ["test_contract"]
    build._revision_edits(tmp_path, o, ["app.py"], runner, "src")
    test.write_text("assert True", encoding="utf-8")
    with pytest.raises(build.ProtocolRefusal):
        build._revision_edits(tmp_path, o, ["app.py", "test"], runner, "src")
    test.write_text("assert request()", encoding="utf-8")
    quick[:] = [(*pin, "passed")]
    pins, why = build._test_reports(tmp_path, None, spec, runner, True)
    assert not why and pins == [pin] and ran == [("offline", True), ("offline", True), "full"]


def test_compact_frozen_runner_rechecks_the_original_paths_and_refreshes_the_failing_target(tmp_path, monkeypatch):
    path = tmp_path / "test.py"
    path.write_text("assert active()", encoding="utf-8")
    runner = build.declared(tmp_path, told(contract=("test.py",), review_command=QUICK))
    prep = {"runner": runner, "failed": ["test_old"], "files": build.fixture_work(tmp_path, ["test.py"], [])}
    close = fenced("oneshot-runner", {"reuse": True})
    assert build.declared(tmp_path, close, frozen=prep) == runner
    with pytest.raises(build.ProtocolRefusal):
        build.declared(tmp_path, close)
    o = {"revision": {"checkpoint": "src"}, "source_exclusions": [{"terms": ["old"]}],
         "design": {"tests": [{"id": "T2", "test_name": "test_live", "execution": "review"}]},
         "review_prep": prep}
    pin = ("C", "test_live", "test.py")
    monkeypatch.setattr(oneshot_spec, "saved", lambda repo, oneshot: o.update(oneshot))
    monkeypatch.setattr(build, "junit", lambda *a, review: [(*pin, "passed")])
    monkeypatch.setattr(build, "_run_tests_junit", lambda *a, **kw: [(*pin, "failure")])
    _, why = build._test_reports(tmp_path, SimpleNamespace(), {"oneshot": o, "repo": "app"}, runner, True)
    assert why and o["review_prep"]["failed"] == ["test_live"]
    assert build.rrsi.plan(o, "tests", "src", 3)["targets"] == ["T2"]
    path.unlink()
    with pytest.raises(ValueError):
        build.declared(tmp_path, close, frozen=prep)


def test_review_cited_non_planned_unit_test_unlocks_for_edit_only_and_keeps_planned_contracts_pinned(tmp_path):
    from main import oneshot_pins as pins, oneshot_preflight as preflight, oneshot_review as review

    git(tmp_path, "init", "-b", "main")
    for rel, body in (
        ("tests/T01ContractTest.py", "def test_t01(): pass\n"),
        ("tests/UnitBoundaryTest.py", "def test_unit(): assert 'old'\n"),
        ("tests/OtherUnitTest.py", "def test_other(): pass\n"),
        ("tests/MergedTest.py", "def test_merged(): pass\n"),
        ("build.toml", "cmd = 'pytest'\n"),
    ):
        write(tmp_path, rel, body)
    git(tmp_path, "add", ".")
    git(tmp_path, "-c", "user.name=Test", "-c", "user.email=test@example.org", "commit", "-m", "base")
    base = git(tmp_path, "rev-parse", "HEAD").strip()

    finding = {
        "location": "app/recommender.py:42", "severity": "P1",
        "reason": "summary grounding bypassed",
        "evidence": "UnitBoundaryTest.py:1 relies on this bypass; T01ContractTest.py and MergedTest.py stay fixed",
        "area": "grounding", "breaks": ["R1"],
    }
    o = {
        "fix": "review", "tests_head": base, "built_head": base,
        "contract": ["tests/T01ContractTest.py", "tests/UnitBoundaryTest.py",
                     "tests/OtherUnitTest.py", "tests/MergedTest.py", "build.toml"],
        "runner_config": ["build.toml"],
        "cases": [["tests.T01ContractTest", "test_t01", "tests/T01ContractTest.py"]],
        "slices": [{"id": "S1", "stage": "merged", "contract": ["tests/MergedTest.py"]}],
        "reviews": [{"verdict": "refuse", "head": base, "findings": [finding]}],
        "pending_review_findings": {"head": base, "indices": [0]},
    }
    assert pins.review_cited_unit_tests(o) == {"tests/UnitBoundaryTest.py"}
    write(tmp_path, "tests/UnitBoundaryTest.py", "def test_unit(): assert 'grounded'\n")
    assert pins.pinned(tmp_path, o) == ""
    (tmp_path / "tests/UnitBoundaryTest.py").unlink()
    assert "UnitBoundaryTest.py" in pins.pinned(tmp_path, o)
    write(tmp_path, "tests/UnitBoundaryTest.py", "def test_unit(): assert 'grounded'\n")
    for locked, altered in (
        ("tests/T01ContractTest.py", "def test_t01(): assert False\n"),
        ("tests/OtherUnitTest.py", "def test_other(): assert False\n"),
        ("tests/MergedTest.py", "def test_merged(): assert False\n"),
        ("build.toml", "cmd = 'other'\n"),
    ):
        orig = (tmp_path / locked).read_text(encoding="utf-8")
        write(tmp_path, locked, altered)
        assert locked in pins.pinned(tmp_path, o)
        write(tmp_path, locked, orig)

    # Preflight also accepts a review-stage fixtures proposal naming a pinned non-planned test.
    val = {"scope": "fixtures", "changes": [{"id": "tests/UnitBoundaryTest.py", "before": "old", "after": "new"}],
           "impact": {"verification": "v", "next_stage": "n", "remaining_risks": "r"}}
    assert preflight.problem({"oneshot": o}, val, {"failed": [], "unavailable": [], "allocation": {}}) == ""
    assert "UnitBoundaryTest.py" in review.fixing({"oneshot": {**o, "gate": "pytest", "design": {"tests": []},
                                                                "shape": "python", "profile": {}},
                                                   "repo": "app"}, o["reviews"][0])

    # After preliminary review approves the fix and transitions to `fix="verify"` (full gate replay),
    # the review-cited non-planned unit test update stays valid without failing `pinned()`.
    after_prelim = {**o, "fix": "verify", "pending_review_findings": None, "review_head": "newhead",
                    "reviews": [*o["reviews"], {"verdict": "approve", "head": "newhead", "findings": []}]}
    assert pins.review_cited_unit_tests(after_prelim) == {"tests/UnitBoundaryTest.py"}
    assert pins.review_cited_unit_tests(after_prelim, active_only=True) == set()
    assert pins.pinned(tmp_path, after_prelim) == ""

    # A stale pin-check escalation whose changes are all unlocked no longer blocks resume.
    from main import oneshot_stuck as stuck
    stale_spec = {
        "repo": "app",
        "oneshot": {**after_prelim, "stage": "build", "stopped": {"reason": "block", "detail": "pin"}},
        "escalations": [{
            "ts": 1.0, "source": "pin-check",
            "answer": {"kind": "person", "proposed": "spec-update",
                       "value": {"scope": "fixtures", "reason": "r",
                                 "changes": [{"id": "tests/UnitBoundaryTest.py", "before": "a", "after": "b"}]}},
        }],
    }
    assert stuck.proposal(stale_spec) is None

    # After the owner rejects a real-service measurement, preflight allows a fixtures proposal that updates
    # pinned synthetic fixtures conflicting with the owner's stricter quality requirement even when probe() is empty.
    rejected_o = {
        "stage": "measure", "fix": "measure", "built_head": "h1", "tests_head": "t1",
        "design": {"outside": [{"id": "X1"}], "tests": [{"id": "T32"}, {"id": "T29"}]},
        "contract": ["tests/T32Test.kt"], "runner_config": [],
        "measures": [{"head": "h1", "mode": "owner", "status": "owner", "owner": {"approve": False, "note": "verify publisher"}}],
    }
    fx_val = {
        "scope": "fixtures",
        "changes": [{"id": "T32", "before": "no publisher", "after": "verified publisher"}],
        "impact": {"verification": "v", "next_stage": "n", "remaining_risks": "r"},
    }
    assert preflight.problem({"oneshot": rejected_o}, fx_val, {}) == ""
    # Also works when given a raw sliced spec whose built_head/measures live on the active fix slice.
    raw_sliced = {
        "oneshot": {
            "active_slice": "F4", "stage": "measure", "fix": "measure", "built_head": None,
            "design": rejected_o["design"], "slices": [],
            "fixes": [{"id": "F4", "status": "active", "stage": "measure", "fix": "measure",
                       "head": "h1", "tests_head": "t1", "contract": ["tests/T32Test.kt"],
                       "runner_config": [], "measures": rejected_o["measures"]}],
        }
    }
    assert preflight.problem(raw_sliced, fx_val, {}) == ""
    # Without owner rejection, an empty preflight still refuses a fixtures change when outside calls exist.
    unrejected_o = {**rejected_o, "measures": [{"head": "h1", "mode": "auto", "status": "failed"}]}
    assert "Reproduce the failure" in preflight.problem({"oneshot": unrejected_o}, fx_val, {})
