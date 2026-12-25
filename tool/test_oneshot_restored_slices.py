"""Tests for restored/pre-merged slices, scoped pre-measure, zero-diff slices, rescue routing and cleanup."""

import subprocess
from pathlib import Path

import pytest

from main import (oneshot_build as build, oneshot_fix, oneshot_measurement_evidence as evidence,
                  oneshot_merge, oneshot_publish, oneshot_rescue, oneshot_review, oneshot_slice, oneshot_spec, specs)
from oneshot_fixtures import git, spec, write
from test_main import no_machine_settings  # noqa: F401
from test_oneshot_build import Turn, told
from test_oneshot_fix_rescue import active, commit, project  # noqa: F401
from test_oneshot_slice import save_slice, slice_checkout, sliced  # noqa: F401

REPO = "budget"


def _squash_merge(repo_path: Path, branch_tree: Path, message: str = "Merge S1") -> str:
    head = git(branch_tree, "rev-parse", "HEAD")
    git(repo_path, "merge", "--squash", head)
    merged = commit(repo_path, message)
    git(repo_path, "push", "-q", "origin", "main")
    return merged


def _setup_rescued_follow_up(ns, *, merge_prod_files=None, s1_smoke=None, s2_tests=None, s2_contract=None):
    """Create a rescued repo with S1 merged onto `main` and S2 cut on `oneshot-initial-s2`."""
    tree = ns.tree
    s1_tree = ns.tree.parent / "oneshot-initial-s1"
    git(ns.repo, "worktree", "add", "-b", "oneshot-initial-s1", str(s1_tree), "main")
    write(s1_tree, "build.gradle.kts", "// shared gradle config\n")
    write(s1_tree, "core/VaultAndSettingsManager.kt", "class VaultAndSettingsManager\n")
    write(s1_tree, "core/WebSanitizerAndCollector.kt", "class WebSanitizerAndCollector\n")
    write(s1_tree, "core/CoreStack.kt", "class CoreStack\n")
    write(s1_tree, "tests/T08SyncTest.kt", "// s1 test\n")
    write(s1_tree, ".wiki/adapter.toml", '[slots]\ngate_cmd = "pytest -q"\n')
    if merge_prod_files:
        for rel, body in merge_prod_files.items():
            write(s1_tree, rel, body)
    s1_head = commit(s1_tree, "Land S1 core and shared sources")
    merged = _squash_merge(ns.repo, s1_tree, "Merge S1")
    s2_tree = ns.tree.parent / "oneshot-initial-s2"
    git(ns.repo, "worktree", "add", "-b", "oneshot-initial-s2", str(s2_tree), merged)
    original = spec()
    design = original["oneshot"]["design"]
    design["modules"] = [
        {"id": "M1", "name": "VaultAndSettingsManager", "depends_on": ["R1"], "calls": []},
        {"id": "M2", "name": "WebSanitizerAndCollector", "depends_on": ["R2", "A1"], "calls": ["M1"]},
        {"id": "M3", "name": "EmptyAdapter", "depends_on": ["R2"], "calls": ["M1"]},
    ]
    design["assumptions"] = [{"id": "A1", "depends_on": ["R2", "R29"]}]
    design["outside"] = [
        {"id": "X1", "target": "web", "does": "fetch", "failure": "stop", "depends_on": ["R1"]},
        {"id": "X10", "target": "rag", "does": "eval", "failure": "stop", "depends_on": ["R29"]},
    ]
    design["tests"] = [
        {"id": "T1", "test_name": "test_s1_vault", "given": "g", "when": "w", "then": "t", "depends_on": ["R1", "M1"]},
        {"id": "T2", "test_name": "test_s2_sanitizer", "given": "g", "when": "w", "then": "t", "depends_on": ["R2", "M2"]},
    ]
    original["requirements"] = [
        {"id": "R1", "text": "vault", "depends_on": []},
        {"id": "R2", "text": "sanitizer", "depends_on": []},
        {"id": "R29", "text": "rag eval", "depends_on": []},
    ]
    s1 = {
        "id": "S1", "title": "VaultAndSettingsManager", "walking_skeleton": True, "modules": ["M1"],
        "requirements": ["R1"], "depends_on": [], "verify": {"smoke": s1_smoke or [], "measure": ["R1", "R2"]},
        "branch": "oneshot-initial-s1", "worktree": str(s1_tree), "base": ns.base, "slice_base": ns.base,
        "status": "merged", "stage": "merged", "head": s1_head, "tests_head": s1_head,
        "contract": ["build.gradle.kts", "tests/T08SyncTest.kt"],
        "cases": [["tests.T08SyncTest", "test_s1_vault", "tests/T08SyncTest.kt"]],
        "runner": "pytest -q --junitxml={report}", "runner_root": "", "gate": {"command": "pytest -q", "passed": True},
        "merge": {"commit": merged, "base": "main", "at": 100.0, "how": "human"},
        "pr": {"number": 2, "head": s1_head, "base": "main"},
        "measures": [{"n": 1, "head": s1_head, "status": "owner", "mode": "owner",
                      "owner": {"approve": True, "note": "ok", "ts": 100.0},
                      "metrics": [{"id": "m1", "ok": True, "requirements": ["R1", "R2"]}]}],
    }
    s2 = {
        "id": "S2", "title": "WebSanitizerAndCollector", "walking_skeleton": False, "modules": ["M2"],
        "requirements": ["R2"], "depends_on": ["S1"], "verify": {"smoke": [], "measure": ["R2"]},
        "branch": "oneshot-initial-s2", "worktree": str(s2_tree), "base": merged, "slice_base": merged,
        "status": "active", "stage": "tests", "head": "", "tests_head": "",
        "tests": ["T2"] if s2_tests is None else s2_tests,
        "contract": ["tests/T02SanitizerTest.kt"] if s2_contract is None else s2_contract,
        "cases": [], "runner": "", "runner_root": "", "gate": None, "measures": [], "reviews": [],
    }
    s3 = {
        "id": "S3", "title": "EmptyAdapter", "walking_skeleton": False, "modules": ["M3"],
        "requirements": ["R2"], "depends_on": ["S1"], "verify": {"smoke": [], "measure": []},
        "branch": "", "worktree": "", "base": "", "slice_base": "", "status": "queued", "stage": "",
        "head": "", "tests_head": "", "tests": [], "contract": [], "cases": [], "measures": [], "reviews": [],
    }
    original["oneshot"].update(
        stage="slices", active_slice="S2", design_head=merged,
        rescue={"at": 50.0, "from_head": s1_head, "from_tests_head": s1_head, "design_head": merged,
                "core": "S1", "follow_ups": ["S2", "S3"], "monolith": {"branch": "oneshot-initial", "head": s1_head}},
        slices=[s1, s2, s3],
    )
    specs.save(original)
    return s1_tree, s2_tree, merged, s1_head, tree


