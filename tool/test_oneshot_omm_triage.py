"""Step 28. Evidence-backed attribution without writing the product tree."""

import json
import shutil

import pytest

from main import oneshot_omm_triage as triage, oneshot_measure as measure, oneshot_chapters as chapters
from oneshot_fixtures import git, write
from test_oneshot_spec import fenced
from test_oneshot_chapters import api  # noqa: F401


def test_upstream_evidence_and_ambiguity(api, monkeypatch):  # noqa: F811
    _, folder, spec, plan = api
    record = spec["oneshot"]["measures"][-1]
    record["owner"] = dict(approve=False, note="leaking")
    spec["oneshot"]["fix"] = "measure"
    monkeypatch.setattr(measure, "planned", lambda *a: plan)
    (folder / "serve.log").write_text("sample", encoding="utf8")
    analysis = chapters.analyze_chapters(chapters.derive_chapters(plan, spec), plan, record, spec=spec)
    assert analysis["triage_required"] and not analysis["root_cause"] and triage.pending(spec)
    assert "parse" in triage.pipeline_context(spec) and "serve.log" in triage.prompt(spec)
    proof = dict(root_cause="parse", checked_upstream=[dict(node="parse", evidence="serve.log sample", verdict="fault")],
                 why="분리 단계에서 누락", owns_touched=["parse/file.py"], ambiguous=False)
    for bad in (None, {**proof, "root_cause": "missing"}, {**proof, "root_cause": "final-verify"},
                {**proof, "checked_upstream": []}, {**proof, "ambiguous": True}):
        with pytest.raises(ValueError):
            triage.check(spec, "", bad, ["parse/file.py"])
    fields = triage.check(spec, "", proof, ["parse/file.py"])
    assert fields["last_diagnosis"] == fields["measures"][-1]["diagnosis"] == proof
    spec["oneshot"].update(fields)
    assert not triage.pending(spec)
    proof.update(ambiguous=True, owns_touched=[])
    assert triage.pending(spec)
    proof["checked_upstream"][0]["verdict"] = "ok"
    proof["checked_upstream"].append(dict(node="summarize", evidence="serve.log sample", verdict="fault"))
    choices = dict(question="어디인가요?", options=[dict(label="parse"), dict(label="summarize")])
    assert triage.check(spec, "```choices\n" + json.dumps(choices) + "\n```", proof, [])["last_diagnosis"]["ambiguous"]
    with pytest.raises(ValueError, match="choices"):
        triage.check(spec, "done-report\n```choices\n" + json.dumps(choices) + "\n```", proof, [])
    assert not (folder.parent.parent / ".omm").exists()
    assert not triage.pipeline_context(spec, max_bytes=2)
    compact = triage.pipeline_context(spec, max_bytes=240)
    assert len(compact.encode()) <= 240 and isinstance(json.loads(compact.splitlines()[-1]), dict)
    with pytest.raises(ValueError, match="choices"):
        triage.check(spec, "```choices\n" + json.dumps(choices).replace("parse", "unrelated") + "\n```", proof, [])


def test_frontier_committed_repair_only_requires_diagnosis_when_stalled_or_ambiguous(api, monkeypatch):  # noqa: F811
    _, folder, spec, plan = api
    build = measure.oneshot_build
    o = spec["oneshot"]
    o.update(fix="measure", models={"build": {"model": "gpt-6", "effort": "high"}})
    o["measures"][-1]["owner"] = {"approve": False}
    rejected = {"scope": build.rrsi.scope(o, "build"), "verdict": "rejected"}
    o["rrsi"] = {"history": [{**rejected, "scope": "another slice"}, rejected, {**rejected, "verdict": "blocked"}]}
    (folder / "serve.log").write_text("broken input", encoding="utf-8")
    monkeypatch.setattr(measure, "planned", lambda *a: plan)
    monkeypatch.setattr(build, "repair_anchor", lambda o, path: "abc")
    changed = ["parse/file.py"]
    monkeypatch.setattr(build, "_real_changed", lambda path, anchor: changed)
    final = fenced("done-report", [{"item": "R1", "pass": True, "evidence": "fixed parsing"}])
    assert triage.pending(spec) and "block is optional" in triage.prompt(spec)
    assert build.diagnosis_fields(spec, final, folder) == {}
    assert "diagnosis" not in o["measures"][-1]
    with pytest.raises(ValueError, match="ambiguous"):
        build.diagnosis_fields(spec, final + fenced("oneshot-diagnosis", {"root_cause": "parse"}), folder)
    with pytest.raises(ValueError, match="oneshot-diagnosis"):
        build.diagnosis_fields(spec, fenced("choices", {"question": "원인?", "options": [
            {"label": "parse"}, {"label": "summarize"}]}), folder)
    for fields in ({"models": {}}, {"measure_fails": 2}, {"rrsi": {"history": [rejected, rejected]}},
                   {"measures": [*o["measures"], {"owner": {"approve": False}, "head": "abc"}]},
                   {"measures": [{**o["measures"][-1], "diagnosis": {"ambiguous": True}}]}):
        strict = {**spec, "oneshot": {**o, **fields}}
        assert "block is optional" not in triage.prompt(strict)
        with pytest.raises(ValueError, match="oneshot-diagnosis"):
            build.diagnosis_fields(strict, final, folder)
    changed.clear()
    with pytest.raises(ValueError, match="oneshot-diagnosis"):
        build.diagnosis_fields(spec, final, folder)


