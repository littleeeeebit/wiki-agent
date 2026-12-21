"""Step 26c. Real Git with an isolated bare remote, HTTP routes and a local GitHub stand-in."""

import json
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from main import (oneshot, oneshot_build as build, oneshot_contract, oneshot_measure, oneshot_pins,
                  oneshot_publish, oneshot_rescue, oneshot_review, oneshot_slice, oneshot_spec, oneshot_tell, specs)
from oneshot_fixtures import git, o, spec, write
from test_main import no_machine_settings  # noqa: F401
from test_oneshot_build import Turn, measure_plan, report
from test_oneshot_slice import _squash_merge_slice1, save_slice, slice_checkout, sliced  # noqa: F401

REPO = "budget"
API = "/api/oneshot/spec/budget"


def commit(path, message):
    git(path, "add", "-A")
    git(path, "commit", "-qm", message)
    return git(path, "rev-parse", "HEAD")


def active():
    return oneshot_slice.current(spec())


@pytest.fixture
def project(sliced, monkeypatch):  # noqa: F811
    ns = sliced
    remote = ns.remote
    gh = remote.gh

    def github(args, tree):
        if args[2] == "create":
            assert "--draft" in args and args[args.index("--base") + 1] == "main"
            branch = args[args.index("--head") + 1]
            number = len(ns.prs) + 200
            ns.prs[number] = {"branch": branch, "draft": True, "head": git(ns.repo, "rev-parse", f"origin/{branch}")}
            return remote.ok(args, f"https://github.com/o/budget/pull/{number}")
        if args[2] == "edit":
            return remote.ok(args)
        return gh(args, tree)

    monkeypatch.setattr(remote, "gh", github)
    ns.sent = []
    monkeypatch.setattr(build, "send", lambda repo, stage, text: ns.sent.append((oneshot_slice.lane(), stage)))
    monkeypatch.setattr(oneshot_spec, "handoff", lambda *args: None)
    app = FastAPI()
    for module in (oneshot_rescue, oneshot_spec, oneshot_tell):
        app.include_router(module.router)
    with TestClient(app) as client:
        ns.client = client
        yield ns


def monolith(ns):
    tree = ns.tree
    original = spec()
    record = original["oneshot"]
    for key in ("slices", "auto_merge", "active_slice"):
        record.pop(key)
    design = record["design"]
    design.pop("slices")
    original["requirements"].append({"id": "R99", "text": "Shared prerequisite", "depends_on": []})
    original["requirements"][0].setdefault("depends_on", []).append("R99")
    tests, cases, paths = [], [], []
    for i in range(54):
        name, path = f"test_pipeline_{i}", f"tests/contract_{i}.rs"
        tests.append({**design["tests"][i % 3], "id": f"T{i + 1}", "test_name": name})
        cases.append([f"nextest::contract_{i}", name, "" if i % 4 else path])
        paths.append(path)
        write(tree, path, f"#[test]\nfn {name}() {{ assert!(true); }}\n")
    design["tests"] = tests
    write(tree, "docs/design/backend.md", "approved API")
    write(tree, "docs/design/api.yaml", "approved")
    pins = commit(tree, "Pin all pipelines")
    for i in range(1, 4):
        write(tree, f"src/p{i}/worker.rs", f"// pipeline {i}\n")
    stages = [{"id": f"p{i}", "owns": [f"src/p{i}/**"]} for i in range(1, 4)]
    write(tree, ".wiki/measure.json", json.dumps({"smoke": {"stages": stages}}))
    built = commit(tree, "Verified candidate")
    write(tree, "src/p1/worker.rs", "// later change\n")
    last = commit(tree, "Unverified change")
    git(tree, "push", "-qu", "origin", oneshot.BRANCH)
    record.update(stage="build", design_head=pins, tests_head=pins, built_head=built, cases=cases, contract=paths,
                  runner="cargo nextest run", gate="cargo nextest run", pr1={"number": 1, "head": last},
                  reviews=[{"round": 47}], measures=[{"n": 47, "head": built, "owner": {"approve": True}}],
                  told=[{"text": "history"}], answers=[{"area": "earlier"}], rulings={"old": "keep"})
    original["escalations"] = [{"target": "T167"}]
    specs.save(original)
    raw = specs.SPECS.parent / "oneshot" / "spec-budget"
    for name in ("measure/47/report.json", "measure-app/data/ledger.json", "review-47.diff", "answer-design-1"):
        write(raw, name, f"retained {name}")
    ns.history = {p: p.read_bytes() for p in raw.rglob("*") if p.is_file()}
    return spec()


