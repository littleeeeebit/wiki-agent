"""Episode pin selection through the real JUnit gate, with only the external commands stubbed."""

import json
import os
import re
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from xml.etree import ElementTree as ET

import pytest

from main import oneshot_build as build, oneshot_contract as contract
from oneshot_fixtures import git
from test_main import no_machine_settings  # noqa: F401
from test_oneshot_build import told

FULL = "python suite.py {report}"
JVM = ("pkg.Checks", "measure", "core/src/jvmTest/kotlin/pkg/Checks.kt")
ROOT = ("Root", "verify", "src/test/java/Root.java")
PY = ("tests.test_mod.Checks", "test_live", "tests/test_mod.py")
PYTEST = "python -m pytest tests -q -o junit_family=xunit1 --junitxml={report}"
OUTPUT = "core/build/test-results/jvmTest/TEST-pkg.Checks.xml"


def xml(pin, outcome=None, *, native=False, failure_type="", detail=""):
    cls, method, file = pin
    suite = ET.Element("testsuite")
    case = ET.SubElement(suite, "testcase", classname=cls, name=method)
    if not native:
        case.set("file", file)
    if outcome:
        ET.SubElement(case, outcome, {"type": failure_type} if failure_type else {}).text = detail
    return ET.tostring(suite, encoding="unicode")


def write(file, data=""):
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(data, encoding="utf-8")


@pytest.fixture
def episode(tmp_path, monkeypatch):
    monkeypatch.setattr(build.oneshot_spec, "store", lambda _: SimpleNamespace(folder=tmp_path / "run"))
    monkeypatch.setattr(build.measure_plan, "gate_adapter_env", lambda _: {})
    monkeypatch.setattr(build.oneshot_needs, "hidden", lambda *_: {})
    calls = []

    def run(pins, *responses, runner=FULL, **config):
        calls.clear()
        for _, _, file in pins:
            write(tmp_path / file)
        raw = json.dumps(pins, ensure_ascii=False)
        evidence = {"ONESHOT_CONTRACT_PINS": raw, "ONESHOT_EVIDENCE_DIR": str(tmp_path / "evidence")}

        def gate(command, path, halt, *, env, **kwargs):
            assert env["ONESHOT_CONTRACT_PINS"] == raw
            assert env["ONESHOT_EVIDENCE_DIR"] == evidence["ONESHOT_EVIDENCE_DIR"]
            reports, code, message = responses[len(calls)]
            calls.append(command)
            if isinstance(reports, str):
                write(Path(re.search(r"'([^']+\.xml)'", command)[1]), reports)
            else:
                for output, data in reports.items():
                    write(path / output, data)
            return code, message, ""

        monkeypatch.setattr(build.specs, "gate", gate)
        spec = {"repo": "test", "oneshot": {"runner": runner, **config}}
        return build.junit(tmp_path, SimpleNamespace(halt=threading.Event()), spec, runner, evidence, env_override={})

    run.calls = calls
    return run


@pytest.fixture
def gradle(tmp_path):
    write(tmp_path / "build.gradle.kts")
    write(tmp_path / "gradlew")
    return tmp_path


@pytest.fixture
def pinning(tmp_path, monkeypatch):
    monkeypatch.setattr(build.oneshot_spec, "store", lambda _: SimpleNamespace(folder=tmp_path / "run"))
    monkeypatch.setattr(build.measure_plan, "gate_adapter_env", lambda _: {})
    monkeypatch.setattr(build.oneshot_needs, "hidden", lambda *_: {})
    monkeypatch.setattr(build, "_tests_gate_env", lambda path, spec, *, full=False: os.environ)
    prior = {"id": "S1", "status": "merged", "runner": FULL, "review_runner": "", "gate": "full"}
    active = {"id": "S2", "status": "active", "tests": ["T2"]}
    state = {"active_slice": "S2", "slices": [prior, active], "stage": "tests",
             "design": {"tests": [{"id": "T2", "test_name": JVM[1], "execution": "full"}]}}
    runner = {"command": FULL, "review_command": prior["review_runner"], "root": "", "contract": [JVM[2]], "config": []}
    run = SimpleNamespace(halt=threading.Event())
    write(tmp_path / JVM[2])

    def check(moved=None, again=False, base=""):
        return build._test_reports(tmp_path, run, {"repo": "test", "oneshot": state}, runner, again,
                                   moved=runner["contract"] if moved is None else moved, base=base)

    return SimpleNamespace(check=check, state=state, prior=prior, runner=runner, run=run)