def test_newer_stage_evidence_and_ordered_checks(api):  # noqa: F811
    _, folder, spec, plan = api
    o = spec["oneshot"]
    o["measures"][-1]["ts"] = 1
    (folder / "serve.log").write_text("old", encoding="utf8")
    test = folder.parent / "stage"
    (test / "intermediate").mkdir(parents=True)
    path = "intermediate/sample.txt"
    (test / path).write_text("stage", encoding="utf8")
    (test / "stage.log").write_text("log", encoding="utf8")
    row = dict(id="parse", artifacts=[dict(kind="text", path=path)])
    (test / "chapters.json").write_text(json.dumps(dict(chapters=[row])), encoding="utf8")
    o["stage_tests"] = [dict(head="abc", folder="stage", ts=2), dict(head="old", folder="run", ts=3)]
    base, files = triage.evidence(spec)
    assert base == test.parent and files["stage/" + path] == "parse"
    assert "stage/stage.log" in files and "run/serve.log" in files
    rows = {r["id"]: r for r in plan["chapters"]}
    check = dict(node="summarize", evidence="stage/stage.log", verdict="fault")
    with pytest.raises(ValueError, match="상류"):
        triage.checked_rows(dict(checked_upstream=[check]), rows, files)
    with pytest.raises(ValueError, match="경로"):
        triage.checked_rows(dict(checked_upstream=[dict(check, evidence="stage/" + path)]), rows, files)
    o["measures"][-1]["ts"] = 4
    assert triage.evidence(spec)[0] == folder
    (folder / "serve.log").unlink()
    assert triage.evidence(spec)[1] == {}  # A later full run closes the chain even without retained files.


def test_stage_chain_proves_both_sides_of_a_fault_after_a_failed_prepare(api, monkeypatch):  # noqa: F811
    _, folder, spec, plan = api
    monkeypatch.setattr(measure, "planned", lambda *a: plan)
    o = spec["oneshot"]
    o["stage_tests"] = []
    proof = []
    for ts, key in enumerate(("parse", "parse", "summarize"), 1):
        stage = folder.parent / f"stage{ts}"
        (stage / "intermediate").mkdir(parents=True)
        path = "intermediate/value.txt"
        (stage / path).write_text(key, encoding="utf8")
        row = dict(id=key, artifacts=[dict(kind="text", path=path)])
        (stage / "chapters.json").write_text(json.dumps(dict(chapters=[row])), encoding="utf8")
        o["stage_tests"].append(dict(ts=ts, chapter_id=key, head="abc", folder=stage.name))
        if ts > 1:
            proof.append(dict(node=key, evidence=f"{stage.name}/{path}", verdict="ok" if key == "parse" else "fault"))
    o["stage_tests"].extend([dict(ts=4, chapter_id="parse", head="abc", folder="missing"),
                             dict(ts=5, chapter_id="summarize", head="abc", status="failed")])
    base, files = triage.evidence(spec)
    assert base == folder.parent and files == {item["evidence"]: item["node"] for item in proof}
    assert json.loads(triage.pipeline_context(spec).splitlines()[-1])["evidence_head"] == "abc"
    diagnosis = dict(root_cause="summarize", checked_upstream=proof, why="요약 누락", owns_touched=[], ambiguous=False)
    assert triage.check(spec, "", diagnosis, [])["last_diagnosis"] == diagnosis
    o["cut_measures"] = [dict(ts=2, head="abc", folder="run")]
    assert triage.evidence(spec)[0] == stage
    o["measures"][-1].update(head="older", ts=6)
    (folder / "serve.log").write_text("old", encoding="utf8")
    o["stage_tests"] = []
    assert json.loads(triage.pipeline_context(spec).splitlines()[-1])["evidence_head"] == "older"