def test_rescue_preview_apply_preserves_history_and_isolates_pins(project):
    ns = project
    before = monolith(ns)
    legacy = before["oneshot"]
    url = API + "/rescue"
    first = ns.client.get(url).json()
    assert not first["blockers"], first
    assert "R99" in first["core"]["requirements"]
    assert first["checkpoint"] == legacy["built_head"] and first["reason"] == "built_head"
    oneshot_spec.saved(REPO, oneshot={"built_head": ""})
    measured = ns.client.get(url).json()
    assert measured["reason"] == "measure" and measured["checkpoint"] == legacy["built_head"]
    assert ns.client.post(url, json={"digest": first["digest"]}).status_code == 409
    oneshot_spec.saved(REPO, oneshot={"measures": []})
    assert ns.client.get(url).json()["checkpoint"] == legacy["tests_head"]
    specs.save(before)
    data = ns.client.post(url, json={"digest": first["digest"]})
    assert data.status_code == 200, data.text
    assert ns.client.post(url, json={"digest": first["digest"]}).status_code == 409
    check_history(ns, before)
    check_partitions(ns, legacy)
    assert ns.sent == [("S1", "build")]
    release_core(ns, legacy)


def release_core(ns, legacy):
    core = active()
    sha, n = core["head"], core["pr"]["number"]
    assert not o().get("auto_merge")
    save_slice(REPO, "S1", stage="review", working=None, review={"head": sha, "verdict": "approve"})
    git(ns.repo, "merge", "--squash", sha)
    main = commit(ns.repo, "Accept core")
    git(ns.repo, "push", "-q", "origin", "main")
    ns.prs[n].update(state="MERGED", merge=main)
    status = ns.client.get(API).json()["oneshot"]
    assert status["screen"]["branch"] == git(ns.tree, "branch", "--show-current") == "oneshot-initial-screen"
    assert git(ns.tree, "rev-parse", "oneshot-initial") == legacy["pr1"]["head"]
    assert active()["id"] == "S2" and active()["stage"] == "tests" and active()["base"] == main
    assert active()["tests_head"] == "" and status["slices"][0]["merge"]["how"] == "human"
    with oneshot_slice.at("S2"):
        current = oneshot_spec.spec_of(REPO)
        assert build._tested_anchor(Path(current["worktree"]), current, current["oneshot"]) == (main, "")
        with pytest.raises(ValueError, match="contract_0.rs"):
            build.check_assignment(current, {"contract": [*active()["contract"], "tests/contract_0.rs"], "config": []})


def check_history(ns, before):
    after, legacy = o(), before["oneshot"]
    assert after["pr1"] is None and after["rescue"]["monolith"]["pr1"] == legacy["pr1"]
    for key in ("reviews", "measures", "rulings", "answers", "told", "contract", "cases", "tests_head", "design"):
        assert after[key] == legacy[key]
    assert spec()["escalations"] == before["escalations"]
    assert {p: p.read_bytes() for p in ns.history} == ns.history
    assert git(ns.tree, "branch", "--show-current") == oneshot.BRANCH
    assert git(ns.tree, "rev-parse", "HEAD") == git(ns.repo, "rev-parse", "origin/oneshot-initial") == legacy["pr1"]["head"]


