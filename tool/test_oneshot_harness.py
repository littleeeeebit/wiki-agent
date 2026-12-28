"""Model-tier adaptive dynamic harness + anti-whack-a-mole review + convergence telemetry tests."""

import json
import threading
from types import SimpleNamespace

from main import oneshot_build, oneshot_harness, oneshot_rrsi as search
from test_main import no_machine_settings  # noqa: F401


def _parse_rrsi(prompt: str) -> dict:
    body = prompt.split("```rrsi-context\n", 1)[1].split("\n```", 1)[0]
    return json.loads(body)


def test_model_tier_classification_across_frontier_standard_and_compact_models():
    # Frontier models
    assert oneshot_harness.classify("codex:gpt-6.3-astra", "max") == "frontier"
    assert oneshot_harness.classify("codex:gpt-6.3-astra", "high") == "frontier"
    assert oneshot_harness.classify("agy:gemini-4-neon-xhigh", "") == "frontier"
    assert oneshot_harness.classify("agy:gemini-4-helium-xhigh", "") == "frontier"
    assert oneshot_harness.classify("claude-opus-4-6", "high") == "frontier"
    # Standard mid-tier models
    assert oneshot_harness.classify("agy:gemini-4-neon-high", "") == "standard"
    assert oneshot_harness.classify("codex:gpt-6.3-astra", "medium") == "standard"
    assert oneshot_harness.classify("claude-sonnet-4-6", "") == "standard"
    assert oneshot_harness.classify("gpt-6-luna", "medium") == "standard"
    # Compact lightweight / low-effort models
    assert oneshot_harness.classify("gemini-3-flash", "") == "compact"
    assert oneshot_harness.classify("gpt-5.4-mini", "high") == "compact"
    assert oneshot_harness.classify("claude-haiku-4", "") == "compact"
    assert oneshot_harness.classify("codex:gpt-6.3-astra", "low") == "compact"
    # Legacy unconfigured fallback
    assert oneshot_harness.classify("", "") == "default"


def test_frontier_harness_uncuffs_targets_holistically_while_compact_keeps_tight_scaffolding():
    brief = {
        "brief": {
            "schema": "defect-brief/1",
            "affected_requirements": ["R6", "R7", "R15", "R16"],
            "suspected_boundaries": [
                {"module": "M5", "files": ["Relay.kt"], "why": "regional lookup"},
                {"module": "M9", "files": ["Recommender.kt"], "why": "held filter"},
                {"module": "M8", "files": ["Search.kt"], "why": "origin match"},
                {"module": "M7", "files": ["Router.kt"], "why": "audience routing"},
            ],
        }
    }
    base_state = {
        "active_slice": "F4",
        "fix": "measure",
        "defects_pending": [{"text": "4개 모듈 복합 결함", "defect": True}],
        "last_defect_brief": brief,
        "modules": ["M5", "M7", "M8", "M9"],
    }

    # Frontier model (codex:gpt-6.3-astra max): NEVER truncates targets to 1-2 even after 2 stalls!
    frontier_o = {**base_state, "models": {"build": {"model": "codex:gpt-6.3-astra", "effort": "max"}}}
    prev = "base0"
    for h in ("h1", "h2"):
        dec = search.plan(frontier_o, "build", prev, 3)
        frontier_o["inflight"] = {"experiment": dec}
        run = SimpleNamespace(passed=False, author_calls=[], trial_head=h, checks={}, halt=threading.Event(),
                              stop_detail="gate fail")
        frontier_o.update(search.complete(frontier_o, run, {"meta": {"tokens": {"in": 100, "out": 5}}}, 2.0))
        prev = h
    f_plan = search.plan(frontier_o, "build", "h2", 3)
    assert f_plan["harness_tier"] == "frontier" and f_plan["holistic_scope"] is True
    assert set(["M5", "M7", "M8", "M9", "R6", "R7", "R15", "R16"]) <= set(f_plan["targets"])
    assert f_plan["budget"] >= len(f_plan["targets"])
    f_prompt = search.context(frontier_o, f_plan)
    f_block = _parse_rrsi(f_prompt)
    assert f_block["harness_tier"] == "frontier"
    assert f_block["execution_policy"] == "holistic_root_cause_single_pass"
    assert "Frontier holistic mode" in f_prompt

    # Compact lightweight model (gemini-3-flash): keeps tight 3 -> 2 -> 1 scaffolding + step-by-step guide.
    compact_o = {
        "active_slice": "F4",
        "modules": ["M5", "M7", "M8"],
        "models": {"build": {"model": "gemini-3-flash", "effort": ""}},
    }
    budgets = []
    prev_c = "base0"
    for h in ("c1", "c2", "c3"):
        dec = search.plan(compact_o, "build", prev_c, 3)
        budgets.append(dec["budget"])
        compact_o["inflight"] = {"experiment": dec}
        run = SimpleNamespace(passed=False, author_calls=[], trial_head=h, checks={}, halt=threading.Event(),
                              stop_detail="gate fail")
        compact_o.update(search.complete(compact_o, run, {"meta": {"tokens": {"in": 50, "out": 2}}}, 1.0))
        prev_c = h
    assert budgets == [3, 2, 1]
    c_prompt = search.context(compact_o, dec)
    assert "Compact guided mode: Step 1" in c_prompt
    assert _parse_rrsi(c_prompt)["harness_tier"] == "compact"