def test_pin_runs_changed_classes_only_without_caching_a_full_gate(gradle, pinning, monkeypatch):
    other = ("pkg.NextTest", "verify", "core/src/jvmTest/kotlin/pkg/NextTest.kt")
    write(gradle / other[2])
    pinning.runner["contract"].extend([other[2], ROOT[2]])
    pinning.state["design"]["tests"].append({"id": "T3", "test_name": other[1], "execution": "full"})
    pinning.state["slices"][1]["tests"].append("T3")
    calls = []

    def gate(command, path, *args, **kwargs):
        calls.append(command)
        for pin in (JVM, other):
            write(path / OUTPUT.replace(JVM[0], pin[0]), xml(pin, "failure", native=True))
        return 1, "tests failed", ""

    monkeypatch.setattr(build.specs, "gate", gate)
    monkeypatch.setattr(build, "_remember_full_junit", lambda *_: pytest.fail("not a full report"))
    assert pinning.check([JVM[2], other[2], "tests/index.json"]) == ([JVM, other], "")
    assert calls == ["./gradlew :core:jvmTest --tests '*.Checks' --tests '*.NextTest' --rerun-tasks"]
    assert pinning.run.checks["suite"] == "targeted"
    assert pinning.run.failed_cases == [JVM[1], other[1]]


@pytest.mark.parametrize("reason", [
    "first", "runner", "review_runner", "runner_root", "repin", "review_upgrade", "fixture_from", "revision",
    "config", "source", "unchanged", "unsupported", "missing", "compile", "stale", "runtime",
])
def test_pinning_falls_back_to_both_commands(gradle, pinning, monkeypatch, reason):
    setup, moved = pinning, [JVM[2]]
    setup.state["design"]["tests"][0]["execution"] = "review"
    setup.runner["review_command"] = setup.prior["review_runner"] = "quick {report}"
    if reason == "first":
        setup.prior["status"] = "queued"
    elif reason == "repin":
        setup.state["tests_head"] = "old"
    elif reason in ("runner", "review_runner", "runner_root"):
        setup.prior[reason] = "other"
    elif reason in ("review_upgrade", "fixture_from", "revision"):
        setup.state[reason] = "old"
    elif reason == "config":
        setup.runner["config"] = ["build.gradle.kts"]
        moved += setup.runner["config"]
    elif reason == "source":
        moved.append("core/src/main/kotlin/Source.kt")
    elif reason == "unchanged":
        moved = []
    elif reason == "unsupported":
        (gradle / "build.gradle.kts").unlink()
    elif reason == "stale":
        write(gradle / OUTPUT, xml(JVM, "failure"))
    calls = []
    rows = [(*JVM, "failure")]

    def gate(command, path, *args, **kwargs):
        calls.append("target")
        if reason == "missing":
            write(path / OUTPUT, xml((JVM[0], "other", JVM[2]), "failure"))
        elif reason == "runtime":
            write(path / OUTPUT, xml(JVM, "error"))
        return 1, "Compilation failed" if reason == "compile" else "", ""

    monkeypatch.setattr(build.specs, "gate", gate)
    monkeypatch.setattr(build, "_offline_tests", lambda *a: (calls.append("offline") or rows, ""))
    monkeypatch.setattr(build, "_run_tests_junit", lambda *a, **kw: calls.append("full") or rows)
    assert setup.check(moved, again=reason == "repin") == ([JVM], "")
    attempted = reason in ("missing", "compile", "stale", "runtime")
    assert calls == (["target"] if attempted else []) + ["offline", "full"]