def test_cut_and_different_head(api, monkeypatch):  # noqa: F811
    _, folder, spec, plan = api
    o = spec["oneshot"]
    monkeypatch.setattr(measure, "planned", lambda *a: plan)
    monkeypatch.setattr(measure.oneshot_build, "build_text", triage.prompt)
    o.update(fix="measure", told=[dict(defect=True, text="noise")])
    for key in ("cut_measures", "measures"):
        o["measures"], o["cut_measures"] = [], []
        o[key] = [dict(n=1, head="abc" if key == "cut_measures" else "old", why="stop", folder=folder.name)]
        text = measure.fixing(spec)
        assert text.count(".omm/pipeline/bindings.json") == 1 and "oneshot-diagnosis" in text


def test_all_repair_prompts_use_the_current_pipeline(api, monkeypatch):  # noqa: F811
    from pathlib import Path
    from threading import Lock
    from types import SimpleNamespace

    from main import oneshot_tell as tell
    from test_oneshot_measure import PROFILE

    _, folder, spec, plan = api
    build = measure.oneshot_build
    o = spec["oneshot"]
    o.update(intent=dict(kind="webapp"), profile=PROFILE, sentence="demo", gate="test", stage="measure",
             told=[dict(defect=True, text="missing audio", ts=1)], measures=[])
    monkeypatch.setattr(measure, "planned", lambda *a: plan)
    monkeypatch.setattr(measure.oneshot_spec, "saved", lambda repo, oneshot: o.update(oneshot) or spec)
    sent = []
    monkeypatch.setattr(build, "send", lambda repo, stage, text: sent.append(text))
    sent.append(build.build_text(spec))
    sent.append(tell.rewrite_prompt(spec, ["missing audio"], "webapp", review=False, answered_review=False))
    tell.mend("demo")()
    chat = SimpleNamespace(id="c", parent_id=None, steer=lambda text: sent.append(text) or True)
    run = SimpleNamespace(repo="demo", done=False, chat=chat, wake=Lock(), put=lambda event: None)
    monkeypatch.setattr(build, "Turn", SimpleNamespace)
    monkeypatch.setattr(tell.work, "attached", lambda _: run)
    assert tell.steered(spec, "missing audio", defect=True)
    assert len(sent) == 4
    for text in sent:
        assert text.count(".omm/pipeline/bindings.json") == 1
        assert "parse" in text and "summarize" in text
    assert not (Path(spec["worktree"]) / ".omm").exists()


def test_repair_allows_shared_edits_with_complete_disclosure(api):  # noqa: F811
    _, _, _, plan = api
    rows = {r["id"]: r for r in plan["chapters"]}
    rows["summarize"]["owns"].extend(["tests/summary.py", "parse/shared.py"])

    def verify(*paths):
        triage.verify_scope({"ambiguous": False}, "parse", rows, {"parse": "fault"}, paths, paths, "")

    for name in ("tests/case.py", "pkg/test/a.ts", "__tests__/b.ts", "test_parse.py", "parse_test.py",
                 "x.test.jsx", "x.spec.ts", "parser_test.rs", "parser_test.go"):
        verify("parse/code.py", name)
    verify("parse/shared.py")
    for paths in (["test_parse.py"], ["parse/code.py", "unowned.py"], ["parse/code.py", "summarize/code.py"],
                  ["parse/code.py", "tests/summary.py"], ["parse/code.py", "summarize/test_x.py"]):
        verify(*paths)
        with pytest.raises(ValueError, match="owns_touched"):
            triage.verify_scope({"ambiguous": False}, "parse", rows, {"parse": "fault"}, paths[:-1], paths, "")


