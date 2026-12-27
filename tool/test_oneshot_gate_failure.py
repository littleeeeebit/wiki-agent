"""Tests for JUnit failure extraction, 4-way error classification, escalation keys, 0-edit stop,
LLM safety-filter mitigation loop, and cross-slice excluded paid API secret isolation."""

import os
from pathlib import Path
import threading

import pytest

from main import (
    oneshot_answers,
    oneshot_build as build,
    oneshot_escalate,
    oneshot_gate_failure as gf,
    oneshot_measure,
    oneshot_needs,
    oneshot_slice,
    oneshot_spec,
    specs,
)
from oneshot_fixtures import spec, write
from test_main import no_machine_settings  # noqa: F401
from test_oneshot_build import Turn
from test_oneshot_fix_rescue import commit, project  # noqa: F401
from test_oneshot_slice import slice_checkout, sliced  # noqa: F401

REPO = "budget"


def _failing_xml(classname: str, name: str, file_path: str, message: str, detail: str) -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<testsuites tests="2" failures="1" errors="0" skipped="0">'
        '<testsuite name="suite" tests="2" failures="1" errors="0" skipped="0">'
        '<testcase classname="ok_suite" name="test_passes" file="tests/ok.rs" time="0.1" />'
        f'<testcase classname="{classname}" name="{name}" file="{file_path}" time="0.2">'
        f'<failure message="{message}">{detail}</failure>'
        '</testcase></testsuite></testsuites>'
    )


def _setup_slice_run(ns, *, excluded=None, plan_inputs=None):
    tree = ns.tree
    write(tree, "app.py", "x = 1\n")
    write(tree, "tests/test_s3.py", "def test_paid_s3(): pass\n")
    write(tree, "tests/test_s4.py", "def test_local_s4(): pass\n")
    base = commit(tree, "Base")
    original = spec()
    original["oneshot"]["design"]["outside"] = [
        {"id": "X1", "target": "gemini", "does": "llm", "failure": "stop", "depends_on": ["R1"],
         "needs": [{"id": "N1", "kind": "secret", "env": "GEMINI_API_KEY", "what": "Gemini"}]},
        {"id": "X2", "target": "openai", "does": "llm", "failure": "stop", "depends_on": ["R1"],
         "needs": [{"id": "N2", "kind": "secret", "env": "OPENAI_API_KEY", "what": "OpenAI"}]},
    ]
    original["oneshot"]["design"]["tests"] = [
        {"id": "T1", "test_name": "test_paid_s3", "given": "g", "when": "w", "then": "t",
         "depends_on": ["R1", "X1", "X2"]},
        {"id": "T2", "test_name": "test_local_s4", "given": "g", "when": "w", "then": "t", "depends_on": ["R2"]},
    ]
    original["requirements"] = [{"id": "R1", "text": "r1"}, {"id": "R2", "text": "r2"}]
    original["oneshot"].update(
        stage="slices",
        active_slice="S4",
        slices=[
            {
                "id": "S3", "title": "LLM", "modules": [], "requirements": ["R1"], "depends_on": [],
                "status": "merged", "stage": "merged", "head": base, "slice_base": ns.base, "base": ns.base,
                "contract": ["tests/test_s3.py"],
                "cases": [["tests.test_s3", "test_paid_s3", "tests/test_s3.py"]],
                "merge": {"commit": base, "base": "main", "at": 100.0, "how": "human"},
                "measures": [], "reviews": [], "verify": {"smoke": [], "measure": ["R1"]},
            },
            {
                "id": "S4", "title": "Local", "modules": [], "requirements": ["R2"], "depends_on": ["S3"],
                "status": "active", "stage": "build", "head": "", "slice_base": base, "base": base,
                "worktree": str(tree), "turn_head": base,
                "contract": ["tests/test_s4.py"],
                "cases": [["tests.test_s4", "test_local_s4", "tests/test_s4.py"]],
                "runner": "pytest -q --junitxml={report}", "runner_root": "",
                "gate": {"command": "pytest -q", "head": "", "passed": False},
                "measures": [], "reviews": [], "verify": {"smoke": [], "measure": ["R2"]},
            },
        ],
    )
    specs.save(original)
    plan = {"inputs": plan_inputs or [], "excluded_calls": [{"call": c, "why": "not s4"} for c in excluded or []]}
    return tree, base, plan