def check_partitions(ns, legacy):
    first, second, third = o()["slices"]
    tree = Path(first["worktree"])
    assert first["pr"]["branch"] == "oneshot-initial-s1" and ns.prs[first["pr"]["number"]]["draft"]
    assert git(tree, "rev-parse", "HEAD^") == ns.base
    assert first["head"] == first["tests_head"] == git(tree, "rev-parse", "HEAD")
    assert git(tree, "show", "HEAD:src/p1/worker.rs") == "// pipeline 1"
    assert not (tree / "src/p2").exists()
    assert second["status"] == third["status"] == "queued"
    assert sorted(f for row in o()["slices"] for f in row["contract"]) == sorted(legacy["contract"])
    for row in o()["slices"]:
        lane = oneshot_spec.lane_view(spec(), row["id"])
        assert len(oneshot_contract.planned(lane)) == len(row["contract"]) == 18
        assert all((tree / p).exists() == (row == first) for p in row["contract"])
        assert oneshot_pins.pinning(lane["oneshot"]) == (row["tests_head"], row["contract"])
    assert oneshot_spec.lane_view(spec(), "S1")["oneshot"]["measures"] == []
    assert first["cases"] == legacy["cases"][::3]


def test_rescue_rejects_dirty_missing_and_unmapped_without_writes(project):
    ns = project
    before = monolith(ns)
    url = API + "/rescue"
    digest = ns.client.get(url).json()["digest"]
    write(ns.tree, "untracked/input.txt", "not saved")
    reject(ns, digest, "untracked/input.txt")
    (ns.tree / "untracked/input.txt").unlink()
    oneshot_spec.saved(REPO, oneshot={"tests_head": "a" * 40})
    reject(ns, digest, "a" * 40)
    old = before["oneshot"]
    oneshot_spec.saved(REPO, oneshot={"tests_head": old["tests_head"], "cases": old["cases"][:-1]})
    reject(ns, digest, old["contract"][-1])
    cases = [*old["cases"][:-1], ["nextest", "test_unknown", ""]]
    oneshot_spec.saved(REPO, oneshot={"cases": cases})
    reject(ns, digest, "nextest::test_unknown")


def reject(ns, digest, item):
    path = specs.file_of(REPO, oneshot.BRANCH)
    raw = path.read_bytes()
    refs = git(ns.repo, "show-ref")
    result = ns.client.post(API + "/rescue", json={"digest": digest})
    assert result.status_code == 409 and item in result.text, result.text
    assert path.read_bytes() == raw and git(ns.repo, "show-ref") == refs
    assert not (ns.tree.parent / oneshot_rescue.BRANCH).exists()
    assert not ns.remote.calls


def prepare(ns, conflict=False):
    plan = measure_plan(8123)
    plan["metrics"][0]["cost_tier"] = "free_local"
    plan["smoke"]["stages"][0]["owns"] = ["app_s1.py"]
    write(ns.tree, ".wiki/measure.json", json.dumps(plan))
    git(ns.tree, "add", ".wiki/measure.json")
    first = _squash_merge_slice1(ns)
    save_slice(REPO, "S1", verify={"smoke": ["total"], "measure": []})
    tree = Path(active()["worktree"])
    write(tree, "test_second.py", "def test_second(): pass\n")
    if conflict:
        write(tree, "app_s1.py", "VALUE = 2\n")
    before = commit(tree, "Pin the second slice")
    save_slice(REPO, "S2", stage="build", working=None, head=before, tests_head=before,
               cases=[["tests", "test_second", "test_second.py"]], contract=["test_second.py"],
               gate="pytest", runner="pytest", verify={"smoke": [], "measure": []})
    specs.update(REPO, oneshot.BRANCH, done=["pytest"])
    return tree, before, first.squash