def test_frontier_review_prep_unifies_contract_fixes_with_active_defect_brief():
    o = {
        "revision": {"slices": ["S1"], "base": "abc"},
        "review_prep": {"failed": ["T14", "T30", "T32"]},
        "defects_pending": [{"text": "어린이 추리동화도 안 나와요", "defect": True}],
        "models": {"build": {"model": "codex:gpt-6.3-astra", "effort": "max"}},
    }
    frontier_text = oneshot_build.scoped_turn("tests", o, "BASE", None)
    assert "Frontier holistic authorization" in frontier_text
    assert "T14, T30, T32" in frontier_text

    compact_o = {**o, "models": {"build": {"model": "gemini-3-flash", "effort": ""}}}
    compact_text = oneshot_build.scoped_turn("tests", compact_o, "BASE", None)
    assert "Frontier holistic authorization" not in compact_text


def test_evaluation_prompt_prevents_whack_a_mole_while_preserving_strict_quality():
    probe = search.evaluation_prompt([{"id": "R7"}, {"id": "R15"}], is_probe=True, review_round=2, harness_tier="frontier")
    assert "Exhaustive single-round reporting" in probe
    assert "P0/P1 uncompromising" in probe
    assert "contrived synthetic punctuation/wording micro-puzzles" in probe
    assert "4–10 targeted reads" in probe
    assert "review round 2" in probe

    full = search.evaluation_prompt([{"id": "R7"}], is_probe=False, review_round=1)
    assert "4–10 targeted reads" not in full
    assert "Exhaustive single-round reporting" in full


def test_telemetry_exposes_harness_profile_and_convergence_metrics():
    o = {
        "models": {"build": {"model": "codex:gpt-6.3-astra", "effort": "max"}},
        "reviews": [
            {"verdict": "refuse", "findings": [{"severity": "P1", "area": "nonfiction-prose"}]},
            {"verdict": "refuse", "findings": [{"severity": "P1", "area": "nonfiction-prose"}]},
            {"verdict": "refuse", "findings": [{"severity": "P1", "area": "nonfiction-prose"}]},
        ],
        "rrsi": {
            "history": [
                {"scope": "s_old", "stage": "build", "verdict": "rejected", "seconds": 120.0,
                 "evaluation": {"level": 0}},
                {"scope": "s_old", "stage": "build", "verdict": "rejected", "seconds": 130.0,
                 "evaluation": {"level": 0}},
                {"scope": "s_old", "stage": "build", "verdict": "accepted", "seconds": 200.0,
                 "evaluation": {"level": 2}},
                {"scope": "s_new", "stage": "build", "verdict": "accepted", "seconds": 180.0,
                 "evaluation": {"level": 2}},
            ]
        },
    }
    tel = search.telemetry(o)
    assert tel["harness"]["tier"] == "frontier" and tel["harness"]["holistic_targets"] is True
    conv = tel["convergence"]
    assert conv["scopes_total"] == 2
    assert conv["scopes_passed_measure"] == 2
    assert conv["avg_trials_to_gate"] == 2.0
    assert conv["first_try_gate_rate"] == 0.5
    assert conv["review_whack_a_mole_streaks"] == 1