@pytest.mark.parametrize("source", ["report", "failure", "ran", "unknown"])
def test_final_verification_checks_relevant_episodes_and_shared_nodes(api, monkeypatch, source):  # noqa: F811
    _, folder, spec, plan = api
    o = spec["oneshot"]
    last = triage.latest(o)
    plan["chapters"].extend([dict(id="other", episode="later"), dict(id="shared")])
    monkeypatch.setattr(measure, "planned", lambda *a: plan)
    (folder / "serve.log").write_text("ok", encoding="utf8")
    if source != "unknown":
        last["episodes"] = [dict(id="main")]
    if source in ("report", "failure"):
        last["episodes"].append(dict(id="later"))
        last["episode"] = "main"
    if source == "report":
        last["episode"] = "later"
        o["told"] = [dict(text="noise", defect=True, episode_id="main")]
    checks = [dict(node=k, evidence="serve.log", verdict="ok") for k in ("parse", "summarize", "shared")]
    proof = dict(root_cause="final-verify", checked_upstream=checks, why="상류 통과", owns_touched=[], ambiguous=False)
    for omitted in ("summarize", "shared"):
        with pytest.raises(ValueError, match="final-verify"):
            triage.check(spec, "", dict(proof, checked_upstream=[c for c in checks if c["node"] != omitted]), [])
    if source == "unknown":
        with pytest.raises(ValueError, match="final-verify"):
            triage.check(spec, "", proof, [])
        checks.append(dict(node="other", evidence="serve.log", verdict="ok"))
    assert triage.check(spec, "", proof, [])["last_diagnosis"] == proof


def test_pin_cannot_hide_a_new_failure_with_the_same_number(api):  # noqa: F811
    _, _, spec, _ = api
    o = spec["oneshot"]
    o["fix"] = "measure"
    record = o["measures"][-1]
    record.update(owner={"approve": False})
    board = chapters.load_workbench("demo")
    board["pinned_causes"]["2"] = dict(chapter_id="parse", head="abc")
    chapters.save_workbench("demo", board)
    assert not triage.pending(spec)
    record["head"] = o["built_head"] = "new"
    assert triage.pending(spec)


@pytest.mark.parametrize("first", ["parse/file.py", "summarize/file.py", "empty"])
def test_retry_checks_the_entire_repair(api, first, oneshot_base, tmp_path, monkeypatch):  # noqa: F811
    _, folder, spec, plan = api
    build = measure.oneshot_build
    base, identity = oneshot_base
    tree = shutil.copytree(base, tmp_path / "repair")
    for name, value in identity.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(measure, "planned", lambda *a: plan)
    (folder / "serve.log").write_text("sample", encoding="utf8")
    spec["worktree"] = str(tree)
    o = spec["oneshot"]
    o.update(fix="measure", built_head=build.head(tree))
    o["measures"][-1].update(head=o["built_head"], owner={"approve": False})
    write(tree, "contract.py", "contract")
    git(tree, "add", "-A")
    git(tree, "commit", "-qm", "Retell contract")
    o["tests_head"] = build.head(tree)
    if first != "empty":
        write(tree, first, "one")
        git(tree, "add", "-A")
    git(tree, "commit", "--allow-empty", "-qm", "First attempt")
    o["turn_head"] = build.head(tree)
    proof = dict(root_cause="parse", checked_upstream=[dict(node="parse", evidence="serve.log sample", verdict="fault")],
                 why="분리 단계에서 누락", owns_touched=[], ambiguous=first == "empty")
    if first == "empty":
        proof["checked_upstream"][0]["verdict"] = "ok"
        proof["checked_upstream"].append(dict(node="summarize", evidence="serve.log sample", verdict="fault"))
        choices = dict(question="어디인가요?", options=[dict(label="parse"), dict(label="summarize")])
        final = fenced("oneshot-diagnosis", proof) + fenced("choices", choices)
        assert "코드를 바꾸지" in build.ambiguity("build", final, spec, tree, "")
        return
    second = "tests/test_parse.py" if first.startswith("parse/") else "parse/file.py"
    write(tree, second, "two")
    git(tree, "add", "-A")
    git(tree, "commit", "-qm", "Second attempt")
    proof["owns_touched"] = [first, second]
    final = fenced("oneshot-diagnosis", proof)
    assert build.diagnosis_fields(spec, final, tree)["last_diagnosis"] == proof
    proof["owns_touched"] = [second]
    with pytest.raises(ValueError, match="owns_touched"):
        build.diagnosis_fields(spec, fenced("oneshot-diagnosis", proof), tree)