@pytest.fixture
def selector(gradle, pinning, monkeypatch):
    old = ["Earlier", "earlier", "old.kt"]
    pinning.prior.update(cases=[old, list(ROOT)], review_cases=[old])
    pinning.runner["review_command"] = pinning.prior["review_runner"] = "quick {report}"
    pinning.quick = [xml(old)]
    pinning.current = xml(JVM, "failure")
    pinning.calls = []
    pinning.test = pinning.state["design"]["tests"][0]
    monkeypatch.setattr(build, "review_env", lambda *_: {})

    def gate(command, path, *a, **kw):
        if command.startswith("./gradlew"):
            pinning.calls.append("target")
            write(path / OUTPUT, pinning.current)
        else:
            offline = command.startswith("quick ")
            pinning.calls.append("offline" if offline else "full")
            reports = pinning.quick if offline else [xml(old), pinning.current]
            write(Path(re.search(r"'([^']+\.xml)'", command)[1]), "<testsuites>" + "".join(reports) + "</testsuites>")
            if all("<failure" not in report and "<error" not in report for report in reports):
                return 0, "", ""
        return 1, "", ""

    monkeypatch.setattr(build.specs, "gate", gate)
    return pinning


def manifest_check(path, setup, content, name="selectors.list", *, bad_base=False):
    git(path, "init", "-q")
    write(path / name, "earlier\n")
    git(path, "add", name)
    base = git(path, "write-tree")
    setup.runner["config"] = setup.prior["runner_config"] = [name]
    write(path / name, content)
    return setup.check([name, JVM[2]], base="missing-revision" if bad_base else base)


@pytest.mark.parametrize("execution", ["full", "review"])
@pytest.mark.parametrize("suffix,entry", [("txt", JVM[2]), ("list", "pkg.Checks"), ("md", "- measure()"),
                                         ("csv", "selected,measure"), ("tsv", "Checks\tnew")])
def test_additive_manifest_verifies_review_without_full_suite(gradle, selector, execution, suffix, entry):
    selector.test["execution"] = execution
    if execution == "review":
        selector.quick.append(selector.current)
    assert manifest_check(gradle, selector, f"earlier\n\n{entry}\n", "selectors." + suffix) == ([JVM], "")
    assert selector.calls == ["target", "offline"]


def test_manifest_with_no_review_command_only_runs_the_changed_files(gradle, selector):
    selector.runner["review_command"] = selector.prior["review_runner"] = ""
    selector.prior["review_cases"] = []
    assert manifest_check(gradle, selector, "earlier\nmeasure\n") == ([JVM], "")
    assert selector.calls == ["target"]


@pytest.mark.parametrize("content", ["measure\n", "", "earlier\n\n", "earlier\nmeasure\nother\n",
                                      "earlier\nmeasure_other\n", "earlier\nmeasure\x00\n"])
def test_non_additive_or_unrelated_manifest_uses_both_original_commands(gradle, selector, content):
    assert manifest_check(gradle, selector, content) == ([JVM], "")
    assert selector.calls == ["offline", "full"]


@pytest.mark.parametrize("name", ["selector.py", "build.gradle.kts", "selectors.list"])
def test_scripts_and_unreadable_manifest_diff_use_full_runner(gradle, selector, name):
    assert manifest_check(gradle, selector, "earlier\nmeasure\n", name, bad_base=name.endswith(".list")) == ([JVM], "")
    assert selector.calls == ["offline", "full"]


@pytest.mark.parametrize("problem,reason", [
    ("new_full", "전체 전용"), ("merged_full", "전체 전용"), ("missing", "T2"),
    ("wrong_outcome", "결과가 다르다"), ("prior_red", "earlier"), ("prior_missing", "earlier"),
    ("prior_duplicate", "earlier"), ("duplicate", "measure"),
])
def test_manifest_refuses_an_unsound_review_selector(gradle, selector, problem, reason):
    if problem in ("missing", "wrong_outcome", "duplicate"):
        selector.test["execution"] = "review"
    if problem == "new_full":
        selector.quick.append(selector.current)
    elif problem == "merged_full":
        selector.quick.append(xml(ROOT))
    elif problem == "wrong_outcome":
        selector.quick.append(xml(JVM))
    elif problem == "prior_red":
        selector.quick = [xml(selector.prior["review_cases"][0], "failure")]
    elif problem == "prior_missing":
        selector.quick.clear()
    elif problem == "prior_duplicate":
        selector.quick *= 2
    elif problem == "duplicate":
        selector.quick.extend([selector.current] * 2)
    pins, why = manifest_check(gradle, selector, "earlier\nmeasure\n")
    assert not pins and reason in why
    assert selector.calls == ["target", "offline"]


