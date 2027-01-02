"""Regression tests for slice-scoped measurement, calls-first attribution, and general fix-slice scope."""

import json
import subprocess
from pathlib import Path

import pytest

from main import (oneshot_budget_view as budget_view, oneshot_build as build, oneshot_fix, oneshot_measure as measure,
                  oneshot_measure_episodes as ep_mod, oneshot_measure_scope as mscope,
                  oneshot_pins, oneshot_preflight, oneshot_review, oneshot_slice, oneshot_smoke, oneshot_spec, specs)
from oneshot_fixtures import git, spec, write
from test_main import no_machine_settings  # noqa: F401
from test_oneshot_build import Turn, measure_plan
from test_oneshot_fix_rescue import commit, project  # noqa: F401
from test_oneshot_slice import save_slice, slice_checkout, sliced  # noqa: F401

REPO = "budget"


def _sh(cmd, cwd, timeout=120):
    return subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=timeout)


def _portal_plan() -> dict:
    return {
        "clips": True,
        "listen": {"silent": "text only"},
        "watch": {"no_video": "text only"},
        "app": {"run": {"folder": "dist", "program": "app.exe", "args": [], "cwd": ".", "env": {}},
                "health": "http://127.0.0.1:18731/health", "seconds": 60},
        "measure": {"command": "scripts/measure.ps1 {out}"},
        "inputs": [],
        "during": [],
        "metrics": [
            {"id": "book_metadata_filled", "what": "meta", "unit": "", "requirements": ["R1"],
             "calls": ["X1", "X3"], "pass": {"op": "==", "value": True}, "person": False, "cost_tier": "paid_external"},
            {"id": "catalog_exact_match_first", "what": "catalog", "unit": "", "requirements": ["R2"],
             "calls": ["X2"], "pass": {"op": "==", "value": True}, "person": False, "cost_tier": "paid_external"},
            {"id": "recommendation_cards_ready", "what": "cards", "unit": "", "requirements": ["R4", "R9"],
             "calls": ["X1", "X2", "X3"], "pass": {"op": "==", "value": True}, "person": False, "cost_tier": "paid_external"},
            {"id": "embedding_api_probe", "what": "embed", "unit": "", "requirements": ["R21"],
             "calls": ["X4"], "pass": {"op": "==", "value": True}, "person": False, "cost_tier": "paid_external"},
            {"id": "municipal_portal_structured", "what": "portal", "unit": "", "requirements": ["R11"],
             "calls": ["X5"], "pass": {"op": "==", "value": True}, "person": False, "cost_tier": "paid_external"},
            {"id": "wifi_sync_merges_clean", "what": "sync", "unit": "", "requirements": ["R8"],
             "calls": ["X6"], "pass": {"op": "==", "value": True}, "person": False, "cost_tier": "paid_external"},
        ],
        "episodes": [
            {"id": "core", "what": "core", "metrics": ["book_metadata_filled", "catalog_exact_match_first",
             "recommendation_cards_ready", "embedding_api_probe"], "minutes": 10,
             "evaluation": {"target": "text", "criteria": ["ok"]}},
            {"id": "portal_sync", "what": "portal", "metrics": ["municipal_portal_structured",
             "wifi_sync_merges_clean"], "minutes": 10},
        ],
        "chapters": [
            {"id": "reading", "title": "Reading", "episode": "core", "depends_on": [],
             "owns": ["core/src/jvmMain/**"], "metrics": ["book_metadata_filled"]},
            {"id": "catalog", "title": "Catalog", "episode": "core", "depends_on": [],
             "owns": ["core/src/jvmMain/**"], "metrics": ["catalog_exact_match_first"]},
            {"id": "recommend", "title": "Recommend", "episode": "core", "depends_on": ["reading"],
             "owns": ["core/src/jvmMain/**"], "metrics": ["recommendation_cards_ready"]},
            {"id": "embedding", "title": "Embedding", "episode": "core", "depends_on": [],
             "owns": ["core/src/jvmMain/**"], "metrics": ["embedding_api_probe"]},
            {"id": "municipal", "title": "Municipal", "episode": "portal_sync", "depends_on": [],
             "owns": ["core/src/jvmMain/**"], "metrics": ["municipal_portal_structured"]},
            {"id": "wifi-sync", "title": "Sync", "episode": "portal_sync", "depends_on": [],
             "owns": ["core/src/jvmMain/**"], "metrics": ["wifi_sync_merges_clean"]},
        ],
        "smoke": {"input": {"command": "echo in"}, "stages": [
            {"id": "record", "owns": ["core/src/jvmMain/kotlin/app/WebSanitizerAndCollector.kt"],
             "command": "echo ok", "minutes": 5},
        ]},
    }