def test_diagnosis_ignores_hook_and_managed_files_and_catches_staged_hook(api, oneshot_base, tmp_path, monkeypatch):  # noqa: F811
    import apply
    from common import indexes
    from main.oneshot_contract import ProtocolRefusal

    _, folder, spec, plan = api
    build = measure.oneshot_build
    base, identity = oneshot_base
    tree = shutil.copytree(base, tmp_path / "hook-tree")
    for name, value in identity.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(measure, "planned", lambda *a: plan)
    (folder / "serve.log").write_text("sample", encoding="utf8")

    # Seed tracked .wiki/.sync and .wiki/corpus.json before built_head.
    write(tree, ".wiki/.sync", "1700000001")
    write(tree, ".wiki/corpus.json", '{"docs": []}\n')
    git(tree, "add", "-f", ".wiki/.sync", ".wiki/corpus.json")
    git(tree, "commit", "-qm", "seed wiki files")
    built_head = build.head(tree)
    write(tree, "parse/file.py", "fixed\n")
    git(tree, "add", "parse/file.py")
    git(tree, "commit", "-qm", "real fix")

    # Simulate Stop-hook metadata, harvested record, and wiki-managed .claude/settings.json.
    write(tree, ".wiki/.sync", "1799999999")
    write(tree, ".wiki/.gitignore", "trajectory.jsonl\n")
    rebuilt = '{"docs": ["rebuilt"]}\n'
    write(tree, ".wiki/corpus.json", rebuilt)
    indexes.record(tree, {".wiki/corpus.json": rebuilt}, build.head(tree))
    write(tree, ".wiki/decisions/2026-12-26-001-note.md", "# harvested\n")
    rules = sorted(apply.declared()[0])
    write(tree, ".claude/settings.json", json.dumps({"permissions": {"deny": rules}}) + "\n")

    spec["worktree"] = str(tree)
    o = spec["oneshot"]
    o.update(fix="measure", built_head=built_head, tests_head=built_head)
    o["measures"][-1].update(head=built_head, owner={"approve": False})

    proof = dict(
        root_cause="parse",
        checked_upstream=[dict(node="parse", evidence="serve.log sample", verdict="fault")],
        why="분리 단계에서 누락",
        owns_touched=["parse/file.py"],
        ambiguous=False,
    )
    assert build.diagnosis_fields(spec, fenced("oneshot-diagnosis", proof), tree)["last_diagnosis"] == proof

    # Staged .wiki/.sync is real user/agent work and MUST be flagged with actionable diff details.
    git(tree, "add", "-f", ".wiki/.sync")
    with pytest.raises(ProtocolRefusal) as exc_info:
        build.diagnosis_fields(spec, fenced("oneshot-diagnosis", proof), tree)
    msg = str(exc_info.value)
    assert "owns_touched" in msg and built_head[:12] in msg and "누락:" in msg and ".wiki/.sync" in msg


