"""Step 26c. Real Git with an isolated bare remote, HTTP routes and a local GitHub stand-in."""

import json
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from main import (oneshot, oneshot_build as build, oneshot_contract, oneshot_fix, oneshot_measure, oneshot_pins,
                  oneshot_publish, oneshot_rescue, oneshot_review, oneshot_slice, oneshot_spec, oneshot_stuck,
                  oneshot_switch, oneshot_tell, specs)
from oneshot_fixtures import git, o, spec, write
from test_main import no_machine_settings  # noqa: F401
from test_oneshot_build import Turn, measure_plan, report
from test_oneshot_slice import _squash_merge_slice1, save_slice, slice_checkout, sliced  # noqa: F401
from test_oneshot_switch import AFTER, BEFORE, logins  # noqa: F401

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
    for module in (oneshot_rescue, oneshot_spec, oneshot_tell, oneshot_measure, oneshot_switch, oneshot_stuck):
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


def test_stopped_slice_controls_use_the_displayed_worker(project, logins, monkeypatch):  # noqa: F811
    oneshot_spec.saved(REPO, oneshot={"models": BEFORE})
    monkeypatch.setattr(oneshot_switch, "logged_in", lambda who: False)
    save_slice(REPO, "S1", stage="build", stopped={"reason": "provider", "provider": "claude"})
    view = project.client.get(API).json()
    assert view["switchable"] and view["lost"]["provider"] == "claude"
    switched = project.client.post(API + "/models", json=AFTER)
    assert switched.status_code == 200, switched.text
    assert o()["models"] == AFTER and active()["stopped"]["reason"] == "provider"
    save_slice(REPO, "S1", stopped={"reason": "design_input", "review_key": "q", "detail": "Choose"})
    assert project.client.get(API).json()["design_review"] == "q"
    kept = project.client.post(API + "/design-review", json={"key": "q", "keep": True})
    assert kept.status_code == 200 and active()["stopped"]["reason"] == "result_kept"
    save_slice(REPO, "S1", stopped={"reason": "asked", "turn": "t1"})
    monkeypatch.setattr(oneshot_tell, "start", lambda store: None)
    answer = {"turn": "t1", "text": "yes", "asked": [{"question": "Include fees?", "answer": "yes"}]}
    assert project.client.post(API + "/tell", json=answer).status_code == 200
    assert active()["tell_pending"][0]["answers"] == "t1" and not o().get("tell_pending")


def test_active_lane_owns_detail_and_rail(project):
    """The same worker, stop or owner decision must reach both reads, even beside a screen."""
    write(oneshot.RUNS, "run.json", json.dumps({"spec": {"repo": REPO}}))
    for sid in ("S1", "F1"):
        if sid == "F1":
            prepare(project)
            start_owner_fix(project)
            assert o()["screen"]
        tree = active()["worktree"]
        head = git(Path(tree), "rev-parse", "HEAD")
        for stage, working, reason in [
            ("tests", "tests", ""), ("build", "build", ""), ("review", "review", ""),
            ("build", None, "maintenance"), ("build", None, "asked"),
            ("measure", "measure", ""), ("measure", None, ""), ("conflict", None, ""),
        ]:
            if sid == "F1" and stage not in ("measure", "conflict"):
                continue
            stopped = {"reason": reason, "detail": "waiting"} if reason else None
            live = {"role": "build", "turn": 1} if working == "build" else None
            save_slice(REPO, sid, stage=stage, working=working, stopped=stopped, inflight=live,
                       head=head, reviews=[{"head": head}], conflicts=[{"key": "sum"}])
            detail = project.client.get(API).json()
            row, = project.client.get("/api/oneshot-specs").json()["specs"]
            for view in (detail, row):
                assert (view["active_slice"], view["stage"], view["working"]) == (sid, stage, working)
                assert view["stopped"] == stopped
                assert view["waits"] == (not working and not stopped)
            assert detail["worktree"] == tree and detail["oneshot"].get("inflight") == live
            assert oneshot_spec.recorded(tree)
            if reason == "maintenance":
                assert detail["maintenance"]["can_resume"]
            if stage == "measure":
                assert detail["measure"]["head"] == head
            if stage == "conflict":
                assert detail["oneshot"]["reviews"][-1]["head"] == head
                assert detail["oneshot"]["conflicts"] == [{"key": "sum"}]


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
    core = active()
    for view in (data.json(), ns.client.get(API).json()):
        assert view["working"] == "build" and view["worktree"] == core["worktree"]
        assert view["oneshot"]["reviews"] == [] and view["oneshot"]["measures"] == []
    save_slice(REPO, "S1", stage="measure", working=None)
    measurement = ns.client.get(API).json()["measure"]
    assert measurement["head"] == core["head"] != legacy["built_head"]
    assert measurement["pr"] == core["pr"] and measurement["runs"] == []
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