def test_restored_slice_accepts_passing_tests_and_keeps_fresh_red_first(project, monkeypatch):  # noqa: F811
    _, s2_tree, merged, _, _ = _setup_rescued_follow_up(project)
    write(s2_tree, "tests/T02SanitizerTest.kt", "def test_s2_sanitizer(): assert True\n")
    s2_head = commit(s2_tree, "Restore S2 contract test")
    passed = [("tests.T02SanitizerTest", "test_s2_sanitizer", "tests/T02SanitizerTest.kt", "passed")]
    monkeypatch.setattr(build, "junit", lambda *args: passed)
    with oneshot_slice.at("S2"):
        current = oneshot_spec.spec_of(REPO)
        assert "pass immediately" in build.tests_text(current)
        msg = told(["tests/T02SanitizerTest.kt"], config=["build.gradle.kts"])
        assert build.tested(s2_tree, Turn(), current, msg) == ""
        updated = active()
        assert updated["stage"] == "build" and updated["tests_head"] == git(s2_tree, "rev-parse", "HEAD")
        assert s2_head != updated["tests_head"]
        assert updated["cases"] == [["tests.T02SanitizerTest", "test_s2_sanitizer", "tests/T02SanitizerTest.kt"]]

    # Guardrail 1: fresh non-rescue slice STILL rejects initially passing test.
    raw = spec()
    raw["oneshot"].pop("rescue")
    save_slice(REPO, "S2", stage="tests", tests_head="", cases=[])
    specs.save({**raw, "oneshot": {**raw["oneshot"], "rescue": None}})
    save_slice(REPO, "S2", stage="tests", tests_head="", cases=[])
    with oneshot_slice.at("S2"):
        why = build.tested(s2_tree, Turn(), oneshot_spec.spec_of(REPO), told(["tests/T02SanitizerTest.kt"]))
        assert "아직 구현이 없는데 통과하는 테스트는 아무것도 확인하지 않는다" in why
    assert merged