def _setup_rescued_portal_repo(ns, *, merge_s5_s6: bool = False):
    plan = _portal_plan()
    s1_tree = ns.tree.parent / "oneshot-initial-s1"
    git(ns.repo, "worktree", "add", "-b", "oneshot-initial-s1", str(s1_tree), "main")
    for rel, body in {
        "core/src/jvmMain/kotlin/app/VaultAndSettingsManager.kt": "class VaultAndSettingsManager\n",
        "core/src/jvmMain/kotlin/app/MunicipalAutomation.kt": "class MunicipalAutomation\n",
        "core/src/jvmMain/kotlin/app/MichuholPortal.kt": "class MichuholPortal\n",
        "core/src/jvmMain/kotlin/app/JvmSupport.kt": "class JvmSupport\n",
        "core/src/jvmMain/kotlin/app/LibraryCatalogAndLoanService.kt": "class LibraryCatalogAndLoanService\n",
        "core/src/jvmMain/kotlin/app/WebSanitizerAndCollector.kt": "class WebSanitizerAndCollector\n",
        "core/src/jvmTest/kotlin/app/contract/T12MunicipalPortalTest.kt": "// frozen T12\n",
        "core/src/jvmTest/kotlin/app/contract/T01SaveReadBookTest.kt": "// frozen T01\n",
        "core/src/jvmTest/kotlin/app/core/EmbeddingProviderTest.kt": "// frozen in core dir\n",
        "core/src/jvmTest/kotlin/app/core/MichuholPortalTest.kt": "// non-frozen unit test\n",
        "core/src/jvmTest/kotlin/app/core/UnrelatedTest.kt": "// unrelated unit test\n",
        "android/src/Main.kt": "class AndroidMain\n",
        ".wiki/measure.json": json.dumps(plan, ensure_ascii=False),
        ".wiki/adapter.toml": '[slots]\ngate_cmd = "pytest -q"\n',
    }.items():
        write(s1_tree, rel, body)
    s1_head = commit(s1_tree, "Land rescued S1 core")
    git(ns.repo, "merge", "--squash", s1_head)
    merged_s1 = commit(ns.repo, "Merge S1")
    git(ns.repo, "push", "-q", "origin", "main")

    f1_tree = ns.tree.parent / "oneshot-fix-s1-1"
    git(ns.repo, "worktree", "add", "-b", "oneshot-fix-s1-1", str(f1_tree), merged_s1)

    original = spec()
    original["requirements"] = [
        {"id": rid, "text": rid, "depends_on": []} for rid in ("R1", "R2", "R4", "R8", "R9", "R11", "R21")
    ]
    design = original["oneshot"]["design"]
    design["modules"] = [
        {"id": "M1", "name": "VaultAndSettingsManager", "depends_on": ["R8", "R9", "R11", "R21"], "calls": []},
        {"id": "M2", "name": "WebSanitizerAndCollector", "depends_on": ["R1", "R4"], "calls": ["X1"]},
        {"id": "M4", "name": "EmbeddingAndSeparatedIndex", "depends_on": ["R21"], "calls": ["X4"]},
        {"id": "M5", "name": "LibraryCatalogAndLoanService", "depends_on": ["R2", "R9"], "calls": ["X2"]},
        {"id": "M6", "name": "MunicipalLibraryAutomation", "depends_on": ["R11"], "calls": ["M1", "X5"]},
        {"id": "M10", "name": "LocalWifiSyncEngine", "depends_on": ["R8"], "calls": ["X6"]},
    ]
    design["outside"] = [
        {"id": "X1", "target": "CloudflareRelay", "does": "free relay", "depends_on": ["R1"]},
        {"id": "X2", "target": "PublicLibraryDirectory", "does": "public directory", "depends_on": ["R2"]},
        {"id": "X3", "target": "UserLlmCompletionApi", "does": "LLM api", "depends_on": ["R1", "R4"],
         "needs": [{"id": "N1", "kind": "secret", "env": "USER_LLM_API_KEY", "what": "LLM"}]},
        {"id": "X4", "target": "OpenAiEmbeddingApi", "does": "embedding", "depends_on": ["R21"],
         "needs": [{"id": "N2", "kind": "secret", "env": "OPENAI_API_KEY", "what": "OpenAI"}]},
        {"id": "X5", "target": "MunicipalLibraryWebPortal", "does": "member portal", "depends_on": ["R11"]},
        {"id": "X6", "target": "LanPeerSyncChannel", "does": "local HTTP", "depends_on": ["R8"]},
    ]
    design["tests"] = [
        {"id": "T12", "test_name": "test_portal", "depends_on": ["M1", "R11"]},
        {"id": "T1", "test_name": "test_reading", "depends_on": ["M2", "R1"]},
    ]
    s1_approval = {"n": 1, "head": s1_head, "status": "passed", "mode": "auto",
                   "owner": {"approve": True, "note": "S1 ok", "ts": 100.0}}
    s1_contract = [
        "core/src/jvmTest/kotlin/app/contract/T12MunicipalPortalTest.kt",
        "core/src/jvmTest/kotlin/app/core/EmbeddingProviderTest.kt",
    ]
    s2_contract = ["core/src/jvmTest/kotlin/app/contract/T01SaveReadBookTest.kt"]
    s5_status = "merged" if merge_s5_s6 else "queued"
    s6_status = "merged" if merge_s5_s6 else "queued"
    merged_extra = {"merge": {"commit": merged_s1, "base": "main", "at": 150.0, "how": "auto"}}
    failed_metric = plan["metrics"][4]  # municipal_portal_structured
    original["oneshot"].update(
        active_slice="F1",
        rescue={"core": "S1", "from_head": s1_head, "design_head": merged_s1},
        slices=[
            {"id": "S1", "title": "VaultAndSettingsManager", "modules": ["M1"], "requirements": ["R8", "R9", "R11", "R21"],
             "depends_on": [], "status": "merged", "stage": "merged", "head": s1_head, "tests_head": merged_s1,
             "slice_base": merged_s1, "base": merged_s1, "branch": "oneshot-initial-s1", "worktree": str(s1_tree),
             "contract": s1_contract, "cases": [], "verify": {"smoke": [], "measure": ["R8", "R9", "R11", "R21"]},
             "measures": [s1_approval], "merge": {"commit": merged_s1, "base": "main", "at": 100.0, "how": "auto"}},
            {"id": "S2", "title": "WebSanitizerAndCollector", "modules": ["M2"], "requirements": ["R1", "R4"],
             "depends_on": ["S1"], "status": "paused", "stage": "measure", "paused": "F1",
             "head": merged_s1, "tests_head": merged_s1, "slice_base": merged_s1, "base": merged_s1,
             "branch": "oneshot-initial-s2", "worktree": str(f1_tree), "contract": s2_contract, "cases": [],
             "verify": {"smoke": [], "measure": ["R1", "R4"]},
             "budget": {"approved": {"plan_fingerprint": "oldfp", "budgets": {"episode:core": 0.5}, "total_usd": 0.5}}},
            {"id": "S5", "title": "LibraryCatalogAndLoanService", "modules": ["M5"], "requirements": ["R2", "R9"],
             "depends_on": ["S1"], "status": s5_status, "stage": s5_status if merge_s5_s6 else "",
             "contract": [], "cases": [], "verify": {"smoke": [], "measure": ["R2", "R9"]},
             **(merged_extra if merge_s5_s6 else {})},
            {"id": "S6", "title": "MunicipalLibraryAutomation", "modules": ["M6"], "requirements": ["R11"],
             "depends_on": ["S1"], "status": s6_status, "stage": s6_status if merge_s5_s6 else "",
             "contract": [], "cases": [], "verify": {"smoke": [], "measure": ["R11"]},
             **(merged_extra if merge_s5_s6 else {})},
            {"id": "S8", "title": "EmbeddingAndSeparatedIndex", "modules": ["M4"], "requirements": ["R21"],
             "depends_on": ["S1"], "status": "queued", "stage": "",
             "contract": [], "cases": [], "verify": {"smoke": [], "measure": ["R21"]}},
            {"id": "S11", "title": "LocalWifiSyncEngine", "modules": ["M10"], "requirements": ["R8"],
             "depends_on": ["S1"], "status": "queued", "stage": "",
             "contract": [], "cases": [], "verify": {"smoke": [], "measure": ["R8"]}},
        ],
        fixes=[
            {"id": "F1", "slice": "S1", "resume_slice": "S2", "title": "S1 수정 · VaultAndSettingsManager",
             "modules": ["M1"], "requirements": ["R8", "R9", "R11", "R21"], "depends_on": [],
             "status": "active", "stage": "build", "head": "", "tests_head": merged_s1,
             "slice_base": merged_s1, "base": merged_s1, "branch": "oneshot-fix-s1-1", "worktree": str(f1_tree),
             "contract": s1_contract, "cases": [], "verify": {"smoke": [], "measure": ["R8", "R9", "R11", "R21"]},
             "implicated_by": {"worker": "measure", "locations": ["R11"],
                               "text": json.dumps([None, [failed_metric]], ensure_ascii=False)}},
        ],
    )
    specs.save(original)
    return plan, f1_tree, merged_s1


