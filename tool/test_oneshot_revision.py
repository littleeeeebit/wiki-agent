"""A project revision imports one complete input and does not inherit a pass."""

from pathlib import Path

import pytest
from fastapi import HTTPException

from common import worktree_home
from main import oneshot_measure_scope, oneshot_pins, oneshot_revision as revision, oneshot_slice
from main.oneshot_rescue import git
from test_main import no_machine_settings  # noqa: F401


def test_owner_revision_is_complete_non_destructive_and_starts_with_all_contracts(tmp_path, monkeypatch):
    root = tmp_path / "books"
    root.mkdir()
    git(root, "init", "-b", "main")
    git(root, "config", "user.name", "Test")
    git(root, "config", "user.email", "test@example.invalid")
    (root / "file").write_text("first", encoding="utf-8")
    git(root, "add", "file")
    git(root, "commit", "-m", "main")
    main = git(root, "rev-parse", "HEAD")
    home = worktree_home(root)
    old, source = home / "old", home / "draft"
    git(root, "worktree", "add", "-b", "old", str(old), main)
    git(root, "worktree", "add", "-b", "draft", str(source), main)
    (source / "second").write_text("추가", encoding="utf-8")
    git(source, "add", "second")
    git(source, "commit", "-m", "draft")
    tip = git(source, "rev-parse", "HEAD")
    (source / "file").write_text("uncommitted", encoding="utf-8")
    rows = [{"id": f"S{i}", "title": "Part", "modules": [f"M{i}"], "tests": [f"T{i}"], "requirements": [],
             "gate": {"command": "test"}, "runner": "test", "verify": {"measure": [f"R{i}"]},
             "contract": [f"file{i}"], "cases": [["test", f"check{i}", ""]], "status": "merged",
             "merge": {"commit": main}} for i in (1, 2)]
    stop = {"id": "F1", "stage": "measure", "slice": "S1", "resume_slice": "S3", "stopped": {"reason": "block"},
            "head": main, "branch": "old", "worktree": str(old), "measures": [{"status": "passed"}]}
    state = {"run": "r", "active_slice": "F1", "fixes": [stop], "slices": [*rows, {"id": "S3", "paused": "F1"}],
             "design": {"tests": [{"id": f"T{i}", "test_name": f"check{i}"} for i in (1, 2)]}}
    spec = {"repo": "books", "worktree": str(old), "oneshot": state}
    monkeypatch.setattr(revision.oneshot_spec, "spec_of", lambda _: spec)
    monkeypatch.setattr(revision.oneshot_spec, "raw", lambda _: spec)
    monkeypatch.setattr(revision.specs.channels, "repo_for", lambda _: root)
    monkeypatch.setattr(revision.oneshot_spec, "saved", lambda repo, oneshot: state.update(oneshot))
    monkeypatch.setattr(revision.oneshot_tell, "take", lambda repo, text, contract: (oneshot_slice.lane(), text, contract))
    plan = revision.preview("books", "draft")
    assert sorted(plan["files"]) == ["file", "second"] and plan["pending"] == ["file"]
    body = revision.Revision(branch="draft", text="change", digest=plan["digest"])
    (source / "file").write_text("changed", encoding="utf-8")
    with pytest.raises(HTTPException) as exc:
        revision.apply("books", body)
    assert exc.value.status_code == 409 and state["active_slice"] == "F1"
    body.digest = revision.preview("books", "draft")["digest"]
    assert revision.apply("books", body) == ("F2", "change", True)
    fix = oneshot_slice.current(spec)
    tree = Path(fix["worktree"])
    assert git(tree, "rev-parse", "HEAD^") == git(source, "rev-parse", "HEAD") == tip
    assert git(tree, "show", "HEAD:file") == "changed" and git(tree, "show", "HEAD:second") == "추가"
    assert git(old, "rev-parse", "HEAD") == main and git(source, "status", "--porcelain") == " M file"
    assert not state["auto_merge"] and not fix["measures"] and not fix.get("pr")
    assert fix["tests"] == ["T1", "T2"] and fix["resume_slice"] == "S3" and state["slices"][2]["paused"] == "F2"
    plan = {"episodes": [{"id": "first"}, {"id": "last"}]}
    assert oneshot_measure_scope.slice_episodes(spec, plan) == plan["episodes"]
    assert len(oneshot_pins.regression(spec)) == 2
    state["design"]["tests"][1]["test_name"] = "replacement"
    assert oneshot_pins.regression(spec) == [["test", "check1", ""]]