def test_restored_slice_rejects_skipped_prod_edits_and_other_contract(project, monkeypatch):  # noqa: F811
    _, s2_tree, _, _, _ = _setup_rescued_follow_up(project)
    write(s2_tree, "tests/T02SanitizerTest.kt", "def test_s2_sanitizer(): assert True\n")
    commit(s2_tree, "Restore S2 test")
    with oneshot_slice.at("S2"):
        current = oneshot_spec.spec_of(REPO)
        # Skipped test is still refused.
        monkeypatch.setattr(build, "junit", lambda *args: [
            ("tests.T02SanitizerTest", "test_s2_sanitizer", "tests/T02SanitizerTest.kt", "skipped")])
        assert "건너뛴" in build.tested(s2_tree, Turn(), current, told(["tests/T02SanitizerTest.kt"]))

        # Shared config in `config` is allowed; S1's contract test file is STILL rejected.
        monkeypatch.setattr(build, "junit", lambda *args: [
            ("tests.T02SanitizerTest", "test_s2_sanitizer", "tests/T02SanitizerTest.kt", "passed")])
        with pytest.raises(ValueError, match="T08SyncTest.kt"):
            build.check_assignment(current, {"contract": ["tests/T02SanitizerTest.kt", "tests/T08SyncTest.kt"],
                                             "config": []})
        build.check_assignment(current, {"contract": ["tests/T02SanitizerTest.kt"], "config": ["build.gradle.kts"]})

        # Sneak edit to production file blocks acceptance of passing tests.
        write(s2_tree, "core/WebSanitizerAndCollector.kt", "class WebSanitizerAndCollector { val hacked = true }\n")
        why = build.tested(s2_tree, Turn(), current, told(["tests/T02SanitizerTest.kt"]))
        assert "아직 구현이 없는데 통과하는 테스트는 아무것도 확인하지 않는다" in why


def test_zero_test_slice_inherits_runner_and_already_landed_completes_without_pr(project, monkeypatch):  # noqa: F811
    _setup_rescued_follow_up(project)
    save_slice(REPO, "S2", status="merged", stage="merged",
               merge={"commit": active()["base"], "base": "main", "at": 200.0, "how": "human"})
    oneshot_spec.saved(REPO, oneshot={"active_slice": "S3"})
    with oneshot_slice.at("S3"):
        assert build.begin_slice(REPO, "S3")
        s3 = oneshot_slice.current(spec())
        assert s3["stage"] == "build" and s3["runner"] == "pytest -q --junitxml={report}"
        assert s3["tests_head"] == s3["slice_base"]
        s3_tree = Path(s3["worktree"])
        assert "no pinned planned contract cases" in build.build_text(oneshot_spec.spec_of(REPO))
        assert build.declared(s3_tree, told([]), allow_empty_contract=True)["contract"] == []

        # Simulate build pass with zero diff (HEAD == slice_base) and no PR created.
        base = s3["slice_base"]
        save_slice(REPO, "S3", stage="measure", head=base, working=None,
                   gate={"command": "pytest -q", "head": base, "passed": True, "at": 201.0, "cases": 0},
                   regression={"head": base, "ok": True, "cases": 1},
                   smoke={"head": base, "at": 201.0, "stages": []})
        called = []
        monkeypatch.setattr(oneshot_publish, "published", lambda *a: (_ for _ in ()).throw(AssertionError("no PR")))
        monkeypatch.setitem(oneshot_spec.ENTRIES, "review", lambda r: called.append(r))
        oneshot_publish.publish(REPO)
        assert called == [REPO] and oneshot_slice.current(spec())["stage"] == "review"
        prompt = oneshot_review.review_text(oneshot_spec.spec_of(REPO), base, "diff")
        assert "zero changes" in prompt

        # After review approval, merge_worker completes with how=already_landed and unlocks screen.
        save_slice(REPO, "S3", status="review", stage="review", review={"verdict": "approve", "head": base})
        monkeypatch.setattr(build, "_gh_view", lambda *a: (_ for _ in ()).throw(AssertionError("no gh call")))
        build.merge_worker(REPO)
        s3_after = oneshot_slice.find(spec(), "S3")
        assert s3_after["status"] == "merged" and s3_after["merge"]["how"] == "already_landed"
        assert s3_after.get("pr") is None
        assert oneshot_spec.raw(REPO)["oneshot"].get("screen")