def test_measurement_fix_scope_allows_chapter_owns_and_non_frozen_tests_only(project):  # noqa: F811
    plan, f1_tree, _ = _setup_rescued_portal_repo(project)
    with oneshot_slice.at("F1"):
        current = oneshot_spec.spec_of(REPO)
        allowed = [
            "core/src/jvmMain/kotlin/app/MunicipalAutomation.kt",
            "core/src/jvmMain/kotlin/app/MichuholPortal.kt",
            "core/src/jvmMain/kotlin/app/JvmSupport.kt",
            "core/src/jvmMain/kotlin/app/LibraryCatalogAndLoanService.kt",
            "core/src/jvmTest/kotlin/app/core/S1MunicipalRegressionTest.kt",
            "core/src/jvmTest/kotlin/app/core/MichuholPortalTest.kt",
        ]
        rejected = [
            "android/src/Main.kt",
            ".wiki/measure.json",
            "core/src/jvmTest/kotlin/app/contract/T01SaveReadBookTest.kt",
            "core/src/jvmTest/kotlin/app/core/UnrelatedTest.kt",
            "core/src/jvmTest/kotlin/app/core/S2OtherRegressionTest.kt",
        ]
        assert oneshot_fix.scope(_sh, f1_tree, current, allowed + rejected) == sorted(rejected)

        # Frozen contract tests in S1 (including one inside core/) stay blocked by pin verification.
        write(f1_tree, "core/src/jvmTest/kotlin/app/core/EmbeddingProviderTest.kt", "// tampered\n")
        assert "EmbeddingProviderTest.kt" in oneshot_pins.pinned(f1_tree, current["oneshot"])

        # After S5 merges owning LibraryCatalogAndLoanService.kt, a later fix on S6 cannot edit S5's exclusive file.
    raw = oneshot_spec.raw(REPO)
    s5 = oneshot_slice.find(raw, "S5")
    s5.update(status="merged", stage="merged", merge={"commit": raw["oneshot"]["slices"][0]["merge"]["commit"], "base": "main", "at": 200.0, "how": "auto"})
    s6 = oneshot_slice.find(raw, "S6")
    s6.update(status="merged", stage="merged", merge={"commit": raw["oneshot"]["slices"][0]["merge"]["commit"], "base": "main", "at": 201.0, "how": "auto"})
    f2 = {**raw["oneshot"]["fixes"][0], "id": "F2", "slice": "S6", "modules": ["M6"]}
    raw["oneshot"]["fixes"].append(f2)
    specs.save(raw)
    with oneshot_slice.at("F2"):
        f2_spec = oneshot_spec.spec_of(REPO)
        # Simulate S5 owning LibraryCatalogAndLoanService.kt exclusively.
        orig_ownership = oneshot_fix.ownership
        oneshot_fix.ownership = lambda sh, tree, sp: {
            **orig_ownership(sh, tree, sp),
            "core/src/jvmMain/kotlin/app/LibraryCatalogAndLoanService.kt": {"S5"},
        }
        try:
            out = oneshot_fix.scope(_sh, f1_tree, f2_spec, [
                "core/src/jvmMain/kotlin/app/LibraryCatalogAndLoanService.kt",
                "core/src/jvmMain/kotlin/app/MunicipalAutomation.kt",
                "core/src/jvmMain/kotlin/app/JvmSupport.kt",
            ])
        finally:
            oneshot_fix.ownership = orig_ownership
        assert out == ["core/src/jvmMain/kotlin/app/LibraryCatalogAndLoanService.kt"]
    assert plan