def test_gate_failure_does_not_misclassify_code_defect_from_passing_fault_injection_tail():
    from main import oneshot_gate_failure

    failures = [{
        "classname": "librarybook.contract.T15NonfictionTest",
        "name": "test_nonfiction_book_recording_and_recommendation_format",
        "kind": "error",
        "message": "librarybook.core.NoVerifiedCandidateLeft: 요청하신 조건에 맞는 책을 확인하지 못했습니다.",
        "detail": "librarybook.core.NoVerifiedCandidateLeft\n\tat librarybook.core.PreferenceEnforcedRecommender.recommend",
    }]
    # Unrelated passing fault-injection test printed HTTP 503 / rate_limit in stdout tail.
    noisy_tail = "Simulated test passed: HTTP 503 Service Unavailable rate_limit verified\nBUILD FAILED"
    analysis = oneshot_gate_failure.classify(failures, noisy_tail, "게이트 실패")
    assert analysis["category"] == "code_defect"


def test_triage_promoted_defect_and_brief_survive_retell_cutoff_until_measure_passes():
    from main import oneshot_chapter_engine, oneshot_slice, oneshot_tell

    brief = {
        "schema": "defect-brief/1",
        "user_intent": "어린이 도서관 추리동화 추천",
        "expected_vs_actual": {"expected": "실제 소장 도서 추천", "actual": "400 에러"},
        "affected_requirements": ["R7", "R15"],
        "suspected_boundaries": [{"module": "M7", "files": ["Router.kt"], "why": "audience routing"}],
        "repro_steps": ["어린이 도서관 추리동화 요청"],
        "must_preserve": ["소장 확인된 책만 추천"],
        "needs_design_change": True,
    }
    o = {
        "active_slice": "F4",
        "retold": [{"ts": 200.0, "slice": "F4", "changed": ["R7", "M7"]}],
        "told": [{
            "text": "어린이 도서관에서 초등 고학년 추리동화를 추천받으면 에러가 나요",
            "ts": 100.0,
            "defect": True,
            "slice": "F4",
            "triage_promoted": True,
            "brief": brief,
        }],
        "measures": [{"n": 1, "ts": 90.0, "status": "passed"}],
    }
    # Retell moved design_cutoff to 200.0 > 100.0, yet no post-defect measurement passed yet:
    # the defect + its structured brief MUST stay visible to tests/build turns, while stale OMM
    # diagnosis does not re-fire on an already triage-promoted defect.
    assert len(oneshot_slice.current_defects(o)) == 1
    assert len(oneshot_tell._current_defect_records(o)) == 1
    assert "defect-brief/1" in oneshot_tell.told(o, "BASE")
    assert oneshot_chapter_engine.outstanding(o) == []

    # Once a post-defect measurement passes (ts=300 > 100), the promoted defect is cleared.
    o["measures"].append({"n": 2, "ts": 300.0, "status": "passed"})
    assert oneshot_slice.current_defects(o) == []
    assert oneshot_tell._current_defect_records(o) == []


def test_build_text_uses_compact_measure_contract_for_repair_builds_with_existing_plan(tmp_path):
    plan = tmp_path / ".wiki" / "measure.json"
    plan.parent.mkdir(parents=True)
    plan.write_text("{}", encoding="utf-8")
    base_o = {
        "tests_head": "abc1234",
        "gate": "pytest",
        "contract": ["tests/t1.py"],
        "design": {"modules": []},
        "models": {"build": {"model": "codex:gpt-6.3-astra", "effort": "max"}},
    }
    spec_initial = {"worktree": str(tmp_path), "requirements": [], "oneshot": {**base_o}}
    spec_repair = {"worktree": str(tmp_path), "requirements": [], "oneshot": {**base_o, "fix": "review", "measures": [{"n": 1}]}}

    full_prompt = oneshot_build.build_text(spec_initial)
    compact_prompt = oneshot_build.build_text(spec_repair)
    assert len(full_prompt) - len(compact_prompt) > 35_000
    assert "Never run `pre_measure`" in compact_prompt
    assert "oneshot-answers" in compact_prompt