def test_scoped_pre_measure_and_measurement_reuse_rules(project, tmp_path):  # noqa: F811
    _, s2_tree, merged, s1_head, _ = _setup_rescued_follow_up(project)
    plan = {"pre_measure": [{"id": "rag-evaluation", "calls": ["X10"], "requirements": ["R29"], "env": [],
                             "artifacts": [{"id": "rep", "path": "r.json", "kind": "json", "required": True}]}]}
    # S2 does not own X10 or R29 -> pre_problem ignores rag-evaluation even when code changes.
    with oneshot_slice.at("S2"):
        s2_spec = oneshot_spec.spec_of(REPO)
        assert evidence.slice_pre_measures(s2_spec, plan) == []
        assert evidence.pre_problem(s2_spec, tmp_path, plan) == ""
        # Only test file added -> production unchanged -> reuses S1's approved measurement.
        write(s2_tree, "tests/T02SanitizerTest.kt", "def test_s2_sanitizer(): assert True\n")
        s2_head = commit(s2_tree, "Add S2 test only")
        reused = evidence.reusable_measurement(s2_spec, s2_tree, s2_head)
        assert reused is not None and reused[0]["id"] == "S1" and reused[1]["head"] == s1_head
        # Changing 1 line in production code invalidates reuse.
        write(s2_tree, "core/WebSanitizerAndCollector.kt", "class WebSanitizerAndCollector { val v = 2 }\n")
        changed_head = commit(s2_tree, "Change production code")
        assert evidence.reusable_measurement(s2_spec, s2_tree, changed_head) is None
    assert merged


def test_unscoped_rescued_core_ownership_avoids_false_s1_fix(project):  # noqa: F811
    _, s2_tree, _, _, _ = _setup_rescued_follow_up(project)
    with oneshot_slice.at("S2"):
        s2_spec = oneshot_spec.spec_of(REPO)
        owners = oneshot_fix.ownership(specs.sh, s2_tree, s2_spec)
        assert "core/VaultAndSettingsManager.kt" in owners
        assert "tests/T08SyncTest.kt" in owners
        assert "core/WebSanitizerAndCollector.kt" not in owners
        assert "core/CoreStack.kt" not in owners
        assert oneshot_fix.implicated(s2_spec, owners, "failed in WebSanitizerAndCollector.kt (R2)", ()) == {}
        hit = oneshot_fix.implicated(s2_spec, owners, "failed in core/VaultAndSettingsManager.kt", ())
        assert "S1" in hit


def test_rescue_destination_matches_pr670_all_modules_ready():
    rows = {
        "S1": {"id": "S1", "modules": ["M1"], "depends_on": []},
        "S2": {"id": "S2", "modules": ["M2"], "depends_on": ["S1"]},
        "S3": {"id": "S3", "modules": ["M3"], "depends_on": ["S1", "S2"]},
    }
    assert oneshot_rescue.destination(rows, {"R8", "M1", "M2", "M3"}) == "S3"
    assert oneshot_rescue.destination(rows, {"R1", "M1"}) == "S1"
    assert oneshot_rescue.destination(rows, set()) == "S1"