def test_ambiguity_allows_hook_and_managed_files(api, oneshot_base, tmp_path, monkeypatch):  # noqa: F811
    import apply
    _, folder, spec, plan = api
    build = measure.oneshot_build
    base, identity = oneshot_base
    tree = shutil.copytree(base, tmp_path / "ambig-tree")
    for name, value in identity.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(measure, "planned", lambda *a: plan)
    (folder / "serve.log").write_text("sample", encoding="utf8")

    write(tree, ".wiki/.sync", "1700000001")
    git(tree, "add", "-f", ".wiki/.sync")
    git(tree, "commit", "-qm", "seed sync")
    built_head = build.head(tree)
    # Hook rewrites .wiki/.sync and creates managed .claude/settings.json without any product edit.
    write(tree, ".wiki/.sync", "1799999999")
    rules = sorted(apply.declared()[0])
    write(tree, ".claude/settings.json", json.dumps({"permissions": {"deny": rules}}) + "\n")

    spec["worktree"] = str(tree)
    o = spec["oneshot"]
    o.update(fix="measure", built_head=built_head, tests_head=built_head)
    o["measures"][-1].update(head=built_head, owner={"approve": False})

    proof = dict(
        root_cause="parse",
        checked_upstream=[
            dict(node="parse", evidence="serve.log sample", verdict="ok"),
            dict(node="summarize", evidence="serve.log sample", verdict="fault"),
        ],
        why="경합",
        owns_touched=[],
        ambiguous=True,
    )
    choices = dict(question="어디인가요?", options=[dict(label="parse"), dict(label="summarize")])
    final = fenced("oneshot-diagnosis", proof) + fenced("choices", choices)
    saved_calls = []
    monkeypatch.setattr(build.oneshot_spec, "saved", lambda repo, oneshot: saved_calls.append(oneshot) or spec)
    assert build.ambiguity("build", final, spec, tree, "") == ""
    assert saved_calls and saved_calls[-1]["last_diagnosis"]["ambiguous"] is True


def test_repair_anchor_skips_design_head_after_built_head(api, oneshot_base, tmp_path, monkeypatch):  # noqa: F811
    _, folder, spec, plan = api
    build = measure.oneshot_build
    base, identity = oneshot_base
    tree = shutil.copytree(base, tmp_path / "anchor-tree")
    for name, value in identity.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(measure, "planned", lambda *a: plan)
    (folder / "serve.log").write_text("sample", encoding="utf8")

    built_head = build.head(tree)
    write(tree, "docs/design/core.md", "updated design\n")
    git(tree, "add", "docs/design/core.md")
    git(tree, "commit", "-qm", "retell design")
    design_head = build.head(tree)
    write(tree, "parse/file.py", "repair\n")
    git(tree, "add", "parse/file.py")
    git(tree, "commit", "-qm", "repair commit")

    spec["worktree"] = str(tree)
    o = spec["oneshot"]
    o.update(fix="measure", built_head=built_head, design_head=design_head, tests_head=built_head)
    o["measures"][-1].update(head=built_head, owner={"approve": False})

    assert build.repair_anchor(o, tree) == design_head
    instruction = next(line for line in triage.prompt(spec).splitlines() if "in owns_touched" in line)
    assert f"repair anchor `{design_head}`" in instruction and built_head not in instruction
    proof = dict(
        root_cause="parse",
        checked_upstream=[dict(node="parse", evidence="serve.log sample", verdict="fault")],
        why="분리 단계에서 누락",
        owns_touched=["parse/file.py"],
        ambiguous=False,
    )
    assert build.diagnosis_fields(spec, fenced("oneshot-diagnosis", proof), tree)["last_diagnosis"] == proof


def test_checked_rows_parent_child_ownership_and_actionable_errors():
    from main.oneshot_contract import ProtocolRefusal

    rows = {
        "parent-stage": {"id": "parent-stage", "depends_on": []},
        "child-stage": {"id": "child-stage", "parent": "parent-stage", "depends_on": []},
        "sibling-stage": {"id": "sibling-stage", "depends_on": []},
        "downstream-stage": {"id": "downstream-stage", "depends_on": ["child-stage"]},
    }
    files = {
        "intermediate/parent_out.json": "parent-stage",
        "intermediate/sibling_out.json": "sibling-stage",
        "serve.log": None,
    }
    # Child node may cite its parent's retained intermediate artifact.
    seen = triage.checked_rows(
        {"checked_upstream": [{"node": "child-stage", "evidence": "intermediate/parent_out.json ok", "verdict": "ok"}]},
        rows, files,
    )
    assert seen == {"child-stage": "ok"}

    # Child node may NOT cite an unrelated sibling's artifact; error lists allowed path hints.
    with pytest.raises(ProtocolRefusal) as bad_path:
        triage.checked_rows(
            {"checked_upstream": [{"node": "child-stage", "evidence": "intermediate/sibling_out.json", "verdict": "ok"}]},
            rows, files,
        )
    assert "경로" in str(bad_path.value) and "intermediate/parent_out.json" in str(bad_path.value)

    # Missing upstream names the missing node.
    with pytest.raises(ProtocolRefusal) as missing_up:
        triage.checked_rows(
            {"checked_upstream": [{"node": "downstream-stage", "evidence": "serve.log", "verdict": "fault"}]},
            rows, files,
        )
    assert "상류" in str(missing_up.value) and "child-stage" in str(missing_up.value)

    # Downstream of a faulted upstream explains not to include downstream nodes.
    with pytest.raises(ProtocolRefusal) as fault_down:
        triage.checked_rows(
            {"checked_upstream": [
                {"node": "child-stage", "evidence": "intermediate/parent_out.json", "verdict": "fault"},
                {"node": "downstream-stage", "evidence": "serve.log", "verdict": "fault"},
            ]},
            rows, files,
        )
    assert "fault" in str(fault_down.value) and "child-stage" in str(fault_down.value)

    # owns_touched mismatch includes both missing and extra paths.
    with pytest.raises(ProtocolRefusal) as mismatch:
        triage.verify_scope(
            {"ambiguous": False}, "child-stage", rows, {"child-stage": "fault"},
            ["bogus.py"], ["real.py"], "", anchor="1234567890abcdef",
        )
    msg = str(mismatch.value)
    assert "1234567890ab..HEAD" in msg and "누락: real.py" in msg and "실제 변경 아님: bogus.py" in msg