def test_revision_reassigns_a_future_case_with_its_unique_archived_file_only(tmp_path):
    from main import oneshot_build

    git(tmp_path, "init", "-b", "main")
    (tmp_path / "suite.py").write_text("def test_previous(): pass", encoding="utf-8")
    git(tmp_path, "add", "suite.py")
    git(tmp_path, "-c", "user.name=Test", "-c", "user.email=test@example.org", "commit", "-m", "archive")
    base = git(tmp_path, "rev-parse", "HEAD").strip()
    original = {"id": "T1", "test_name": "test_previous", "depends_on": ["M1"]}
    rows = [{"id": "S1", "modules": ["M1"], "status": "queued", "tests": ["T1"], "contract": ["suite.py"]},
            {"id": "S2", "modules": ["M2"], "status": "queued", "tests": [], "depends_on": ["S1"]}]
    spec = {"worktree": str(tmp_path), "oneshot": {"revision": {"checkpoint": base}, "slices": rows,
            "rescue": {"from_tests_head": base}, "design": {"tests": [original]}}}
    proposed = {"modules": [{"id": "M1"}, {"id": "M2"}],
                "tests": [{**original, "test_name": "test_real", "depends_on": ["M1", "M2", "R3"]}]}
    source, target = oneshot_build.revised_slices(spec, proposed)
    assert source["contract"] == source["tests"] == []
    assert target["tests"] == ["T1"] and target["contract"] == ["suite.py"] and target["requirements"] == ["R3"]
    assert rows[0]["tests"] == ["T1"]
    rows[0]["tests_head"] = base
    assert oneshot_build.revised_slices(spec, proposed) == rows


def test_binding_preserves_existing_and_edited_test_files_but_never_grants_production(tmp_path):
    from main import oneshot_build as build

    paths = ["tests/unchanged.py", "src/jvmTest/k/Extra.kt", "app.py", "build.gradle.kts"]
    for rel in paths:
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("original", encoding="utf-8")
    o = {"contract": [paths[0], paths[-1], "deleted"]}
    runner = {"contract": [], "config": []}
    build._inherit_revision_contract(tmp_path, o, paths[1:3], runner)
    assert runner == {"contract": sorted(paths[:2]), "config": [paths[-1]]}


def test_whole_revision_measures_its_own_candidate_not_the_superseded_slice():
    from main.oneshot_measurement_evidence import plan_revision
    fix = {"id": "F1", "slice": "S1", "resume_slice": "S2"}
    spec = {"oneshot": {"active_slice": "F1", "fixes": [fix],
                        "slices": [{"id": "S1", "merge": {"commit": "old"}}]}}
    assert plan_revision(spec, "candidate") == "old"
    fix["revision"] = {"checkpoint": "draft"}
    assert plan_revision(spec, "candidate") == "candidate"
    assert plan_revision(spec, None) is None


def test_revision_does_not_reuse_owner_approval_or_publish_before_review(tmp_path, monkeypatch):
    from main import oneshot_build as build, oneshot_measure as measure
    from main.oneshot_measurement_evidence import owner_approval

    row = {"id": "F1", "revision": {"checkpoint": "import"}, "head": "old", "worktree": str(tmp_path),
           "gate": {"head": "old", "passed": True}, "smoke": {"head": "old", "stages": []},
           "regression": {"head": "old", "ok": True}, "tests_head": "tests",
           "measures": [{"head": "old", "n": 1, "status": "owner", "mode": "owner", "owner": {"approve": True}}]}
    spec = {"repo": "app", "oneshot": {"fixes": [row], "active_slice": "F1", "design": {"tests": []}}}
    spec = build.oneshot_spec.lane_view(spec, "F1")
    assert owner_approval(spec["oneshot"])
    assert not owner_approval({**spec["oneshot"], "built_head": "new"})
    calls = []
    monkeypatch.setattr(build.oneshot_spec, "spec_of", lambda _: spec)
    monkeypatch.setattr(build, "_tree_moved", lambda *a: "")
    monkeypatch.setattr(build, "pinned", lambda *a: "")
    monkeypatch.setattr(measure, "_ensure_published", lambda *a: calls.append("publish"))
    monkeypatch.setattr(measure, "commented", lambda *a: calls.append("comment") or "")
    with pytest.raises(ValueError, match="리뷰"):
        build._publish_revision("app", spec, row)
    assert not calls
    row["review"] = {"verdict": "approve", "head": "old"}
    build._publish_revision("app", spec, row)
    assert calls == ["publish", "comment"]