def test_merge_ready_allows_already_landed_without_auto_merge_or_pr():
    head = "a" * 40
    s = {"status": "review", "head": head, "base": head, "review": {"verdict": "approve", "head": head},
         "gate": {"head": head, "passed": True}, "regression": {"head": head, "ok": True},
         "smoke": {"head": head, "stages": []}, "verify": {"smoke": [], "measure": []}}
    facts = {"moved": "", "gh": {}, "draft": False, "already_landed": True,
             "base_now": head, "verifying": False, "measured": False}
    assert oneshot_merge.ready({"oneshot": {"run": "r1"}}, s, facts) == ""
    assert "작업트리가" in oneshot_merge.ready({"oneshot": {"run": "r1"}}, s, {**facts, "moved": "dirty"})
    assert "승인하지 않았다" in oneshot_merge.ready({"oneshot": {"run": "r1"}}, {**s, "review": {}}, facts)


def test_drop_worktree_handles_windows_filename_too_long_only_when_clean(project, monkeypatch):  # noqa: F811
    _, s2_tree, _, _, _ = _setup_rescued_follow_up(project)
    real_sh = specs.sh

    def fake_sh(cmd, cwd, timeout=None):
        if cmd[:3] == ["git", "worktree", "remove"]:
            return subprocess.CompletedProcess(cmd, 1, "", "error: failed to delete: Filename too long")
        return real_sh(cmd, cwd, timeout) if timeout is not None else real_sh(cmd, cwd)

    monkeypatch.setattr(specs, "sh", fake_sh)
    monkeypatch.setattr(build.os, "name", "nt")
    # Dirty worktree MUST NOT be force-deleted.
    write(s2_tree, "dirty.txt", "keep")
    notes_dirty = build._drop_worktree(project.repo, {"worktree": str(s2_tree)})
    assert notes_dirty and s2_tree.exists()
    (s2_tree / "dirty.txt").unlink()
    # Clean worktree IS removed and pruned cleanly.
    notes_clean = build._drop_worktree(project.repo, {"worktree": str(s2_tree)})
    assert notes_clean == [] and not s2_tree.exists()


def test_recover_slices_resets_merging_without_pr_without_gh(project, monkeypatch):  # noqa: F811
    _setup_rescued_follow_up(project)
    save_slice(REPO, "S2", stage="merging", status="merging", working="merge", pr=None, stopped=None)
    monkeypatch.setattr(build, "_gh_view", lambda *a: (_ for _ in ()).throw(AssertionError("no gh call")))
    build.recover_slices(REPO, oneshot_spec.raw(REPO)["oneshot"])
    s2 = oneshot_slice.find(spec(), "S2")
    assert s2["stage"] == "review" and s2["working"] is None
    assert (s2.get("stopped") or {}).get("reason") == "merge"


def test_hook_generated_wiki_gitignore_and_untracked_indexes_stay_clean(project):  # noqa: F811
    from common import indexes

    _, s2_tree, merged, _, _ = _setup_rescued_follow_up(project)
    test_rel = "tests/T02SanitizerTest.kt"
    write(s2_tree, test_rel, "def test_s2_sanitizer(): assert True\n")
    commit(s2_tree, "Restore S2 contract test")
    write(s2_tree, ".wiki/.gitignore", "trajectory.jsonl\n")
    corpus_text = '{"docs": []}\n'
    write(s2_tree, ".wiki/corpus.json", corpus_text)
    indexes.record(s2_tree, {".wiki/corpus.json": corpus_text}, indexes.head(s2_tree))
    assert specs.status(s2_tree).stdout == ""
    moved = build._real_changed(s2_tree, merged)
    assert moved == [test_rel]
    with oneshot_slice.at("S2"):
        assert build._restored_premerged_base(s2_tree, oneshot_spec.spec_of(REPO), merged, moved,
                                              {"contract": [test_rel], "config": []}) is True

    # Editing either file beyond hook output marks the worktree dirty and visible to `_real_changed`.
    write(s2_tree, ".wiki/.gitignore", "trajectory.jsonl\nextra\n")
    assert specs.dirty(s2_tree)
    assert ".wiki/.gitignore" in build._real_changed(s2_tree, merged)
    write(s2_tree, ".wiki/.gitignore", "trajectory.jsonl\n")
    assert not specs.dirty(s2_tree)
    write(s2_tree, ".wiki/corpus.json", '{"docs": ["hand edited"]}\n')
    assert specs.dirty(s2_tree)
    assert ".wiki/corpus.json" in build._real_changed(s2_tree, merged)