@pytest.mark.parametrize("targeted", [True, False])
@pytest.mark.parametrize("offline", ["passed", "failed", "shared_failure"])
def test_review_refusal_preserves_masked_failures_from_both_reports(selector, monkeypatch, targeted, offline):
    monkeypatch.setattr(build.oneshot_needs, "hidden", lambda *_: {"secret-value": "[hidden]"})
    selector.test["execution"] = "review"
    selector.current = xml(JVM, "failure", detail="AssertionFailedError at Checks.kt:42 secret-value")
    expected = ["AssertionFailedError at Checks.kt:42 [hidden]"]
    if offline != "passed":
        selector.quick[0] = xml(selector.prior["review_cases"][0], "failure", detail="Earlier check failed")
        expected.insert(0, "Earlier check failed")
    selector.quick.append(selector.current if offline == "shared_failure" else xml(JVM))

    pins, why = selector.check(moved=None if targeted else [])
    assert selector.calls == (["target", "offline"] if targeted else ["offline", "full"])
    assert not pins and why.startswith("리뷰용 계약 검사 실패 — ")
    assert [f["detail"] for f in selector.run.test_failures] == expected
    assert "secret-value" not in why and all(why.count(detail) == 1 for detail in expected)


@pytest.mark.parametrize("execution", ["full", "review"])
def test_unchanged_selector_only_rechecks_new_review_cases(selector, execution):
    selector.test["execution"] = execution
    if execution == "review":
        selector.quick.append(selector.current)
    assert selector.check() == ([JVM], "")
    assert selector.calls == (["target", "offline"] if execution == "review" else ["target"])


def test_rejects_missing_parameter_cases_even_if_one_instance_was_reviewed(selector):
    selector.test["execution"] = "review"
    first, second = [(JVM[0], f"{JVM[1]}[{i}]", JVM[2]) for i in (1, 2)]
    selector.current = "<testsuites>" + xml(first, "failure") + xml(second, "failure") + "</testsuites>"
    selector.quick.append(xml(first, "failure"))
    pins, why = selector.check()
    assert not pins and second[1] in why
    assert selector.calls == ["target", "offline"]


def test_rejects_passing_review_test_before_offline_rerun(selector):
    selector.test["execution"] = "review"
    selector.current = xml(JVM)
    assert "통과하는" in selector.check()[1]
    assert selector.calls == ["target"]


def test_pin_real_pytest_rejects_a_passing_test_before_build(tmp_path, pinning):
    command = f'"{sys.executable}" -m pytest tests -q -o junit_family=xunit1 --junitxml={{report}}'
    pinning.runner.update(command=command, contract=[PY[2]])
    pinning.prior["runner"] = command
    pinning.state["design"]["tests"][0]["test_name"] = PY[1]
    write(tmp_path / "tests/test_ignored.py", "raise AssertionError('unexpected full suite')")
    write(tmp_path / PY[2], "def test_live(): assert False")
    pins, why = pinning.check()
    assert not why and len(pins) == 1 and pins[0][1] == PY[1]
    assert build.source(tmp_path, pins[0][2], "") == PY[2]
    write(tmp_path / PY[2], "def test_live(): pass")
    assert "통과하는" in pinning.check()[1]
    # A restored base can already contain the implementation without being a repin.
    pinning.state["rescue"] = {"core": "S1"}
    assert pinning.check(again=True) == (pins, "")
    assert not list((tmp_path / "run" / "junit").glob("*.xml"))