def test_frontier_review_prompt_compacts_long_history_rulings_and_probe_design():
    from main import oneshot_review

    reviews = [
        {"verdict": "refuse", "findings": [
            {"severity": "P1", "area": f"area-{i}", "location": f"f{i}.kt:{i}", "reason": "X" * 400},
        ]}
        for i in range(1, 20)
    ]
    earlier = oneshot_review.earlier_text(reviews)
    payload = json.loads(earlier.split("```json\n")[1].split("\n```")[0])
    # Last 3 rounds + up to 8 recent older areas (11 max instead of 19) + omission note.
    assert len(payload) <= 11
    assert "omitted" in earlier
    assert payload[-1]["area"] == "area-19" and len(payload[-1]["reason"]) == 400

    big_o = {
        "rulings": {
            f"area-{i}": {
                "area": f"area-{i}", "by": "arbiter", "keep": "build",
                "note": "장문의 합의 노트 " * 40,
                "verification": ["구체 검증 체크 1 " * 25, "추가 검증 체크 2"],
            }
            for i in range(6)
        }
    }
    full_rulings = oneshot_review.rulings_text(big_o, compact=False)
    compact_rulings = oneshot_review.rulings_text(big_o, compact=True)
    assert len(compact_rulings) < len(full_rulings) / 2
    assert "[자동 중재]" in compact_rulings and "(+1건)" in compact_rulings


def test_focused_omm_triage_allows_frontier_direct_fault_citation_without_ancestor_bureaucracy():
    from main import oneshot_omm_triage as omm
    from main.oneshot_refusal import ProtocolRefusal
    import pytest

    rows = {
        "step-1": {"id": "step-1", "depends_on": []},
        "step-2": {"id": "step-2", "depends_on": ["step-1"]},
        "step-3": {"id": "step-3", "depends_on": ["step-2"]},
    }
    files = {"serve.log": None, "intermediate/s3.json": "step-3"}
    value = {
        "root_cause": "step-3",
        "checked_upstream": [
            {"node": "step-3", "evidence": "intermediate/s3.json shows bad output", "verdict": "fault"},
        ],
        "why": "step-3 경계에서 잘못된 결과가 생성됨",
        "owns_touched": ["src/s3.kt"],
        "ambiguous": False,
    }
    # Legacy/strict mode still requires every ancestor.
    with pytest.raises(ProtocolRefusal):
        omm.validate(value, rows, files, "", ["src/s3.kt"], focused=False)

    # Frontier focused mode accepts direct fault evidence without 17-node ancestor boilerplate,
    # while still enforcing owns_touched, Korean why, and valid evidence paths!
    assert omm.validate(value, rows, files, "", ["src/s3.kt"], focused=True) == value
    with pytest.raises(ProtocolRefusal):
        omm.validate(value, rows, files, "", ["src/other.kt"], focused=True)


def test_legacy_tests_pin_commit_without_flag_never_pollutes_review_prep_pruned_hypotheses():
    o = {
        "review_prep": {"failed": ["T14"]},
        "models": {"build": {"model": "codex:gpt-6.3-astra", "effort": "max"}},
        "rrsi": {
            "history": [{
                "scope": search.scope({"review_prep": {"failed": ["T14"]}}, "tests"),
                "stage": "tests",
                "verdict": "rejected",
                "head": "c5486ca123",
                "summary": "Pin confirmed holdings in contracts",
                "failed_hypotheses": [{"area": "tests", "why": "Failed checks: T14"}],
                "round": 1,
                "gain": 0,
                "targets": ["T14"],
                "edits": [{"component": "reuse"}],
                "method": "reuse",
                "seconds": 30.0,
                "tokens": 1000,
                "evaluation": {"level": 0, "evidence": "tests", "failed": ["T14"]},
            }]
        },
    }
    dec = search.plan(o, "tests", "0611fa6", 3)
    assert not dec.get("pruned_hypotheses")


