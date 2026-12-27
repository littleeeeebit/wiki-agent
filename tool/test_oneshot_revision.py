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