@pytest.mark.parametrize("command,file,expected", [
    ("vitest run --reporter=junit --outputFile={report}", "src/a.test.ts", "'src/a.test.ts'"),
    ("npx jest --reporters=jest-junit --outputFile={report}", "a.test.js", "--runTestsByPath 'a.test.js'"),
    ("go test ./... && convert {report}", "pkg/a_test.go", "-count=1 -run '^(measure)$' './pkg'"),
    ("cargo test -- --report={report}", "tests/live.rs", "--test 'live' -- --report="),
])
def test_pin_direct_runner_uses_files_or_planned_names(tmp_path, pinning, monkeypatch, command, file, expected):
    pin = ("Checks", JVM[1], file)
    write(tmp_path / file)
    pinning.runner.update(command=command, contract=[file])
    pinning.prior["runner"] = command

    def gate(selected, *args, **kwargs):
        assert expected in selected and "./..." not in selected
        write(Path(re.search(r"'([^']+\.xml)'", selected)[1]), xml(pin, "failure"))
        return 1, "", ""

    monkeypatch.setattr(build.specs, "gate", gate)
    assert pinning.check() == ([pin], "")


@pytest.mark.parametrize("suffix", ["()", "()[jvm]", "()[linux-x64.2]"])
@pytest.mark.parametrize("prior_name", ["previous", "previous()", "previous()[jvm]", None])
def test_gradle_file_pins_follow_the_merged_naming_convention(gradle, pinning, monkeypatch, suffix, prior_name):
    if prior_name:
        pinning.prior["cases"] = [["Old", prior_name, "old.kt"]]
    raw = (JVM[0], JVM[1] + suffix, JVM[2])
    calls = []

    def gate(command, path, *a, **kw):
        calls.append("target")
        write(path / OUTPUT, xml(raw, "failure", native=True))
        return 1, "", ""

    monkeypatch.setattr(build.specs, "gate", gate)
    monkeypatch.setattr(build, "_run_tests_junit", lambda *a, **kw: calls.append("full") or [(*JVM, "failure")])
    assert pinning.check() == ([JVM], "")
    assert calls == (["target"] if prior_name == "previous" else ["target", "full"])
    pinning.state["design"]["tests"][0]["test_name"] = raw[1]
    calls.clear()
    assert pinning.check() == ([raw], "")
    assert calls == ["target"]


@pytest.mark.parametrize("suffix", ["()", "()[jvm]", "()[linux-x64.2]"])
@pytest.mark.parametrize("keep", [False, True])
def test_gradle_episode_respects_the_exact_pinned_method(gradle, episode, suffix, keep):
    raw = (JVM[0], JVM[1] + suffix, JVM[2])
    expected = raw if keep else JVM
    rows = episode([expected], ({OUTPUT: xml(raw, native=True)}, 0, ""))
    assert rows == [(*expected, "passed")]
    assert len(episode.calls) == 1 and "'pkg.Checks.measure'" in episode.calls[0]


def test_non_gradle_report_keeps_parentheses(episode):
    raw = (PY[0], PY[1] + "()", PY[2])
    rows = episode([PY], (xml(raw), 0, ""), (xml(PY), 0, ""), runner=PYTEST)
    assert rows == [(*PY, "passed")] and len(episode.calls) == 2


@pytest.mark.parametrize("kind", ["java.lang.IllegalStateException", "kotlin.NotImplementedError",
                                  "NoSuchElementException", "UnsupportedOperationException"])
def test_ordinary_prebuild_exceptions_pin_without_retry(selector, kind):
    selector.current = xml(JVM, "failure", failure_type=kind)
    assert selector.check() == ([JVM], "")
    assert selector.calls == ["target"]


@pytest.mark.parametrize("kind", ["java.lang.NoClassDefFoundError", "java.lang.ClassNotFoundException",
                                  "NoSuchMethodError", "NoSuchFieldError", "LinkageError", "ExceptionInInitializerError",
                                  "UnsupportedClassVersionError", "InitializationError", "ImportError", "ModuleNotFoundError"])
def test_runner_initialization_failures_need_both_original_commands(selector, kind):
    selector.current = xml(JVM, "failure", failure_type=kind)
    assert selector.check() == ([JVM], "")
    assert selector.calls == ["target", "offline", "full"]