def checked_candidate(ns, monkeypatch, expected):
    """Exercise the real pin, regression, publication and review handoffs with deterministic process results."""
    seen = []
    path = Path(active()["worktree"])
    candidate = git(path, "rev-parse", "HEAD")
    cases = [("tests", "test_one", "test_s1.py", "passed")]
    if expected == "S2":
        cases.append(("tests", "test_second", "test_second.py", "passed"))
    verdict = {"ok": True, "head": candidate, "gate_cases": cases}
    monkeypatch.setattr(build, "judged", lambda *a: seen.append("gate") or verdict)
    monkeypatch.setattr(oneshot_measure, "serve_check", lambda *a: "")
    monkeypatch.setattr("main.oneshot_smoke.smoked", lambda *a: seen.append("smoke") or "")
    monkeypatch.setitem(oneshot_spec.ENTRIES, "review", lambda repo: seen.append("review"))
    with oneshot_slice.at(expected):
        run = Turn()
        current = oneshot_spec.spec_of(REPO)
        assert build.fix_turn(path, run, current, "build", report()) is None
        assert not build.built(path, run, current, report())
        oneshot_publish.publish(REPO)
        assert seen == ["gate", "smoke", "review"]
        assert active()["regression"]["ok"] and active()["gate"]["head"] == candidate
        found = {"head": candidate, "verdict": "approve", "findings": []}
        monkeypatch.setattr(build, "merge_begin", lambda repo: None)
        oneshot_review.decided(REPO, oneshot_spec.store(REPO), oneshot_spec.spec_of(REPO), found)()
        assert active()["review"]["head"] == candidate
        assert not ns.prs[active()["pr"]["number"]]["draft"]
    return candidate


def start_owner_fix(ns):
    response = ns.client.post(API + "/tell", json={"defect": True, "text": "R1 is broken in app_s1.py"})
    assert response.status_code == 200, response.text
    fix = active()
    assert fix["slice"] == "S1" and fix["resume_slice"] == "S2"
    assert fix["implicated_by"]["worker"] == "owner"
    assert fix["branch"] == "oneshot-fix-s1-1"
    assert o()["slices"][1]["status"] == "paused"
    assert ns.sent == [("F1", "build")]
    return Path(fix["worktree"])


def test_fix_retry_keeps_its_scope_and_only_the_pr_turn_syncs_pipeline_docs():
    fix = dict(slice="S1", resume_slice="S2", modules=["P1"], implicated_by={"text": "R1 fails"})
    with patch.object(oneshot_spec, "PIPELINE") as pipeline:
        pipeline.sync.return_value = " with pipeline docs"
        retry = build.scoped_turn("build", fix, "retry", {"oneshot": fix})
        assert "S1" in retry and "P1" in retry and "R1 fails" in retry and retry.endswith("retry")
        assert build.scoped_turn("pr", {}, "summary", {"writing": True}) == "summary"
        pipeline.sync.assert_not_called()
        spec = {"oneshot": {}}
        assert build.scoped_turn("pr", {}, "README", spec) == "README with pipeline docs"
        pipeline.sync.assert_called_once_with(spec)


def test_targeted_fix_merges_main_preserves_pins_and_rechecks(project, monkeypatch):
    ns = project
    tree, before, _ = prepare(ns)
    other = measure_plan(8124)
    other["metrics"][0].update(requirements=["R2"], cost_tier="free_local")
    other["smoke"]["stages"][0]["id"] = "second"
    write(ns.repo, ".wiki/measure.json", json.dumps(other))
    main = commit(ns.repo, "Another slice replaces the measurement plan")
    git(ns.repo, "push", "-q", "origin", "main")
    path = start_owner_fix(ns)
    assert git(path, "rev-parse", "HEAD") == active()["tests_head"] == main
    assert oneshot_slice.by_tree(spec(), path)["id"] == "F1"
    assert active()["contract"] == ["test_s1.py"]
    with pytest.raises(ValueError, match="other.py"):
        build.check_scope(path, oneshot_spec.lane_view(spec(), "F1"), ["other.py"])
    write(path, "app_s1.py", "VALUE = 3\n")
    commit(path, "Fix the walking skeleton")
    fixed = checked_candidate(ns, monkeypatch, "F1")
    assert active()["run_cases"] == [["tests", "test_one", "test_s1.py"]]
    assert "run_cases" not in o()
    assert active()["smoke"]["stages"] == ["total"]
    with oneshot_slice.at("F1"):
        build.merge_worker(REPO)
    assert ns.sent == [("F1", "build"), ("S2", "build")]
    assert active()["base"] == active()["slice_base"] == fixed
    assert active()["tests_head"] == before
    assert git(tree, "show", "-s", "--format=%P") == f"{before} {fixed}"
    assert git(tree, "rev-parse", "HEAD") == active()["head"]
    assert not active()["review"] and not active()["gate"]["passed"]
    assert checked_candidate(ns, monkeypatch, "S2") == git(tree, "rev-parse", "HEAD")
    build.recover_slices(REPO, o())
    assert len(o()["fixes"]) == 1 and len(ns.sent) == 2
    assert len([args for args in ns.remote.calls if args[2] == "merge"]) == 1