def test_extract_junit_masks_secrets_and_judged_deletes_report(project, monkeypatch):  # noqa: F811
    tree, _, _ = _setup_slice_run(project)
    seen_reports = []
    secret = "sk-live-secret-999999"

    def fake_judge(path, cmds, halt, noted, env=None, hide=None, **kw):
        # Extract report path from literal-quoted command
        cmd = cmds[0]
        report = Path(cmd.split("'")[-2])
        seen_reports.append(report)
        report.write_text(
            _failing_xml("contract_s3", "test_paid_s3", "crates/core/tests/contract_s3.rs",
                         f"HTTP 404 model missing {secret}", f"panicked at assertion failed using {secret}"),
            encoding="utf-8",
        )
        passing = "\n".join(f"test test_later_ok_{i} ... ok" for i in range(90))
        return {
            "ok": False, "reason": "게이트가 101 로 끝났다", "code": 101, "cmd": cmd, "commands": cmds,
            "tail": passing + "\nerror: test failed, to rerun pass `-p core --test contract_s3`",
            "head": "abc", "ts": 1.0, "elapsed_seconds": 1.0,
        }

    monkeypatch.setattr(specs, "gate", lambda *a, **kw: (101, "", ""))
    monkeypatch.setattr(specs, "judge", fake_judge)
    monkeypatch.setattr(build.oneshot_needs, "hidden", lambda *a, **kw: {secret: "[N2]"})
    monkeypatch.setattr(build.oneshot_calls, "ran", lambda *a, **kw: None)
    with oneshot_slice.at("S4"):
        verdict = build.judged(tree, Turn(), oneshot_spec.spec_of(REPO), [f"runner {build.REPORT}"], {})
    assert seen_reports and not seen_reports[0].exists()
    assert secret not in verdict["tail"]
    assert "[N2]" in verdict["tail"]
    assert "contract_s3::test_paid_s3" in verdict["tail"]
    assert verdict["failure_analysis"]["category"] == "code_defect"
    assert "[실패 지문]" in verdict["tail"]


def test_judge_tail_preserves_mid_log_error_on_failure():
    prefix = ["test ok early"] * 10
    panic = [
        "---- test_s3_router stdout ----",
        "thread 'test_s3_router' panicked at crates/core/src/lib.rs:42:",
        "assertion failed: status == 200",
    ]
    after = [f"test test_pass_{i} ... ok" for i in range(120)]
    out = "\n".join(prefix + panic + after)
    tail_ok = specs._judge_tail(out, "", {}, ok=True)
    assert "panicked at" not in tail_ok
    tail_fail = specs._judge_tail(out, "", {}, ok=False)
    assert "panicked at" in tail_fail
    assert "assertion failed: status == 200" in tail_fail
    assert "test_pass_119 ... ok" in tail_fail


def test_escalation_key_distinguishes_failing_targets_despite_identical_prefix():
    prefix = "\n".join(f"test test_shared_ok_{i} ... ok" for i in range(20))
    w_s4 = f"게이트 실패 — 게이트가 101 로 끝났다\n{prefix}\nerror: test failed, to rerun pass `-p core --test contract_s4`"
    w_s3 = f"게이트 실패 — 게이트가 101 로 끝났다\n{prefix}\nerror: test failed, to rerun pass `-p core --test contract_s3`"
    w_s3_later = f"게이트 실패 — 게이트가 101 로 끝났다\n{prefix}\nfinished in 99.4s\nerror: test failed, to rerun pass `-p core --test contract_s3`"
    assert oneshot_escalate.key(w_s4) != oneshot_escalate.key(w_s3)
    assert oneshot_escalate.key(w_s3) == oneshot_escalate.key(w_s3_later)


def test_classification_four_ways_and_local_permission_stays_code_defect():
    assert gf.classify([], "finish_reason: SAFETY blocked response")["category"] == "safety_filter"
    assert gf.classify([], "HTTP 403 content_policy_violation")["category"] == "safety_filter"
    assert gf.classify([], "HTTP 401 invalid_api_key")["category"] == "external_account"
    assert gf.classify([], "HTTP 402 insufficient_quota exceeded your current quota")["category"] == "external_account"
    assert gf.classify([], "HTTP 403 permission_denied generativelanguage.googleapis.com api_key")["category"] == "external_account"
    # Local filesystem permission errors MUST stay code_defect.
    assert gf.classify([], "Permission denied: index.lock os error 5")["category"] == "code_defect"
    assert gf.classify([], "HTTP 403 cannot open read-only EACCES os error 13")["category"] == "code_defect"
    assert gf.classify([], "HTTP 429 rate_limit exceeded")["category"] == "external_transient"
    assert gf.classify([], "HTTP 503 service unavailable")["category"] == "external_transient"
    assert gf.classify([], "https://api.openai.com/v1 timed out")["category"] == "external_transient"
    assert gf.classify([], "HTTP 404 model gemini-2.5-flash not found")["category"] == "code_defect"


