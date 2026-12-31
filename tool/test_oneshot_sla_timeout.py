"""Step 32 keeps slow real calls observable and the approved latency assertion binding."""

import pytest

from main import oneshot, oneshot_review, oneshot_sheet as sheet, oneshot_sla_timeout as sla
from oneshot_fixtures import git, spec, write
from test_main import no_machine_settings  # noqa: F401
from test_oneshot_core import DESIGN as CORE, REQS as CORE_REQS
from test_oneshot_spec import DESIGN, PROFILE, REQS, world  # noqa: F401

TARGET = {"id": "R1", "text": "실제 응답이 900 ms 이내에 도착한다"}
OWNER = {"id": "R2", "then": "8초 타임아웃을 두고 초과 시 캐시 인사말로 폴백한다"}


def outside(failure, **changes):
    return {"outside": [{"id": "X1", "depends_on": ["R1"], "failure": failure, **changes}]}


def web(failure):
    call = {"id": "X1", "target": "코치 API", "does": "상황을 전송한다", "failure": failure,
            "depends_on": ["R1", "P1"], "needs": []}
    return sheet.parsed({**DESIGN, "oneshot-outside": [call]})


def test_extract_durations_ms_normalizes_english_and_korean_units():
    for text in ("900 ms", "0.9 s", "0.9s", "0.9초", "900밀리초", "900 msec"):
        assert sla.extract_durations_ms(text) == {900.0}
    assert sla.extract_durations_ms("10초 10 seconds 10 s 1.5 sec 0.12345 secs 2 second") == {10000, 1500, 123.5, 2000}
    assert not sla.extract_durations_ms("S2 T10 S2s T10ms 5s_key 4secondsLeft -2s -0.5s 0초")


@pytest.mark.parametrize("cutoff", ["900 ms 타임아웃으로 요청 중단", "0.9초 타임아웃", "timeout=0.9"])
def test_design_rejects_outside_call_hardcoding_sla_as_request_timeout_same_and_cross_unit(cutoff):
    with pytest.raises(ValueError, match="X1.failure.*취소.*폐기.*elapsed_ms"):
        sheet.checked(web(cutoff), [TARGET, REQS[1]], [], PROFILE)
    core = sheet.parsed(CORE, "desktop")
    core["outside"][0]["does"] = cutoff
    with pytest.raises(ValueError, match="X1.does.*elapsed_ms"):
        sheet.core_checked(core, [TARGET, CORE_REQS[1]], [])
    assert sla.design_problems(outside("abort after 10초"), [{"id": "R1", "given": "within 10 seconds"}])
    assert sla.design_problems(outside("hard deadline 990 ms"), [TARGET])
    assert not sla.design_problems(outside("hard deadline 991 ms"), [TARGET])
    assert sla.design_problems(outside("15초 요청 중단"), [])
    assert not sla.design_problems(outside("16초 요청 중단"), [])


def test_design_allows_negated_timeout_clauses_like_ow_ai_coach_fix():
    for text in ("요청 타임아웃 없이 병렬 전송하고 900 ms 기준으로 실측 응답 시간을 받아 온다",
                 "900 ms 타임아웃을 두지 않는다", "900 ms 타임아웃을 없애고 완료를 기다린다",
                 "without a request timeout measure within 900 ms", "no 0.9s request timeout"):
        sla.check_design(outside(text), [TARGET])
        assert not sla.owner_requested_timeout([{"text": text}])
    assert sla.design_problems(outside("no request timeout for A, but set timeout=0.9 for B"), [TARGET])


def test_design_allows_reactive_upstream_timeout_error_handling_without_cutoff():
    for text in ("네트워크·HTTP·타임아웃 오류 시 가짜 응답 없이 오류 로그를 기록한다", "on upstream timeout, log and retry"):
        sla.check_design(outside(text, does="900 ms 이내 완료"), [TARGET])
        assert not sla.owner_requested_timeout([{"when": text}])


def test_design_allows_arrival_staleness_discard_with_duration():
    for text in ("완료된 응답이 800 ms 시효를 넘기면 교전 발화만 무음 폐기하고 실측 지연 로그를 남긴다",
                 "discard stale output past 800 ms freshness window while recording elapsed_ms"):
        sla.check_design(outside(text), [TARGET])
        assert sla.design_problems(outside(text + ". request timeout 0.9s"), [TARGET])


def test_design_allows_explicit_owner_requested_timeout_feature():
    reqs = [TARGET, OWNER]
    sla.check_design(outside("8초 타임아웃", depends_on=["R2"]), reqs)
    sla.check_design(outside("8s request timeout"), [{"id": "R1", "text": "add an 8s request timeout with fallback"}])
    assert sla.design_problems(outside("0.9초 타임아웃"), reqs)
    assert not sla.design_problems(outside("1.2초 타임아웃"), [TARGET, {"id": "R2", "text": "10 seconds"}])


def test_design_rejects_test_pinning_sla_client_timeout_but_allows_latency_assertion_and_fault_test():
    test = {"id": "T1", "test_name": "test_default_call", "depends_on": ["R1"], "then": "timeout=0.9"}
    with pytest.raises(ValueError, match="T1.then"):
        sla.check_design({"tests": [test]}, [TARGET])
    for pin in ("요청 타임아웃 900 ms", "client timeout 0.9s", "deadline=0.8"):
        assert sla.design_problems({"tests": [{**test, "when": pin, "then": "done"}]}, [TARGET])
    sla.check_design({"tests": [{**test, "then": "assert elapsed_ms <= 900"},
                                {**test, "given": "upstream HTTP 500 오류 주입"}]}, [TARGET])