def test_restart_after_remote_merge_stops_on_conflict_then_resumes_once(project, monkeypatch):
    ns = project
    tree, before, _ = prepare(ns, conflict=True)
    path = start_owner_fix(ns)
    write(path, "app_s1.py", "VALUE = 3\n")
    commit(path, "Upstream resolution")
    fixed = checked_candidate(ns, monkeypatch, "F1")
    number = active()["pr"]["number"]
    save_slice(REPO, "F1", stage="merging", working="merge")
    ns.remote(["gh", "pr", "merge", str(number), "--squash", "--match-head-commit", fixed], path)
    build.recover_slices(REPO, o())
    build.recover_slices(REPO, o())
    assert active()["stopped"]["reason"] == "fix-merge" and "app_s1.py" in active()["stopped"]["detail"]
    assert git(tree, "rev-parse", "HEAD") == before and git(ns.repo, "rev-parse", "main") == fixed
    assert not git(tree, "status", "--porcelain") and len(ns.sent) == 1
    git(tree, "merge", "--no-ff", "--no-edit", "-Xtheirs", fixed)
    result = ns.client.post(API + "/resume", json={})
    assert result.status_code == 200, result.text
    assert ns.client.post(API + "/resume", json={}).status_code == 409
    assert active()["head"] == git(tree, "rev-parse", "HEAD") and not active()["paused"]
    assert len(ns.sent) == 2 and len(o()["fixes"]) == 1


@pytest.mark.parametrize("source", ["edit", "gate"])
def test_turn_routes_to_previous_owner_before_inline_repair(project, source):
    ns = project
    tree, before, _ = prepare(ns)
    with oneshot_slice.at("S2"):
        if source == "edit":
            write(tree, "test_s1.py", "# an upstream file\n")
        failure = {"ok": False, "reason": "regression", "tail": "test_s1.py::test_one failed"}
        with patch.object(build, "start_fix") as start, patch.object(build, "judged", return_value=failure) as gate:
            build.checked(tree, Turn(), spec(), report())()
            assert gate.call_count == int(source == "gate")
            start.assert_called_once_with(REPO, "F1")
        assert active()["implicated_by"]["locations"] == ["test_s1.py"]
        assert git(tree, "rev-parse", "HEAD") == before
        build.recover_slices(REPO, o())
        assert ns.sent == [("F1", "build")]


def test_owner_report_waits_for_inflight_turn_without_steering_it(project):
    ns = project
    tree, _, _ = prepare(ns)
    save_slice(REPO, "S2", working="build")
    with patch.object(oneshot_tell, "steered") as steer:
        assert ns.client.post(API + "/tell", json={"defect": True, "text": "R1 fails"}).status_code == 200
        steer.assert_not_called()
    assert active()["defects_pending"][0]["upstream"] and not ns.sent
    with oneshot_slice.at("S2"):
        build.fix_turn(tree, Turn(), oneshot_spec.spec_of(REPO), "build", "")()
    assert o()["told"][-1]["slice"] == active()["id"] == "F1"
    assert not o()["slices"][1]["defects_pending"]


def test_failed_measurement_keeps_evidence_on_paused_slice(project):
    prepare(project)
    failure = {"n": 17, "status": "failed", "error": "R1", "metrics": []}
    with oneshot_slice.at("S2"):
        oneshot_measure.result(REPO, oneshot_spec.store(REPO), failure)()
    assert active()["implicated_by"]["worker"] == "measure"
    assert not active()["measures"] and o()["slices"][1]["measures"] == [failure]
