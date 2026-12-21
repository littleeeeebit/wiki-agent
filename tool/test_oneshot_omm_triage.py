"""Step 28. Evidence-backed attribution without writing the product tree."""

import json

import pytest

from main import oneshot_omm_triage as triage, oneshot_measure as measure, oneshot_chapters as chapters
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
    proof.update(ambiguous=True, owns_touched=[])
    proof["checked_upstream"][0]["verdict"] = "ok"
    proof["checked_upstream"].append(dict(node="summarize", evidence="serve.log sample", verdict="fault"))
    choices = dict(question="어디인가요?", options=[dict(label="parse"), dict(label="summarize")])
    assert triage.check(spec, "```choices\n" + json.dumps(choices) + "\n```", proof, [])["last_diagnosis"]["ambiguous"]
    assert not (folder.parent.parent / ".omm").exists()
    assert not triage.pipeline_context(spec, max_bytes=2)
    compact = triage.pipeline_context(spec, max_bytes=240)
    assert len(compact.encode()) <= 240 and isinstance(json.loads(compact.splitlines()[-1]), dict)
    with pytest.raises(ValueError, match="choices"):
        triage.check(spec, "```choices\n" + json.dumps(choices).replace("parse", "unrelated") + "\n```", proof, [])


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