def test_gradle_runs_only_the_needed_tasks_and_reads_their_fresh_reports(gradle, episode):
    write(gradle / OUTPUT, xml(JVM, "failure"))
    pins = [JVM, ROOT]
    reports = {OUTPUT: xml(JVM, native=True), "build/test-results/test/TEST-Root.xml": xml(ROOT)}
    rows = episode(pins, (reports, 0, ""))
    assert not contract.green(pins, rows)
    assert episode.calls == ["./gradlew :core:jvmTest --tests 'pkg.Checks.measure' :test --tests 'Root.verify' --rerun-tasks"]


@pytest.mark.parametrize("code", [0, 1])
def test_gradle_does_not_accept_an_unchanged_report_even_if_it_passed(gradle, episode, code):
    write(gradle / OUTPUT, xml(JVM))
    rows = episode([JVM], ({}, code, "Task 'jvmTest' not found"), (xml(JVM, "failure"), 0, ""))
    assert contract.green([JVM], rows)
    assert len(episode.calls) == 2 and episode.calls[1].startswith("python suite.py ")


def test_gradle_rejects_a_real_failure_even_if_the_next_task_was_missing(gradle, episode):
    with pytest.raises(ValueError, match="종료 코드 1"):
        episode([JVM, ROOT], ({OUTPUT: xml(JVM, "failure", native=True)}, 1, "Task 'test' not found"))
    assert len(episode.calls) == 1


def test_gradle_cannot_invent_a_file_for_an_ambiguous_class(gradle, episode):
    write(gradle / "core/src/jvmTest/java/pkg/Checks.java")
    rows = episode([JVM], ({OUTPUT: xml(JVM, native=True)}, 0, ""), ("<testsuite/>", 0, ""),
                   runner="gradle check && convert {report}")
    assert contract.green([JVM], rows)
    targeted, fallback = episode.calls
    assert targeted.startswith("gradle :core:jvmTest ") and fallback.startswith("gradle check ")


def test_gradle_unsupported_source_layout_goes_straight_to_the_full_runner(gradle, episode):
    pin = ("pkg.Checks", "measure", "custom/Checks.kt")
    assert not contract.green([pin], episode([pin], (xml(pin), 0, "")))
    assert len(episode.calls) == 1 and episode.calls[0].startswith("python suite.py ")


@pytest.mark.parametrize("result", ["failure", "error", "skipped", "duplicate"])
def test_a_bad_pin_is_not_retried_even_on_partial_discovery(episode, result):
    bad = "<testsuites>" + xml(PY) * 2 + "</testsuites>" if result == "duplicate" else xml(PY, result)
    pins = [PY, (PY[0], "test_other", PY[2])]
    assert contract.green(pins, episode(pins, (bad, 0, ""), runner=PYTEST))
    assert len(episode.calls) == 1


@pytest.mark.parametrize("miss", [({}, 4, "ERROR: not found: test"), ("<testsuite/>", 5, ""),
                                  (xml(("Other", PY[1], PY[2])), 0, "")])
def test_pytest_only_falls_back_on_discovery_misses_and_uses_another_report(episode, miss):
    rows = episode([PY], miss, (xml(PY), 0, ""), runner=PYTEST)
    assert not contract.green([PY], rows)
    targeted, full = episode.calls
    assert "tests/test_mod.py::Checks::test_live" in targeted and "pytest tests " not in targeted
    assert "-o junit_family=xunit1" in targeted and ".cases.xml" in targeted
    assert "pytest tests " in full and ".cases.xml" not in full


@pytest.mark.parametrize("response", [(xml(PY, "failure"), 1, "failure"), ({}, 2, "interrupted"), ("bad xml", 0, "")])
def test_pytest_does_not_retry_a_failed_or_broken_run(episode, response):
    with pytest.raises(ValueError):
        episode([PY], response, runner="pytest --junitxml={report}")
    assert len(episode.calls) == 1