def test_zero_edit_short_circuit_and_resume_clears(project, monkeypatch):  # noqa: F811
    tree, base, plan = _setup_slice_run(project)
    called = []
    monkeypatch.setattr(build, "judged", lambda *a, **kw: called.append(1))
    with oneshot_slice.at("S4"):
        oneshot_spec.saved(REPO, oneshot={
            "turn_head": base,
            "last_gate_failure": {"head": base, "failed_tests": ["contract_s3"], "matched": "HTTP 404"},
        })
        with pytest.raises(build.OwnerAction, match="한 줄도 고치지 않고"):
            build._run_build_gate(tree, Turn(), oneshot_spec.spec_of(REPO), "pytest", plan, "no edit")
        assert called == []
        monkeypatch.setattr(build, "send", lambda *a, **kw: None)
        build.resume(REPO)
        assert oneshot_spec.spec_of(REPO)["oneshot"].get("last_gate_failure") is None


def test_transient_retries_once_and_account_stops_immediately(project, monkeypatch):  # noqa: F811
    tree, _, plan = _setup_slice_run(project)
    monkeypatch.setattr(build, "TRANSIENT_RETRY_WAIT", 0.0)
    calls = []

    def transient_then_ok(*a, **kw):
        calls.append(1)
        if len(calls) == 1:
            return {"ok": False, "reason": "게이트가 101 로 끝났다", "tail": "HTTP 503 service unavailable",
                    "failure_analysis": gf.classify([], "HTTP 503 service unavailable"), "head": "h1"}
        return {"ok": True, "head": "h1", "tail": ""}

    monkeypatch.setattr(build, "judged", transient_then_ok)
    with oneshot_slice.at("S4"):
        verdict, _, _, why = build._run_build_gate(tree, Turn(), oneshot_spec.spec_of(REPO), "pytest", plan, "")
        assert verdict["ok"] and why == "" and len(calls) == 2

    # Transient failing twice -> stops with OwnerAction after exactly 2 calls.
    calls.clear()
    monkeypatch.setattr(build, "judged", lambda *a, **kw: (
        calls.append(1) or {"ok": False, "reason": "게이트가 101 로 끝났다", "tail": "HTTP 429 rate_limit",
                            "failure_analysis": gf.classify([], "HTTP 429 rate_limit"), "head": "h1"}))
    with oneshot_slice.at("S4"):
        with pytest.raises(build.OwnerAction, match="재시도 뒤에도"):
            build._run_build_gate(tree, Turn(), oneshot_spec.spec_of(REPO), "pytest", plan, "")
        assert len(calls) == 2

    # External account error -> stops immediately after 1 call.
    calls.clear()
    monkeypatch.setattr(build, "judged", lambda *a, **kw: (
        calls.append(1) or {"ok": False, "reason": "게이트가 101 로 끝났다", "tail": "HTTP 401 invalid_api_key",
                            "failure_analysis": gf.classify([], "HTTP 401 invalid_api_key"), "head": "h1"}))
    with oneshot_slice.at("S4"):
        with pytest.raises(build.OwnerAction, match="키·잔액·계정 제한"):
            build._run_build_gate(tree, Turn(), oneshot_spec.spec_of(REPO), "pytest", plan, "")
        assert len(calls) == 1