def test_rescue_orders_core_and_follow_ups_by_calls(project):
    record = monolith(project)
    design = record["oneshot"]["design"]
    design["modules"] = [
        dict(id=f"M{i}", name=f"p{i}", depends_on=[f"R{min(i, 2)}"],
             calls=[f"M{i - 1}"] if i > 1 else []) for i in (3, 2, 1)]
    for test in design["tests"]:
        test["depends_on"] = [d.replace("P", "M") for d in test["depends_on"]]
    specs.save(record)
    url = API + "/rescue"
    plan = project.client.get(url).json()
    assert not plan["blockers"]
    assert plan["core"]["modules"] == ["M1"]
    assert [(r["modules"], r["depends_on"]) for r in plan["follow_ups"]] == [
        (["M2"], ["S1"]), (["M3"], ["S2"])]
    rows = [plan["core"], *plan["follow_ups"]]
    shuffled = {r["id"]: r for r in reversed(rows)}
    assert oneshot_rescue.ordered_slices(shuffled, design, record["requirements"]) == rows
    chosen = project.client.get(url, params={"core": ["M2", "M1"]}).json()
    assert not chosen["blockers"] and chosen["core"]["modules"] == ["M1", "M2"]
    assert project.client.get(url, params={"core": ["M2"]}).json()["blockers"]


def test_failed_checkpoint_rolls_back_and_allows_retry(project, monkeypatch):
    ns = project
    before = monolith(ns)
    url = API + "/rescue"
    digest = ns.client.get(url).json()["digest"]
    worktrees = git(ns.repo, "worktree", "list", "--porcelain")
    # Each retry must work on the very same checkout and preview as the failed attempt.
    for fault in ("checkout", "commit", "inventory", "save", "notification"):
        fail_checkpoint(ns, monkeypatch, fault, digest)
        assert git(ns.repo, "worktree", "list", "--porcelain") == worktrees, fault
        assert spec() == before and all(p.read_bytes() == content for p, content in ns.history.items()), fault
        retry = ns.client.get(url).json()
        assert not retry["blockers"] and retry["digest"] == digest, fault


def fail_checkpoint(ns, monkeypatch, fault, digest):
    original = oneshot_rescue.git

    def fail_git(tree, *args):
        if fault in args:
            raise ValueError(fault)
        return original(tree, *args)

    def fail_save(*args, **kwargs):
        raise OSError(fault)

    with monkeypatch.context() as m:
        m.setattr(oneshot_rescue, "git", fail_git)
        if fault == "inventory":
            m.setattr(specs, "dirty", lambda tree: tree.name == oneshot_rescue.BRANCH)
        if fault == "save":
            m.setattr(oneshot_spec, "saved", fail_save)
        if fault == "notification":
            m.setattr(specs, "publish", fail_save)
        reject(ns, digest, oneshot_rescue.BRANCH if fault == "inventory" else fault)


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


@pytest.fixture
def dependent(project):
    """Two committed owners without smoke globs, with a third slice working on their combined result."""
    ns = project
    raw = spec()
    state = raw["oneshot"]
    state.update(stage="build", active_slice="S3")
    write(ns.tree, "app_s1.py", "VALUE = 0\n")
    commit(ns.tree, "Existing source")
    for i, row in enumerate(state["slices"][:2], 1):
        name = f"test_s{i}.py"
        write(ns.tree, f"app_s{i}.py", f"VALUE = {i}\n")
        write(ns.tree, name, "def test_value(): pass\n")
        head = commit(ns.tree, f"Implement slice {i}")
        row.update(status="merged", stage="merged", merge={"commit": head}, contract=[name],
                   gate={"command": "pytest"}, verify={"smoke": [], "measure": []})
    git(ns.repo, "merge", "--ff-only", head)
    state["slices"][2].update(stage="build", status="active", requirements=["R3"], worktree=str(ns.tree),
                              branch=oneshot.BRANCH, head=head, slice_base=head, base=head, tests_head=head)
    specs.save(raw)
    return ns