def patch(path, *lines):
    return f"+++ b/{path}\n@@ -0,0 +5,{len(lines)} @@\n" + "".join(f"+{line}\n" for line in lines)


def test_detect_code_sla_timeouts_flags_python_ts_rust_kotlin_sla_cutoffs():
    diff = ("+++ b/client.py\n@@ -1,2 +1,2 @@\n-old\n context\n+get(url, timeout=0.9)\n"
            "@@ -9 +11 @@\n+httpx.Timeout(0.9)\n"
            + patch("api.ts", "AbortSignal.timeout(900)", "timeoutMs: 900")
            + patch("lib.rs", "client.timeout(Duration::from_millis(900))")
            + patch("App.kt", "callTimeout(900, TimeUnit.MILLISECONDS)", "withTimeout(900L)"))
    hits = sla.detect_code_sla_timeouts(diff, [TARGET])
    assert [(h["path"], h["line"]) for h in hits] == [
        ("client.py", 2), ("client.py", 11), ("api.ts", 5), ("api.ts", 6),
        ("lib.rs", 5), ("App.kt", 5), ("App.kt", 6)]
    assert all(h["timeout_ms"] == h["sla_ms"] == 900 for h in hits)
    calls = patch("a.py", "ClientTimeout(total=0.9)", "asyncio.wait_for(task, timeout=.8)", "timeout_ms=500")
    calls += patch("b.rs", "timeout(Duration::from_secs_f64(0.9))", "timeout(Duration::from_secs(1))")
    assert len(sla.detect_code_sla_timeouts(calls, [{"text": "1초"}])) == 5
    assert len(sla.detect_code_sla_timeouts(calls * 3, [{"text": "1초"}])) == 10


def test_detect_code_sla_timeouts_ignores_test_files_comments_long_transport_timeouts_and_owner_timeouts():
    diff = "".join(patch(p, "timeout=0.9") for p in (
        "services/coach-core/tests/test_cv.py", "src/api.test.ts", "docs/a.py", "readme.md",
        ".wiki/gate.py", ".github/job.py", "scripts/measure.py"))
    diff += patch("app.py", " # timeout=0.9", '"""Example', "timeout=.9", '"""', "timeout=60.0",
                  'log("timeout=0.9")', "ok() # timeout=0.9", "timeout=0")
    diff += patch("api.ts", "// timeout=0.9", "/*", "timeout=0.9", "* timeout=0.9", "*/")
    diff += patch("lib.rs", "sleep(Duration::from_millis(900))")
    assert sla.detect_code_sla_timeouts(diff, [TARGET]) == []
    assert sla.detect_code_sla_timeouts(patch("app.py", "timeout=8"), [OWNER]) == []
    assert sla.detect_code_sla_timeouts(patch("app.py", "timeout=0.9"), []) == []


def test_review_text_includes_sla_timeout_advisory_for_real_diff_and_stays_clean_otherwise(world):  # noqa: F811
    base = git(world, "rev-parse", "HEAD")
    data = spec()
    data.update(start_head=base, requirements=[TARGET])
    data["oneshot"]["design"] = web("오류를 기록한다")
    for extra in (", timeout=0.9", ""):
        write(world, "app/providers.py", f"import httpx\nhttpx.get(url{extra})\n")
        git(world, "add", "app/providers.py")
        git(world, "commit", "-m", "provider")
        head = git(world, "rev-parse", "HEAD")
        text = oneshot_review.review_text(data, head, "diff")
        if extra:
            assert "app/providers.py:2" in text and "900 ms SLA" in text and "Raise P1" in text
            assert "app/providers.py" not in oneshot_review.review_text(data, head, "diff", {"since": head})
        else:
            assert "app/providers.py" not in text and "request timeout candidates" not in text
    for tree in (None, world / "missing", world):
        assert sla.review_advisory({"worktree": tree}, head, "missing", {}, [TARGET]) == ""


def test_prompts_separate_sla_targets_from_request_cutoffs_without_weakening_sla_rules():
    for name in ("design", "tests", "build", "measure-contract", "review", "repin-critic"):
        for kind in ("webapp", "android", "desktop", "kinds") if name in oneshot.STAGE_PROMPTS else ("webapp",):
            prompt = " ".join(oneshot.prompt(name, kind).split())
            assert "latency SLA" in prompt and "request timeout" in prompt and "elapsed_ms" in prompt
            if name in ("measure-contract", "repin-critic", "tests"):
                assert "Never weaken" in prompt and "elapsed_ms <= target" in prompt
    assert "Fix the cause, never the watch" in oneshot.prompt("measure-contract")
    assert "A latency ceiling increased" in oneshot.prompt("repin-critic")


def test_oneshot_sheet_integration_blocks_bad_design_and_accepts_superseding_cancel_design():
    reqs = [TARGET, REQS[1]]
    with pytest.raises(ValueError, match="X1.*900 ms"):
        sheet.checked(web("900 ms 타임아웃"), reqs, [], PROFILE)
    design = web("새 입력이 오면 이전 요청을 취소한다. 도착 시 800 ms 시효가 지난 발화만 폐기하고 실측 지연을 기록한다.")
    design["tests"][0]["then"] = "응답 완료 시 elapsed_ms <= 900"
    sheet.checked(design, reqs, [], PROFILE)