def test_safety_filter_research_and_four_round_mitigation_report(project, monkeypatch):  # noqa: F811
    tree, base, plan = _setup_slice_run(project)
    safety_verdict = {
        "ok": False, "reason": "게이트가 101 로 끝났다", "head": base,
        "tail": "finish_reason: SAFETY",
        "failure_analysis": gf.classify([], "finish_reason: SAFETY", "게이트가 101 로 끝났다"),
    }
    monkeypatch.setattr(build, "judged", lambda *a, **kw: safety_verdict)
    started = []
    monkeypatch.setattr(oneshot_escalate, "research_safety", lambda *a, **kw: (started.append(a) or True))

    # First hit launches targeted safety research.
    with oneshot_slice.at("S4"):
        with pytest.raises(build.SafetyResearchStarted):
            build._run_build_gate(tree, Turn(), oneshot_spec.spec_of(REPO), "pytest", plan, "")
        assert len(started) == 1
        sm = oneshot_spec.spec_of(REPO)["oneshot"]["safety_mitigation"]
        assert sm["status"] == "researching"

    # Simulate research finishing and calling escalated resumed().
    sent_prompts = []
    monkeypatch.setattr(build, "send", lambda repo, stage, text: sent_prompts.append((stage, text)))
    with oneshot_slice.at(""):
        oneshot_spec.saved(REPO, oneshot={
            "research": {
                "state": "done", "lane": "S4",
                "auto": {"kind": "safety_filter", "stage": "build", "why": "safety", "stop": "gate",
                         "lane": "S4", "fingerprint": sm["fingerprint"]},
                "rounds": [{"n": 1, "word": "1. Neutralize wording in prompt\n2. Add explicit fiction context"}],
            },
        })
    oneshot_escalate.resumed(REPO)
    assert sent_prompts and sent_prompts[0][0] == "build"
    assert "Neutralize wording in prompt" in sent_prompts[0][1]

    # Run 4 blocked mitigation rounds -> OwnerAction with Korean table.
    with oneshot_slice.at("S4"):
        for i in range(1, 4):
            write(tree, "app.py", f"x = {i + 1}\n")
            commit(tree, f"Safety attempt {i}")
            cur_h = build.head(tree)
            _, _, _, why = build._run_build_gate(tree, Turn(), oneshot_spec.spec_of(REPO), "pytest", plan,
                                                 f"Try mitigation #{i}", again_cls=oneshot_answers.Again)
            assert isinstance(why, oneshot_answers.Again)
            oneshot_spec.saved(REPO, oneshot={"turn_head": cur_h})
        write(tree, "app.py", "x = 99\n")
        commit(tree, "Safety attempt 4")
        with pytest.raises(build.OwnerAction) as exc:
            build._run_build_gate(tree, Turn(), oneshot_spec.spec_of(REPO), "pytest", plan, "Combine #1 and #2")
        msg = str(exc.value)
        assert "| 회차 | 시도한 방법 | 결과 | 관찰된 반응 |" in msg
        assert "Try mitigation #1" in msg
        assert oneshot_spec.spec_of(REPO)["oneshot"]["safety_mitigation"]["status"] == "exhausted"


def test_excluded_paid_api_secrets_isolated_and_regression_skip_allowed(project, monkeypatch):  # noqa: F811
    _, _, plan = _setup_slice_run(project, excluded=["X1", "X2"])
    monkeypatch.setitem(os.environ, "GEMINI_API_KEY", "g-secret")
    monkeypatch.setitem(os.environ, "GOOGLE_API_KEY", "gg-secret")
    monkeypatch.setitem(os.environ, "OPENAI_API_KEY", "o-secret")
    with oneshot_slice.at("S4"):
        s4_spec = oneshot_spec.spec_of(REPO)
        dropped, withheld = oneshot_needs.slice_excluded_secrets(s4_spec, plan)
        assert dropped == {"GEMINI_API_KEY", "GOOGLE_API_KEY", "OPENAI_API_KEY"}
        assert withheld == {"X1", "X2"}
        gate_env = build.build_gate_env(s4_spec, plan)
        assert gate_env is not None
        launched, _ = oneshot_measure.env_of(s4_spec, plan, base=os.environ)
        assert not oneshot_measure.reads(s4_spec, plan) & dropped
        for k in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "OPENAI_API_KEY"):
            assert k not in gate_env
            assert k not in launched
        one = dict(plan, excluded_calls=[{"call": "X1"}])
        launched, _ = oneshot_measure.env_of(s4_spec, one, base=os.environ)
        assert "GEMINI_API_KEY" not in launched and "GOOGLE_API_KEY" not in launched
        assert launched["OPENAI_API_KEY"] == "o-secret"
        assert "OPENAI_API_KEY" in oneshot_measure.reads(s4_spec, one)
        # Excluded regression test skipped passes; failing or non-excluded skip still fails!
        assert build.regression_ok(
            s4_spec, [("tests.test_s3", "test_paid_s3", "tests/test_s3.py", "skipped")],
            skipped_calls=withheld,
        ) == ""
        assert build.regression_ok(
            s4_spec, [("tests.test_s3", "test_paid_s3", "tests/test_s3.py", "failure")],
            skipped_calls=withheld,
        ) != ""
        assert build.regression_ok(
            s4_spec, [("tests.test_s3", "test_paid_s3", "tests/test_s3.py", "skipped")],
            skipped_calls=(),
        ) != ""
    # Wait: ensure unsliced run does not drop anything.
    with oneshot_slice.at(""):
        raw = oneshot_spec.raw(REPO)
        raw_unsliced = {**raw, "oneshot": {**raw["oneshot"], "active_slice": ""}}
        assert oneshot_needs.slice_excluded_secrets(raw_unsliced, plan) == (set(), set())
    assert threading.active_count() >= 1