def test_passing_references_and_local_failures_stay_in_the_slice(dependent):
    with oneshot_slice.at("S3"):
        current = oneshot_spec.spec_of(REPO)
        for stage in ("tests", "build"):
            for report_text in ("Implemented P3 calling P1", "R1 and app_s1.py verified", "test_s1.py passed",
                                "P1 and P2 are dependencies", "No failures in test_s1.py", "Added regression tests for P1"):
                assert build.fix_turn(dependent.tree, Turn(), current, stage, report_text) is None
        why = "test_s1.py PASSED\ntest_s2.py PASSED\nFAILED test_local.py::test_total"
        assert build.failed_check_fix(current, "build", why, None) is None
        assert active()["id"] == "S3" and not o().get("fixes")
        with pytest.raises(ValueError, match="test_local.py"):
            build.failed_check_fix(current, "build", why + "\nFAILED test_s1.py\nFAILED test_s2.py", None)
        assert build.failed_check_fix(current, "build", why + "\nFAILED test_s1.py::test_value", None)
        assert active()["slice"] == "S1"


def test_no_smoke_scope_uses_modified_sources_and_named_additions(dependent):
    assert build.owner_fix(REPO, "R1 fails")
    current = oneshot_spec.lane_view(spec(), "F1")
    changed = ["app_s1.py", "app_s1_helper.py", "tests/test_s1_regression.py",
               "other.py", "app_s2.py", "tests/test_s2_regression.py", "tests/test_other.py", ".wiki/app_s1.py"]
    assert oneshot_fix.scope(specs.sh, dependent.tree, current, changed) == sorted(changed[3:])


def test_busy_owner_rejects_ambiguous_report_before_queue_or_halt(dependent):
    save_slice(REPO, "S3", stage="measure", working="measure")
    with patch.object(oneshot_tell, "halt_measurement") as halt:
        response = dependent.client.post(API + "/tell", json={"defect": True, "text": "R1 and R2 fail"})
        assert response.status_code == 409 and "S1" in response.text and "S2" in response.text
        halt.assert_not_called()
    assert not active().get("defects_pending") and not o().get("fixes")


def test_stale_ambiguous_queue_stops_once_with_owner_evidence(dependent):
    """Every handoff consumes an invalid legacy entry once, preserving its text in the stop."""
    word = {"upstream": True, "text": "R1 and R2 fail"}
    with oneshot_slice.at("S3"):
        store = oneshot_spec.store(REPO)
        for handoff in (lambda: oneshot_tell.handoff(store), lambda: oneshot_tell.diverted(store, "build"),
                        lambda: oneshot_measure.result(REPO, store, {"status": "failed"})(),
                        lambda: oneshot_review.decided(REPO, store, oneshot_spec.spec_of(REPO), {"verdict": "approve"})(),
                        lambda: build.fix_turn(dependent.tree, Turn(), oneshot_spec.spec_of(REPO), "build", "")()):
            store.put(working="build", stopped=None, defects_pending=[word])
            assert handoff()
            assert word["text"] in active()["stopped"]["detail"]
            assert not active()["working"] and not active()["defects_pending"]
            assert build.pending_fix(REPO) is None


def test_measurement_decline_rejects_ambiguity_then_returns_fix_lane(dependent, monkeypatch):
    head = active()["head"]
    last = dict(n=1, head=head, mode="owner", status="owner")
    save_slice(REPO, "S3", stage="measure", measures=[last])
    monkeypatch.setattr(oneshot_measure, "planned", lambda *a: {"inputs": []})
    monkeypatch.setattr(oneshot_measure, "env_of", lambda *a: ({}, {}))
    url = API + "/measure/decide"
    request = dict(head=head, n=1, approve=False)
    ambiguous = dependent.client.post(url, json=dict(request, note="R1 and R2 fail"))
    assert ambiguous.status_code == 409 and active()["measures"] == [last]
    response = dependent.client.post(url, json=dict(request, note="R1 fails"))
    assert response.status_code == 200, response.text
    assert response.json()["oneshot"]["active_slice"] == active()["id"] == "F1"
    assert o()["slices"][2]["measures"][-1]["owner"]["note"] == "R1 fails"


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
        assert "test_s1_regression" in retry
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
    write(path, "tests/test_s1_regression.py", "from app_s1 import VALUE\n\ndef test_fixed(): assert VALUE == 3\n")
    commit(path, "Fix the walking skeleton")
    fixed = checked_candidate(ns, monkeypatch, "F1")
    view = ns.client.get(API).json()
    assert view["active_slice"] == "F1" and view["oneshot"]["slices"][1]["status"] == "paused"
    fix = view["oneshot"]["fixes"][0]
    assert fix["pr"]["url"] == f"https://github.com/o/budget/pull/{fix['pr']['number']}"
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