def test_approved_producer_commit_replays_gate_without_relaxing_fix_scope(project, monkeypatch):  # noqa: F811
    from fastapi import HTTPException
    from main import oneshot_stuck as stuck, update

    _, tree, base = _setup_rescued_portal_repo(project, merge_s5_s6=True)
    monkeypatch.setattr(oneshot_spec, "view", oneshot_slice.current)  # This fixture omits the design sheet.
    name = "core/src/jvmMain/kotlin/app/LibraryCatalogAndLoanService.kt"
    write(tree, "core/src/jvmTest/kotlin/app/core/S1RegressionTest.kt", "// original fix\n")
    parent = commit(tree, "S1 regression")
    producer = tree.parent / "build-producer"
    git(project.repo, "worktree", "add", "-b", "producer", str(producer), parent)
    write(producer, name, "// approved producer fix\n")
    head = commit(producer, "Publish only after saving")
    raw = spec()
    raw["oneshot"]["design_head"] = base
    fix = oneshot_slice.current(raw)
    failed = dict(n=1, mode="auto", status="failed", episode="portal_sync", head=parent, tests_head=base, ts=3)
    fix.update(stage="measure", fix="measure", working=None, stopped={"reason": "block"},
               head=parent, measures=[failed], episode_from="portal_sync", implicated_by={"worker": "review"})
    plan = dict(scope="plan", changes=[dict(id=name, before="early", after="late")])
    maintenance = dict(scope="maintenance", kind="server", changes=[
        dict(id="wiki-agent-server/plan-to-slice-integration", before="pending", after=f"integrate {head}")])
    raw["escalations"] = [
        dict(ts=ts, escalation={"target": "drill"}, conflict_key=["drill", "timing", rev, base, base],
             answer=dict(kind="person", proposed="spec-update", value=value))
        for ts, rev, value in [(1, base, plan), (4, parent, maintenance)]]
    raw["oneshot"]["told"] = [dict(ts=2, slice="F1", stage="measure", text=stuck.word(raw, plan))]
    specs.save(raw)
    with oneshot_slice.at("F1"):
        current = oneshot_spec.spec_of(REPO)
        assert oneshot_fix.scope(_sh, tree, current, [name]) == [name]
        request = stuck.maintenance_request(current, stuck.word(current, maintenance))
        oneshot_spec.saved(REPO, oneshot={k: request["oneshot"][k] for k in ("told", "stopped")})
        assert not stuck.maintenance_state(request)["can_confirm_ready"]
        approved = stuck.approved_plan_commit(request)
        assert approved["head"] == head
        excluded = [{"ts": 5, "terms": ["approved producer"]}]
        blocked = {**current, "oneshot": {**current["oneshot"], "source_exclusions": excluded}}
        with pytest.raises(ValueError, match="승인한 빌드 커밋"):
            oneshot_fix.integrate_plan(_sh, project.repo, blocked, approved)
        assert git(tree, "rev-parse", "HEAD") == parent
        for changed in ({"tests_head": "stale"}, {"episode_from": "core"}, {"active_slice": "F2"},
                        {"source_exclusions": excluded}, {"source_exclusions": [{"ts": 2.5, "terms": ["legacy"]}]}):
            with pytest.raises(HTTPException) as stale:
                stuck.approved_plan_commit({**request, "oneshot": {**request["oneshot"], **changed}})
            assert stale.value.status_code == 409
        write(producer, "android/src/Main.kt", "// extra change\n")
        mixed = commit(producer, "Unapproved extra file")
        with pytest.raises(ValueError, match="직계 자식"):
            oneshot_fix.integrate_plan(_sh, project.repo, current, {**approved, "head": mixed})
        combined = git(producer, "commit-tree", mixed + "^{tree}", "-p", parent, "-m", "Both files")
        with pytest.raises(ValueError, match="소스 파일"):
            oneshot_fix.integrate_plan(_sh, project.repo, current, {**approved, "head": combined})
    url = "/api/oneshot/spec/budget/resume"
    assert project.client.post(url, json={"confirm_ready": True}).status_code == 409
    monkeypatch.setattr(update, "STARTED", "updated")
    write(tree, name, "// local edit\n")
    assert project.client.post(url).status_code == 409
    assert git(tree, "rev-parse", "HEAD") == parent and "local edit" in (tree / name).read_text()
    git(tree, "restore", "--", name)
    sent = []
    monkeypatch.setattr(build, "send", lambda repo, stage, text, **kw: sent.append((stage, text, kw)))
    reply = project.client.post(url)
    assert reply.status_code == 200, reply.text
    assert sent == [("build", "", {"verify_head": head})]
    assert git(tree, "rev-parse", "HEAD") == head
    with oneshot_slice.at("F1"):
        current = oneshot_spec.spec_of(REPO)
        state = current["oneshot"]
        assert state["built_head"] == parent and state["measures"] == [failed]
        assert state["tests_head"] == state["slice_base"] == base and state["fix"] == "measure"
        oneshot_fix.integrate_plan(_sh, project.repo, current, state["plan_commit"])
        paths = build._fix_changes(tree, current, oneshot_slice.current(current))
        assert name in paths and any(p.endswith("S1RegressionTest.kt") for p in paths)
        build.check_scope(tree, current, paths)
        assert oneshot_fix.scope(_sh, tree, current, [name, "android/src/Main.kt"]) == ["android/src/Main.kt"]
        write(tree, name, "// later edit\n")
        with pytest.raises(ValueError, match="승인한 빌드"):
            build.check_scope(tree, current, paths)