@pytest.mark.parametrize("runner, file, expected", [
    ("vitest run --reporter=junit --outputFile={report}", "src/a.test.ts", "'src/a.test.ts' -t 'live'"),
    ("npx jest --reporters=jest-junit --outputFile={report}", "a.test.js", "--runTestsByPath 'a.test.js' -t 'live'"),
    ("go test ./... && convert {report}", "pkg/a_test.go", "-count=1 -run '^(live)$' './pkg'"),
    ("cargo test -- --report={report}", "tests/live.rs", "--test 'live' -- --report="),
])
def test_direct_runners_retain_the_reporter_and_filter_the_tests(episode, runner, file, expected):
    pin = ("checks", "live", file)
    assert not contract.green([pin], episode([pin], (xml(pin), 0, ""), runner=runner))
    command, = episode.calls
    assert expected in command and "./..." not in command and "live" in command
    rows = episode([pin], ("<testsuite/>", 0, ""), (xml(pin), 0, ""), runner=runner)
    assert len(episode.calls) == 2 and not contract.green([pin], rows)
    with pytest.raises(ValueError, match="종료 코드 1"):
        episode([pin], (xml(pin, "failure"), 1, "No tests found"), runner=runner)
    assert len(episode.calls) == 1


@pytest.mark.parametrize("key", ["case_runner", "after_measure_runner"])
def test_an_explicit_selector_is_validated_saved_and_preferred_over_discovery(gradle, episode, key):
    selector = "python one.py --cases={cases} {report}"
    write(gradle / JVM[2])
    runner = build.declared(gradle, told(contract=[JVM[2]], command=FULL, **{key: selector}))
    assert runner["after_measure_runner"] == selector
    assert not contract.green([JVM], episode([JVM], (xml(JVM), 0, ""), **{key: selector}))
    assert episode.calls[0].startswith("python one.py --cases=") and JVM[2] in episode.calls[0]


def test_selectors_cannot_bypass_exclusions_or_quote_the_placeholders(episode, monkeypatch):
    with pytest.raises(build.ProtocolRefusal):
        build.case_runner({"case_runner": "python one.py '{cases}' {report}"})
    monkeypatch.setattr(build.exclusions, "verify", lambda *_: None)
    with pytest.raises(ValueError, match="blocked"):
        episode([PY], case_runner="python blocked.py {cases} {report}", source_exclusions=[{"terms": ["blocked"]}])
    assert not episode.calls


def test_ordinary_workspace_runs_do_not_inherit_pins(tmp_path):
    assert not build.test_env(tmp_path, {"ONESHOT_CONTRACT_PINS": "stale"}, None, None, lambda _: {})


def test_custom_runner_receives_one_json_argument_through_the_gate(tmp_path, monkeypatch):
    monkeypatch.setattr(build.oneshot_spec, "store", lambda _: SimpleNamespace(folder=tmp_path / "run"))
    monkeypatch.setattr(build.measure_plan, "gate_adapter_env", lambda _: {})
    monkeypatch.setattr(build.oneshot_needs, "hidden", lambda *_: {})
    pins = [("Checks", 'test_live["{report}"]', "tests/한글's file.py")]
    write(tmp_path / "one.py", """
import json, os, sys
from xml.etree import ElementTree as ET
_, cases, report = sys.argv
assert json.loads(cases) == json.loads(os.environ['ONESHOT_CONTRACT_PINS']), cases
(cls, method, file), = json.loads(cases)
suite = ET.Element("testsuite")
ET.SubElement(suite, "testcase", classname=cls, name=method, file=file)
ET.ElementTree(suite).write(report, encoding="utf-8")
""")
    selector = f'"{sys.executable}" one.py {{cases}} {{report}}'
    spec = {"repo": "test", "oneshot": {"runner": FULL, "after_measure_runner": selector}}
    evidence = {"ONESHOT_CONTRACT_PINS": json.dumps(pins, ensure_ascii=False)}
    rows = build.junit(tmp_path, SimpleNamespace(halt=threading.Event()), spec, FULL, evidence, env_override=os.environ)
    assert not contract.green(pins, rows)
    assert not list((tmp_path / "run" / "junit").glob("*.xml"))