def test_review_prep_after_blocked_transient_still_receives_full_rrsi_context():
    o = {
        "review_prep": {"failed": ["T14"]},
        "models": {"build": {"model": "codex:gpt-6.3-astra", "effort": "max"}},
        "rrsi": {
            "history": [{
                "scope": search.scope({"review_prep": {"failed": ["T14"]}}, "tests"),
                "stage": "tests",
                "verdict": "blocked",
                "head": "0611fa6",
                "round": 1,
                "gain": 0,
                "targets": ["T14"],
                "edits": [{"component": "reuse"}],
                "method": "reuse",
                "seconds": 30.0,
                "tokens": 1000,
            }]
        },
    }
    dec = search.plan(o, "tests", "0611fa6", 3)
    ctx = search.context(o, dec)
    assert "```rrsi-context" in ctx and "Frontier holistic mode" in ctx


def test_powershell_readonly_inspection_skips_netcap_and_load_line_context_spam():
    import gpu_job

    # Pure read-only PowerShell commands and inline pwsh wrappers must NOT trigger download proxying
    # or per-tool-call machine load spam (~207 chars * 100+ calls/turn).
    assert not gpu_job.downloads([(["Get-Content", "foo.kt"], ["."]), (["Select-Object", "-First", "40"], ["."])])
    assert not gpu_job.downloads([(["Select-String", "-Pattern", "bar", "a.kt"], ["."])])
    assert not gpu_job.downloads([
        (["pwsh", "-Command", "Get-Content foo.kt"], ["."]),
        (["Get-Content", "foo.kt"], ["."]),
    ])
    # Real PowerShell download cmdlets and script files STILL trigger netcap download proxying.
    assert gpu_job.downloads([(["Invoke-WebRequest", "https://example.invalid/"], ["."])])
    assert gpu_job.downloads([(["pwsh", "download.ps1"], ["."])])


def test_frontier_told_trims_stale_retold_history_while_preserving_active_defects():
    from main import oneshot_tell

    o_frontier = {
        "models": {"build": {"model": "codex:gpt-6.3-astra", "effort": "max"}},
        "retold": [
            {"ts": 10.0, "changed": ["R1"], "words": ["old retell 1 " * 200]},
            {"ts": 20.0, "changed": ["R2"], "words": ["old retell 2 " * 200]},
            {"ts": 30.0, "changed": ["R3"], "words": ["latest retell 3"]},
        ],
        "told": [{"text": "active defect symptom", "ts": 40.0, "defect": True}],
    }
    o_compact = {**o_frontier, "models": {"build": {"model": "gemini-3-flash", "effort": ""}}}
    p_front = oneshot_tell.told(o_frontier, "BASE")
    p_comp = oneshot_tell.told(o_compact, "BASE")
    assert "latest retell 3" in p_front and "active defect symptom" in p_front
    assert "old retell 1" not in p_front and "old retell 2" not in p_front
    assert len(p_front) < len(p_comp) / 2


def test_inject_preserves_wiki_guidelines_during_managed_oneshot_roles(tmp_path):
    import os
    import subprocess
    import sys

    root = tmp_path
    wiki, project = root / "wiki", root / "project"
    (wiki / "operator").mkdir(parents=True)
    (wiki / "operator" / "english-progress.md").write_text(
        "---\nscope: operator\nseverity: contract\ntriggers: [\"oneshotprobe\"]\n---\n# English Progress\n규칙. 진행 설명은 영어\n",
        encoding="utf-8",
    )
    (project / ".wiki" / "decisions").mkdir(parents=True)
    (project / ".wiki" / "decisions" / "2026-01-01-d1.md").write_text(
        "---\nscope: project\nseverity: contract\ntriggers: [\"oneshotprobe\"]\n---\n# Project Decision\n왜. 프로젝트 규칙\n",
        encoding="utf-8",
    )
    script = str(oneshot_build.ROOT / "tool" / "inject.py")
    base_env = {**os.environ, "WIKI_ROOT": str(wiki), "TRANSLATE_ENV": str(root / "no.env"),
                "TRANSLATE_CACHE": str(root / "cache.sqlite3")}
    # Managed OneShot role MUST still receive both shared wiki guidelines (e.g. english-progress) and `.wiki/` decisions!
    res_managed = subprocess.run(
        [sys.executable, script, "--project", str(project)],
        input=json.dumps({"prompt": "oneshotprobe trigger", "session_id": "s1"}),
        capture_output=True, text=True, encoding="utf-8",
        env={**base_env, "WIKI_AGENT_ROLE": "build"},
    )
    assert res_managed.returncode == 0
    out_managed = res_managed.stdout
    assert "Project Decision" in out_managed
    assert "English Progress" in out_managed