def test_compact_drops_repetitive_owns_before_evidence_files_or_nodes():
    files = {"report.json": None, "intermediate/stage1.json": "node-1", "app.log": None}
    nodes = [
        {
            "id": f"node-{i}",
            "title": f"단계 {i}",
            "owns": [f"core/src/main/kotlin/pkg/VeryLongRepeatedModuleFileName{j}.kt" for j in range(6)],
            "depends_on": [f"node-{i - 1}"] if i > 0 else [],
        }
        for i in range(40)
    ]
    data = {"head": "a" * 40, "evidence_head": "a" * 40, "directory": "/tmp/run", "files": dict(files), "nodes": nodes}
    out = json.loads(triage.compact(data, 6000))
    assert out["owns_omitted"] is True
    assert not out.get("truncated")
    assert out["files"] == files
    assert len(out["nodes"]) == 40
    assert all("owns" not in n and "id" in n and "depends_on" in n for n in out["nodes"])


def test_missing_diagnosis_refusal_lists_required_fields_and_evidence_paths(api, monkeypatch):  # noqa: F811
    _, folder, spec, plan = api
    monkeypatch.setattr(measure, "planned", lambda *a: plan)
    (folder / "serve.log").write_text("sample", encoding="utf8")
    with pytest.raises(ValueError) as missing:
        triage.check(spec, "", None, ["parse/file.py"])
    msg = str(missing.value)
    assert "oneshot-diagnosis" in msg and "checked_upstream" in msg and "serve.log" in msg


def test_validate_reports_all_diagnosis_violations_in_one_refusal():
    from main.oneshot_contract import ProtocolRefusal

    rows = {
        "a": {"id": "a", "depends_on": []},
        "b": {"id": "b", "depends_on": ["a"]},
        "c": {"id": "c", "depends_on": ["b"]},
    }
    files = {
        "intermediate/a.json": "a",
        "intermediate/c.json": "c",
        "app.log": None,
    }
    # Three independent mistakes at once: bad evidence on 'a', missing upstream 'b' on 'c',
    # and an owns_touched mismatch. All three must appear in one single refusal so the build
    # agent does not burn three sequential retries discovering them one by one.
    value = {
        "root_cause": "c",
        "checked_upstream": [
            {"node": "a", "evidence": "intermediate/c.json wrong owner", "verdict": "ok"},
            {"node": "c", "evidence": "no-valid-path", "verdict": "fault"},
        ],
        "why": "복합 오류",
        "owns_touched": ["wrong.py"],
        "ambiguous": False,
    }
    with pytest.raises(ProtocolRefusal) as exc_info:
        triage.validate(value, rows, files, "", ["real.py"], anchor="abcdef1234567890")
    msg = str(exc_info.value)
    assert "a 단계에서 확인한 실제 산출물이나 로그 경로" in msg
    assert "c 단계에서 확인한 실제 산출물이나 로그 경로" in msg
    assert "c 단계의 상류를 먼저 확인하세요. 누락된 상류: b" in msg
    assert "owns_touched" in msg and "real.py" in msg and "wrong.py" in msg