def test_add_fix_owners_does_not_contaminate_shared_or_future_files(project):  # noqa: F811
    _, f1_tree, _ = _setup_rescued_portal_repo(project)
    write(f1_tree, "core/src/jvmMain/kotlin/app/JvmSupport.kt", "class JvmSupport { val fixed = true }\n")
    write(f1_tree, "core/src/jvmMain/kotlin/app/MunicipalAutomation.kt", "class MunicipalAutomation { val fixed = true }\n")
    write(f1_tree, "core/src/jvmMain/kotlin/app/LibraryCatalogAndLoanService.kt", "class LibraryCatalogAndLoanService { val fixed = true }\n")
    write(f1_tree, "core/src/jvmTest/kotlin/app/core/S1MunicipalRegressionTest.kt", "class S1MunicipalRegressionTest\n")
    fix_commit = commit(f1_tree, "Fix municipal portal")
    raw = oneshot_spec.raw(REPO)
    raw["oneshot"]["fixes"][0].update(
        status="merged", stage="merged",
        merge={"commit": fix_commit, "base": "main", "at": 300.0, "how": "auto"},
    )
    raw["oneshot"]["active_slice"] = "S2"
    raw["oneshot"]["slices"][1].update(status="active", paused=None)
    specs.save(raw)
    with oneshot_slice.at("S2"):
        owners = oneshot_fix.ownership(_sh, f1_tree, oneshot_spec.spec_of(REPO))
    assert "core/src/jvmMain/kotlin/app/JvmSupport.kt" not in owners
    assert "core/src/jvmMain/kotlin/app/MunicipalAutomation.kt" not in owners
    assert "core/src/jvmMain/kotlin/app/LibraryCatalogAndLoanService.kt" not in owners
    assert owners.get("core/src/jvmTest/kotlin/app/core/S1MunicipalRegressionTest.kt") == {"S1"}