def test_followup_prelim_review_probe_anchors_to_last_reviewed_head_over_older_built_head(tmp_path):
    import subprocess
    from main import oneshot_review

    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)

    git("init", "-q")
    git("config", "user.email", "test@example.com")
    git("config", "user.name", "Test")
    (repo / "a.txt").write_text("base\n", encoding="utf-8")
    git("add", "a.txt")
    git("commit", "-qm", "base")
    base = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()

    (repo / "a.txt").write_text("built\n", encoding="utf-8")
    git("commit", "-qam", "built")
    built = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()

    (repo / "a.txt").write_text("reviewed\n", encoding="utf-8")
    git("commit", "-qam", "reviewed")
    reviewed = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()

    (repo / "a.txt").write_text("fixed\n", encoding="utf-8")
    git("commit", "-qam", "fixed")
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()

    seen_o = {
        "built_head": built,
        "rrsi": {"history": [{"head": built, "evaluation": {"level": 2}}]},
        "reviews": [{"head": reviewed, "verdict": "refuse"}],
    }
    anchor, label = oneshot_review._probe_anchor(seen_o, repo, base, head)
    assert anchor == reviewed and "last independently reviewed" in label

    # When no review happened after `built_head`, falls back to `built_head`.
    seen_first = {**seen_o, "reviews": []}
    anchor2, label2 = oneshot_review._probe_anchor(seen_first, repo, base, head)
    assert anchor2 == built and "previously verified" in label2


def test_prelim_review_pingpong_cap_promotes_third_same_area_p1_but_never_bypasses_p0_fake_or_hardcoding():
    from main import oneshot_review

    base_o = {
        "review_head": "head3",
        "reviews": [
            {"head": "head1", "verdict": "refuse", "findings": [
                {"severity": "P1", "area": "audience-routing", "location": "a.kt:1", "reason": "edge 1"},
            ]},
            {"head": "head2", "verdict": "refuse", "findings": [
                {"severity": "P1", "area": "audience-routing", "location": "a.kt:2", "reason": "edge 2"},
            ]},
        ],
    }
    # 3rd refusal in the SAME area on a new commit -> promotes to verify+measurement instead of infinite ping-pong.
    third_p1 = {
        "verdict": "refuse", "head": "head3",
        "findings": [{"severity": "P1", "area": "audience-routing", "location": "a.kt:3", "reason": "edge 3"}],
    }
    note = oneshot_review._probe_pingpong_exhausted(base_o, third_p1)
    assert "audience-routing" in note and "실측" in note
    for basis in ("runtime", "integrity", "requirement"):
        strong = {**third_p1["findings"][0], "blocking_basis": basis}
        assert not oneshot_review._probe_pingpong_exhausted(base_o, {**third_p1, "findings": [strong]})

    # Final review (review_head empty) is NEVER capped!
    assert oneshot_review._probe_pingpong_exhausted({**base_o, "review_head": ""}, third_p1) == ""
    # P0, fake, and hardcoding are NEVER bypassed even on round 3!
    assert oneshot_review._probe_pingpong_exhausted(base_o, {
        "verdict": "refuse", "head": "head3",
        "findings": [{"severity": "P0", "area": "audience-routing", "location": "a.kt:3", "reason": "crash"}],
    }) == ""
    assert oneshot_review._probe_pingpong_exhausted(base_o, {
        "verdict": "refuse", "head": "head3",
        "findings": [{"severity": "P1", "area": "audience-routing", "location": "a.kt:3", "fake": "stub", "reason": "mocked"}],
    }) == ""
    assert oneshot_review._probe_pingpong_exhausted(base_o, {
        "verdict": "refuse", "head": "head3",
        "findings": [{"severity": "P1", "area": "audience-routing", "location": "a.kt:3", "reason": "하드코딩 분기"}],
    }) == ""
    # Different new area with < 2 prior refusals is NOT capped!
    assert oneshot_review._probe_pingpong_exhausted(base_o, {
        "verdict": "refuse", "head": "head3",
        "findings": [{"severity": "P1", "area": "new-area", "location": "b.kt:5", "reason": "real bug"}],
    }) == ""