def test_judged_reuses_runner_junit_cases_so_held_skips_second_run(project, monkeypatch):  # noqa: F811
    tree, base, _ = _setup_slice_run(project)
    seen_reports = []
    secret = "sk-live-secret-111222"
    runner_cmd = f"pytest -q --junitxml={build.REPORT}"

    def make_fake_judge(case_name: str):
        def fake_judge(path, cmds, halt, noted, env=None, hide=None, **kw):
            report = Path(cmds[0].split("'")[-2])
            seen_reports.append(report)
            report.write_text(
                '<testsuite>'
                '<testcase classname="tests.test_s3" name="test_paid_s3" file="tests/test_s3.py"/>'
                f'<testcase classname="tests.test_s4" name="{case_name}" file="tests/test_s4.py"/>'
                '</testsuite>',
                encoding="utf-8",
            )
            return {
                "ok": True, "reason": "", "code": 0, "cmd": cmds[0], "commands": cmds,
                "tail": "1 passed", "head": base, "ts": 1.0, "elapsed_seconds": 1.0,
            }
        return fake_judge

    monkeypatch.setattr(build.oneshot_calls, "ran", lambda *a, **kw: None)
    monkeypatch.setattr(build.oneshot_needs, "hidden", lambda *a, **kw: {secret: "[N2]"})
    with oneshot_slice.at("S4"):
        spec = oneshot_spec.spec_of(REPO)
        spec["oneshot"]["runner"] = "pytest -q --junitxml={report}"
        monkeypatch.setattr(specs, "judge", make_fake_judge("test_local_s4"))
        verdict = build.judged(tree, Turn(), spec, [runner_cmd], {})
        assert verdict["gate_cases"] == [
            ("tests.test_s3", "test_paid_s3", "tests/test_s3.py", "passed"),
            ("tests.test_s4", "test_local_s4", "tests/test_s4.py", "passed"),
        ]
        assert seen_reports and not seen_reports[-1].exists()
        monkeypatch.setattr(build, "junit", lambda *a, **kw: pytest.fail("held() must reuse verdict['gate_cases']"))
        assert build.held(tree, Turn(), spec, verdict) == ""

        monkeypatch.setattr(specs, "judge", make_fake_judge(f"test_local_s4_{secret}"))
        with pytest.raises(ValueError, match=r"\[N2\]") as exc:
            build.judged(tree, Turn(), spec, [runner_cmd], {})
        assert secret not in str(exc.value)
        assert not seen_reports[-1].exists()


def test_junit_passes_extend_on_activity_for_liveness_monitoring(project, monkeypatch):  # noqa: F811
    tree, _, _ = _setup_slice_run(project)
    captured_kw = {}

    def fake_gate(cmd, cwd, halt, env=None, timeout=None, **kw):
        captured_kw.update(timeout=timeout, **kw)
        report = Path(cmd.split("'")[-2])
        report.write_text(
            '<testsuite><testcase classname="tests.test_s4" name="test_local_s4" file="tests/test_s4.py"/></testsuite>',
            encoding="utf-8",
        )
        return 0, "", ""

    monkeypatch.setattr(specs, "gate", fake_gate)
    monkeypatch.setattr(build.oneshot_calls, "reached", lambda *a, **kw: None)
    with oneshot_slice.at("S4"):
        found = build.junit(tree, Turn(), oneshot_spec.spec_of(REPO), "pytest -q --junitxml={report}")
    assert found == [("tests.test_s4", "test_local_s4", "tests/test_s4.py", "passed")]
    assert captured_kw.get("extend_on_activity") is True