def test_merged_calls_stay_bound_to_their_metric(tmp_path, monkeypatch):
    from main import oneshot_measure_plan as plans

    design = dict(modules=[dict(id="M2", calls=["X2"])],
                  outside=[dict(id=x, needs=[], depends_on=["R1"]) for x in ("X1", "X2", "X3")])
    first = dict(id="S1", status="merged", merge={"commit": "base"})
    second = dict(id="S2", slice_base="base", modules=["M2"], requirements=["R1"], verify={"measure": ["R1"]})
    current = dict(requirements=[dict(id="R1")], oneshot=dict(design=design, slices=[first, second], active_slice="S2"))
    plan = measure_plan(8080)
    metric = plan["metrics"][0]
    metric["calls"] = ["X1"]
    baseline = json.dumps(plan).encode()
    monkeypatch.setattr(plans, "committed", lambda path, rev, name: baseline if (rev, name) == ("base", plans.PLAN) else None)
    check = {"slice": second["id"], **build.call_contract(current, tmp_path)}
    assert check["inherited_calls"] == {"total_ok": ["X1"]}
    issue = dict(scope="plan", target="total_ok.calls", conflict="X1 was rejected",
                 question="Can the server authorize inherited X1 lookup coverage in the S2 measurement plan "
                          "while preserving the frozen assertion and the existing live verification?")
    assert oneshot_preflight.redirect(check, issue)
    assert not oneshot_preflight.redirect(check, dict(issue, question="Can total_ok.calls include X3?"))
    assert not oneshot_preflight.redirect(check, dict(issue, conflict="X1 and X3 were rejected"))
    assert not oneshot_preflight.redirect(check, dict(issue, question="Should we change the coverage of X1?"))
    with pytest.raises(ValueError, match="X2"):
        plans.checked(plan, current, tmp_path)
    metric["calls"] = ["X1", "X2"]
    assert plans.checked(plan, current, tmp_path)["metrics"][0]["calls"] == ["X1", "X2"]
    for change in (dict(id="invented"), dict(calls=["X2", "X3"]), dict(calls=["X2", "X99"])):
        with pytest.raises(ValueError, match="calls"):
            plans.checked({**plan, "metrics": [{**metric, **change}]}, current, tmp_path)


def test_build_fix_reuses_original_verdict_only_for_matching_automated_evidence():
    metric = {"id": "total", "requirements": ["R1"], "calls": ["X1"], "pass": {"op": ">=", "value": 2}}
    episode = dict(id="count", metrics=["total"])
    plan = dict(metrics=[metric], episodes=[episode])
    passed = dict(n=1, head="candidate", mode="auto", status="passed", episodes=[dict(id="count", ok=True)],
                  metrics=[dict(metric, value=4, ok=True)])
    owner = dict(approve=True, note="approved", ts=1)
    approved = dict(passed, n=2, mode="owner", status="owner", head="old", owner=owner,
                    metrics=[dict(metric, value=3, ok=True)])
    replay = dict(passed, n=3, head="review", owner=dict(owner, reused_from=dict(head="old", n=2, reason="review_fix_pass")))
    target = dict(id="S1", status="merged", verify={"measure": ["R1"]},
                  measures=[approved, replay, dict(passed, n=4, head="merged")])
    fix = dict(id="F1", slice="S1", resume_slice="S2", implicated_by={"worker": "build"})
    state = dict(active_slice="F1", fixes=[fix], slices=[target], built_head="candidate", auto_merge=True)
    current = {"oneshot": state}
    approval = mscope.inherited_fix_approval(current, plan, passed)
    assert approval == dict(owner, reused_from=dict(slice="S1", head="old", n=2, reason="build_fix_pass"))
    fresh = dict(passed, owner=approval)
    saved = dict(state, measures=[fresh])
    assert measure.measured(saved, "candidate") is fresh and measure.owner_approval(saved) is approved
    for change in (dict(head="old"), dict(metrics=[]), dict(episodes=[]), dict(partial=True)):
        assert not mscope.inherited_fix_approval(current, plan, {**passed, **change})
    human = dict(episode, evaluation={"gate": "owner"})
    assert not mscope.inherited_fix_approval(current, dict(plan, episodes=[human]), passed)
    changed = {**metric, "pass": {"op": ">=", "value": 1}}
    assert not mscope.inherited_fix_approval(current, dict(plan, metrics=[changed]),
                                             dict(passed, metrics=[dict(changed, ok=True, value=4)]))
    target["measures"].append(dict(approved, owner=dict(approve=False)))
    assert not mscope.inherited_fix_approval(current, plan, passed)
    target["measures"] = []
    assert not mscope.inherited_fix_approval(current, plan, passed)


@pytest.fixture
def scoped_pass():
    plan = {"inputs": [], "clips": True, "listen": {"silent": "text"}, "watch": {"no_video": "text"},
            "episodes": [{"id": "a", "what": "first", "minutes": 1, "metrics": ["m1", "m4"]},
                         {"id": "b", "what": "seed", "minutes": 1, "tier": "replay", "metrics": ["m2"]},
                         {"id": "c", "what": "future", "minutes": 1, "metrics": ["m3"]}],
            "metrics": [{"id": f"m{i}", "requirements": [f"R{i}"], "person": False, "cost_tier": "local"}
                        for i in range(1, 5)]}
    run = {"n": 1, "head": "h", "mode": "auto", "status": "passed",
           "episodes": [{"id": i, "ok": True} for i in ("b", "a")],
           "metrics": [{"id": i, "ok": True, "person": False} for i in ("m1", "m2", "m4")]}
    return plan, run