def test_compact_probe_keeps_active_contract_and_only_relevant_retell_details():
    from main import oneshot_review, oneshot_tell

    slices = [{"id": f"S{i}", "modules": [f"M{i}"], "tests": [f"T{i}"], "requirements": [f"R{i}"]}
              for i in (7, 8, 11)]
    design = {"modules": [{"id": f"M{i}", "definition": f"module {i}"} for i in (7, 8, 11)]
              + [{"id": "M1", "definition": "x" * 25000}],
              "tests": [{"id": f"T{i}", "test_name": f"test_{i}", "then": f"behavior {i}"} for i in (7, 8, 11)]}
    reqs = [{"id": f"R{i}", "text": "description", "proof": f"requirement {i}"} for i in (7, 8, 11)]
    for row in slices:
        o = {"active_slice": row["id"], "slices": slices, "design": design,
             "models": {"build": {"model": "codex:gpt-6.3-astra", "effort": "max"}},
             "retold": [{"changed": row["modules"], "words": ["active decision"]},
                        {"changed": ["M1"], "words": ["irrelevant decision"]}]}
        scoped = {**design, "tests": [t for t in design["tests"] if t["id"] in row["tests"]]}
        d, r = oneshot_review._compact_probe_design(o, o, scoped, reqs, {}, "no index")
        i = row["id"][1:]
        assert f"module {i}" in d and f"behavior {i}" in d and f"requirement {i}" in r
        assert "x" * 100 not in d and "retold[1]" in d
        text = oneshot_tell.told(o, "build")
        assert "active decision" in text and "irrelevant decision" not in text and "retold[1]" in text


def test_builder_history_counts_rounds_without_repeating_rulings_and_identical_findings():
    from main import oneshot_review as review

    finding = {"severity": "P1", "area": "source", "location": "a:1", "reason": "same finding"}
    found = {"head": "a", "verdict": "refuse", "findings": [finding]}
    o = {"fix": "review", "reviews": [found] * 3, "rulings": {
        "source": {"by": "arbiter", "keep": "review", "verification": ["specific rule"]}}}
    text = review.rulings_text(o) + review.recurring(o["reviews"], found, [finding])
    combined = search.context(o, search.plan(o, "build", "a", 3), prompt=text) + text
    assert combined.count("specific rule") == 1 and "3 times" in combined and "same finding" not in combined


def test_review_prep_fast_track_requires_frontier_valid_plan_and_no_later_work(tmp_path, monkeypatch):
    from main import oneshot_measure
    from oneshot_fixtures import git

    plan = tmp_path / ".wiki" / "measure.json"
    plan.parent.mkdir(parents=True)
    plan.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(oneshot_measure, "planned", lambda *a, **kw: {"episodes": []})

    o = {
        "review_prep": {"failed": ["T14"]},
        "models": {"build": {"model": "codex:gpt-6.3-astra", "effort": "max"}},
    }
    git(tmp_path, "init", "-q")
    git(tmp_path, "add", ".wiki/measure.json")
    git(tmp_path, "-c", "user.email=test@example.com", "-c", "user.name=Test", "commit", "-qm", "plan")
    head = git(tmp_path, "rev-parse", "HEAD")
    checks = search.junit_result([("C", "test", "f", "passed")], "full")
    def can_track(commit=head, result=checks, **changes):
        state = {**o, **changes}
        return oneshot_build._can_fast_track_review_prep(tmp_path, {"oneshot": state}, state, False,
                                                        tests_head=commit, checks=result)
    assert not can_track()
    pending = {"stage": "build", "head": head, "verdict": "pending",
               "scope": search.scope({**o, "tests_head": head}, "build")}
    o["rrsi"] = {"history": [pending]}
    assert can_track()
    assert not can_track(later=[{"what": "ui"}])
    assert not can_track(models={"build": {"model": "gemini-3-flash", "effort": ""}})
    assert not can_track(result={**checks, "red": [0]}) and not can_track(result=None)
    assert not can_track(rrsi={"history": [{**pending, "stage": "tests"}]})
    assert not can_track(commit="wrong")
    (tmp_path / "app.py").write_text("x = 1", encoding="utf-8")
    assert not can_track()