def test_slice_decides_only_complete_automated_evidence(project, scoped_pass, monkeypatch):  # noqa: F811
    plan, run = scoped_pass
    run["head"] = project.base
    save_slice(REPO, "S1", stage="measure", worktree=str(project.tree), built_head=project.base,
               verify={"measure": ["R1", "R2"], "smoke": []})
    monkeypatch.setattr(measure, "planned", lambda *a: plan)
    monkeypatch.setattr(measure, "env_of", lambda *a: ({}, {}))
    monkeypatch.setattr(measure, "commented", lambda *a: "")
    reviews = []
    monkeypatch.setattr(oneshot_review, "begin", reviews.append)

    def decide(record, expected):
        save_slice(REPO, "S1", measures=[record])
        with oneshot_slice.at("S1"):
            current = oneshot_spec.spec_of(REPO)
            assert measure.next_step(current["oneshot"], plan, spec=current) == expected
            assert measure.shown(current)["measure"]["next"] == expected
        return project.client.post(f"/api/oneshot/spec/{REPO}/measure/decide",
                                   json={"head": project.base, "n": 1, "approve": True})

    episodes, rows = run["episodes"], run["metrics"]
    for bad in ({"episodes": episodes[:1]}, {"episodes": episodes[::-1]}, {"metrics": rows[:2]},
                {"episodes": [episodes[0], {**episodes[1], "error": "failed"}]}, {"clips": ["clip.wav"]},
                {"metrics": [*rows[:2], rows[0]]},
                {"metrics": [*rows[:2], {**rows[2], "ok": False}]},
                {"metrics": [*rows[:2], {**rows[2], "person": True}]}):
        assert decide({**run, **bad}, "owner").status_code == 409
    response = decide(run, "decide")
    assert response.status_code == 200, response.text
    approved, = oneshot_slice.current(spec())["measures"]
    assert approved["mode"] == "auto" and approved["owner"]["approve"] and reviews == [REPO]


def test_slice_direct_verdict_keeps_owner_and_media_gates(scoped_pass):
    plan, run = scoped_pass
    state = {"built_head": "h", "measures": [run], "active_slice": "S1",
             "slices": [{"id": "S1", "verify": {"measure": ["R1", "R2"]}}]}
    current = {"oneshot": state}
    assert measure.next_step(state, plan) == "owner"
    plan["metrics"][2]["person"] = True
    plan["episodes"][2]["evaluation"] = {"gate": "owner"}
    assert measure.next_step(state, plan, spec=current) == "decide"
    for change in ({"listen": {"output": "audio"}}, {"watch": {"output": "video"}}, {"watch": None}):
        assert measure.next_step(state, {**plan, **change}, spec=current) == "owner"
    for change in ({"watch": {"output": "video"}}, {"evaluation": {"gate": "ai_owner"}}):
        episodes = [{**plan["episodes"][0], **change}, *plan["episodes"][1:]]
        assert measure.next_step(state, {**plan, "episodes": episodes}, spec=current) == "owner"
    plan["metrics"][3]["person"] = True
    assert measure.next_step(state, plan, spec=current) == "owner"


@pytest.mark.parametrize("active", [None, "S1"])
def test_unsliced_and_revision_verdict_require_all_episodes(scoped_pass, active):
    plan, run = scoped_pass
    state = {"built_head": "h", "measures": [run], "active_slice": active,
             "slices": [{"id": "S1", "revision": True, "verify": {"measure": ["R1", "R2"]}}]}
    current = {"oneshot": state}
    assert measure.next_step(state, plan, spec=current) == "owner"
    run["episodes"].append({"id": "c", "ok": True})
    run["metrics"].append({"id": "m3", "ok": True})
    assert measure.next_step(state, plan, spec=current) == "decide"


@pytest.mark.parametrize(("active", "revision"), [(None, False), ("S1", True), ("S1", False)])
def test_review_repair_requires_approval_of_the_original_scope(scoped_pass, active, revision):
    plan, run = scoped_pass
    plan["chapters"] = [{"id": "seed", "episode": "b", "owns": ["seed.py"]}]
    prior = {**run, "head": "old", "owner": {"approve": True}}
    if not active or revision:
        prior["episodes"] = [*run["episodes"], {"id": "c", "ok": True}]
        prior["metrics"] = [*run["metrics"], {"id": "m3", "ok": True}]
    repair = {**run, "n": 2, "episodes": [run["episodes"][0]], "metrics": [run["metrics"][1]]}
    state = {"built_head": "h", "measures": [prior, repair], "active_slice": active,
             "slices": [{"id": "S1", "revision": revision, "verify": {"measure": ["R1", "R2"]}}],
             "build_repair": {"kind": "review", "head": "h", "approved_head": "old", "files": ["seed.py"]}}
    current = {"oneshot": state}
    assert mscope.inherited_fix_approval(current, plan, repair)["reused_from"]["head"] == "old"
    if not active or revision:
        assert measure.next_step(state, plan, spec=current) == "owner"
    prior.update(episodes=repair["episodes"], metrics=repair["metrics"])
    assert not mscope.inherited_fix_approval(current, plan, repair)


def test_slice_scoped_episodes_informational_metrics_and_calls_first_attribution(project):  # noqa: F811
    plan, _, _ = _setup_rescued_portal_repo(project)
    raw = oneshot_spec.raw(REPO)
    raw["oneshot"]["active_slice"] = "S2"
    raw["oneshot"]["slices"][1].update(status="active", paused=None)
    specs.save(raw)
    with oneshot_slice.at("S2"):
        s2_spec = oneshot_spec.spec_of(REPO)
        assert [e["id"] for e in mscope.slice_episodes(s2_spec, plan)] == ["core"]
        assert [e["id"] for e in ep_mod.sequence(s2_spec["oneshot"], plan, "auto", spec=s2_spec)] == ["core"]

        found = {"metrics": [
            {"id": "book_metadata_filled", "requirements": ["R1"], "calls": ["X1", "X3"], "ok": True, "person": False},
            {"id": "catalog_exact_match_first", "requirements": ["R2"], "calls": ["X2"], "ok": False, "person": False},
            {"id": "embedding_api_probe", "requirements": ["R21"], "calls": ["X4"], "ok": False, "person": False},
        ]}
        mscope.annotate_metrics(s2_spec, found, plan)
        assert not found["metrics"][0].get("informational")
        assert found["metrics"][1].get("informational") is True
        assert found["metrics"][2].get("informational") is True
        assert ep_mod.failed_metrics({"mode": "auto", "metrics": found["metrics"]}) == []

        # Active slice overlap stays inline; future-only call X5 does not blame S1.
        assert oneshot_fix.implicated_measure(s2_spec, [plan["metrics"][2]]) == {}
        assert oneshot_fix.implicated_measure(s2_spec, [plan["metrics"][4]]) == {}

    # When both S1 and S6 are merged, X5 uniquely implicates S6 without R11 collision.
    raw = oneshot_spec.raw(REPO)
    merged_s1 = raw["oneshot"]["slices"][0]["merge"]["commit"]
    for sid in ("S5", "S6"):
        oneshot_slice.find(raw, sid).update(
            status="merged", stage="merged", merge={"commit": merged_s1, "base": "main", "at": 200.0, "how": "auto"})
    raw["oneshot"]["active_slice"] = "S2"
    specs.save(raw)
    with oneshot_slice.at("S2"):
        s2_spec = oneshot_spec.spec_of(REPO)
        assert oneshot_fix.implicated_measure(s2_spec, [plan["metrics"][4]]) == {"S6": ["M6", "X5"]}

    # Owner ambiguity still raises ValueError as required by existing contracts.
    with pytest.raises(ValueError, match="수정할 조각 하나"):
        oneshot_fix.implicated(s2_spec, {}, "R11 fails", ())


def test_fix_lifecycle_smoke_budget_approval_review_prompt_and_future_modules(project):  # noqa: F811
    plan, _, _ = _setup_rescued_portal_repo(project)
    with oneshot_slice.at("F1"):
        f1_spec = oneshot_spec.spec_of(REPO)
        assert [e["id"] for e in mscope.slice_episodes(f1_spec, plan)] == ["portal_sync"]
        # Smoke skips for measurement fixes.
        assert oneshot_smoke.smoked(Path(f1_spec["worktree"]), Turn(), f1_spec) == ""
        # Budget is free_only for portal_sync.
        bv = budget_view.build_view(f1_spec, plan)
        assert bv["status"] == "free_only" and budget_view.problem(f1_spec, plan) == ""
        # Inherited approval for automated pass on F1.
        app = mscope.inherited_fix_approval(f1_spec, plan, {"status": "passed", "head": "abc", "mode": "auto"})
        assert app is not None and app["approve"] is True and app["reused_from"]["slice"] == "S1"
        # Review prompt and anchors include M6 and X5; build prompt names M6 and municipal.
        prompt = oneshot_review.review_text(f1_spec, "abc", "diff")
        assert "M6" in prompt and "municipal" in prompt
        assert {"M6", "X5"} <= oneshot_review.anchors(f1_spec)
        b_prompt = build.scoped_turn("build", f1_spec["oneshot"], "body", f1_spec)
        assert "M6" in b_prompt and "municipal" in b_prompt
        # future_modules resolves F1 -> S1.
        fut = oneshot_preflight.future_modules(oneshot_spec.raw(REPO)["oneshot"])
        assert fut.get("M6") == "S6" and fut.get("M2") == "S2"

    # Paid measurement fix inherits paused slice's matching approved budget.
    raw = oneshot_spec.raw(REPO)
    raw["oneshot"]["fixes"][0]["implicated_by"] = {
        "worker": "measure", "locations": ["R1"],
        "text": json.dumps([None, [plan["metrics"][0]]], ensure_ascii=False),
    }
    specs.save(raw)
    with oneshot_slice.at("F1"):
        paid_f1 = oneshot_spec.spec_of(REPO)
        bv_paid = budget_view.build_view(paid_f1, plan)
        assert bv_paid["status"] == "approved" and budget_view.problem(paid_f1, plan) == ""
